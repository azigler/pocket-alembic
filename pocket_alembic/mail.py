"""Mail: AgentMail through its Sprites connector, with a hard allowlist.

AgentMail API docs (provider paths, appended after the connection id):
  list:  GET  /v0/inboxes/{inbox_id}/messages
         https://docs.agentmail.to/api-reference/inboxes/messages/list
  get:   GET  /v0/inboxes/{inbox_id}/messages/{message_id}
         https://docs.agentmail.to/api-reference/inboxes/messages/get
  send:  POST /v0/inboxes/{inbox_id}/messages/send
         https://docs.agentmail.to/api-reference/inboxes/messages/send
  inbox: GET  /v0/inboxes/{inbox_id}
         https://docs.agentmail.to/api-reference/inboxes/get

Verified on the live Sprite: the gateway wants the "/v0" segment after the
connection id (the connector's usage_snippet shows
".../agentmail/<connection id>/v0/inboxes/INBOX_ID/messages"), and an
inbox-scoped key lists messages (200) but cannot read the inbox record
(403, no 'inbox_read'). AGENTMAIL_PATH_PREFIX overrides the prefix.

Relay safety:
  * Inbound: only From addresses on the allowlist ("*" = anyone) are read,
    and only when AgentMail's authentication_results show the mail really
    came from the From domain (auth_ok). AgentMail's own "unauthenticated"
    / "spam" / "blocked" labels are dropped too.
  * Outbound: send() refuses any recipient not on the allowlist. It never
    uses the inbound Reply-To or Cc, and it uses /send (explicit "to")
    rather than /reply, so a forged Reply-To cannot redirect a reply.
  * Refused senders get no reply at all (no backscatter).
"""

import base64
import hashlib
import hmac
import re
import time
import urllib.parse
from email.utils import getaddresses, parseaddr

from .gateway import GatewayError

DROP_LABELS = {"unauthenticated", "spam", "blocked", "trash"}


class RelayRefused(Exception):
    """Raised when code tries to mail an address that is not allowlisted."""


def address_of(value):
    """'Jane <jane@example.com>' -> 'jane@example.com' (lowercase)."""
    return parseaddr(value or "")[1].strip().lower()


def addresses(values):
    if isinstance(values, str):
        values = [values]
    return [
        a.strip().lower() for _, a in getaddresses(values or []) if a.strip()
    ]


def is_allowed(addr, allowlist):
    """True if addr is on the allowlist.

    An entry is a full address ("jane@example.com") or a domain written
    "@example.com". A domain entry matches that exact domain only: not a
    subdomain (mail.example.com) and not a lookalike (example.com.evil.test).
    """
    addr = (addr or "").strip().lower()
    if not addr or addr.count("@") != 1:
        return False
    local, domain = addr.split("@")
    if not local or not domain:
        return False
    entries = {a.strip().lower() for a in allowlist if a and a.strip()}
    return "*" in entries or addr in entries or ("@" + domain) in entries


def _aligned(domain, from_domain):
    """Relaxed alignment: same domain, or one is a subdomain of the other."""
    d, f = (domain or "").lower().strip("."), (from_domain or "").lower()
    return bool(d) and (d == f or f.endswith("." + d) or d.endswith("." + f))


def auth_ok(msg):
    """Did the inbound mail authenticate as its From domain?

    Uses AgentMail's authentication_results (the Authentication-Results
    header is never passed through, because a sender could forge it):
    https://docs.agentmail.to/api-reference/inboxes/messages/get
    Pass when DMARC passes, or DKIM or SPF passes for a domain aligned with
    the From domain. Missing or empty results are not a pass, so a forged
    From never makes the agent mail a third party.
    Returns (ok, reason).
    """
    ar = msg.get("authentication_results") or {}
    if not ar:
        return False, "no authentication results"
    from_domain = (msg.get("from_addr") or "").rpartition("@")[2]
    if ar.get("dmarc") == "pass":
        return True, "dmarc pass"
    if ar.get("dkim") == "pass" and _aligned(ar.get("dkim_domain"), from_domain):
        return True, "dkim pass, aligned"
    if ar.get("spf") == "pass" and _aligned(ar.get("spf_domain"), from_domain):
        return True, "spf pass, aligned"
    return False, "not authenticated as the From domain"


