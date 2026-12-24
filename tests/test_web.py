"""The dashboard server: what it answers, and who it refuses."""
from __future__ import annotations

import http.client
import json
import os
import socket
import threading
import unittest

from flock.control import web
from tests.helpers import TeamTest, plan, reply, task


class Web(TeamTest):
    def setUp(self):
        super().setUp()
        self.panel = web.Panel(self.session)
        self.addCleanup(self.panel.quota.close)
        self.server = web.Server(("127.0.0.1", 0), web.handler(self.panel))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def call(self, path, body=None, *, token=True, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=30)
        headers = {**({"X-Flock-Token": self.panel.token} if token else {}), **({"Host": host} if host else {})}
        conn.request("POST" if body is not None else "GET", path, json.dumps(body) if body is not None else None, headers)
        response = conn.getresponse()
        data = response.read()
        conn.close()
        return response.status, data

    def test_refuses_other_sites(self):
        self.assertEqual(self.call("/api/state", token=False)[0], 403)
        self.assertEqual(self.call("/api/action", {"action": "stop"}, token=False)[0], 403)
        self.assertEqual(self.call("/", host="evil.example:80")[0], 403)
        self.assertEqual(self.call("/../flock/cli.py")[0], 404)

    def test_state_and_actions(self):
        self.assertIn(self.panel.token.encode(), self.call("/")[1])
        self.agents({"match": "Goal:", "reply": plan(task("a"))}, {"match": "Task: a", "write": {"a.txt": "1"}, "reply": reply()})
        self.start_engine()
        self.assertEqual(self.call("/api/action", {"action": "start", "goal": "algo"})[0], 200)
        # The engine of this test may have finished before the run existed; the panel starts another one.
        question = self.question("plan")
        self.assertEqual(self.call("/api/action", {"action": "change", "key": "a", "difficulty": "advanced"})[0], 200)
        self.assertIn("general avanzado", self.question("plan")["text"])
        self.assertEqual(self.call("/api/action", {"action": "change", "key": "a", "kind": "otro"})[0], 400)
        self.assertEqual(self.call("/api/action", {"action": "answer", "id": question["id"], "text": "aprobar"})[0], 200)
        self.question("merge")
        state = json.loads(self.call("/api/state")[1])
        self.assertEqual({s["kind"] for s in state["tasks"][0]["lane"]}, {"turn", "check"})
        self.assertEqual(self.call("/api/action", {"action": "level", "level": "L9"})[0], 400)
        self.session.stop()

    @unittest.skipUnless(os.name == "nt", "Windows shares ports by default")
    def test_a_busy_port_is_never_shared(self):
        with socket.socket() as other:
            other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            other.bind(("127.0.0.1", 0))
            other.listen()
            with self.assertRaises(OSError):
                web.Server(other.getsockname(), web.handler(self.panel))


if __name__ == "__main__":
    unittest.main()
