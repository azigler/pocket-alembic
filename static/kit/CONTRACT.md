# Pocket Alembic kit: the contract

Plain files, no build step. Every URL inside the kit is relative, so the folder works at any path
(for example `pocket_alembic/static/kit/`).

## Load it

```html
<link rel="stylesheet" href="/static/kit/pa.css">
<body class="pa-page">
  ...
<script src="/static/kit/pa-sketch.js"></script>   <!-- hand-drawn borders; optional -->
<script src="/static/kit/pa-graph.js"></script>    <!-- window.PAGraph -->
<script src="/static/kit/pa-plan.js"></script>     <!-- window.PAPlan -->
```

The three scripts load their vendor files (`vendor/rough.js`, `vendor/d3-*-min.js`) on demand from
their own folder. `window.PAGraph` and `window.PAPlan` exist as soon as the script runs.
Without JS every component still looks hand-cut (CSS borders); with JS the lines turn sketchy.

`demo/pa-render.js` is a reference renderer: JSON in, the markup below out, keyed re-render on each
`update`. Copy it or match its markup. `demo/fake-live.js` is only for the mockups.
`PARender.connect({kind, root, load, events, opts: {makeHref, ejectHref(id, fmt)}})`; the defaults are
`index.html#pa-make` and `/a/<id>/plan.<md|json>`.

## The Alembic page, in story order

