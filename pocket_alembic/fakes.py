"""A fake Sprites gateway for tests and the local demo.

It speaks the same URL shape as the real gateway
(<base>/<provider>/<connection_id>/<provider path>) and fakes just enough
of AgentMail, Firecrawl and OpenRouter. Nothing here talks to the network.
"""

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count

SAMPLE_PAGES = {
    "default": (
        "<!doctype html><html><head><title>{url}</title></head><body>"
        "<h1>Captured page</h1><p>Raw HTML for {url}, byte for byte.</p>"
        "<script>console.log('kept raw, never run by the page')</script></body></html>"
    ),
}

DEMO_QUESTIONS = [
    {
        "id": "budget cap",
        "question": "What is the most you want to spend on this?",
        "options": {"A": "Free tiers only", "B": "Up to $10", "C": "Up to $50"},
        "pick": "B",
        "why": "A small cap keeps the test honest without blocking the model.",
    },
    {
        "id": "audience",
        "question": "Who reads the result first?",
        "options": {"A": "Only you", "B": "A small team", "C": "The public"},
        "pick": "A",
        "why": "Start private; a shareable page can come later.",
    },
    {
        "id": "deadline",
        "question": "When must the first version work?",
        "options": {"A": "Today", "B": "This week"},
        "pick": "A",
        "why": "A same-day stop line forces a small scope.",
    },
]


def ripple_reply(cid):
    """The fake model's scripted re-read for the film's ripple: a comment
    that the market bans generators reopens the coffee cart's IQ-03."""
    return {
        "replies": [
            {
                "comment": cid,
                "text": "Thanks. That rules out the gas generator, so I reopened IQ-03"
                " and the plan now tests a battery for 4 hours.",
            }
        ],
        "changes": [
            {
                "op": "reopen",
                "qid": "IQ-03",
                "from": cid,
                "why": "A friend says the market bans generators, so the gas generator answer no longer holds.",
                "question": "The market bans generators. How will the cart make hot water and steam?",
                "options": {
                    "A": "A battery power station (about 6 kWh) with a one-group pump machine",
                    "B": "A lever machine, with a propane kettle for hot water",
                    "C": "Ask the market for its one shore-power hookup",
                },
                "pick": "A",
                "why_pick": "It keeps drink speed; a 4-hour battery test proves the size.",
            }
        ],
    }


class FakeWorld:
    """State behind the fake gateway. Tests poke at it directly."""

    def __init__(
        self, inbox_id="inbox-demo", agent_address="alembic@example.com"
    ):
        self.inbox_id = inbox_id
        self.agent_address = agent_address
        self.messages = []  # received
        self.sent = []  # sent by the agent
        self.fail = set()  # providers that answer 503
        self.questions = list(DEMO_QUESTIONS)
        # Scripted model replies, used first-in first-out when set.
        self.reread_replies = []
        self.plan_replies = []
        self.rereads_seen = 0
        self.calls = []
        self.prompts = []
        self._ids = count(1)
        self.lock = threading.Lock()

    def deliver(
        self,
        sender,
        subject,
        text,
        in_reply_to=None,
        labels=None,
        reply_to=None,
        cc=None,
        auth=None,
        message_id=None,
    ):
        with self.lock:
            n = next(self._ids)
            thread = f"thd-{n}"
            if in_reply_to:
                for s in self.sent:
                    if s["message_id"] == in_reply_to:
                        thread = s["thread_id"]
            m = {
                "inbox_id": self.inbox_id,
                "thread_id": thread,
                "message_id": message_id or f"<m{n}@example.com>",
                "labels": labels or ["received"],
                "timestamp": f"2026-11-29T10:{n:02d}:00Z",
                "from": sender,
                "to": [self.agent_address],
                "cc": cc or [],
                "reply_to": reply_to or [],
                "subject": subject,
                "text": text,
                "extracted_text": text,
                "in_reply_to": in_reply_to or "",
                "size": len(text),
                # AgentMail's authentication_results; DMARC pass unless a test
                # says otherwise (auth={} = no results, as on old mail).
                "authentication_results": (
                    {"dmarc": "pass", "dmarc_domain": sender.rsplit("@", 1)[-1]}
                    if auth is None
                    else auth
                ),
            }
            self.messages.append(m)
            return m

    def last_sent(self):
        return self.sent[-1] if self.sent else None


