"""The feedback loop's pure parts: check the model's re-read reply, and
rebuild a question as it was before a reopen.

The re-read reply (prompts/reread.txt) is
  {"replies": [{"comment": "<comment id>", "text": "..."}],
   "changes": [{"op": "reopen" | "change" | "add", "qid": "...",
                "why": "<why it changed>", "from": "<event id>",
                "question": "...", "options": {"A": ...}, "pick": "A",
                "why_pick": "..."}]}
Nothing in it is trusted: a reply must answer a comment in this batch, a
change must name a question that exists (reopen needs an answered one),
"add" needs a full question, and at most MAX_CHANGES changes are kept.
"""

import re

MAX_CHANGES = 2
REPLY_MAX = 600
WHY_MAX = 300

_TEXT_BEFORE = re.compile(
    r"^(?P<q>.*?\?)\s*A:\s*(?P<a>.*?)\.\s+B:\s*(?P<b>.*?)(?:\.\s+C:\s*(?P<c>.*?))?\.?\s*$",
    re.S,
)
_ANSWER_BEFORE = re.compile(r"^\s*([A-C])\s*[:.)]\s*(.*)$", re.S)


def split_question_text(text):
    """'How? A: x. B: y. C: z.' -> ('How?', {'A': 'x', ...}) or (text, {})."""
    m = _TEXT_BEFORE.match((text or "").strip())
    if not m:
        return (text or "").strip(), {}
    opts = {"A": m.group("a").strip(), "B": m.group("b").strip()}
    if m.group("c"):
        opts["C"] = m.group("c").strip()
    return m.group("q").strip(), opts


def before_reopen(q):
    """A reopened question as it stood before its last change: answered,
    with the old text, options and answer. Other questions come back as is."""
    if q.get("status") != "reopened" or not q.get("history"):
        return dict(q)
    h = q["history"][-1]
    text, opts = split_question_text(h.get("text_before") or q["text"])
    if not opts:
        opts = dict(q.get("options") or {})
    ans = (h.get("answer_before") or "").strip()
    letter = None
    m = _ANSWER_BEFORE.match(ans)
    if m and m.group(1) in opts:
        letter, ans = m.group(1), opts[m.group(1)]
    old = dict(q)
    old.update(
        {
            "text": text or q["text"],
            "options": opts,
            "pick": q.get("pick") if q.get("pick") in opts else sorted(opts)[0],
            "answer": ans or None,
            "answer_letter": letter,
            "status": "answered" if ans else "open",
            "history": list(q["history"][:-1]),
        }
    )
    return old


def _options(raw):
    if isinstance(raw, list):  # [{"letter", "text"}]
        raw = {
            str(o.get("letter", "")): o.get("text", "")
            for o in raw
            if isinstance(o, dict)
        }
    if not isinstance(raw, dict):
        return {}
    opts = {
        str(k).strip().upper()[:1]: re.sub(r"\s+", " ", str(v)).strip()[:300]
        for k, v in raw.items()
        if str(v).strip()
    }
    return {k: v for k, v in opts.items() if k in ("A", "B", "C")}


def validate_reread(reply, comment_ids, questions, event_ids):
    """Return (replies, changes) that are safe to apply."""
    if not isinstance(reply, dict):
        raise ValueError("the re-read reply is not an object")
    cids = set(comment_ids)
    by_qid = {q["qid"]: q for q in questions}
    replies, done = [], set()
    for r in reply.get("replies") or []:
        if not isinstance(r, dict):
            continue
        cid = str(r.get("comment") or r.get("to") or "").strip()
        text = re.sub(
            r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(r.get("text") or "")
        ).strip()
        if cid in cids and cid not in done and text:
            done.add(cid)
            replies.append({"comment": cid, "text": text[:REPLY_MAX]})
    changes, touched = [], set()
    for c in reply.get("changes") or []:
        if len(changes) >= MAX_CHANGES or not isinstance(c, dict):
            continue
        op = str(c.get("op") or "").strip().lower()
        why = re.sub(r"\s+", " ", str(c.get("why") or "")).strip()[:WHY_MAX]
        src = str(c.get("from") or "").strip()
        if src not in event_ids:
            src = ""
        if not why:
            continue  # a change with no reason is not shown, so not made
        new_q = str(c.get("question") or "").strip()[:500]
        opts = _options(c.get("options"))
        pick = str(c.get("pick") or "").strip().upper()[:1]
        if opts and pick not in opts:
            pick = sorted(opts)[0]
        out = {
            "op": op,
            "why": why,
            "from": src,
            "why_pick": str(c.get("why_pick") or "").strip()[:200],
        }
        if op == "add":
            if not new_q or not (2 <= len(opts) <= 3):
                continue
            out.update({"question": new_q, "options": opts, "pick": pick})
        elif op in ("reopen", "change"):
            qid = str(c.get("qid") or "").strip()
            q = by_qid.get(qid)
            if not q or qid in touched:
                continue
            if op == "reopen" and q.get("status") != "answered":
                continue
            if op == "change" and not new_q and not opts:
                continue
            if opts and not (2 <= len(opts) <= 3):
                opts = {}
            out.update(
                {"qid": qid, "question": new_q, "options": opts, "pick": pick}
            )
            touched.add(qid)
        else:
            continue
        changes.append(out)
    return replies, changes
