"""The seed loader (--no-fetch) and the film's ripple run: a private copy
of the coffee-cart seed, a friend's comment, a reopen, a reply, a new plan
over the live stream."""

import json
import os
import re
import socket
import subprocess
import sys
import time
import unittest

from pocket_alembic.seeds import CachedCapture, FakeCapture, load_seeds

from tests.test_page import ServerCase
from tests.util import AgentCase

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SEEDS = os.path.join(ROOT, "seeds", "demo-seeds.json")
ESPRESSO = "https://en.wikipedia.org/wiki/Espresso_machine"


def seeds():
    with open(SEEDS) as f:
        return json.load(f)["seeds"]


def ripple_reply(cid):
    return {
        "replies": [
            {
                "comment": cid,
                "text": "Thanks. That rules out the gas generator, so I reopened IQ-03.",
            }
        ],
        "changes": [
            {
                "op": "reopen",
                "qid": "IQ-03",
                "from": cid,
                "why": "A friend says the market bans generators, so the gas generator answer no longer holds.",
                "question": "The market bans generators. How will the cart make hot water and steam?",
                "options": {
                    "A": "A battery power station with a one-group pump machine",
                    "B": "A lever machine, with a propane kettle for hot water",
                },
                "pick": "A",
                "why_pick": "It keeps drink speed; a 4-hour battery test proves the size.",
            }
        ],
    }


class SeedCase(AgentCase):
    def load(self):
        out = load_seeds(
            seeds(),
            self.cfg.data_dir,
            CachedCapture(FakeCapture()),
            log=lambda *_: None,
        )
        self.agent.adopt_new()
        return {sid: aid for sid, (aid, _) in out.items()}


