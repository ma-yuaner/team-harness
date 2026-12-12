import base64
import json
import tempfile
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from team_harness.apns import APNs
from team_harness.http import make_server
from team_harness.store import Store
from team_harness.workbench import Workbench


class NativePhoneTest(unittest.TestCase):
    def test_mobile_credential_task_commands_and_independent_push_receipt(self):
        admin, phone, ingress = "A" * 32, "B" * 32, "C" * 32
        with tempfile.TemporaryDirectory() as folder, patch.dict("os.environ", {
            "HARNESS_IOS_TOKEN": phone, "HARNESS_DEMAND_INGRESS_TOKEN": ingress,
        }):
            store = Store(Path(folder) / "tasks.sqlite3")
            bench = Workbench(store, None, None, report_projects=[{}])
            with make_server("127.0.0.1", 0, admin, store, bench) as server:
                worker = Thread(target=server.serve_forever, daemon=True)
                worker.start()
                url = f"http://127.0.0.1:{server.server_port}"

                def call(path, token, body=None):
                    request = Request(url + path, headers={"Authorization": "Bearer " + token},
                                      data=json.dumps(body).encode() if body is not None else None)
                    with urlopen(request, timeout=5) as response:
                        return json.load(response)

                try:
                    with self.assertRaises(HTTPError) as denied_admin:
                        call("/ios/notices", admin)
                    self.assertEqual(denied_admin.exception.code, 401)
                    with self.assertRaises(HTTPError) as denied_phone:
                        call("/workbench/notices", phone)
                    self.assertEqual(denied_phone.exception.code, 401)
                    call("/ios/device", phone, {"device_token": "ab" * 32})
                    png = base64.b64encode(b"\x89PNG\r\n\x1a\nimage").decode()
                    snapshot = {"schema": "team-harness-demand-v2", "system": "demand_intake", "demand_id": "TASK-APP",
                                "version": 1, "title": "private test title", "requirement": "请调查",
                                "images": [{"media_type": "image/png", "body": png}]}
                    task_id = call("/inbox/demand", ingress, snapshot)["id"]
                    detail = call("/ios/tasks/" + task_id, phone)
                    self.assertEqual(detail["job"]["status"], "awaiting_instruction")
                    self.assertIsNone(store.claim_job())
                    notice, device = store.claim_apns()
                    self.assertEqual(notice["task_id"], task_id)
                    captured = {}

                    def post(endpoint, **kwargs):
                        captured.update(kwargs)
                        return SimpleNamespace(status_code=200)
                    sender = object.__new__(APNs)
                    sender.store = store
                    sender.host = "https://api.sandbox.push.apple.com"
                    sender.topic = "com.example.harnessinbox"
                    sender.http = SimpleNamespace(post=post)
                    sender.bearer = lambda: "mock"
                    sender.transport_error = OSError
                    sender.deliver(notice, device)
                    self.assertEqual(captured["json"]["task_id"], task_id)
                    self.assertNotIn(snapshot["title"], str(captured["json"]))
                    item = call("/ios/notices", phone)["items"][0]
                    self.assertEqual((item["apns_delivery"], item["delivery"]), ("sent", "pending"))
                    commands = "/ios/tasks/" + task_id + "/commands"
                    with self.assertRaises(HTTPError) as denied_command:
                        call(commands, phone, {"kind": "run_tool"})
                    self.assertEqual(denied_command.exception.code, 403)
                    call(commands, phone, {"kind": "start_investigation", "revision": detail["revision"],
                                           "key": "test-ios-start"})
                    job = store.claim_job()
                    self.assertEqual(job["id"], task_id)
                    store.complete_development(task_id, job["revision"], {"scope": "read-only"}, investigation=True)
                    self.assertEqual(call("/ios/notices", phone)["items"][0]["kind"], "delivery_ready")
                    call("/workbench/ios/revoke", admin, {})
                    self.assertIsNone(store.claim_apns())
                finally:
                    server.shutdown()
                    worker.join()
