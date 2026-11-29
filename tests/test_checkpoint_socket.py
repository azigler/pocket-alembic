"""The real SpriteCheckpoints client against a fake management socket.

The fake answers with the shapes from the docs:
  GET  /v1/checkpoints -> [{"id", "comment", "create_time"}]
  POST /v1/checkpoint  -> NDJSON stream, last line {"type": "complete", "data": "Checkpoint vN created"}
"""

import json
import os
import shutil
import socketserver
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler

from pocket_alembic.checkpoint import CheckpointError, SpriteCheckpoints
from pocket_alembic.config import Config, load_env_file


class _Sock(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def make_handler(store):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def address_string(self):
            return "unix"

        def _send(self, status, body, ctype):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/v1/checkpoints":
                return self._send(
                    200, json.dumps(store["items"]).encode(), "application/json"
                )
            self._send(404, b"", "text/plain")

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            if self.path != "/v1/checkpoint":
                return self._send(404, b"", "text/plain")
            if store.get("fail"):
                lines = [
                    {
                        "type": "error",
                        "error": "Checkpoint failed: disk full",
                        "time": "t",
                    }
                ]
            else:
                cid = f"v{len(store['items'])}"
                store["items"].insert(
                    0,
                    {
                        "id": cid,
                        "comment": body.get("comment", ""),
                        "create_time": "2026-11-29T10:00:00Z",
                    },
                )
                lines = [
                    {
                        "type": "info",
                        "data": "Creating checkpoint...",
                        "time": "t",
                    },
                    {
                        "type": "info",
                        "data": "Stopping services...",
                        "time": "t",
                    },
                    {
                        "type": "complete",
                        "data": f"Checkpoint {cid} created",
                        "time": "t",
                    },
                ]
            self._send(
                200,
                "\n".join(json.dumps(x) for x in lines).encode(),
                "application/x-ndjson",
            )

    return H


class SocketCheckpoints(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="alembic-sock-")
        self.path = os.path.join(self.tmp, "api.sock")
        self.store = {"items": []}
        self.srv = _Sock(self.path, make_handler(self.store))
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.cp = SpriteCheckpoints(self.path)

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_create_and_list(self):
        self.assertTrue(self.cp.configured)
        self.assertEqual(self.cp.create("v0-intake #aa11bb"), "v0")
        self.assertEqual(self.cp.create("v1-q1-scope #cc22dd"), "v1")
        items = self.cp.list()
        self.assertEqual([c["id"] for c in items], ["v1", "v0"])
        self.assertEqual(items[0]["comment"], "v1-q1-scope #cc22dd")

    def test_list_drops_current_pseudo_entry(self):
        # Live shape seen on a Sprite (2026-11-29): newest first, led by
        # {"id": "Current"} for the running state, which is not restorable.
        self.store["items"][:] = [
            {"id": "Current", "create_time": "t2", "is_auto": False},
            {"id": "v1", "create_time": "t2", "comment": "v1-q1 #ab", "is_auto": False},
            {"id": "v0", "create_time": "t1", "comment": "initial checkpoint", "is_auto": False},
        ]
        self.assertEqual([c["id"] for c in self.cp.list()], ["v1", "v0"])

    def test_error_event_raises(self):
        self.store["fail"] = True
        with self.assertRaises(CheckpointError):
            self.cp.create("v0-intake #aa11bb")

    def test_missing_socket_is_not_configured(self):
        cp = SpriteCheckpoints(os.path.join(self.tmp, "nope.sock"))
        self.assertFalse(cp.configured)
        with self.assertRaises(CheckpointError):
            cp.list()

    def test_restore_rejects_odd_ids(self):
        with self.assertRaises(CheckpointError):
            self.cp.restore("v1; rm -rf /")


class EnvFile(unittest.TestCase):
    def test_env_file_and_allowlist_split(self):
        tmp = tempfile.mkdtemp(prefix="alembic-env-")
        try:
            p = os.path.join(tmp, "alembic.env")
            with open(p, "w") as f:
                f.write(
                    "# comment\nALEMBIC_ALLOWLIST=A@example.com; b@example.com\nOPENROUTER_MODEL='x/y'\n"
                )
            env = load_env_file(p, {"OPENROUTER_MODEL": "kept"})
            cfg = Config.from_env(env)
            self.assertEqual(cfg.allowlist, ["a@example.com", "b@example.com"])
            self.assertEqual(
                cfg.openrouter_model, "kept"
            )  # real env wins over the file
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
