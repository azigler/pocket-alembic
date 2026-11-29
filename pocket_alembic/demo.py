"""Local demo: the whole flow against the fake gateway, no Sprite needed.

  python3 -m pocket_alembic.demo            # steps run 4 s apart
  python3 -m pocket_alembic.demo --pause    # press Enter between steps (filming)
  python3 -m pocket_alembic.demo --fail openrouter   # show a failing connector

Then open http://127.0.0.1:8765/ (admin token: demo). Ctrl-C stops it.
Checkpoints are the fake backend: it copies the data dir, so "Restore"
really rewinds the page.
"""

import argparse
import functools
import os
import shutil
import threading
import time

from .__main__ import build
from .config import Config
from .fakes import FakeGateway, FakeWorld
from .server import serve

OWNER = "owner@example.com"
print = functools.partial(print, flush=True)


def main():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument(
        "--port", type=int, default=int(os.environ.get("PORT", "8765"))
    )
    ap.add_argument(
        "--pause", action="store_true", help="wait for Enter between steps"
    )
    ap.add_argument("--delay", type=float, default=4.0)
    ap.add_argument(
        "--answers",
        type=int,
        default=2,
        help="how many questions to answer (0-3)",
    )
    ap.add_argument(
        "--fail",
        action="append",
        default=[],
        help="provider to fail: agentmail, firecrawl, openrouter",
    )
    args = ap.parse_args()

    data = os.path.abspath(os.path.join("data", "demo"))
    for d in (data, data + ".checkpoints"):
        shutil.rmtree(d, ignore_errors=True)

    world = FakeWorld()
    world.fail.update(args.fail)
    gw = FakeGateway(world).start()
    url = f"http://127.0.0.1:{args.port}/"
    cfg = Config.from_env(
        {
            "ALEMBIC_DATA_DIR": data,
            "ALEMBIC_ALLOWLIST": OWNER,
            "AGENTMAIL_INBOX_ID": world.inbox_id,
            "SPRITES_GATEWAY_BASE": gw.base,
            "AGENTMAIL_CONNECTION_ID": "conn_demo_mail",
            "FIRECRAWL_CONNECTION_ID": "conn_demo_crawl",
            "OPENROUTER_CONNECTION_ID": "conn_demo_model",
            "ALEMBIC_ADMIN_TOKEN": "demo",
            "ALEMBIC_CHECKPOINTS": "fake",
            "ALEMBIC_POLL_SECONDS": "0",
        }
    )
    agent = build(cfg, page_url=url)
    _, httpd = serve(agent, cfg, host="127.0.0.1", port=args.port, poll=False)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    print(f"page: {url}   (admin token: demo)")

    def step(label):
        if args.pause:
            input(f"\n[Enter] {label} ")
        else:
            time.sleep(args.delay)
            print(f"\n-> {label}")

    shown = [0]

    def show_last_mail():
        for m in world.sent[shown[0] :]:
            print(f"   agent mailed: {m['subject']}")
        if len(world.sent) == shown[0]:
            print("   no mail sent: the final plan waits for Approve on the page")
        shown[0] = len(world.sent)

    step("a goal arrives by mail (2 links)")
    world.deliver(
        OWNER,
        "Goal: a personal agent for Hacksgiving",
        "Help me plan a small personal agent on a Fly Sprite.\n"
        "Read https://fly.io/hacksgiving and https://docs.fly.io/sprites/concepts/checkpoints.md first.",
    )
    agent.poll()
    show_last_mail()

    picks = ["B", "Only me for now, maybe share the page later.", "A"]
    for i in range(min(args.answers, 3)):
        step(f"reply to Q{i + 1}: {picks[i]!r}")
        q = world.last_sent()
        world.deliver(
            OWNER, "Re: " + q["subject"], picks[i], in_reply_to=q["message_id"]
        )
        agent.poll()
        show_last_mail()

    print(
        "\nDone. On the page: the versions table has a Restore button per checkpoint"
    )
    print("(log in with 'demo'; a restore waits for Approve). Ctrl-C to stop.")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        httpd.shutdown()
        gw.stop()


if __name__ == "__main__":
    main()
