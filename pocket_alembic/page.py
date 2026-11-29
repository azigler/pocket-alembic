"""HTML shells. The live parts are rendered by static/pa.js from JSON.

Two pages:
  "/"       the index: start an Alembic, open one by ID, the public list
            (a graph when the kit's PAGraph is present), the connector
            strip and the activity feed.
  "/a/<id>" one Alembic. Section order follows the story: sources and
            notes -> interview -> comments -> transmute (the plan) -> map
            -> eject, then versions and the owner's settings.

Every user or model string goes through escape() here and through
textContent in pa.js. Studio's kit (static/kit/pa.css, pa-sketch.js,
pa-graph.js) is loaded when present; static/style.css is the fallback.
"""

import os
import re
from concurrent.futures import ThreadPoolExecutor
from html import escape

from .checkpoint import CheckpointError
from .gateway import GatewayError

STATIC_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static"
)
CHECK_TIMEOUT = 8
KIT_CSS = ("pa.css",)
KIT_JS = ("pa-sketch.js", "pa-graph.js")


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


# --- shared pieces -----------------------------------------------------------


def kit_present(name):
    return os.path.isfile(os.path.join(STATIC_DIR, "kit", name))


def _head(title, page, extra_attrs=""):
    css = ['<link rel="stylesheet" href="/static/style.css">']
    css += [
        f'<link rel="stylesheet" href="/static/kit/{n}">'
        for n in KIT_CSS
        if kit_present(n)
    ]
    js = [
        f'<script defer src="/static/kit/{n}"></script>'
        for n in KIT_JS
        if kit_present(n)
    ]
    js.append('<script defer src="/static/pa.js"></script>')
    return (
        "<!doctype html><html lang=en><head><meta charset=utf-8>"
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{_e(title)}</title>" + "".join(css) + "".join(js) + "</head>"
        f'<body class="pa pa-{page}" data-page="{page}"{extra_attrs}>'
    )


def _masthead(sub=""):
    return (
        '<header class="pa-masthead"><a class="pa-brand" href="/">'
        '<span class="pa-flask" aria-hidden="true"></span>Pocket Alembic</a>'
        f'<p class="pa-tag">{sub or "your own private Alembic, on your own Sprite"}</p></header>'
    )


FOOT = (
    '<footer class="pa-foot"><p>Built in a day for Fly.io Hacksgiving 2026. '
    "A personal agent on a Fly Sprite: sources in, an interview, a plan out, "
    "every version a checkpoint. Source: the public repo pocket-alembic.</p></footer>"
)


# --- the index ------------------------------------------------------------------


