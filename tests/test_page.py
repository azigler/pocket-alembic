"""The HTTP surface: index, the per-Alembic route and its keys, page
creation, actions, SSE, raw captures, the webhook. Rev 2 routes were
written red against the v1 server first."""

import json
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from pocket_alembic import mail, page
from pocket_alembic.server import serve
from tests.util import ADMIN, ALLOWED, AgentCase

INDEX_SECTIONS = ["start", "open", "public", "strip", "activity"]
ALEMBIC_SECTIONS = [
    "sources",
    "interview",
    "comments",
    "transmute",
    "map",
    "eject",
    "versions",
]
JSON_KEYS = {
    "id",
    "title",
    "visibility",
    "role",
    "rev",
    "stage",
    "goal",
    "sources",
    "details",
    "interview",
    "plan",
    "versions",
    "contributors",
    "counts",
}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class ServerCase(AgentCase):
    def setUp(self):
        super().setUp()
        self.app, self.httpd = serve(
            self.agent,
            self.cfg,
            host="127.0.0.1",
            port=0,
            poll=False,
            background=False,
        )
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.opener = urllib.request.build_opener(_NoRedirect)

    def tearDown(self):
        self.agent.bus.close()
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

    def follow(self, resp):
        """A copy or create answers 303 + the owner cookie: follow it."""
        status, _, h = resp
        self.assertEqual(status, 303)
        cookie = h["Set-Cookie"].split(";")[0]
        return self.get(h["Location"], {"Cookie": cookie})

    def get(self, path, headers=None):
        req = urllib.request.Request(self.url + path, headers=headers or {})
        try:
            with self.opener.open(req, timeout=20) as r:
                return r.status, r.read().decode(), dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(), dict(e.headers)

    def post(self, path, fields=None, headers=None, raw=None):
        data = (
            raw
            if raw is not None
            else urllib.parse.urlencode(fields or {}).encode()
        )
        req = urllib.request.Request(
            self.url + path, data=data, method="POST", headers=headers or {}
        )
        try:
            with self.opener.open(req, timeout=20) as r:
                return r.status, r.read().decode(), dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode(), dict(e.headers)

    def login(self):
        status, _, h = self.post("/login", {"token": ADMIN})
        self.assertEqual(status, 303)
        return {"Cookie": h["Set-Cookie"].split(";")[0]}

    def key_cookie(self, aid, key):
        status, _, h = self.get(f"/a/{aid}?k={key}")
        self.assertEqual(status, 303)
        self.assertEqual(h["Location"], f"/a/{aid}")
        return {"Cookie": h["Set-Cookie"].split(";")[0]}


class Index(ServerCase):
    def test_index_renders_sections_and_lists_only_public(self):
        pub, _, _ = self.create(
            visibility="public", idea="A public garden plan."
        )
        priv, _, _ = self.create(
            visibility="private", idea="A private secret plan."
        )
        status, html, h = self.get("/")
        self.assertEqual(status, 200)
        for sid in INDEX_SECTIONS:
            self.assertIn(f'id="{sid}"', html)
        self.assertIn(pub, html)
        self.assertNotIn(priv, html)
        self.assertNotIn("private secret", html)
        self.assertIn("default-src 'self'", h["Content-Security-Policy"])
        status, body, _ = self.get("/index.json")
        j = json.loads(body)
        self.assertEqual([n["id"] for n in j["nodes"]], [pub])
        # The studio contract keys, exactly; phase B only adds keys.
        self.assertLessEqual(
            {"id", "title", "sources", "answers", "public"}, set(j["nodes"][0])
        )
        self.assertEqual(set(j), {"rev", "nodes", "links"})
        self.assertNotIn(priv, body)

    def test_strip_ok_failing_and_not_configured(self):
        strip = {c["name"]: c for c in page.check_connectors(self.agent)}
        self.assertEqual({c["status"] for c in strip.values()}, {"ok"})
        self.assertIn("$9.87 left", strip["OpenRouter"]["detail"])
        self.world.fail.add("openrouter")
        self.agent.capture.c.connection_id = ""
        strip = {c["name"]: c for c in page.check_connectors(self.agent, max_age=0)}
        self.assertEqual(strip["OpenRouter"]["status"], "failing")
        self.assertEqual(strip["OpenRouter"]["detail"], "HTTP 503")
        self.assertEqual(strip["Firecrawl"]["status"], "not configured")

    def test_open_by_id_redirects_and_bad_ids_404(self):
        aid, _, _ = self.create(visibility="public")
        status, _, h = self.get(
            "/open?id=" + urllib.parse.quote("  " + aid.upper() + " ")
        )
        self.assertEqual((status, h["Location"]), (303, f"/a/{aid}"))
        for bad in [
            "/a/..%2Fstate.json",
            "/a/NOPE",
            "/a/amber-otter-42/../x",
            "/a/x.json",
        ]:
            self.assertEqual(self.get(bad)[0], 404, bad)


