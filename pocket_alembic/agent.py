"""The agent: one goal at a time, an email interview, a checkpoint per answer.

Flow
  goal mail -> capture links raw -> plan v0 -> checkpoint "v0-intake"
            -> ask Q1 (mail)
  answer    -> plan vN -> checkpoint "vN-<question id>" -> ask next
  last      -> draft the final mail -> page approval -> send

Every step is recorded in state["pending"] before it runs, so a restart
(or a restore to a checkpoint) resumes where the saved state says. After a
restore, the agent re-asks the next question from that version: that is
what "rewind" means here.

Only interview questions are sent without a human click. Everything else
(the final plan mail, a restore) waits on the page for Approve.
"""

import difflib
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import threading
from datetime import UTC, datetime

from . import mail as mailmod
from .capture import capture_all, slugify
from .checkpoint import CheckpointError
from .gateway import GatewayError
from .model import first_json_object, load_prompt

MAX_ATTEMPTS = 3
SOURCE_CHARS = 4000


def utc_now():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _bare_id(mid):
    return (mid or "").strip().strip("<>").lower()


def empty_state():
    return {
        "goal": None,
        "queue": [],
        "questions": [],
        "plan_version": -1,
        "versions": [],
        "pending": [],
        "attempts": 0,
        "stuck": "",
        "pending_checkpoint": None,
        "outbox": [],
        "seen": [],
        "refused": 0,
        "capped": 0,
        # {"day": "YYYY-MM-DD", "total": n, "by_sender": {digest: n}}.
        # Senders are keyed by a keyed digest, never stored as addresses here.
        "goal_counts": {"day": "", "total": 0, "by_sender": {}},
        "events": [],
        "closed": [],
    }


_ANSWER_LETTER = re.compile(
    r"^\s*(?:option\s+)?\(?([A-Ca-c])\)?(?=$|[).:,;!\-]|\s+(?:because|since|-|\u2013|\u2014))",
    re.I,
)
_ANSWER_PICK = re.compile(
    r"^\s*(yes|ok|okay|agree|agreed|sure|your pick|go with your pick|go with it)\b",
    re.I,
)


def parse_answer(text, options, pick):
    """Return (letter or None, answer text)."""
    first = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    m = _ANSWER_LETTER.match(first)
    if m and m.group(1).upper() in options:
        letter = m.group(1).upper()
        return letter, options[letter]
    if _ANSWER_PICK.match(first) and pick in options:
        return pick, options[pick]
    return None, (text or "").strip()


def validate_question(q):
    if not isinstance(q, dict):
        raise ValueError("question is not an object")
    if q.get("done"):
        return {"done": True}
    opts = {
        k.upper(): str(v).strip()
        for k, v in (q.get("options") or {}).items()
        if str(v).strip()
    }
    opts = {k: v for k, v in opts.items() if k in ("A", "B", "C")}
    if not (2 <= len(opts) <= 3) or not str(q.get("question", "")).strip():
        raise ValueError("question needs text and 2-3 options")
    pick = str(q.get("pick", "")).strip().upper()[:1]
    if pick not in opts:
        pick = sorted(opts)[0]
    topic = slugify("x://" + str(q.get("id") or "topic"), limit=24) or "topic"
    return {
        "done": False,
        "topic": topic,
        "question": str(q["question"]).strip(),
        "options": opts,
        "pick": pick,
        "why": str(q.get("why", "")).strip()[:200],
    }


