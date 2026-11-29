"""One-time move from the v1 single-goal data dir to one Alembic per goal.

v1 kept everything in data/state.json, data/sources/ and data/plans/.
On the first start of v2 (data/state.json present, data/global.json
absent) the v1 goal becomes ONE Alembic:
  * owned by the Sprite owner (the admin token; no owner key exists),
  * public, because it is the live demo goal,
  * answered questions stay answered; the open one (asked by mail) becomes
    the current question on the page,
  * its versions keep their Sprite checkpoint ids, and get per-version
    snapshots so a one-Alembic restore works for them too.
The mail bookkeeping (seen ids, counts, activity) moves to global.json.
The sender address is NOT carried over. state.json is renamed
state.v1.json, so this runs once.
"""

import json
import os
import shutil

from . import mail as mailmod
from .ids import new_id

KNOWN_STEPS = ("capture", "plan", "checkpoint", "ask")


def _question(q):
    answered = q.get("answer") is not None
    return {
        "n": q.get("n"),
        "qid": q["qid"],
        "text": q.get("question", ""),
        "options": q.get("options", {}),
        "pick": q.get("pick", ""),
        "why": q.get("why", ""),
        "status": "answered" if answered else "open",
        "history": [],
        "answer": q.get("answer"),
        "answer_letter": q.get("answer_letter"),
        "by": "owner" if answered else None,
        "at": q.get("answered_at") or q.get("sent_at"),
    }


def _source(x):
    return {
        "n": x["n"],
        "url": x["url"],
        "title": x.get("title", ""),
        "fetched_at": x.get("fetched_at", ""),
        "status": x.get("status"),
        "bytes": x.get("bytes", 0),
        "html": x.get("html"),
        "md": x.get("md"),
        "by": "owner",
        "comments": [],
    }


def migrate_v1(agent):
    from .agent import empty_global, new_alembic, utc_now

    old = os.path.join(agent.data, "state.json")
    if not os.path.isfile(old) or os.path.isfile(agent.global_path):
        return None
    with open(old) as f:
        v1 = json.load(f)
    g = empty_global()
    for k in ("seen", "refused", "capped", "events"):
        if k in v1:
            g[k] = v1[k]
    gc = v1.get("goal_counts") or {}
    g["goal_counts"].update(
        {k: gc[k] for k in ("day", "total", "by_sender", "notices") if k in gc}
    )
    for ev in g["events"]:
        ev.setdefault("aid", None)

    aid = None
    goal = v1.get("goal")
    if goal:
        taken = (
            set(os.listdir(agent.alembics_dir))
            if os.path.isdir(agent.alembics_dir)
            else set()
        )
        aid = new_id(taken)
        a = new_alembic(
            aid,
            (goal.get("subject") or "Untitled")[:120],
            goal.get("text", ""),
            goal.get("links", []),
            "public",
            "mail",
        )
        a["created_at"] = a["goal"]["created_at"] = (
            goal.get("received_at") or utc_now()
        )
        adir = os.path.join(agent.alembics_dir, aid)
        os.makedirs(adir, exist_ok=True)
        for sub in ("sources", "plans"):
            src = os.path.join(agent.data, sub)
            if os.path.isdir(src):
                shutil.move(src, os.path.join(adir, sub))
        try:
            with open(os.path.join(adir, "sources", "sources.json")) as f:
                a["sources"] = [_source(x) for x in json.load(f)]
        except FileNotFoundError:
            a["sources"] = []
        qs = [_question(q) for q in v1.get("questions", [])]
        # Only the last question can be open; drop an unsent one.
        qs = [
            q
            for i, q in enumerate(qs)
            if q["status"] == "answered" or i == len(qs) - 1
        ]
        a["questions"] = qs
        a["plan_version"] = v1.get("plan_version", -1)
        status = goal.get("status", "")
        a["done"] = status in ("awaiting approval", "closed")
        a["pending"] = [s for s in v1.get("pending", []) if s in KNOWN_STEPS]
        if a["done"]:
            a["stage"] = "map"
        elif qs:
            a["stage"] = "interview"
        answered = [q for q in qs if q["status"] == "answered"]
        for v in v1.get("versions", []):
            name = v["name"]
            n = int(name[1:].split("-")[0])
            a["versions"].append(
                {
                    "name": f"{aid}-{name}",
                    "n": n,
                    "checkpoint": v.get("checkpoint_id", ""),
                    "at": v.get("at", ""),
                }
            )
            snap = os.path.join(adir, "snapshots", f"v{n}")
            os.makedirs(snap, exist_ok=True)
            with open(os.path.join(snap, "state.json"), "w") as f:
                json.dump(
                    {
                        "n": n,
                        "questions": answered[:n],
                        "plan_version": n,
                        "plan_graph": {"nodes": [], "edges": []},
                        "sources": a["sources"],
                        "details": [],
                        "at": v.get("at", ""),
                    },
                    f,
                    indent=2,
                )
            plan = os.path.join(adir, "plans", f"v{n}.md")
            if os.path.isfile(plan):
                shutil.copyfile(plan, os.path.join(snap, "plan.md"))
        a["events"] = [
            {"at": utc_now(), "text": "moved from the v1 single-goal page"}
        ]
        with open(os.path.join(adir, "state.json"), "w") as f:
            json.dump(a, f, indent=2)
        g["events"].append(
            {
                "at": utc_now(),
                "text": "the v1 goal is now an Alembic",
                "aid": aid,
            }
        )

    # v1 queued goals (rare) become private Alembics only the admin owns;
    # nothing is mailed.
    queued = v1.get("queue") or []
    with open(agent.global_path, "w") as f:
        json.dump(g, f, indent=2)
    # Keep a v1 backup, without any address in it.
    if goal:
        goal.pop("from_addr", None)
    for item in v1.get("queue") or []:
        item.pop("from_addr", None)
    for item in v1.get("outbox") or []:
        item.pop("to", None)
    with open(os.path.join(agent.data, "state.v1.json"), "w") as f:
        json.dump(v1, f, indent=2)
    os.remove(old)
    if queued:
        agent._load_all()
        for item in queued:
            try:
                agent.create(
                    item.get("text") or item.get("subject") or "Untitled",
                    item.get("links")
                    or mailmod.extract_links(item.get("text", ""), agent.cfg.max_links),
                    visibility="private",
                    via="mail",
                    title=item.get("subject"),
                    kick=False,
                    owner_key=False,
                )
            except ValueError:
                continue
    return aid
