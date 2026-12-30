"""Board escaping and loopback HTTP ingress checks."""
import http.client
import json
import threading
from unittest.mock import patch

from seedfarm import board
from support import FarmCase


class BoardTests(FarmCase):
    def test_static_embeds_escaped_data_and_excludes_session_key(self):
        self.seed(title="Fixture </script><script>example</script> & benchmark")
        page = board.html(board.board_data(self.farm, static=True, audit=False))
        self.assertNotIn("Fixture </script>", page)
        self.assertIn(r"Fixture \u003c/script\u003e", page)
        self.assertIn(r"\u0026", page)
        self.assertIn('"static":true', page)
        server, access = board.make_server(self.farm, 0)
        self.addCleanup(server.server_close)
        self.assertNotIn(access, page)

    def set_up_server(self):
        self.seed_id = self.seed()
        self.server, self.access = board.make_server(self.farm, 0)
        thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .02})
        thread.start()
        self.addCleanup(thread.join, 3)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.decision = {"seed": self.seed_id, "action": "discard",
                         "revision": self.farm.view()[self.seed_id]["revision"]}

    def call(self, method, path, *, body=None, headers=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers or {})
            response = conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()

    def post(self, headers=None, value=None):
        return self.call("POST", "/decide", body=json.dumps(value or [self.decision]),
                         headers={"Content-Type": "application/json", **(headers or {})})

    def test_serve_requires_token_and_rejects_untrusted_host(self):
        self.set_up_server()
        self.assertEqual(self.post()[0], 403)
        self.assertEqual(self.post({"X-Seedfarm-Token": "wrong"})[0], 403)
        self.assertEqual(self.post({"X-Seedfarm-Token": self.access, "Host": "example.org"})[0], 403)
        self.assertEqual(self.call("GET", "/snapshot")[0], 403)

    def test_serve_applies_batch_and_rejects_stale_revision(self):
        self.set_up_server()
        headers = {"X-Seedfarm-Token": self.access}
        with patch("seedfarm.board.audit_closures", return_value={"skipped": "no_git"}):
            status, page = self.call("GET", "/?t=" + self.access)
            self.assertEqual(status, 200)
            self.assertNotIn(self.access.encode(), page)
            self.assertEqual(self.call("GET", "/snapshot", headers=headers)[0], 200)
            self.assertEqual(self.post(headers, [{**self.decision, "revision": "stale"}])[0], 409)
            result, body = self.post(headers)
            self.assertEqual(result, 200)
            self.assertEqual(json.loads(body)["snapshot"]["counts"]["dropped"], 1)
        self.assertEqual(self.farm.view()[self.seed_id]["status"], "dropped")

    def test_serve_rejects_non_json_and_oversize_bodies(self):
        self.set_up_server()
        headers = {"X-Seedfarm-Token": self.access}
        self.assertEqual(self.call("POST", "/decide", body="test", headers=headers)[0], 415)
        headers.update({"Content-Type": "application/json", "Content-Length": str(board.MAX_BODY + 1)})
        self.assertEqual(self.call("POST", "/decide", body="", headers=headers)[0], 413)
