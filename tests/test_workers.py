"""The Sprite runs steps on worker threads, not inline: the page answers
at once and the work lands moments later."""

import json
import threading
import time
import urllib.request

from pocket_alembic.server import serve

from tests.test_page import ServerCase, _NoRedirect
from tests.util import AgentCase


class BackgroundWorkers(ServerCase):
    def setUp(self):
        AgentCase.setUp(self)
        self.app, self.httpd = serve(
            self.agent,
            self.cfg,
            host="127.0.0.1",
            port=0,
            poll=False,
            background=True,
        )
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.port = self.httpd.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.opener = urllib.request.build_opener(_NoRedirect)

    def wait_json(self, aid, cookie, pred):
        for _ in range(100):
            j = json.loads(self.get(f"/a/{aid}.json", cookie)[1])
            if pred(j):
                return j
            time.sleep(0.05)
        self.fail("timed out waiting for the worker")
        return None

    def test_create_and_answer_run_on_workers(self):
        status, _, h = self.post(
            "/new", {"idea": "Bake bread.", "links": "https://example.com/b"}
        )
        self.assertEqual(status, 303)
        aid = h["Location"].rsplit("/", 1)[1]
        cookie = {"Cookie": h["Set-Cookie"].split(";")[0]}
        j = self.wait_json(aid, cookie, lambda j: j["interview"]["current"])
        qid = j["interview"]["current"]["qid"]
        fetch = dict(cookie, **{"X-PA-Fetch": "1"})
        self.assertEqual(
            self.post(f"/a/{aid}/answer", {"qid": qid, "letter": "A"}, fetch)[
                0
            ],
            204,
        )
        j = self.wait_json(
            aid,
            cookie,
            lambda j: j["plan"]["version"] == 1 and j["interview"]["current"],
        )
        self.assertEqual(j["versions"][-1]["name"], f"{aid}-v1-{qid}")