class KeyRoutes(ServerCase):
    def matrix(self, visibility):
        aid, ok, ck = self.create(visibility=visibility)
        out = {}
        for label, hdr in [
            ("none", {}),
            ("wrong", None),
            ("owner", self.key_cookie(aid, ok)),
            ("contributor", self.key_cookie(aid, ck)),
        ]:
            if hdr is None:
                s, _, _ = self.get(f"/a/{aid}?k=not-the-key")
                out["wrong-redirect"] = s
                hdr = {"Cookie": f"pa_{aid}=not-the-key"}
            s, _, _ = self.get(f"/a/{aid}", hdr)
            js, body, _ = self.get(f"/a/{aid}.json", hdr)
            role = json.loads(body)["role"] if js == 200 else None
            out[label] = (s, js, role)
        return aid, out

    def test_private_alembic_needs_a_key_and_hides_without_one(self):
        aid, out = self.matrix("private")
        self.assertEqual(out["none"], (404, 404, None))
        self.assertEqual(out["wrong-redirect"], 404)
        self.assertEqual(out["wrong"], (404, 404, None))
        self.assertEqual(out["owner"], (200, 200, "owner"))
        self.assertEqual(out["contributor"], (200, 200, "contributor"))
        _, body, _ = self.get(f"/a/{aid}")
        self.assertEqual(
            body, self.get("/a/plain-nobody-11")[1]
        )  # same 404 as a missing id
        self.assertEqual(self.get(f"/a/{aid}/events")[0], 404)
        self.assertEqual(
            self.get(f"/a/{aid}/sources/1-example-com-a.html")[0], 404
        )

    def test_public_alembic_shows_to_anyone_as_viewer(self):
        _, out = self.matrix("public")
        self.assertEqual(out["none"], (200, 200, "viewer"))
        self.assertEqual(out["wrong-redirect"], 303)
        self.assertEqual(out["wrong"], (200, 200, "viewer"))
        self.assertEqual(out["owner"], (200, 200, "owner"))
        self.assertEqual(out["contributor"], (200, 200, "contributor"))

    def test_key_cookie_is_httponly_lax_and_scoped(self):
        aid, ok, _ = self.create()
        _, _, h = self.get(f"/a/{aid}?k={ok}")
        c = h["Set-Cookie"]
        self.assertIn(f"pa_{aid}=", c)
        self.assertIn("HttpOnly", c)
        self.assertIn("SameSite=Lax", c)
        self.assertIn("Path=/a", c)

    def test_admin_is_owner_everywhere(self):
        aid, _, _ = self.create()
        _, body, _ = self.get(f"/a/{aid}.json", self.login())
        self.assertEqual(json.loads(body)["role"], "owner")

    def test_json_keeps_every_contract_key_and_no_key(self):
        aid, ok, ck = self.create(visibility="public")
        cookie = self.key_cookie(aid, ok)
        _, body, _ = self.get(f"/a/{aid}.json", cookie)
        j = json.loads(body)
        self.assertLessEqual(JSON_KEYS, set(j))
        self.assertLessEqual({"text", "created_at"}, set(j["goal"]))
        self.assertLessEqual({"current", "answered", "max", "done"}, set(j["interview"]))
        self.assertLessEqual({"qid", "text", "options", "pick", "why", "status", "history"}, set(j["interview"]["current"]))
        self.assertLessEqual({"version", "text", "changed_since_prev", "graph"}, set(j["plan"]))
        self.assertLessEqual({
                "n",
                "url",
                "title",
                "fetched_at",
                "status",
                "bytes",
                "raw",
                "by",
                "comments",
            }, set(j["sources"][0]))
        self.assertLessEqual({"name", "n", "checkpoint", "at", "current"}, set(j["versions"][0]))
        self.assertLessEqual({"sources", "answers"}, set(j["counts"]))
        self.assertNotIn(ok, body)
        self.assertNotIn(ck, body)

    def test_keys_shown_once_on_the_first_owner_visit(self):
        aid, ok, ck = self.create()
        cookie = self.key_cookie(aid, ok)
        _, html1, h = self.get(f"/a/{aid}", cookie)
        self.assertIn(ok, html1)
        self.assertIn(ck, html1)
        self.assertEqual(h.get("Cache-Control"), "no-store")
        _, html2, _ = self.get(f"/a/{aid}", cookie)
        self.assertNotIn(ok, html2)
        self.assertNotIn(ck, html2)