def _count_answers(prompt):
    block = (
        prompt.split("ANSWERS SO FAR:", 1)[-1]
        if "ANSWERS SO FAR:" in prompt
        else prompt.split("ANSWERS:", 1)[-1]
    )
    return block.count("Answer:")


def fake_model_reply(world, prompt):
    task = re.search(r"TASK:\s*(\w+)", prompt)
    task = task.group(1) if task else ""
    answers = re.findall(r"Answer: (.+)", prompt)
    if task == "question":
        k = _count_answers(prompt)
        if k >= len(world.questions):
            return json.dumps({"done": True})
        return (
            "Here you go:\n```json\n" + json.dumps(world.questions[k]) + "\n```"
        )
    if task == "plan":
        lines = ["Goal: ship a small, working first version.", "", "Steps:"]
        steps = [
            "Read the captured sources [S1].",
            "List the smallest set of features.",
            "Build, then test end to end.",
        ]
        for a in answers:
            steps.insert(-1, f"Apply the decision: {a.strip().rstrip('.')}.")
        # Echo the extra sources and contributor notes, so tests can see
        # what fed this version.
        for n, url in re.findall(r"^\[S(\d+)\] (\S+)", prompt, re.M):
            if int(n) > 2:
                steps.insert(-1, f"Read [S{n}] {url} too.")
        for who, note in re.findall(r"^- from ([^:]+): (.+)$", prompt, re.M):
            steps.insert(-1, f"Note from {who}: {note}")
        lines += [f"{i}. {s}" for i, s in enumerate(steps, 1)]
        lines += [
            "",
            "Open questions:",
            "- None yet." if answers else "- Budget, audience and deadline.",
        ]
        if world.plan_replies:
            return world.plan_replies.pop(0)
        # The graph: one node per step, in a chain, each with a check.
        qids = re.findall(r"^(\S+): .+\nAnswer: ", prompt, re.M)
        nodes = [
            {
                "id": f"step-{i}",
                "label": s,
                "check": f"Step {i} has a written result anyone can read.",
                "sources": ["S1"] if i == 1 else [],
                "answers": qids if i == len(steps) else [],
                "group": "Know"
                if i == 1
                else ("Ship" if i == len(steps) else "Build"),
                "done": False,
            }
            for i, s in enumerate(steps, 1)
        ]
        edges = [
            {"source": f"step-{i}", "target": f"step-{i + 1}"}
            for i in range(1, len(steps))
        ]
        return json.dumps(
            {"text": "\n".join(lines), "nodes": nodes, "edges": edges}
        )
    if task == "reread":
        world.rereads_seen += 1
        if world.reread_replies:
            r = world.reread_replies.pop(0)
            return r if isinstance(r, str) else json.dumps(r)
        block = prompt.split("NEW EVENTS (id: what):", 1)[-1]
        cids = re.findall(r"^(c\d+): comment by", block, re.M)
        return json.dumps(
            {
                "replies": [
                    {
                        "comment": c,
                        "text": "Thanks, read it. Nothing changes yet.",
                    }
                    for c in cids
                ],
                "changes": [],
            }
        )
    return "ok"


