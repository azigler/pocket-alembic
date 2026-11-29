"""Shared test setup: a fake gateway, a temp data dir, fake checkpoints."""

import os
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
ADMIN = "test-admin-token"
LINK_RE = re.compile(r"/a/([a-z0-9-]+)\?k=([A-Za-z0-9_-]+)")


def make_cfg(base, data_dir, **over):
    env = {
        "ALEMBIC_DATA_DIR": data_dir,
        "ALEMBIC_ALLOWLIST": ALLOWED,
        "AGENTMAIL_INBOX_ID": "inbox-demo",
        "SPRITES_GATEWAY_BASE": base,
        "AGENTMAIL_CONNECTION_ID": "conn_mail",
        "FIRECRAWL_CONNECTION_ID": "conn_crawl",
        "OPENROUTER_CONNECTION_ID": "conn_model",
        "ALEMBIC_ADMIN_TOKEN": ADMIN,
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
        self.prepare_data(self.cfg.data_dir)
        self.agent = build(self.cfg, page_url="https://alembic.example.com/")

    def prepare_data(self, data_dir):
        """Hook: write files into the data dir before the agent starts."""

    def tearDown(self):
        self.gw.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # helpers
    def send_goal(
        self,
        sender=ALLOWED,
        text="Plan my demo. See https://example.com/a and https://example.org/b.",
        subject="Goal: a demo agent",
        **kw,
    ):
        self.world.deliver(sender, subject, text, **kw)
        return self.agent.poll()

    def mail_links(self, msg=None):
        """(aid, owner key, contributor key) from a creation reply."""
        msg = msg or self.world.last_sent()
        found = LINK_RE.findall(msg["text"])
        self.assertEqual(len(found), 2, msg["text"])
        self.assertEqual(found[0][0], found[1][0])
        return found[0][0], found[0][1], found[1][1]

    def create(
        self, idea="Plan a small garden.", links=None, visibility="private"
    ):
        links = (
            ["https://example.com/a", "https://example.org/b"]
            if links is None
            else links
        )
        return self.agent.create(idea, links, visibility=visibility, via="page")

    def answer(self, aid, letter=None, text=None, by="owner"):
        cur = self.agent.alembic_json(aid, "owner")["interview"]["current"]
        self.assertIsNotNone(cur, "no open question")
        self.agent.answer(aid, cur["qid"], letter=letter, text=text, by=by)
        return cur

    def a(self, aid):
        return self.agent.alembics[aid]

    def version_names(self, aid):
        return [v["name"] for v in self.a(aid)["versions"]]

    def all_data_text(self):
        out = []
        for root, _, files in os.walk(self.cfg.data_dir):
            for f in files:
                with open(os.path.join(root, f), "rb") as fh:
                    out.append(fh.read().decode("utf-8", "replace"))
        return "\n".join(out)
