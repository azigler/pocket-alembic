"""Configuration: every value comes from the environment.

Nothing private lives in the repo. On the Sprite, set these with the
service's --env flag (see README). .env.example lists them with
placeholders.
"""

import os
import re
from dataclasses import dataclass, field


def _list(value):
    # Commas, semicolons or spaces: the Sprite service --env flag already
    # uses commas between variables, so use ";" there between addresses.
    return [
        v.strip().lower()
        for v in re.split(r"[,;\s]+", value or "")
        if v.strip()
    ]


def load_env_file(path, env):
    """Read KEY=VALUE lines from a file on the Sprite disk (never the repo)."""
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            env.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    return env


def _int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


@dataclass
class Config:
    # Where state, captures and plans live (the Sprite disk).
    data_dir: str = "data"
    port: int = 8080

    # Mail: the allowlist is the ONLY set of addresses the agent reads
    # from or writes to.
    allowlist: list = field(default_factory=list)
    agentmail_inbox_id: str = ""
    agentmail_webhook_secret: str = ""  # optional; see README "Intake"

    # Sprites gateway. Each connector is a provider key + a connection id.
    gateway_base: str = "https://api.sprites.dev/v1/gateway"
    # Provider keys in the gateway path. "openrouter" is shown in the
    # connectors doc; "agentmail" and "firecrawl" are UNVERIFIED guesses
    # from the catalog names until scripts/discover-gateway.sh confirms.
    agentmail_provider: str = "agentmail"
    firecrawl_provider: str = "firecrawl"
    openrouter_provider: str = "openrouter"
    agentmail_conn: str = ""
    firecrawl_conn: str = ""
    openrouter_conn: str = ""
    # Provider path prefixes after the connection id. Verified on the live
    # Sprite against each connector's usage_snippet (see README).
    agentmail_prefix: str = "/v0"
    openrouter_prefix: str = "/v1"
    firecrawl_prefix: str = ""

    # Model.
    openrouter_model: str = "openai/gpt-4o-mini"
    # Tried in order when the first model's provider errors (OpenRouter
    # "models" fallback routing). Empty = no fallback.
    openrouter_fallbacks: list = field(default_factory=list)
    max_tokens: int = 1200

    # Interview.
    max_questions: int = 3
    max_links: int = 5

    # The Sprite owner's token: acts as owner on every Alembic, and keys
    # the stored key digests (changing it retires every Alembic key).
    admin_token: str = ""

    # Checkpoints: "sprite" (the in-Sprite management socket) or "fake".
    checkpoint_backend: str = "sprite"
    sprite_socket: str = "/.sprite/api.sock"

    # Intake polling, in seconds (0 = off).
    poll_seconds: int = 30

    # Spend caps on new Alembics, per UTC day. The total is shared by mail
    # and the page form. Over a cap, a sender gets one polite reply a day.
    goals_per_sender_day: int = 3
    goals_per_day: int = 50
    # Percent of each daily model and checkpoint total kept for the Sprite
    # owner's own Alembics (visitor-made ones stop at the total minus it).
    owner_reserve_pct: int = 20
    # New Alembics from the page form, per client IP per UTC day (the IP
    # as client_ip_header below says).
    page_goals_per_ip_day: int = 3
    # Where the client IP comes from: "" = the rightmost X-Forwarded-For
    # hop (the one the platform proxy appended), else the peer address. A
    # header name (e.g. Fly-Client-IP) = that header, else the peer.
    client_ip_header: str = ""
    # How many X-Forwarded-For hops the platform's own proxies append after
    # the client (0 = the rightmost hop is the client). A Sprite needs 2.
    trusted_proxy_hops: int = 0

    # Per-Alembic limits on what contributors may add.
    max_sources: int = 12
    max_details: int = 50

    # Open Server-Sent Event streams at once (each holds one thread).
    max_streams: int = 40
    # ... and per client IP, so one client cannot take them all.
    max_streams_per_ip: int = 4
    # Request threads at once; over it a new connection gets 503 at once.
    max_threads: int = 100

    # The feedback loop. A new source, comment, note or answer queues ONE
    # re-read (a model call) per Alembic; events that arrive within the
    # debounce window share it. Daily caps bound the spend.
    reread_debounce: int = 5
    rereads_per_day: int = 150
    rereads_per_alembic_day: int = 20
    max_comments: int = 200

    # The spend budget, per UTC day: every model call and every Sprite
    # checkpoint passes ONE gate, per Alembic and in all (the Sprite
    # owner's and the seeds included). Over a cap, the step waits for the
    # next day; the page says "paused: today's budget is used".
    model_calls_per_alembic_day: int = 40
    model_calls_per_day: int = 400
    checkpoints_per_alembic_day: int = 40
    checkpoints_per_day: int = 300

    # Kill switch: ALEMBIC_INTAKE=off stops reading mail at once (no new
    # Alembics by mail, no replies). Anything else means on.
    intake_on: bool = True

    @classmethod
    def from_env(cls, env=None):
        e = os.environ if env is None else env
        return cls(
            data_dir=e.get("ALEMBIC_DATA_DIR", "data"),
            port=_int(e.get("PORT"), 8080),
            allowlist=_list(e.get("ALEMBIC_ALLOWLIST")),
            agentmail_inbox_id=e.get("AGENTMAIL_INBOX_ID", ""),
            agentmail_webhook_secret=e.get("AGENTMAIL_WEBHOOK_SECRET", ""),
            gateway_base=e.get(
                "SPRITES_GATEWAY_BASE", "https://api.sprites.dev/v1/gateway"
            ).rstrip("/"),
            agentmail_provider=e.get("AGENTMAIL_PROVIDER", "agentmail"),
            firecrawl_provider=e.get("FIRECRAWL_PROVIDER", "firecrawl"),
            openrouter_provider=e.get("OPENROUTER_PROVIDER", "openrouter"),
            agentmail_conn=e.get("AGENTMAIL_CONNECTION_ID", ""),
            firecrawl_conn=e.get("FIRECRAWL_CONNECTION_ID", ""),
            openrouter_conn=e.get("OPENROUTER_CONNECTION_ID", ""),
            agentmail_prefix=e.get("AGENTMAIL_PATH_PREFIX", "/v0"),
            openrouter_prefix=e.get("OPENROUTER_PATH_PREFIX", "/v1"),
            firecrawl_prefix=e.get("FIRECRAWL_PATH_PREFIX", ""),
            openrouter_model=e.get("OPENROUTER_MODEL", "openai/gpt-4o-mini"),
            openrouter_fallbacks=_list(
                e.get("OPENROUTER_FALLBACK_MODELS", "openai/gpt-4.1-mini")
            ),
            max_tokens=_int(e.get("OPENROUTER_MAX_TOKENS"), 1200),
            max_questions=_int(e.get("ALEMBIC_MAX_QUESTIONS"), 3),
            max_links=_int(e.get("ALEMBIC_MAX_LINKS"), 5),
            admin_token=e.get("ALEMBIC_ADMIN_TOKEN", ""),
            checkpoint_backend=e.get("ALEMBIC_CHECKPOINTS", "sprite"),
            sprite_socket=e.get("SPRITE_API_SOCKET", "/.sprite/api.sock"),
            poll_seconds=_int(e.get("ALEMBIC_POLL_SECONDS"), 30),
            goals_per_sender_day=_int(e.get("ALEMBIC_GOALS_PER_SENDER_DAY"), 3),
            goals_per_day=_int(e.get("ALEMBIC_GOALS_PER_DAY"), 50),
            owner_reserve_pct=_int(e.get("ALEMBIC_OWNER_RESERVE_PCT"), 20),
            page_goals_per_ip_day=_int(
                e.get("ALEMBIC_PAGE_GOALS_PER_IP_DAY"), 3
            ),
            max_sources=_int(e.get("ALEMBIC_MAX_SOURCES"), 12),
            max_details=_int(e.get("ALEMBIC_MAX_DETAILS"), 50),
            max_streams=_int(e.get("ALEMBIC_MAX_STREAMS"), 40),
            max_streams_per_ip=_int(e.get("ALEMBIC_MAX_STREAMS_PER_IP"), 4),
            max_threads=_int(e.get("ALEMBIC_MAX_THREADS"), 100),
            reread_debounce=_int(e.get("ALEMBIC_REREAD_DEBOUNCE"), 5),
            rereads_per_day=_int(e.get("ALEMBIC_REREADS_PER_DAY"), 150),
            rereads_per_alembic_day=_int(
                e.get("ALEMBIC_REREADS_PER_ALEMBIC_DAY"), 20
            ),
            max_comments=_int(e.get("ALEMBIC_MAX_COMMENTS"), 200),
            client_ip_header=e.get("ALEMBIC_CLIENT_IP_HEADER", "").strip(),
            trusted_proxy_hops=_int(e.get("ALEMBIC_TRUSTED_PROXY_HOPS"), 0),
            model_calls_per_alembic_day=_int(
                e.get("ALEMBIC_MODEL_CALLS_PER_ALEMBIC_DAY"), 40
            ),
            model_calls_per_day=_int(e.get("ALEMBIC_MODEL_CALLS_PER_DAY"), 400),
            checkpoints_per_alembic_day=_int(
                e.get("ALEMBIC_CHECKPOINTS_PER_ALEMBIC_DAY"), 40
            ),
            checkpoints_per_day=_int(e.get("ALEMBIC_CHECKPOINTS_PER_DAY"), 300),
            intake_on=e.get("ALEMBIC_INTAKE", "on").strip().lower() != "off",
        )
