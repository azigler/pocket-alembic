"""Load demo seeds into real Alembics, each at its own stage.

A seed (seeds/demo-seeds.json) is a goal someone already ran through an
Alembic: sources, notes, interview questions (some answered, some open,
some reopened with a history), comments, and for "map" and "locked"
seeds a finished plan graph. The loader:

  * makes NO model call: a seed without a plan stays without one (its
    stage has no map on purpose);
  * captures every source raw through the Firecrawl connector (one scrape
    per distinct URL, shared between seeds), or through a fake capture
    with --no-fetch;
  * writes each Alembic into a hidden folder first, then renames it into
    data/alembics/<id>/ in one step, so a running service never reads half
    a seed (it adopts new folders on its next page load or poll), and it
    never writes global.json, which the service owns;
  * is idempotent: an Alembic that already carries the seed_id is left
    alone; same seed_id, same Alembic;
  * gives each seed a stable readable id derived from its seed_id;
  * builds a version per answer with its own on-disk snapshot, so a
    one-Alembic restore works; versions carry the checkpoint name
    "seeds-loaded", the ONE Sprite checkpoint the script takes at the end.
"""

import hashlib
import json
import os
import shutil
from datetime import UTC, datetime

from .agent import AGENT_NAME, Agent, new_alembic
from .capture import capture_one
from .ids import ADJECTIVES, ANIMALS, valid_id
from .loop import before_reopen
from .plangraph import validate_graph

CHECKPOINT_NAME = "seeds-loaded"


def utc_now():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def seed_aid(seed_id, taken):
    """A stable id for a seed: the same seed_id gives the same id on any
    Sprite, unless another Alembic already holds it."""
    for salt in range(50):
        h = hashlib.sha256(f"{seed_id}:{salt}".encode()).digest()
        aid = f"{ADJECTIVES[h[0] % len(ADJECTIVES)]}-{ANIMALS[h[1] % len(ANIMALS)]}-{10 + h[2] % 90}"
        if valid_id(aid) and aid not in taken:
            return aid
    raise RuntimeError(f"no free id for seed {seed_id}")


class FakeCapture:
    """--no-fetch: a stand-in page per URL, marked as not fetched."""

    configured = True

    def scrape(self, url):
        return {
            "rawHtml": f"<!doctype html><title>{url}</title><p>Not fetched (--no-fetch): {url}</p>",
            "markdown": f"Not fetched (--no-fetch): {url}",
            "metadata": {"statusCode": 200, "title": url, "sourceURL": url},
        }


class PacedCapture:
    """Space scrapes out and retry on HTTP 429 (Firecrawl rate limit).

    Seen live 2026-11-29: a burst of seed scrapes got 429 after the first
    ten or so. pace = seconds between scrapes; backoff = waits before each
    retry of a 429. sleep is injectable for tests.
    """

    def __init__(self, inner, pace=6.5, backoff=(20, 40, 60, 90), sleep=None):
        import time

        self.inner = inner
        self.pace = pace
        self.backoff = tuple(backoff)
        self.sleep = sleep or time.sleep
        self._last = None
        self._clock = time.monotonic
        self.retries = 0

    @property
    def configured(self):
        return getattr(self.inner, "configured", True)

    def scrape(self, url):
        from .gateway import GatewayError

        waits = list(self.backoff)
        while True:
            if self._last is not None and self.pace > 0:
                gap = self.pace - (self._clock() - self._last)
                if gap > 0:
                    self.sleep(gap)
            self._last = self._clock()
            try:
                return self.inner.scrape(url)
            except GatewayError as e:
                if getattr(e, "status", None) != 429 or not waits:
                    raise
                self.retries += 1
                self.sleep(waits.pop(0))


class CachedCapture:
    """One scrape per distinct URL in a run, however many seeds share it."""

    def __init__(self, inner):
        self.inner = inner
        self.cache = {}
        self.scrapes = 0

    def scrape(self, url):
        if url not in self.cache:
            self.scrapes += 1
            self.cache[url] = self.inner.scrape(url)
        return self.cache[url]


