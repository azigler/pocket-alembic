"""The agent core: capture, the on-page interview, checkpoints, restore,
contributors, keys. Rev 2 (2026-11-29): the interview moved from mail to
the page and every goal is its own Alembic; these tests were written red
against v1 first."""

import os
import unittest
from typing import ClassVar

from pocket_alembic.agent import parse_answer, validate_question
from pocket_alembic.ids import valid_id

from tests.util import AgentCase


def read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


class Capture(AgentCase):
    def test_capture_writes_raw_files_and_index(self):
        aid, _, _ = self.create()
        srcs = self.agent.alembic_json(aid, "owner")["sources"]
        self.assertEqual(
            [s["url"] for s in srcs],
            ["https://example.com/a", "https://example.org/b"],
        )
        first = srcs[0]
        self.assertEqual(
            first["raw"]["html"], f"/a/{aid}/sources/1-example-com-a.html"
        )
        self.assertRegex(
            first["fetched_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$"
        )
        self.assertEqual(first["status"], 200)
        self.assertEqual(first["comments"], [])
        raw = read_bytes(
            os.path.join(self.agent.sources_dir(aid), "1-example-com-a.html")
        )
        self.assertEqual(first["bytes"], len(raw))
        self.assertIn(b"<script>", raw)  # raw means raw

    def test_failed_capture_is_recorded_not_faked(self):
        self.world.fail.add("firecrawl")
        aid, _, _ = self.create()
        srcs = self.agent.alembic_json(aid, "owner")["sources"]
        self.assertTrue(all(str(s["status"]).startswith("error") for s in srcs))
        self.assertTrue(all(s["bytes"] == 0 for s in srcs))


class Ids(AgentCase):
    def test_ids_are_readable_unique_and_url_safe(self):
        ids = {self.create(links=[])[0] for _ in range(5)}
        self.assertEqual(len(ids), 5)
        for aid in ids:
            self.assertTrue(valid_id(aid), aid)
        self.assertFalse(valid_id("../state"))
        self.assertFalse(valid_id("amber-otter-42/x"))


class Interview(AgentCase):
    def test_answer_gives_plan_checkpoint_then_next_question(self):
        aid, _, _ = self.create()
        j = self.agent.alembic_json(aid, "owner")
        self.assertEqual(j["stage"], "interview")
        self.assertEqual(j["plan"]["version"], 0)
        cur = j["interview"]["current"]
        self.assertEqual(cur["qid"], "q1-budget-cap")
        self.assertEqual(
            cur["options"][0], {"letter": "A", "text": "Free tiers only"}
        )
        self.assertEqual(cur["pick"], "B")
        self.assertEqual(cur["status"], "open")
        self.assertEqual(cur["history"], [])
        self.answer(aid, letter="B")
        j = self.agent.alembic_json(aid, "owner")
        self.assertEqual(j["plan"]["version"], 1)
        self.assertIn(
            "Apply the decision: option B: Up to $10.", j["plan"]["text"]
        )
        self.assertIn("+", j["plan"]["changed_since_prev"])
        a1 = j["interview"]["answered"][0]
        self.assertEqual(
            (a1["answer_letter"], a1["answer"]), ("B", "Up to $10")
        )
        self.assertEqual(a1["status"], "answered")
        self.assertEqual(j["interview"]["current"]["qid"], "q2-audience")
        self.assertEqual(
            self.version_names(aid),
            [f"{aid}-v0-intake", f"{aid}-v1-q1-budget-cap"],
        )
        comments = [c["comment"] for c in self.agent.cp.list()]
        self.assertTrue(
            any(c.startswith(f"{aid}-v1-q1-budget-cap #") for c in comments)
        )
        v = j["versions"]
        self.assertEqual([x["n"] for x in v], [0, 1])
        self.assertTrue(v[-1]["current"])
        self.assertTrue(v[-1]["checkpoint"])

    def test_free_text_answer_and_wrong_qid(self):
        aid, _, _ = self.create()
        with self.assertRaises(ValueError):
            self.agent.answer(aid, "q9-nope", letter="A")
        self.answer(aid, text="About twenty dollars, no more.")
        a1 = self.agent.alembic_json(aid, "owner")["interview"]["answered"][0]
        self.assertIsNone(a1["answer_letter"])
        self.assertEqual(a1["answer"], "About twenty dollars, no more.")

    def test_interview_ends_plan_ready_stage_map_no_mail(self):
        aid, _, _ = self.create()
        for letter in ("B", "A", "A"):
            self.answer(aid, letter=letter)
        j = self.agent.alembic_json(aid, "owner")
        self.assertTrue(j["interview"]["done"])
        self.assertIsNone(j["interview"]["current"])
        self.assertEqual(j["interview"]["max"], 3)
        self.assertEqual(j["stage"], "map")
        self.assertEqual(j["plan"]["version"], 3)
        g = j["plan"]["graph"]
        self.assertTrue(g["nodes"])
        for n in g["nodes"]:
            self.assertLessEqual(
                {"id", "label", "done", "check", "sources", "group"}, set(n)
            )
            self.assertTrue(n["check"])
        self.assertEqual(g["nodes"][0]["sources"], ["https://example.com/a"])
        self.assertTrue(g["edges"])
        self.assertEqual(self.world.sent, [])  # no mail from a page Alembic

    def test_locked_refuses_answers_and_contributions(self):
        aid, _, _ = self.create()
        self.agent.set_locked(aid, True)
        self.assertEqual(
            self.agent.alembic_json(aid, "owner")["stage"], "locked"
        )
        with self.assertRaises(PermissionError):
            self.answer(aid, letter="A")
        with self.assertRaises(PermissionError):
            self.agent.add_detail(aid, "late note", by="Sam")
        self.agent.set_locked(aid, False)
        self.assertEqual(
            self.agent.alembic_json(aid, "owner")["stage"], "interview"
        )

    def test_parse_answer(self):
        opts = {"A": "one", "B": "two"}
        self.assertEqual(parse_answer("b)", opts, "A"), ("B", "two"))
        self.assertEqual(parse_answer("Option A", opts, "B"), ("A", "one"))
        self.assertEqual(
            parse_answer("A lot of it depends", opts, "B"),
            (None, "A lot of it depends"),
        )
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


class Contributors(AgentCase):
    def test_contributor_source_is_captured_raw_and_feeds_next_plan(self):
        aid, _, _ = self.create()
        self.agent.add_source(aid, "https://example.net/extra", by="Sam")
        j = self.agent.alembic_json(aid, "contributor")
        s3 = j["sources"][-1]
        self.assertEqual((s3["n"], s3["by"], s3["status"]), (3, "Sam", 200))
        raw = read_bytes(
            os.path.join(
                self.agent.sources_dir(aid), "3-example-net-extra.html"
            )
        )
        self.assertIn(b"https://example.net/extra", raw)
        self.assertNotIn("example.net/extra", j["plan"]["text"])  # not yet
        self.agent.add_detail(aid, "The plot gets full sun.", by="Kim")
        self.answer(aid, letter="B")
        plan = self.agent.alembic_json(aid, "owner")["plan"]["text"]
        self.assertIn("[S3] https://example.net/extra", plan)
        self.assertIn("Note from Kim", plan)
        self.assertEqual(
            self.agent.alembic_json(aid, "viewer")["contributors"],
            ["Sam", "Kim"],
        )

    def test_bad_source_url_refused(self):
        aid, _, _ = self.create(links=[])
        for bad in [
            "javascript:alert(1)",
            "ftp://example.com/x",
            "",
            "x" * 3000,
        ]:
            with self.assertRaises(ValueError):
                self.agent.add_source(aid, bad, by="Sam")


class Keys(AgentCase):
    def test_roles_by_key_and_admin(self):
        aid, ok, ck = self.create(visibility="private")
        self.assertEqual(self.agent.role(aid, ok), "owner")
        self.assertEqual(self.agent.role(aid, ck), "contributor")
        self.assertIsNone(self.agent.role(aid, "wrong-key"))
        self.assertIsNone(self.agent.role(aid, None))
        self.assertEqual(self.agent.role(aid, None, admin=True), "owner")
        self.agent.set_visibility(aid, "public")
        self.assertEqual(self.agent.role(aid, None), "viewer")
        self.assertEqual(self.agent.role(aid, "wrong-key"), "viewer")

    def test_keys_are_not_stored_raw(self):
        _, ok, ck = self.create()
        text = self.all_data_text()
        self.assertNotIn(ok, text)
        self.assertNotIn(ck, text)

    def test_keys_revealed_once_with_the_owner_key(self):
        aid, ok, ck = self.create()
        self.assertIsNone(self.agent.reveal_keys(aid, ck))
        self.assertEqual(self.agent.reveal_keys(aid, ok), (ok, ck))
        self.assertIsNone(self.agent.reveal_keys(aid, ok))

    def test_new_contributor_key_replaces_the_old(self):
        aid, _, ck = self.create()
        ck2 = self.agent.rotate_contributor(aid)
        self.assertEqual(self.agent.role(aid, ck2), "contributor")
        self.assertIsNone(self.agent.role(aid, ck))

    def test_no_key_in_json_or_events(self):
        aid, ok, ck = self.create(visibility="public")
        self.answer(aid, letter="B")
        blob = (
            repr(self.agent.alembic_json(aid, "owner"))
            + repr(self.agent.index_json())
            + repr(self.agent.events)
            + repr(self.a(aid).get("events"))
        )
        self.assertNotIn(ok, blob)
        self.assertNotIn(ck, blob)


class Restore(AgentCase):
    def test_per_alembic_restore_leaves_another_untouched(self):
        a1, _, _ = self.create()
        a2, _, _ = self.create()
        self.answer(a1, letter="B")
        self.answer(a1, letter="A")
        self.answer(a2, letter="C")
        before2 = self.agent.alembic_json(a2, "owner")
        cps_before = len(self.agent.cp.list())
        self.agent.restore(a1, 1)
        j1 = self.agent.alembic_json(a1, "owner")
        self.assertEqual(j1["plan"]["version"], 1)
        self.assertEqual(len(j1["interview"]["answered"]), 1)
        self.assertEqual(
            j1["interview"]["current"]["qid"], "q2-audience"
        )  # re-asked
        self.assertEqual([v["n"] for v in j1["versions"]], [0, 1])
        after2 = self.agent.alembic_json(a2, "owner")
        for k in ("plan", "interview", "versions", "sources"):
            self.assertEqual(before2[k], after2[k], k)
        # One Alembic's restore never rewinds the whole Sprite.
        self.assertEqual(len(self.agent.cp.list()), cps_before)

    def test_restore_unknown_version_refused(self):
        aid, _, _ = self.create()
        with self.assertRaises(KeyError):
            self.agent.restore(aid, 7)

    def test_whole_sprite_restore_rewinds_every_alembic(self):
        a1, _, _ = self.create()
        cid = self.a(a1)["versions"][-1]["checkpoint"]
        a2, _, _ = self.create()
        self.agent.restore_sprite(cid)
        self.assertIn(a1, self.agent.alembics)
        self.assertNotIn(a2, self.agent.alembics)


class ResumeCheckpoint(AgentCase):
    def test_resume_after_crash_does_not_double_checkpoint(self):
        aid, _, _ = self.create()
        a = self.agent
        with a.lock:
            st = self.a(aid)
            st["pending"] = ["checkpoint"]
            st["versions"].pop()
            name = a.version_name(st)
            st["pending_checkpoint"] = {"name": name, "nonce": "abc123"}
            a.cp.create(f"{name} #abc123")
            a.save_alembic(st)
        before = len(a.cp.list())
        a.run_pending(aid)
        self.assertEqual(len(a.cp.list()), before)
        self.assertEqual(
            self.a(aid)["versions"][-1]["name"], f"{aid}-v0-intake"
        )


class Visibility(AgentCase):
    def test_private_by_default_and_absent_from_index(self):
        priv, _, _ = self.agent.create("secret idea", [], via="page")
        pub, _, _ = self.create(visibility="public", links=[])
        self.assertEqual(self.a(priv)["visibility"], "private")
        ids = [n["id"] for n in self.agent.index_json()["nodes"]]
        self.assertEqual(ids, [pub])
        self.agent.set_visibility(priv, "public")
        ids = {n["id"] for n in self.agent.index_json()["nodes"]}
        self.assertEqual(ids, {pub, priv})

    def test_index_links_alembics_sharing_a_source_domain(self):
        a1, _, _ = self.create(
            visibility="public", links=["https://example.com/a"]
        )
        a2, _, _ = self.create(
            visibility="public", links=["https://example.com/z"]
        )
        self.create(visibility="public", links=["https://example.org/q"])
        links = self.agent.index_json()["links"]
        self.assertEqual(
            [sorted([x["source"], x["target"]]) for x in links],
            [sorted([a1, a2])],
        )


class Stages(AgentCase):
    env_over: ClassVar[dict] = {"ALEMBIC_MAX_QUESTIONS": "1"}

    def test_stage_moves_sources_interview_map(self):
        seen = []
        orig = self.agent._step_ask

        def spy(aid):
            seen.append(self.a(aid)["stage"])
            return orig(aid)

        self.agent._step_ask = spy
        aid, _, _ = self.create()
        self.assertEqual(seen, ["sources"])
        self.assertEqual(self.a(aid)["stage"], "interview")
        self.answer(aid, letter="A")
        self.assertEqual(self.a(aid)["stage"], "map")


if __name__ == "__main__":
    unittest.main()
