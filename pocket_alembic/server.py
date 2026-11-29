"""HTTP server: the index, one page per Alembic, JSON, live events, raw
captures, the AgentMail webhook, and the POST actions.

URL map
  GET  /                      index (start form, open-by-ID, public list)
  GET  /index.json            public Alembics only (contract shape)
  GET  /events                SSE for the index
  GET  /open?id=<id>          redirect to /a/<id>
  GET  /a/<id>                one Alembic (404 when private and no key)
  GET  /a/<id>?k=<key>        set the key cookie, redirect to /a/<id>
  GET  /a/<id>.json           the Alembic (visibility-checked)
  GET  /a/<id>/events         SSE for one Alembic
  GET  /a/<id>/sources/<f>    a raw capture, as sandboxed text
  GET  /a/<id>/plan/v<N>.md   a plan version, as text
  GET  /a/<id>/plan.md        eject: steps in dependency order, with checks
  GET  /a/<id>/plan.json      eject: the plan graph
  POST /new                   create from the page (caps + honeypot)
  POST /a/<id>/answer|settings|restore|contributor-key|retry|fold|read|node|
       interview                                    (owner)
  POST /a/<id>/source|detail|comment                (owner or contributor)
  POST /a/<id>/copy           a new private copy (admin; or owner if public)
  POST /login, /logout, /admin/poll, /admin/restore   (the Sprite owner)
  POST /webhook/agentmail

Keys: the key cookie is "pa_<id>", HttpOnly, SameSite=Lax, Path=/a (so it
also reaches /a/<id>.json and /a/<id>/events). Keys never reach a log
line: log_message is silenced and the agent logs no key.

Sprite URL auth (https://docs.fly.io/sprites/working-with-sprites.md):
a shareable page and the webhook need the public URL mode, so every POST
carries its own guard: a same-origin check plus the key cookie, or the
admin cookie for owner-wide actions.
"""

import contextlib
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
from .checkpoint import CheckpointError
from .gateway import GatewayError
from .ids import valid_id

STATIC_DIR = page.STATIC_DIR
SOURCE_NAME = re.compile(r"^\d+-[a-z0-9-]+\.(html|md)$")
KIT_NAME = re.compile(
    r"^[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)*\.(css|js|svg|png|jpg|webp|woff2|woff|ttf|otf|json|html|txt)$"
)
def cap_message(why):
    """Say which daily cap stopped a new Alembic (Start form or copy)."""
    if why == "day":
        return (
            "This Sprite has made today's limit of new Alembics. "
            "Try again tomorrow (the day turns at 00:00 UTC)."
        )
    return (
        "You have made today's share of new Alembics from this network. "
        "Try again tomorrow (the day turns at 00:00 UTC)."
    )


# Favicon set and the link-preview image, served at the paths browsers and
# crawlers ask for.
BRAND_FILES = {
    "/favicon.ico": "favicon.ico",
    "/favicon.svg": "favicon.svg",
    "/apple-touch-icon.png": "apple-touch-icon.png",
    "/og.png": "og.png",
}

CTYPES = {
    "css": "text/css; charset=utf-8",
    "js": "text/javascript; charset=utf-8",
    "svg": "image/svg+xml",
    "ico": "image/x-icon",
    "png": "image/png",
    "jpg": "image/jpeg",
    "webp": "image/webp",
    "woff2": "font/woff2",
    "woff": "font/woff",
    "ttf": "font/ttf",
    "otf": "font/otf",
    "json": "application/json",
    "html": "text/html; charset=utf-8",
    "txt": "text/plain; charset=utf-8",
}
ADMIN_COOKIE = "alembic_admin"
FORM_MAX = 64_000
WEBHOOK_MAX = 2_000_000
BODY_SECONDS = 15  # wall-clock limit on reading any request body
LOGIN_FAILS = 5  # failed /login tries from one IP before a lockout
LOGIN_LOCK_SECONDS = 60  # the first lockout; each next one doubles
LOGIN_LOCK_MAX = 86_400
KEEPALIVE = 15
STREAM_SECONDS = 600
PAGE_CSP = (
    "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline';"
    " script-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'none';"
    " form-action 'self'; frame-ancestors 'none'"
)
A_ROUTE = re.compile(r"^/a/([^/]+?)(\.json)?(?:/(.*))?$")


