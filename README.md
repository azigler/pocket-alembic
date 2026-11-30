# pocket-alembic

![Pocket Alembic: Feed it a mess. Get a plan.](static/brand/og.png)

Your own private Alembic, on your own Fly Sprite. Built for Fly.io
Hacksgiving 2026.

**Try it live:** https://pocket-alembic-bdidx.sprites.app (peek into the
owner's public Alembics, press "Try this one yourself" on any of them, or
start your own).

**Watch the launch film (64 s):**
https://cdn.zig.computer/pocket-alembic/pocket-alembic-launch-film-16x9.mp4

## What it is

**Feed it a mess. Get a plan.**

A Sprite is a small computer that belongs to one person. This repo turns
one into a personal agent: an **Alembic**. You give it a messy pile of
links, notes and ideas. It captures each link raw, interviews you on its
page one question at a time, and keeps a durable comment thread with you
and your friends. Then it transmutes it all into a plan: a map of steps
you can walk, where every step says how you will know it is done. When
something new arrives, it goes back over its questions, reopens the ones
that no longer hold, and says why. Eject the plan as Markdown or JSON.
Every version is a checkpoint you can rewind.

It is a personal tool, not a hosted service. The Sprite owner holds the
admin token and owns every Alembic on the Sprite. The demo is a peek into
the owner's Alembics: the public ones are listed on the index, each at
its own stage. Visitors may start their own on top of them. A new
Alembic is **private by default**: only its links open it.

- **One Alembic per goal.** Each has a short readable ID
  (`amber-otter-42`) and its own page at `/a/<id>`.
- **Keys, not accounts.** An owner link answers the interview and changes
  settings. A contributor link adds sources and notes, credited by a name
  the contributor types. A public Alembic needs no key to view.
- **The interview is on the page.** One question at a time: 2-3 options,
  the agent's pick, and one line on why. The owner clicks an option or
  writes a free answer. Each answer makes plan vN, then a checkpoint,
  then the next question, up to `ALEMBIC_MAX_QUESTIONS`. Then "plan ready".
- **Collective goals.** Contributors' sources (captured raw like the
  rest), notes and comments feed the next plan version.
- **Comments, with replies.** Comment on a source, a question or a step
  of the map; the agent replies in the thread as "Alembic". The owner
  gets a notification count and list.
- **The feedback loop.** A new source, comment, note or answer sends the
  agent back over its questions. It may reopen an answered question,
  reword one or add one, and the page shows what changed, why, and from
  which source or comment (stage `flux`).
- **A map you can walk.** The plan is a graph. Click a step: its check,
  its sources (with the raw captures), the answers behind it, and the
  steps before and after it. The owner ticks steps done.
- **Eject.** `plan.md` (steps in dependency order, each with its check
  and its source links) and `plan.json` (the graph).
- **Live.** The page updates without a refresh (Server-Sent Events).
- **Versions you can rewind.** See "Checkpoints and restore" below.

## How it works

```
idea + links (page form, or mail) ──> new Alembic <id> (private unless chosen public)
  ──> capture links raw (Firecrawl) ──> plan v0 (OpenRouter) ──> checkpoint "<id>-v0-intake"
  ──> question 1 on the page
answer on the page ──> plan vN ──> checkpoint "<id>-vN-<qid>" ──> next question
last answer        ──> "plan ready" (stage "map")
new source / comment / note / answer ──> one re-read (debounced)
  ──> replies on comments; maybe reopen / change / add a question (stage "flux")
  ──> if anything changed: plan vN+1 ──> checkpoint "<id>-vN+1-flux"
```

Stages: `sources` -> `interview` -> `flux` (a question was reopened by
something new; it ends when the owner answers it) -> `map` (plan ready).
`locked` is an owner action: the plan is final, and the Alembic takes no
answers, additions, comments, folds or done marks until it is unlocked.

### The plan graph

