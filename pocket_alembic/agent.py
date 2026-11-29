"""The agent: many Alembics, one per goal, each with its own interview.

Flow for one Alembic
  create (mail or page) -> capture links raw -> plan v0
                        -> checkpoint "<id>-v0-intake" -> question 1
  answer (on the page)  -> plan vN -> checkpoint "<id>-vN-<qid>" -> next
  last answer           -> "plan ready" (stage "map")

Every step is recorded in the Alembic's "pending" list before it runs, so
a restart resumes where the saved state says. Steps run one at a time per
Alembic (a work lock), and the model and gateway calls run outside the
state lock, so the page never waits on a model call.

Storage: data/global.json (mail intake, caps, activity) and
data/alembics/<id>/ with state.json, sources/, plans/ and snapshots/.
"""

import difflib
import hashlib
import hmac
import json
import os
import queue
import re
import secrets
import shutil
import threading
import time
import urllib.parse
from datetime import UTC, datetime

from . import keys
from . import mail as mailmod
from .bus import Bus
from .capture import capture_one, slugify
from .checkpoint import CheckpointError
from .gateway import GatewayError
from .ids import new_id, valid_id
from .model import first_json_object, load_prompt

MAX_ATTEMPTS = 3
SOURCE_CHARS = 4000
TEXT_MAX = 2000
NAME_MAX = 40
STEPS = ("capture", "plan", "checkpoint", "ask")
STUCK_RETRY_SECONDS = 300


def utc_now():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_day():
    return datetime.now(UTC).strftime("%Y-%m-%d")


def empty_global():
    return {
        "seen": [],
        "refused": 0,
        "capped": 0,
        # {"day", "total", "by_sender": {digest: n}, "by_ip": {digest: n},
        #  "notices": [...]}. Keyed digests only, never an address or an IP.
        "goal_counts": {"day": "", "total": 0, "by_sender": {}, "by_ip": {}},
        "events": [],
    }


def new_alembic(aid, title, text, links, visibility, via):
    now = utc_now()
    return {
        "id": aid,
        "title": title,
        "visibility": visibility,
        "via": via,
        "created_at": now,
        "owner_digest": None,
        "contributor_digest": None,
        "sealed_contributor": None,
        "reveal": False,
        # "sources" | "interview" | "flux" | "map" | "locked"
        "stage": "sources",
        "goal": {"text": text, "created_at": now, "links": links},
        "sources": [],
        "details": [],
        # Each question: qid, n, text, options {A: ...}, pick, why,
        # status "open" | "answered" | "reopened", history [...] (phase B
        # appends {"rev", "text_before", "answer_before", "why_changed",
        # "by_source_url"}), answer, answer_letter, by, at.
        "questions": [],
        "done": False,
        "plan_version": -1,
        "plan_graph": {"nodes": [], "edges": []},  # phase B fills it
        "versions": [],
        "pending": [],
        "attempts": 0,
        "stuck": "",
        "stuck_at": 0,
        "pending_checkpoint": None,
        "restore_to": None,
        "rev": 0,
        "events": [],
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
    """Return (letter or None, answer text) for a free-text answer."""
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
    opts = {k: v[:300] for k, v in opts.items() if k in ("A", "B", "C")}
    if not (2 <= len(opts) <= 3) or not str(q.get("question", "")).strip():
        raise ValueError("question needs text and 2-3 options")
    pick = str(q.get("pick", "")).strip().upper()[:1]
    if pick not in opts:
        pick = sorted(opts)[0]
    topic = slugify("x://" + str(q.get("id") or "topic"), limit=24) or "topic"
    return {
        "done": False,
        "topic": topic,
        "question": str(q["question"]).strip()[:500],
        "options": opts,
        "pick": pick,
        "why": str(q.get("why", "")).strip()[:200],
    }


def clean_name(name):
    s = re.sub(r"[\x00-\x1f\x7f]+", " ", str(name or ""))
    s = re.sub(r"\s+", " ", s).strip()[:NAME_MAX]
    return s or "anonymous"


def clean_text(text):
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(text or "")).strip()
    if not s:
        raise ValueError("empty text")
    if len(s) > TEXT_MAX:
        raise ValueError(f"text is longer than {TEXT_MAX} characters")
    return s


def check_url(url):
    url = (url or "").strip()
    p = urllib.parse.urlparse(url)
    if (
        len(url) > 2000
        or p.scheme not in ("http", "https")
        or not p.netloc
        or re.search(r"\s", url)
    ):
        raise ValueError("a source must be an http(s) URL")
    return url