def existing_seeds(alembics_dir):
    """{seed_id: aid} for every Alembic on disk that came from a seed."""
    out = {}
    if not os.path.isdir(alembics_dir):
        return out
    for aid in os.listdir(alembics_dir):
        p = os.path.join(alembics_dir, aid, "state.json")
        if valid_id(aid) and os.path.isfile(p):
            try:
                with open(p) as f:
                    sid = json.load(f).get("seed_id")
            except (OSError, ValueError):
                continue
            if sid:
                out[sid] = aid
    return out


def _question(q, n, now):
    opts = q.get("options") or {}
    if isinstance(opts, list):
        opts = {o["letter"]: o["text"] for o in opts}
    return {
        "n": n,
        "qid": q["qid"],
        "text": q["text"],
        "options": opts,
        "pick": q.get("pick") if q.get("pick") in opts else sorted(opts)[0],
        "why": q.get("why", ""),
        "status": q.get("status")
        or ("answered" if q.get("answer") else "open"),
        "history": [
            dict(h, rev=h.get("rev", i), at=h.get("at", now))
            for i, h in enumerate(q.get("history") or [], start=1)
        ],
        "answer": q.get("answer"),
        "answer_letter": q.get("answer_letter"),
        "by": "owner" if q.get("answer") else None,
        "at": now,
    }


def build_seed(seed, aid, capture, folder, now=None):
    """Write one seed's Alembic into folder (not yet the live path)."""
    now = now or utc_now()
    urls = [s["url"] for s in seed["sources"]]
    a = new_alembic(
        aid,
        seed["title"][:120],
        seed["goal_text"],
        urls,
        seed.get("visibility", "public"),
        "seed",
    )
    a["created_at"] = now
    a["seed_id"] = seed["seed_id"]
    a["direction"] = seed.get("direction", "")
    sdir = os.path.join(folder, "sources")
    for n, s in enumerate(seed["sources"], start=1):
        entry = Agent._source_entry(n, s["url"], "owner")
        entry.update(capture_one(capture, s["url"], n, sdir))
        if isinstance(capture, CachedCapture) and isinstance(
            capture.inner, FakeCapture
        ):
            entry["via"] = "fake (--no-fetch)"
        entry["note"] = s.get("note", "")
        a["sources"].append(entry)
    a["details"] = [
        {"by": d["by"], "text": d["text"], "at": now}
        for d in seed.get("details", [])
    ]
    qs = [
        _question(q, i, now)
        for i, q in enumerate(seed.get("interview", []), start=1)
    ]
    a["questions"] = qs
    a["max_questions"] = len(qs) or None
    # Comments: on the source they name; an agent comment replies to the
    # last human comment on the same source.
    by_url = {s["url"]: str(n) for n, s in enumerate(seed["sources"], start=1)}
    last_human = {}
    for c in seed.get("comments", []):
        ref = by_url.get(c.get("source_url"))
        if not ref:
            continue
        agent = c.get("by") == AGENT_NAME
        cid = f"c{a['next_comment']}"
        a["next_comment"] += 1
        a["comments"].append(
            {
                "id": cid,
                "on": {"kind": "source", "ref": ref},
                "by": c["by"],
                "text": c["text"],
                "at": now,
                "agent": agent,
                "reply_to": last_human.get(ref) if agent else None,
            }
        )
        if not agent:
            last_human[ref] = cid
    # Versions: v0 at intake, then one per answer, in interview order. A
    # reopened question counts with its answer from before the reopen.
    stage = seed.get("stage", "sources")
    plan = seed.get("plan") or None
    answered = [
        b
        for b in (before_reopen(q) for q in qs)
        if b.get("status") == "answered"
    ]
    k = len(answered) if (qs or plan) else -1
    graph, repairs = {"nodes": [], "edges": []}, []
    if plan and plan.get("graph"):
        graph, repairs = validate_graph(
            plan["graph"], urls, [q["qid"] for q in qs], trust_done=True
        )
    snaps = os.path.join(folder, "snapshots")
    for i in range(k + 1):
        label = "intake" if i == 0 else answered[i - 1]["qid"].lower()
        last = i == k
        snap_dir = os.path.join(snaps, f"v{i}")
        os.makedirs(snap_dir, exist_ok=True)
        state = {
            "n": i,
            "questions": answered[:i],
            "plan_version": i,
            "plan_graph": graph
            if (last and plan)
            else {"nodes": [], "edges": []},
            "sources": a["sources"],
            "details": a["details"],
            "at": now,
        }
        Agent._write_json(os.path.join(snap_dir, "state.json"), state)
        if last and plan:
            with open(os.path.join(snap_dir, "plan.md"), "w") as f:
                f.write(plan["text"].strip() + "\n")
        a["versions"].append(
            {
                "name": f"{aid}-v{i}-{label}",
                "n": i,
                "checkpoint": CHECKPOINT_NAME,
                "at": now,
            }
        )
    a["plan_version"] = k
    if plan:
        os.makedirs(os.path.join(folder, "plans"), exist_ok=True)
        with open(os.path.join(folder, "plans", f"v{k}.md"), "w") as f:
            f.write(plan["text"].strip() + "\n")
        a["plan_graph"] = graph
        a["plan_repairs"] = repairs
        a["plan_label"] = "seed"
    a["done"] = stage in ("map", "locked")
    a["stage"] = (
        "locked" if (seed.get("locked") or stage == "locked") else stage
    )
    a["events"] = [{"at": now, "text": f"loaded from the demo seeds ({stage})"}]
    a["rev"] = 1
    Agent._write_json(os.path.join(folder, "state.json"), a)
    return a


