# pocket-alembic

A personal agent on a Fly Sprite: goal in, sourced plan out, versioned by
Sprite checkpoint. Built for Fly.io Hacksgiving 2026.

## What it is

You email the agent a goal with a few links. It captures each link raw,
then interviews you by email, one question at a time. Each question has
2-3 options, the agent's own pick, and one line on why. Your reply is the
answer. After every answer the agent rewrites the plan and takes a Sprite
checkpoint, so each version of the plan is a real, restorable snapshot of
the machine.

It is built on Sprites connectors: zero keys on the box, a live connector
check on the page, and approve / edit / decline before anything goes out.
Two things set it apart:

- **Plan versions by checkpoint.** Version `v<N>-<question id>` is a Sprite
  checkpoint. The page lists them, shows what changed since the last one,
  and can restore any of them (behind approval). A restore rewinds the
  whole Sprite, and the agent re-asks from that point.
- **A shareable URL.** The Sprite's own HTTPS URL serves one plain page:
  the goal, the raw sources, each question and answer, the plan, the diff,
  the versions, and a live connector strip.

## How it works

```
goal mail ──> capture links raw (Firecrawl) ──> plan v0 ──> checkpoint "v0-intake"
          ──> Q1 by mail
reply     ──> plan vN (OpenRouter) ──> checkpoint "vN-<qid>" ──> next question
last      ──> final plan mail drafted ──> waits on the page for Approve
```

- **Intake.** AgentMail through its Sprites connector. `ALEMBIC_ALLOWLIST`
  says who may mail it: `*` for anyone (the Hacksgiving setting), full
  addresses, or a domain written `@example.com` (that exact domain only).
  Only the goal's own sender can answer its questions, and the agent mails
  only the sender.
- **Sender authentication.** The agent acts on a message only when
  AgentMail's `authentication_results` show DMARC pass, or a DKIM or SPF
  pass for a domain aligned with the From domain. Missing results are not
  a pass. So a forged From cannot make the agent mail a third party.
  Messages labelled `unauthenticated`, `spam` or `blocked` are dropped. A
  refused message gets no reply at all.
- **Spend caps.** New goals are capped per sender and in total per UTC day
  (`ALEMBIC_GOALS_PER_SENDER_DAY`, default 3; `ALEMBIC_GOALS_PER_DAY`,
  default 50). Over a cap, the sender gets one polite reply per day, and
  the page counts it. The cap counts keep a keyed digest of the sender, not
  the address. The OpenRouter key's own limit is the spend ceiling.
- **Kill switch.** `ALEMBIC_INTAKE=off` stops intake at once: no mail is
  read, nothing is answered, and the page says so. On a Sprite, set it in
  the env file and restart the service:
  `sed -i 's/^ALEMBIC_INTAKE=.*/ALEMBIC_INTAKE=off/' ~/alembic.env && sprite-env services restart alembic`.
- **One goal at a time.** A second goal is queued, and its sender gets one
  short "you're in line" reply. It starts when the open goal closes.
- **Raw capture.** `sources/<n>-<slug>.html` is Firecrawl's `rawHtml`, byte
  for byte; `.md` is Firecrawl's markdown conversion beside it;
  `sources.json` records url, fetched_at (UTC), bytes and status. A failed
  capture is recorded as failed, never filled in.
- **Model.** OpenRouter through its connector. Prompts are plain files in
  `prompts/`.
- **Approve before send.** Interview questions are the only mail sent
  without a click. The final plan mail shows on the page with Approve /
  Save edit / Decline. A restore also waits for Approve, and takes a
  safety checkpoint first.
- **Connector strip.** On every page load the page calls each connector
  (AgentMail: read the inbox record; Firecrawl: credit usage; OpenRouter:
  the key record, which also shows the remaining spend cap; checkpoints:
  list). It shows `ok`, `failing` or `not configured`. It never shows `ok`
  without a live answer.

## Run it locally (no Sprite, no keys)

Python 3.10+ and the standard library only. Nothing to install.

```
make test     # python3 -m unittest -v
make demo     # scripts/demo-local.sh: the whole flow against fakes
```

The demo starts a fake gateway (fake AgentMail, Firecrawl and OpenRouter)
and fake checkpoints that copy the data directory, so Restore really
rewinds the page. Open http://127.0.0.1:8765/ and log in with the token
`demo`. Options: `--pause` (Enter between steps, for filming),
`--answers 0-3`, `--fail openrouter` (shows a failing connector).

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
   path prefixes in `.env.example` (see "Unverified" below).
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
   `sprite config update --url-auth public pocket-alembic`. The page's POST
   actions stay behind `ALEMBIC_ADMIN_TOKEN`. `sprite info` shows the URL.
7. Optional: in the AgentMail console, add a webhook for
   `message.received` that points at `https://<sprite-url>/webhook/agentmail`.
   Without `AGENTMAIL_WEBHOOK_SECRET` the webhook is a doorbell: the body is
   ignored, and the ring wakes the Sprite and starts a poll through the
   gateway. With the secret set, the Svix signature is verified and the
   payload is used. Either way the allowlist applies.

A Sprite pauses when idle, and a paused Sprite does not poll. Mail is read
when something wakes it: the webhook doorbell, a page load, or the next
poll after a wake.

## Security notes

- No provider key is on the Sprite. Each call goes to
  `https://api.sprites.dev/v1/gateway/<provider>/<connection_id>/<path>`
  with no Authorization header; the gateway attaches the key.
- The one local secret is `ALEMBIC_ADMIN_TOKEN`, a page-only token. A
  login sets an HttpOnly, SameSite=Strict cookie (an HMAC of the token).
  Cross-origin POSTs are refused.
- Raw captures are third-party HTML. The page serves them as `text/plain`
  with `Content-Security-Policy: sandbox`, so they never run.
- The public page shows the goal, the questions and the answers. It does
  not show the sender's address. If the goal is private, keep the URL in
  the default org-only mode.
- A checkpoint holds the whole writable disk, code included. Restoring an
  old checkpoint also restores the code that was there then.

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
  checkpoint is matched by its comment (`v<N>-<qid> #<nonce>`), so it is
  never taken twice.
- **Inbound mail.** The agent polls the inbox every `ALEMBIC_POLL_SECONDS`
  and on each page load. A webhook is optional and needs a public URL.

## Layout

```
pocket_alembic/  agent.py (steps), mail.py, capture.py, model.py,
                 checkpoint.py, gateway.py, page.py, server.py,
                 fakes.py (test/demo gateway), demo.py
prompts/         plan.txt, question.txt, final.txt
static/          style.css (the page has no JavaScript)
tests/           python3 -m unittest -v
scripts/         secret-scan.sh, install-hooks.sh, demo-local.sh,
                 discover-gateway.sh
```

## Built in a day

This was built in one day for Fly.io Hacksgiving 2026, with an AI coding
agent doing much of the typing and a human deciding the scope and checking
the result. The tests cover the flow against fakes; the "Unverified" list
above is what only a live Sprite can settle. Small on purpose: standard
library Python, one page, three connectors.
