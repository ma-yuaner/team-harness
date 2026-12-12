import base64
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from team_harness.report_investigation import Clarification, investigate, read_config
from team_harness.store import RequestError, Store
from team_harness.workbench import Workbench


PNG = base64.b64encode(b"\x89PNG\r\n\x1a\nfixture").decode()
IMAGE = {"media_type": "image/png", "body": PNG}


class ReportInvestigationTest(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        docs = Path(__file__).resolve().parents[1] / "examples" / "report-investigation"
        self.projects = read_config(docs / "project.json")
        self.projects[0].update(id="fixture", search_paths=["reports"], report_anchor="订单复核数")
        self.env = patch.dict(os.environ, {
            "HARNESS_REPORT_REPOSITORY": str(self.repo), "HARNESS_REPORT_KNOWLEDGE": str(docs),
        })
        self.env.start()
        self.addCleanup(self.env.stop)
        report = self.repo / "reports"
        report.mkdir()
        (report / "daily.py").write_text("""header = '订单复核数'
title = '供应商复核数据日报'
sql = "where ota_code in ('DEMO')"
labels = 'select ota_code, ota_cname from platform_dictionary'
order = ['示例渠道']
df['平台'] = pd.Categorical(df['平台'], categories=order)
""", encoding="utf-8")
        for args in [("init", "-q"), ("add", "."), ("-c", "user.name=Test", "-c",
                     "user.email=test@example.invalid", "commit", "-qm", "fixture")]:
            subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)
        self.store = Store(self.root / "tasks.sqlite3")
        self.bench = Workbench(self.store, None, None, report_projects=self.projects)

    def snapshot(self, **changes):
        return {"schema": "team-harness-demand-v2", "system": "demand_intake", "demand_id": "TASK-57",
                "version": 1, "title": "这个表加平台", "requirement": "这个表，把新渠道，也加进去",
                "images": [IMAGE], **changes}

    def test_runs_against_another_report_and_records_only_image_metadata(self):
        task = self.bench.import_demand(self.snapshot(), await_instruction=True)
        self.assertTrue(self.bench.import_demand(self.snapshot())["reused"])
        self.assertEqual(self.store.detail(task["id"])["job"]["status"], "awaiting_instruction")
        self.assertIsNone(self.store.claim_job())
        request = {"kind": "start_investigation", "key": "mobile-start", "revision": task["revision"]}
        first = self.store.command(task["id"], request)
        self.assertEqual(self.store.command(task["id"], request), first)
        with self.assertRaises(RequestError) as error:
            self.bench.import_demand(self.snapshot(images=[{
                **IMAGE, "body": base64.b64encode(b"\x89PNG\r\n\x1a\nother").decode(),
            }]))
        self.assertEqual(error.exception.status, 409)
        with patch("team_harness.workbench.investigate", side_effect=lambda projects, job: investigate(
                projects, job, ocr=lambda images: "供应商复核数据日报（20261101）\n订单复核数",
                lookup=lambda settings, name: ("NEW", name))):
            self.bench.execute(self.store.claim_job())
        result = self.store.detail(task["id"])
        event = result["events"][-1]
        self.assertEqual(event["kind"], "investigation_run")
        self.assertEqual(event["detail"]["scope"], "reports/daily.py")
        self.assertEqual(event["detail"]["platform"]["name"], "新渠道")
        self.assertEqual(len(event["detail"]["changes"]), 2)
        self.assertEqual(result["status"], "awaiting_review")
        self.assertNotIn("body", result["source"]["images"][0])
        self.assertEqual(self.store.demand_image(task["id"], 0)["body"], PNG)
        updated = self.bench.import_demand(self.snapshot(version=2, requirement="把另外渠道加进去"))
        self.assertNotEqual(updated["id"], task["id"])

    def test_ambiguous_dictionary_keeps_task_at_clarification(self):
        task = self.bench.import_demand(self.snapshot())
        with patch("team_harness.workbench.investigate", side_effect=Clarification("请确认平台名称。")):
            self.bench.execute(self.store.claim_job())
        detail = self.store.detail(task["id"])
        self.assertEqual(detail["job"]["status"], "needs_input")
        self.assertEqual(detail["events"][-1]["kind"], "created")

    def test_model_changes_course_for_unconfigured_metric_and_preserves_evidence(self):
        from team_harness.investigation_agent import investigate_open

        actions = iter([
            ("search", "fixture", "供应商复核数据日报", "", ""),
            ("read", "F1", "订单复核数", "", ""),
            ("clarify", "F1", "", "E1,E2", "退款金额应使用退款申请金额还是实际退款金额？"),
        ])
        seen = []
        def decide(model, context):
            seen.append(len(context["evidence"]))
            action, target, query, evidence, summary = next(actions)
            return dict(action=action, target=target, query=query, evidence=evidence, summary=summary,
                        changes="", criteria="")

        record = self.bench.import_demand(self.snapshot(requirement="这张报表加退款金额"),
                                          await_instruction=True)
        self.assertIsNone(self.store.claim_job())
        self.store.command(record["id"], {"kind": "start_investigation", "key": "click-on-phone",
                                          "revision": record["revision"]})
        job = self.store.claim_job()
        plan = investigate_open(self.projects, job, "fixture", decide=decide,
                                ocr=lambda _: "供应商复核数据日报",
                                dictionary=lambda *args: self.fail("未知指标不应查平台字典。"))
        self.assertEqual(plan["scope"], "reports/daily.py")
        self.assertEqual(plan["references"], ["E1", "E2"])
        self.assertEqual(seen[1], 1)
        self.assertIsNone(plan["platform"])
        self.store.pause_investigation(record["id"], job["revision"], plan)
        self.assertEqual(self.store.detail(record["id"])["job"]["status"], "needs_input")
        self.assertEqual({item["kind"] for item in self.store.mobile_notices()},
                         {"new_request", "needs_input"})

    def test_model_cannot_read_unknown_file_or_claim_unknown_evidence(self):
        from team_harness.investigation_agent import Investigation

        session = Investigation(self.projects, dictionary=lambda *args: self.fail("unexpected lookup"))
        session.perform("read", "outside-project", "")
        self.assertIn("issue", session.trace[0]["result"])
        session.perform("lookup", "outside-project", "任意平台")
        self.assertIn("issue", session.trace[1]["result"])
        fake_result = dict(action="finish", target="outside-project", evidence="E99",
                           summary="完成", changes="随意修改", criteria="随意测试")
        self.assertIsNone(session.conclusion(fake_result, []))

    def test_accepted_plan_can_develop_once_and_receive_preview(self):
        task = self.bench.import_demand(self.snapshot())
        running = self.store.claim_job()
        plan = {"scope": "examples/report-investigation/daily_report.py",
                "platform": {"name": "测试", "code": "DEMO"}, "baseline": "a" * 40}
        self.store.complete_development(task["id"], running["revision"], plan, investigation=True)
        detail = self.store.detail(task["id"])
        self.store.command(task["id"], {"kind": "review", "revision": detail["revision"],
                                        "key": "accepted", "decision": "accept"})
        detail = self.store.detail(task["id"])
        command = {"kind": "start_development", "revision": detail["revision"], "key": "develop"}
        with self.assertRaises(RequestError):
            self.store.command(task["id"], command)
        response = self.store.command(task["id"], command, report_delivery=True)
        self.assertEqual(self.store.command(task["id"], command, report_delivery=True), response)
        self.store.claim_job()
        self.store.recover_jobs()
        restarted = self.store.claim_job()
        self.assertEqual(restarted["plan"], plan)
        preview = b"\x89PNG\r\n\x1a\nfixture"
        result = {"data_mode": "fixture", "checks": ["通过"]}
        self.store.complete_report_delivery(task["id"], restarted["revision"], result, preview)
        detail = self.store.detail(task["id"])
        self.assertEqual(detail["status"], "awaiting_review")
        self.assertEqual(detail["events"][-1]["kind"], "report_delivery")
        self.assertEqual(self.store.report_preview(task["id"]), preview)
        with self.assertRaises(RequestError):
            self.store.command(task["id"], {**command, "revision": detail["revision"], "key": "again"},
                               report_delivery=True)

    def test_real_preview_requires_accepted_fixture_and_preserves_fixture_image(self):
        task = self.bench.import_demand(self.snapshot())
        job = self.store.claim_job()
        plan = {"scope": "examples/report-investigation/daily_report.py",
                "platform": {"name": "测试", "code": "DEMO"}, "baseline": "a" * 40}
        self.store.complete_development(task["id"], job["revision"], plan, investigation=True)
        initial = self.store.detail(task["id"])
        self.store.command(task["id"], {"kind": "start_development", "key": "fixture",
                                        "revision": initial["revision"]}, report_delivery=True)
        fixture = self.store.claim_job()
        png_signature = b"\x89PNG\r\n\x1a\n"
        self.store.complete_report_delivery(task["id"], fixture["revision"],
                                            {"data_mode": "fixture"}, png_signature + b"fixture")
        initial = self.store.detail(task["id"])
        with self.assertRaises(RequestError):
            self.store.command(task["id"], {"kind": "start_real_preview", "key": "early",
                                            "revision": initial["revision"]}, real_preview=True)
        self.store.command(task["id"], {"kind": "review", "decision": "accept",
                                        "key": "accept-fixture", "revision": initial["revision"]})
        accepted = self.store.detail(task["id"])
        cmd = {"kind": "start_real_preview", "key": "reverify", "revision": accepted["revision"]}
        with self.assertRaises(RequestError):
            self.store.command(task["id"], cmd)
        self.store.command(task["id"], cmd, real_preview=True)
        live = self.store.claim_job()
        self.assertEqual(live["job_kind"], "report_delivery_live")
        self.assertEqual(live["plan"], plan)
        self.assertEqual(self.store.report_preview(task["id"]), png_signature + b"fixture")
        self.store.complete_report_delivery(task["id"], live["revision"],
                                            {"data_mode": "live"}, png_signature + b"live")
        final = self.store.detail(task["id"])
        self.assertEqual(final["status"], "awaiting_review")
        versions = [e["detail"]["data_mode"] for e in final["events"] if e["kind"] == "report_delivery"]
        self.assertEqual(versions, ["fixture", "live"])
        self.assertEqual(self.store.report_preview(task["id"]), png_signature + b"live")

    def test_automatic_preview_date_queries_only_past_dates_for_one_code(self):
        from datetime import timedelta
        from unittest.mock import Mock
        from team_harness.report_delivery import select_day

        cursor = Mock()
        cursor.fetchone.return_value = ("20261207",)
        self.assertEqual(select_day(cursor, "DEMO_OTA").isoformat(), "2026-12-07")
        sql, args = cursor.execute.call_args.args
        self.assertIn("ota_code = %s", sql)
        self.assertNotIn("DEMO_OTA", sql)
        self.assertEqual(args[0], "DEMO_OTA")
        from datetime import datetime
        self.assertEqual(datetime.strptime(args[2], "%Y%m%d") - datetime.strptime(args[1], "%Y%m%d"),
                         timedelta(days=30))
        cursor.fetchone.return_value = (None,)
        with self.assertRaisesRegex(ValueError, "没有该平台"):
            select_day(cursor, "DEMO_OTA")
