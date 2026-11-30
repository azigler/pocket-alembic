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
from .loop import before_reopen, validate_reread
from .model import (
    FIELD_MAX,
    GOAL_MAX,
    SOURCE_MAX,
    clip,
    first_json_object,
    load_prompt,
)
from .plangraph import (
    eject_json,
    eject_md,
    registered_domain,
    topo_order,
    traverse,
    url_key,
    validate_graph,
)

MAX_ATTEMPTS = 3
SOURCE_CHARS = SOURCE_MAX  # one source's text in a plan prompt
TEXT_MAX = 2000
NAME_MAX = 40
STEPS = ("capture", "plan", "checkpoint", "ask")
STUCK_RETRY_SECONDS = 90
PLAN_TOKENS = 2400
COMMENT_MAX = 1000
COMMENT_TARGETS = ("source", "question", "node")
NOTE_KINDS = {
    "comment": ("comment", "comments"),
    "source": ("source", "sources"),
    "note": ("note", "notes"),
    "answer": ("answer", "answers"),
    "reply": ("agent reply", "agent replies"),
    "change": ("question change", "question changes"),
}
AGENT_NAME = "Alembic"
PAUSED_TEXT = "today's budget is used"


class BudgetPaused(Exception):
    """Today's spend budget is used: the step waits for the next UTC day."""


class Locked(Exception):
    """The Alembic was locked while a step ran: drop the step's result."""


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
        "plan_graph": {"nodes": [], "edges": []},
        "plan_repairs": [],
        "plan_label": None,
        "next_label": None,
        # The owner's done marks, kept across plan versions: {node id: bool}.
        "done_marks": {},
        # Comments on a source, a question or a plan node:
        # {"id", "on": {"kind", "ref"}, "by", "text", "at", "agent",
        #  "reply_to"}. The agent's replies are comments by "Alembic".
        "comments": [],
        "next_comment": 1,
        # The feedback loop's inbox: every new source, comment, note and
        # answer. "reread" = the loop has read it; "folded" = the plan
        # version it went into (None until a plan step folds it).
        "inbox": [],
        "last_event_at": 0,
        # The owner's notifications: {"kind", "text", "at", "read"}.
        "notifications": [],
        "max_questions": None,  # None = the Sprite's ALEMBIC_MAX_QUESTIONS
        "direction": "",
        "seed_id": None,
        "copied_from": None,
        "versions": [],
        "pending": [],
        "attempts": 0,
        "stuck": "",
        "stuck_at": 0,
        # "budget" while a step waits for tomorrow's spend budget.
        "paused": None,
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


def ip_bucket(ip):
    """The per-visitor cap's key: an IPv4 address as is, an IPv6 address by
    its /64 (one home or phone gets a whole /64, so a new address per
    request must not mean a new share of the cap)."""
    import ipaddress

    try:
        addr = ipaddress.ip_address((ip or "").strip())
    except ValueError:
        return (ip or "").strip()
    if addr.version == 6:
        if addr.ipv4_mapped:
            return str(addr.ipv4_mapped)
        return str(ipaddress.ip_network(f"{addr}/64", strict=False))
    return str(addr)


