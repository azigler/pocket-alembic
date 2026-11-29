"""The Sprites connector gateway client.

Doc: https://docs.fly.io/sprites/concepts/connectors.md
  "A gateway endpoint -
   https://api.sprites.dev/v1/gateway/<provider>/<connection_id>/<path>.
   A Sprite calls this URL; Sprites authenticates the call using the
   requesting Sprite's identity ... No Authorization header."

So this client never sends a credential. The connection id is not a
secret, but it still comes from the environment, not the repo.
"""

import json
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = "pocket-alembic/0.1"


class GatewayError(Exception):
    def __init__(self, status, body, url=""):
        super().__init__(f"gateway HTTP {status} for {url}: {body[:200]!r}")
        self.status = status
        self.body = body


class Connector:
    """One connector: provider key + connection id + provider path prefix."""

    def __init__(self, base, provider, connection_id, prefix=""):
        self.base = base.rstrip("/")
        self.provider = provider
        self.connection_id = connection_id
        self.prefix = prefix.rstrip("/")

    @property
    def configured(self):
        return bool(self.connection_id)

    def url(self, path):
        if not path.startswith("/"):
            path = "/" + path
        return f"{self.base}/{self.provider}/{self.connection_id}{self.prefix}{path}"

    def request(self, method, path, body=None, timeout=60, query=None):
        """Return (status, parsed JSON or text). Raise GatewayError on non-2xx."""
        if not self.configured:
            raise GatewayError(0, "not configured", self.provider)
        url = self.url(path)
        if query:
            url += "?" + urllib.parse.urlencode(query, doseq=True)
        data = None
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            url, data=data, method=method, headers=headers
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                status = resp.status
        except urllib.error.HTTPError as e:
            raise GatewayError(
                e.code, e.read().decode("utf-8", "replace"), url
            ) from None
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise GatewayError(0, str(e), url) from None
        text = raw.decode("utf-8", "replace")
        try:
            return status, json.loads(text) if text else None
        except ValueError:
            return status, text


def discover(base, timeout=10):
    """GET <base>/list: which connectors this Sprite can reach.

    Doc: https://docs.fly.io/sprites/concepts/connectors.md
      "curl -s https://api.sprites.dev/v1/gateway/list ... The response
       tells the agent which providers are connected (with their
       gateway_base_url and usage_snippet)".
    The exact JSON shape is not shown in the doc, so callers treat the
    result as opaque and print it (scripts/discover-gateway.sh).
    """
    req = urllib.request.Request(
        base.rstrip("/") + "/list", headers={"User-Agent": USER_AGENT}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))
