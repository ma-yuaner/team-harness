import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from team_harness.http import make_server
from team_harness.store import Store


class ServiceTest(unittest.TestCase):
    def test_task_lifecycle_and_restart(self):
        with TemporaryDirectory() as temp:
            database = Path(temp) / "tasks.sqlite3"
            token = "a" * 32
            with make_server("127.0.0.1", 0, token, Store(database)) as server:
                thread = threading.Thread(target=server.serve_forever)
                thread.start()
                origin = f"http://127.0.0.1:{server.server_port}"

                def request(path, payload=None, authenticated=True):
                    headers = {"Authorization": "Bearer " + token} if authenticated else {}
                    data = json.dumps(payload).encode() if payload is not None else None
                    try:
                        response = urlopen(Request(origin + path, data=data, headers=headers), timeout=4)
                    except HTTPError as error:
                        response = error
                    with response:
                        return response.status, json.load(response)

                try:
                    self.assertEqual(request("/health", authenticated=False)[0], 200)
                    self.assertEqual(request("/tasks", authenticated=False)[0], 401)
                    status, task = request("/tasks", {"title": "Deployment check"})
                    self.assertEqual(status, 201)
                    task_path = "/tasks/" + task["id"]
                    run = {"kind": "run_tool", "key": "first", "revision": 1,
                           "tool": "text_digest", "arguments": {"text": "input-body-not-stored"}}
                    command_path = task_path + "/commands"
                    status, receipt = request(command_path, run)
                    self.assertEqual(status, 200)
                    self.assertEqual(receipt["task"]["status"], "awaiting_review")
                    self.assertEqual(receipt["detail"]["result"]["sha256"],
                                     hashlib.sha256(b"input-body-not-stored").hexdigest())
                    self.assertEqual(request(command_path, run), (200, receipt))
                    self.assertEqual(request(command_path, {**run, "arguments": {"text": "changed"}})[0], 409)
                    self.assertEqual(request(command_path, {**run, "key": "stale"})[0], 409)
                    status, reviewed = request(command_path, {
                        "kind": "review", "key": "review", "revision": 2, "decision": "accept",
                    })
                    self.assertEqual((status, reviewed["task"]["status"]), (200, "accepted"))
                    self.assertEqual([e["kind"] for e in request(task_path)[1]["events"]],
                                     ["created", "run_tool", "review"])
                finally:
                    server.shutdown()
                    thread.join()
            reopened = Store(database).detail(task["id"])
            self.assertEqual((reopened["status"], reopened["revision"]), ("accepted", 3))
            self.assertNotIn(b"input-body-not-stored", database.read_bytes())
