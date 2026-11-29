"""HTTP server: the page, raw captures, the AgentMail webhook, page actions.

Sprite URL auth (https://docs.fly.io/sprites/working-with-sprites.md):
  "sprite config update --url-auth public   # make public
   sprite config update --url-auth sprite   # back to org-only (the default)"
A shareable page and the AgentMail webhook need the public mode, so the
POST actions carry their own guard: ALEMBIC_ADMIN_TOKEN. A login with the
token sets an HttpOnly, SameSite=Strict cookie; every POST action checks
that cookie and, when the browser sends one, the Origin header.

Run on a Sprite as a service (https://docs.fly.io/sprites/concepts/services.md):
  sprite-env services create alembic --cmd python3 --args "-m,pocket_alembic" \
      --dir <repo dir> --http-port 8080 --env "..."
"""

import hashlib
import hmac
import json
import os
import re
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import mail as mailmod
from . import page
from .gateway import GatewayError

STATIC_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static"
)
SOURCE_NAME = re.compile(r"^(\d+-[a-z0-9-]+\.(html|md)|sources\.json)$")
COOKIE = "alembic_admin"


class App:
    def __init__(self, agent, cfg):
        self.agent = agent
        self.cfg = cfg
        self._last_poll = 0.0
        self._poll_lock = threading.Lock()

    # admin cookie = HMAC(token, fixed label); the token itself never leaves
    def cookie_value(self):
        return hmac.new(
            self.cfg.admin_token.encode(),
            b"pocket-alembic-admin",
            hashlib.sha256,
        ).hexdigest()

    def is_admin(self, headers):
        if not self.cfg.admin_token:
            return False
        raw = headers.get("Cookie", "")
        for part in raw.split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE and hmac.compare_digest(v, self.cookie_value()):
                return True
        return False

    def poll_soon(self, min_gap=10):
        """Poll in the background, at most once per min_gap seconds."""
        now = time.time()
        with self._poll_lock:
            if now - self._last_poll < min_gap:
                return False
            self._last_poll = now
        threading.Thread(target=self._poll_safe, daemon=True).start()
        return True

    def _poll_safe(self):
        try:
            self.agent.poll()
        except (GatewayError, OSError, ValueError) as e:
            with self.agent.lock:
                self.agent.log(f"mail poll failed: {str(e)[:160]}")
                self.agent.save()

    def poll_forever(self):
        while self.cfg.poll_seconds > 0:
            self._poll_safe()
            time.sleep(self.cfg.poll_seconds)


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        server_version = "pocket-alembic"
        sys_version = ""

        def log_message(self, fmt, *args):  # no client addresses in logs
            pass

        # -- helpers --
        def _send(
            self, status, body, ctype="text/html; charset=utf-8", extra=None
        ):
            if isinstance(body, str):
                body = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _redirect(self, where="/", extra=None):
            self.send_response(303)
            self.send_header("Location", where)
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _form(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > 200_000:
                return None
            raw = self.rfile.read(n).decode("utf-8", "replace")
            return {
                k: v[0]
                for k, v in urllib.parse.parse_qs(
                    raw, keep_blank_values=True
                ).items()
            }

        def _same_origin(self):
            origin = self.headers.get("Origin")
            if not origin or origin == "null":
                return origin is None
            return urllib.parse.urlparse(origin).netloc == self.headers.get(
                "Host", ""
            )

        def _secure(self):
            host = self.headers.get("Host", "").split(":")[0]
            return host not in ("127.0.0.1", "localhost")

        # -- GET --
        def do_GET(self):
            path = urllib.parse.urlparse(self.path).path
            if path == "/":
                app.poll_soon()
                strip = page.check_connectors(app.agent)
                with app.agent.lock:
                    html = page.render(
                        app.agent,
                        strip,
                        app.is_admin(self.headers),
                        bool(app.cfg.admin_token),
                    )
                return self._send(
                    200, html, extra={"Cache-Control": "no-store"}
                )
            if path == "/healthz":
                return self._send(200, "ok", "text/plain")
            if path == "/static/style.css":
                with open(os.path.join(STATIC_DIR, "style.css"), "rb") as f:
                    return self._send(200, f.read(), "text/css")
            m = re.match(r"^/sources/(.+)$", path)
            if m and SOURCE_NAME.match(m.group(1)):
                fp = os.path.join(app.agent.sources_dir, m.group(1))
                if os.path.isfile(fp):
                    with open(fp, "rb") as f:
                        data = f.read()
                    # Raw third-party HTML is shown as text and sandboxed: never run.
                    ctype = (
                        "application/json"
                        if fp.endswith(".json")
                        else "text/plain; charset=utf-8"
                    )
                    return self._send(
                        200,
                        data,
                        ctype,
                        {
                            "Content-Security-Policy": "sandbox; default-src 'none'"
                        },
                    )
            m = re.match(r"^/plan/v(\d+)\.md$", path)
            if m:
                text = app.agent.plan_text(int(m.group(1)))
                if text:
                    return self._send(200, text, "text/plain; charset=utf-8")
            return self._send(404, "not found", "text/plain")

        # -- POST --
        def do_POST(self):
            path = urllib.parse.urlparse(self.path).path
            if path == "/webhook/agentmail":
                return self._webhook()
            if not app.cfg.admin_token:
                return self._send(403, "page actions are off", "text/plain")
            if not self._same_origin():
                return self._send(
                    403, "cross-origin POST refused", "text/plain"
                )
            form = self._form()
            if form is None:
                return self._send(413, "too large", "text/plain")
            secure = "; Secure" if self._secure() else ""
            if path == "/login":
                if hmac.compare_digest(
                    form.get("token", ""), app.cfg.admin_token
                ):
                    return self._redirect(
                        "/",
                        {
                            "Set-Cookie": f"{COOKIE}={app.cookie_value()}; HttpOnly; SameSite=Strict; Path=/{secure}"
                        },
                    )
                return self._send(403, "wrong token", "text/plain")
            if path == "/logout":
                return self._redirect(
                    "/",
                    {
                        "Set-Cookie": f"{COOKIE}=; Max-Age=0; HttpOnly; SameSite=Strict; Path=/{secure}"
                    },
                )
            if path != "/action":
                return self._send(404, "not found", "text/plain")
            if not app.is_admin(self.headers):
                return self._send(403, "log in first", "text/plain")
            action = form.get("action", "")
            try:
                if action == "approve":
                    app.agent.approve(form.get("id", ""))
                elif action == "decline":
                    app.agent.decline(form.get("id", ""))
                elif action == "edit":
                    app.agent.edit(form.get("id", ""), form.get("text", ""))
                elif action == "restore":
                    app.agent.request_restore(form.get("checkpoint_id", ""))
                elif action == "retry":
                    app.agent.retry()
                elif action == "poll":
                    app._poll_safe()
                else:
                    return self._send(400, "unknown action", "text/plain")
            except KeyError:
                return self._send(404, "no such pending item", "text/plain")
            except (
                GatewayError,
                mailmod.RelayRefused,
                OSError,
                ValueError,
            ) as e:
                return self._send(
                    502, f"action failed: {str(e)[:200]}", "text/plain"
                )
            return self._redirect("/")

        def _webhook(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > 2_000_000:
                return self._send(413, "too large", "text/plain")
            body = self.rfile.read(n)
            secret = app.cfg.agentmail_webhook_secret
            if not secret:
                # Doorbell mode: the body is never trusted. The ring only
                # wakes the Sprite and starts a poll through the gateway.
                app.poll_soon(min_gap=5)
                return self._send(202, "polling", "text/plain")
            if not mailmod.svix_verify(
                secret, dict(self.headers.items()), body
            ):
                return self._send(400, "bad signature", "text/plain")
            try:
                ev = json.loads(body)
            except ValueError:
                return self._send(400, "bad json", "text/plain")
            if ev.get("event_type") == "message.received" and isinstance(
                ev.get("message"), dict
            ):
                threading.Thread(
                    target=app.agent.handle, args=(ev["message"],), daemon=True
                ).start()
            return self._send(204, b"", "text/plain")

    return Handler


def serve(agent, cfg, host="0.0.0.0", port=None, poll=True):
    app = App(agent, cfg)
    httpd = ThreadingHTTPServer(
        (host, port if port is not None else cfg.port), make_handler(app)
    )
    httpd.daemon_threads = True
    if poll and cfg.poll_seconds > 0:
        threading.Thread(target=app.poll_forever, daemon=True).start()
    # Resume any step saved before a restart or a restore.
    threading.Thread(target=agent.run_pending, daemon=True).start()
    return app, httpd
