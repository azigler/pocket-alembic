"""Local demo: several Alembics against the fake gateway, no Sprite needed.

  python3 -m pocket_alembic.demo            # steps run 3 s apart
  python3 -m pocket_alembic.demo --pause    # press Enter between steps (filming)
  python3 -m pocket_alembic.demo --fail openrouter   # show a failing connector
  python3 -m pocket_alembic.demo --seeds    # the 8 demo seeds + the ripple run

Then open http://127.0.0.1:8765/ (Sprite owner token: demo). The terminal
prints each Alembic's owner and contributor links, so you can open them
as the owner, as a contributor, or (public ones) as a viewer. Watch the
pages update live while the steps run. Ctrl-C stops it.

Checkpoints are the fake backend: it copies the data dir, so a restore
really rewinds.
"""

import argparse
import functools
import json
import os
import shutil
import threading
import time

from .__main__ import build
from .config import Config
from .fakes import FakeGateway, FakeWorld, ripple_reply
from .seeds import CachedCapture, FakeCapture, load_seeds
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
    ap.add_argument("--delay", type=float, default=3.0)
    ap.add_argument(
        "--seeds",
        action="store_true",
        help="load the demo seeds (fake captures), then run the ripple",
    )
    ap.add_argument(
        "--answers",
        type=int,
        default=2,
        help="answers for the garden Alembic (0-3)",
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
    url = f"http://127.0.0.1:{args.port}"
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
            "ALEMBIC_PAGE_GOALS_PER_IP_DAY": "50",
        }
    )
    agent = build(cfg, page_url=url)
    _, httpd = serve(
        agent,
        cfg,
        host="127.0.0.1",
        port=args.port,
        poll=False,
        background=False,
    )
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    print(f"index: {url}/   (Sprite owner token: demo)")
    if args.seeds:
        seeds_file = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "seeds",
            "demo-seeds.json",
        )
        with open(seeds_file) as f:
            loaded = load_seeds(
                json.load(f)["seeds"], data, CachedCapture(FakeCapture())
            )
        agent.adopt_new()

    def step(label):
        if args.pause:
            input(f"\n[Enter] {label} ")
        else:
            time.sleep(args.delay)
            print(f"\n-> {label}")

    def show(aid, ok, ck, vis):
        print(f"   {aid} ({vis})")
        print(f"   owner:       {agent.link(aid, ok)}")
        print(f"   contributor: {agent.link(aid, ck)}")

    print("\n-> a public Alembic, started on the page")
    garden, gok, gck = agent.create(
        "Plan a small community garden on an empty lot.",
        ["https://example.com/garden-guide", "https://example.org/soil-test"],
        visibility="public",
    )
    show(garden, gok, gck, "public")

    print("\n-> a second public Alembic, one source")
    trip, tok, tck = agent.create(
        "A two-day bike trip along the coast, camping one night.",
        ["https://example.net/coast-route"],
        visibility="public",
    )
    show(trip, tok, tck, "public")

    step("a goal arrives by mail (private; the one reply carries its links)")
    world.deliver(
        OWNER,
        "Goal: a personal agent for Hacksgiving",
        "Help me plan a small personal agent on a Fly Sprite.\n"
        "Read https://example.com/hacksgiving and https://example.com/sprites-checkpoints first.",
    )
    agent.poll()
    m = world.last_sent()
    print(f"   agent mailed: {m['subject']}")
    for line in m["text"].splitlines():
        if "/a/" in line:
            print(f"   {line}")

    picks = ["B", "A", "A"]
    for i in range(min(args.answers, 3)):
        step(f"the owner answers garden Q{i + 1} on the page: {picks[i]}")
        cur = agent.alembic_json(garden, "owner")["interview"]["current"]
        if cur:
            agent.answer(garden, cur["qid"], letter=picks[i])

    step("a contributor adds a source and a note to the garden")
    agent.add_source(garden, "https://example.net/compost-basics", by="Sam")
    agent.add_detail(garden, "The lot gets full sun until 3 pm.", by="Kim")

    if args.seeds:
        src = loaded["coffee-cart-launch"][0]
        step("the owner makes a private copy of the coffee cart (before the reopen)")
        nid, nok, nck = agent.copy_private(src, "before-reopen")
        show(nid, nok, nck, "private copy")
        step("a friend comments: the market bans generators")
        world.reread_replies.append(ripple_reply("c1"))
        agent.add_comment(nid, "source:5", "the market bans generators", "Sam", role="contributor")
        print("   IQ-03 reopened; the Alembic replied; plan v1 written")

    print("\nDone. Open the links above; the pages update live.")
    print(
        "Log in on the index with 'demo' to act as owner everywhere. Ctrl-C to stop."
    )
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        agent.bus.close()
        httpd.shutdown()
        gw.stop()


if __name__ == "__main__":
    main()
