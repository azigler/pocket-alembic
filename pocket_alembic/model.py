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

Through the gateway the prefix after the connection id is "/v1", not
"/api/v1": the connector's usage_snippet shows
".../openrouter/<connection id>/v1/chat/completions", and on the live
Sprite GET .../v1/key answered 200 while .../api/v1/key answered 404.
OPENROUTER_PATH_PREFIX overrides it.

Prompts live in prompts/*.txt as plain files. Placeholders are {{name}}.
"""

import json
import os
import re

PROMPT_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "prompts"
)


# Size caps on what goes into one prompt (characters). A user field is
# cut at FIELD_MAX (GOAL_MAX for the goal), one source's text at
# SOURCE_MAX, and the whole prompt at PROMPT_MAX: when the values are too
# big together, the biggest ones are cut first, so a short value (the
# answers, say) is always kept whole.
FIELD_MAX = 1000
GOAL_MAX = 2000
SOURCE_MAX = 3000
PROMPT_MAX = 40_000
_PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}")


def clip(text, limit):
    """Cut text to limit characters, marking the cut."""
    text = str(text if text is not None else "")
    if len(text) <= limit:
        return text
    mark = " [...truncated]"
    if limit <= len(mark):
        return text[: max(0, limit)]
    return text[: limit - len(mark)] + mark


def _fit(values, budget):
    """Cut the values so their total length fits the budget: each value
    gets an equal share of what is left, smallest first (water filling)."""
    out = {}
    left = max(0, budget)
    items = sorted(values.items(), key=lambda kv: len(kv[1]))
    for i, (k, v) in enumerate(items):
        share = left // (len(items) - i)
        out[k] = clip(v, share)
        left -= len(out[k])
    return out


def load_prompt(name, **values):
    """Fill {{name}} placeholders in ONE pass: a value is never searched
    for placeholders, so user text that says "{{details}}" stays literal."""
    with open(os.path.join(PROMPT_DIR, name + ".txt")) as f:
        text = f.read()
    used = set(_PLACEHOLDER.findall(text))
    vals = {k: str(v) for k, v in values.items() if k in used}
    room = PROMPT_MAX - len(_PLACEHOLDER.sub("", text))
    vals = _fit(vals, room)
    return _PLACEHOLDER.sub(lambda m: vals.get(m.group(1), m.group(0)), text)


REPLY_MAX = 200_000
_DECODER = json.JSONDecoder()
_FENCE = re.compile(r"```(?:json|JSON)?[ \t]*\r?\n?")


def first_json_object(text):
    """The first JSON object in a model reply.

    A real JSON parser (raw_decode) is tried from each "{" in turn, so a
    brace or a ``` fence inside a JSON string never cuts the object short.
    A ```json fence is searched first, then the whole reply."""
    text = (text or "")[:REPLY_MAX]
    starts = []
    m = _FENCE.search(text)
    if m:
        starts.append(m.end())
    starts.append(0)
    for base in starts:
        i = text.find("{", base)
        while i >= 0:
            try:
                obj, _ = _DECODER.raw_decode(text, i)
            except ValueError:
                i = text.find("{", i + 1)
                continue
            if isinstance(obj, dict):
                return obj
            i = text.find("{", i + 1)
    raise ValueError("no JSON object in model reply")


class Model:
    def __init__(self, connector, model_id, max_tokens=1200, fallbacks=()):
        self.c = connector
        self.model_id = model_id
        self.max_tokens = max_tokens
        # OpenRouter model fallbacks: when the first model's provider errors,
        # OpenRouter tries the next one in "models" within the same request.
        self.fallbacks = [m for m in fallbacks if m and m != model_id]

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

    def complete(self, prompt, max_tokens=None):
        _, data = self.c.request(
            "POST",
            "/chat/completions",
            body=dict(
                {
                    "model": self.model_id,
                    "max_tokens": max_tokens or self.max_tokens,
                    "messages": [{"role": "user", "content": prompt}],
                },
                **(
                    {"models": [self.model_id, *self.fallbacks]}
                    if self.fallbacks
                    else {}
                ),
            ),
            timeout=110,
        )
        try:
            return data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError):
            raise ValueError(
                f"unexpected model reply: {str(data)[:300]}"
            ) from None
