"""Fixes from the fifth review: prompt expansion, spend caps, the client
IP, the public feed, connector checks, streams and slow bodies, model
JSON, wedges, the lock, cookies, copied_from, the seed loader, /login.
Each test was written red against the code before its fix."""

from pocket_alembic import model as modelmod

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
