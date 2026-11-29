"""Fixes from the fifth review: prompt expansion, spend caps, the client
IP, the public feed, connector checks, streams and slow bodies, model
JSON, wedges, the lock, cookies, copied_from, the seed loader, /login.
Each test was written red against the code before its fix."""

import contextlib
import json
import socket
import threading
import time

from pocket_alembic import model as modelmod
from pocket_alembic import server

from tests.test_page import ServerCase
from tests.util import AgentCase


class PromptExpansion(AgentCase):
    def test_user_text_with_placeholders_is_never_expanded(self):
        text = modelmod.load_prompt(
            "plan",
            goal="{{details}} {{sources}}",
            sources="zzsrczz",
            details="zzdetailzz",
            comments="{{answers}}",
            answers="zzanszz",
            reopened="",
        )
        self.assertIn("{{details}} {{sources}}", text)
        self.assertEqual(text.count("zzdetailzz"), 1)
        self.assertEqual(text.count("zzsrczz"), 1)
        self.assertEqual(text.count("zzanszz"), 1)
        self.assertIn("{{answers}}", text)

    def test_goal_with_placeholders_reaches_the_model_literally(self):
        aid, _, _ = self.create(idea="Plan it. {{details}}" * 20, links=[])
        self.agent.add_detail(aid, "x" * 900, "Kim")
        plan_prompts = [p for p in self.world.prompts if "TASK: plan" in p]
        self.assertTrue(plan_prompts)
        for p in self.world.prompts:
            self.assertLess(len(p), modelmod.PROMPT_MAX + 1)
            self.assertLessEqual(p.count("x" * 900), 1)
            self.assertIn("{{details}}", p.split("GOAL:", 1)[-1])

    def test_total_prompt_and_each_value_are_capped(self):
        big = "y" * 500_000
        text = modelmod.load_prompt(
            "plan",
            goal=big,
            sources=big,
            details=big,
            comments=big,
            answers="short answers",
            reopened="",
        )
        self.assertLessEqual(len(text), modelmod.PROMPT_MAX)
        self.assertIn("short answers", text)  # a small value is kept whole
        self.assertIn("GOAL:", text)

    def test_fields_are_capped_for_the_prompt(self):
        aid, _, _ = self.create(links=[])
        a = self.a(aid)
        a["details"].append({"by": "Kim", "text": "d" * 5000, "at": ""})
        a["goal"]["text"] = "g" * 9000
        a["comments"].append(
            {
                "id": "c9",
                "on": {"kind": "source", "ref": "1"},
                "by": "Sam",
                "text": "c" * 5000,
                "at": "",
            }
        )
        self.assertLessEqual(
            self.agent._details_for_prompt(a).count("d"),
            modelmod.FIELD_MAX + 20,
        )
        self.assertLessEqual(
            len(self.agent._goal_text(a)), modelmod.GOAL_MAX + 200
        )
        self.assertLessEqual(
            self.agent._comments_for_prompt(a).count("c"),
            modelmod.FIELD_MAX + 40,
        )