The model returns the plan as JSON (`prompts/plan.txt`): `text` (the plan
in Markdown), `nodes` `[{"id", "label", "done", "check", "sources",
"group", "answers"}]` and `edges` `[{"source", "target"}]` (target needs
source first). Nothing in it is trusted (`pocket_alembic/plangraph.py`):

- ids are made URL-safe and unique; a node with no id and no label is dropped;
- a node with no check is kept but flagged `check_missing`, its check says
  so, and it can never be marked done until it has one;
- a node's sources must be URLs this Alembic captured (`S2` refs map to
  them); any other link is dropped; `answers` must be real question ids;
- an edge to an unknown id, a self-loop or a duplicate is dropped, and an
  edge that would close a cycle is dropped (first come, first kept);
- the model's `done` is ignored: the owner marks steps done, and those
  marks carry over to later plan versions;
- a graph with no valid node fails the step (retried); on the last try
  the reply is kept as text with no map. Every repair is listed in
  `plan.repairs` in the JSON.

`/a/<id>.json` adds `plan.order` (dependency order) and `plan.traverse`
(per step: parents, children, sources with raw links, the answers that
shaped it), plus `plan.node_comments` and `plan.eject`.

### The feedback loop

- **Triggers.** A new source (after its raw capture), comment, note, or
  an answer (when other answers exist to re-read) is an event. Each event
  goes into the Alembic's inbox and queues ONE `reread` step.
- **Debounce.** The step waits `ALEMBIC_REREAD_DEBOUNCE` seconds (5)
  after the last event, so events that land together share one model
  call (`prompts/reread.txt`).
- **Caps.** At most `ALEMBIC_REREADS_PER_ALEMBIC_DAY` (20) re-reads per
  Alembic and `ALEMBIC_REREADS_PER_DAY` (150) in all, per UTC day. Over a
  cap the events wait for Fold. With `openai/gpt-4o-mini` a re-read is a
  few thousand tokens, a fraction of a cent.
- **The spend budget.** On top of that, EVERY model call (plan, question,
  re-read; after an answer, a restore or a Fold too) and every Sprite
  checkpoint passes one gate per UTC day:
  `ALEMBIC_MODEL_CALLS_PER_ALEMBIC_DAY` (40),
  `ALEMBIC_MODEL_CALLS_PER_DAY` (400, all Alembics),
  `ALEMBIC_CHECKPOINTS_PER_ALEMBIC_DAY` (40) and
  `ALEMBIC_CHECKPOINTS_PER_DAY` (300). The Sprite owner's Alembics and the
  seeds count too. Over a cap the step waits, first in line, and the page
  says "paused: today's budget is used"; it runs the next UTC day. It is
  never a failure and never a retry loop. The safety checkpoint before a
  whole-Sprite restore is never blocked.
- **Prompt size.** Placeholders are filled in one pass, so user text that
  says `{{details}}` stays literal. Each user field is cut for the prompt
  (1000 characters; the goal 2000; one source 3000) and a whole prompt is
  at most 40000 characters (the biggest parts are cut first).
