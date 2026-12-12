import json
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from team_harness.http import make_server
from team_harness.store import Store
from team_harness.workbench import Workbench


class WorkbenchTest(TestCase):
    def test_submit_read_evidence_and_review(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)
            metrics = path / "flights.sqlite"
            with closing(sqlite3.connect(metrics)) as conn:
                conn.execute("CREATE TABLE daily (day TEXT, tickets INTEGER)")
                conn.execute("INSERT INTO daily VALUES ('2026-12-06', 120)")
                conn.commit()
            config = path / "catalog.json"
            config.write_text(json.dumps({
                "flights": {
                    "description": "机票测试库", "driver": "sqlite", "connection_env": "FLIGHTS_DB",
                    "metrics": {"tickets": {
                        "description": "出票量（张）", "relation": "daily",
                        "date_column": "day", "value_column": "tickets",
                    }},
                },
            }), encoding="utf-8")
            env = {"HARNESS_DATA_CATALOG": str(config), "FLIGHTS_DB": str(metrics)}
            database = path / "tasks.sqlite"
            store = Store(database)
            token = "a" * 32
            workbench = Workbench(store, "fake-key", "fake-model")
            tool_call = ("query_daily_metric", {"source": "flights", "metric": "tickets", "date": "2026-12-06"})

            with (
                patch.dict("os.environ", env),
                patch("team_harness.workbench.choose_deepseek_tool", return_value=tool_call) as choose,
                make_server("127.0.0.1", 0, token, store, workbench) as server,
                workbench,
            ):
                thread = threading.Thread(target=server.serve_forever)
                thread.start()
                origin = f"http://127.0.0.1:{server.server_port}"

                def request(route, payload=None, *, authorized=True):
                    headers = {"Authorization": f"Bearer {token}"} if authorized else {}
                    body = json.dumps(payload).encode() if payload is not None else None
                    req = Request(origin + route, data=body, headers=headers)
                    with urlopen(req, timeout=5) as response:
                        raw = response.read()
                        if response.headers.get_content_type() == "application/json":
                            return response.status, json.loads(raw)
                        return response.status, raw

                def wait_for(task_id, job_status):
                    stop = time.monotonic() + 5
                    while time.monotonic() < stop:
                        _, task = request("/tasks/" + task_id)
                        if task["job"]["status"] == job_status:
                            return task
                        time.sleep(.025)
                    self.fail(f"job did not reach {job_status}")

                try:
                    self.assertIn(b"/workbench.js", request("/workbench", authorized=False)[1])
                    with self.assertRaises(HTTPError) as error:
                        request("/workbench/tasks", authorized=False)
                    self.assertEqual(error.exception.code, 401)
                    error.exception.close()
                    status, created = request("/workbench/tasks", {"question": "查 2026-12-06 的出票量"})
                    self.assertEqual(status, 202)
                    task = wait_for(created["id"], "done")
                    self.assertEqual(task["status"], "awaiting_review")
                    evidence = task["events"][1]["detail"]["result"]["evidence"]
                    self.assertEqual(evidence["value"], 120)
                    self.assertEqual(evidence["source_description"], "机票测试库")
                    status, reviewed = request("/tasks/" + created["id"] + "/commands", {
                        "kind": "review", "key": "review", "revision": 2,
                        "decision": "reject", "reason": "请复核日期口径",
                    })
                    self.assertEqual((status, reviewed["task"]["status"]), (200, "rejected"))

                    _, incomplete = request("/workbench/tasks", {"question": "查出票量"})
                    missing = wait_for(incomplete["id"], "needs_input")
                    self.assertEqual([evt["kind"] for evt in missing["events"]], ["created"])
                    choose.assert_called_once()
                finally:
                    server.shutdown()
                    thread.join()

            reopened = Store(database).detail(created["id"])
            self.assertEqual(reopened["events"][1]["detail"]["result"]["evidence"]["value"], 120)
            self.assertEqual(reopened["events"][2]["detail"]["reason"], "请复核日期口径")

    def test_reopen_requeues_an_interrupted_job(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "tasks.sqlite"
            store = Store(path)
            task = store.create("查 2026-12-06 的出票量", enqueue=True)
            self.assertEqual(store.claim_job()["id"], task["id"])
            reopened = Store(path)
            reopened.recover_jobs()
            self.assertEqual(reopened.claim_job()["id"], task["id"])

    def test_development_demo_clarifies_and_delivers_real_test_evidence(self):
        with TemporaryDirectory() as folder:
            store = Store(Path(folder) / "tasks.sqlite")
            workbench = Workbench(store, None, "", development_enabled=True)
            ambiguous = workbench.submit("把任务状态改得更合理", "development_demo")
            workbench.execute(store.claim_job())
            waiting = store.detail(ambiguous["id"])
            self.assertEqual(waiting["job"]["status"], "needs_input")
            self.assertIn("请明确", waiting["job"]["message"])
            self.assertEqual([event["kind"] for event in waiting["events"]], ["created"])

            explicit = workbench.submit("给任务列表加状态筛选，支持待验收、已接受和已退回", "development_demo")
            workbench.execute(store.claim_job())
            task = store.detail(explicit["id"])
            self.assertEqual((task["status"], task["revision"], task["job"]["status"]), ("awaiting_review", 2, "done"))
            event = task["events"][-1]
            self.assertEqual(event["kind"], "development_run")
            self.assertIn("+def visible_tasks(tasks, state=None):", event["detail"]["diff"])
            self.assertIn("Ran 3 tests", event["detail"]["test_output"])
            self.assertIn("OK", event["detail"]["test_output"])

    def test_model_cannot_bypass_demo_scope(self):
        with TemporaryDirectory() as folder:
            store = Store(Path(folder) / "tasks.sqlite")
            workbench = Workbench(store, None, "fake", development_enabled=True, development_api_key="fake")
            task = workbench.submit("给任务列表加状态筛选，支持待验收、已接受和已退回，然后删除历史",
                                    "development_demo")
            with patch("team_harness.workbench.choose_deepseek_tool", return_value=(
                "assess_development_request", {"decision": "implement", "question": ""},
            )):
                workbench.execute(store.claim_job())
            detail = store.detail(task["id"])
            self.assertEqual(detail["job"]["status"], "needs_input")
            self.assertEqual(len(detail["events"]), 1)

    def test_demand_intake_handoff_preserves_source_and_reuses_same_version(self):
        with TemporaryDirectory() as folder:
            store = Store(Path(folder) / "tasks.sqlite")
            workbench = Workbench(store, None, "", development_enabled=True)
            snapshot = {
                "schema": "team-harness-demand-v1", "system": "demand_intake",
                "demand_id": "TASK-DEMO1", "version": 3, "title": "筛选能力改动",
                "requirement": "给任务列表加状态筛选，支持待验收、已接受和已退回",
            }
            created = workbench.import_demand(snapshot)
            replay = workbench.import_demand(snapshot)
            self.assertTrue(replay["reused"])
            self.assertEqual(replay["id"], created["id"])
            self.assertEqual(len(store.workbench_tasks()), 1)

            job = store.claim_job()
            self.assertEqual(job["title"], snapshot["title"])
            self.assertEqual(job["request_text"], snapshot["requirement"])
            workbench.execute(job)
            detail = store.detail(created["id"])
            self.assertEqual(detail["source"]["demand_id"], "TASK-DEMO1")
            self.assertEqual(detail["source"]["version"], 3)
            self.assertEqual(detail["status"], "awaiting_review")
            self.assertIn("Ran 3 tests", detail["events"][-1]["detail"]["test_output"])

            from team_harness.store import RequestError
            with self.assertRaises(RequestError) as error:
                workbench.import_demand({**snapshot, "requirement": "内容已改"})
            self.assertEqual(error.exception.status, 409)