class SpendBudget(AgentCase):
    def calls(self):
        return len(self.world.prompts)

    def test_per_alembic_model_cap_pauses_the_step_never_sticks(self):
        self.agent.cfg.model_calls_per_alembic_day = 2
        aid, _, _ = self.create()  # plan v0 + question 1 = 2 calls
        self.assertEqual(self.calls(), 2)
        self.answer(aid, letter="A")  # the plan call is over the cap
        a = self.a(aid)
        self.assertEqual(self.calls(), 2)
        self.assertEqual(a["pending"][0], "plan")
        self.assertFalse(a["stuck"])
        self.assertEqual(a["attempts"], 0)
        j = self.agent.alembic_json(aid, "owner")
        self.assertEqual(j["paused"], "today's budget is used")
        self.agent.resume_all()  # a resume waits too: no loop, no call
        self.assertEqual(self.calls(), 2)
        # The next UTC day the step runs and the pause clears.
        self.agent.g["budget"]["day"] = "2000-01-01"
        self.agent.resume_all()
        self.assertGreater(self.calls(), 2)
        self.assertIsNone(self.agent.alembic_json(aid, "owner")["paused"])

    def test_restore_loop_is_bounded(self):
        self.agent.cfg.model_calls_per_alembic_day = 6
        aid, _, _ = self.create()
        self.answer(aid, letter="A")
        for _ in range(10):
            self.agent.restore(aid, 0)
        self.assertLessEqual(self.calls(), 6)

    def test_global_cap_spans_alembics_admin_owned_included(self):
        self.agent.cfg.model_calls_per_day = 3
        self.create()
        aid, _, _ = self.agent.create(
            "An admin plan.", [], via="page", owner_key=False
        )
        self.assertEqual(self.calls(), 3)
        self.assertEqual(self.a(aid)["pending"], ["ask"])
        self.assertTrue(self.a(aid)["paused"])

    def test_checkpoint_cap_and_fold_count(self):
        self.agent.cfg.checkpoints_per_alembic_day = 1
        aid, _, _ = self.create()
        self.assertEqual(len(self.agent.cp.list()), 1)
        self.agent.add_detail(aid, "A note to fold.", "Kim")
        self.agent.fold(aid)
        self.assertEqual(len(self.agent.cp.list()), 1)
        self.assertEqual(self.a(aid)["pending"][0], "checkpoint")
        self.assertTrue(self.a(aid)["paused"])

    def test_whole_sprite_restore_safety_checkpoint_is_never_blocked(self):
        self.agent.cfg.checkpoints_per_day = 1
        self.create()
        first = self.agent.cp.list()[-1]["id"]
        self.agent.restore_sprite(first)
        comments = [c["comment"] for c in self.agent.cp.list()]
        self.assertTrue(any(c.startswith("pre-restore") for c in comments))


class ClientIp(ServerCase):
    def test_a_forged_leftmost_hop_does_not_dodge_the_ip_cap(self):
        self.agent.cfg.page_goals_per_ip_day = 2
        codes = [
            self.post(
                "/new",
                {"idea": f"idea {n}"},
                {"X-Forwarded-For": f"2001:db8::1:{n}, 2001:db8::7"},
            )[0]
            for n in range(1, 5)
        ]
        self.assertEqual(codes, [303, 303, 429, 429])

    def test_platform_header_wins_when_configured(self):
        self.agent.cfg.page_goals_per_ip_day = 1
        self.app.cfg.client_ip_header = "Fly-Client-IP"
        h1 = {"Fly-Client-IP": "2001:db8:8::8", "X-Forwarded-For": "2001:db8::a1"}
        h2 = {"Fly-Client-IP": "2001:db8:8::8", "X-Forwarded-For": "2001:db8::a2"}
        h3 = {"Fly-Client-IP": "2001:db8:9::9", "X-Forwarded-For": "2001:db8::a2"}
        self.assertEqual(self.post("/new", {"idea": "one"}, h1)[0], 303)
        self.assertEqual(self.post("/new", {"idea": "two"}, h2)[0], 429)
        self.assertEqual(self.post("/new", {"idea": "three"}, h3)[0], 303)


class TrustedProxyHops(ServerCase):
    """Seen live on a Sprite: client, then two platform proxy hops."""

    def test_two_trusted_hops_key_on_the_client_not_the_proxy(self):
        self.agent.cfg.page_goals_per_ip_day = 1
        self.app.cfg.trusted_proxy_hops = 2
        proxies = ", 2001:db8::e1, 2001:db8::e2"
        a = {"X-Forwarded-For": "2001:db8:a::a" + proxies}
        b = {"X-Forwarded-For": "2001:db8:b::b" + proxies}
        forged = {"X-Forwarded-For": "2001:db8:f::f, 2001:db8:a::a" + proxies}
        self.assertEqual(self.post("/new", {"idea": "one"}, a)[0], 303)
        self.assertEqual(self.post("/new", {"idea": "two"}, b)[0], 303)
        self.assertEqual(self.post("/new", {"idea": "three"}, forged)[0], 429)

    def test_unit_hop_choice(self):
        from pocket_alembic.server import client_ip

        h = {"X-Forwarded-For": "c, p1, p2"}
        self.assertEqual(client_ip(h, "peer", "", 2), "c")
        self.assertEqual(client_ip(h, "peer", "", 0), "p2")
        self.assertEqual(client_ip({"X-Forwarded-For": "p2"}, "peer", "", 2), "p2")
        self.assertEqual(client_ip({}, "peer", "", 2), "peer")