- **What it may do.** Reply to each new comment (a comment the model
  skips still gets a factual reply: what changed, or that nothing did),
  and make at most 2 changes: `reopen` an answered question, `change` one
  (an answered one then reopens), or `add` one. A change with no reason,
  or naming a question that does not exist, is dropped. Each change
  appends to the question's `history`: `{"rev", "text_before",
  "answer_before", "why_changed", "by_source_url", "by", "op", "at"}`.
- **Fold rule.** A change folds at once: plan vN+1, then a checkpoint
  (so the map moves live). Events that change nothing wait as "N new
  contributions not in the plan yet" until the owner presses **Fold**
  (plan vN+1 + checkpoint) or the next answer writes a plan. Every plan
  step folds everything waiting.
- **Notifications.** Contributions by anyone but the owner, agent replies
  and question changes ring the owner's bell: an unread count and a list
  ("3 new: 1 comment, 1 agent reply, 1 question change"), cleared by
  "Mark all read".

### A private copy ("Try this one yourself")

`POST /a/<id>/copy` makes a NEW private Alembic. Anyone may copy a PUBLIC
Alembic (a visitor's copy counts against the same daily create caps as the
Start form); only the Sprite owner copies a private one. The copy is a NEW
private Alembic with the same goal, sources (the
captured raw files are copied, never fetched again), notes and answered
questions; no comments. `at=before-reopen` rolls each reopened question
back to its answer before the reopen. The copy gets new owner and
contributor links, shown once, and the plan is carried over when there
is one; else one plan step drafts it.

### Demo seeds

`seeds/demo-seeds.json` holds eight goals at different stages (sources
only, deep in an interview, in flux, with a map, locked). Load them as
public Alembics owned by the Sprite owner:

```
python3 scripts/load-seeds.py --env-file /home/sprite/alembic.env
```

It makes no model call (a seed with no plan keeps none), captures each
distinct source URL raw once through Firecrawl (`--no-fetch` for fake
pages), builds a version and an on-disk snapshot per answer, and takes
ONE Sprite checkpoint, `seeds-loaded`. Each Alembic is written to this
run's own hidden folder (`data/.seeding.<pid>`) and renamed into
`data/alembics/` in one step; if a live Alembic took its id meanwhile,
the seed gets the next free id and the rename is retried. The running
service adopts new folders on its next page load, `/index.json` read or
poll, and the loader never writes `global.json`. Running it again keeps what is there (same
`seed_id`, same Alembic, same readable id).

### URLs

| URL | What |
|---|---|
| `/` | index: start an Alembic, open one by ID, the public Alembics |
| `/index.json` | public Alembics only: `{"rev", "nodes", "links"}` |
| `/events` | live updates for the index (SSE) |
| `/open?id=<id>` | redirect to `/a/<id>` |
| `/a/<id>` | one Alembic; a private one answers 404 without a key |
| `/a/<id>?k=<key>` | sets the key cookie, then redirects to `/a/<id>` |
| `/a/<id>.json` | the Alembic, visibility-checked |
| `/a/<id>/events` | live updates for one Alembic (SSE) |
| `/a/<id>/sources/<file>` | a raw capture, served as sandboxed text |
| `/a/<id>/plan/v<N>.md` | a plan version as plain text |
| `/a/<id>/plan.md` | eject: steps in dependency order, checks, source links (download) |
| `/a/<id>/plan.json` | eject: the plan graph and its order (download) |
| `POST /new` | create from the page form |
| `POST /a/<id>/answer`, `settings`, `restore`, `contributor-key`, `retry`, `fold`, `read`, `node`, `interview` | owner |
| `POST /a/<id>/source`, `detail`, `comment` | owner or contributor |
| `POST /a/<id>/copy` | a new private copy: anyone, of a public Alembic (daily create caps apply); the Sprite owner, of any |
| `POST /login`, `/logout`, `/admin/poll`, `/admin/restore` | the Sprite owner |

### Keys and visibility

- Each key is `secrets.token_urlsafe(16)`, compared with
  `hmac.compare_digest`. The store keeps only an HMAC of each key, keyed
  with `ALEMBIC_ADMIN_TOKEN`, so a copy of the data dir cannot be used as
  a key. Changing the admin token retires every key.
- The owner sees the two links once: in the creation reply mail, and on
  the first page visit with the owner key. Until that visit the
  contributor key waits on disk sealed with the owner key. An owner can
  make a new contributor link at any time (the old one stops working);
  it is shown once.
- `?k=<key>` sets a cookie `pa_<id>`: HttpOnly, SameSite=Lax, Path `/a`
  (so it also reaches `/a/<id>.json` and `/a/<id>/events`), then
  redirects to the clean URL. Keys never appear in logs, the activity
  feed or any JSON.
- The admin token (log in on the index) acts as owner on every Alembic.
- A private Alembic is never on the index, in `/index.json` or in the
  activity feed, and its URLs answer the same 404 as a missing ID.
- Who answers: only the owner. Contributors add sources and notes;
  viewers only read.

### Creating an Alembic

- **On the page.** The index form takes an idea, optional links and a
  public/private choice (private is the default). Caps: per client IP per
  UTC day (`ALEMBIC_PAGE_GOALS_PER_IP_DAY`, default 3) and a daily total
  shared with mail (`ALEMBIC_GOALS_PER_DAY`, default 50). The IP is the
  RIGHTMOST `X-Forwarded-For` hop (the one the platform proxy appended;
  hops to its left come from the client and can be forged), else the
  peer address. When the platform sets its own client-IP header, name it
  in `ALEMBIC_CLIENT_IP_HEADER` (for example `Fly-Client-IP`): then that
  header is used, else the peer address, and `X-Forwarded-For` is
  ignored. If the platform's own proxies append more than one hop, set
  `ALEMBIC_TRUSTED_PROXY_HOPS` to their count: the hop just left of them
  is the client. A Sprite sets no client-IP header and sends three hops
  (client, then two platform proxies), so a Sprite runs with
  `ALEMBIC_TRUSTED_PROXY_HOPS=2`.
  Only a keyed digest of the IP is stored. A hidden honeypot field drops
  simple bots.
- **By mail.** AgentMail through its Sprites connector. A new mail from
  an allowed, authenticated sender creates a private Alembic. The ONE
  reply gives its ID, the owner link and the contributor link. No other
  mail goes out, except the polite over-the-cap reply (at most one per
  sender per day). A reply mail is not an answer: the interview is on
  the page.
- **Allowlist.** `ALEMBIC_ALLOWLIST`: `*` for anyone (the Hacksgiving
  setting), full addresses, or a domain written `@example.com` (that
  exact domain only).
- **Sender authentication.** The agent acts on a message only when
  AgentMail's `authentication_results` show DMARC pass, or a DKIM or SPF
  pass for a domain aligned with the From domain. Missing results are not
  a pass. Messages labelled `unauthenticated`, `spam` or `blocked` are
  dropped. A refused message gets no reply at all.
- **Spend caps.** Per sender (`ALEMBIC_GOALS_PER_SENDER_DAY`, default 3)
  and the shared daily total. The cap counts keep keyed digests, never an
  address. Contributors add at most `ALEMBIC_MAX_SOURCES` sources per
  Alembic. The OpenRouter key's own limit is the spend ceiling.
- **Kill switch.** `ALEMBIC_INTAKE=off` stops mail intake at once:
  ```
  sed -i 's/^ALEMBIC_INTAKE=.*/ALEMBIC_INTAKE=off/' ~/alembic.env && sprite-env services restart alembic
  ```

### Checkpoints and restore

A Sprite checkpoint covers the **whole** Sprite: every Alembic, and the
code. So:

- Each plan version still takes a Sprite checkpoint, with the comment
  `<id>-v<N>-<qid> #<nonce>`. The version list on the page shows its
  checkpoint id.
