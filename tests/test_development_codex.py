import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from team_harness.development_codex import verify_source
from team_harness.development_demo import IMPLEMENTATION
from team_harness.store import Store
from team_harness.workbench import Workbench


class DevelopmentCodexTest(TestCase):
    def test_routes_model_decision_to_development_and_real_tests(self):
        prompts = []
        generated = IMPLEMENTATION.replace("return tasks", "return list(tasks)")
        real_run = subprocess.run

        def codex_fixture(args, **kwargs):
            if args[0] != "codex":
                return real_run(args, **kwargs)
            self.assertIn("read-only", args)
            self.assertIn("gpt-6.2-sol", args)
            self.assertNotIn("HARNESS_FLIGHTS_DB", kwargs["env"])
            self.assertNotIn("DEEPSEEK_API_KEY", kwargs["env"])
            prompts.append(kwargs["input"])
            if "把任务状态改得更合理" in kwargs["input"] and "确认这三个筛选状态" not in kwargs["input"]:
                result = {"decision": "clarify", "scope": "", "question": "你想调整哪种状态？"}
            elif "product reviewer" in kwargs["input"]:
                result = {"decision": "implement", "scope": "三个状态筛选", "question": ""}
            else:
                result = {"source": generated}
            output = Path(args[args.index("--output-last-message") + 1])
            output.write_text(json.dumps(result), encoding="utf-8")
            return subprocess.CompletedProcess(args, 0)

        with TemporaryDirectory() as directory, patch.dict(os.environ, {
            "HARNESS_FLIGHTS_DB": "private", "DEEPSEEK_API_KEY": "private",
        }), patch("team_harness.development_codex.subprocess.run", side_effect=codex_fixture):
            store = Store(Path(directory) / "tasks.sqlite")
            worker = Workbench(store, None, "", development_enabled=True, codex_model="gpt-6.2-sol")
            ambiguous = worker.submit("把任务状态改得更合理", "development_demo")
            worker.execute(store.claim_job())
            detail = store.detail(ambiguous["id"])
            self.assertEqual(detail["job"]["status"], "needs_input")
            self.assertEqual(detail["job"]["message"], "你想调整哪种状态？")
            self.assertEqual(len(prompts), 1)
            command = {"kind": "clarify", "key": "answer-1", "revision": 1, "answer": "确认这三个筛选状态"}
            receipt = store.command(ambiguous["id"], command)
            self.assertEqual(receipt, store.command(ambiguous["id"], command))
            resumed = store.claim_job()
            self.assertEqual(resumed["id"], ambiguous["id"])
            self.assertEqual(resumed["revision"], 2)
            worker.execute(resumed)
            continued = store.detail(ambiguous["id"])
            self.assertEqual((continued["status"], continued["revision"]), ("awaiting_review", 3))
            self.assertEqual([event["kind"] for event in continued["events"]],
                             ["created", "clarify", "development_run"])
            self.assertIn("你想调整哪种状态？", prompts[1])
            self.assertIn("确认这三个筛选状态", prompts[1])
            self.assertEqual(len(prompts), 3)

            task = worker.submit("给任务列表加三个状态筛选，状态为待验收、已接受和已退回", "development_demo")
            worker.execute(store.claim_job())
            detail = store.detail(task["id"])
            self.assertEqual(detail["status"], "awaiting_review")
            record = detail["events"][-1]["detail"]
            self.assertEqual(record["executor"], "Codex CLI · gpt-6.2-sol")
            self.assertIn("+        return list(tasks)", record["diff"])
            self.assertIn("Ran 3 tests", record["test_output"])
            self.assertEqual(len(prompts), 5)

    def test_unapproved_python_is_rejected_before_execution(self):
        with self.assertRaises(RuntimeError):
            verify_source("import os\n\ndef visible_tasks(tasks, state=None):\n    return tasks\n")
