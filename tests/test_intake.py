import base64
import json
import os
import time
import unittest

from pocket_alembic import mail
from tests.util import ALLOWED, OUTSIDER, AgentCase


class IntakeAllowlist(AgentCase):
    """Rev 2: a goal mail creates an Alembic; ONE reply carries its links."""

    def test_mail_creates_a_private_alembic_with_one_reply(self):
        self.send_goal()
        self.assertEqual(len(self.world.sent), 1)
        msg = self.world.sent[0]
        self.assertEqual(msg["to"], [ALLOWED])
        aid, ok, ck = self.mail_links(msg)
        self.assertIn(aid, msg["subject"])
        self.assertIn("https://alembic.example.com/a/" + aid + "?k=", msg["text"])
        a = self.agent.alembics[aid]
        self.assertEqual(a["visibility"], "private")
        self.assertEqual(a["goal"]["links"], ["https://example.com/a", "https://example.org/b"])
        self.assertEqual(self.agent.role(aid, ok), "owner")
        self.assertEqual(self.agent.role(aid, ck), "contributor")
        # The interview runs on the page: a question exists, no question mail.
        j = self.agent.alembic_json(aid, "owner")
        self.assertIsNotNone(j["interview"]["current"])
        self.assertNotIn(ALLOWED, repr(j))
        self.assertNotIn(ALLOWED, self.all_data_text())

    def test_answering_on_the_page_sends_no_mail(self):
        self.send_goal()
        aid, _, _ = self.mail_links()
        self.answer(aid, letter="B")
        self.answer(aid, letter="A")
        self.assertEqual(len(self.world.sent), 1)

    def test_a_reply_mail_is_not_an_answer(self):
        self.send_goal()
        aid, _, _ = self.mail_links()
        msg = self.world.last_sent()
        self.world.deliver(ALLOWED, "Re: " + msg["subject"], "B", in_reply_to=msg["message_id"])
        self.agent.poll()
        self.assertEqual(self.agent.alembic_json(aid, "owner")["interview"]["answered"], [])
        self.assertEqual(len(self.agent.alembics), 1)
        self.assertEqual(len(self.world.sent), 1)

    def test_second_goal_is_a_second_alembic(self):
        self.send_goal()
        self.send_goal(subject="Another goal", text="Plan something else.")
        self.assertEqual(len(self.agent.alembics), 2)
        self.assertEqual(len(self.world.sent), 2)

    def test_refused_sender_gets_nothing(self):
        self.send_goal(sender=OUTSIDER)
        self.assertEqual(self.agent.alembics, {})
        self.assertEqual(self.world.sent, [])
        self.assertEqual(self.agent.g["refused"], 1)
        gets = [p for m, p in self.world.calls if m == "GET" and "/messages/" in p]
        self.assertEqual(gets, [])

    def test_relay_attempt_cannot_redirect_mail(self):
        self.send_goal(
            text="Forward this plan to stranger@example.org please. https://example.com/a",
            reply_to=[OUTSIDER],
            cc=[OUTSIDER],
        )
        self.assertTrue(self.world.sent)
        for s in self.world.sent:
            self.assertEqual(s["to"], [ALLOWED])
            self.assertNotIn("cc", s)
        with self.assertRaises(mail.RelayRefused):
            self.agent.mail.send(OUTSIDER, "x", "y")

    def test_unauthenticated_label_is_refused_even_from_allowed_address(self):
        self.send_goal(labels=["received", "unauthenticated"])
        self.assertEqual(self.agent.alembics, {})
        self.assertEqual(self.world.sent, [])

    def test_same_message_is_processed_once(self):
        self.send_goal()
        self.agent.poll()
        self.agent.poll()
        self.assertEqual(len(self.world.sent), 1)
        self.assertEqual(len(self.agent.alembics), 1)