def _rekey(folder, old, new):
    """Give a staged (not yet live) seed folder a new id."""
    p = os.path.join(folder, "state.json")
    with open(p) as f:
        a = json.load(f)
    a["id"] = new
    for v in a.get("versions", []):
        if v.get("name", "").startswith(old + "-"):
            v["name"] = new + v["name"][len(old) :]
    Agent._write_json(p, a)


def _move_in(tmp, aid, alembics, taken, sid, tries=20):
    """Rename the staged folder into place, one step (all or nothing). An
    id taken meanwhile (a live create, another loader) gets a new one: the
    staged folder is re-keyed and the rename retried. Returns the id."""
    for _ in range(tries):
        dest = os.path.join(alembics, aid)
        if not os.path.exists(dest):
            try:
                os.rename(tmp, dest)
                return aid
            except OSError:
                if not os.path.exists(dest):
                    raise
        taken |= set(os.listdir(alembics)) | {aid}
        new = seed_aid(sid, taken)
        _rekey(tmp, aid, new)
        taken.add(new)
        aid = new
    raise RuntimeError(f"no free id for seed {sid}")


def load_seeds(seeds, data_dir, capture, log=print):
    """Load every seed not already loaded. Returns {seed_id: (aid, "new" |
    "kept")}. Never touches an Alembic it did not make."""
    alembics = os.path.join(os.path.abspath(data_dir), "alembics")
    os.makedirs(alembics, exist_ok=True)
    have = existing_seeds(alembics)
    taken = set(os.listdir(alembics))
    # This run's own staging dir: another run (or a crashed one) keeps its own.
    staging = os.path.join(os.path.abspath(data_dir), f".seeding.{os.getpid()}")
    shutil.rmtree(staging, ignore_errors=True)
    os.makedirs(staging)
    out = {}
    for seed in seeds:
        sid = seed["seed_id"]
        if sid in have:
            out[sid] = (have[sid], "kept")
            log(f"kept  {sid} -> {have[sid]} (already loaded)")
            continue
        aid = seed_aid(sid, taken)
        taken.add(aid)
        tmp = os.path.join(staging, f"{aid}.{os.getpid()}")
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp)
        a = build_seed(seed, aid, capture, tmp)
        aid = _move_in(tmp, aid, alembics, taken, sid)
        a["id"] = aid
        have[sid] = aid
        out[sid] = (aid, "new")
        failed = sum(
            1 for s in a["sources"] if not str(s.get("status")).startswith("2")
        )
        log(
            f"new   {sid} -> {aid} stage {a['stage']}: {len(a['sources'])} sources"
            + (f" ({failed} failed to capture)" if failed else "")
            + f", {len(a['questions'])} questions, {len(a['plan_graph']['nodes'])} plan steps"
        )
    shutil.rmtree(staging, ignore_errors=True)
    return out