def render_index(agent, strip, admin, actions_enabled, notice=""):
    cfg = agent.cfg
    out = [_head("Pocket Alembic", "index"), _masthead()]
    out.append(
        '<section id="about" class="pa-card pa-about"><p>A Sprite is a small computer'
        " that belongs to one person. This one runs its owner's Alembic: an agent"
        " that takes a messy pile of links and ideas, interviews you one question at"
        " a time, and distills a plan you can check. Each version of the plan is a"
        " checkpoint you can rewind.</p><p>Below, peek into the owner's public"
        " Alembics, each at a different stage. Or start your own: it is private"
        " unless you choose public, and its links are the only way in.</p></section>"
    )
    if notice:
        out.append(f'<p class="pa-notice">{_e(notice)}</p>')
    if not cfg.intake_on:
        out.append(
            '<p class="pa-failing">Intake is off: the agent reads no new mail right now.</p>'
        )

    # start
    out.append(
        '<section id="start" class="pa-card"><h2>Start an Alembic</h2>'
        '<form method="post" action="/new" class="pa-form pa-start">'
        '<label>Your idea or goal<textarea name="idea" rows="4" maxlength="2000" required'
        ' placeholder="A messy idea, a goal, a question. One line is enough."></textarea></label>'
        '<label>Links (optional, one per line)<textarea name="links" rows="3" maxlength="4000"'
        ' placeholder="https://..."></textarea></label>'
        '<fieldset class="pa-vis"><legend>Who can see it</legend>'
        '<label><input type="radio" name="visibility" value="private" checked> Private: only its links open it</label>'
        '<label><input type="radio" name="visibility" value="public"> Public: listed on this page</label>'
        "</fieldset>"
        '<div class="pa-hp" aria-hidden="true"><label>Leave this empty'
        '<input type="text" name="website" tabindex="-1" autocomplete="off"></label></div>'
        '<button class="pa-btn pa-primary">Start the Alembic</button></form>'
    )
    if (
        cfg.intake_on
        and cfg.agentmail_inbox_id
        and "@" in cfg.agentmail_inbox_id
    ):
        out.append(
            f'<p class="pa-intake">Or mail a goal, with links, to <b>{_e(cfg.agentmail_inbox_id)}</b>.'
            " The one reply carries its links.</p>"
        )
    out.append("</section>")

    # open by id
    out.append(
        '<section id="open" class="pa-card"><h2>Open an Alembic by ID</h2>'
        '<form method="get" action="/open" class="pa-form pa-open">'
        '<label>Alembic ID <input name="id" placeholder="amber-otter-42" maxlength="40"'
        ' pattern="[A-Za-z -]+[0-9 ]+" required></label>'
        '<button class="pa-btn">Open</button></form>'
        '<p class="pa-hint">A private Alembic opens only from its owner or contributor link.</p></section>'
    )

    # public list (pa.js swaps in the graph when the kit is present)
    out.append(
        '<section id="public" class="pa-card"><h2>Public Alembics on this Sprite</h2>'
        '<div id="pa-graph" class="pa-graph" aria-hidden="true"></div><ul id="pa-public" class="pa-public">'
    )
    pubs = agent.public_alembics()
    for a in pubs:
        answered = sum(
            1 for q in a["questions"] if q.get("status") == "answered"
        )
        out.append(
            f'<li class="pa-node stage-{_e(a["stage"])}"><a href="/a/{_e(a["id"])}">{_e(a["title"])}</a>'
            f' <span class="pa-id">{_e(a["id"])}</span> <span class="pa-stage">{_e(a["stage"])}</span>'
            f" <small>{len(a['sources'])} sources, {answered} answers</small></li>"
        )
    if not pubs:
        out.append('<li class="pa-empty">No public Alembics yet.</li>')
    out.append("</ul></section>")

    # strip
    out.append(
        '<section id="strip" class="pa-card"><h2>Connectors, checked live on this page load</h2><ul>'
    )
    for c in strip:
        cls = c["status"].replace(" ", "-")
        out.append(
            f'<li class="conn {cls}"><b>{_e(c["name"])}</b> <span class="status">{_e(c["status"])}</span>'
            f" <small>{_e(c['detail'])}</small></li>"
        )
    out.append("</ul></section>")

    # activity
    g = agent.g
    out.append(
        '<section id="activity" class="pa-card"><h2>Activity</h2>'
        f"<p><small>Refused mail (not allowed, or flagged): {_e(g['refused'])}."
        f" New Alembics over the daily cap: {_e(g.get('capped', 0))}.</small></p><ul class=pa-feed>"
    )
    for ev in agent.public_events():
        who = (
            f'<span class="pa-id">{_e(ev["who"])}</span> ' if ev["who"] else ""
        )
        out.append(
            f"<li><small>{_e(ev['at'])}</small> {who}{_e(ev['text'])}</li>"
        )
    out.append("</ul></section>")

    # admin
    out.append('<section id="admin" class="pa-card pa-admin">')
    if not actions_enabled:
        out.append(
            "<p>Owner actions are off: ALEMBIC_ADMIN_TOKEN is not set.</p>"
        )
    elif admin:
        out.append(
            "<h2>Sprite owner</h2><p>You act as owner on every Alembic.</p>"
            '<form method="post" action="/logout" class="inline"><button class="pa-btn">Log out</button></form> '
            '<form method="post" action="/admin/poll" class="inline"><button class="pa-btn">Check mail now</button></form>'
        )
        out.append(_sprite_restore(agent))
    else:
        out.append(
            '<form method="post" action="/login" class="inline"><label>Sprite owner token '
            '<input type="password" name="token" autocomplete="current-password"></label>'
            ' <button class="pa-btn">Log in</button></form>'
        )
    out.append("</section>")
    out.append(FOOT + "</body></html>")
    return "".join(out)


