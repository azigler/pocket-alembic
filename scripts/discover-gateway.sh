#!/usr/bin/env bash
# Run INSIDE the Sprite. Prints which connectors this Sprite can reach,
# with each one's gateway_base_url and usage_snippet, so the provider path
# prefixes (AGENTMAIL_PATH_PREFIX, OPENROUTER_PATH_PREFIX) can be confirmed.
# Doc: https://docs.fly.io/sprites/concepts/connectors.md ("gateway list endpoint")
set -euo pipefail
curl -sS https://api.sprites.dev/v1/gateway/list | python3 -m json.tool
