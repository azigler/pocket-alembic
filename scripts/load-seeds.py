#!/usr/bin/env python3
"""Load the demo seeds into real Alembics owned by the Sprite owner.

  python3 scripts/load-seeds.py --env-file /home/sprite/alembic.env
  python3 scripts/load-seeds.py --no-fetch --data-dir /tmp/pa-data   # local, fakes

It makes no model call. It captures each source raw through the Firecrawl
connector (one scrape per distinct URL), or a fake page with --no-fetch.
Safe while the service runs: each Alembic is written to a hidden folder
and renamed into place in one step; the service picks new folders up on
its next page load or poll, and global.json is never touched. Running it
again loads only seeds not loaded yet. At the end it takes ONE Sprite
checkpoint, "seeds-loaded", unless --no-checkpoint or nothing was new.
"""

import argparse
import json
import os
import secrets
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from pocket_alembic import checkpoint  # noqa: E402
from pocket_alembic.capture import Capture  # noqa: E402
from pocket_alembic.config import Config, load_env_file  # noqa: E402
from pocket_alembic.gateway import Connector  # noqa: E402
from pocket_alembic.seeds import (  # noqa: E402
    CHECKPOINT_NAME,
    CachedCapture,
    FakeCapture,
    PacedCapture,
    load_seeds,
)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument(
        "--env-file", help="the service's env file (default: $ALEMBIC_ENV_FILE)"
    )
    ap.add_argument(
        "--seeds", default=os.path.join(ROOT, "seeds", "demo-seeds.json")
    )
    ap.add_argument(
        "--data-dir", help="default: ALEMBIC_DATA_DIR, relative to the repo"
    )
    ap.add_argument(
        "--no-fetch", action="store_true", help="fake captures, no Firecrawl"
    )
    ap.add_argument("--no-checkpoint", action="store_true")
    ap.add_argument(
        "--pace",
        type=float,
        default=6.5,
        help="seconds between live scrapes; 429s are retried with backoff",
    )
    args = ap.parse_args(argv)

    env = dict(os.environ)
    env_file = args.env_file or env.get("ALEMBIC_ENV_FILE")
    if env_file:
        load_env_file(env_file, env)
    cfg = Config.from_env(env)
    data_dir = args.data_dir or cfg.data_dir
    if not os.path.isabs(data_dir):
        data_dir = os.path.join(
            ROOT, data_dir
        )  # the service runs from the repo
    cfg.data_dir = data_dir

    if args.no_fetch:
        inner = FakeCapture()
    else:
        inner = Capture(
            Connector(
                cfg.gateway_base,
                cfg.firecrawl_provider,
                cfg.firecrawl_conn,
                cfg.firecrawl_prefix,
            )
        )
        if not inner.configured:
            print(
                "FIRECRAWL_CONNECTION_ID is not set: pass --env-file, or use --no-fetch.",
                file=sys.stderr,
            )
            return 2
    if not args.no_fetch:
        inner = PacedCapture(inner, pace=args.pace)
    cap = CachedCapture(inner)
    with open(args.seeds) as f:
        seeds = json.load(f)["seeds"]
    print(f"loading {len(seeds)} seeds into {data_dir}")
    result = load_seeds(seeds, data_dir, cap)
    new = [sid for sid, (_, how) in result.items() if how == "new"]
    print(
        f"{len(new)} new, {len(result) - len(new)} kept; {cap.scrapes} capture(s), 0 model calls"
    )

    if new and not args.no_checkpoint:
        cps = checkpoint.make(cfg)
        if not cps.configured:
            print(
                "no checkpoint backend here: skipped the checkpoint",
                file=sys.stderr,
            )
            return 0
        try:
            cid = cps.create(f"{CHECKPOINT_NAME} #{secrets.token_hex(3)}")
        except checkpoint.CheckpointError as e:
            print(f"checkpoint failed: {e}", file=sys.stderr)
            return 1
        print(f"checkpoint {cid} = {CHECKPOINT_NAME}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