def _sprite_restore(agent):
    try:
        cps = agent.cp.list()
    except (CheckpointError, OSError, ValueError) as e:
        return f'<p class="pa-failing">Could not list checkpoints: {_e(str(e)[:120])}</p>'
    if not cps:
        return "<p>No Sprite checkpoints yet.</p>"
    rows = [
        "<details><summary>Whole-Sprite restore (rewinds EVERY Alembic)</summary>"
        "<p>A Sprite checkpoint holds the whole disk. Restoring one rewinds every"
        " Alembic, and the code, to that moment. A safety checkpoint is taken first."
        " To rewind one Alembic only, use Restore on its own page.</p><table>"
        "<tr><th>checkpoint</th><th>name</th><th>created (UTC)</th><th></th></tr>"
    ]
    for c in cps[:30]:
        rows.append(
            f"<tr><td>{_e(c['id'])}</td><td><code>{_e(c.get('comment'))}</code></td>"
            f"<td>{_e(c.get('create_time'))}</td><td>"
            '<form method="post" action="/admin/restore" class="inline pa-confirm"'
            ' data-confirm="Rewind the WHOLE Sprite, every Alembic?">'
            f'<input type="hidden" name="checkpoint_id" value="{_e(c["id"])}">'
            '<button class="pa-btn pa-danger">Restore Sprite</button></form></td></tr>'
        )
    rows.append("</table></details>")
    return "".join(rows)


# --- one Alembic -----------------------------------------------------------------


