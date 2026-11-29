"""First start on a v1 data dir: the one goal becomes one public Alembic,
owned by the Sprite owner (the admin token), mid-interview."""

import json
import os

from tests.util import ALLOWED, AgentCase

V1_STATE = {
    "goal": {
        "subject": "Goal: a personal agent for Hacksgiving",
        "text": "Help me plan a small agent. https://example.com/a",
        "from_addr": ALLOWED,
        "message_id": "<g1@example.com>",
        "received_at": "2026-11-29T05:00:00Z",
        "id": "20261129T050000Z",
        "links": ["https://example.com/a"],
        "status": "interviewing",
    },
    "queue": [],
    "questions": [
        {
            "n": 1,
            "qid": "q1-budget-cap",
            "question": "What is the most you want to spend on this?",
            "options": {"A": "Free tiers only", "B": "Up to $10"},
            "pick": "B",
            "why": "A small cap keeps the test honest.",
            "answer": "Up to $10",
            "answer_letter": "B",
            "answered_at": "2026-11-29T05:10:00Z",
            "sent_message_id": "<s1@example.com>",
        },
        {
            "n": 2,
            "qid": "q2-audience",
            "question": "Who reads the result first?",
            "options": {
                "A": "Only you",
                "B": "A small team",
                "C": "The public",
            },
            "pick": "A",
            "why": "Start private.",
            "answer": None,
            "sent_message_id": "<s2@example.com>",
        },
    ],
    "plan_version": 1,
    "versions": [
        {
            "name": "v0-intake",
            "checkpoint_id": "v3",
            "at": "2026-11-29T05:01:00Z",
        },
        {
            "name": "v1-q1-budget-cap",
            "checkpoint_id": "v4",
            "at": "2026-11-29T05:11:00Z",
        },
    ],
    "pending": [],
    "attempts": 0,
    "stuck": "",
    "pending_checkpoint": None,
    "outbox": [],
    "seen": ["<g1@example.com>", "<a1@example.com>"],
    "refused": 4,
    "capped": 1,
    "goal_counts": {"day": "2026-11-29", "total": 1, "by_sender": {"abc": 1}},
    "events": [
        {"at": "2026-11-29T05:00:00Z", "text": "new goal with 1 link(s)"}
    ],
    "closed": [],
}


class MigrateV1(AgentCase):
    def prepare_data(self, data_dir):
        os.makedirs(os.path.join(data_dir, "sources"))
        os.makedirs(os.path.join(data_dir, "plans"))
        with open(os.path.join(data_dir, "state.json"), "w") as f:
            json.dump(V1_STATE, f)
        with open(
            os.path.join(data_dir, "sources", "1-example-com-a.html"), "w"
        ) as f:
            f.write("<html>raw</html>")
        with open(
            os.path.join(data_dir, "sources", "1-example-com-a.md"), "w"
        ) as f:
            f.write("raw")
        with open(os.path.join(data_dir, "sources", "sources.json"), "w") as f:
            json.dump(
                [
                    {
                        "n": 1,
                        "url": "https://example.com/a",
                        "fetched_at": "2026-11-29T05:00:30Z",
                        "via": "firecrawl",
                        "status": 200,
                        "bytes": 16,
                        "html": "1-example-com-a.html",
                        "md": "1-example-com-a.md",
                    }
                ],
                f,
            )
        for n in (0, 1):
            with open(os.path.join(data_dir, "plans", f"v{n}.md"), "w") as f:
                f.write(f"plan v{n}\n")

    def test_v1_goal_becomes_one_public_admin_owned_alembic(self):
        self.assertEqual(len(self.agent.alembics), 1)
        aid = next(iter(self.agent.alembics))
        a = self.a(aid)
        self.assertEqual(a["visibility"], "public")
        self.assertEqual(self.agent.role(aid, None, admin=True), "owner")
        self.assertEqual(self.agent.role(aid, None), "viewer")
        j = self.agent.alembic_json(aid, "viewer")
        self.assertEqual(j["title"], "Goal: a personal agent for Hacksgiving")
        self.assertEqual(j["stage"], "interview")
        ans = j["interview"]["answered"]
        self.assertEqual(
            [(x["qid"], x["answer_letter"], x["status"]) for x in ans],
            [("q1-budget-cap", "B", "answered")],
        )
        cur = j["interview"]["current"]
        self.assertEqual((cur["qid"], cur["status"]), ("q2-audience", "open"))
        self.assertEqual(len(cur["options"]), 3)
        self.assertEqual(j["plan"]["version"], 1)
        self.assertEqual(j["plan"]["text"], "plan v1\n")
        self.assertEqual(
            [(v["name"], v["checkpoint"]) for v in j["versions"]],
            [(f"{aid}-v0-intake", "v3"), (f"{aid}-v1-q1-budget-cap", "v4")],
        )
        self.assertEqual(
            j["sources"][0]["raw"]["html"],
            f"/a/{aid}/sources/1-example-com-a.html",
        )
        self.assertNotIn(ALLOWED, self.all_data_text())
        # Mail already read stays read; counts carry over.
        self.assertIn("<a1@example.com>", self.agent.g["seen"])
        self.assertEqual(self.agent.g["refused"], 4)
        self.assertFalse(
            os.path.exists(os.path.join(self.cfg.data_dir, "state.json"))
        )

    def test_migrated_alembic_takes_an_answer_and_restores(self):
        aid = next(iter(self.agent.alembics))
        self.answer(aid, letter="A")
        j = self.agent.alembic_json(aid, "owner")
        self.assertEqual(j["plan"]["version"], 2)
        self.assertEqual(j["versions"][-1]["name"], f"{aid}-v2-q2-audience")
        self.agent.restore(aid, 0)
        j = self.agent.alembic_json(aid, "owner")
        self.assertEqual(j["plan"]["version"], 0)
        self.assertEqual(j["interview"]["answered"], [])
        self.assertEqual(j["interview"]["current"]["qid"], "q1-budget-cap")

    def test_migration_runs_once(self):
        from pocket_alembic.__main__ import build

        again = build(self.cfg, page_url="https://alembic.example.com/")
        self.assertEqual(list(again.alembics), list(self.agent.alembics))