- Each version also writes the Alembic's own snapshot to
  `data/alembics/<id>/snapshots/v<N>/` (state + plan).
- **Restore on an Alembic's page rewinds that Alembic only**, from its
  own snapshot: the interview and the plan go back to version N, and the
  agent asks the next question again. Sources and notes are kept (they
  are inputs; the next plan reads them). Other Alembics are not touched.
  The state before the rewind is kept as `pre-restore.json`.
- **A whole-Sprite restore is for the Sprite owner only** (admin token,
  on the index). It rewinds every Alembic, and the code, to that moment,
  after a safety checkpoint.

### The live page

`/a/<id>/events` sends `event: update` with `{"rev", "kinds"}` whenever
that Alembic changes; `/events` sends `{"rev"}` when a public Alembic
changes. A keepalive comment goes out every 15 s. The browser re-fetches
the JSON and re-renders only the sections that changed, with
`textContent` only. If EventSource fails it polls every 5 s. A hidden tab
closes its stream, so an idle Sprite can pause. Streams are capped
(`ALEMBIC_MAX_STREAMS`, default 40, and `ALEMBIC_MAX_STREAMS_PER_IP`,
default 4, per client IP; over a cap: 503, and the page polls) and end
after 10 minutes (the browser reconnects). Request threads are daemons
with a 60 s socket timeout, at most `ALEMBIC_MAX_THREADS` (100) at once:
over that, a new connection gets 503 at once, never a wait. A request
body (a form, the webhook) must arrive within 15 s in all, else 408; the
webhook body is read only up to its Content-Length (at most 2 MB).

