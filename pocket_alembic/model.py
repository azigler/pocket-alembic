"""The model: OpenRouter through its Sprites connector.

The connectors doc names OpenRouter as a gateway connector
(https://docs.fly.io/sprites/concepts/connectors.md: "Let Sprites call
GitHub, OpenRouter or any HTTP API through the Sprites gateway"), so the
key stays in the connector and never touches the Sprite.

OpenRouter API (server https://openrouter.ai/api/v1):
  POST /chat/completions
       https://openrouter.ai/docs/api/api-reference/chat/create-a-chat-completion
  GET  /key   (limit, limit_remaining, usage of the current key)
       https://openrouter.ai/docs/api/api-reference/api-keys/get-current-api-key

UNVERIFIED: the provider path prefix after the connection id. The Slack
example in the Sprites OpenAPI ("/v1/gateway/slack/conn_abc123/auth.test")
shows the gateway origin already includes the provider's base path for
Slack, so OpenRouter may want "/api/v1" or "/v1" or "". The default is
"/api/v1"; OPENROUTER_PATH_PREFIX overrides it after the live check.

Prompts live in prompts/*.txt as plain files. Placeholders are {{name}}.
"""

import json
import os
import re

PROMPT_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "prompts"
)


def load_prompt(name, **values):
    with open(os.path.join(PROMPT_DIR, name + ".txt")) as f:
        text = f.read()
    for k, v in values.items():
        text = text.replace("{{" + k + "}}", str(v))
    return text


def first_json_object(text):
    """Pull the first {...} block out of a model reply."""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fence:
        text = fence.group(1)
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in model reply")
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                return json.loads(text[start : i + 1])
    raise ValueError("unbalanced JSON in model reply")


class Model:
    def __init__(self, connector, model_id, max_tokens=1200):
        self.c = connector
        self.model_id = model_id
        self.max_tokens = max_tokens

    @property
    def configured(self):
        return self.c.configured

    def check(self):
        """Live check: read the key's own record (no tokens spent).

        Returns (status, note) where note shows the remaining cap if known.
        """
        status, data = self.c.request("GET", "/key", timeout=8)
        note = ""
        d = (data or {}).get("data") if isinstance(data, dict) else None
        if isinstance(d, dict) and d.get("limit_remaining") is not None:
            note = f"${d['limit_remaining']:.2f} left of ${d.get('limit') or 0:.2f}"
        return status, note

    def complete(self, prompt):
        _, data = self.c.request(
            "POST",
            "/chat/completions",
            body={
                "model": self.model_id,
                "max_tokens": self.max_tokens,
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=110,
        )
        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            raise ValueError(
                f"unexpected model reply: {str(data)[:300]}"
            ) from None
