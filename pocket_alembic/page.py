"""The one page at the Sprite URL. Plain HTML, no JavaScript.

Section ids (for styling): strip, goal, sources, interview, plan, changes,
versions, approvals, activity. The stylesheet is static/style.css.
"""

import os
import re
from concurrent.futures import ThreadPoolExecutor
from html import escape

from .checkpoint import CheckpointError
from .gateway import GatewayError

COMMENT_RE = re.compile(r"^(v(\d+)-[a-z0-9-]+)(?: #[0-9a-f]+)?$")
CHECK_TIMEOUT = 8


def _e(s):
    return escape(str(s if s is not None else ""))


# --- the live connector strip --------------------------------------------


def _check(name, configured, fn):
    if not configured:
        return {
            "name": name,
            "status": "not configured",
            "detail": "no connection set",
        }
    try:
        out = fn()
        note = out[1] if isinstance(out, tuple) else ""
        return {
            "name": name,
            "status": "ok",
            "detail": note or "live check passed",
        }
    except GatewayError as e:
        return {
            "name": name,
            "status": "failing",
            "detail": f"HTTP {e.status}" if e.status else str(e.body)[:80],
        }
    except (CheckpointError, OSError, ValueError) as e:
        return {"name": name, "status": "failing", "detail": str(e)[:80]}


def check_connectors(agent):
    """Run every check now, in parallel. Never cached: one call per page load."""
    cp = agent.cp
    jobs = [
        ("AgentMail", agent.mail.configured, agent.mail.check),
        ("Firecrawl", agent.capture.configured, agent.capture.check),
        ("OpenRouter", agent.model.configured, agent.model.check),
        (
            "Checkpoints",
            cp.configured,
            lambda: (None, f"{len(cp.list())} on this Sprite"),
        ),
    ]
    with ThreadPoolExecutor(max_workers=len(jobs)) as ex:
        futs = [ex.submit(_check, *j) for j in jobs]
        results = []
        for (name, _, _), f in zip(jobs, futs, strict=True):
            try:
                results.append(f.result(timeout=CHECK_TIMEOUT + 2))
            except Exception as e:  # a hung check is a failing check
                results.append(
                    {
                        "name": name,
                        "status": "failing",
                        "detail": f"timeout: {type(e).__name__}",
                    }
                )
        return results


# --- rendering -------------------------------------------------------------


def _form(action, fields, label, admin, cls=""):
    if not admin:
        return ""
    hidden = "".join(
        f'<input type="hidden" name="{_e(k)}" value="{_e(v)}">'
        for k, v in fields.items()
    )
    return f'<form method="post" action="/action" class="inline {cls}"><input type="hidden" name="action" value="{_e(action)}">{hidden}<button>{_e(label)}</button></form>'


