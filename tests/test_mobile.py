import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from team_harness.http import make_server
from team_harness.mobile import validate_subscription
from team_harness.store import RequestError, Store
from team_harness.workbench import Workbench


class MobileTest(TestCase):
    def test_inbound_requires_the_sender_token_and_waits_for_mobile_reply(self):
        with TemporaryDirectory() as folder:
            database = Path(folder) / "v6.sqlite"
            store = Store(database)
            bench = Workbench(store, None, "", development_enabled=True)
            token, ingress = "a" * 32, "b" * 32
            snapshot = {
                "schema": "team-harness-demand-v1", "system": "demand_intake",
                "demand_id": "TASK-MOBILE1", "version": 1, "title": "手机演练",
                "requirement": "给任务列表加状态筛选，支持待验收、已接受和已退回",
            }
            with patch.dict(os.environ, {"HARNESS_DEMAND_INGRESS_TOKEN": ingress}), (
                make_server("127.0.0.1", 0, token, store, bench)
            ) as server, bench:
                thread = Thread(target=server.serve_forever)
                thread.start()

                def call(route, value=None, credential=token):
                    body = json.dumps(value).encode() if value is not None else None
                    req = Request(f"http://127.0.0.1:{server.server_port}{route}", data=body,
                                  headers={"Authorization": f"Bearer {credential}"})
                    with urlopen(req, timeout=5) as response:
                        return response.status, json.load(response)

                try:
                    with self.assertRaises(HTTPError) as error:
                        call("/inbox/demand", snapshot)
                    error.exception.close()
                    self.assertEqual(error.exception.code, 401)
                    status, accepted = call("/inbox/demand", snapshot, ingress)
                    self.assertEqual(status, 202)
                    task_id = accepted["id"]
                    self.assertEqual(call("/inbox/demand", snapshot, ingress), (200, {"id": task_id, "reused": True}))
                    with self.assertRaises(HTTPError) as error:
                        call("/workbench/notices", credential=ingress)
                    error.exception.close()
                    self.assertEqual(error.exception.code, 401)
                    _, initial = call("/workbench/notices")
                    self.assertEqual([item["kind"] for item in initial["items"]], ["new_request"])
                    _, waiting = call("/tasks/" + task_id)
                    self.assertEqual(waiting["job"]["status"], "needs_input")
                    self.assertEqual([evt["kind"] for evt in waiting["events"]], ["created"])
                    call("/tasks/" + task_id + "/commands", {
                        "kind": "clarify", "answer": "按这个做", "key": "from-mobile", "revision": 1,
                    })
                    deadline = monotonic() + 5
                    while monotonic() < deadline:
                        _, current = call("/tasks/" + task_id)
                        if current["status"] == "awaiting_review":
                            break
                        sleep(.025)
                    else:
                        self.fail("mobile job did not finish")
                    self.assertEqual(current["events"][-1]["kind"], "development_run")
                    _, after = call("/workbench/notices")
                    self.assertEqual([item["kind"] for item in after["items"]], ["delivery_ready", "new_request"])
                    self.assertTrue(all(item["task_id"] == task_id for item in after["items"]))
                finally:
                    server.shutdown()
                    thread.join()

            store.save_mobile_subscription({"keys": {}, "endpoint": "fake"})
            notice, _ = store.claim_push()
            # A lost send receipt is deliberately not sent again on restart.
            reopened = Store(database)
            reopened.recover_push()
            self.assertEqual(next(row for row in reopened.mobile_notices() if row["id"] == notice["id"])["delivery"],
                             "unknown")
            self.assertNotEqual(reopened.claim_push()[0]["id"], notice["id"])

    def test_push_subscription_rejects_untrusted_targets(self):
        keys = {"p256dh": "a" * 87, "auth": "b" * 22}
        self.assertEqual(validate_subscription({"endpoint": "https://web.push.apple.com/path", "keys": keys})["keys"], keys)
        for endpoint in ("https://127.0.0.1/path", "http://web.push.apple.com/path",
                         "https://web.push.apple.com@invalid.example/path"):
            with self.subTest(endpoint=endpoint), self.assertRaises(RequestError):
                validate_subscription({"endpoint": endpoint, "keys": keys})
