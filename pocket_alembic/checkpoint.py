"""Sprite checkpoints: create, list, restore. One interface, two backends.

Doc: https://docs.fly.io/sprites/concepts/checkpoints.md
  "Create, list, and restore checkpoints from inside the Sprite ...
   sprite-env checkpoints create --comment "before migration"
   sprite-env checkpoints list
   sprite-env checkpoints restore v4
   Or talk to the management socket directly. GET /v1/checkpoints lists
   them; POST /v1/checkpoint creates one and streams progress as NDJSON.
   curl --unix-socket /.sprite/api.sock http://sprite/v1/checkpoints"
  "IDs are sequential (v0, v1, v2, and so on)."

The Sprite picks the id (v0, v1, ...), so our version name
"v<N>-<question id>" goes in the checkpoint COMMENT, and the page maps
comment -> Sprite id. List and create use the socket (JSON shape from
https://docs.fly.io/sprites/api/checkpoints/list-checkpoints.md:
[{"id": "v7", "comment": "...", "create_time": "..."}]; create stream
from https://docs.fly.io/sprites/api/checkpoints/create-checkpoint.md:
NDJSON events, last {"type": "complete", "data": "Checkpoint v8 created"}).
Restore uses the documented CLI, "sprite-env checkpoints restore <id>".

Note from the docs: restore "replaces the writable overlay ... and
restarts the environment", so restore ends this process; the service
comes back from its on-disk definition with the restored state.
UNVERIFIED: the create stream example includes "Stopping services...".
If creating a checkpoint stops our own service mid-request, agent.py's
resume step finishes the job on restart (it reconciles by comment).
"""

import http.client
import json
import os
import re
import shutil
import socket
import subprocess
from datetime import UTC, datetime

VERSION_RE = re.compile(r"^v(\d+)-([a-z0-9-]+)$")


class CheckpointError(Exception):
    pass


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout=60):
        super().__init__("sprite", timeout=timeout)
        self._path = path

    def connect(self):
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(self.timeout)
        s.connect(self._path)
        self.sock = s


class SpriteCheckpoints:
    """The real backend, used inside a Sprite."""

    def __init__(self, socket_path="/.sprite/api.sock"):
        self.socket_path = socket_path

    @property
    def configured(self):
        return os.path.exists(self.socket_path)

    def _call(self, method, path, body=None, timeout=120):
        conn = _UnixHTTPConnection(self.socket_path, timeout=timeout)
        try:
            data = json.dumps(body).encode() if body is not None else None
            conn.request(
                method,
                path,
                body=data,
                headers={"Content-Type": "application/json"},
            )
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", "replace")
            if resp.status >= 300:
                raise CheckpointError(f"socket HTTP {resp.status}: {raw[:200]}")
            return raw
        except OSError as e:
            raise CheckpointError(f"socket error: {e}") from None
        finally:
            conn.close()

    def list(self):
        raw = self._call("GET", "/v1/checkpoints", timeout=10)
        data = json.loads(raw or "[]")
        if isinstance(data, dict):  # tolerate {"checkpoints": [...]}
            data = data.get("checkpoints", [])
        # Live shape (2026-11-29): a bare list, newest first, led by a
        # pseudo entry {"id": "Current"} for the running state. It is not a
        # checkpoint you can restore, so it is dropped.
        return [
            {
                "id": c.get("id", ""),
                "comment": c.get("comment", ""),
                "create_time": c.get("create_time", ""),
            }
            for c in data
            if c.get("id") and c.get("id") != "Current"
        ]

    def create(self, comment):
        raw = self._call("POST", "/v1/checkpoint", body={"comment": comment})
        cid = None
        for line in raw.splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("type") == "error":
                raise CheckpointError(ev.get("error", "checkpoint failed"))
            if ev.get("type") == "complete":
                m = re.search(r"\b(v\d+)\b", ev.get("data", ""))
                cid = m.group(1) if m else None
        if not cid:  # fall back to the list, matched by comment
            for c in self.list():
                if c["comment"] == comment:
                    cid = c["id"]
        if not cid:
            raise CheckpointError("checkpoint created but id not found")
        return cid

    def restore(self, checkpoint_id):
        if not re.fullmatch(r"v\d+|auto-[A-Za-z0-9-]+", checkpoint_id):
            raise CheckpointError("bad checkpoint id")
        # Documented CLI. The Sprite restarts after this returns.
        p = subprocess.run(
            ["sprite-env", "checkpoints", "restore", checkpoint_id],
            capture_output=True,
            text=True,
            timeout=120,
        )
        if p.returncode != 0:
            raise CheckpointError(p.stderr.strip()[:300] or "restore failed")
        return p.stdout.strip()


class FakeCheckpoints:
    """Local stand-in for tests and the demo.

    It copies the data dir on create and copies it back on restore, so the
    "rewind" behaves like the real one (state goes back to that moment).
    """

    def __init__(self, data_dir, store_dir=None):
        self.data_dir = os.path.abspath(data_dir)
        self.store_dir = store_dir or self.data_dir + ".checkpoints"
        os.makedirs(self.store_dir, exist_ok=True)
        self.fail = False
        self.on_restore = None  # callback, lets the app reload state

    @property
    def configured(self):
        return True

    def _index_path(self):
        return os.path.join(self.store_dir, "index.json")

    def list(self):
        if self.fail:
            raise CheckpointError("fake checkpoint backend failing")
        try:
            with open(self._index_path()) as f:
                return json.load(f)
        except FileNotFoundError:
            return []

    def create(self, comment):
        items = self.list()
        cid = f"v{len(items)}"
        shutil.copytree(self.data_dir, os.path.join(self.store_dir, cid))
        items.insert(
            0,
            {
                "id": cid,
                "comment": comment,
                "create_time": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
        )
        with open(self._index_path(), "w") as f:
            json.dump(items, f, indent=2)
        return cid

    def restore(self, checkpoint_id):
        src = os.path.join(self.store_dir, checkpoint_id)
        if not os.path.isdir(src):
            raise CheckpointError(f"no such checkpoint {checkpoint_id}")
        shutil.rmtree(self.data_dir)
        shutil.copytree(src, self.data_dir)
        if self.on_restore:
            self.on_restore()
        return f"restored {checkpoint_id}"


def make(cfg):
    if cfg.checkpoint_backend == "fake":
        return FakeCheckpoints(cfg.data_dir)
    return SpriteCheckpoints(cfg.sprite_socket)