def render(agent, strip, admin, actions_enabled, notice=""):
    s = agent.state
    g = s["goal"]
    out = [
        "<!doctype html><html lang=en><head><meta charset=utf-8>",
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        "<title>Pocket Alembic</title>",
        '<link rel="stylesheet" href="/static/style.css"></head><body>',
        '<header><h1>Pocket Alembic</h1><p class="tag">goal in, sourced plan out, every version a Sprite checkpoint</p></header>',
    ]
    if notice:
        out.append(f'<p class="notice">{_e(notice)}</p>')
    cfg = getattr(agent, "cfg", None)
    if cfg is not None and not cfg.intake_on:
        out.append(
            '<p class="failing">Intake is off: the agent reads no new mail right now.</p>'
        )
    elif cfg is not None and cfg.agentmail_inbox_id and "@" in cfg.agentmail_inbox_id:
        out.append(
            f'<p class="intake">Mail a goal, with links, to <b>{_e(cfg.agentmail_inbox_id)}</b>.</p>'
        )

    # strip
    out.append(
        '<section id="strip"><h2>Connectors, checked live on this page load</h2><ul>'
    )
    for c in strip:
        cls = c["status"].replace(" ", "-")
        out.append(
            f'<li class="conn {cls}"><b>{_e(c["name"])}</b> <span class="status">{_e(c["status"])}</span> <small>{_e(c["detail"])}</small></li>'
        )
    out.append("</ul></section>")

    # goal
    out.append('<section id="goal"><h2>Goal</h2>')
    if g:
        out.append(
            f'<p class="status">status: {_e(g["status"])} &middot; received {_e(g["received_at"])}</p>'
        )
        out.append(
            f"<h3>{_e(g['subject'])}</h3><pre class=goaltext>{_e(g['text'])}</pre>"
        )
    else:
        out.append("<p>No goal yet. Mail one to the agent's inbox.</p>")
    if s["queue"]:
        out.append(
            f'<p class="queue">{len(s["queue"])} more goal(s) queued: one goal at a time.</p>'
        )
    out.append("</section>")

    # sources
    out.append('<section id="sources"><h2>Sources, captured raw</h2>')
    idx = agent._sources_index() if g else []
    if idx:
        out.append(
            "<table><tr><th>#</th><th>URL</th><th>fetched (UTC)</th><th>status</th><th>bytes</th><th>raw</th></tr>"
        )
        for x in idx:
            links = ""
            if x.get("html"):
                links = f'<a href="/sources/{_e(x["html"])}">html</a> &middot; <a href="/sources/{_e(x["md"])}">md</a>'
            out.append(
                f'<tr><td>S{_e(x["n"])}</td><td><a href="{_e(x["url"])}" rel="noopener noreferrer">{_e(x["url"])}</a></td>'
                f"<td>{_e(x['fetched_at'])}</td><td>{_e(x.get('status'))}</td><td>{_e(x.get('bytes'))}</td><td>{links}</td></tr>"
            )
        out.append(
            '</table><p><a href="/sources/sources.json">sources.json</a></p>'
        )
    else:
        out.append("<p>None yet.</p>")
    out.append("</section>")

    # interview
    out.append('<section id="interview"><h2>Interview</h2>')
    if s["questions"]:
        out.append("<ol>")
        for q in s["questions"]:
            opts = "".join(
                f'<li class="{"picked" if k == q.get("answer_letter") else ""}">{_e(k)}) {_e(v)}{" <em>(agent pick)</em>" if k == q["pick"] else ""}</li>'
                for k, v in sorted(q["options"].items())
            )
            ans = (
                f'<p class="answer">Answer: {_e(("option " + q["answer_letter"] + ": ") if q.get("answer_letter") else "")}{_e(q["answer"])}</p>'
                if q.get("answer") is not None
                else '<p class="waiting">Waiting for the reply mail.</p>'
            )
            out.append(
                f'<li><p class="q"><code>{_e(q["qid"])}</code> {_e(q["question"])}</p><ul class=opts>{opts}</ul><p class="why">Why the pick: {_e(q["why"])}</p>{ans}</li>'
            )
        out.append("</ol>")
    else:
        out.append("<p>No questions yet.</p>")
    out.append("</section>")

    # plan + changes
    n = s["plan_version"]
    out.append(
        f'<section id="plan"><h2>The plan so far{f" (v{n})" if n >= 0 else ""}</h2>'
    )
    out.append(
        f"<pre>{_e(agent.plan_text(n))}</pre>"
        if n >= 0
        else "<p>No plan yet.</p>"
    )
    out.append("</section>")
    out.append(
        f'<section id="changes"><h2>What changed since v{max(n - 1, 0)}</h2>'
    )
    diff = agent.plan_diff(n)
    if diff:
        out.append('<pre class="diff">')
        for line in diff:
            cls = (
                "add"
                if line.startswith("+") and not line.startswith("+++")
                else "del"
                if line.startswith("-") and not line.startswith("---")
                else "ctx"
            )
            out.append(f'<span class="{cls}">{_e(line)}</span>\n')
        out.append("</pre>")
    else:
        out.append("<p>Nothing to compare yet.</p>")
    out.append("</section>")

    # versions
    out.append(
        '<section id="versions"><h2>Versions (each one is a Sprite checkpoint)</h2>'
    )
    try:
        cps = agent.cp.list()
        cp_err = ""
    except (CheckpointError, OSError, ValueError) as e:
        cps, cp_err = [], str(e)[:120]
    rows = []
    for c in cps:
        m = COMMENT_RE.match(c.get("comment", ""))
        if m:
            rows.append((m.group(1), int(m.group(2)), c))
    if cp_err:
        out.append(
            f'<p class="failing">Could not list checkpoints: {_e(cp_err)}. Local record below.</p>'
        )
        rows = [
            (
                v["name"],
                int(v["name"][1:].split("-")[0]),
                {"id": v["checkpoint_id"], "create_time": v["at"]},
            )
            for v in s["versions"]
        ]
    if rows:
        out.append(
            "<table><tr><th>version</th><th>checkpoint</th><th>created (UTC)</th><th>plan</th><th></th></tr>"
        )
        current = s["versions"][-1]["name"] if s["versions"] else ""
        for name, vn, c in rows:
            plan_link = (
                f'<a href="/plan/v{vn}.md">plan v{vn}</a>'
                if os.path.exists(os.path.join(agent.plans_dir, f"v{vn}.md"))
                else ""
            )
            btn = _form(
                "restore",
                {"checkpoint_id": c["id"]},
                "Restore (asks for approval)",
                admin,
            )
            mark = (
                ' <span class="current">(current)</span>'
                if name == current
                else ""
            )
            out.append(
                f"<tr><td><code>{_e(name)}</code>{mark}</td><td>{_e(c['id'])}</td><td>{_e(c.get('create_time'))}</td><td>{plan_link}</td><td>{btn}</td></tr>"
            )
        out.append("</table>")
    else:
        out.append("<p>No versions yet.</p>")
    out.append("</section>")

    # approvals
    out.append('<section id="approvals"><h2>Waiting for approval</h2>')
    pending = [o for o in s["outbox"] if o["status"] == "pending"]
    if not pending:
        out.append(
            "<p>Nothing waits. Nothing is sent on its own except the interview questions.</p>"
        )
    for o in pending:
        if o["kind"] == "final":
            out.append(
                f'<div class="outgoing"><p>Mail to the allowlisted sender &middot; <b>{_e(o["subject"])}</b></p>'
            )
            if admin:
                out.append(
                    f'<form method="post" action="/action"><input type="hidden" name="id" value="{_e(o["id"])}">'
                    f'<textarea name="text" rows="12">{_e(o["text"])}</textarea>'
                    '<button name="action" value="approve">Approve</button> '
                    '<button name="action" value="edit">Save edit</button> '
                    '<button name="action" value="decline">Decline</button></form>'
                )
            else:
                out.append(f"<pre>{_e(o['text'])}</pre>")
            out.append("</div>")
        elif o["kind"] == "restore":
            out.append(
                f'<div class="outgoing"><p>Restore the Sprite to checkpoint <b>{_e(o["checkpoint_id"])}</b>. A safety checkpoint is taken first.</p>'
            )
            out.append(
                _form("approve", {"id": o["id"]}, "Approve restore", admin)
                + _form("decline", {"id": o["id"]}, "Decline", admin)
            )
            out.append("</div>")
    out.append("</section>")

    # activity
    out.append('<section id="activity"><h2>Activity</h2>')
    if s["stuck"]:
        out.append(
            f'<p class="failing">Step "{_e(s["stuck"])}" is stuck. {_form("retry", {}, "Retry", admin)}</p>'
        )
    out.append(
        f"<p>Refused messages (not on the allowlist, or flagged by AgentMail): {_e(s['refused'])}. "
        f"New goals dropped over the daily cap: {_e(s.get('capped', 0))}</p><ul>"
    )
    for ev in reversed(s["events"][-20:]):
        out.append(f"<li><small>{_e(ev['at'])}</small> {_e(ev['text'])}</li>")
    out.append("</ul></section>")

    # admin
    out.append('<footer id="admin">')
    if not actions_enabled:
        out.append(
            "<p>Page actions are off: ALEMBIC_ADMIN_TOKEN is not set.</p>"
        )
    elif admin:
        out.append(
            '<form method="post" action="/logout" class="inline"><button>Log out</button></form> '
            + _form("poll", {}, "Check mail now", admin)
        )
    else:
        out.append(
            '<form method="post" action="/login" class="inline"><label>Admin token <input type="password" name="token" autocomplete="current-password"></label> <button>Log in</button></form>'
        )
    out.append(
        "<p><small>Built in a day for Fly.io Hacksgiving 2026. Source: the public repo pocket-alembic.</small></p></footer>"
    )
    out.append("</body></html>")
    return "".join(out)
