import json
import os
import unittest

from pocket_alembic.agent import parse_answer, validate_question
from tests.util import ALLOWED, AgentCase


def read_json(path):
    with open(path) as f:
        return json.load(f)


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


class Capture(AgentCase):
    def test_capture_writes_raw_files_and_index(self):
        self.send_goal()
        src = self.agent.sources_dir
        index = read_json(os.path.join(src, "sources.json"))
        self.assertEqual(
            [x["url"] for x in index],
            ["https://example.com/a", "https://example.org/b"],
        )
        first = index[0]
        self.assertEqual(first["html"], "1-example-com-a.html")
        self.assertRegex(
            first["fetched_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$"
        )
        self.assertEqual(first["status"], 200)
        raw = read_bytes(os.path.join(src, first["html"]))
        self.assertEqual(first["bytes"], len(raw))
        # Raw means raw: the script tag is still there, nothing summarized.
        self.assertIn(b"<script>", raw)
        self.assertIn(b"https://example.com/a", raw)
        self.assertTrue(os.path.exists(os.path.join(src, "1-example-com-a.md")))

    def test_failed_capture_is_recorded_not_faked(self):
        self.world.fail.add("firecrawl")
        self.send_goal()
        index = read_json(os.path.join(self.agent.sources_dir, "sources.json"))
        self.assertTrue(all(x["status"].startswith("error") for x in index))
        self.assertTrue(all(x["bytes"] == 0 for x in index))


class Interview(AgentCase):
    def test_question_answer_next_question(self):
        self.send_goal()
        q1 = self.world.sent[-1]
        self.assertIn("A) Free tiers only", q1["text"])
        self.assertIn("My pick: B.", q1["text"])
        self.answer("B, keep it cheap")
        q = self.agent.state["questions"][0]
        self.assertEqual((q["answer_letter"], q["answer"]), ("B", "Up to $10"))
        self.assertEqual(self.agent.state["plan_version"], 1)
        self.assertIn("Q2", self.world.sent[-1]["subject"])
        self.assertIn(
            "Apply the decision: option B: Up to $10.", self.agent.plan_text(1)
        )

    def test_free_text_and_pick_answers(self):
        self.send_goal()
        self.answer("Honestly about twenty dollars, no more.")
        self.assertIsNone(self.agent.state["questions"][0]["answer_letter"])
        self.answer("yes, your pick")
        q2 = self.agent.state["questions"][1]
        self.assertEqual(q2["answer_letter"], q2["pick"])

    def test_reply_to_an_old_message_is_not_an_answer(self):
        self.send_goal()
        self.world.deliver(
            ALLOWED, "Re: something old", "C", in_reply_to="<nope@example.com>"
        )
        self.agent.poll()
        self.assertIsNone(self.agent.state["questions"][0]["answer"])
        self.assertEqual(self.agent.state["queue"], [])

    def test_parse_answer(self):
        opts = {"A": "one", "B": "two"}
        self.assertEqual(parse_answer("b)", opts, "A"), ("B", "two"))
        self.assertEqual(parse_answer("Option A", opts, "B"), ("A", "one"))
        self.assertEqual(
            parse_answer("A lot of it depends", opts, "B"),
            (None, "A lot of it depends"),
        )
        self.assertEqual(parse_answer("C", opts, "B"), (None, "C"))
        self.assertEqual(parse_answer("ok", opts, "B"), ("B", "two"))

    def test_validate_question_rejects_bad_shapes(self):
        with self.assertRaises(ValueError):
            validate_question({"question": "x", "options": {"A": "only one"}})
        q = validate_question(
            {
                "id": "Big Topic!",
                "question": "x?",
                "options": {"a": "1", "b": "2"},
                "pick": "z",
            }
        )
        self.assertEqual((q["topic"], q["pick"]), ("big-topic", "A"))


class Checkpoints(AgentCase):
    def test_one_checkpoint_per_answer_named_vN_qid(self):
        self.send_goal()
        self.answer("B")
        self.answer("A")
        self.assertEqual(
            self.version_names(),
            ["v0-intake", "v1-q1-budget-cap", "v2-q2-audience"],
        )
        comments = [c["comment"] for c in self.agent.cp.list()]
        self.assertTrue(any(c.startswith("v2-q2-audience #") for c in comments))
        ids = [v["checkpoint_id"] for v in self.agent.state["versions"]]
        self.assertEqual(ids, ["v0", "v1", "v2"])

    def test_resume_after_crash_does_not_double_checkpoint(self):
        self.send_goal()
        # Simulate: the Sprite took the checkpoint, then the process died
        # before recording it.
        a = self.agent
        with a.lock:
            a.state["pending"] = ["checkpoint"]
            a.state["versions"].pop()
            a.state["pending_checkpoint"] = None
            name = a.version_name()
            a.state["pending_checkpoint"] = {"name": name, "nonce": "abc123"}
            a.cp.create(f"{name} #abc123")
            a.save()
        before = len(a.cp.list())
        a.run_pending()
        self.assertEqual(len(a.cp.list()), before)
        self.assertEqual(a.state["versions"][-1]["name"], "v0-intake")

    def test_restore_rewinds_and_reasks(self):
        self.send_goal()
        self.answer("B")
        self.answer("A")
        v1 = next(
            v["checkpoint_id"]
            for v in self.agent.state["versions"]
            if v["name"].startswith("v1-")
        )
        self.agent.request_restore(v1)
        item = next(
            o for o in self.agent.state["outbox"] if o["kind"] == "restore"
        )
        self.assertEqual(item["status"], "pending")  # nothing happened yet
        self.assertEqual(self.agent.state["plan_version"], 2)
        sent_before = len(self.world.sent)
        self.agent.approve(item["id"])
        self.assertEqual(self.agent.state["plan_version"], 1)
        answered = [
            q
            for q in self.agent.state["questions"]
            if q.get("answer") is not None
        ]
        self.assertEqual(len(answered), 1)
        # Q2 is asked again from v1.
        self.assertEqual(len(self.world.sent), sent_before + 1)
        self.assertIn("Q2", self.world.sent[-1]["subject"])
        # The old Q2 answer mail does not count for the new Q2.
        self.agent.poll()
        self.assertIsNone(self.agent.state["questions"][-1]["answer"])


class Approval(AgentCase):
    def finish_interview(self):
        self.send_goal()
        self.answer("B")
        self.answer("A")
        self.answer("A")

    def test_final_mail_waits_for_approval(self):
        self.finish_interview()
        sent = len(self.world.sent)
        self.assertEqual(sent, 3)  # three questions, no final mail yet
        pending = [
            o for o in self.agent.state["outbox"] if o["status"] == "pending"
        ]
        self.assertEqual(len(pending), 1)
        self.assertEqual(
            self.agent.state["goal"]["status"], "awaiting approval"
        )
        self.assertEqual(self.version_names()[-1], "v3-q3-deadline")

    def test_approve_sends_once(self):
        self.finish_interview()
        item = self.agent.state["outbox"][-1]
        self.agent.approve(item["id"])
        self.assertEqual(len(self.world.sent), 4)
        self.assertEqual(self.world.sent[-1]["to"], [ALLOWED])
        self.assertEqual(self.agent.state["goal"]["status"], "closed")
        with self.assertRaises(KeyError):
            self.agent.approve(item["id"])

    def test_edit_then_approve_sends_edited_text(self):
        self.finish_interview()
        item = self.agent.state["outbox"][-1]
        self.agent.edit(item["id"], "Edited by a human.")
        self.assertEqual(len(self.world.sent), 3)
        self.agent.approve(item["id"])
        self.assertEqual(self.world.sent[-1]["text"], "Edited by a human.")

    def test_decline_sends_nothing_and_next_goal_starts(self):
        self.send_goal()
        self.world.deliver(
            ALLOWED, "Second goal", "Plan B. https://example.com/c"
        )
        self.agent.poll()
        self.answer("B")
        self.answer("A")
        self.answer("A")
        item = self.agent.state["outbox"][-1]
        sent = len(self.world.sent)
        self.agent.decline(item["id"])
        self.assertEqual(item["status"], "declined")
        # Nothing sent for the declined mail; the queued goal starts and asks its Q1.
        self.assertEqual(self.agent.state["goal"]["subject"], "Second goal")
        self.assertEqual(len(self.world.sent), sent + 1)
        self.assertIn("Q1", self.world.sent[-1]["subject"])


if __name__ == "__main__":
    unittest.main()