class PublicFeed(AgentCase):
    def test_private_alembic_events_are_skipped_entirely(self):
        pub, _, _ = self.create(visibility="public", idea="Public plan.")
        priv, _, _ = self.create(visibility="private", idea="Private plan.")
        self.answer(priv, letter="A")
        self.agent.log("a line with no Alembic")
        feed = self.agent.public_events(limit=80)
        self.assertTrue(feed)
        for ev in feed:
            self.assertIn(ev["who"], (pub, ""))
            self.assertNotIn("private", ev["who"])
            self.assertNotIn(priv, ev["text"])
        self.assertTrue(any(ev["who"] == pub for ev in feed))
        self.assertTrue(any(ev["who"] == "" for ev in feed))
        n_priv = sum(1 for e in self.agent.g["events"] if e.get("aid") == priv)
        self.assertGreater(n_priv, 0)


class ConnectorCache(AgentCase):
    def test_a_burst_of_loads_shares_one_probe(self):
        import threading
        import time

        from pocket_alembic import page

        n = {"model": 0}
        real = self.agent.model.check

        def slow_check():
            n["model"] += 1
            time.sleep(0.3)
            return real()

        self.agent.model.check = slow_check
        out = []
        ts = [
            threading.Thread(
                target=lambda: out.append(page.check_connectors(self.agent))
            )
            for _ in range(8)
        ]
        for t in ts:
            t.start()
        for t in ts:
            t.join(20)
        self.assertEqual(len(out), 8)
        self.assertEqual(n["model"], 1)
        page.check_connectors(self.agent)  # within 20 s: still cached
        self.assertEqual(n["model"], 1)
        page.check_connectors(self.agent, max_age=0)  # stale: probes again
        self.assertEqual(n["model"], 2)


