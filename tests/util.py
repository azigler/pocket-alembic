"""Shared test setup: a fake gateway, a temp data dir, fake checkpoints."""

import re
import shutil
import tempfile
import unittest
from typing import ClassVar

from pocket_alembic.__main__ import build
from pocket_alembic.config import Config
from pocket_alembic.fakes import FakeGateway, FakeWorld

ALLOWED = "owner@example.com"
OUTSIDER = "stranger@example.org"


def make_cfg(base, data_dir, **over):
    env = {
        "ALEMBIC_DATA_DIR": data_dir,
        "ALEMBIC_ALLOWLIST": ALLOWED,
        "AGENTMAIL_INBOX_ID": "inbox-demo",
        "SPRITES_GATEWAY_BASE": base,
        "AGENTMAIL_CONNECTION_ID": "conn_mail",
        "FIRECRAWL_CONNECTION_ID": "conn_crawl",
        "OPENROUTER_CONNECTION_ID": "conn_model",
        "ALEMBIC_ADMIN_TOKEN": "test-admin-token",
        "ALEMBIC_CHECKPOINTS": "fake",
        "ALEMBIC_POLL_SECONDS": "0",
    }
    env.update(over)
    return Config.from_env(env)


class AgentCase(unittest.TestCase):
    env_over: ClassVar[dict] = {}

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="alembic-test-")
        self.world = FakeWorld()
        self.gw = FakeGateway(self.world).start()
        self.cfg = make_cfg(self.gw.base, self.tmp + "/data", **self.env_over)
        self.agent = build(self.cfg, page_url="https://alembic.example.com/")

    def tearDown(self):
        self.gw.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # helpers
    def send_goal(
        self,
        sender=ALLOWED,
        text="Plan my demo. See https://example.com/a and https://example.org/b.",
        **kw,
    ):
        self.world.deliver(sender, "Goal: a demo agent", text, **kw)
        return self.agent.poll()

    def answer(self, text):
        q = [s for s in self.world.sent if re.search(r"\bQ\d", s["subject"])][-1]
        self.world.deliver(
            ALLOWED, "Re: " + q["subject"], text, in_reply_to=q["message_id"]
        )
        return self.agent.poll()

    def version_names(self):
        return [v["name"] for v in self.agent.state["versions"]]