### The look

`static/style.css` is a plain, original fallback (warm paper, ink,
copper, hand-drawn-feeling borders). The page loads a design kit from
`static/kit/` or `pocket_alembic/static/kit/` when it is there (`pa.css`,
`pa-sketch.js`, `pa-graph.js`, `pa-plan.js`):
`window.PAGraph` draws the index graph and `window.PAPlan` the plan map;
without them, plain lists. No external fonts, no CDN, no build step.

### The engine (kept from v1)

- **Raw capture.** `sources/<n>-<slug>.html` is Firecrawl's `rawHtml`,
  byte for byte; `.md` is its markdown beside it. A failed capture is
  recorded as failed, never filled in.
- **Model.** OpenRouter through its connector. Prompts are plain files in
  `prompts/` (`plan.txt`, `question.txt`).
- **Connector strip.** An index load calls each connector live and
  shows `ok`, `failing` or `not configured`. It never shows `ok` without
  a live answer. The result is kept for 20 s, and loads that arrive
  while a check runs wait for it and share it, so a burst of loads makes
  one check per connector.
- **Resume.** Each step is saved before it runs; a restart resumes it. A
  step that fails three times waits and retries after five minutes (or on
  the owner's Retry). Model calls run outside the state lock, so pages
  never wait on the model.

## Run it locally (no Sprite, no keys)

Python 3.10+ and the standard library only. Nothing to install.

```
make test     # python3 -m unittest -v
make demo     # scripts/demo-local.sh: several Alembics against fakes
```

The demo starts a fake gateway (fake AgentMail, Firecrawl and
OpenRouter) and fake checkpoints that copy the data directory. It makes
two public Alembics and one private one by mail, answers questions, and
adds a contributor source and note, printing each owner and contributor
link. Open http://127.0.0.1:8765/ (Sprite owner token `demo`). Options:
`--pause` (Enter between steps, for filming), `--answers 0-3`,
`--fail openrouter` (shows a failing connector), `--port`, and
`--seeds`: load the eight demo seeds with fake captures, then run the
ripple (a private copy of the coffee cart; a friend comments that the
market bans generators; the agent reopens IQ-03 with its reason, replies,
and writes plan v1; the fake model is scripted for this one comment).

## Run it on a Sprite

1. Create the Sprite and clone this repo into it:
   ```
   sprite create pocket-alembic
   sprite exec -s pocket-alembic -- git clone https://github.com/azigler/pocket-alembic
   ```
2. In the Fly.io dashboard, open Sprites → Connectors and add three
   connectors: **AgentMail**, **Firecrawl** and **OpenRouter** (your own
   key; set a spend cap on the key at OpenRouter). On each connector,
   turn off "Allow all sprites" and grant access by name prefix
   `pocket-alembic`. Note each connection id.
3. Inside the Sprite, confirm what the gateway sees:
   `scripts/discover-gateway.sh`. Compare each `usage_snippet` with the
   path prefixes in `.env.example`.
4. Write an env file on the Sprite disk, outside the repo (for example
   `/home/sprite/alembic.env`), with the values from `.env.example`.
5. Create the service. It starts at boot, restarts on crash, and wakes on
   requests to the Sprite URL:
   ```
   sprite-env services create alembic --cmd python3 --args "-m,pocket_alembic" \
     --dir /home/sprite/pocket-alembic --http-port 8080 \
     --env "ALEMBIC_ENV_FILE=/home/sprite/alembic.env"
   ```
6. For a shareable page, make the URL public:
   `sprite config update --url-auth public pocket-alembic`. Private
   Alembics stay behind their keys; owner-wide actions stay behind
   `ALEMBIC_ADMIN_TOKEN`. `sprite info` shows the URL. Set
   `ALEMBIC_PUBLIC_URL` to it, so the reply mail carries full links.
7. Optional: in the AgentMail console, add a webhook for
   `message.received` that points at `https://<sprite-url>/webhook/agentmail`.
   Without `AGENTMAIL_WEBHOOK_SECRET` the webhook is a doorbell: the body is
   ignored, and the ring wakes the Sprite and starts a poll through the
   gateway. With the secret set, the Svix signature is verified and the
   payload is used. Either way the allowlist applies.

A Sprite pauses when idle, and a paused Sprite does not poll. Mail is read
when something wakes it: the webhook doorbell, a page load, or the next
poll after a wake.

First start after v1: the single v1 goal moves into one public Alembic
owned by the admin token. Answered questions stay answered; the open one
becomes the current question on the page. Mail already read stays read.
The v1 state is kept as `data/state.v1.json`, without the sender address.

## Security notes

- No provider key is on the Sprite. Each call goes to
  `https://api.sprites.dev/v1/gateway/<provider>/<connection_id>/<path>`
  with no Authorization header; the gateway attaches the key.
- The one local secret is `ALEMBIC_ADMIN_TOKEN`. A login sets an
  HttpOnly, SameSite=Strict cookie (an HMAC of the token). It also keys
  the stored digests of Alembic keys. Five wrong tokens in a row from one
  client IP lock that IP out of `/login` for 60 s (429), doubling with
  each further lockout (at most a day); a right token clears the count.
- Every POST checks the origin (the Origin header and Sec-Fetch-Site),
  then the key cookie, or the admin cookie for owner-wide actions. Form
  bodies are capped at 64 KB; IDs are checked against their format on
  every route.
- Pages send a strict Content-Security-Policy (scripts from this origin
  only, no inline script). User and model text is escaped in HTML and set
  with `textContent` in the browser.
- Raw captures are third-party HTML. They are served as `text/plain` with
  `Content-Security-Policy: sandbox`, so they never run.
- The goal text of a public Alembic is shown to anyone, by design. No
  page, JSON or log line shows a sender address or an IP.
- A checkpoint holds the whole writable disk, code included. Restoring a
  whole-Sprite checkpoint also restores the code that was there then.

### Secret scan

This repo is public. `scripts/secret-scan.sh` runs `gitleaks detect` over
the full history and a grep over tracked files for private paths, host
names, IPv4 addresses and non-example email addresses. Install it as the
pre-push hook in every clone, including the one on the Sprite:

```
scripts/install-hooks.sh     # .git/hooks/pre-push -> scripts/secret-scan.sh
scripts/secret-scan.sh       # run by hand
```

It needs `gitleaks` on the PATH and fails closed without it.

## Where each call comes from

| Call | Doc |
|---|---|
| Gateway URL shape, no auth header | https://docs.fly.io/sprites/concepts/connectors.md |
| `GET /v1/gateway/list` (discovery) | https://docs.fly.io/sprites/concepts/connectors.md |
| Checkpoint list / create over `/.sprite/api.sock` | https://docs.fly.io/sprites/concepts/checkpoints.md |
| Checkpoint JSON and NDJSON shapes | https://docs.fly.io/sprites/api/checkpoints/list-checkpoints.md, https://docs.fly.io/sprites/api/checkpoints/create-checkpoint.md |
| `sprite-env checkpoints restore <id>` | https://docs.fly.io/sprites/concepts/checkpoints.md |
| Service with `--http-port` | https://docs.fly.io/sprites/concepts/services.md |
| URL auth public / org-only | https://docs.fly.io/sprites/working-with-sprites.md, https://docs.fly.io/sprites/cli/commands.md |
| AgentMail list / get / send / get inbox | https://docs.agentmail.to/api-reference/inboxes/messages/list (and `/get`, `/send`), https://docs.agentmail.to/api-reference/inboxes/get |
| AgentMail webhook payload and Svix signature | https://docs.agentmail.to/events, https://docs.agentmail.to/webhook-verification, https://docs.svix.com/receiving/verifying-payloads/how-manual |
| Firecrawl scrape (`rawHtml`, `markdown`) and the forwarded paths | https://docs.firecrawl.dev/api-reference/endpoint/scrape, https://fly.io/sprites/ecosystem/ |
| OpenRouter chat completions, current key | https://openrouter.ai/docs/api/api-reference/chat/create-a-chat-completion, https://openrouter.ai/docs/api/api-reference/api-keys/get-current-api-key |
| Server-Sent Events | https://html.spec.whatwg.org/multipage/server-sent-events.html |

## Checked on the live Sprite, and what is still open

Checked on 2026-11-29 from inside the Sprite, through the gateway:

- **Provider keys and path prefixes.** `/v1/gateway/list` lists the
  connections as `agentmail`, `firecrawl` and `openrouter`. Each
  connection's `usage_snippet` gives the prefix after the connection id:
  AgentMail `/v0`, Firecrawl `/v2/...` (no prefix value), OpenRouter `/v1`
  (not `/api/v1`: `/v1/key` answered 200 and `/api/v1/key` answered 404).
- **AgentMail key scope.** An inbox-scoped key lists messages (200) but
  cannot read the inbox record (403, no `inbox_read`). So the connector
  check lists one message instead.
- **The OpenRouter model id** `openai/gpt-4o-mini` is in `/v1/models`.
- **Checkpoints.** The socket's `GET /v1/checkpoints` returns a bare list,
  newest first, led by a pseudo entry `{"id": "Current"}`; the client drops
  it. A create from a second process on the Sprite took 0.1 s and the
  running service kept its pid: the create did not stop it.

Still open, each behind one function or one env value:

- **Checkpoint from inside the service process itself.** Checked from a
  second process only. If a create ever stops the service mid-request, the
  agent resumes on restart: the pending step is saved first, and the
  checkpoint is matched by its comment (`<id>-v<N>-<qid> #<nonce>`), so it
  is never taken twice.
- **Inbound mail.** The agent polls the inbox every `ALEMBIC_POLL_SECONDS`
  and on each page load. A webhook is optional and needs a public URL.
- **Server-Sent Events through the Sprite proxy.** Tested locally only. If
  the proxy buffers the stream, the page falls back to its 5 s poll.

## Layout

```
pocket_alembic/  agent.py (Alembics, steps, JSON), server.py (routes, SSE),
                 page.py (HTML shells), keys.py, ids.py, bus.py (live
                 channel), migrate.py (v1 to v2), mail.py, capture.py,
                 model.py, checkpoint.py, gateway.py,
                 plangraph.py (validate, order, walk, eject the plan),
                 loop.py (check re-read replies), seeds.py (seed loader),
                 fakes.py (test/demo gateway), demo.py
prompts/         plan.txt, question.txt, reread.txt
seeds/           demo-seeds.json (public URLs, fictional people)
static/          style.css, pa.js (the live page); kit/ (the design kit)
tests/           python3 -m unittest -v
scripts/         secret-scan.sh, install-hooks.sh, demo-local.sh,
                 discover-gateway.sh, load-seeds.py
data/            runtime only, never committed: global.json,
                 alembics/<id>/{state.json,sources/,plans/,snapshots/}
```

## Built in a day

This was built in one day for Fly.io Hacksgiving 2026, with an AI coding
agent doing much of the typing and a human deciding the scope and checking
the result. The tests cover the flow against fakes; the "still open" list
above is what only a live Sprite can settle. Small on purpose: standard
library Python, plain JavaScript, three connectors.