# --- Svix signature check (AgentMail delivers webhooks through Svix) ------
# https://docs.agentmail.to/webhook-verification
# https://docs.svix.com/receiving/verifying-payloads/how-manual
#   signed content = f"{svix_id}.{svix_timestamp}.{raw_body}"
#   key = base64-decode(secret without the "whsec_" prefix)
#   signature = base64(HMAC-SHA256(key, signed content)), header "v1,<sig> ..."


def svix_verify(secret, headers, body, now=None, tolerance=300):
    """Return True when the svix-* headers sign this exact body."""
    h = {k.lower(): v for k, v in headers.items()}
    msg_id = h.get("svix-id", "")
    ts = h.get("svix-timestamp", "")
    sigs = h.get("svix-signature", "")
    if not (secret and msg_id and ts and sigs):
        return False
    try:
        ts_int = int(ts)
    except ValueError:
        return False
    now = time.time() if now is None else now
    if abs(now - ts_int) > tolerance:
        return False
    key = secret[len("whsec_") :] if secret.startswith("whsec_") else secret
    try:
        key_bytes = base64.b64decode(key)
    except ValueError:
        return False
    if isinstance(body, str):
        body = body.encode()
    signed = msg_id.encode() + b"." + ts.encode() + b"." + body
    expected = base64.b64encode(
        hmac.new(key_bytes, signed, hashlib.sha256).digest()
    ).decode()
    for part in sigs.split():
        version, _, sig = part.partition(",")
        if version == "v1" and hmac.compare_digest(sig, expected):
            return True
    return False


def svix_sign(secret, msg_id, ts, body):
    """Test helper: produce a valid svix-signature header value."""
    key = secret[len("whsec_") :] if secret.startswith("whsec_") else secret
    if isinstance(body, str):
        body = body.encode()
    signed = msg_id.encode() + b"." + str(ts).encode() + b"." + body
    return (
        "v1,"
        + base64.b64encode(
            hmac.new(base64.b64decode(key), signed, hashlib.sha256).digest()
        ).decode()
    )


# --- Reply text --------------------------------------------------------

_QUOTE_HEADER = re.compile(r"^\s*On .{0,200}wrote:\s*$", re.I)


def reply_body(msg):
    """The new text of a reply, without quoted history.

    AgentMail already strips quotes into extracted_text
    (https://docs.agentmail.to/reply-extraction); fall back to a simple
    strip of '>' lines and the 'On ... wrote:' header.
    """
    text = msg.get("extracted_text") or msg.get("text") or ""
    if not text and msg.get("html"):
        text = re.sub(r"<[^>]+>", " ", msg["html"])
    out = []
    for line in text.splitlines():
        if _QUOTE_HEADER.match(line):
            break
        if line.lstrip().startswith(">"):
            continue
        out.append(line)
    return "\n".join(out).strip()


def normalize(msg):
    """Make a webhook 'message' object or a GET message the same shape."""
    return {
        "message_id": msg.get("message_id", ""),
        "thread_id": msg.get("thread_id", ""),
        "from": msg.get("from", ""),
        "from_addr": address_of(msg.get("from", "")),
        "to": msg.get("to") or [],
        "cc": msg.get("cc") or [],
        "reply_to": msg.get("reply_to") or [],
        "subject": msg.get("subject") or "",
        "text": msg.get("text") or "",
        "extracted_text": msg.get("extracted_text") or "",
        "html": msg.get("html") or "",
        "labels": msg.get("labels") or [],
        "in_reply_to": msg.get("in_reply_to") or "",
        "references": msg.get("references") or [],
        "timestamp": msg.get("timestamp") or "",
        "authentication_results": msg.get("authentication_results") or {},
    }


