"""Run the agent: python3 -m pocket_alembic"""

import os
import sys

from . import checkpoint
from .agent import Agent
from .capture import Capture
from .config import Config, load_env_file
from .gateway import Connector
from .mail import Mail
from .model import Model
from .server import serve


def build(cfg, page_url=""):
    mail = Mail(
        Connector(
            cfg.gateway_base,
            cfg.agentmail_provider,
            cfg.agentmail_conn,
            cfg.agentmail_prefix,
        ),
        cfg.agentmail_inbox_id,
        cfg.allowlist,
    )
    cap = Capture(
        Connector(
            cfg.gateway_base,
            cfg.firecrawl_provider,
            cfg.firecrawl_conn,
            cfg.firecrawl_prefix,
        )
    )
    model = Model(
        Connector(
            cfg.gateway_base,
            cfg.openrouter_provider,
            cfg.openrouter_conn,
            cfg.openrouter_prefix,
        ),
        cfg.openrouter_model,
        cfg.max_tokens,
        cfg.openrouter_fallbacks,
    )
    cps = checkpoint.make(cfg)
    agent = Agent(cfg, mail, cap, model, cps, page_url=page_url)
    if isinstance(cps, checkpoint.FakeCheckpoints):
        cps.on_restore = agent.reload
    return agent


def main():
    env = dict(os.environ)
    if env.get("ALEMBIC_ENV_FILE"):
        load_env_file(env["ALEMBIC_ENV_FILE"], env)
    cfg = Config.from_env(env)
    if not cfg.allowlist:
        print(
            "ALEMBIC_ALLOWLIST is empty: the agent would refuse every message. Set it.",
            file=sys.stderr,
        )
    agent = build(cfg, env.get("ALEMBIC_PUBLIC_URL", ""))
    _, httpd = serve(agent, cfg)
    print(f"pocket-alembic listening on :{httpd.server_address[1]}", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
