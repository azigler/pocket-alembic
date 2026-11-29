import json
import time
import urllib.error
import urllib.parse
import urllib.request

from pocket_alembic import mail, page
from pocket_alembic.server import serve
from tests.util import ALLOWED, AgentCase

SECTIONS = [
    "strip",
    "goal",
    "sources",
    "interview",
    "plan",
    "changes",
    "versions",
    "approvals",
    "activity",
]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class ServerCase(AgentCase):
    def setUp(self):
        super().setUp()
        self.app, self.httpd = serve(
            self.agent, self.cfg, host="127.0.0.1", port=0, poll=False
        )
        import threading

        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        self.opener = urllib.request.build_opener(_NoRedirect)

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        super().tearDown()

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
        status, _, h = self.post("/login", {"token": "test-admin-token"})
        self.assertEqual(status, 303)
        return {"Cookie": h["Set-Cookie"].split(";")[0]}


class Page(ServerCase):
    def test_page_renders_every_section(self):
        self.send_goal()
        self.answer("B")
        status, html, _ = self.get("/")
        self.assertEqual(status, 200)
        for sid in SECTIONS:
            self.assertIn(f'id="{sid}"', html)
        self.assertIn("Goal: a demo agent", html)
        self.assertIn("/sources/1-example-com-a.html", html)
        self.assertIn("q1-budget-cap", html)
        self.assertIn("v1-q1-budget-cap", html)
        self.assertIn('class="add"', html)  # the diff since v0
        self.assertNotIn(ALLOWED, html)  # the sender address is not shown

    def test_strip_ok_failing_and_not_configured(self):
        strip = {c["name"]: c for c in page.check_connectors(self.agent)}
        self.assertEqual({c["status"] for c in strip.values()}, {"ok"})
        self.assertIn("$9.87 left", strip["OpenRouter"]["detail"])
        self.world.fail.add("openrouter")
        self.agent.capture.c.connection_id = ""
        strip = {c["name"]: c for c in page.check_connectors(self.agent)}
        self.assertEqual(strip["OpenRouter"]["status"], "failing")
        self.assertEqual(strip["OpenRouter"]["detail"], "HTTP 503")
        self.assertEqual(strip["Firecrawl"]["status"], "not configured")
        self.assertEqual(strip["AgentMail"]["status"], "ok")

    def test_strip_checks_on_every_load(self):
        self.get("/")
        n1 = sum(1 for m, p in self.world.calls if p.endswith("/v1/key"))
        self.get("/")
        n2 = sum(1 for m, p in self.world.calls if p.endswith("/v1/key"))
        self.assertEqual(n2, n1 + 1)
        self.world.fail.add("agentmail")
        _, html, _ = self.get("/")
        self.assertIn('class="conn failing"><b>AgentMail</b>', html)

    def test_raw_source_is_served_sandboxed_as_text(self):
        self.send_goal()
        status, body, h = self.get("/sources/1-example-com-a.html")
        self.assertEqual(status, 200)
        self.assertTrue(h["Content-Type"].startswith("text/plain"))
        self.assertIn("sandbox", h["Content-Security-Policy"])
        self.assertIn("<script>", body)
        self.assertEqual(self.get("/sources/../state.json")[0], 404)


class Actions(ServerCase):
    def finish(self):
        self.send_goal()
        self.answer("B")
        self.answer("A")
        self.answer("A")
        return self.agent.state["outbox"][-1]["id"]

    def test_actions_need_login(self):
        item = self.finish()
        status, _, _ = self.post("/action", {"action": "approve", "id": item})
        self.assertEqual(status, 403)
        self.assertEqual(len(self.world.sent), 3)
        self.assertEqual(self.post("/login", {"token": "wrong"})[0], 403)

    def test_approve_via_page(self):
        item = self.finish()
        cookie = self.login()
        status, _, _ = self.post(
            "/action", {"action": "approve", "id": item}, cookie
        )
        self.assertEqual(status, 303)
        self.assertEqual(len(self.world.sent), 4)

    def test_cross_origin_post_refused(self):
        item = self.finish()
        cookie = self.login()
        h = dict(cookie, Origin="https://evil.example.net")
        self.assertEqual(
            self.post("/action", {"action": "approve", "id": item}, h)[0], 403
        )
        self.assertEqual(len(self.world.sent), 3)

    def test_restore_button_only_queues_a_request(self):
        self.send_goal()
        self.answer("B")
        cookie = self.login()
        _, html, _ = self.get("/", cookie)
        self.assertIn("Restore (asks for approval)", html)
        status, _, _ = self.post(
            "/action", {"action": "restore", "checkpoint_id": "v0"}, cookie
        )
        self.assertEqual(status, 303)
        self.assertEqual(
            self.agent.state["plan_version"], 1
        )  # not restored yet
        _, html, _ = self.get("/", cookie)
        self.assertIn("Approve restore", html)

    def test_actions_off_without_token(self):
        self.app.cfg.admin_token = ""
        self.assertEqual(self.post("/login", {"token": ""})[0], 403)


class Webhook(ServerCase):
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
        for _ in range(50):
            if self.agent.state["goal"]:
                break
            time.sleep(0.1)
        self.assertEqual(self.agent.state["goal"]["subject"], "Goal: doorbell")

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
        for _ in range(50):
            if self.agent.state["goal"]:
                break
            time.sleep(0.1)
        self.assertEqual(self.agent.state["goal"]["subject"], "Goal: signed")