class Create(ServerCase):
    def test_create_on_the_page_is_private_by_default(self):
        status, _, h = self.post(
            "/new",
            {
                "idea": "Learn to bake bread.",
                "links": "https://example.com/bread",
            },
        )
        self.assertEqual(status, 303)
        aid = h["Location"].rsplit("/", 1)[1]
        self.assertEqual(h["Location"], f"/a/{aid}")
        self.assertEqual(self.a(aid)["visibility"], "private")
        cookie = {"Cookie": h["Set-Cookie"].split(";")[0]}
        _, html, _ = self.get(f"/a/{aid}", cookie)
        self.assertIn("Save these links", html)  # keys shown once
        _, body, _ = self.get(f"/a/{aid}.json", cookie)
        self.assertEqual(json.loads(body)["role"], "owner")
        self.assertEqual(self.get(f"/a/{aid}")[0], 404)
        self.assertNotIn(aid, self.get("/index.json")[1])

    def test_create_public_by_choice(self):
        _, _, h = self.post(
            "/new", {"idea": "Open garden.", "visibility": "public"}
        )
        aid = h["Location"].rsplit("/", 1)[1]
        self.assertIn(aid, self.get("/index.json")[1])

    def test_honeypot_creates_nothing(self):
        status, _, _ = self.post(
            "/new", {"idea": "Spam.", "website": "http://spam.example.com"}
        )
        self.assertEqual(status, 303)
        self.assertEqual(self.agent.alembics, {})

    def test_empty_idea_refused(self):
        self.assertEqual(self.post("/new", {"idea": "  "})[0], 400)
        self.assertEqual(self.agent.alembics, {})

    def test_per_ip_cap_uses_the_forwarded_last_hop(self):
        self.agent.cfg.page_goals_per_ip_day = 2
        a = {"X-Forwarded-For": "2001:db8::1, 2001:db8:99::99"}
        b = {"X-Forwarded-For": "2001:db8:2::2"}
        self.assertEqual(self.post("/new", {"idea": "one"}, a)[0], 303)
        self.assertEqual(self.post("/new", {"idea": "two"}, a)[0], 303)
        self.assertEqual(self.post("/new", {"idea": "three"}, a)[0], 429)
        self.assertEqual(self.post("/new", {"idea": "four"}, b)[0], 303)
        self.assertEqual(len(self.agent.alembics), 3)
        self.assertNotIn("2001:db8", self.all_data_text())

    def test_global_daily_cap(self):
        self.agent.cfg.goals_per_day = 1
        self.assertEqual(self.post("/new", {"idea": "one"})[0], 303)
        self.assertEqual(
            self.post(
                "/new", {"idea": "two"}, {"X-Forwarded-For": "2001:db8:5::5"}
            )[0],
            429,
        )

    def test_cross_origin_create_refused(self):
        h = {"Origin": "https://evil.example.net"}
        self.assertEqual(self.post("/new", {"idea": "x"}, h)[0], 403)
        h = {"Sec-Fetch-Site": "cross-site"}
        self.assertEqual(self.post("/new", {"idea": "x"}, h)[0], 403)