def client_ip(headers, peer, header_name="", trusted_hops=0):
    """The client IP for the per-IP caps.

    With ALEMBIC_CLIENT_IP_HEADER set (e.g. Fly-Client-IP), the platform's
    own header wins, else the peer address. Without it: an X-Forwarded-For
    hop counted from the RIGHT. trusted_hops (ALEMBIC_TRUSTED_PROXY_HOPS)
    is how many hops the platform's own proxies appended after the client's
    address; the hop just left of them is the client. Hops further left
    came from the client and can be forged. Seen live on a Sprite
    (2026-11-29): three hops, client then two Fly proxies (Via "2 fly.io,
    2 fly.io"), and no Fly-Client-IP, so the Sprite runs with 2.
    """
    if header_name:
        v = (headers.get(header_name) or "").strip()
        return v or peer
    hops = [
        h.strip() for h in (headers.get("X-Forwarded-For") or "").split(",")
    ]
    hops = [h for h in hops if h]
    if not hops:
        return peer
    i = len(hops) - 1 - max(0, int(trusted_hops or 0))
    return hops[i] if i >= 0 else hops[0]


class App:
    def __init__(self, agent, cfg):
        self.agent = agent
        self.cfg = cfg
        self._last_poll = 0.0
        self._poll_lock = threading.Lock()
        self._streams_by_ip = {}
        self._failed_logins = {}
        self._ip_lock = threading.Lock()

    def stream_enter(self, ip):
        """One more live stream for this client IP, if under its cap."""
        with self._ip_lock:
            n = self._streams_by_ip.get(ip, 0)
            if n >= self.cfg.max_streams_per_ip:
                return False
            self._streams_by_ip[ip] = n + 1
            return True

    def login_wait(self, ip):
        """Seconds this IP must still wait before a /login try (0 = none)."""
        with self._ip_lock:
            r = self._failed_logins.get(ip)
            return max(0, int(r["until"] - time.monotonic())) if r else 0

    def login_failed(self, ip):
        """Count a failed /login. LOGIN_FAILS in a row lock the IP out for
        LOGIN_LOCK_SECONDS, doubling with each further lockout."""
        now = time.monotonic()
        with self._ip_lock:
            if len(self._failed_logins) > 10_000:  # forget idle records
                self._failed_logins = {
                    k: v
                    for k, v in self._failed_logins.items()
                    if v["until"] > now
                }
            r = self._failed_logins.setdefault(
                ip, {"fails": 0, "until": 0.0, "lockout": 0}
            )
            r["fails"] += 1
            if r["fails"] >= LOGIN_FAILS:
                r["lockout"] = min(
                    r["lockout"] * 2 or LOGIN_LOCK_SECONDS, LOGIN_LOCK_MAX
                )
                r["until"] = now + r["lockout"]
                r["fails"] = 0

    def login_ok(self, ip):
        with self._ip_lock:
            self._failed_logins.pop(ip, None)

    def stream_leave(self, ip):
        with self._ip_lock:
            n = self._streams_by_ip.get(ip, 0) - 1
            if n > 0:
                self._streams_by_ip[ip] = n
            else:
                self._streams_by_ip.pop(ip, None)

    # admin cookie = HMAC(token, fixed label); the token itself never leaves
    def cookie_value(self):
        return hmac.new(
            self.cfg.admin_token.encode(),
            b"pocket-alembic-admin",
            hashlib.sha256,
        ).hexdigest()

    @staticmethod
    def cookies(headers):
        out = {}
        for part in headers.get("Cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k:
                out[k] = v
        return out

    def is_admin(self, headers):
        if not self.cfg.admin_token:
            return False
        v = self.cookies(headers).get(ADMIN_COOKIE, "")
        return bool(v) and hmac.compare_digest(v, self.cookie_value())

    def key_for(self, headers, aid):
        return self.cookies(headers).get("pa_" + aid) or None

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
            self.agent.log(f"mail poll failed: {type(e).__name__}")
            self.agent.save_global()

    def poll_forever(self):
        while self.cfg.poll_seconds > 0:
            self._poll_safe()
            time.sleep(self.cfg.poll_seconds)


def make_handler(app):
    agent = app.agent

    class Handler(BaseHTTPRequestHandler):
        server_version = "pocket-alembic"
        sys_version = ""
        timeout = 60  # a slow or stalled client never holds a thread forever

        def log_message(
            self, fmt, *args
        ):  # no client addresses or keys in logs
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
            self.send_header("Referrer-Policy", "same-origin")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _html(self, status, html, extra=None):
            h = {
                "Content-Security-Policy": PAGE_CSP,
                "Cache-Control": "no-store",
            }
            h.update(extra or {})
            return self._send(status, html, extra=h)

        def _json(self, obj):
            return self._send(
                200,
                json.dumps(obj),
                "application/json",
                {"Cache-Control": "no-store"},
            )

        def _not_found(self):
            # One answer for "missing" and "private without a key".
            return self._html(
                404,
                page.render_message(
                    "Not found",
                    "Nothing here. If someone shared a private Alembic with you, "
                    "open the full link they sent.",
                ),
            )

        def _redirect(self, where="/", extra=None):
            self.send_response(303)
            self.send_header("Location", where)
            self.send_header("Referrer-Policy", "same-origin")
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _form(self):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return None
            if n > FORM_MAX or n < 0:
                return None
            body = self._read_body(n)
            if body is None:
                return False  # too slow or cut short
            raw = body.decode("utf-8", "replace")
            return {
                k: v[0]
                for k, v in urllib.parse.parse_qs(
                    raw, keep_blank_values=True
                ).items()
            }

        def _read_body(self, n):
            """Read exactly n body bytes within BODY_SECONDS IN ALL (the
            socket timeout alone is per recv, so a 1-byte drip could hold
            the thread forever). None when late or cut short."""
            deadline = time.monotonic() + BODY_SECONDS
            chunks, got = [], 0
            try:
                while got < n:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        return None
                    self.connection.settimeout(left)
                    chunk = self.rfile.read1(min(65536, n - got))
                    if not chunk:
                        return None
                    chunks.append(chunk)
                    got += len(chunk)
            except OSError:  # TimeoutError included
                return None
            finally:
                with contextlib.suppress(OSError):
                    self.connection.settimeout(self.timeout)
            return b"".join(chunks)

        def _slow_body(self):
            self.close_connection = True
            return self._send(408, "request body too slow", "text/plain")

        def _same_origin(self):
            if self.headers.get("Sec-Fetch-Site", "") in (
                "cross-site",
                "same-site",
            ):
                return False
            origin = self.headers.get("Origin")
            if origin == "null":
                # Our pages sent Referrer-Policy: no-referrer (now same-origin), so a browser's
                # plain form POST carries "Origin: null" (Fetch spec). The
                # browser's own Sec-Fetch-Site, which page script cannot set,
                # then says whether the form was ours (seen live 11-29: the
                # Start form was refused as cross-origin).
                return self.headers.get("Sec-Fetch-Site", "") == "same-origin"
            if not origin:
                return True  # not a browser request (curl, the tests)
            return urllib.parse.urlparse(origin).netloc == self.headers.get(
                "Host", ""
            )

        def _secure(self):
            host = self.headers.get("Host", "").split(":")[0]
            return "" if host in ("127.0.0.1", "localhost") else "; Secure"

        def _client_ip(self):
            return client_ip(
                self.headers,
                self.client_address[0],
                app.cfg.client_ip_header,
                app.cfg.trusted_proxy_hops,
            )

        def _done(self, aid):
            """After a POST: 204 for the page's fetch(), 303 for a plain form."""
            if self.headers.get("X-PA-Fetch"):
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return None
            return self._redirect(f"/a/{aid}")

        def _role(self, aid):
            return agent.role(
                aid, self.key_for_request(aid), admin=app.is_admin(self.headers)
            )

        def key_for_request(self, aid):
            return app.key_for(self.headers, aid)

        # -- GET --
        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            path, qs = u.path, urllib.parse.parse_qs(u.query)
            if path == "/":
                agent.adopt_new()
                app.poll_soon()
                strip = page.check_connectors(agent)
                html = page.render_index(
                    agent,
                    strip,
                    app.is_admin(self.headers),
                    bool(app.cfg.admin_token),
                )
                return self._html(200, html)
            if path == "/index.json":
                agent.adopt_new()
                return self._json(agent.index_json())
            if path == "/events":
                return self._sse(None)
            if path == "/open":
                aid = page.normalize_id((qs.get("id") or [""])[0])
                if valid_id(aid):
                    return self._redirect(f"/a/{aid}")
                return self._html(
                    404,
                    page.render_message(
                        "No such Alembic", "That ID is not one of ours."
                    ),
                )
            if path == "/healthz":
                return self._send(200, "ok", "text/plain")
            if path in (
                "/static/style.css",
                "/static/pa.js",
                "/static/start.js",
                "/static/tour.js",
                "/static/examples.json",
            ):
                return self._static(path[len("/static/") :])
            if path in BRAND_FILES:
                return self._static("brand/" + BRAND_FILES[path])
            if path.startswith("/static/kit/"):
                name = path[len("/static/kit/") :]
                fp = (
                    page.kit_path(name)
                    if KIT_NAME.match(name) and ".." not in name
                    else None
                )
                if fp:
                    return self._file(fp, name)
                return self._not_found()
            m = A_ROUTE.match(path)
            if m:
                return self._get_alembic(
                    m.group(1), bool(m.group(2)), m.group(3), qs
                )
            return self._not_found()

        def _static(self, rel):
            fp = os.path.join(STATIC_DIR, rel)
            if not os.path.isfile(fp):
                return self._not_found()
            return self._file(fp, rel)

        def _file(self, fp, rel):
            with open(fp, "rb") as f:
                data = f.read()
            ext = rel.rsplit(".", 1)[-1].lower()
            return self._send(
                200,
                data,
                CTYPES.get(ext, "application/octet-stream"),
                {"Cache-Control": "no-cache"},
            )

        def _get_alembic(self, aid, is_json, rest, qs):
            if valid_id(aid) and aid not in agent.alembics:
                agent.adopt_new()  # the seed loader may have just added it
            if not valid_id(aid) or aid not in agent.alembics:
                return self._not_found()
            if is_json and rest is not None:
                return self._not_found()
            key_q = (qs.get("k") or [None])[0]
            if key_q is not None and not is_json and rest is None:
                role = agent.role(aid, key_q)
                held = self.key_for_request(aid)
                if (
                    role == "contributor"
                    and held
                    and agent.role(aid, held) == "owner"
                ):
                    # Never trade a valid owner cookie for a contributor one.
                    return self._redirect(f"/a/{aid}")
                if role in ("owner", "contributor"):
                    cookie = f"pa_{aid}={key_q}; Path=/a; HttpOnly; SameSite=Lax; Max-Age=31536000{self._secure()}"
                    return self._redirect(f"/a/{aid}", {"Set-Cookie": cookie})
                if role == "viewer":
                    return self._redirect(f"/a/{aid}")
                return self._not_found()
            role = self._role(aid)
            if role is None:
                return self._not_found()
            if is_json:
                return self._json(
                    agent.alembic_json(
                        aid, role, admin=app.is_admin(self.headers)
                    )
                )
            if rest is None:
                app.poll_soon()
                reveal = None
                key = self.key_for_request(aid)
                if role == "owner" and key:
                    reveal = agent.reveal_keys(aid, key)
                return self._html(
                    200,
                    page.render_alembic(
                        agent,
                        aid,
                        role,
                        reveal,
                        admin=app.is_admin(self.headers),
                    ),
                )
            if rest == "events":
                return self._sse(aid)
            m = re.match(r"^sources/(.+)$", rest)
            if m and SOURCE_NAME.match(m.group(1)):
                fp = os.path.join(agent.sources_dir(aid), m.group(1))
                if os.path.isfile(fp):
                    with open(fp, "rb") as f:
                        data = f.read()
                    # Raw third-party HTML is shown as text and sandboxed: never run.
                    return self._send(
                        200,
                        data,
                        "text/plain; charset=utf-8",
                        {
                            "Content-Security-Policy": "sandbox; default-src 'none'"
                        },
                    )
            if rest in ("plan.md", "plan.json"):
                fmt = rest.split(".")[1]
                body = agent.eject(aid, fmt, (agent.page_url or "").rstrip("/"))
                fname = f"{aid}-plan.{fmt}"
                return self._send(
                    200,
                    body if fmt == "md" else json.dumps(body, indent=2),
                    "text/markdown; charset=utf-8"
                    if fmt == "md"
                    else "application/json",
                    {
                        "Content-Disposition": f'attachment; filename="{fname}"',
                        "Cache-Control": "no-store",
                    },
                )
            m = re.match(r"^plan/v(\d+)\.md$", rest)
            if m:
                text = agent.plan_text(aid, int(m.group(1)))
                if text:
                    return self._send(200, text, "text/plain; charset=utf-8")
            return self._not_found()

        # -- live events --
        def _sse(self, aid):
            if aid is not None and self._role(aid) is None:
                return self._not_found()
            bus = agent.bus
            ip = self._client_ip()
            if not app.stream_enter(ip):
                return self._send(
                    503,
                    "too many live streams from you; poll instead",
                    "text/plain",
                    {"Retry-After": "10"},
                )
            if not bus.streams.acquire(blocking=False):
                app.stream_leave(ip)
                return self._send(
                    503,
                    "too many live streams; poll instead",
                    "text/plain",
                    {"Retry-After": "10"},
                )
            try:
                key = self.key_for_request(aid) if aid else None
                admin = app.is_admin(self.headers)

                def rev():
                    if aid is None:
                        return bus.index_rev
                    a = agent.alembics.get(aid)
                    return a["rev"] if a else -1

                last = rev()  # before the headers: no change can slip between
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()
                self.wfile.write(b"retry: 3000\n: open\n\n")
                self.wfile.flush()
                end = time.time() + STREAM_SECONDS
                while time.time() < end and not bus.closed:
                    changed = bus.wait(
                        lambda last=last: rev() != last, KEEPALIVE
                    )
                    if bus.closed:
                        break
                    if (
                        aid is not None
                        and agent.role(aid, key, admin=admin) is None
                    ):
                        break  # it went private, or away
                    if changed:
                        now = rev()
                        data = {"rev": now}
                        if aid is not None:
                            data["kinds"] = bus.kinds_since(aid, last)
                        last = now
                        self.wfile.write(
                            f"event: update\ndata: {json.dumps(data)}\n\n".encode()
                        )
                    else:
                        self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
            except (
                BrokenPipeError,
                ConnectionResetError,
                TimeoutError,
                OSError,
            ):
                pass
            finally:
                bus.streams.release()
                app.stream_leave(ip)
            self.close_connection = True
            return None

        # -- POST --
        def do_POST(self):
            path = urllib.parse.urlparse(self.path).path
            if path == "/webhook/agentmail":
                return self._webhook()
            if not self._same_origin():
                return self._send(
                    403, "cross-origin POST refused", "text/plain"
                )
            form = self._form()
            if form is None:
                return self._send(413, "too large", "text/plain")
            if form is False:
                return self._slow_body()
            if path == "/new":
                return self._new(form)
            if path in ("/login", "/logout") or path.startswith("/admin/"):
                return self._admin(path, form)
            m = re.match(r"^/a/([^/]+)/([a-z-]+)$", path)
            if m and valid_id(m.group(1)) and m.group(1) not in agent.alembics:
                agent.adopt_new()
            if (
                not m
                or not valid_id(m.group(1))
                or m.group(1) not in agent.alembics
            ):
                return self._not_found()
            return self._action(m.group(1), m.group(2), form)

        def _new(self, form):
            if form.get("website"):  # the honeypot: a bot filled it
                return self._redirect("/")
            idea = (form.get("idea") or "").strip()
            if not idea:
                return self._send(
                    400, "write an idea or a goal first", "text/plain"
                )
            if len(idea) > 2000:
                return self._send(
                    400, "the idea is longer than 2000 characters", "text/plain"
                )
            links = mailmod.extract_links(
                form.get("links", "") + "\n" + idea, app.cfg.max_links
            )
            # The Sprite owner is never capped on the Start form (as on copy).
            ok, why = (
                (True, "")
                if app.is_admin(self.headers)
                else agent.page_create_ok(self._client_ip())
            )
            if not ok:
                return self._html(
                    429, page.render_message("Over today's limit", cap_message(why))
                )
            vis = "public" if form.get("visibility") == "public" else "private"
            try:
                aid, okey, _ = agent.create(
                    idea, links, visibility=vis, via="page"
                )
            except ValueError as e:
                return self._send(400, str(e)[:200], "text/plain")
            cookie = f"pa_{aid}={okey}; Path=/a; HttpOnly; SameSite=Lax; Max-Age=31536000{self._secure()}"
            return self._redirect(f"/a/{aid}", {"Set-Cookie": cookie})

        def _action(self, aid, action, form):
            role = self._role(aid)
            if role is None:
                return self._not_found()
            owner_only = {
                "answer",
                "settings",
                "restore",
                "contributor-key",
                "retry",
                "fold",
                "read",
                "node",
                "interview",
            }
            adders = {"source", "detail", "comment"}
            if action in owner_only and role != "owner":
                return self._send(
                    403, "only the owner can do that", "text/plain"
                )
            if action in adders and role not in ("owner", "contributor"):
                return self._send(
                    403, "a contributor link is needed to add", "text/plain"
                )
            by = form.get("by") or ("owner" if role == "owner" else "anonymous")
            admin = app.is_admin(self.headers)
            if action == "copy" and not (
                admin or agent.alembics[aid]["visibility"] == "public"
            ):
                return self._send(
                    403,
                    "only the Sprite owner copies a private Alembic",
                    "text/plain",
                )
            try:
                if action == "answer":
                    agent.answer(
                        aid,
                        form.get("qid", ""),
                        letter=form.get("letter") or None,
                        text=form.get("text"),
                    )
                elif action == "source":
                    agent.add_source(aid, form.get("url", ""), by, role=role)
                elif action == "detail":
                    agent.add_detail(aid, form.get("text", ""), by, role=role)
                elif action == "comment":
                    agent.add_comment(
                        aid,
                        form.get("on", ""),
                        form.get("text", ""),
                        by,
                        role=role,
                    )
                elif action == "fold":
                    agent.fold(aid)
                elif action == "read":
                    agent.mark_read(aid)
                elif action == "interview":
                    agent.start_interview(aid)
                elif action == "node":
                    agent.mark_node(
                        aid, form.get("node", ""), form.get("done") == "1"
                    )
                elif action == "copy":
                    if not admin:
                        ok, why = agent.page_create_ok(self._client_ip())
                        if not ok:
                            return self._html(
                                429,
                                page.render_message(
                                    "Over today's limit", cap_message(why)
                                ),
                            )
                    nid, okey, ckey = agent.copy_private(
                        aid, form.get("at") or "current"
                    )
                    # 303 to the copy, like /new: a reload never copies twice;
                    # the copy's page shows its links once.
                    cookie = f"pa_{nid}={okey}; Path=/a; HttpOnly; SameSite=Lax; Max-Age=31536000{self._secure()}"
                    return self._redirect(f"/a/{nid}", {"Set-Cookie": cookie})
                elif action == "settings":
                    if form.get("visibility"):
                        agent.set_visibility(aid, form["visibility"])
                    if form.get("locked"):
                        agent.set_locked(aid, form["locked"] == "1")
                elif action == "restore":
                    agent.restore(aid, int(form.get("n", "-1")))
                elif action == "retry":
                    agent.retry(aid)
                elif action == "contributor-key":
                    ck = agent.rotate_contributor(aid)
                    return self._html(200, page.render_new_key(agent, aid, ck))
                else:
                    return self._not_found()
            except PermissionError as e:
                return self._send(409, str(e)[:200], "text/plain")
            except KeyError:
                return self._send(404, "no such version", "text/plain")
            except ValueError as e:
                return self._send(400, str(e)[:200], "text/plain")
            except (GatewayError, CheckpointError, OSError) as e:
                return self._send(
                    502, f"action failed: {type(e).__name__}", "text/plain"
                )
            return self._done(aid)

        def _admin(self, path, form):
            if not app.cfg.admin_token:
                return self._send(403, "owner actions are off", "text/plain")
            secure = self._secure()
            if path == "/login":
                ip = self._client_ip()
                wait = app.login_wait(ip)
                if wait:
                    return self._send(
                        429,
                        "too many wrong tokens; wait and try again",
                        "text/plain",
                        {"Retry-After": str(wait)},
                    )
                if not hmac.compare_digest(
                    form.get("token", ""), app.cfg.admin_token
                ):
                    app.login_failed(ip)
                    return self._send(403, "wrong token", "text/plain")
                app.login_ok(ip)
                return self._redirect(
                    "/",
                    {
                        "Set-Cookie": f"{ADMIN_COOKIE}={app.cookie_value()}; HttpOnly; SameSite=Strict; Path=/{secure}"
                    },
                )
            if path == "/logout":
                return self._redirect(
                    "/",
                    {
                        "Set-Cookie": f"{ADMIN_COOKIE}=; Max-Age=0; HttpOnly; SameSite=Strict; Path=/{secure}"
                    },
                )
            if not app.is_admin(self.headers):
                return self._send(
                    403, "the Sprite owner token is needed", "text/plain"
                )
            try:
                if path == "/admin/poll":
                    app._poll_safe()
                elif path == "/admin/restore":
                    agent.restore_sprite(form.get("checkpoint_id", ""))
                else:
                    return self._not_found()
            except KeyError:
                return self._send(404, "no such checkpoint", "text/plain")
            except (GatewayError, CheckpointError, OSError, ValueError) as e:
                return self._send(
                    502, f"action failed: {str(e)[:200]}", "text/plain"
                )
            return self._redirect("/")

        def _webhook(self):
            try:
                n = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return self._send(400, "bad length", "text/plain")
            if n > WEBHOOK_MAX or n < 0:
                return self._send(413, "too large", "text/plain")
            # Up to Content-Length (capped above), within BODY_SECONDS.
            body = self._read_body(n)
            if body is None:
                return self._slow_body()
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
                    target=agent.handle, args=(ev["message"],), daemon=True
                ).start()
            return self._send(204, b"", "text/plain")

    return Handler


