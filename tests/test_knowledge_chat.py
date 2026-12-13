import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from team_harness.chat import chat


class KnowledgeTest(unittest.TestCase):
    def test_grounding(self):
        with TemporaryDirectory() as folder, patch.dict(os.environ, {
            "HARNESS_CHAT_PROJECT": "demo", "HARNESS_REPORT_MODEL_SHARE": "1", "DOC_DIR": folder
        }):
            root = Path(folder)
            (root / "guide.md").write_text("历史说明\nTVLK 错误汇总读取 demo_table。", encoding="utf-8")
            project = dict(id="demo", knowledge_root_env="DOC_DIR", skill="guide.md",
                           knowledge=["guide.md"], chat_knowledge=True)
            bench = SimpleNamespace(report_projects=[project], codex_model="test",
                                    store=SimpleNamespace(path=root / "tasks.db"))
            with patch("team_harness.chat.run_codex", return_value=dict(action="reply", reply="raw")), patch(
                "team_harness.knowledge_chat.run_codex", return_value=dict(answer="demo_table[1]", gap="")
            ) as generate:
                for question in ("TVLK 错误汇总从哪来", "TVLK 报错统计来源", "问公司：TVLK 错误汇总"):
                    result = chat(bench, question, [])
                    self.assertIn("guide.md 第2行", result["reply"])
                    self.assertIn("demo_table", generate.call_args.args[1])
                    self.assertTrue(generate.call_args.kwargs["restricted"])
                generate.return_value = dict(answer="虚构[6]", gap="")
                self.assertNotIn("虚构", chat(bench, "TVLK 报错统计", [])["reply"])
                self.assertIn("gap", chat(bench, "问公司：缺失事项", []))
                self.assertTrue((root / "tasks.knowledge.sqlite3").exists())
                project["chat_knowledge"] = False
                self.assertNotIn("evidence", chat(bench, "问公司：TVLK", []))