class Actions(ServerCase):
    def test_owner_answers_on_the_page(self):
        aid, ok, ck = self.create()
        qid = self.agent.alembic_json(aid, "owner")["interview"]["current"][
            "qid"
        ]
        cc = self.key_cookie(aid, ck)
        self.assertEqual(
            self.post(f"/a/{aid}/answer", {"qid": qid, "letter": "B"}, cc)[0],
            403,
        )
        oc = self.key_cookie(aid, ok)
        status, _, _ = self.post(
            f"/a/{aid}/answer", {"qid": qid, "letter": "B"}, oc
        )
        self.assertEqual(status, 303)
        j = self.agent.alembic_json(aid, "owner")
        self.assertEqual(j["plan"]["version"], 1)
        self.assertEqual(self.version_names(aid)[-1], f"{aid}-v1-{qid}")
        self.assertEqual(j["interview"]["current"]["qid"], "q2-audience")

    def test_contributor_adds_source_and_detail_viewer_cannot(self):
        aid, _, ck = self.create(visibility="public")
        self.assertEqual(
            self.post(f"/a/{aid}/detail", {"text": "hi", "by": "Sam"})[0], 403
        )
        cc = self.key_cookie(aid, ck)
        self.assertEqual(
            self.post(
                f"/a/{aid}/source",
                {"url": "https://example.net/x", "by": "Sam"},
                cc,
            )[0],
            303,
        )
        self.assertEqual(
            self.post(
                f"/a/{aid}/detail", {"text": "Full sun.", "by": "Kim"}, cc
            )[0],
            303,
        )
        j = self.agent.alembic_json(aid, "viewer")
        self.assertEqual(j["sources"][-1]["url"], "https://example.net/x")
        self.assertEqual(j["details"][0]["text"], "Full sun.")
        self.assertEqual(
            self.post(f"/a/{aid}/settings", {"visibility": "private"}, cc)[0],
            403,
        )

    def test_owner_settings_and_restore(self):
        aid, ok, _ = self.create(visibility="public")
        oc = self.key_cookie(aid, ok)
        self.answer(aid, letter="B")
        self.assertEqual(
            self.post(f"/a/{aid}/settings", {"visibility": "private"}, oc)[0],
            303,
        )
        self.assertEqual(self.get(f"/a/{aid}.json")[0], 404)
        self.assertEqual(self.post(f"/a/{aid}/restore", {"n": "0"}, oc)[0], 303)
        self.assertEqual(
            self.agent.alembic_json(aid, "owner")["plan"]["version"], 0
        )

    def test_cross_origin_action_refused(self):
        aid, ok, _ = self.create()
        oc = self.key_cookie(aid, ok)
        h = dict(oc, Origin="https://evil.example.net")
        self.assertEqual(
            self.post(f"/a/{aid}/detail", {"text": "x"}, h)[0], 403
        )

    def test_whole_sprite_restore_is_admin_only(self):
        aid, ok, _ = self.create()
        cid = self.a(aid)["versions"][0]["checkpoint"]
        oc = self.key_cookie(aid, ok)
        self.assertEqual(
            self.post("/admin/restore", {"checkpoint_id": cid}, oc)[0], 403
        )
        self.assertEqual(
            self.post("/admin/restore", {"checkpoint_id": cid}, self.login())[
                0
            ],
            303,
        )

    def test_new_contributor_link_is_shown_once_as_html(self):
        aid, ok, ck = self.create()
        oc = self.key_cookie(aid, ok)
        status, html, h = self.post(f"/a/{aid}/contributor-key", {}, oc)
        self.assertEqual(status, 200)
        self.assertTrue(h["Content-Type"].startswith("text/html"))
        self.assertIsNone(self.agent.role(aid, ck))
        self.assertIn(f"/a/{aid}?k=", html)