BUSY = (
    b"HTTP/1.1 503 Service Unavailable\r\n"
    b"Content-Type: text/plain\r\n"
    b"Content-Length: 5\r\n"
    b"Retry-After: 5\r\n"
    b"Connection: close\r\n\r\n"
    b"busy\n"
)


class BoundedHTTPServer(ThreadingHTTPServer):
    """A thread per request, at most max_threads at once. When all are
    busy, a new connection gets 503 at once: never a wait, never a
    thread without bound."""

    daemon_threads = True

    def __init__(self, addr, handler, max_threads=100):
        super().__init__(addr, handler)
        self.slots = threading.BoundedSemaphore(max(1, max_threads))

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            with contextlib.suppress(OSError):
                request.sendall(BUSY)
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


def serve(agent, cfg, host="0.0.0.0", port=None, poll=True, background=True):
    app = App(agent, cfg)
    page.PUBLIC_URL = getattr(agent, "page_url", "") or ""
    httpd = BoundedHTTPServer(
        (host, port if port is not None else cfg.port),
        make_handler(app),
        cfg.max_threads,
    )
    if background:
        agent.start_workers()
    if poll and cfg.poll_seconds > 0:
        threading.Thread(target=app.poll_forever, daemon=True).start()
    # Resume any step saved before a restart or a restore.
    threading.Thread(target=agent.resume_all, daemon=True).start()
    return app, httpd