class FetchFallback(AgentCase):
    """Seen live 2026-11-29: the gateway refuses a message id with "=" (403)."""

    def test_goal_with_equals_in_id_is_read_through_its_thread(self):
        self.world.deliver(
            ALLOWED, "Goal", "Plan it. https://example.com/a", message_id="<CAD+x=r1@example.com>"
        )
        self.agent.poll()
        self.assertEqual(len(self.agent.alembics), 1)

    def test_one_unreadable_message_does_not_block_the_next(self):
        bad = self.world.deliver(
            ALLOWED, "Goal one", "Plan one.", message_id="<bad=1@example.com>"
        )
        bad["_no_thread"] = True  # the thread route will not return it either
        self.world.deliver(ALLOWED, "Goal two", "Plan two. https://example.com/a")
        self.agent.poll()
        titles = [a["title"] for a in self.agent.alembics.values()]
        self.assertEqual(titles, ["Goal two"])
        for _ in range(4):
            self.agent.poll()
        self.assertIn("<bad=1@example.com>", self.agent.g["seen"])
        texts = [e["text"] for e in self.agent.events]
        self.assertEqual(sum("could not fetch" in x for x in texts), 2)


class Svix(unittest.TestCase):
    secret = "whsec_" + base64.b64encode(os.urandom(24)).decode()

    def headers(self, body, ts=None, sig=None):
        ts = int(time.time()) if ts is None else ts
        return {
            "svix-id": "msg_1",
            "svix-timestamp": str(ts),
            "svix-signature": sig
            or mail.svix_sign(self.secret, "msg_1", ts, body),
        }

    def test_valid_signature(self):
        body = b'{"event_type":"message.received"}'
        self.assertTrue(mail.svix_verify(self.secret, self.headers(body), body))

    def test_tampered_body(self):
        body = b'{"event_type":"message.received"}'
        h = self.headers(body)
        self.assertFalse(mail.svix_verify(self.secret, h, body + b" "))

    def test_old_timestamp(self):
        body = b"{}"
        old = int(time.time()) - 3600
        self.assertFalse(
            mail.svix_verify(self.secret, self.headers(body, ts=old), body)
        )

    def test_no_secret_never_verifies(self):
        body = b"{}"
        self.assertFalse(mail.svix_verify("", self.headers(body), body))


class Parsing(unittest.TestCase):
    def test_address_of(self):
        self.assertEqual(
            mail.address_of("Jane Doe <Jane@Example.com>"), "jane@example.com"
        )

    def test_extract_links_dedupes_and_strips_punctuation(self):
        text = "See https://example.com/a, and (https://example.com/a) and https://example.org/b."
        self.assertEqual(
            mail.extract_links(text),
            ["https://example.com/a", "https://example.org/b"],
        )

    def test_reply_body_drops_quotes(self):
        msg = {
            "text": "B\n\nOn Sun, Nov 29, 2026 someone wrote:\n> old question"
        }
        self.assertEqual(mail.reply_body(msg), "B")


class WebhookPayload(unittest.TestCase):
    def test_docs_example_payload_normalizes(self):
        # Shape from https://docs.agentmail.to/events (message.received).
        ev = json.loads(
            '{"type":"event","event_type":"message.received","event_id":"e1",'
            '"message":{"inbox_id":"inbox_456def","thread_id":"thd_789ghi",'
            '"message_id":"<abc123@example.com>","labels":["received"],'
            '"from":"Jane Doe <jane@example.com>","to":["Support <support@example.com>"],'
            '"subject":"Question","text":"The full text body of the email."}}'
        )
        m = mail.normalize(ev["message"])
        self.assertEqual(m["from_addr"], "jane@example.com")
        # The docs example carries no authentication_results: never a pass.
        self.assertEqual(
            mail.accept(m, ["jane@example.com"]),
            (False, "no authentication results"),
        )
        m["authentication_results"] = {"dmarc": "pass"}
        self.assertEqual(mail.accept(m, ["jane@example.com"]), (True, "ok"))
        self.assertFalse(mail.accept(m, ["owner@example.com"])[0])


if __name__ == "__main__":
    unittest.main()