class Agent:
    def __init__(self, cfg, mail, capture, model, checkpoints, page_url=""):
        self.cfg = cfg
        self.mail = mail
        self.capture = capture
        self.model = model
        self.cp = checkpoints
        self.page_url = page_url
        self._fetch_failures = {}
        self.lock = threading.RLock()
        self.data = os.path.abspath(cfg.data_dir)
        os.makedirs(self.data, exist_ok=True)
        self.state = self._load()

    # --- storage -----------------------------------------------------
    @property
    def state_path(self):
        return os.path.join(self.data, "state.json")

    @property
    def sources_dir(self):
        return os.path.join(self.data, "sources")

    @property
    def plans_dir(self):
        return os.path.join(self.data, "plans")

    def _load(self):
        try:
            with open(self.state_path) as f:
                s = json.load(f)
        except FileNotFoundError:
            return empty_state()
        base = empty_state()
        base.update(s)
        return base

    def reload(self):
        with self.lock:
            self.state = self._load()

    def save(self):
        tmp = self.state_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.state, f, indent=2)
        os.replace(tmp, self.state_path)

    def log(self, text):
        self.state["events"].append({"at": utc_now(), "text": text})
        self.state["events"] = self.state["events"][-50:]

    def plan_text(self, n):
        try:
            with open(os.path.join(self.plans_dir, f"v{n}.md")) as f:
                return f.read()
        except FileNotFoundError:
            return ""

    def plan_diff(self, n):
        if n < 1:
            return []
        a = self.plan_text(n - 1).splitlines()
        b = self.plan_text(n).splitlines()
        return list(
            difflib.unified_diff(a, b, f"v{n - 1}", f"v{n}", lineterm="", n=1)
        )

    # --- intake ------------------------------------------------------
    def current_question(self):
        qs = self.state["questions"]
        if (
            qs
            and qs[-1].get("answer") is None
            and qs[-1].get("sent_message_id")
        ):
            return qs[-1]
        return None

    def _is_answer(self, msg):
        q = self.current_question()
        if not q:
            return False
        # Only the goal's own sender may answer it: with a domain on the
        # allowlist, a second allowed sender must not steer someone's goal.
        goal = self.state.get("goal") or {}
        if (msg.get("from_addr") or "").lower() != (goal.get("from_addr") or "").lower():
            return False
        if msg["in_reply_to"]:
            return _bare_id(msg["in_reply_to"]) == _bare_id(
                q["sent_message_id"]
            )
        return bool(msg["thread_id"]) and msg["thread_id"] == q.get(
            "sent_thread_id"
        )

    def handle(self, raw_msg):
        """Process one inbound message (from a poll or a verified webhook)."""
        if not self.cfg.intake_on:
            return "intake-off"
        msg = mailmod.normalize(raw_msg)
        with self.lock:
            mid = msg["message_id"]
            if mid and mid in self.state["seen"]:
                return "seen"
            if mid:
                self.state["seen"].append(mid)
                self.state["seen"] = self.state["seen"][-500:]
            ok, reason = mailmod.accept(msg, self.cfg.allowlist)
            if not ok:
                self.state["refused"] += 1
                self.log(f"refused one message ({reason}); no reply sent")
                self.save()
                return "refused"
            if self._is_answer(msg):
                self._record_answer(msg)
                result = "answer"
            elif msg["in_reply_to"] or msg["subject"].lower().startswith("re:"):
                self.log(
                    "ignored a reply that does not answer the open question"
                )
                result = "stale"
            elif not self._under_goal_caps(msg["from_addr"]):
                self.state["capped"] += 1
                if self._notice_once(msg["from_addr"], "cap"):
                    self._polite(
                        msg,
                        "Over today's limit",
                        "Thanks for trying the Pocket Alembic. It takes a few new"
                        " goals per sender (and per day overall) so the experiment"
                        " stays cheap, and today's limit is reached. Please try"
                        " again tomorrow (UTC).",
                    )
                self.log("a new goal was over the daily cap; one polite reply at most")
                result = "capped"
            elif (
                self.state["goal"] and self.state["goal"]["status"] != "closed"
            ):
                self.state["queue"].append(
                    {
                        "subject": msg["subject"],
                        "text": mailmod.reply_body(msg) or msg["text"],
                        "from_addr": msg["from_addr"],
                        "message_id": mid,
                        "received_at": utc_now(),
                    }
                )
                self._polite(
                    msg,
                    "You're in line",
                    "Thanks for your goal. The Pocket Alembic works on one goal at"
                    f" a time, and yours is number {len(self.state['queue'])} in"
                    " line. Its first question comes by mail when it starts."
                    + (f" Follow along: {self.page_url}" if self.page_url else ""),
                )
                self.log(
                    "queued a second goal: one goal at a time, it starts when this one closes"
                )
                result = "queued"
            else:
                self._start_goal(
                    {
                        "subject": msg["subject"],
                        "text": msg["text"] or mailmod.reply_body(msg),
                        "from_addr": msg["from_addr"],
                        "message_id": mid,
                        "received_at": utc_now(),
                    }
                )
                result = "goal"
            self.save()
        self.run_pending()
        return result

    def _notice_once(self, addr, kind):
        """True the first time today this sender gets this kind of notice."""
        c = self.state.setdefault("goal_counts", {})
        seen = c.setdefault("notices", [])
        k = kind + ":" + self._sender_key(addr)
        if k in seen:
            return False
        seen.append(k)
        return True

    def _polite(self, msg, subject, text):
        """A short reply to an authenticated sender. Failure is logged only."""
        try:
            self.mail.send(
                msg["from_addr"],
                f"{subject} (Re: {msg['subject'][:60]})",
                text,
                in_reply_to=msg["message_id"] or None,
            )
        except (mailmod.RelayRefused, GatewayError, OSError, ValueError) as e:
            self.log(f"polite reply failed: {str(e)[:120]}")

    def _sender_key(self, addr):
        key = (self.cfg.admin_token or "pocket-alembic").encode()
        return hmac.new(key, addr.lower().encode(), hashlib.sha256).hexdigest()[:16]

    def _under_goal_caps(self, addr):
        """Count one new goal for addr if it fits today's caps (UTC day)."""
        day = datetime.now(UTC).strftime("%Y-%m-%d")
        c = self.state.setdefault("goal_counts", {})
        if c.get("day") != day:
            c.clear()
            c.update({"day": day, "total": 0, "by_sender": {}})
        k = self._sender_key(addr)
        if c["total"] >= self.cfg.goals_per_day:
            return False
        if c["by_sender"].get(k, 0) >= self.cfg.goals_per_sender_day:
            return False
        c["total"] += 1
        c["by_sender"][k] = c["by_sender"].get(k, 0) + 1
        return True

    def _start_goal(self, g):
        gid = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        links = mailmod.extract_links(g["text"], self.cfg.max_links)
        self.state.update(
            {
                "goal": dict(g, id=gid, links=links, status="capturing"),
                "questions": [],
                "plan_version": -1,
                "versions": [],
                "pending": ["capture", "plan", "checkpoint", "ask"],
                "attempts": 0,
                "stuck": "",
            }
        )
        self.log(f"new goal with {len(links)} link(s)")

    def _record_answer(self, msg):
        q = self.current_question()
        letter, text = parse_answer(
            mailmod.reply_body(msg), q["options"], q["pick"]
        )
        q.update(
            {"answer": text, "answer_letter": letter, "answered_at": utc_now()}
        )
        self.state["pending"] += ["plan", "checkpoint", "ask"]
        self.log(
            f"answer to {q['qid']}: "
            + (f"option {letter}" if letter else "free text")
        )

    # --- the step machine -------------------------------------------
    def run_pending(self):
        with self.lock:
            while self.state["pending"] and not self.state["stuck"]:
                step = self.state["pending"][0]
                try:
                    getattr(self, "_step_" + step)()
                except (
                    GatewayError,
                    CheckpointError,
                    ValueError,
                    OSError,
                ) as e:
                    self.state["attempts"] += 1
                    self.log(
                        f"step {step} failed (try {self.state['attempts']}): {str(e)[:160]}"
                    )
                    if self.state["attempts"] >= MAX_ATTEMPTS:
                        self.state["stuck"] = step
                        self.log(f"step {step} is stuck; use Retry on the page")
                    self.save()
                    return
                self.state["pending"].pop(0)
                self.state["attempts"] = 0
                self.save()

    def retry(self):
        with self.lock:
            self.state["stuck"] = ""
            self.state["attempts"] = 0
            self.save()
        self.run_pending()

    def _sources_for_prompt(self):
        out = []
        for s in self._sources_index():
            body = ""
            if s.get("md"):
                try:
                    with open(os.path.join(self.sources_dir, s["md"])) as f:
                        body = f.read(SOURCE_CHARS)
                except FileNotFoundError:
                    pass
            out.append(
                f"[S{s['n']}] {s['url']} (status {s.get('status')})\n{body}"
            )
        return "\n\n".join(out) or "(no sources)"

    def _sources_index(self):
        try:
            with open(os.path.join(self.sources_dir, "sources.json")) as f:
                return json.load(f)
        except FileNotFoundError:
            return []

    def _answers_for_prompt(self):
        lines = []
        for q in self.state["questions"]:
            if q.get("answer") is None:
                continue
            a = (
                f"option {q['answer_letter']}: {q['answer']}"
                if q.get("answer_letter")
                else q["answer"]
            )
            lines.append(f"{q['qid']}: {q['question']}\nAnswer: {a}")
        return "\n\n".join(lines) or "(none yet)"

    def _goal_text(self):
        g = self.state["goal"]
        return f"{g['subject']}\n\n{g['text']}"

    def _step_capture(self):
        capture_all(self.capture, self.state["goal"]["links"], self.sources_dir)
        self.state["goal"]["status"] = "interviewing"
        self.log("captured sources raw")

    def _step_plan(self):
        n = self.state["plan_version"] + 1
        text = self.model.complete(
            load_prompt(
                "plan",
                goal=self._goal_text(),
                sources=self._sources_for_prompt(),
                answers=self._answers_for_prompt(),
            )
        ).strip()
        if not text:
            raise ValueError("empty plan from model")
        os.makedirs(self.plans_dir, exist_ok=True)
        with open(os.path.join(self.plans_dir, f"v{n}.md"), "w") as f:
            f.write(text + "\n")
        self.state["plan_version"] = n
        self.log(f"wrote plan v{n}")

    def version_name(self):
        n = self.state["plan_version"]
        answered = [
            q for q in self.state["questions"] if q.get("answer") is not None
        ]
        label = answered[-1]["qid"] if (n > 0 and answered) else "intake"
        return f"v{n}-{label}"

    def _step_checkpoint(self):
        name = self.version_name()
        pc = self.state.get("pending_checkpoint")
        if not pc or pc.get("name") != name:
            pc = {"name": name, "nonce": secrets.token_hex(3)}
            self.state["pending_checkpoint"] = pc
            self.save()  # the snapshot holds this, so a resume can reconcile
        comment = f"{name} #{pc['nonce']}"
        cid = None
        for c in self.cp.list():  # resumed after a restart mid-create?
            if c.get("comment") == comment:
                cid = c["id"]
        if not cid:
            cid = self.cp.create(comment)
        self.state["versions"].append(
            {"name": name, "checkpoint_id": cid, "at": utc_now()}
        )
        self.state["pending_checkpoint"] = None
        self.log(f"checkpoint {cid} = {name}")

    def _step_ask(self):
        answered = [
            q for q in self.state["questions"] if q.get("answer") is not None
        ]
        # Drop an unsent or stale question (e.g. after a rewind).
        self.state["questions"] = answered
        if len(answered) >= self.cfg.max_questions:
            return self._draft_final()
        raw = self.model.complete(
            load_prompt(
                "question",
                goal=self._goal_text(),
                plan=self.plan_text(self.state["plan_version"]),
                answers=self._answers_for_prompt(),
            )
        )
        q = validate_question(first_json_object(raw))
        if q["done"]:
            return self._draft_final()
        n = len(answered) + 1
        q.update({"n": n, "qid": f"q{n}-{q.pop('topic')}", "answer": None})
        body = [q["question"], ""]
        body += [f"  {k}) {v}" for k, v in sorted(q["options"].items())]
        body += [
            "",
            f"My pick: {q['pick']}. {q['why']}",
            "",
            "Reply with a letter, or write your own answer.",
        ]
        if self.page_url:
            body += ["", f"The plan so far: {self.page_url}"]
        sent = self.mail.send(
            self.state["goal"]["from_addr"],
            f"[Alembic] Q{n}: {q['question'][:80]}",
            "\n".join(body),
        )
        q.update(
            {
                "sent_message_id": sent.get("message_id", ""),
                "sent_thread_id": sent.get("thread_id", ""),
                "sent_at": utc_now(),
            }
        )
        self.state["questions"].append(q)
        self.log(f"asked {q['qid']}")

    def _draft_final(self):
        page_line = (
            f"The page with every version: {self.page_url}"
            if self.page_url
            else ""
        )
        text = self.model.complete(
            load_prompt(
                "final",
                goal=self._goal_text(),
                plan=self.plan_text(self.state["plan_version"]),
                answers=self._answers_for_prompt(),
                page_line=page_line,
            )
        ).strip()
        self.state["outbox"].append(
            {
                "id": secrets.token_hex(4),
                "kind": "final",
                "to": self.state["goal"]["from_addr"],
                "subject": f"[Alembic] Your plan: {self.state['goal']['subject'][:80]}",
                "text": text,
                "status": "pending",
                "created_at": utc_now(),
            }
        )
        self.state["goal"]["status"] = "awaiting approval"
        self.log(
            "drafted the final plan mail; it waits for Approve on the page"
        )

    # --- page actions (all behind the admin token) --------------------
    def _outbox_item(self, item_id):
        for it in self.state["outbox"]:
            if it["id"] == item_id and it["status"] == "pending":
                return it
        raise KeyError(item_id)

    def edit(self, item_id, text):
        with self.lock:
            it = self._outbox_item(item_id)
            if it["kind"] != "final":
                raise KeyError(item_id)
            it["text"] = text
            self.log(f"edited outgoing mail {item_id}")
            self.save()

    def decline(self, item_id):
        with self.lock:
            it = self._outbox_item(item_id)
            it["status"] = "declined"
            self.log(f"declined {it['kind']} {item_id}; nothing sent")
            if it["kind"] == "final":
                self._close_goal()
            self.save()
        self.run_pending()

    def approve(self, item_id):
        with self.lock:
            it = self._outbox_item(item_id)
            if it["kind"] == "final":
                sent = self.mail.send(it["to"], it["subject"], it["text"])
                it.update(
                    {
                        "status": "sent",
                        "sent_at": utc_now(),
                        "message_id": sent.get("message_id", ""),
                    }
                )
                self.log(f"sent approved mail {item_id}")
                self._close_goal()
                self.save()
            elif it["kind"] == "restore":
                it["status"] = "approved"
                self.log(f"restore to {it['checkpoint_id']} approved")
                self.save()
                return self._do_restore(it["checkpoint_id"])
        self.run_pending()

    def request_restore(self, checkpoint_id):
        with self.lock:
            known = {c["id"] for c in self.cp.list()}
            if checkpoint_id not in known:
                raise KeyError(checkpoint_id)
            self.state["outbox"].append(
                {
                    "id": secrets.token_hex(4),
                    "kind": "restore",
                    "checkpoint_id": checkpoint_id,
                    "status": "pending",
                    "created_at": utc_now(),
                }
            )
            self.log(
                f"restore to {checkpoint_id} requested; it waits for Approve"
            )
            self.save()

    def _do_restore(self, checkpoint_id):
        # Docs: "Restore is destructive. Checkpoint first."
        self.cp.create(f"pre-restore #{secrets.token_hex(3)}")
        result = self.cp.restore(checkpoint_id)
        # Real Sprite: the environment restarts and we never get here for long.
        # Fake backend: the data dir was swapped; reload and resume.
        self.reload()
        with self.lock:
            self.log(f"restored to {checkpoint_id}")
            self.save()
        self.run_pending()
        return result

    def _close_goal(self):
        g = self.state["goal"]
        g["status"] = "closed"
        self.state["closed"].append(
            {"id": g["id"], "subject": g["subject"], "closed_at": utc_now()}
        )
        arch = os.path.join(self.data, "archive", g["id"])
        os.makedirs(arch, exist_ok=True)
        for d in (self.sources_dir, self.plans_dir):
            if os.path.isdir(d):
                shutil.move(d, os.path.join(arch, os.path.basename(d)))
        with open(os.path.join(arch, "goal.json"), "w") as f:
            json.dump(
                {
                    "goal": g,
                    "questions": self.state["questions"],
                    "versions": self.state["versions"],
                },
                f,
                indent=2,
            )
        self.log("goal closed")
        if self.state["queue"]:
            nxt = self.state["queue"].pop(0)
            self._start_goal(nxt)

    # --- polling -----------------------------------------------------
    def poll(self):
        """Read new allowlisted mail through the gateway. Oldest first."""
        if not self.cfg.intake_on or not self.mail.configured:
            return 0
        items = self.mail.list_received()
        new = [
            m
            for m in reversed(items)
            if m.get("message_id") not in self.state["seen"]
        ]
        for item in new:
            # Fetch the body only for allowlisted senders; others are refused as-is.
            if mailmod.is_allowed(
                mailmod.address_of(item.get("from", "")), self.cfg.allowlist
            ):
                mid = item["message_id"]
                try:
                    item = self.mail.get(mid, item.get("thread_id", "")) or item
                except (GatewayError, OSError, ValueError) as e:
                    # One unreadable message never blocks the rest. It is
                    # retried on later polls, then skipped after 5 tries.
                    n = self._fetch_failures.get(mid, 0) + 1
                    self._fetch_failures[mid] = n
                    if n == 1 or n >= 5:
                        with self.lock:
                            self.log(
                                f"could not fetch one message (try {n}, HTTP {getattr(e, 'status', '?')})"
                                + ("; skipped" if n >= 5 else "")
                            )
                            if n >= 5:
                                self.state["seen"].append(mid)
                            self.save()
                    continue
            self.handle(item)
        if not new:
            self.run_pending()
        return len(new)
