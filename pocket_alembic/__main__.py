"""Run the agent: python3 -m pocket_alembic"""

import os
import sys

from . import checkpoint
from .agent import Agent
from .capture import Capture
from .config import Config
from .gateway import Connector
from .mail import Mail
from .model import Model
from .server import serve


def build(cfg, page_url=""):
    mail = Mail(
        Connector(
            cfg.gateway_base,
            "agentmail",
            cfg.agentmail_conn,
            cfg.agentmail_prefix,
        ),
        cfg.agentmail_inbox_id,
        cfg.allowlist,
    )
    cap = Capture(
        Connector(
            cfg.gateway_base,
            "firecrawl",
            cfg.firecrawl_conn,
            cfg.firecrawl_prefix,
        )
    )
    model = Model(
        Connector(
            cfg.gateway_base,
            "openrouter",
            cfg.openrouter_conn,
            cfg.openrouter_prefix,
        ),
        cfg.openrouter_model,
        cfg.max_tokens,
    )
    cps = checkpoint.make(cfg)
    agent = Agent(cfg, mail, cap, model, cps, page_url=page_url)
    if isinstance(cps, checkpoint.FakeCheckpoints):
        cps.on_restore = agent.reload
    return agent


def main():
    cfg = Config.from_env()
    if not cfg.allowlist:
        print(
            "ALEMBIC_ALLOWLIST is empty: the agent would refuse every message. Set it.",
            file=sys.stderr,
        )
    agent = build(cfg, os.environ.get("ALEMBIC_PUBLIC_URL", ""))
    _, httpd = serve(agent, cfg)
    print(f"pocket-alembic listening on :{httpd.server_address[1]}", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
