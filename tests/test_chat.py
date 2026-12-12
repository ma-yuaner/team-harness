import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from team_harness.chat import chat
from team_harness.store import Store
from team_harness.workbench import Workbench


class ChatTest(TestCase):
    def test_discussion_creates_no_task_and_demand_intake_is_used_on_demand(self):
        with TemporaryDirectory() as folder:
            path = Path(folder)
            snapshot = {
                "schema": "team-harness-demand-v1", "system": "demand_intake",
                "demand_id": "TASK-DEMOFILTER", "version": 1, "title": "筛选任务",
                "requirement": "给任务列表加状态筛选，支持待验收、已接受和已退回",
            }
            (path / "TASK-DEMOFILTER-v1.json").write_text(json.dumps(snapshot), encoding="utf-8")
            store = Store(path / "tasks.sqlite")
            app = Workbench(store, None, "", development_enabled=True, codex_model="gpt-6.2-sol")
            with patch.dict(os.environ, {"HARNESS_DEMAND_INTAKE_SNAPSHOTS": folder}), patch(
                "team_harness.chat.run_codex",
                side_effect=[
                    {"action": "reply", "reference": "", "reply": "可以讨论指标口径。"},
                    {"action": "read_demand_intake", "reference": "TASK-DEMOFILTER", "reply": ""},
                    {"action": "develop_demand_intake", "reference": "TASK-DEMOFILTER", "reply": ""},
                    {"action": "develop_demand_intake", "reference": "TASK-DEMOFILTER", "reply": ""},
                    {"action": "develop_demand_intake", "reference": "TASK-DEMOFILTER", "reply": ""},
                ],
            ) as router:
                self.assertEqual(chat(app, "想讨论出票量口径", []), {"reply": "可以讨论指标口径。"})
                self.assertEqual(store.workbench_tasks(), [])
                read = chat(app, "读取需求系统需求 TASK-DEMOFILTER", [])
                self.assertEqual(read["demand"], snapshot)
                self.assertEqual(store.workbench_tasks(), [])
                self.assertNotIn("task", chat(app, "帮我开发另外一个需求", []))
                task = chat(app, "开发 TASK-DEMOFILTER", [])["task"]
                again = chat(app, "开发 TASK-DEMOFILTER", [])["task"]
                self.assertEqual(task["id"], again["id"])
                self.assertTrue(again["reused"])
                self.assertEqual(len(store.workbench_tasks()), 1)
                self.assertEqual(store.detail(task["id"])["source"]["demand_id"], snapshot["demand_id"])
                self.assertIn(snapshot["title"], router.call_args.args[1])
                self.assertNotIn(snapshot["requirement"], router.call_args.args[1])