class _Handler(BaseHTTPRequestHandler):
    world = None  # set per server

    def log_message(self, *a):
        pass

    def _send(self, status, obj):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def _route(self, method):
        w = self.world
        path = self.path.split("?", 1)[0]
        w.calls.append((method, path))
        if path == "/v1/gateway/list":
            return self._send(
                200,
                {
                    "connected": [
                        {"provider": p}
                        for p in ("agentmail", "firecrawl", "openrouter")
                    ]
                },
            )
        m = re.match(r"^/v1/gateway/([^/]+)/([^/]+)(/.*)$", path)
        if not m:
            return self._send(404, {"error": "no route"})
        provider, _conn, rest = m.groups()
        if provider in w.fail:
            return self._send(503, {"error": f"fake {provider} is failing"})
        body = self._body() if method == "POST" else {}
        if provider == "agentmail":
            return self._agentmail(method, rest, body)
        if provider == "firecrawl":
            if rest == "/v2/team/credit-usage":
                return self._send(
                    200, {"success": True, "data": {"remaining_credits": 500}}
                )
            if rest == "/v2/scrape":
                url = body.get("url", "")
                html = SAMPLE_PAGES.get(url, SAMPLE_PAGES["default"]).format(
                    url=url
                )
                md = f"# Captured page\n\nRaw HTML for {url}, byte for byte."
                return self._send(
                    200,
                    {
                        "success": True,
                        "data": {
                            "rawHtml": html,
                            "markdown": md,
                            "metadata": {
                                "statusCode": 200,
                                "sourceURL": url,
                                "title": f"Captured page for {url}",
                            },
                        },
                    },
                )
        if provider == "openrouter":
            if rest == "/v1/key":
                return self._send(
                    200,
                    {
                        "data": {
                            "limit": 10,
                            "limit_remaining": 9.87,
                            "usage": 0.13,
                        }
                    },
                )
            if rest == "/v1/chat/completions":
                prompt = body["messages"][0]["content"]
                w.prompts.append(prompt)
                return self._send(
                    200,
                    {
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": fake_model_reply(w, prompt),
                                }
                            }
                        ]
                    },
                )
        return self._send(404, {"error": f"fake has no {provider} {rest}"})

    def _agentmail(self, method, rest, body):
        w = self.world
        from urllib.parse import unquote

        m = re.match(r"^/v0/inboxes/([^/]+)(/.*)?$", rest)
        if not m or unquote(m.group(1)) != w.inbox_id:
            return self._send(
                404, {"name": "NotFoundError", "message": "inbox"}
            )
        sub = m.group(2) or ""
        if sub == "" and method == "GET":
            return self._send(200, {"inbox_id": w.inbox_id})
        if sub == "/messages" and method == "GET":
            msgs = sorted(
                w.messages, key=lambda x: x["timestamp"], reverse=True
            )
            items = [
                {
                    k: v
                    for k, v in x.items()
                    if k not in ("text", "extracted_text")
                }
                for x in msgs
            ]
            return self._send(200, {"count": len(items), "messages": items})
        if sub == "/messages/send" and method == "POST":
            with w.lock:
                n = next(w._ids)
                rec = dict(
                    body,
                    message_id=f"<s{n}@example.com>",
                    thread_id=f"thd-s{n}",
                )
                w.sent.append(rec)
            return self._send(
                200,
                {
                    "message_id": rec["message_id"],
                    "thread_id": rec["thread_id"],
                },
            )
        mt = re.match(r"^/threads/([^/]+)$", sub)
        if mt and method == "GET":
            tid = unquote(mt.group(1))
            msgs = [
                x
                for x in w.messages
                if x["thread_id"] == tid and not x.get("_no_thread")
            ]
            if not msgs:
                return self._send(
                    404, {"name": "NotFoundError", "message": sub}
                )
            return self._send(200, {"thread_id": tid, "messages": msgs})
        mm = re.match(r"^/messages/(.+)$", sub)
        if mm and method == "GET":
            mid = unquote(mm.group(1))
            if "=" in mid:
                # Seen live 2026-11-29: the Sprites gateway refuses a message
                # id with "=" (common in Gmail ids), encoded or not.
                return self._send(
                    403,
                    {
                        "error": "endpoint is not supported by the AgentMail connector"
                    },
                )
            for x in w.messages:
                if x["message_id"] == mid:
                    return self._send(200, x)
        return self._send(404, {"name": "NotFoundError", "message": sub})

    def do_GET(self):
        self._route("GET")

    def do_POST(self):
        self._route("POST")


class FakeGateway:
    """Run the fake on 127.0.0.1:<random port>. Use .base as SPRITES_GATEWAY_BASE."""

    def __init__(self, world=None, port=0):
        self.world = world or FakeWorld()
        handler = type("H", (_Handler,), {"world": self.world})
        self.server = ThreadingHTTPServer(("127.0.0.1", port), handler)
        self.base = (
            f"http://127.0.0.1:{self.server.server_address[1]}/v1/gateway"
        )
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True
        )

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