def render_alembic(agent, aid, role, reveal=None):
    a = agent.alembics[aid]
    out = [
        _head(
            f"{a['title']} - Pocket Alembic",
            "alembic",
            f' data-id="{_e(aid)}" data-role="{_e(role)}"',
        ),
        _masthead(),
    ]
    out.append(
        f'<section id="head" class="pa-card pa-head"><p class="pa-id">{_e(aid)}</p>'
        f'<h1 id="pa-title">{_e(a["title"])}</h1>'
        f'<p class="pa-badges"><span id="pa-vis" class="pa-badge vis-{_e(a["visibility"])}">{_e(a["visibility"])}</span>'
        f' <span id="pa-stage" class="pa-badge stage-{_e(a["stage"])}">{_e(a["stage"])}</span>'
        f' <span class="pa-badge role-{_e(role)}">you: {_e(role)}</span>'
        ' <span id="pa-live" class="pa-live" title="live updates">live</span></p>'
        f'<pre id="pa-goal" class="pa-goal">{_e(a["goal"]["text"])}</pre></section>'
    )
    if reveal:
        ok, ck = reveal
        out.append(
            '<section id="keys" class="pa-card pa-keys"><h2>Save these links. They are shown once.</h2>'
            "<p>Owner link: answer the interview and change settings. Keep it to yourself.</p>"
            f'<p><code class="pa-key">{_e(agent.link(aid, ok))}</code></p>'
        )
        if ck:
            out.append(
                "<p>Contributor link: share it. Holders can add sources and notes.</p>"
                f'<p><code class="pa-key">{_e(agent.link(aid, ck))}</code></p>'
            )
        out.append(
            "<p><small>The links are not stored on this Sprite, only a keyed digest of"
            " them. This browser remembers the owner link in a cookie.</small></p></section>"
        )
    can_add = role in ("owner", "contributor")
    out.append(
        '<section id="sources" class="pa-card"><h2>Sources and notes</h2>'
        '<ol id="pa-sources" class="pa-sources"></ol>'
        '<h3>Notes</h3><ul id="pa-details" class="pa-details"></ul>'
    )
    if can_add:
        out.append(
            f'<form method="post" action="/a/{_e(aid)}/source" class="pa-form pa-live-form">'
            '<label>Add a source <input type="url" name="url" required maxlength="2000" placeholder="https://..."></label>'
            '<label>Your name <input name="by" maxlength="40" placeholder="anonymous"></label>'
            '<button class="pa-btn">Add source</button></form>'
            f'<form method="post" action="/a/{_e(aid)}/detail" class="pa-form pa-live-form">'
            '<label>Add a note <textarea name="text" rows="2" required maxlength="2000"></textarea></label>'
            '<label>Your name <input name="by" maxlength="40" placeholder="anonymous"></label>'
            '<button class="pa-btn">Add note</button></form>'
            '<p class="pa-hint">New sources and notes feed the next plan version.</p>'
        )
    out.append("</section>")
    out.append(
        '<section id="interview" class="pa-card"><h2>Interview</h2>'
        '<div id="pa-current" class="pa-current"></div><ol id="pa-answered" class="pa-answered"></ol></section>'
        '<section id="comments" class="pa-card"><h2>Comments</h2><div id="pa-comments"></div></section>'
        '<section id="transmute" class="pa-card"><h2>Transmute: the plan</h2>'
        '<p id="pa-plan-meta" class="pa-meta"></p><pre id="pa-plan" class="pa-plan"></pre>'
        '<details id="pa-diff-box"><summary>What changed since the last version</summary>'
        '<pre id="pa-diff" class="diff"></pre></details></section>'
        '<section id="map" class="pa-card"><h2>Map</h2><div id="pa-map" class="pa-map"></div></section>'
        '<section id="eject" class="pa-card"><h2>Eject</h2><p id="pa-eject"></p></section>'
        '<section id="versions" class="pa-card"><h2>Versions</h2>'
        "<p class=pa-hint>Each version has a Sprite checkpoint and its own snapshot."
        " Restore here rewinds this Alembic only.</p>"
        '<ol id="pa-versions" class="pa-versions"></ol></section>'
    )
    if role == "owner":
        out.append(
            '<section id="settings" class="pa-card pa-settings"><h2>Owner settings</h2>'
            f'<form method="post" action="/a/{_e(aid)}/settings" class="pa-form pa-live-form inline">'
            '<input type="hidden" name="visibility" id="pa-vis-next" value="">'
            '<button class="pa-btn" id="pa-vis-btn">Toggle public / private</button></form> '
            f'<form method="post" action="/a/{_e(aid)}/settings" class="pa-form pa-live-form inline">'
            '<input type="hidden" name="locked" id="pa-lock-next" value="">'
            '<button class="pa-btn" id="pa-lock-btn">Lock / unlock</button></form> '
            f'<form method="post" action="/a/{_e(aid)}/contributor-key" class="pa-form inline pa-confirm"'
            ' data-confirm="Make a new contributor link? The old one stops working.">'
            '<button class="pa-btn">New contributor link</button></form> '
            f'<form method="post" action="/a/{_e(aid)}/retry" class="pa-form pa-live-form inline">'
            '<button class="pa-btn">Retry a stuck step</button></form></section>'
        )
    out.append(
        '<noscript><p class="pa-notice">The live view needs JavaScript. The plan so far:</p>'
        f"<pre>{_e(agent.plan_text(aid, a['plan_version']))}</pre></noscript>"
    )
    out.append(FOOT + "</body></html>")
    return "".join(out)


def render_new_key(agent, aid, ck):
    return (
        _head("New contributor link - Pocket Alembic", "key")
        + _masthead()
        + '<section id="keys" class="pa-card pa-keys"><h2>New contributor link. It is shown once.</h2>'
        f'<p><code class="pa-key">{_e(agent.link(aid, ck))}</code></p>'
        "<p>The old contributor link no longer works.</p>"
        f'<p><a href="/a/{_e(aid)}">Back to the Alembic</a></p></section>'
        + FOOT
        + "</body></html>"
    )


def render_message(title, text, status_class="pa-notice"):
    return (
        _head(f"{title} - Pocket Alembic", "msg")
        + _masthead()
        + f'<section class="pa-card"><h2>{_e(title)}</h2><p class="{status_class}">{_e(text)}</p>'
        '<p><a href="/">Back to the Pocket Alembic</a></p></section>'
        + FOOT
        + "</body></html>"
    )


_ID_CHARS = re.compile(r"[^a-z0-9-]")


def normalize_id(raw):
    s = re.sub(r"\s+", "-", (raw or "").strip().lower())
    return _ID_CHARS.sub("", s)[:40]