class Mail:
    """AgentMail over the gateway. Every send is checked against the allowlist."""

    def __init__(self, connector, inbox_id, allowlist):
        self.c = connector
        self.inbox = inbox_id
        self.allowlist = [a.lower() for a in allowlist]

    @property
    def configured(self):
        return self.c.configured and bool(self.inbox)

    def _inbox_path(self, rest=""):
        return "/inboxes/" + urllib.parse.quote(self.inbox, safe="") + rest

    def check(self):
        """Live connector check: list one message (sends nothing).

        An inbox-scoped AgentMail key may lack 'inbox_read', so reading the
        inbox record answers 403 even when mail works. Listing messages
        needs only the permissions the agent uses anyway.
        """
        status, _ = self.c.request(
            "GET", self._inbox_path("/messages"), query={"limit": 1}, timeout=8
        )
        return status

    def list_received(self, limit=20):
        # labels=received keeps our own sent mail out of the list.
        _, data = self.c.request(
            "GET",
            self._inbox_path("/messages"),
            query={"limit": limit, "labels": "received"},
        )
        return (
            (data or {}).get("messages", []) if isinstance(data, dict) else []
        )

    def get(self, message_id, thread_id=""):
        """One full message. Falls back to its thread when the gateway
        refuses the message route.

        Seen live 2026-11-29: the Sprites gateway answers 403 "endpoint is
        not supported by the AgentMail connector" for a message id that
        contains "=" (common in Gmail ids), encoded or not. The thread route
        (GET /v0/inboxes/{inbox}/threads/{thread_id},
        https://docs.agentmail.to/api-reference/inboxes/threads/get) returns
        the same message with its text.
        """
        try:
            _, data = self.c.request(
                "GET",
                self._inbox_path(
                    "/messages/" + urllib.parse.quote(message_id, safe="")
                ),
            )
            return data if isinstance(data, dict) else {}
        except GatewayError as e:
            if not thread_id or e.status != 403:
                raise
        _, data = self.c.request(
            "GET",
            self._inbox_path("/threads/" + urllib.parse.quote(thread_id, safe="")),
        )
        for m in (data or {}).get("messages", []) if isinstance(data, dict) else []:
            if m.get("message_id") == message_id:
                return m
        raise GatewayError(404, "message not in its thread", message_id)

    def send(self, to, subject, text, in_reply_to=None):
        rcpts = addresses(to)
        if not rcpts:
            raise RelayRefused("no recipient")
        for r in rcpts:
            if not is_allowed(r, self.allowlist):
                raise RelayRefused(f"recipient not on the allowlist: {r}")
        body = {"to": rcpts, "subject": subject, "text": text}
        if in_reply_to:
            body["headers"] = {
                "In-Reply-To": in_reply_to,
                "References": in_reply_to,
            }
        _, data = self.c.request(
            "POST", self._inbox_path("/messages/send"), body=body
        )
        return data if isinstance(data, dict) else {}


def accept(msg, allowlist):
    """Decide whether an inbound message may be read at all.

    Returns (ok, reason). Never raises; never replies.
    """
    labels = {str(x).lower() for x in msg.get("labels", [])}
    bad = labels & DROP_LABELS
    if bad:
        return False, "label:" + ",".join(sorted(bad))
    if not is_allowed(msg.get("from_addr", ""), allowlist):
        return False, "sender not on allowlist"
    ok, why = auth_ok(msg)
    if not ok:
        return False, why
    return True, "ok"


_URL = re.compile(r"https?://[^\s<>\"')\]]+", re.I)


def extract_links(text, limit=5):
    seen, out = set(), []
    for m in _URL.finditer(text or ""):
        url = m.group(0).rstrip(".,;:!?")
        if url not in seen:
            seen.add(url)
            out.append(url)
        if len(out) >= limit:
            break
    return out
