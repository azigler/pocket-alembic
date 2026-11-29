"""Raw capture of each link through the Firecrawl connector.

Firecrawl connector (fly.io/sprites/ecosystem, "Use Sprites with Firecrawl"):
  "Only POST /v2/scrape, /v2/search, /v2/map and GET /v2/team/credit-usage
   are forwarded ... Keep requests under the gateway's 120-second timeout."
Firecrawl scrape: https://docs.firecrawl.dev/api-reference/endpoint/scrape
  body {"url": ..., "formats": ["rawHtml", "markdown"]}
  response {"success": true, "data": {"rawHtml", "markdown",
            "metadata": {"statusCode", "sourceURL", ...}}}
  "rawHtml ... No cleaning or filtering is applied."

We store rawHtml byte for byte as sources/<n>-<slug>.html, and Firecrawl's
markdown conversion beside it as .md. Never a summary in place of a page.
"""

import json
import os
import re
import urllib.parse
from datetime import UTC, datetime

from .gateway import GatewayError


def utc_now():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def slugify(url, limit=40):
    p = urllib.parse.urlparse(url)
    base = (p.netloc + p.path).lower()
    base = re.sub(r"^www\.", "", base)
    s = re.sub(r"[^a-z0-9]+", "-", base).strip("-")
    return (s[:limit].rstrip("-")) or "page"


class Capture:
    def __init__(self, connector):
        self.c = connector

    @property
    def configured(self):
        return self.c.configured

    def check(self):
        """Live check: credit usage is free and does not start a scrape."""
        status, _ = self.c.request("GET", "/v2/team/credit-usage", timeout=8)
        return status

    def scrape(self, url):
        _, data = self.c.request(
            "POST",
            "/v2/scrape",
            body={"url": url, "formats": ["rawHtml", "markdown"]},
            timeout=110,
        )
        if not isinstance(data, dict) or not data.get("success", True):
            raise GatewayError(0, json.dumps(data)[:300], url)
        return data.get("data") or {}


def capture_all(capture, urls, sources_dir):
    """Capture each URL raw. Returns the index list (also written to sources.json)."""
    os.makedirs(sources_dir, exist_ok=True)
    index = []
    for n, url in enumerate(urls, start=1):
        slug = slugify(url)
        stem = f"{n}-{slug}"
        entry = {
            "n": n,
            "url": url,
            "fetched_at": utc_now(),
            "via": "firecrawl",
        }
        try:
            d = capture.scrape(url)
            html = (d.get("rawHtml") or "").encode("utf-8")
            md = (d.get("markdown") or "").encode("utf-8")
            meta = d.get("metadata") or {}
            with open(os.path.join(sources_dir, stem + ".html"), "wb") as f:
                f.write(html)
            with open(os.path.join(sources_dir, stem + ".md"), "wb") as f:
                f.write(md)
            entry.update(
                {
                    "status": meta.get("statusCode", "ok"),
                    "bytes": len(html),
                    "md_bytes": len(md),
                    "html": stem + ".html",
                    "md": stem + ".md",
                }
            )
        except GatewayError as e:
            entry.update(
                {
                    "status": f"error {e.status}",
                    "bytes": 0,
                    "error": str(e)[:300],
                }
            )
        index.append(entry)
    with open(os.path.join(sources_dir, "sources.json"), "w") as f:
        json.dump(index, f, indent=2)
    return index
