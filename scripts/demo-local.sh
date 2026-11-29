#!/usr/bin/env bash
# Run the whole flow against the fakes. No Sprite, no network, no keys.
# Usage: scripts/demo-local.sh [--pause] [--answers 0-3] [--fail openrouter]
set -euo pipefail
cd "$(dirname "$0")/.."
exec python3 -m pocket_alembic.demo "$@"