class Sse(ServerCase):
    def read_until(self, sock, needle, timeout=5):
        sock.settimeout(timeout)
        buf = b""
        end = time.time() + timeout
        while needle not in buf and time.time() < end:
            chunk = sock.recv(4096)
            if not chunk:
                break
            buf += chunk
        return buf.decode()

    def test_stream_emits_a_new_rev_after_a_change(self):
        aid, _, _ = self.create(visibility="public")
        rev0 = self.a(aid)["rev"]
        s = socket.create_connection(("127.0.0.1", self.port))
        s.sendall(
            f"GET /a/{aid}/events HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode()
        )
        head = self.read_until(s, b": open")
        self.assertIn("text/event-stream", head)
        self.agent.add_detail(aid, "A new note.", by="Sam")
        body = self.read_until(s, b"event: update")
        s.close()
        self.assertIn("event: update", body)
        data = json.loads(body.split("data: ", 1)[1].split("\n", 1)[0])
        self.assertGreater(data["rev"], rev0)
        self.assertIn("detail", data["kinds"])

    def test_index_stream_and_stream_cap(self):
        self.agent.bus.streams = threading.BoundedSemaphore(1)
        s = socket.create_connection(("127.0.0.1", self.port))
        s.sendall(b"GET /events HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        self.read_until(s, b": open")
        self.assertEqual(self.get("/events")[0], 503)  # the cap holds
        self.create(visibility="public", links=[])
        body = self.read_until(s, b"event: update")
        s.close()
        self.assertIn('"rev"', body)


class RawCaptures(ServerCase):
    def test_raw_source_is_served_sandboxed_as_text(self):
        aid, _, _ = self.create(visibility="public")
        status, body, h = self.get(f"/a/{aid}/sources/1-example-com-a.html")
        self.assertEqual(status, 200)
        self.assertTrue(h["Content-Type"].startswith("text/plain"))
        self.assertIn("sandbox", h["Content-Security-Policy"])
        self.assertIn("<script>", body)
        self.assertEqual(self.get(f"/a/{aid}/sources/..%2Fstate.json")[0], 404)
        self.assertEqual(self.get(f"/a/{aid}/sources/state.json")[0], 404)


class Webhook(ServerCase):
    def wait_for_alembic(self):
        for _ in range(50):
            if self.agent.alembics:
                return
            time.sleep(0.1)

    def test_doorbell_mode_ignores_body_and_polls(self):
        self.world.deliver(
            ALLOWED, "Goal: doorbell", "Plan it. https://example.com/a"
        )
        forged = json.dumps(
            {
                "event_type": "message.received",
                "message": {"from": "x@example.org"},
            }
        ).encode()
        status, _, _ = self.post(
            "/webhook/agentmail",
            raw=forged,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 202)
        self.wait_for_alembic()
        self.assertEqual(
            [a["title"] for a in self.agent.alembics.values()],
            ["Goal: doorbell"],
        )

    def test_signed_mode(self):
        import base64
        import os

        secret = "whsec_" + base64.b64encode(os.urandom(24)).decode()
        self.app.cfg.agentmail_webhook_secret = secret
        body = json.dumps(
            {
                "type": "event",
                "event_type": "message.received",
                "event_id": "e1",
                "message": {
                    "message_id": "<w1@example.com>",
                    "from": ALLOWED,
                    "subject": "Goal: signed",
                    "text": "Go.",
                    "labels": ["received"],
                    "authentication_results": {"dmarc": "pass"},
                },
            }
        ).encode()
        ts = int(time.time())
        bad = {
            "svix-id": "msg_1",
            "svix-timestamp": str(ts),
            "svix-signature": "v1,AAAA",
        }
        self.assertEqual(
            self.post("/webhook/agentmail", raw=body, headers=bad)[0], 400
        )
        good = dict(
            bad, **{"svix-signature": mail.svix_sign(secret, "msg_1", ts, body)}
        )
        self.assertEqual(
            self.post("/webhook/agentmail", raw=body, headers=good)[0], 204
        )
        self.wait_for_alembic()
        self.assertEqual(
            [a["title"] for a in self.agent.alembics.values()], ["Goal: signed"]
        )


class ViewerHint(ServerCase):
    """Zig 11-29: a visitor must see how notes get onto an Alembic."""

    def test_viewer_sees_the_hint_and_no_forms(self):
        aid, _okey, _ckey = self.create(visibility="public")
        status, html, _ = self.get(f"/a/{aid}")
        self.assertEqual(status, 200)
        self.assertIn("pa-viewer-hint", html)
        self.assertIn('href="/#start"', html)
        self.assertNotIn("Add a note", html)

    def test_owner_sees_the_forms_and_no_hint(self):
        aid, okey, _ckey = self.create(visibility="public")
        status, html, _ = self.get(f"/a/{aid}", {"Cookie": f"pa_{aid}={okey}"})
        self.assertEqual(status, 200)
        self.assertIn("Add a note", html)
        self.assertNotIn("pa-viewer-hint", html)


class TryItYourself(ServerCase):
    """Zig 11-29: any visitor can copy a PUBLIC Alembic into their own."""

    def test_viewer_copies_a_public_alembic_into_a_private_one(self):
        aid, _, _ = self.create(visibility="public")
        status, html, _ = self.get(f"/a/{aid}")
        self.assertIn("Try this one yourself", html)
        status, html, _ = self.follow(self.post(f"/a/{aid}/copy", {"at": "current"}))
        self.assertEqual(status, 200, html[:200])
        new = [n for n in self.agent.alembics if n != aid]
        self.assertEqual(len(new), 1)
        self.assertEqual(self.agent.alembics[new[0]]["visibility"], "private")
        self.assertIn(f"/a/{new[0]}?k=", html)  # its links, shown once

    def test_viewer_cannot_copy_a_private_alembic(self):
        aid, _, _ = self.create(visibility="private")
        status, _, _ = self.post(f"/a/{aid}/copy", {"at": "current"})
        self.assertEqual(status, 404)
        self.assertEqual(list(self.agent.alembics), [aid])

    def test_visitor_copies_share_the_daily_create_cap(self):
        self.agent.cfg.page_goals_per_ip_day = 1
        aid, _, _ = self.create(visibility="public")
        self.assertEqual(self.post(f"/a/{aid}/copy", {"at": "current"})[0], 303)
        self.assertEqual(self.post(f"/a/{aid}/copy", {"at": "current"})[0], 429)

    def test_a_locked_public_alembic_can_be_copied(self):
        aid, _, _ = self.create(visibility="public")
        self.agent.set_locked(aid, True)
        self.assertEqual(self.post(f"/a/{aid}/copy", {"at": "current"})[0], 303)

    def test_owner_still_sees_make_a_private_copy(self):
        aid, okey, _ = self.create(visibility="public")
        _, html, _ = self.get(f"/a/{aid}", {"Cookie": f"pa_{aid}={okey}"})
        self.assertIn("Make a private copy", html)


class BrowserFormOrigin(ServerCase):
    """Seen live 11-29: the Start form failed with "cross-origin POST refused".
    Our pages send Referrer-Policy: no-referrer, so a browser's plain form
    POST carries Origin: null; Sec-Fetch-Site decides."""

    def test_browser_form_post_from_our_page_is_accepted(self):
        h = {"Origin": "null", "Sec-Fetch-Site": "same-origin"}
        status, body, _ = self.post("/new", {"idea": "Plan a picnic."}, h)
        self.assertEqual(status, 303, body[:120])

    def test_null_origin_without_fetch_metadata_is_refused(self):
        status, _, _ = self.post("/new", {"idea": "x"}, {"Origin": "null"})
        self.assertEqual(status, 403)

    def test_null_origin_from_another_site_is_refused(self):
        for site in ("cross-site", "same-site", "none"):
            h = {"Origin": "null", "Sec-Fetch-Site": site}
            status, _, _ = self.post("/new", {"idea": "x"}, h)
            self.assertEqual(status, 403, site)

    def test_a_foreign_origin_is_still_refused(self):
        h = {"Origin": "https://evil.example.net", "Sec-Fetch-Site": "cross-site"}
        status, _, _ = self.post("/new", {"idea": "x"}, h)
        self.assertEqual(status, 403)


class LastMile(ServerCase):
    """Zig 11-29: favicon, link previews, a 404 page."""

    def setUp(self):
        super().setUp()
        from pocket_alembic import page

        page.PUBLIC_URL = "https://alembic.example.com/"
        self.addCleanup(setattr, page, "PUBLIC_URL", "")

    def test_index_carries_icons_and_absolute_preview_tags(self):
        _, html, _ = self.get("/")
        for tag in (
            '<link rel="icon" href="/favicon.ico"',
            'rel="apple-touch-icon"',
            '<meta name="theme-color"',
            '<meta name="description"',
            'property="og:image" content="https://alembic.example.com/og.png"',
            'property="og:url" content="https://alembic.example.com/"',
            'name="twitter:card" content="summary_large_image"',
        ):
            self.assertIn(tag, html)

    def test_public_alembic_names_itself_private_does_not(self):
        pub, _, _ = self.create(idea="Plan a public picnic.", visibility="public")
        priv, okey, _ = self.create(idea="Plan a secret party.", visibility="private")
        _, html, _ = self.get(f"/a/{pub}")
        self.assertIn(f'og:url" content="https://alembic.example.com/a/{pub}"', html)
        title = self.agent.alembics[priv]["title"]
        _, html, _ = self.get(f"/a/{priv}", {"Cookie": f"pa_{priv}={okey}"})
        self.assertNotIn(f'og:title" content="{title}', html)
        head = html.split("</head>")[0]
        self.assertNotIn(f"/a/{priv}", head)

    def test_brand_files_answer_with_their_types(self):
        for path, ctype in (
            ("/favicon.ico", "image/x-icon"),
            ("/favicon.svg", "image/svg+xml"),
            ("/apple-touch-icon.png", "image/png"),
            ("/og.png", "image/png"),
        ):
            with urllib.request.urlopen(self.url + path, timeout=20) as r:
                self.assertEqual(r.status, 200, path)
                self.assertEqual(r.headers.get("Content-Type"), ctype, path)
                self.assertGreater(len(r.read()), 100, path)

    def test_not_found_is_a_page_and_the_same_for_private(self):
        priv, _, _ = self.create(visibility="private")
        s1, b1, h1 = self.get("/a/plain-fox-11")
        s2, b2, _ = self.get(f"/a/{priv}")
        self.assertEqual((s1, s2), (404, 404))
        self.assertIn("text/html", h1.get("Content-Type", ""))
        self.assertEqual(b1, b2)


class CapMessages(ServerCase):
    """Lab 11-29: the copy route's cap message read like the global cap."""

    def test_copy_over_the_per_visitor_cap_names_the_visitor_share(self):
        self.agent.cfg.page_goals_per_ip_day = 0
        aid, _, _ = self.create(visibility="public")
        status, html, _ = self.post(f"/a/{aid}/copy", {"at": "current"})
        self.assertEqual(status, 429)
        self.assertIn("from this network", html)

    def test_global_cap_says_the_sprite_limit(self):
        self.agent.cfg.goals_per_day = 0
        status, html, _ = self.post("/new", {"idea": "Plan a picnic."})
        self.assertEqual(status, 429)
        self.assertIn("This Sprite has made today", html)


class HoneyCraneFixes(ServerCase):
    """Zig 11-29 (honey-crane-45): the model took 'Alembic' for a flask;
    no-sources Alembics got a strange first question; no copy button; the
    retry button said 'Saved' and did nothing visible."""

    def test_every_prompt_defines_the_app(self):
        from pocket_alembic.model import load_prompt

        for name in ("plan", "question", "reread"):
            text = load_prompt(name, goal="Plan a picnic.")
            self.assertIn("ABOUT THIS APP", text, name)
            self.assertIn("NOT a distilling flask", text, name)

    def test_question_prompt_says_no_sources_yet(self):
        seen = []
        orig = self.agent.model.complete

        def spy(prompt, **kw):
            seen.append(prompt)
            return orig(prompt, **kw)

        self.agent.model.complete = spy
        self.create(idea="Plan a picnic.", links=[])
        qs = [p for p in seen if p.startswith("TASK: question")]
        self.assertTrue(qs, "no question prompt was sent")
        self.assertIn("SOURCES CAPTURED SO FAR:\n(no sources)", qs[0])

    def test_featured_card_shows_the_public_self_seed_only(self):
        from pocket_alembic import page

        aid, _, _ = self.create(visibility="public")
        _, html, _ = self.get("/")
        self.assertNotIn('id="featured"', html)
        self.agent.alembics[aid]["seed_id"] = page.FEATURED_SEED
        _, html, _ = self.get("/")
        self.assertIn('id="featured"', html)
        self.assertIn(f'href="/a/{aid}"', html)
        self.agent.alembics[aid]["visibility"] = "private"
        _, html, _ = self.get("/")
        self.assertNotIn('id="featured"', html)

    def test_shown_keys_have_copy_buttons(self):
        aid, _, _ = self.create(visibility="public")
        status, html, _ = self.follow(self.post(f"/a/{aid}/copy", {"at": "current"}))
        self.assertEqual(status, 200)
        self.assertEqual(html.count('class="pa-btn pa-small pa-copy-key"'), 2)

    def test_stuck_is_in_the_json_and_retry_says_what_it_did(self):
        aid, _okey, _ = self.create(visibility="public")
        self.assertIsNone(self.agent.alembic_json(aid, "owner")["stuck"])
        self.agent.alembics[aid]["stuck"] = "plan"
        self.assertEqual(self.agent.alembic_json(aid, "owner")["stuck"], "plan")
        self.agent.retry(aid)
        texts = [e["text"] for e in self.agent.g.get("events", [])] + [
            e["text"] for e in self.agent.alembics[aid].get("events", [])
        ]
        self.assertTrue(any("retried the stuck step plan" in t for t in texts), texts[-3:])


class RandomizeAndTour(ServerCase):
    """Zig 11-29: "random, random, random" and a guided tour for the owner."""

    def test_start_form_has_randomize_and_the_links_hint(self):
        _, html, _ = self.get("/")
        self.assertIn('id="pa-random"', html)
        self.assertIn("Surprise me", html)
        self.assertIn(
            "Add 1-3 links: the Alembic reads them raw and plans from them.",
            html,
        )
        self.assertIn('<script defer src="/static/start.js">', html)
        self.assertIn("Private: only its links open it", html)
        self.assertIn('value="private" checked', html)

    def test_examples_json_is_served_and_each_has_a_goal_and_links(self):
        status, body, h = self.get("/static/examples.json")
        self.assertEqual(status, 200)
        self.assertIn("application/json", h["Content-Type"])
        items = json.loads(body)
        self.assertGreaterEqual(len(items), 12)
        goals = set()
        for x in items:
            self.assertTrue(x["goal"].strip())
            self.assertTrue(x["label"].strip())
            self.assertLessEqual(len(x["goal"]), 400)
            self.assertTrue(2 <= len(x["links"]) <= 3, x["label"])
            for u in x["links"]:
                self.assertTrue(u.startswith("https://"), u)
            goals.add(x["goal"])
        self.assertEqual(len(goals), len(items))

    def test_the_scripts_are_served(self):
        for name in ("start.js", "tour.js"):
            status, body, h = self.get(f"/static/{name}")
            self.assertEqual(status, 200, name)
            self.assertIn("javascript", h["Content-Type"])
            self.assertNotIn("innerHTML", body)

    def test_comment_name_has_a_visible_label_apart_from_the_comment(self):
        # Zig 11-29: "your name" looked like part of the comment box.
        status, body, _ = self.get("/static/pa.js")
        self.assertEqual(status, 200)
        self.assertIn("'Comment as '", body)
        self.assertIn("'pa-comment-name'", body)
        self.assertNotIn("placeholder = 'your name'", body)
        self.assertIn("localStorage.setItem('pa-name'", body)

    def test_source_and_note_forms_remember_the_name_and_a_working_cue_exists(self):
        status, body, _ = self.get("/static/pa.js")
        self.assertEqual(status, 200)
        self.assertIn("f.querySelector('input[name=by]')", body)
        self.assertIn("j.loop && j.loop.working", body)
        self.assertIn("function workingCue(step)", body)

    def test_owner_page_carries_the_tour_and_a_viewer_page_does_not(self):
        aid, okey, _ = self.create(visibility="public")
        _, owner, _ = self.get(f"/a/{aid}", {"Cookie": f"pa_{aid}={okey}"})
        self.assertIn('<script defer src="/static/tour.js">', owner)
        self.assertIn('id="pa-tour-open"', owner)
        _, viewer, _ = self.get(f"/a/{aid}")
        self.assertNotIn("tour.js", viewer)
        self.assertNotIn("pa-tour-open", viewer)

    def test_tour_targets_exist_on_the_owner_page(self):
        aid, okey, _ = self.create(visibility="public")
        _, owner, _ = self.get(f"/a/{aid}", {"Cookie": f"pa_{aid}={okey}"})
        _, js, _ = self.get("/static/tour.js")
        for sec in (
            "sources",
            "interview",
            "comments",
            "transmute",
            "map",
            "eject",
            "versions",
            "settings",
        ):
            self.assertIn(f'id="{sec}"', owner)
            self.assertIn(f"'{sec}'", js)