def title_from(text):
    first = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    first = re.sub(r"\s+", " ", first).strip()
    return (first[:77] + "...") if len(first) > 80 else (first or "Untitled")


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
        self.bus = Bus(cfg.max_streams)
        self.background = False
        self._queue = queue.Queue()
        self._queued = set()
        self._work_locks = {}
        self.data = os.path.abspath(cfg.data_dir)
        os.makedirs(self.data, exist_ok=True)
        self.secret = cfg.admin_token or self._local_secret()
        from .migrate import migrate_v1

        migrate_v1(self)
        self._load_all()

    # --- storage -----------------------------------------------------
    def _local_secret(self):
        p = os.path.join(self.data, ".secret")
        try:
            with open(p) as f:
                return f.read().strip()
        except FileNotFoundError:
            s = secrets.token_urlsafe(32)
            with open(p, "w") as f:
                f.write(s)
            os.chmod(p, 0o600)
            return s

    @property
    def global_path(self):
        return os.path.join(self.data, "global.json")

    @property
    def alembics_dir(self):
        return os.path.join(self.data, "alembics")

    def alembic_dir(self, aid):
        if not valid_id(aid):
            raise KeyError(aid)
        return os.path.join(self.alembics_dir, aid)

    def sources_dir(self, aid):
        return os.path.join(self.alembic_dir(aid), "sources")

    def plans_dir(self, aid):
        return os.path.join(self.alembic_dir(aid), "plans")

    def snaps_dir(self, aid):
        return os.path.join(self.alembic_dir(aid), "snapshots")

    @staticmethod
    def _write_json(path, obj):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(obj, f, indent=2)
        os.replace(tmp, path)

    def _load_all(self):
        with self.lock:
            g = empty_global()
            try:
                with open(self.global_path) as f:
                    g.update(json.load(f))
            except FileNotFoundError:
                pass
            self.g = g
            self.alembics = {}
            if os.path.isdir(self.alembics_dir):
                for aid in sorted(os.listdir(self.alembics_dir)):
                    p = os.path.join(self.alembics_dir, aid, "state.json")
                    if valid_id(aid) and os.path.isfile(p):
                        with open(p) as f:
                            base = new_alembic(aid, "", "", [], "private", "")
                            base.update(json.load(f))
                            self.alembics[aid] = base

    def reload(self):
        """Re-read everything from disk (after a whole-Sprite restore)."""
        self._load_all()
        with self.lock:
            for aid, a in self.alembics.items():
                self.bus.notify(aid, a["rev"], ["version", "stage"], index=True)

    @property
    def events(self):
        return self.g["events"]

    def save_global(self):
        with self.lock:
            self._write_json(self.global_path, self.g)

    def save_alembic(self, a):
        with self.lock:
            self._write_json(
                os.path.join(self.alembic_dir(a["id"]), "state.json"), a
            )

    def touch(self, a, kinds):
        """Record a change: bump rev, save, wake the live streams."""
        with self.lock:
            a["rev"] += 1
            self.save_alembic(a)
            index = a["visibility"] == "public" or "visibility" in kinds
            self.bus.notify(a["id"], a["rev"], kinds, index=index)

    def log(self, text, aid=None):
        """Activity line. Never a key, an address or an IP."""
        with self.lock:
            self.g["events"].append({"at": utc_now(), "text": text, "aid": aid})
            self.g["events"] = self.g["events"][-80:]
            if aid and aid in self.alembics:
                ev = self.alembics[aid].setdefault("events", [])
                ev.append({"at": utc_now(), "text": text})
                del ev[:-50]

    def public_events(self, limit=20):
        """Activity for the index: a private Alembic's id is never shown."""
        out = []
        with self.lock:
            private = [i for i, a in self.alembics.items() if a["visibility"] != "public"]
            for ev in reversed(self.g["events"][-limit:]):
                aid = ev.get("aid")
                a = self.alembics.get(aid) if aid else None
                if aid and not (a and a["visibility"] == "public"):
                    label = "a private Alembic"
                else:
                    label = aid or ""
                text = ev["text"]
                for pid in private:  # belt and braces: no private id in a line
                    text = text.replace(pid, "a private Alembic")
                out.append({"at": ev["at"], "text": text, "who": label})
        return out

    def plan_text(self, aid, n):
        try:
            with open(os.path.join(self.plans_dir(aid), f"v{n}.md")) as f:
                return f.read()
        except (FileNotFoundError, KeyError):
            return ""

    def plan_diff(self, aid, n):
        if n < 1:
            return []
        a = self.plan_text(aid, n - 1).splitlines()
        b = self.plan_text(aid, n).splitlines()
        return list(
            difflib.unified_diff(a, b, f"v{n - 1}", f"v{n}", lineterm="", n=1)
        )

    # --- keys and roles ------------------------------------------------
    def _digest(self, aid, role, key):
        return keys.digest(self.secret, aid, role, key)

    def role(self, aid, key=None, admin=False):
        """ "owner" | "contributor" | "viewer" | None (= do not show it)."""
        with self.lock:
            a = self.alembics.get(aid)
            if not a:
                return None
            if admin:
                return "owner"
            if key and keys.matches(
                self.secret, aid, "owner", key, a["owner_digest"]
            ):
                return "owner"
            if key and keys.matches(
                self.secret, aid, "contributor", key, a["contributor_digest"]
            ):
                return "contributor"
            return "viewer" if a["visibility"] == "public" else None

    def reveal_keys(self, aid, owner_key):
        """(owner key, contributor key) once, for the first owner visit."""
        with self.lock:
            a = self.alembics.get(aid)
            if not a or not a.get("reveal"):
                return None
            if not keys.matches(
                self.secret, aid, "owner", owner_key, a["owner_digest"]
            ):
                return None
            ck = None
            if a.get("sealed_contributor"):
                ck = keys.unseal(owner_key, aid, a["sealed_contributor"])
            a["reveal"] = False
            a["sealed_contributor"] = None
            self.save_alembic(a)
            return owner_key, ck

    def rotate_contributor(self, aid):
        with self.lock:
            a = self._get(aid)
            ck = keys.new_key()
            a["contributor_digest"] = self._digest(aid, "contributor", ck)
            a["sealed_contributor"] = None
            self.log(
                "a new contributor link was made; the old one stopped working",
                aid,
            )
            self.save_alembic(a)
            return ck

    def _get(self, aid):
        a = self.alembics.get(aid)
        if not a:
            raise KeyError(aid)
        return a

    # --- create --------------------------------------------------------
    def create(
        self,
        idea,
        links,
        visibility="private",
        via="page",
        title=None,
        kick=True,
        owner_key=True,
    ):
        """New Alembic. Returns (id, owner key, contributor key); keys are
        never stored raw. owner_key=False makes one only the admin owns."""
        idea = clean_text(idea)
        if visibility not in ("public", "private"):
            visibility = "private"
        links = [check_url(u) for u in links if u][: self.cfg.max_links]
        with self.lock:
            taken = set(self.alembics)
            if os.path.isdir(self.alembics_dir):
                taken |= set(os.listdir(self.alembics_dir))
            aid = new_id(taken)
            a = new_alembic(
                aid,
                (title or title_from(idea))[:120],
                idea,
                links,
                visibility,
                via,
            )
            ok = ck = None
            if owner_key:
                ok, ck = keys.new_key(), keys.new_key()
                a["owner_digest"] = self._digest(aid, "owner", ok)
                a["contributor_digest"] = self._digest(aid, "contributor", ck)
                a["sealed_contributor"] = keys.seal(ok, aid, ck)
                a["reveal"] = True
            for n, url in enumerate(links, start=1):
                a["sources"].append(self._source_entry(n, url, "owner"))
            a["pending"] = list(STEPS)
            self.alembics[aid] = a
            self.log(f"new Alembic ({via}) with {len(links)} link(s)", aid)
            self.touch(a, ["source", "stage"])
            self.save_global()
        if kick:
            self.kick(aid)
        return aid, ok, ck

    @staticmethod
    def _source_entry(n, url, by):
        return {
            "n": n,
            "url": url,
            "title": "",
            "fetched_at": "",
            "status": "pending",
            "bytes": 0,
            "html": None,
            "md": None,
            "by": by,
            "comments": [],  # phase B: [{"by", "text", "at"}]
        }

    # --- caps (shared by mail and the page) -----------------------------
    def _who(self, kind, value):
        return hmac.new(
            self.secret.encode(),
            f"{kind}:{value.lower()}".encode(),
            hashlib.sha256,
        ).hexdigest()[:16]

    def _count_goal(self, kind, value, per_who):
        """Count one new Alembic if it fits today's caps. (ok, why)."""
        with self.lock:
            c = self.g.setdefault("goal_counts", {})
            if c.get("day") != utc_day():
                c.clear()
                c.update(
                    {"day": utc_day(), "total": 0, "by_sender": {}, "by_ip": {}}
                )
            bucket = c.setdefault("by_" + kind, {})
            k = self._who(kind, value)
            if c["total"] >= self.cfg.goals_per_day:
                return False, "day"
            if bucket.get(k, 0) >= per_who:
                return False, kind
            c["total"] += 1
            bucket[k] = bucket.get(k, 0) + 1
            self.save_global()
            return True, ""

    def page_create_ok(self, ip):
        return self._count_goal(
            "ip", ip or "unknown", self.cfg.page_goals_per_ip_day
        )

    # --- mail intake -----------------------------------------------------
    def handle(self, raw_msg):
        """Process one inbound message (from a poll or a verified webhook)."""
        if not self.cfg.intake_on:
            return "intake-off"
        msg = mailmod.normalize(raw_msg)
        reply = None
        with self.lock:
            mid = msg["message_id"]
            if mid and mid in self.g["seen"]:
                return "seen"
            if mid:
                self.g["seen"].append(mid)
                self.g["seen"] = self.g["seen"][-500:]
            ok, reason = mailmod.accept(msg, self.cfg.allowlist)
            if not ok:
                self.g["refused"] += 1
                self.log(f"refused one message ({reason}); no reply sent")
                self.save_global()
                return "refused"
            if msg["in_reply_to"] or msg["subject"].lower().startswith("re:"):
                self.log("ignored a reply mail: the interview runs on the page")
                self.save_global()
                return "reply"
            if not self._count_goal(
                "sender", msg["from_addr"], self.cfg.goals_per_sender_day
            )[0]:
                self.g["capped"] += 1
                if self._notice_once(msg["from_addr"], "cap"):
                    reply = (
                        "Over today's limit",
                        "Thanks for trying the Pocket Alembic. It takes a few new"
                        " Alembics per sender (and per day overall) so the experiment"
                        " stays cheap, and today's limit is reached. Please try"
                        " again tomorrow (UTC).",
                    )
                self.log(
                    "a new Alembic was over the daily cap; one polite reply at most"
                )
                self.save_global()
                result = "capped"
            else:
                text = msg["text"] or mailmod.reply_body(msg) or msg["subject"]
                aid, okey, ckey = self.create(
                    text,
                    mailmod.extract_links(text, self.cfg.max_links),
                    visibility="private",
                    via="mail",
                    title=title_from(msg["subject"] or text),
                    kick=False,
                )
                reply = (
                    f"Your Alembic {aid} is ready",
                    self._creation_text(aid, okey, ckey),
                )
                result = "alembic"
        if reply:
            self._polite(msg, *reply)
        if result == "alembic":
            self.kick(aid)
        return result

    def link(self, aid, key=None):
        base = (self.page_url or "").rstrip("/")
        return f"{base}/a/{aid}" + (f"?k={key}" if key else "")

    def _creation_text(self, aid, okey, ckey):
        return "\n".join(
            [
                f"Your Alembic is ready. Its ID is {aid}.",
                "",
                "Owner link: answer the interview, change settings. Keep it to yourself.",
                self.link(aid, okey),
                "",
                "Contributor link: share it. Holders can add sources and notes.",
                self.link(aid, ckey),
                "",
                "It is private: only these two links open it. The first question",
                "waits on the page, one question at a time. This is the only mail",
                "the Alembic sends you.",
            ]
        )

    def _notice_once(self, addr, kind):
        c = self.g.setdefault("goal_counts", {})
        seen = c.setdefault("notices", [])
        k = kind + ":" + self._who("sender", addr)
        if k in seen:
            return False
        seen.append(k)
        return True

    def _polite(self, msg, subject, text):
        """One reply to an authenticated sender. Failure is logged only."""
        try:
            self.mail.send(
                msg["from_addr"],
                f"{subject} (Re: {msg['subject'][:60]})",
                text,
                in_reply_to=msg["message_id"] or None,
            )
        except (mailmod.RelayRefused, GatewayError, OSError, ValueError) as e:
            self.log(f"reply mail failed: {type(e).__name__}")
            self.save_global()

    def poll(self):
        """Read new allowlisted mail through the gateway. Oldest first."""
        if not self.cfg.intake_on or not self.mail.configured:
            self.resume_all()
            return 0
        items = self.mail.list_received()
        new = [
            m
            for m in reversed(items)
            if m.get("message_id") not in self.g["seen"]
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
                                self.g["seen"].append(mid)
                            self.save_global()
                    continue
            self.handle(item)
        self.resume_all()
        return len(new)

    # --- page actions ----------------------------------------------------
    def _open_question(self, a):
        for q in a["questions"]:
            if q.get("status") in ("open", "reopened"):
                return q
        return None

    def _writable(self, a):
        if a["stage"] == "locked":
            raise PermissionError("this Alembic is locked")

    def answer(self, aid, qid, letter=None, text=None, by="owner"):
        with self.lock:
            a = self._get(aid)
            self._writable(a)
            q = self._open_question(a)
            if not q or q["qid"] != qid:
                raise ValueError("that question is not open")
            if letter:
                letter = str(letter).strip().upper()[:1]
                if letter not in q["options"]:
                    raise ValueError("no such option")
                ans = q["options"][letter]
            else:
                letter, ans = parse_answer(
                    clean_text(text), q["options"], q["pick"]
                )
            q.update(
                {
                    "answer": ans,
                    "answer_letter": letter,
                    "by": clean_name(by),
                    "at": utc_now(),
                    "status": "answered",
                }
            )
            a["pending"] += ["plan", "checkpoint", "ask"]
            self.log(
                f"answer to {q['qid']}: "
                + (f"option {letter}" if letter else "free text"),
                aid,
            )
            self.touch(a, ["answer"])
        self.kick(aid)

    def add_source(self, aid, url, by):
        url = check_url(url)
        with self.lock:
            a = self._get(aid)
            self._writable(a)
            if len(a["sources"]) >= self.cfg.max_sources:
                raise ValueError("this Alembic has its full set of sources")
            if any(s["url"] == url for s in a["sources"]):
                raise ValueError("that source is already here")
            a["sources"].append(
                self._source_entry(len(a["sources"]) + 1, url, clean_name(by))
            )
            self.log("a source was added; it feeds the next plan version", aid)
            self.touch(a, ["source"])
        self.kick(aid)

    def add_detail(self, aid, text, by):
        text = clean_text(text)
        with self.lock:
            a = self._get(aid)
            self._writable(a)
            if len(a["details"]) >= self.cfg.max_details:
                raise ValueError("this Alembic has its full set of notes")
            a["details"].append(
                {"by": clean_name(by), "text": text, "at": utc_now()}
            )
            self.log("a note was added; it feeds the next plan version", aid)
            self.touch(a, ["detail"])

    def set_visibility(self, aid, visibility):
        if visibility not in ("public", "private"):
            raise ValueError("visibility is public or private")
        with self.lock:
            a = self._get(aid)
            if a["visibility"] != visibility:
                a["visibility"] = visibility
                self.log(f"visibility set to {visibility}", aid)
                self.touch(a, ["visibility"])

    def _natural_stage(self, a):
        if a["done"]:
            return "map"
        if a["questions"]:
            return "interview"
        return "sources"

    def _set_stage(self, a, stage):
        if a["stage"] != "locked":
            a["stage"] = stage

    def set_locked(self, aid, locked):
        with self.lock:
            a = self._get(aid)
            new = "locked" if locked else self._natural_stage(a)
            if a["stage"] != new:
                a["stage"] = new
                self.log("locked" if locked else "unlocked", aid)
                self.touch(a, ["stage"])

    def restore(self, aid, n):
        """Rewind ONE Alembic to version n from its own on-disk snapshot.
        Other Alembics and the Sprite are untouched."""
        n = int(n)
        with self.lock:
            a = self._get(aid)
            if not any(v["n"] == n for v in a["versions"]):
                raise KeyError(n)
            if not os.path.isfile(
                os.path.join(self.snaps_dir(aid), f"v{n}", "state.json")
            ):
                raise KeyError(n)
            a["restore_to"] = n
            self.save_alembic(a)
        self.kick(aid)

    def _do_restore(self, aid, n):
        """Runs under the work lock, between steps."""
        with self.lock:
            a = self._get(aid)
            snap_dir = os.path.join(self.snaps_dir(aid), f"v{n}")
            with open(os.path.join(snap_dir, "state.json")) as f:
                snap = json.load(f)
            # A safety copy of the state before the rewind.
            self._write_json(
                os.path.join(self.snaps_dir(aid), "pre-restore.json"), a
            )
            plan = os.path.join(snap_dir, "plan.md")
            if os.path.isfile(plan):
                os.makedirs(self.plans_dir(aid), exist_ok=True)
                shutil.copyfile(
                    plan, os.path.join(self.plans_dir(aid), f"v{n}.md")
                )
            # Rewind the interview and the plan. Sources and notes are kept:
            # they are inputs, and the next plan version reads them.
            a["questions"] = snap["questions"]
            a["plan_version"] = snap["plan_version"]
            a["plan_graph"] = snap.get("plan_graph") or {
                "nodes": [],
                "edges": [],
            }
            a["versions"] = [v for v in a["versions"] if v["n"] <= n]
            a["done"] = False
            a["pending"] = ["ask"]
            a["attempts"] = 0
            a["stuck"] = ""
            a["pending_checkpoint"] = None
            a["restore_to"] = None
            self._set_stage(a, self._natural_stage(a))
            self.log(f"restored to v{n} (this Alembic only)", aid)
            self.touch(a, ["version", "plan", "question", "stage"])

    def restore_sprite(self, checkpoint_id):
        """Admin only: rewind the WHOLE Sprite (every Alembic) to a checkpoint."""
        known = {c["id"] for c in self.cp.list()}
        if checkpoint_id not in known:
            raise KeyError(checkpoint_id)
        # Docs: "Restore is destructive. Checkpoint first."
        self.cp.create(f"pre-restore #{secrets.token_hex(3)}")
        result = self.cp.restore(checkpoint_id)
        # Real Sprite: the environment restarts and we never get here for long.
        # Fake backend: the data dir was swapped; reload and resume.
        self.reload()
        with self.lock:
            self.log(f"whole Sprite restored to checkpoint {checkpoint_id}")
            self.save_global()
        self.resume_all()
        return result

    def retry(self, aid):
        with self.lock:
            a = self._get(aid)
            a["stuck"] = ""
            a["attempts"] = 0
            self.save_alembic(a)
        self.kick(aid)

    # --- the step machine -------------------------------------------
    def kick(self, aid):
        """Run an Alembic's pending work: now (tests) or on a worker."""
        if not self.background:
            return self.run_pending(aid)
        with self.lock:
            if aid in self._queued:
                return None
            self._queued.add(aid)
        self._queue.put(aid)
        return None

    def start_workers(self, n=2):
        self.background = True
        for _ in range(n):
            threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self):
        while True:
            aid = self._queue.get()
            with self.lock:
                self._queued.discard(aid)
            try:
                self.run_pending(aid)
            except Exception as e:  # a worker never dies
                self.log(f"worker error: {type(e).__name__}", aid)

    def resume_all(self):
        """Kick every Alembic with work left; unstick old stuck steps."""
        now = time.time()
        todo = []
        with self.lock:
            for aid, a in self.alembics.items():
                if (
                    a["stuck"]
                    and now - a.get("stuck_at", 0) > STUCK_RETRY_SECONDS
                ):
                    a["stuck"], a["attempts"] = "", 0
                if (
                    (a["pending"] and not a["stuck"])
                    or a.get("restore_to") is not None
                    or any(s["status"] == "pending" for s in a["sources"])
                ):
                    todo.append(aid)
        for aid in todo:
            self.kick(aid)

    def _work_lock(self, aid):
        with self.lock:
            return self._work_locks.setdefault(aid, threading.Lock())

    def run_pending(self, aid):
        with self._work_lock(aid):
            while True:
                with self.lock:
                    a = self.alembics.get(aid)
                    if not a:
                        return
                    restore_to = a.get("restore_to")
                if restore_to is not None:
                    self._do_restore(aid, restore_to)
                    continue
                self._capture_pending(aid)
                with self.lock:
                    a = self.alembics.get(aid)
                    if not a or not a["pending"] or a["stuck"]:
                        return
                    step = a["pending"][0]
                try:
                    getattr(self, "_step_" + step)(aid)
                except (
                    GatewayError,
                    CheckpointError,
                    ValueError,
                    OSError,
                ) as e:
                    with self.lock:
                        a["attempts"] += 1
                        self.log(
                            f"step {step} failed (try {a['attempts']}): {type(e).__name__}",
                            aid,
                        )
                        if a["attempts"] >= MAX_ATTEMPTS:
                            a["stuck"] = step
                            a["stuck_at"] = time.time()
                            self.log(
                                f"step {step} is stuck; it retries in a few minutes",
                                aid,
                            )
                        self.save_alembic(a)
                        if not a["stuck"]:
                            continue
                    return
                with self.lock:
                    if a["pending"] and a["pending"][0] == step:
                        a["pending"].pop(0)
                    a["attempts"] = 0
                    self.save_alembic(a)

    def _capture_pending(self, aid):
        """Capture every source still marked pending, one at a time."""
        while True:
            with self.lock:
                a = self.alembics.get(aid)
                if not a:
                    return
                todo = next(
                    (s for s in a["sources"] if s["status"] == "pending"), None
                )
                if not todo:
                    return
                n, url = todo["n"], todo["url"]
                sdir = self.sources_dir(aid)
            entry = capture_one(self.capture, url, n, sdir)
            with self.lock:
                for s in a["sources"]:
                    if s["n"] == n and s["url"] == url:
                        s.update(entry)
                self.touch(a, ["source"])

    def _sources_for_prompt(self, a):
        out = []
        for s in a["sources"]:
            body = ""
            if s.get("md"):
                try:
                    with open(
                        os.path.join(self.sources_dir(a["id"]), s["md"])
                    ) as f:
                        body = f.read(SOURCE_CHARS)
                except FileNotFoundError:
                    pass
            out.append(
                f"[S{s['n']}] {s['url']} (status {s.get('status')})\n{body}"
            )
        return "\n\n".join(out) or "(no sources)"

    @staticmethod
    def _details_for_prompt(a):
        lines = [f"- from {d['by']}: {d['text']}" for d in a["details"]]
        return "\n".join(lines) or "(none)"

    @staticmethod
    def _answers_for_prompt(a):
        lines = []
        for q in a["questions"]:
            if q.get("status") != "answered":
                continue
            ans = (
                f"option {q['answer_letter']}: {q['answer']}"
                if q.get("answer_letter")
                else q["answer"]
            )
            lines.append(f"{q['qid']}: {q['text']}\nAnswer: {ans}")
        return "\n\n".join(lines) or "(none yet)"

    @staticmethod
    def _goal_text(a):
        t, g = a["title"], a["goal"]["text"]
        if a.get("via") == "page" or g.startswith(t.rstrip(".")):
            return g
        return f"{t}\n\n{g}"

    def _step_capture(self, aid):
        self._capture_pending(aid)
        with self.lock:
            self.log("captured sources raw", aid)

    def _step_plan(self, aid):
        with self.lock:
            a = self._get(aid)
            n = a["plan_version"] + 1
            prompt = load_prompt(
                "plan",
                goal=self._goal_text(a),
                sources=self._sources_for_prompt(a),
                details=self._details_for_prompt(a),
                answers=self._answers_for_prompt(a),
            )
        text = self.model.complete(prompt).strip()
        if not text:
            raise ValueError("empty plan from model")
        with self.lock:
            os.makedirs(self.plans_dir(aid), exist_ok=True)
            with open(os.path.join(self.plans_dir(aid), f"v{n}.md"), "w") as f:
                f.write(text + "\n")
            a["plan_version"] = n
            self.log(f"wrote plan v{n}", aid)
            self.touch(a, ["plan"])

    def version_name(self, a):
        n = a["plan_version"]
        answered = [q for q in a["questions"] if q.get("status") == "answered"]
        label = answered[-1]["qid"] if (n > 0 and answered) else "intake"
        return f"{a['id']}-v{n}-{label}"

    def _snapshot(self, a):
        """This Alembic's own copy of version N: what a restore reads."""
        n = a["plan_version"]
        d = os.path.join(self.snaps_dir(a["id"]), f"v{n}")
        os.makedirs(d, exist_ok=True)
        self._write_json(
            os.path.join(d, "state.json"),
            {
                "n": n,
                "questions": a["questions"],
                "plan_version": n,
                "plan_graph": a["plan_graph"],
                "sources": a["sources"],
                "details": a["details"],
                "at": utc_now(),
            },
        )
        src = os.path.join(self.plans_dir(a["id"]), f"v{n}.md")
        if os.path.isfile(src):
            shutil.copyfile(src, os.path.join(d, "plan.md"))

    def _step_checkpoint(self, aid):
        with self.lock:
            a = self._get(aid)
            name = self.version_name(a)
            pc = a.get("pending_checkpoint")
            if not pc or pc.get("name") != name:
                pc = {"name": name, "nonce": secrets.token_hex(3)}
                a["pending_checkpoint"] = pc
                self.save_alembic(
                    a
                )  # the checkpoint holds this, so a resume can reconcile
            self._snapshot(a)
            comment = f"{name} #{pc['nonce']}"
        cid = None
        for c in self.cp.list():  # resumed after a restart mid-create?
            if c.get("comment") == comment:
                cid = c["id"]
        if not cid:
            cid = self.cp.create(comment)
        with self.lock:
            a["versions"].append(
                {
                    "name": name,
                    "n": a["plan_version"],
                    "checkpoint": cid,
                    "at": utc_now(),
                }
            )
            a["pending_checkpoint"] = None
            self.log(f"checkpoint {cid} = {name[len(aid) + 1 :]}", aid)
            self.touch(a, ["version"])

    def _step_ask(self, aid):
        with self.lock:
            a = self._get(aid)
            answered = [
                q for q in a["questions"] if q.get("status") == "answered"
            ]
            # Drop a stale open question (e.g. after a rewind).
            a["questions"] = answered
            if len(answered) >= self.cfg.max_questions:
                return self._finish(a)
            prompt = load_prompt(
                "question",
                goal=self._goal_text(a),
                plan=self.plan_text(aid, a["plan_version"]),
                details=self._details_for_prompt(a),
                answers=self._answers_for_prompt(a),
            )
        q = validate_question(first_json_object(self.model.complete(prompt)))
        with self.lock:
            if q["done"]:
                return self._finish(a)
            n = len(a["questions"]) + 1
            a["questions"].append(
                {
                    "n": n,
                    "qid": f"q{n}-{q['topic']}",
                    "text": q["question"],
                    "options": q["options"],
                    "pick": q["pick"],
                    "why": q["why"],
                    "status": "open",
                    "history": [],
                    "answer": None,
                    "answer_letter": None,
                    "by": None,
                    "at": utc_now(),
                }
            )
            self._set_stage(a, "interview")
            self.log(f"asked q{n}", aid)
            self.touch(a, ["question", "stage"])
        return None

    def _finish(self, a):
        a["done"] = True
        self._set_stage(a, "map")
        self.log("plan ready", a["id"])
        self.touch(a, ["question", "stage"])

    # --- JSON for the page ------------------------------------------------
    @staticmethod
    def _options(q):
        return [
            {"letter": k, "text": v} for k, v in sorted(q["options"].items())
        ]

    def alembic_json(self, aid, role):
        """The contract shape the page and the kit render from."""
        with self.lock:
            a = self._get(aid)
            n = a["plan_version"]
            cur = self._open_question(a)
            answered = [
                q for q in a["questions"] if q.get("status") == "answered"
            ]
            contributors = []
            for x in a["sources"] + a["details"]:
                if x["by"] not in ("owner", *contributors):
                    contributors.append(x["by"])
            vs = a["versions"]

            def raw(f):
                return f"/a/{aid}/sources/{f}" if f else None

            return {
                "id": aid,
                "title": a["title"],
                "visibility": a["visibility"],
                "role": role,
                "rev": a["rev"],
                "stage": a["stage"],
                "goal": {
                    "text": a["goal"]["text"],
                    "created_at": a["goal"]["created_at"],
                },
                "sources": [
                    {
                        "n": s["n"],
                        "url": s["url"],
                        "title": s.get("title", ""),
                        "fetched_at": s.get("fetched_at", ""),
                        "status": s.get("status"),
                        "bytes": s.get("bytes", 0),
                        "raw": {
                            "html": raw(s.get("html")),
                            "md": raw(s.get("md")),
                        },
                        "by": s["by"],
                        "comments": list(s.get("comments", [])),
                    }
                    for s in a["sources"]
                ],
                "details": [dict(d) for d in a["details"]],
                "interview": {
                    "current": (
                        {
                            "qid": cur["qid"],
                            "text": cur["text"],
                            "options": self._options(cur),
                            "pick": cur["pick"],
                            "why": cur["why"],
                            "status": cur["status"],
                            "history": list(cur.get("history", [])),
                        }
                        if cur
                        else None
                    ),
                    "answered": [
                        {
                            "qid": q["qid"],
                            "text": q["text"],
                            "options": self._options(q),
                            "pick": q["pick"],
                            "answer": q["answer"],
                            "answer_letter": q["answer_letter"],
                            "by": q.get("by"),
                            "at": q.get("at"),
                            "status": q["status"],
                            "history": list(q.get("history", [])),
                        }
                        for q in answered
                    ],
                    "max": self.cfg.max_questions,
                    "done": bool(a["done"]),
                },
                "plan": {
                    "version": n,
                    "text": self.plan_text(aid, n) if n >= 0 else "",
                    "changed_since_prev": "\n".join(self.plan_diff(aid, n)),
                    "graph": a["plan_graph"],
                },
                "versions": [
                    {
                        "name": v["name"],
                        "n": v["n"],
                        "checkpoint": v["checkpoint"],
                        "at": v["at"],
                        "current": i == len(vs) - 1,
                    }
                    for i, v in enumerate(vs)
                ],
                "contributors": contributors,
                "counts": {
                    "sources": len(a["sources"]),
                    "answers": len(answered),
                },
            }

    def public_alembics(self):
        with self.lock:
            return sorted(
                (
                    a
                    for a in self.alembics.values()
                    if a["visibility"] == "public"
                ),
                key=lambda a: a["created_at"],
            )

    def index_json(self):
        with self.lock:
            pubs = self.public_alembics()
            nodes = [
                {
                    "id": a["id"],
                    "title": a["title"],
                    "sources": len(a["sources"]),
                    "answers": sum(
                        1
                        for q in a["questions"]
                        if q.get("status") == "answered"
                    ),
                    "public": True,
                }
                for a in pubs
            ]
            # Two public Alembics link when they share a source URL's domain.
            doms = {
                a["id"]: {
                    re.sub(
                        r"^www\.",
                        "",
                        urllib.parse.urlparse(s["url"]).netloc.lower(),
                    )
                    for s in a["sources"]
                }
                for a in pubs
            }
            links = []
            for i, x in enumerate(pubs):
                for y in pubs[i + 1 :]:
                    if doms[x["id"]] & doms[y["id"]]:
                        links.append({"source": x["id"], "target": y["id"]})
            return {"rev": self.bus.index_rev, "nodes": nodes, "links": links}