`alembic.html` renders six numbered sections, top to bottom, with ids for the in-page nav:
1. `#pa-s-sources` sources and notes (`details`), 2. `#pa-s-interview` the interview card,
3. `#pa-s-comments` one thread per source with comments (the agent's replies marked),
4. `#pa-s-transmute` plan text, step tally, what changed, versions, 5. `#pa-s-map` the plan graph you
can walk (a tap shows the step's check, sources, answers, and its needs/unlocks steps),
6. `#pa-s-eject` links to `/a/<id>/plan.md` and `/a/<id>/plan.json`.
The head shows the stage badge and a five-step stage rail. Stage `locked` disables every form.

## The feedback loop (Rev 4)

- A comment whose `by` is `"Alembic"` is the agent's reply: `.pa-comment.is-agent` with the steward face.
- A question with `status: "reopened"` shows `.pa-qstatus[data-status=reopened]` and an open
  `.pa-changed` ("changed because"): the last `history[]` entry's `why_changed`, a link to the
  source in `by_source_url` (its thread when it has one), and the struck `text_before` and
  `answer_before`. An answered question with history shows the same marker, closed.
- Toasts on update: new source, new comment, agent reply, answer, step done, plan version, and
  "A new source reopened Q3" or "Jordan's comment reopened Q3" when a question turns `reopened`.
- Toasts sit at the bottom, two at most on a phone. They never cover an element with
  `data-pa-active` (the interview card): the stack moves above the card, or to the top edge.

## JS APIs

```js
const g = PAGraph.mount(el, { nodes: [{ id, title, sources, answers, public }], links: [{ source, target }] }, opts);
g.update(data);            // same shape; new nodes pop in near a linked node, size changes tween + pulse
g.on('open', (id) => {});  // mouse click on a node, or a second tap on a picked node (also DOM event 'pa:open')
g.pick(id); g.fit(); g.zoom(1.3); g.stats(); g.destroy(); await g.ready;
// opts: { emptyTitle, emptyText, labelMax, onOpen }
// Labels: the biggest nodes only (labelMax; default by canvas area, 5 on a phone, about 25 on a
// desktop) plus the hovered or picked node. A label tries below, above, right, left of its node and
// is dropped if it would touch another label or another node. On touch the first tap picks a node.
// radius = clamp(8 + 5.2 * sqrt(sources + answers), 9, 46). Empty arrays show the empty state.
// The box gets .is-loading until the vendor files load, then .is-drawn while it shows nodes
// (.is-failed if they never load). A host's plain list right after the box, #pa-public or any
// [data-pa-graph-fallback] sibling, is hidden while .is-drawn is set.

const p = PAPlan.mount(el, { nodes: [{ id, label, done, check }], edges: [{ source, target }] }, opts);
p.update(data);            // cards slide to new places, new cards pop, a newly done node draws its tick
p.on('toggle', (id) => {}) // only with opts.interactive: a click on a node's tick box
p.on('open', (id) => {})   // only with opts.selectable: click, Enter or Space on a card (the map)
p.select(id, { scroll });  // marks one card .is-selected
p.relayout(); p.destroy();
// opts: { emptyTitle, emptyText, interactive, selectable }. Edges use source/target (not from/to).

PASketch.scan(root); PASketch.refresh();  // usually not needed: a MutationObserver sketches new markup
```

## Live

SSE `event: update`, data `{"rev": n, "kinds": [...]}` (source, detail, question, answer, plan,
comment, visibility, version). On each event: fetch the JSON again, re-render, call `update()`.
The mockups emit the same event from a timer (`demo/fake-live.js`), so the render path is the real one.

## Data attributes

| attribute | where | meaning |
|---|---|---|
| `data-sketch="box\|pill\|underline\|circle"` | any element | draw a rough line around/under it |
| `data-sketch-color="ink\|copper\|mint\|sky\|butter\|berry"` | with data-sketch | line colour |
| `data-sketch-fill="<colour>"` | with data-sketch | light hachure fill behind content |
| `data-pa-live` (+ `data-state="on\|off"`) | `.pa-live` | live dot; add class `is-ping` on each update |
| `data-pa-steward` (+ `data-mood`) | `<img>` | swap `src` to `art/steward-{idle,thinking,happy}.svg` |
| `data-pa-action="answer"` + `data-qid` `data-letter` | button | answer the current question |
| `data-pa-action="comment"` + `data-n` | form (`text`) | comment on source n (the start-a-thread form sends `n` as a field) |
| `data-pa-action="make"` | form (`text`, `visibility`) | make your own Alembic; `private` is checked by default |
| `data-pa-active` | any element | toasts keep clear of it (the interview card) |
| `data-pa-node="<id>"` | button in `.pa-map-detail` | walk the map to that step |
| `data-pa-eject="md\|json"` | `a` in `.pa-eject` | plan download link |
| `data-stage` | `.pa-badge--stage`, `.pa-stage` | sources, interview, flux, map, locked |
| `data-pa-action="add-source"` | form (`url`) | add a link |
| `data-pa-action="add-detail"` | form (`text`) | add a detail |
| `data-pa-action="copy-id"` + `data-id` | button | copy the Alembic ID |
| `data-pa-action="open-id"` | form (`id`) | go to an Alembic by ID |
| `data-status="ok\|failed\|pending"` | `.pa-source` | source fetch state |

Owners and contributors get enabled answer buttons and forms. A viewer (a visitor peeking in) gets
them `disabled`, plus `.pa-viewer-note` with a "Make your own" link. New Alembics are private by default.

## Classes

- Page: `pa-page` (on body), `pa-wrap`, `pa-header`, `pa-brand`, `pa-steward` (`--hero`), `pa-header-spacer`, `pa-footer`
- Type: `pa-h1` `pa-h2` `pa-h3` `pa-hand` `pa-muted` `pa-small` `pa-sr` (screen-reader only)
- Index: `pa-hero` `pa-hero-title` `pa-hero-copy` `pa-peek` `pa-hero-sub` `pa-cta-row` `pa-steps` `pa-step` `pa-step-arrow` `pa-graph` `pa-legend`; `pa-make` > `pa-make-art` `pa-make-form` `pa-vis-pick`; `pa-header-cta`
- ID box: `pa-idbox` `pa-idbox-label` `pa-idbox-row` `pa-input` (`pa-textarea`) `pa-idbox-hint`
- Buttons: `pa-btn` + `--primary` `--ghost` `--small` `--big`
- Alembic page: `pa-alembic-head` `pa-meta-row` `pa-alembic-title` `pa-goal` `pa-layout` `pa-col-main` `pa-col-side`
- Blocks: `pa-card` `pa-section` `pa-section-head` `pa-count` `pa-list`
- Badges: `pa-tag` (ID tag), `pa-badge` + `--public` `--private` `--role` `--stage` `--peek`, `pa-live`; `pa-stages` > `pa-stage` (`.is-past` `.is-now`)
- Story: `pa-story-nav`, `pa-story` > `pa-story-step` (+ `pa-step-title`, `pa-step-n`), `pa-split`
- People: `pa-chips` > `pa-chip` > `pa-chip-face`
- Sources: `pa-source` > `pa-source-n` `pa-source-title` `pa-source-meta` (`pa-source-domain` `pa-source-status` `pa-source-talk`)
- Comments: `pa-threads` > `article.pa-thread#pa-thread-<n>` > `pa-thread-on` (`pa-thread-title`) + `pa-comments` > `li.pa-comment` (`.is-agent`) > `pa-comment-face` + div > `pa-comment-by` `pa-comment-role` `pa-comment-at` `pa-comment-text`; `pa-form-row` (`--thread`), `pa-select`
- Interview: `pa-interview` > `pa-interview-kicker` (`pa-interview-progress` > span `.is-done`/`.is-now`) `pa-interview-q` `pa-options` > `pa-option` (`.is-pick`) > `pa-option-letter` `pa-option-text`; `pa-pick` > `pa-pick-label`; `pa-viewer-note`; `pa-answered` > `pa-answered-item` (`.has-history`) > `pa-answered-q`; `pa-qstatus[data-status]`; `pa-changed` (a `<details>`) > summary > `pa-changed-mark` `pa-changed-from`, `pa-changed-was`, `pa-changed-k`
- Plan (made by PAPlan): `pa-plan` > `pa-plan-edges` + `pa-plan-cards` > `pa-plan-node` (`.is-done`, `.is-new`, `.is-selected`) > `pa-plan-label` `pa-tick` `pa-plan-check`
- Transmute: `pa-transmute-text` `pa-transmute-tally`. Map: `pa-map` > `pa-map-graph` + `pa-map-detail` > `pa-map-kicker` `pa-map-title` `pa-map-check` `pa-map-block` `pa-map-hop` > `pa-map-chip`. Eject: `pa-eject` > `pa-eject-row`, `pa-locked-stamp`
- Changes: `pa-diff` > `pa-diff-add` `pa-diff-del` `pa-diff-hunk` `pa-diff-ctx`; `pa-versions` > `pa-version` (`.is-current`)
- Details: `pa-details` > `pa-detail` > `pa-detail-by`
- Toast: `pa-toasts` (`data-place="bottom|above|top"`) > `pa-toast` (`.is-leaving`)
- Empty: `pa-empty` > img + `pa-empty-title` + p
- Motion helpers: `pa-enter` (card drops in), `pa-pop`, `pa-flash`. All motion stops under `prefers-reduced-motion`.

## JSON shapes

`/a/<id>.json` (sample: `alembic.json`)

```
{ id, title, visibility: "public"|"private", role: "owner"|"contributor"|"viewer", rev,
  stage: "sources"|"interview"|"flux"|"map"|"locked",                       // Rev 4, additive
  goal: { text, created_at },
  sources: [{ n, url, title, fetched_at, status, bytes, raw: { html, md }, by, comments: [{ by, text, at }] }],
  details: [{ by, text, at }],
  interview: { current: { qid, text, options: [{ letter, text }], pick, why, answer: null, status, history } | null,
               answered: [{ qid, text, options, pick, answer, answer_letter, by, at, status, history }], max, done },
               // Rev 4: status "open"|"answered"|"reopened";
               // history [{ rev, text_before, answer_before, why_changed, by_source_url }]
  plan: { version, text, changed_since_prev: "<unified diff>",                // absent at stages sources, interview, flux
          graph: { nodes: [{ id, label, done, check, sources: [url] }], edges: [{ source, target }] } },
          // nodes[].sources: Phase B. The map also lists nodes[].answers (qids) if a node ever has them.
  versions: [{ name, n, checkpoint, at, current }],
  contributors: ["display name", ...],
  counts: { sources, answers } }
```

Samples: `alembic.json` (the flux seed) and one `alembic-<id>.json` per demo seed, made from the demo
seeds by a small converter that stays outside the kit. `alembic.html?id=<id>` loads `alembic-<id>.json`.

`/index.json` (sample: `index.json`): `{ rev, nodes: [{ id, title, sources, answers, public: true }], links: [{ source, target }] }`

## Tokens (pa.css `:root`)

Colours `--pa-paper --pa-card --pa-ink --pa-ink-soft --pa-ink-faint --pa-rule` and
`--pa-{copper,mint,sky,butter,berry}` with `-tint` and (most) `-deep`. Type `--pa-font-hand`
(Shantell Sans) and `--pa-font-body` (Atkinson Hyperlegible), sizes `--pa-text-{xs,sm,lg,xl,hero}`.
Space `--pa-s1..s8` (4 to 72 px). Shapes `--pa-r-sm --pa-r --pa-r-cut --pa-r-pill`. Shadows
`--pa-shadow --pa-shadow-lift`. Motion `--pa-ease-out --pa-ease-pop --pa-fast --pa-med --pa-slow`.

## Mockup URL flags

`?id=<id>` (alembic), `?tick=MS` (0 stops the timer), `?empty=1` (a new private Alembic),
`?visibility=public`, `?role=owner|contributor|viewer` (default viewer: peeking in), `?bench=200` (index).
`window.__paDemo.step()` runs the next scripted change by hand (for the film). On an Alembic page the
timer replays that Alembic's own newest events: the newest source, a person's comment, the agent's
reply, the reopen (flux), the last answer (interview) or the last tick (map). A locked one stays still.