def validate_question(q):
    if not isinstance(q, dict):
        raise ValueError("question is not an object")
    if q.get("done"):
        return {"done": True}
    raw = q.get("options") or {}
    if isinstance(raw, list):  # ["text", ...] or [{"letter", "text"}, ...]
        conv = {}
        for i, o in enumerate(raw[:3]):
            if isinstance(o, dict):
                conv[str(o.get("letter") or "ABC"[i])] = o.get("text", "")
            else:
                conv["ABC"[i]] = o
        raw = conv
    if not isinstance(raw, dict):
        raise ValueError("question options are not a list or an object")
    opts = {
        str(k).strip().upper()[:1]: str(v).strip()
        for k, v in raw.items()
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
            self.adopt_new(notify=False)

    def _read_alembic(self, aid):
        p = os.path.join(self.alembics_dir, aid, "state.json")
        with open(p) as f:
            base = new_alembic(aid, "", "", [], "private", "")
            base.update(json.load(f))
        # Phase A kept source comments on the source itself: move them.
        for s in base["sources"]:
            for c in s.pop("comments", None) or []:
                base["comments"].append(
                    {
                        "id": f"c{base['next_comment']}",
                        "on": {"kind": "source", "ref": str(s["n"])},
                        "by": c.get("by", "anonymous"),
                        "text": c.get("text", ""),
                        "at": c.get("at", ""),
                        "agent": c.get("by") == AGENT_NAME,
                        "reply_to": None,
                    }
                )
                base["next_comment"] += 1
        return base

    def adopt_new(self, notify=True):
        """Load Alembic folders that appeared on disk since the start (the
        seed loader writes whole folders and renames them in). Returns the
        new ids. Folders already loaded are never re-read: memory wins."""
        new = []
        with self.lock:
            if not os.path.isdir(self.alembics_dir):
                return new
            for aid in sorted(os.listdir(self.alembics_dir)):
                if aid in self.alembics or not valid_id(aid):
                    continue
                if not os.path.isfile(
                    os.path.join(self.alembics_dir, aid, "state.json")
                ):
                    continue
                try:
                    a = self._read_alembic(aid)
                except (OSError, ValueError):
                    continue
                self.alembics[aid] = a
                new.append(aid)
                if notify:
                    self.bus.notify(
                        aid,
                        a["rev"],
                        ["stage"],
                        index=a["visibility"] == "public",
                    )
        return new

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
        """Activity for the index: public Alembics and Sprite-wide lines
        only. A private (or gone) Alembic's events are skipped entirely:
        no masked row, so no topic, step id or time of it shows."""
        out = []
        with self.lock:
            private = [
                i
                for i, a in self.alembics.items()
                if a["visibility"] != "public"
            ]
            for ev in reversed(self.g["events"]):
                if len(out) >= limit:
                    break
                aid = ev.get("aid")
                a = self.alembics.get(aid) if aid else None
                if aid and not (a and a["visibility"] == "public"):
                    continue
                text = ev["text"]
                for pid in private:  # belt and braces: no private id in a line
                    text = text.replace(pid, "a private Alembic")
                out.append({"at": ev["at"], "text": text, "who": aid or ""})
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

    def copy_private(self, aid, at="current"):
        """Make a NEW private Alembic from this one: the same goal, sources
        (the captured raw files are copied, never fetched again), notes and
        answered questions; no comments. at="before-reopen" rolls each
        reopened question back to its answer before the reopen. It gets
        new keys, returned once. The plan is carried over when there is
        one; else one plan step drafts it. Returns (id, owner key,
        contributor key)."""
        if at not in ("current", "before-reopen"):
            raise ValueError("at is current or before-reopen")
        with self.lock:
            src = self._get(aid)
            taken = set(self.alembics)
            if os.path.isdir(self.alembics_dir):
                taken |= set(os.listdir(self.alembics_dir))
            nid = new_id(taken)
            a = new_alembic(
                nid,
                src["title"],
                src["goal"]["text"],
                list(src["goal"].get("links", [])),
                "private",
                "copy",
            )
            ok, ck = keys.new_key(), keys.new_key()
            a["owner_digest"] = self._digest(nid, "owner", ok)
            # Shown once on the copy's first owner visit, like a new Alembic.
            a["sealed_contributor"] = keys.seal(ok, nid, ck)
            a["reveal"] = True
            a["contributor_digest"] = self._digest(nid, "contributor", ck)
            a["direction"] = src.get("direction", "")
            a["copied_from"] = aid
            a["sources"] = json.loads(json.dumps(src["sources"]))
            a["details"] = json.loads(json.dumps(src["details"]))
            sdir = self.sources_dir(aid)
            if os.path.isdir(sdir):
                shutil.copytree(sdir, self.sources_dir(nid))
            qs = []
            for q in src["questions"]:
                q2 = before_reopen(q) if at == "before-reopen" else q
                if q2.get("status") == "answered":
                    qs.append(json.loads(json.dumps(q2)))
            a["questions"] = qs
            # The source's own cap, never shrunk to the answers so far (a
            # mid-interview copy must keep asking); None = the default cap.
            a["max_questions"] = (
                max(self._max_questions(src), len(qs))
                if src.get("max_questions")
                else None
            )
            text = self.plan_text(aid, src["plan_version"])
            if text and src["plan_graph"]["nodes"]:
                os.makedirs(self.plans_dir(nid), exist_ok=True)
                with open(os.path.join(self.plans_dir(nid), "v0.md"), "w") as f:
                    f.write(text)
                a["plan_version"] = 0
                a["plan_graph"] = json.loads(json.dumps(src["plan_graph"]))
                a["done_marks"] = dict(src.get("done_marks", {}))
                a["plan_label"] = "copy"
                a["pending"] = ["checkpoint", "ask"]
            else:
                a["next_label"] = "copy"
                a["pending"] = ["plan", "checkpoint", "ask"]
            a["stage"] = self._natural_stage(a)
            self.alembics[nid] = a
            self.log(f"a private copy of an Alembic ({at})", nid)
            self.touch(a, ["source", "stage"])
        self.kick(nid)
        return nid, ok, ck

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

    def _spend(self, a, kind, take=True):
        """THE budget gate: every model call ("model") and every Sprite
        checkpoint ("checkpoint") passes here, per Alembic and in all, per
        UTC day. Over a cap it raises BudgetPaused (the step waits); else
        it counts one (take=False only checks)."""
        caps = {
            "model": (
                self.cfg.model_calls_per_day,
                self.cfg.model_calls_per_alembic_day,
            ),
            "checkpoint": (
                self.cfg.checkpoints_per_day,
                self.cfg.checkpoints_per_alembic_day,
            ),
        }
        total_cap, per_cap = caps[kind]
        with self.lock:
            b = self.g.setdefault("budget", {})
            if b.get("day") != utc_day():
                b.clear()
                b["day"] = utc_day()
            c = b.setdefault(kind, {"total": 0, "by_alembic": {}})
            per = c["by_alembic"].get(a["id"], 0)
            # A reserve of the day's total stays for the Sprite owner's own
            # Alembics (the seeds; no owner key), so visitors can never pause
            # the demo for everyone.
            limit = total_cap
            if a.get("owner_digest"):
                limit = total_cap - (total_cap * self.cfg.owner_reserve_pct) // 100
            if c["total"] >= limit or per >= per_cap:
                raise BudgetPaused(kind)
            if take:
                c["total"] += 1
                c["by_alembic"][a["id"]] = per + 1
                self.save_global()

    def _complete(self, a, prompt, **kw):
        """One model call, through the budget gate. If the Alembic was
        locked while the call ran, its reply is dropped (Locked)."""
        self._spend(a, "model")
        reply = self.model.complete(prompt, **kw)
        with self.lock:
            if a["stage"] == "locked":
                raise Locked(a["id"])
        return reply

    def page_create_ok(self, ip):
        return self._count_goal(
            "ip", ip_bucket(ip) or "unknown", self.cfg.page_goals_per_ip_day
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
        self.adopt_new()  # folders the seed loader renamed in meanwhile
        if not self.cfg.intake_on or not self.mail.configured:
            self.resume_all()
            return 0
        try:
            items = self.mail.list_received()
        except Exception:
            # Mail down must not stop stuck steps and budget-paused Alembics
            # from resuming on their own.
            self.resume_all()
            raise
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
            others = [
                x
                for x in a["questions"]
                if x is not q and x.get("status") == "answered"
            ]
            q.update(
                {
                    "answer": ans,
                    "answer_letter": letter,
                    "by": clean_name(by),
                    "at": utc_now(),
                    "status": "answered",
                }
            )
            # The feedback loop re-reads the other answers in this one's
            # light (only when there are others to re-read).
            self._event(
                a,
                "answer",
                f"ans-{q['qid']}-{a['rev']}",
                f"{q['qid']} answered: {ans}",
                by="owner",
                role="owner",
                reread=bool(others),
            )
            a["next_label"] = q["qid"]
            for step in ("plan", "checkpoint", "ask"):
                if step not in a["pending"]:
                    a["pending"].append(step)
            self._set_stage(a, self._natural_stage(a))
            self.log(
                f"answer to {q['qid']}: "
                + (f"option {letter}" if letter else "free text"),
                aid,
            )
            self.touch(a, ["answer", "stage"])
        self.kick(aid)

    def add_source(self, aid, url, by, role=None):
        url = check_url(url)
        with self.lock:
            a = self._get(aid)
            self._writable(a)
            if len(a["sources"]) >= self.cfg.max_sources:
                raise ValueError("this Alembic has its full set of sources")
            if any(url_key(s["url"]) == url_key(url) for s in a["sources"]):
                raise ValueError("that source is already here")
            n = len(a["sources"]) + 1
            name = clean_name(by)
            a["sources"].append(self._source_entry(n, url, name))
            self._event(
                a,
                "source",
                f"src-{n}",
                f"{name} added source S{n} {url}",
                url,
                name,
                role,
            )
            self.log("a source was added; it feeds the next plan version", aid)
            self.touch(a, ["source", "notify"])
        self.kick(aid)

    def add_detail(self, aid, text, by, role=None):
        text = clean_text(text)
        with self.lock:
            a = self._get(aid)
            self._writable(a)
            if len(a["details"]) >= self.cfg.max_details:
                raise ValueError("this Alembic has its full set of notes")
            name = clean_name(by)
            a["details"].append({"by": name, "text": text, "at": utc_now()})
            self._event(
                a,
                "note",
                f"note-{len(a['details'])}",
                f"note from {name}: {text}",
                by=name,
                role=role,
            )
            self.log("a note was added; it feeds the next plan version", aid)
            self.touch(a, ["detail", "notify"])
        self.kick(aid)

    # --- comments, notifications, the feedback loop ------------------------
    def _event(
        self, a, kind, eid, text, url=None, by="", role=None, reread=True
    ):
        """Record one new thing for the loop (and the owner's bell)."""
        a["inbox"].append(
            {
                "id": eid,
                "kind": kind,
                "text": text[:600],
                "url": url,
                "by": by,
                "at": utc_now(),
                "reread": not reread,
                "folded": None,
            }
        )
        del a["inbox"][:-100]
        a["last_event_at"] = time.time()
        if role != "owner":
            self._notify(a, kind, text[:200])
        if reread and a["stage"] != "locked" and "reread" not in a["pending"]:
            a["pending"].append("reread")

    def _notify(self, a, kind, text):
        a["notifications"].append(
            {"kind": kind, "text": text, "at": utc_now(), "read": False}
        )
        del a["notifications"][:-60]

    def notifications(self, aid):
        """{"unread", "summary", "items"} for the owner."""
        with self.lock:
            a = self._get(aid)
            unread = [x for x in a["notifications"] if not x["read"]]
            counts = {}
            for x in unread:
                counts[x["kind"]] = counts.get(x["kind"], 0) + 1
            parts = []
            order = list(NOTE_KINDS)
            for kind, n in sorted(
                counts.items(),
                key=lambda kv: order.index(kv[0]) if kv[0] in order else 99,
            ):
                one, many = NOTE_KINDS.get(kind, (kind, kind + "s"))
                parts.append(f"{n} {one if n == 1 else many}")
            return {
                "unread": len(unread),
                "summary": (
                    f"{len(unread)} new: " + ", ".join(parts) if unread else ""
                ),
                "items": [dict(x) for x in reversed(a["notifications"][-20:])],
            }

    def mark_read(self, aid):
        with self.lock:
            a = self._get(aid)
            if any(not x["read"] for x in a["notifications"]):
                for x in a["notifications"]:
                    x["read"] = True
                self.touch(a, ["notify"])

    def _comment_target(self, a, on):
        kind, _, ref = str(on or "").partition(":")
        ref = ref.strip()
        if kind not in COMMENT_TARGETS or not ref:
            raise ValueError(
                "comment on source:<n>, question:<id> or node:<id>"
            )
        if kind == "source":
            s = next((s for s in a["sources"] if str(s["n"]) == ref), None)
            if not s:
                raise ValueError("no such source")
            return {"kind": kind, "ref": ref}, s["url"], f"S{ref}"
        if kind == "question":
            if not any(q["qid"] == ref for q in a["questions"]):
                raise ValueError("no such question")
            return {"kind": kind, "ref": ref}, None, ref
        if not any(n["id"] == ref for n in a["plan_graph"]["nodes"]):
            raise ValueError("no such plan step")
        return {"kind": kind, "ref": ref}, None, f"step {ref}"

    def _source_url_of(self, a, on):
        if on.get("kind") == "source":
            for s in a["sources"]:
                if str(s["n"]) == on.get("ref"):
                    return s["url"]
        return None

    def add_comment(self, aid, on, text, by, role=None):
        text = clean_text(text)[:COMMENT_MAX]
        name = clean_name(by)
        if name.lower() == AGENT_NAME.lower():
            name = "guest"  # only the agent signs as the Alembic
        with self.lock:
            a = self._get(aid)
            self._writable(a)
            if len(a["comments"]) >= self.cfg.max_comments:
                raise ValueError("this Alembic has its full set of comments")
            target, url, label = self._comment_target(a, on)
            c = self._add_comment(a, target, name, text)
            self._event(
                a,
                "comment",
                c["id"],
                f"comment by {name} on {label}: {text}",
                url,
                name,
                role,
            )
            self.log(f"a comment on {label}; the agent reads it", aid)
            self.touch(a, ["comment", "notify"])
        self.kick(aid)
        return c["id"]

    def _add_comment(self, a, target, by, text, agent=False, reply_to=None):
        c = {
            "id": f"c{a['next_comment']}",
            "on": dict(target),
            "by": by,
            "text": text,
            "at": utc_now(),
            "agent": agent,
            "reply_to": reply_to,
        }
        a["next_comment"] += 1
        a["comments"].append(c)
        return c

    def fold(self, aid):
        """Owner: fold new contributions into the next plan version now."""
        with self.lock:
            a = self._get(aid)
            self._writable(a)
            if not any(e["folded"] is None for e in a["inbox"]):
                raise ValueError("nothing new to fold")
            a["next_label"] = "fold"
            for step in ("plan", "checkpoint"):
                if step not in a["pending"]:
                    a["pending"].append(step)
            self.log("the owner folded new contributions into the plan", aid)
            self.touch(a, ["plan"])
        self.kick(aid)

    def start_interview(self, aid):
        """Owner: start the interview on an Alembic that only has sources."""
        with self.lock:
            a = self._get(aid)
            self._writable(a)
            if a["pending"] or a["questions"]:
                raise ValueError("the interview has already started")
            a["pending"] = ["plan", "checkpoint", "ask"]
            self.log("the owner started the interview", aid)
            self.touch(a, ["stage"])
        self.kick(aid)

    def mark_node(self, aid, nid, done):
        with self.lock:
            a = self._get(aid)
            self._writable(a)
            node = next(
                (n for n in a["plan_graph"]["nodes"] if n["id"] == nid), None
            )
            if not node:
                raise ValueError("no such plan step")
            if done and node.get("check_missing"):
                raise ValueError(
                    "this step has no check yet, so it cannot be done"
                )
            node["done"] = bool(done)
            a["done_marks"][nid] = bool(done)
            self.log(f"step {nid} marked {'done' if done else 'not done'}", aid)
            self.touch(a, ["plan"])

    def set_visibility(self, aid, visibility):
        if visibility not in ("public", "private"):
            raise ValueError("visibility is public or private")
        with self.lock:
            a = self._get(aid)
            if a["visibility"] != visibility:
                a["visibility"] = visibility
                self.log(f"visibility set to {visibility}", aid)
                self.touch(a, ["visibility"])

    def _max_questions(self, a):
        return a.get("max_questions") or self.cfg.max_questions

    def _natural_stage(self, a):
        if any(q.get("status") == "reopened" for q in a["questions"]):
            return "flux"
        if a["done"]:
            return "map"
        if a["questions"]:
            return "interview"
        return "sources"

    def _set_stage(self, a, stage):
        if a["stage"] != "locked":
            a["stage"] = stage

    def set_locked(self, aid, locked):
        unlocked = False
        with self.lock:
            a = self._get(aid)
            new = "locked" if locked else self._natural_stage(a)
            if a["stage"] != new:
                unlocked = a["stage"] == "locked"
                a["stage"] = new
                if locked:  # a locked plan is final: no loop runs on it
                    a["pending"] = [p for p in a["pending"] if p != "reread"]
                self.log("locked" if locked else "unlocked", aid)
                self.touch(a, ["stage"])
        if unlocked:  # work that waited while it was locked runs now
            self.kick(aid)

    def restore(self, aid, n):
        """Rewind ONE Alembic to version n from its own on-disk snapshot.
        Other Alembics and the Sprite are untouched."""
        n = int(n)
        with self.lock:
            a = self._get(aid)
            self._writable(a)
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
            # Check the snapshot fully before anything changes.
            if not isinstance(snap, dict):
                raise ValueError("snapshot is not an object")
            questions, version = snap.get("questions"), snap.get("plan_version")
            graph = snap.get("plan_graph") or {"nodes": [], "edges": []}
            if (
                not isinstance(questions, list)
                or not all(isinstance(q, dict) for q in questions)
                or not isinstance(version, int)
                or not isinstance(graph, dict)
            ):
                raise ValueError("snapshot is missing its interview or plan")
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
            a["questions"] = questions
            a["plan_version"] = version
            a["plan_graph"] = graph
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
            step = a["stuck"]
            a["stuck"] = ""
            a["attempts"] = 0
            self.log(
                f"owner retried the stuck step {step}" if step else "owner pressed retry: nothing was stuck",
                aid,
            )
            self.save_alembic(a)
            self.touch(a, ["version"])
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
                    if not a or a["stage"] == "locked":
                        # A locked Alembic never changes: its pending work
                        # waits, untouched, until the owner unlocks it.
                        return
                    restore_to = a.get("restore_to")
                if restore_to is not None:
                    try:
                        self._do_restore(aid, restore_to)
                    except (OSError, ValueError) as e:
                        # An unreadable snapshot: drop the request, keep
                        # the state, never crash-loop on the next resume.
                        with self.lock:
                            a["restore_to"] = None
                            self.log(
                                f"restore to v{restore_to} failed"
                                f" ({type(e).__name__}); nothing changed",
                                aid,
                            )
                            self.touch(a, ["version"])
                    continue
                try:
                    self._capture_pending(aid)
                except (OSError, ValueError) as e:
                    with self.lock:
                        self.log(f"capture failed: {type(e).__name__}", aid)
                        self.save_alembic(a)
                    return
                with self.lock:
                    a = self.alembics.get(aid)
                    if (
                        not a
                        or not a["pending"]
                        or a["stuck"]
                        or a["stage"] == "locked"
                    ):
                        return
                    step = a["pending"][0]
                    wait = (
                        a.get("last_event_at", 0)
                        + self.cfg.reread_debounce
                        - time.time()
                    )
                if step == "reread" and wait > 0 and self.background:
                    # Debounce: events that land in the window share one
                    # model call. Come back when the window closes.
                    t = threading.Timer(wait + 0.1, self.kick, args=(aid,))
                    t.daemon = True
                    t.start()
                    return
                try:
                    getattr(self, "_step_" + step)(aid)
                except BudgetPaused:
                    # Over today's budget: the step stays first in line and
                    # waits for the next UTC day. Not a failure, no retry.
                    with self.lock:
                        if a.get("paused") != "budget":
                            a["paused"] = "budget"
                            self.log(f"step {step} paused: {PAUSED_TEXT}", aid)
                            self.touch(a, ["stage"])
                    return
                except Locked:
                    # Locked while the model answered: the reply is dropped
                    # and the step waits for an unlock. The log line is
                    # Sprite-wide, so the locked Alembic itself is untouched.
                    with self.lock:
                        self.log("a step was dropped: its Alembic was locked")
                        self.save_global()
                    return
                except Exception as e:  # any failure is a counted try
                    # (a model reply in an odd shape once raised an uncaught
                    # error here and looped the step forever, spending a
                    # model call per poll; now it ends stuck like any other)
                    with self.lock:
                        a["attempts"] += 1
                        self.log(
                            f"step {step} failed (try {a['attempts']}): {type(e).__name__}"
                            + (
                                f" HTTP {e.status}"
                                if getattr(e, "status", None)
                                else ""
                            ),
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
                    if a.get("paused"):
                        a["paused"] = None
                        self.touch(a, ["stage"])
                    else:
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
            try:
                entry = capture_one(self.capture, url, n, sdir)
            except (OSError, ValueError) as e:
                # Recorded as failed (never faked), so it is not retried
                # on every resume.
                entry = {
                    "fetched_at": utc_now(),
                    "status": "error",
                    "bytes": 0,
                    "error": type(e).__name__,
                }
                with self.lock:
                    self.log(f"capture of S{n} failed: {type(e).__name__}", aid)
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
                f"[S{s['n']}] {clip(s['url'], 300)} (status {s.get('status')})\n"
                + clip(body, SOURCE_CHARS)
            )
        return "\n\n".join(out) or "(no sources)"

    @staticmethod
    def _details_for_prompt(a):
        lines = [
            f"- from {d['by']}: {clip(d['text'], FIELD_MAX)}"
            for d in a["details"]
        ]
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
            lines.append(
                f"{q['qid']}: {clip(q['text'], FIELD_MAX)}\n"
                f"Answer: {clip(ans, FIELD_MAX)}"
            )
        return "\n\n".join(lines) or "(none yet)"

    @staticmethod
    def _goal_text(a):
        t, g = clip(a["title"], 120), clip(a["goal"]["text"], GOAL_MAX)
        if a.get("via") == "page" or g.startswith(t.rstrip(".")):
            return g
        return f"{t}\n\n{g}"

    def _step_capture(self, aid):
        self._capture_pending(aid)
        with self.lock:
            self.log("captured sources raw", aid)

    def _comments_for_prompt(self, a, limit=30):
        lines = []
        for c in a["comments"][-limit:]:
            on = c["on"]
            where = (
                f"S{on['ref']}"
                if on["kind"] == "source"
                else (
                    on["ref"]
                    if on["kind"] == "question"
                    else f"step {on['ref']}"
                )
            )
            lines.append(
                f"- {c['id']} {c['by']} on {where}: {clip(c['text'], FIELD_MAX)}"
            )
        return "\n".join(lines) or "(none)"

    @staticmethod
    def _reopened_for_prompt(a):
        lines = []
        for q in a["questions"]:
            if not q.get("history"):
                continue
            h = q["history"][-1]
            lines.append(
                f"{q['qid']} ({q['status'].upper()}): {q['text']}\n"
                f"  before: {clip(h.get('text_before'), FIELD_MAX)}"
                f" / answer {clip(h.get('answer_before'), FIELD_MAX)}\n"
                f"  why it changed: {clip(h.get('why_changed'), FIELD_MAX)}"
            )
        return "\n".join(lines) or "(none)"

    @staticmethod
    def _questions_for_prompt(a):
        lines = []
        for q in a["questions"]:
            opts = " ".join(
                f"{k}: {v}." for k, v in sorted(q["options"].items())
            )
            ans = q.get("answer")
            lines.append(
                f"{q['qid']} [{q.get('status')}] {q['text']} {opts}"
                + (f"\n  answer: {clip(ans, FIELD_MAX)}" if ans else "")
            )
        return "\n".join(lines) or "(no questions yet)"

    def _source_list_for_prompt(self, a, chars=600):
        out = []
        for s in a["sources"]:
            body = ""
            if s.get("md"):
                try:
                    with open(
                        os.path.join(self.sources_dir(a["id"]), s["md"])
                    ) as f:
                        body = re.sub(r"\s+", " ", f.read(chars))
                except FileNotFoundError:
                    pass
            out.append(
                f"[S{s['n']}] {clip(s['url'], 300)} {clip(s.get('title', ''), 200)}"
                f"\n  {clip(body, chars)}"
            )
        return "\n".join(out) or "(no sources)"

    def _plan_from_reply(self, a, reply, last_try):
        """(text, graph, repairs) from the model's plan reply. A reply with
        no usable JSON fails the step, except on the last try, where the
        reply is kept as text with no map (said in the repairs)."""
        try:
            obj = first_json_object(reply)
        except ValueError:
            if not last_try or not reply.strip():
                raise
            return (
                reply.strip(),
                {"nodes": [], "edges": []},
                ["the model sent no usable map: text only"],
            )
        repairs = []
        try:
            graph, repairs = validate_graph(
                obj,
                [s["url"] for s in a["sources"]],
                [q["qid"] for q in a["questions"]],
            )
        except ValueError as e:
            if not last_try:
                raise
            graph, repairs = {"nodes": [], "edges": []}, [f"map refused: {e}"]
        text = str(obj.get("text") or "").strip()
        if not text:
            nodes = {n["id"]: n for n in graph["nodes"]}
            text = "Steps:\n" + "\n".join(
                f"{i}. {nodes[nid]['label']} (done when: {nodes[nid]['check']})"
                for i, nid in enumerate(topo_order(graph), 1)
            )
        for node in graph["nodes"]:  # the owner's done marks carry over
            mark = a["done_marks"].get(node["id"])
            if mark is not None and not node.get("check_missing"):
                node["done"] = mark
        return text, graph, repairs

    def _step_plan(self, aid):
        with self.lock:
            a = self._get(aid)
            n = a["plan_version"] + 1
            prompt = load_prompt(
                "plan",
                goal=self._goal_text(a),
                sources=self._sources_for_prompt(a),
                details=self._details_for_prompt(a),
                comments=self._comments_for_prompt(a),
                answers=self._answers_for_prompt(a),
                reopened=self._reopened_for_prompt(a),
            )
            folding = [e["id"] for e in a["inbox"] if e["folded"] is None]
            last_try = a["attempts"] >= MAX_ATTEMPTS - 1
        reply = self._complete(
            a, prompt, max_tokens=max(self.cfg.max_tokens, PLAN_TOKENS)
        ).strip()
        if not reply:
            raise ValueError("empty plan from model")
        with self.lock:
            text, graph, repairs = self._plan_from_reply(a, reply, last_try)
            os.makedirs(self.plans_dir(aid), exist_ok=True)
            with open(os.path.join(self.plans_dir(aid), f"v{n}.md"), "w") as f:
                f.write(text + "\n")
            a["plan_version"] = n
            a["plan_graph"] = graph
            a["plan_repairs"] = repairs[:20]
            a["plan_label"] = a.get("next_label")
            a["next_label"] = None
            for e in a["inbox"]:
                if e["id"] in folding and e["folded"] is None:
                    e["folded"] = n
            self.log(
                f"wrote plan v{n}: {len(graph['nodes'])} steps"
                + (
                    f", {len(folding)} contribution(s) folded"
                    if folding
                    else ""
                )
                + (f", {len(repairs)} repair(s) to the map" if repairs else ""),
                aid,
            )
            self.touch(a, ["plan"])

    def _reread_ok(self, a):
        """Count one feedback-loop call if it fits today's caps."""
        c = self.g.setdefault("rereads", {})
        if c.get("day") != utc_day():
            c.clear()
            c.update({"day": utc_day(), "total": 0, "by_alembic": {}})
        per = c["by_alembic"].get(a["id"], 0)
        if (
            c["total"] >= self.cfg.rereads_per_day
            or per >= self.cfg.rereads_per_alembic_day
        ):
            return False
        c["total"] += 1
        c["by_alembic"][a["id"]] = per + 1
        self.save_global()
        return True

    def _step_reread(self, aid):
        """The feedback loop: ONE model call re-reads the questions and the
        plan in the light of every event not read yet; it replies to new
        comments and may reopen, change or add a question. A change folds
        the plan at once (plan vN+1, then a checkpoint)."""
        with self.lock:
            a = self._get(aid)
            batch = [e for e in a["inbox"] if not e["reread"]]
            if not batch or a["stage"] == "locked":
                return
            self._spend(a, "model", take=False)  # over budget: wait first
            if not self._reread_ok(a):
                for e in batch:
                    e["reread"] = True
                self.log(
                    "the feedback loop is at today's cap: new things wait for Fold",
                    aid,
                )
                return
            events = "\n".join(f"{e['id']}: {e['text']}" for e in batch)
            prompt = load_prompt(
                "reread",
                goal=self._goal_text(a),
                sources=self._source_list_for_prompt(a),
                details=self._details_for_prompt(a),
                questions=self._questions_for_prompt(a),
                plan=self.plan_text(aid, a["plan_version"])[:3000]
                or "(no plan yet)",
                events=events,
            )
            comment_ids = [e["id"] for e in batch if e["kind"] == "comment"]
        reply_text = self._complete(a, prompt)
        with self.lock:
            try:
                replies, changes = validate_reread(
                    first_json_object(reply_text),
                    comment_ids,
                    a["questions"],
                    {e["id"] for e in batch},
                )
            except ValueError:
                replies, changes = [], []
                self.log(
                    "the re-read reply was not usable; nothing changed", aid
                )
            by_id = {e["id"]: e for e in batch}
            said = []
            for ch in changes:
                said.append(
                    self._apply_change(
                        a, ch, by_id.get(ch["from"]) or batch[-1]
                    )
                )
            replied = {r["comment"] for r in replies}
            for cid in comment_ids:
                if cid not in replied:  # every comment gets an answer
                    replies.append(
                        {
                            "comment": cid,
                            "text": (
                                "Read it. This changed: "
                                + "; ".join(said)
                                + "."
                                if said
                                else "Read it. No question changes; it feeds the next plan version."
                            ),
                        }
                    )
            for r in replies:
                c = next(
                    (x for x in a["comments"] if x["id"] == r["comment"]), None
                )
                if c:
                    self._add_comment(
                        a,
                        c["on"],
                        AGENT_NAME,
                        r["text"],
                        agent=True,
                        reply_to=c["id"],
                    )
                    self._notify(a, "reply", f"{AGENT_NAME}: {r['text']}"[:200])
            for e in batch:
                e["reread"] = True
            if changes:
                a["next_label"] = "flux"
                add = [
                    s
                    for s in ("plan", "checkpoint", "ask")
                    if s not in a["pending"]
                ]
                a["pending"][1:1] = add  # right after this step
            self._set_stage(a, self._natural_stage(a))
            self.log(
                f"re-read {len(batch)} new thing(s): {len(replies)} repl(ies), "
                f"{len(changes)} question change(s)",
                aid,
            )
            self.touch(a, ["comment", "question", "stage", "notify"])

    def _apply_change(self, a, ch, ev):
        """Apply one checked change and append it to the question's history."""
        url = ev.get("url")
        who = ev.get("by") or "someone"
        kind = ev.get("kind")
        by = f"{kind} by {who}" if kind in ("comment", "note") else kind
        if ch["op"] == "add":
            n = len(a["questions"]) + 1
            topic = slugify("x://" + ch["question"], limit=24) or "added"
            qid = f"q{n}-{topic}"
            while any(q["qid"] == qid for q in a["questions"]):
                n += 1
                qid = f"q{n}-{topic}"
            a["questions"].append(
                {
                    "n": n,
                    "qid": qid,
                    "text": ch["question"],
                    "options": ch["options"],
                    "pick": ch["pick"],
                    "why": ch["why_pick"] or ch["why"],
                    "status": "open",
                    "history": [
                        {
                            "rev": 1,
                            "text_before": "",
                            "answer_before": None,
                            "why_changed": ch["why"],
                            "by_source_url": url,
                            "by": by,
                            "event": ev["id"],
                            "op": "add",
                            "at": utc_now(),
                        }
                    ],
                    "answer": None,
                    "answer_letter": None,
                    "by": None,
                    "at": utc_now(),
                }
            )
            a["max_questions"] = max(
                self._max_questions(a), len(a["questions"])
            )
            a["done"] = False
            self._notify(a, "change", f"new question {qid}: {ch['why']}"[:200])
            return f"added {qid}"
        q = next(x for x in a["questions"] if x["qid"] == ch["qid"])
        opts = " ".join(f"{k}: {v}." for k, v in sorted(q["options"].items()))
        before = None
        if q.get("answer"):
            before = (
                f"{q['answer_letter']}: {q['answer']}"
                if q.get("answer_letter")
                else q["answer"]
            )
        q.setdefault("history", []).append(
            {
                "rev": len(q.get("history", [])) + 1,
                "text_before": f"{q['text']} {opts}".strip(),
                "answer_before": before,
                "why_changed": ch["why"],
                "by_source_url": url,
                "by": by,
                "event": ev["id"],
                "op": ch["op"],
                "at": utc_now(),
            }
        )
        if ch["question"]:
            q["text"] = ch["question"]
        if ch["options"]:
            q["options"] = ch["options"]
            q["pick"] = ch["pick"]
        if ch["why_pick"]:
            q["why"] = ch["why_pick"]
        if q["pick"] not in q["options"]:
            q["pick"] = sorted(q["options"])[0]
        reopened = q.get("status") == "answered"
        if reopened:
            q.update(
                {
                    "status": "reopened",
                    "answer": None,
                    "answer_letter": None,
                    "by": None,
                }
            )
            a["done"] = False
        self._notify(
            a,
            "change",
            f"{q['qid']} {'reopened' if reopened else 'changed'}: {ch['why']}"[
                :200
            ],
        )
        return f"{q['qid']} {'reopened' if reopened else 'changed'}"

    def version_name(self, a):
        n = a["plan_version"]
        if a.get("plan_label"):
            return f"{a['id']}-v{n}-{a['plan_label']}"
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
            self._spend(a, "checkpoint")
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
            if self._open_question(a):
                # A question is still open (asked, added or reopened by the
                # loop): the owner answers it first. No model call.
                self._set_stage(a, self._natural_stage(a))
                self.touch(a, ["stage"])
                return None
            if len(answered) >= self._max_questions(a):
                return self._finish(a)
            prompt = load_prompt(
                "question",
                goal=self._goal_text(a),
                sources=self._source_list_for_prompt(a, chars=200)
                or "(none yet)",
                plan=self.plan_text(aid, a["plan_version"]),
                details=self._details_for_prompt(a),
                answers=self._answers_for_prompt(a),
            )
        q = validate_question(first_json_object(self._complete(a, prompt)))
        with self.lock:
            if q["done"]:
                return self._finish(a)
            n = len(a["questions"]) + 1
            while any(x["qid"] == f"q{n}-{q['topic']}" for x in a["questions"]):
                n += 1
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
            self._set_stage(a, self._natural_stage(a))
            self.log(f"asked q{n}", aid)
            self.touch(a, ["question", "stage"])
        return None

    def _finish(self, a):
        a["done"] = True
        self._set_stage(a, self._natural_stage(a))
        self.log("plan ready", a["id"])
        self.touch(a, ["question", "stage"])

    # --- JSON for the page ------------------------------------------------
    @staticmethod
    def _options(q):
        return [
            {"letter": k, "text": v} for k, v in sorted(q["options"].items())
        ]

    def _question_json(self, q, comments):
        return {
            "qid": q["qid"],
            "text": q["text"],
            "options": self._options(q),
            "pick": q["pick"],
            "why": q.get("why", ""),
            "answer": q.get("answer"),
            "answer_letter": q.get("answer_letter"),
            "by": q.get("by"),
            "at": q.get("at"),
            "status": q["status"],
            "history": list(q.get("history", [])),
            "comments": comments.get(("question", q["qid"]), []),
        }

    def _copied_from(self, a, admin):
        """The source of a copy, shown only when that source is public (or
        to the Sprite owner): a private id never leaks through a copy."""
        src = a.get("copied_from")
        if not src:
            return None
        s = self.alembics.get(src)
        if admin or (s and s["visibility"] == "public"):
            return src
        return None

    def alembic_json(self, aid, role, admin=False):
        """The contract shape the page and the kit render from. Keys are
        only ever added, never renamed."""
        with self.lock:
            a = self._get(aid)
            n = a["plan_version"]
            cur = self._open_question(a)
            answered = [
                q for q in a["questions"] if q.get("status") == "answered"
            ]
            contributors = []
            for x in a["sources"] + a["details"] + a["comments"]:
                if x["by"] not in ("owner", AGENT_NAME, *contributors):
                    contributors.append(x["by"])
            vs = a["versions"]

            def raw(f):
                return f"/a/{aid}/sources/{f}" if f else None

            comments = {}
            all_comments = []
            for c in a["comments"]:
                cj = {
                    "id": c["id"],
                    "on": dict(c["on"]),
                    "by": c["by"],
                    "text": c["text"],
                    "at": c["at"],
                    "agent": bool(c.get("agent")),
                    "reply_to": c.get("reply_to"),
                }
                all_comments.append(cj)
                comments.setdefault(
                    (c["on"]["kind"], c["on"]["ref"]), []
                ).append(cj)
            graph = a["plan_graph"]
            cur_json = None
            if cur:
                qj = self._question_json(cur, comments)
                cur_json = {
                    k: qj[k]
                    for k in (
                        "qid",
                        "text",
                        "options",
                        "pick",
                        "why",
                        "status",
                        "history",
                        "comments",
                    )
                }
            queued = [
                {"qid": q["qid"], "text": q["text"], "status": q["status"]}
                for q in a["questions"]
                if q.get("status") in ("open", "reopened") and q is not cur
            ]
            changes = []
            for q in a["questions"]:
                for h in q.get("history", []):
                    changes.append(dict(h, qid=q["qid"], text_now=q["text"]))
            changes.sort(key=lambda h: h.get("at") or "", reverse=True)
            unfolded = [e for e in a["inbox"] if e["folded"] is None]
            out = {
                "id": aid,
                "title": a["title"],
                "visibility": a["visibility"],
                "role": role,
                "rev": a["rev"],
                "stage": a["stage"],
                "paused": PAUSED_TEXT if a.get("paused") else None,
                "stuck": a.get("stuck") or None,
                "direction": a.get("direction", ""),
                "seed": bool(a.get("seed_id")),
                "copied_from": self._copied_from(a, admin),
                "can_copy": bool(admin or a["visibility"] == "public"),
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
                        "note": s.get("note", ""),
                        "comments": comments.get(("source", str(s["n"])), []),
                    }
                    for s in a["sources"]
                ],
                "details": [dict(d) for d in a["details"]],
                "interview": {
                    "current": cur_json,
                    "answered": [
                        self._question_json(q, comments) for q in answered
                    ],
                    "queued": queued,
                    "max": max(self._max_questions(a), len(answered)),
                    "done": bool(a["done"]),
                },
                "comments": all_comments,
                "changes": changes,
                "loop": {
                    "working": (
                        a["pending"][0]
                        if a["pending"] and not a["stuck"] and not a.get("paused")
                        else ""
                    ),
                    "unfolded": len(unfolded),
                    "pending": [
                        p for p in a["pending"] if p in ("reread", "plan")
                    ],
                    "items": [
                        {k: e[k] for k in ("id", "kind", "text", "by", "at")}
                        for e in unfolded[-10:]
                    ],
                },
                "plan": {
                    "version": n,
                    "text": self.plan_text(aid, n) if n >= 0 else "",
                    "changed_since_prev": "\n".join(self.plan_diff(aid, n)),
                    "graph": graph,
                    "order": topo_order(graph),
                    "traverse": traverse(
                        graph, a["sources"], a["questions"], raw
                    ),
                    "node_comments": {
                        nd["id"]: comments.get(("node", nd["id"]), [])
                        for nd in graph["nodes"]
                    },
                    "repairs": list(a.get("plan_repairs", [])),
                    "eject": (
                        {
                            "md": f"/a/{aid}/plan.md",
                            "json": f"/a/{aid}/plan.json",
                        }
                        if graph["nodes"] or (n >= 0 and self.plan_text(aid, n))
                        else None
                    ),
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
                    "comments": len(a["comments"]),
                },
                "notifications": (
                    self.notifications(aid) if role == "owner" else None
                ),
            }
            return out

    def eject(self, aid, fmt, base=""):
        """The plan to take away: "md" (text) or "json" (the graph)."""
        with self.lock:
            a = self._get(aid)
            graph = a["plan_graph"]
            if fmt == "json":
                return eject_json(a, graph, base)
            return eject_md(
                a, graph, self.plan_text(aid, a["plan_version"]), base
            )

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
        """Public Alembics only. Two link when they captured the same source
        URL ("kind": "source"). Failing that, they link when they share a
        registered domain ("kind": "domain"), except a domain that more than
        half of the public Alembics use (with four or more), which would
        join everything to everything."""
        with self.lock:
            pubs = self.public_alembics()
            nodes = []
            for a in pubs:
                answers = sum(
                    1 for q in a["questions"] if q.get("status") == "answered"
                )
                nodes.append(
                    {
                        "id": a["id"],
                        "title": a["title"],
                        "sources": len(a["sources"]),
                        "answers": answers,
                        "public": True,
                        "stage": a["stage"],
                        "comments": len(a["comments"]),
                        "steps": len(a["plan_graph"]["nodes"]),
                    }
                )
            urls = {
                a["id"]: {url_key(s["url"]): s["url"] for s in a["sources"]}
                for a in pubs
            }
            doms = {
                a["id"]: {registered_domain(s["url"]) for s in a["sources"]}
                for a in pubs
            }
            common = set()
            if len(pubs) >= 4:
                tally = {}
                for ds in doms.values():
                    for d in ds:
                        tally[d] = tally.get(d, 0) + 1
                common = {d for d, k in tally.items() if k * 2 > len(pubs)}
            links = []
            for i, x in enumerate(pubs):
                for y in pubs[i + 1 :]:
                    same = sorted(set(urls[x["id"]]) & set(urls[y["id"]]))
                    if same:
                        links.append(
                            {
                                "source": x["id"],
                                "target": y["id"],
                                "kind": "source",
                                "shared": [urls[x["id"]][k] for k in same],
                            }
                        )
                        continue
                    dom = sorted(
                        (doms[x["id"]] & doms[y["id"]]) - common - {""}
                    )
                    if dom:
                        links.append(
                            {
                                "source": x["id"],
                                "target": y["id"],
                                "kind": "domain",
                                "shared": dom,
                            }
                        )
            return {"rev": self.bus.index_rev, "nodes": nodes, "links": links}