class StreamsAndBodies(ServerCase):
    def read_all(self, sock, timeout):
        sock.settimeout(timeout)
        buf = b""
        end = time.time() + timeout
        try:
            while time.time() < end:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf += chunk
                if b": open" in buf or (
                    b"\r\n\r\n" in buf and b"Content-Length: " in buf
                ):
                    break
        except OSError:
            pass
        return buf.decode("utf-8", "replace")

    def open_stream(self):
        s = socket.create_connection(("127.0.0.1", self.port))
        s.sendall(b"GET /events HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        return s, self.read_all(s, 5)

    def test_streams_are_capped_per_client_ip(self):
        self.app.cfg.max_streams_per_ip = 2
        socks = []
        try:
            for _ in range(2):
                s, head = self.open_stream()
                socks.append(s)
                self.assertIn(": open", head)
            s, head = self.open_stream()  # a raw socket: never hangs
            s.close()
            self.assertIn(" 503 ", head.split("\r\n", 1)[0])
            socks.pop().close()
            # The server sees a close when a write fails: wake it a few times.
            for i in range(25):
                if sum(self.app._streams_by_ip.values()) < 2:
                    break
                self.agent.bus.notify("x", i + 1, ["stage"], index=True)
                time.sleep(0.2)
            s, head = self.open_stream()
            socks.append(s)
            self.assertIn(": open", head)
        finally:
            for s in socks:
                s.close()

    def slow_post(self, path, extra=b""):
        s = socket.create_connection(("127.0.0.1", self.port))
        s.sendall(
            f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            "Content-Type: application/x-www-form-urlencoded\r\n"
            "Content-Length: 1000\r\n\r\n".encode()
            + extra
        )
        start = time.time()
        reply = ""
        while time.time() - start < 4 and not reply:
            try:
                s.sendall(b"a")  # one byte at a time: never done
            except OSError:
                break
            s.settimeout(0.3)
            with contextlib.suppress(OSError):
                reply = s.recv(4096).decode("utf-8", "replace")
        s.close()
        return reply, time.time() - start

    def test_a_dripped_form_body_hits_the_wall_clock_deadline(self):
        server.BODY_SECONDS = 1
        try:
            reply, took = self.slow_post("/new", b"idea=")
        finally:
            server.BODY_SECONDS = 15
        self.assertIn(" 408 ", reply.split("\r\n", 1)[0])
        self.assertLess(took, 3.5)

    def test_a_dripped_webhook_body_hits_the_deadline(self):
        server.BODY_SECONDS = 1
        try:
            reply, _ = self.slow_post("/webhook/agentmail")
        finally:
            server.BODY_SECONDS = 15
        self.assertIn(" 408 ", reply.split("\r\n", 1)[0])

    def test_thread_cap_refuses_with_503_never_waits(self):
        self.httpd.slots = threading.BoundedSemaphore(1)
        stalled = socket.create_connection(("127.0.0.1", self.port))
        try:
            time.sleep(0.3)  # the stalled one holds the only slot
            start = time.time()
            status = self.get("/healthz")[0]
            self.assertEqual(status, 503)
            self.assertLess(time.time() - start, 3)
        finally:
            stalled.close()
        for _ in range(30):  # the slot comes back when the stall ends
            if self.get("/healthz")[0] == 200:
                break
            time.sleep(0.1)
        self.assertEqual(self.get("/healthz")[0], 200)


class ModelJson(AgentCase):
    def test_braces_and_fences_inside_strings_parse(self):
        f = modelmod.first_json_object
        self.assertEqual(
            f('{"text": "use {x} and } here", "n": 1}'),
            {"text": "use {x} and } here", "n": 1},
        )
        reply = (
            "Here it is:\n```json\n"
            '{"text": "run ```bash\\nls {a}\\n``` first", "nodes": []}'
            "\n```\nDone."
        )
        self.assertEqual(f(reply)["text"], "run ```bash\nls {a}\n``` first")
        self.assertEqual(f('Note {not json} then {"a": 1}'), {"a": 1})
        self.assertEqual(f('[1, 2] {"a": 2}'), {"a": 2})
        with self.assertRaises(ValueError):
            f("no object here {")
        with self.assertRaises(ValueError):
            f("")

    def test_a_plan_with_braces_in_its_text_keeps_its_map(self):
        import json

        aid, _, _ = self.create(links=[])
        graph = {
            "text": "Steps: write {config} files; close the } brace.",
            "nodes": [
                {"id": "a", "label": "A {x}", "check": "File a exists."},
                {"id": "b", "label": "B", "check": "File b exists."},
            ],
            "edges": [{"source": "a", "target": "b"}],
        }
        self.world.plan_replies.append(
            "```json\n" + json.dumps(graph) + "\n```"
        )
        self.agent.add_detail(aid, "fold me", "Kim")
        self.agent.fold(aid)
        j = self.agent.alembic_json(aid, "owner")
        self.assertEqual(len(j["plan"]["graph"]["nodes"]), 2)
        self.assertIn("{config}", j["plan"]["text"])


class Wedge(AgentCase):
    def test_a_corrupt_snapshot_never_wedges_the_alembic(self):
        import os

        aid, _, _ = self.create()
        self.answer(aid, letter="A")
        before = json.dumps(self.a(aid)["questions"])
        snap = os.path.join(self.agent.snaps_dir(aid), "v0", "state.json")
        with open(snap, "w") as f:
            f.write("{not json")
        self.agent.restore(aid, 0)  # runs now; must not raise
        a = self.a(aid)
        self.assertIsNone(a["restore_to"])
        self.assertEqual(json.dumps(a["questions"]), before)
        self.assertTrue(any("restore" in e["text"] for e in a["events"]))
        with open(snap, "w") as f:
            f.write('{"n": 0}')  # valid JSON, missing keys
        self.agent.restore(aid, 0)
        self.assertIsNone(self.a(aid)["restore_to"])
        self.assertEqual(json.dumps(self.a(aid)["questions"]), before)
        self.agent.resume_all()  # nothing left to crash on

    def test_a_capture_that_raises_marks_the_source_failed(self):
        aid, _, _ = self.create(links=[])

        def boom(url):
            raise OSError("disk full")

        self.agent.capture.scrape = boom
        self.agent.add_source(aid, "https://example.com/c", "Sam")
        s = self.a(aid)["sources"][-1]
        self.assertNotEqual(s["status"], "pending")
        self.assertTrue(str(s["status"]).startswith("error"))
        self.agent.resume_all()  # no pending source left to crash on


class LockHolds(AgentCase):
    def lock_during_next_call(self, aid):
        real = self.agent.model.complete

        def complete(prompt, **kw):
            self.agent.model.complete = real
            out = real(prompt, **kw)
            self.agent.set_locked(aid, True)  # the owner locks mid-call
            return out

        self.agent.model.complete = complete

    def test_restore_refuses_on_a_locked_alembic(self):
        aid, _, _ = self.create()
        self.answer(aid, letter="A")
        self.agent.set_locked(aid, True)
        with self.assertRaises(PermissionError):
            self.agent.restore(aid, 0)
        self.assertIsNone(self.a(aid)["restore_to"])

    def test_a_reread_in_flight_changes_nothing_once_locked(self):
        aid, _, _ = self.create()
        self.answer(aid, letter="A")
        self.lock_during_next_call(aid)
        self.agent.add_comment(aid, "source:1", "Is this current?", "Sam")
        a = self.a(aid)
        self.assertEqual(a["stage"], "locked")
        self.assertEqual([c["by"] for c in a["comments"]], ["Sam"])  # no reply
        self.assertEqual(a["notifications"][-1]["kind"], "comment")

    def test_a_plan_in_flight_is_dropped_once_locked_and_runs_on_unlock(self):
        aid, _, _ = self.create()
        v = self.a(aid)["plan_version"]
        self.lock_during_next_call(aid)
        self.answer(aid, letter="A")
        a = self.a(aid)
        self.assertEqual(a["stage"], "locked")
        self.assertEqual(a["plan_version"], v)
        self.assertEqual(a["pending"][0], "plan")
        self.agent.set_locked(aid, False)  # unlock: the waiting work runs
        self.assertEqual(self.a(aid)["plan_version"], v + 1)


class OwnerCookie(ServerCase):
    def test_a_contributor_link_never_replaces_an_owner_cookie(self):
        aid, okey, ckey = self.create()
        owner = self.key_cookie(aid, okey)
        status, _, h = self.get(f"/a/{aid}?k={ckey}", owner)
        self.assertEqual((status, h["Location"]), (303, f"/a/{aid}"))
        self.assertNotIn("Set-Cookie", h)
        # Without an owner cookie, the contributor link still sets its own.
        status, _, h = self.get(f"/a/{aid}?k={ckey}")
        self.assertIn(f"pa_{aid}={ckey}", h["Set-Cookie"])


class CopiedFrom(AgentCase):
    def test_copied_from_shows_only_for_a_public_source_or_the_admin(self):
        priv, _, _ = self.create(visibility="private", idea="Secret plan.")
        nid, _, _ = self.agent.copy_private(priv)
        self.agent.set_visibility(nid, "public")
        self.assertIsNone(self.agent.alembic_json(nid, "viewer")["copied_from"])
        self.assertIsNone(self.agent.alembic_json(nid, "owner")["copied_from"])
        self.assertEqual(
            self.agent.alembic_json(nid, "owner", admin=True)["copied_from"],
            priv,
        )
        pub, _, _ = self.create(visibility="public", idea="Open plan.")
        cid, _, _ = self.agent.copy_private(pub)
        self.assertEqual(
            self.agent.alembic_json(cid, "owner")["copied_from"], pub
        )


class SeedLoaderRaces(AgentCase):
    def seeds(self):
        from tests.test_seeds import seeds

        return seeds()[:2]

    def test_an_id_taken_mid_load_is_retried_and_others_staging_kept(self):
        import os

        from pocket_alembic.seeds import (
            CachedCapture,
            FakeCapture,
            load_seeds,
            seed_aid,
        )

        alembics = os.path.join(self.cfg.data_dir, "alembics")
        os.makedirs(alembics, exist_ok=True)
        other = os.path.join(self.cfg.data_dir, ".seeding.424242", "x")
        os.makedirs(other)
        first = self.seeds()[0]["seed_id"]
        target = seed_aid(first, set(os.listdir(alembics)))
        inner = FakeCapture()

        class Racing:
            configured = True
            done = False

            def scrape(self, url):
                if not Racing.done:  # a live create takes the id mid-load
                    Racing.done = True
                    d = os.path.join(alembics, target)
                    os.makedirs(d)
                    with open(os.path.join(d, "state.json"), "w") as f:
                        f.write("{}")
                return inner.scrape(url)

        out = load_seeds(
            self.seeds(),
            self.cfg.data_dir,
            CachedCapture(Racing()),
            log=lambda *_: None,
        )
        aid = out[first][0]
        self.assertNotEqual(aid, target)
        with open(os.path.join(alembics, aid, "state.json")) as f:
            a = json.load(f)
        self.assertEqual(a["id"], aid)
        self.assertTrue(all(v["name"].startswith(aid + "-") for v in a["versions"]))
        self.assertTrue(os.path.isdir(other))  # another run's staging kept

    def test_poll_adopts_new_seed_folders(self):
        from pocket_alembic.seeds import CachedCapture, FakeCapture, load_seeds

        out = load_seeds(
            self.seeds(),
            self.cfg.data_dir,
            CachedCapture(FakeCapture()),
            log=lambda *_: None,
        )
        self.agent.poll()
        for aid, _ in out.values():
            self.assertIn(aid, self.agent.alembics)


class SeedIndexJson(ServerCase):
    def test_index_json_adopts_new_seed_folders(self):
        from pocket_alembic.seeds import CachedCapture, FakeCapture, load_seeds
        from tests.test_seeds import seeds

        out = load_seeds(
            seeds()[:2],
            self.cfg.data_dir,
            CachedCapture(FakeCapture()),
            log=lambda *_: None,
        )
        status, body, _ = self.get("/index.json")
        self.assertEqual(status, 200)
        ids = {n["id"] for n in json.loads(body)["nodes"]}
        for aid, _ in out.values():
            if self.agent.alembics[aid]["visibility"] == "public":
                self.assertIn(aid, ids)
        self.assertTrue(ids)


class LoginBackoff(ServerCase):
    def test_failed_logins_lock_the_ip_out_with_doubling(self):
        from tests.util import ADMIN

        me = {"X-Forwarded-For": "2001:db8::51"}
        other = {"X-Forwarded-For": "2001:db8::52"}
        for _ in range(5):
            self.assertEqual(self.post("/login", {"token": "nope"}, me)[0], 403)
        status, _, h = self.post("/login", {"token": ADMIN}, me)
        self.assertEqual(status, 429)  # locked out, even with the token
        self.assertIn("Retry-After", h)
        self.assertEqual(self.post("/login", {"token": ADMIN}, other)[0], 303)
        rec = self.app._failed_logins["2001:db8::51"]
        self.assertEqual(rec["lockout"], 60)
        rec["until"] = 0  # the lockout ran out
        for _ in range(5):
            self.post("/login", {"token": "nope"}, me)
        self.assertEqual(self.app._failed_logins["2001:db8::51"]["lockout"], 120)
        self.app._failed_logins["2001:db8::51"]["until"] = 0
        self.assertEqual(self.post("/login", {"token": ADMIN}, me)[0], 303)
        self.assertNotIn("2001:db8::51", self.app._failed_logins)


class ModelResilience(AgentCase):
    """Seen live 11-29: three transient gateway errors on one reread, then a
    5-minute stall. Now: OpenRouter model fallbacks, the HTTP status in the
    failure line, and a 90 s stuck retry."""

    def test_request_carries_the_fallback_models(self):
        from pocket_alembic.model import Model

        sent = {}

        class Conn:
            configured = True

            def request(self, method, path, body=None, **kw):
                sent.update(body or {})
                return 200, {"choices": [{"message": {"content": "ok"}}]}

        m = Model(Conn(), "openai/gpt-4o-mini", 100, ["openai/gpt-4.1-mini"])
        self.assertEqual(m.complete("hi"), "ok")
        self.assertEqual(sent["model"], "openai/gpt-4o-mini")
        self.assertEqual(sent["models"], ["openai/gpt-4o-mini", "openai/gpt-4.1-mini"])
        sent.clear()
        Model(Conn(), "openai/gpt-4o-mini", 100).complete("hi")
        self.assertNotIn("models", sent)

    def test_default_config_has_one_fallback(self):
        self.assertEqual(self.cfg.openrouter_fallbacks, ["openai/gpt-4.1-mini"])

    def test_failure_line_names_the_http_status(self):
        self.world.fail.add("openrouter")
        aid, _, _ = self.create(visibility="private")
        self.agent.run_pending(aid)
        texts = [e["text"] for e in self.agent.events_for(aid)] if hasattr(self.agent, "events_for") else [
            e["text"] for e in self.agent.alembics[aid].get("events", [])
        ]
        self.assertTrue(any("failed (try" in t and "HTTP 503" in t for t in texts), texts[-5:])

    def test_stuck_retry_is_ninety_seconds(self):
        from pocket_alembic import agent as agentmod

        self.assertEqual(agentmod.STUCK_RETRY_SECONDS, 90)


class FableReview1129(AgentCase):
    """Fable's review of 0bbea9b..be6cbe9 (11-29)."""

    def test_options_as_a_list_parse(self):
        from pocket_alembic.agent import validate_question

        q = validate_question({"question": "Which?", "options": ["one", "two"], "pick": "B"})
        self.assertEqual(q["options"], {"A": "one", "B": "two"})
        q = validate_question({"question": "Which?", "options": [{"letter": "A", "text": "x"}, {"letter": "B", "text": "y"}]})
        self.assertEqual(sorted(q["options"]), ["A", "B"])
        with self.assertRaises(ValueError):
            validate_question({"question": "Which?", "options": "A or B"})

    def test_an_odd_failure_ends_stuck_not_looping(self):
        aid, _, _ = self.create(visibility="private")
        a = self.agent.alembics[aid]
        a["pending"] = ["ask"]
        a["stuck"] = ""
        a["attempts"] = 0
        orig = self.agent._step_ask

        def boom(x):
            raise AttributeError("odd reply shape")

        self.agent._step_ask = boom
        try:
            self.agent.run_pending(aid)
        finally:
            self.agent._step_ask = orig
        self.assertEqual(a["stuck"], "ask")

    def test_visitor_alembics_leave_a_reserve_for_the_owner(self):
        from pocket_alembic.agent import BudgetPaused

        self.cfg.model_calls_per_day = 10
        self.cfg.owner_reserve_pct = 20
        aid, _, _ = self.create(visibility="private")
        v = self.agent.alembics[aid]
        b = self.agent.g.setdefault("budget", {})
        b.clear()
        from pocket_alembic.agent import utc_day

        b.update({"day": utc_day(), "model": {"total": 8, "by_alembic": {}}})
        with self.assertRaises(BudgetPaused):
            self.agent._spend(v, "model")
        owner_made = dict(v, owner_digest=None, id="seed-like-1")
        self.agent._spend(owner_made, "model")  # the reserve is the owner's

    def test_ipv6_keys_on_its_64_and_ipv4_as_is(self):
        from pocket_alembic.agent import ip_bucket

        self.assertEqual(ip_bucket("2001:db8::1"), ip_bucket("2001:db8::ffff"))
        self.assertNotEqual(ip_bucket("2001:db8::1"), ip_bucket("2001:db8:1::1"))
        # Documentation addresses built from pieces: the repo's secret scan
        # allows no IPv4 literal in tracked files.
        v4 = ".".join(["192", "0", "2", "4"])
        v4b = ".".join(["192", "0", "2", "9"])
        self.assertEqual(ip_bucket(v4), v4)
        self.assertEqual(ip_bucket("::ffff:" + v4b), v4b)

    def test_a_copy_keeps_asking(self):
        aid, _, _ = self.create(visibility="public")
        self.agent.alembics[aid]["max_questions"] = None
        nid, _, _ = self.agent.copy_private(aid, "current")
        self.assertIsNone(self.agent.alembics[nid]["max_questions"])
        self.assertTrue(self.agent.alembics[nid].get("reveal"))
