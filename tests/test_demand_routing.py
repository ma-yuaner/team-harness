import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import json
from urllib.request import Request, urlopen
import unittest
from unittest.mock import patch

from team_harness.demand_routing import ModelRouting, ModelUnavailable
from team_harness.development_codex import CodexUnavailable
from team_harness.http import make_server
from team_harness.investigation_agent import Investigation
from team_harness.store import RequestError, Store
from team_harness.workbench import Workbench


class DemandRoutingTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Store(Path(folder.name) / "tasks.db")
        self.workbench = Workbench(self.store, None, "deepseek", demand_routing=True)
        self.snapshot = {
            "schema": "team-harness-demand-v1", "system": "demand_intake",
            "demand_id": "TASK-v7", "version": 1, "title": "DEMO_SOURCE 错误汇总来源",
            "requirement": "排查 DEMO_SOURCE 错误信息汇总的数据来源",
        }

    def test_import_clarify_and_correct_without_recreating(self):
        task = self.workbench.import_demand(self.snapshot, await_instruction=True)
        task_id = task["id"]
        self.assertEqual(self.workbench.import_demand(self.snapshot)["id"], task_id)
        self.assertEqual(self.store.mobile_notices()[0]["kind"], "new_request")
        self.workbench.execute(self.store.claim_job())
        detail = self.store.detail(task_id)
        self.assertEqual(detail["job"]["status"], "needs_input")
        self.store.command(task_id, {"kind": "clarify", "key": "scope",
                                     "revision": detail["revision"], "answer": "核对 DEMO_SOURCE 日报错误汇总"})
        claimed = self.store.claim_job()
        self.assertEqual(claimed["clarifications"][0]["answer"], "核对 DEMO_SOURCE 日报错误汇总")
        with self.assertRaises(RequestError):
            self.store.command(task_id, {"kind": "set_model", "key": "running",
                                         "revision": claimed["revision"], "provider": "deepseek", "fallback": True})
        result = {"category": "incident", "subtype": "", "reason": "追踪报表数据来源", "question": ""}
        with patch.dict(os.environ, {"HARNESS_V7_INTAKE_MODEL_SHARE": "1"}), patch(
            "team_harness.demand_routing.run_codex", return_value=result
        ):
            self.workbench.execute(claimed)
        detail = self.store.detail(task_id)
        self.assertEqual(detail["routing"]["classification"]["category"], "incident")
        self.assertEqual(detail["job"]["status"], "awaiting_instruction")
        self.assertEqual(detail["model_attempts"][0]["provider"], "codex")
        self.store.command(task_id, {"kind": "set_classification", "key": "edit",
                                     "revision": detail["revision"], "category": "data_analysis"})
        detail = self.store.detail(task_id)
        self.store.command(task_id, {"kind": "set_model", "key": "choose",
                                     "revision": detail["revision"], "provider": "deepseek", "fallback": False})
        detail = self.store.detail(task_id)
        self.store.command(task_id, {"kind": "start_investigation", "key": "start", "revision": detail["revision"]})
        self.assertEqual(self.store.claim_job()["routing"]["settings"], {"provider": "deepseek", "fallback": False})

    def test_phone_and_web_share_classification_and_model(self):
        admin, phone, ingress = "A" * 32, "B" * 32, "C" * 32
        with patch.dict(os.environ, {"HARNESS_IOS_TOKEN": phone, "HARNESS_DEMAND_INGRESS_TOKEN": ingress}):
            with make_server("127.0.0.1", 0, admin, self.store, self.workbench) as server:
                worker = Thread(target=server.serve_forever)
                worker.start()
                self.addCleanup(worker.join)
                try:
                    def call(path, token, body=None):
                        data = json.dumps(body).encode() if body is not None else None
                        request = Request(f"http://127.0.0.1:{server.server_port}" + path,
                                          data=data, headers={"Authorization": "Bearer " + token})
                        with urlopen(request, timeout=5) as response:
                            return json.load(response)

                    task = call("/inbox/demand", ingress, self.snapshot)
                    self.workbench.execute(self.store.claim_job())
                    path = "/tasks/" + task["id"]
                    detail = call("/ios" + path, phone)
                    call("/ios" + path + "/commands", phone, {
                        "kind": "set_model", "key": "phone-model", "revision": detail["revision"],
                        "provider": "deepseek", "fallback": False,
                    })
                    detail = call(path, admin)
                    self.assertEqual(detail["routing"]["settings"], {"provider": "deepseek", "fallback": False})
                    call(path + "/commands", admin, {
                        "kind": "set_classification", "key": "web-category", "revision": detail["revision"],
                        "category": "incident",
                    })
                    self.assertEqual(call("/ios" + path, phone)["routing"]["classification"]["category"], "incident")
                finally:
                    server.shutdown()

    def test_fallback_is_sticky_for_the_stage(self):
        attempts = []
        router = ModelRouting({}, "codex", "deepseek", "test-key", True,
                              lambda *attempt: attempts.append(attempt))
        with patch("team_harness.demand_routing.run_codex", side_effect=CodexUnavailable) as codex, patch(
            "team_harness.demand_routing.choose_deepseek_tool", return_value=("submit_decision", {"action": "finish"})
        ) as deepseek:
            schema = {"type": "object"}
            router.decide("investigation", "first", schema)
            router.decide("investigation", "next evidence", schema)
        self.assertEqual(codex.call_count, 1)
        self.assertEqual(deepseek.call_count, 2)
        self.assertIn("codex", attempts[1][-1])
        self.assertEqual([attempt[3] for attempt in attempts], ["failed", "succeeded", "succeeded"])

    def test_missing_key_and_disallowed_project_never_call_deepseek(self):
        for key, allowed in [(None, True), ("test-key", False)]:
            attempts = []
            router = ModelRouting({}, "codex", "deepseek", key, allowed, lambda *attempt: attempts.append(attempt))
            with self.subTest(key_configured=bool(key)), patch(
                "team_harness.demand_routing.run_codex", side_effect=CodexUnavailable
            ), patch("team_harness.demand_routing.choose_deepseek_tool") as deepseek:
                with self.assertRaises(ModelUnavailable):
                    router.decide("investigation", "project evidence", {})
                deepseek.assert_not_called()
                self.assertEqual(attempts[-1][3], "blocked")

    def test_metrics_require_project_registration(self):
        session = Investigation([], dictionary=None, category="data_analysis")
        with patch("team_harness.investigation_agent.read_metric") as read:
            session.perform("metric", "project", '{"source":"source","metric":"requests","date":"2026-12-09"}')
            read.assert_not_called()
            self.assertIn("未登记", session.trace[0]["result"]["issue"])
