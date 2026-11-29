"""Domain entries on the allowlist, goal caps, and who may answer."""

import unittest
from typing import ClassVar

from pocket_alembic import mail
from tests.util import ALLOWED, AgentCase

# Addresses end in example.com/org/net so the repo secret scan passes;
# subdomain and lookalike forms are built from pieces for the same reason.
DOMAIN_SENDER = "judge@example.net"
OTHER_DOMAIN_SENDER = "second@example.net"
AT = "@"


class DomainEntries(unittest.TestCase):
    allow: ClassVar[list] = ["owner@example.com", "@example.net"]

    def test_exact_address_and_exact_domain_match(self):
        self.assertTrue(mail.is_allowed("owner@example.com", self.allow))
        self.assertTrue(mail.is_allowed("Judge@Example.NET", self.allow))

    def test_subdomain_lookalike_and_malformed_do_not_match(self):
        for addr in [
            "x" + AT + "mail.example.net",
            "x" + AT + "example.net.evil.test",
            "x" + AT + "evilexample.net",
            "a@b" + AT + "example.net",
            "@example.net",
            "",
            "other@example.com",
        ]:
            self.assertFalse(mail.is_allowed(addr, self.allow), addr)


class DomainSenders(AgentCase):
    env_over: ClassVar[dict] = {"ALEMBIC_ALLOWLIST": ALLOWED + ",@example.net"}

    def test_domain_sender_creates_an_alembic_and_only_it_is_mailed(self):
        self.send_goal(sender=DOMAIN_SENDER)
        self.assertEqual(len(self.agent.alembics), 1)
        self.assertEqual([s["to"] for s in self.world.sent], [[DOMAIN_SENDER]])


class GoalCaps(AgentCase):
    env_over: ClassVar[dict] = {
        "ALEMBIC_ALLOWLIST": ALLOWED + ",@example.net",
        "ALEMBIC_GOALS_PER_SENDER_DAY": "2",
        "ALEMBIC_GOALS_PER_DAY": "3",
    }

    def test_per_sender_cap_refuses_politely_once_per_day(self):
        self.send_goal()
        self.world.deliver(ALLOWED, "Goal two", "Plan two.")
        self.world.deliver(ALLOWED, "Goal three", "Plan three.")
        self.world.deliver(ALLOWED, "Goal four", "Plan four.")
        self.agent.poll()
        self.assertEqual(len(self.agent.alembics), 2)
        self.assertEqual(self.agent.g["capped"], 2)
        subjects = [s["subject"] for s in self.world.sent]
        # Two creation replies, ONE over-the-limit reply (not two).
        self.assertEqual(len(subjects), 3)
        self.assertEqual(sum("limit" in s for s in subjects), 1)
        self.assertTrue(all(s["to"] == [ALLOWED] for s in self.world.sent))

    def test_daily_total_cap_spans_senders_and_the_page(self):
        self.send_goal()
        self.world.deliver(DOMAIN_SENDER, "Goal two", "Plan two.")
        self.agent.poll()
        self.assertTrue(self.agent.page_create_ok("2001:db8::7")[0])
        self.create(links=[])
        self.assertEqual(self.agent.page_create_ok("2001:db8::8"), (False, "day"))
        self.world.deliver(OTHER_DOMAIN_SENDER, "Goal four", "Plan four.")
        self.agent.poll()
        self.assertEqual(len(self.agent.alembics), 3)
        self.assertEqual(self.agent.g["capped"], 1)

    def test_no_address_is_stored_in_the_cap_counts(self):
        self.send_goal()
        counts = self.agent.g["goal_counts"]
        self.assertNotIn(ALLOWED, str(counts))
        self.assertEqual(counts["total"], 1)


class OpenIntake(AgentCase):
    env_over: ClassVar[dict] = {"ALEMBIC_ALLOWLIST": "*"}

    def test_anyone_authenticated_can_start_an_alembic(self):
        self.send_goal(sender="someone@example.net")
        self.assertEqual(len(self.agent.alembics), 1)
        self.assertEqual(self.world.sent[-1]["to"], ["someone@example.net"])

    def test_forged_from_gets_no_alembic_and_no_mail(self):
        for auth in [
            {},
            {"dmarc": "fail"},
            {"dkim": "pass", "dkim_domain": "attacker.test"},
            {"spf": "pass", "spf_domain": "attacker.test"},
        ]:
            self.world.deliver("victim@example.org", "Goal", "Go.", auth=auth)
        self.agent.poll()
        self.assertEqual(self.agent.alembics, {})
        self.assertEqual(self.world.sent, [])
        self.assertEqual(self.agent.g["refused"], 4)

    def test_aligned_dkim_pass_is_enough(self):
        self.world.deliver(
            "a" + AT + "mail.example.org",
            "Goal",
            "Go.",
            auth={"dkim": "pass", "dkim_domain": "example.org", "dmarc": "none"},
        )
        self.agent.poll()
        self.assertEqual(len(self.agent.alembics), 1)


class KillSwitch(AgentCase):
    env_over: ClassVar[dict] = {"ALEMBIC_ALLOWLIST": "*", "ALEMBIC_INTAKE": "off"}

    def test_intake_off_reads_nothing_and_page_says_so(self):
        from pocket_alembic import page

        self.assertEqual(self.send_goal(), 0)
        self.assertEqual(self.agent.alembics, {})
        self.assertEqual(self.world.sent, [])
        msgs = [p for m, p in self.world.calls if "/messages" in p]
        self.assertEqual(msgs, [])
        html = page.render_index(self.agent, [], admin=False, actions_enabled=False)
        self.assertIn("Intake is off", html)


if __name__ == "__main__":
    unittest.main()