class Loader(SeedCase):
    def test_loads_all_eight_at_their_stages_idempotently_with_no_model_call(
        self,
    ):
        ids = self.load()
        self.assertEqual(len(ids), 8)
        again = load_seeds(
            seeds(),
            self.cfg.data_dir,
            CachedCapture(FakeCapture()),
            log=lambda *_: None,
        )
        self.assertEqual({s: a for s, (a, _) in again.items()}, ids)
        self.assertEqual({how for _, how in again.values()}, {"kept"})
        self.assertEqual(len(os.listdir(self.agent.alembics_dir)), 8)
        self.assertEqual(self.world.prompts, [])  # no model call at all
        self.agent.resume_all()  # nothing pending: still no model call
        self.assertEqual(self.world.prompts, [])

        j = {
            sid: self.agent.alembic_json(aid, "viewer")
            for sid, aid in ids.items()
        }
        stages = {sid: x["stage"] for sid, x in j.items()}
        self.assertEqual(
            stages,
            {
                "pickup-air-science": "sources",
                "drafty-house-retrofit": "interview",
                "pirate-escape-room": "interview",
                "coffee-cart-launch": "flux",
                "ev-five-parks": "flux",
                "family-photo-rescue": "map",
                "oss-cli-launch": "map",
                "friendsgiving-one-oven": "locked",
            },
        )
        # sources: only sources, no interview, no plan
        s = j["pickup-air-science"]
        self.assertEqual(len(s["sources"]), 6)
        self.assertIsNone(s["interview"]["current"])
        self.assertEqual(s["plan"]["graph"]["nodes"], [])
        self.assertEqual(s["versions"], [])
        # interview: its open question is on the page; no plan
        i = j["drafty-house-retrofit"]
        self.assertEqual(i["interview"]["current"]["qid"], "IQ-04")
        self.assertEqual(i["interview"]["current"]["status"], "open")
        self.assertEqual(len(i["interview"]["answered"]), 3)
        self.assertEqual(i["plan"]["graph"]["nodes"], [])
        # flux: the reopened question and its history
        f = j["coffee-cart-launch"]
        cur = f["interview"]["current"]
        self.assertEqual((cur["qid"], cur["status"]), ("IQ-03", "reopened"))
        self.assertEqual(cur["history"][0]["by_source_url"], ESPRESSO)
        self.assertEqual(f["plan"]["graph"]["nodes"], [])
        self.assertEqual(f["comments"][1]["by"], "Alembic")
        self.assertEqual(f["comments"][1]["reply_to"], f["comments"][0]["id"])
        # map and locked: the graph, valid and in order
        m = j["family-photo-rescue"]
        self.assertEqual(len(m["plan"]["graph"]["nodes"]), 19)
        self.assertEqual(m["plan"]["repairs"], [])
        self.assertEqual(len(m["plan"]["order"]), 19)
        lk = j["friendsgiving-one-oven"]
        self.assertTrue(any(n["done"] for n in lk["plan"]["graph"]["nodes"]))
        self.assertTrue(
            all(v["checkpoint"] == "seeds-loaded" for v in lk["versions"])
        )
        # All public, all on the index, and linked where they share a source.
        idx = self.agent.index_json()
        self.assertEqual(len(idx["nodes"]), 8)
        pairs = {
            frozenset((lk["source"], lk["target"]))
            for lk in idx["links"]
            if lk["kind"] == "source"
        }
        self.assertIn(
            frozenset(
                (ids["coffee-cart-launch"], ids["friendsgiving-one-oven"])
            ),
            pairs,
        )

    def test_restore_on_a_seed_version_reads_its_snapshot(self):
        ids = self.load()
        aid = ids["coffee-cart-launch"]
        v3 = next(v for v in self.a(aid)["versions"] if v["n"] == 3)
        self.assertEqual(v3["name"], f"{aid}-v3-iq-03")
        with open(
            os.path.join(self.agent.snaps_dir(aid), "v3", "state.json")
        ) as f:
            snap = json.load(f)
        iq3 = snap["questions"][2]
        self.assertEqual(
            (iq3["qid"], iq3["status"], iq3["answer"]),
            ("IQ-03", "answered", "Gas inverter generator"),
        )

    def test_the_script_runs_with_no_fetch(self):
        data = os.path.join(self.tmp, "script-data")
        env = dict(os.environ, ALEMBIC_CHECKPOINTS="fake")
        env.pop("ALEMBIC_ENV_FILE", None)
        p = subprocess.run(
            [
                sys.executable,
                os.path.join(ROOT, "scripts", "load-seeds.py"),
                "--no-fetch",
                "--data-dir",
                data,
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("8 new, 0 kept", p.stdout)
        self.assertIn("0 model calls", p.stdout)
        self.assertRegex(p.stdout, r"checkpoint v\d+ = seeds-loaded")
        self.assertEqual(len(os.listdir(os.path.join(data, "alembics"))), 8)


class Ripple(SeedCase):
    def test_private_copy_then_a_friends_comment_reopens_and_replans(self):
        ids = self.load()
        src = ids["coffee-cart-launch"]
        scrapes = sum(
            1 for c in self.world.calls if c[1].endswith("/v2/scrape")
        )
        nid, ok, ck = self.agent.copy_private(src, "before-reopen")
        a = self.a(nid)
        # A new private Alembic, the state before the reopen, no new fetch.
        self.assertEqual(a["visibility"], "private")
        self.assertEqual(a["copied_from"], src)
        self.assertEqual(self.agent.role(nid, ok), "owner")
        self.assertEqual(self.agent.role(nid, ck), "contributor")
        self.assertIsNone(self.agent.role(nid))
        iq3 = next(q for q in a["questions"] if q["qid"] == "IQ-03")
        self.assertEqual(
            (iq3["status"], iq3["answer"], iq3["answer_letter"]),
            ("answered", "Gas inverter generator", "A"),
        )
        self.assertEqual(iq3["text"], "How does the cart get power?")
        self.assertEqual(a["comments"], [])
        self.assertEqual(
            sum(1 for c in self.world.calls if c[1].endswith("/v2/scrape")),
            scrapes,
        )
        self.assertTrue(
            os.path.isfile(
                os.path.join(
                    self.agent.sources_dir(nid), a["sources"][4]["html"]
                )
            )
        )
        self.assertEqual(a["stage"], "map")  # its first plan was drafted
        self.assertEqual(a["plan_version"], 0)
        self.assertNotIn(nid, json.dumps(self.agent.index_json()))

        # The friend comments on the espresso machine source.
        self.world.reread_replies.append(ripple_reply("c1"))
        self.agent.add_comment(
            nid,
            "source:5",
            "the market bans generators",
            "Sam",
            role="contributor",
        )
        j = self.agent.alembic_json(nid, "owner")
        self.assertEqual(j["stage"], "flux")
        cur = j["interview"]["current"]
        self.assertEqual((cur["qid"], cur["status"]), ("IQ-03", "reopened"))
        self.assertTrue(cur["text"].startswith("The market bans generators."))
        h = cur["history"][-1]
        self.assertEqual(h["answer_before"], "A: Gas inverter generator")
        self.assertEqual(h["by_source_url"], ESPRESSO)
        self.assertIn("bans generators", h["why_changed"])
        self.assertEqual(h["by"], "comment by Sam")
        reply = j["sources"][4]["comments"][-1]
        self.assertEqual((reply["by"], reply["reply_to"]), ("Alembic", "c1"))
        self.assertIn("reopened IQ-03", reply["text"])
        self.assertEqual(j["plan"]["version"], 1)  # the loop folded at once
        self.assertEqual(
            j["notifications"]["summary"],
            "3 new: 1 comment, 1 agent reply, 1 question change",
        )
        self.assertIn("plan", self.agent.bus.kinds_since(nid, 0))


class RippleLive(ServerCase):
    def test_the_ripple_arrives_over_the_live_stream(self):
        out = load_seeds(
            seeds(),
            self.cfg.data_dir,
            CachedCapture(FakeCapture()),
            log=lambda *_: None,
        )
        src = out["coffee-cart-launch"][0]
        admin = {"Cookie": f"alembic_admin={self.app.cookie_value()}"}
        resp = self.post(f"/a/{src}/copy", {"at": "before-reopen"}, admin)
        h = resp[2]
        status, html, _ = self.follow(resp)
        self.assertEqual(status, 200)
        nid, _ok = re.search(
            r"/a/([a-z]+-[a-z]+-\d+)\?k=([A-Za-z0-9_-]+)", html
        ).groups()
        self.assertIn(f"pa_{nid}=", h["Set-Cookie"])
        ck = re.findall(rf"/a/{nid}\?k=([A-Za-z0-9_-]+)", html)[1]
        friend = self.key_cookie(nid, ck)
        s = socket.create_connection(("127.0.0.1", self.port))
        s.sendall(
            f"GET /a/{nid}/events HTTP/1.1\r\nHost: 127.0.0.1\r\nCookie: {friend['Cookie']}\r\n\r\n".encode()
        )
        s.settimeout(5)
        buf = b""
        while b": open" not in buf:
            buf += s.recv(4096)
        self.world.reread_replies.append(ripple_reply("c1"))
        status, body, _ = self.post(
            f"/a/{nid}/comment",
            {
                "on": "source:5",
                "text": "the market bans generators",
                "by": "Sam",
            },
            dict(friend, **{"X-PA-Fetch": "1"}),
        )
        self.assertEqual(status, 204, body)
        end = time.time() + 5
        while b'"plan"' not in buf and time.time() < end:
            buf += s.recv(4096)
        s.close()
        self.assertIn(b"event: update", buf)
        self.assertIn(b'"plan"', buf)
        _, body, _ = self.get(f"/a/{nid}.json", friend)
        self.assertEqual(json.loads(body)["stage"], "flux")


class Paced(unittest.TestCase):
    """Seen live 2026-11-29: Firecrawl answered 429 to a burst of seed scrapes."""

    def test_429_is_retried_with_backoff_then_succeeds(self):
        from pocket_alembic.gateway import GatewayError
        from pocket_alembic.seeds import PacedCapture

        calls, waits = [], []

        class Flaky:
            def scrape(self, url):
                calls.append(url)
                if len(calls) <= 2:
                    raise GatewayError(429, "rate limited", url)
                return {"rawHtml": "<p>ok</p>", "markdown": "ok", "metadata": {}}

        cap = PacedCapture(Flaky(), pace=0, backoff=(1, 2, 3), sleep=waits.append)
        self.assertEqual(cap.scrape("https://example.com/a")["markdown"], "ok")
        self.assertEqual(waits, [1, 2])
        self.assertEqual(cap.retries, 2)

    def test_other_errors_and_exhausted_retries_raise(self):
        from pocket_alembic.gateway import GatewayError
        from pocket_alembic.seeds import PacedCapture

        class Always:
            def __init__(self, status):
                self.status = status

            def scrape(self, url):
                raise GatewayError(self.status, "no", url)

        with self.assertRaises(GatewayError):
            PacedCapture(Always(500), pace=0, sleep=lambda s: None).scrape("u")
        with self.assertRaises(GatewayError):
            PacedCapture(Always(429), pace=0, backoff=(1,), sleep=lambda s: None).scrape("u")

