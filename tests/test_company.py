import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from team_harness.company import configure, initialize, inside, location, profile
from team_harness.store import Store
from team_harness.workbench import Workbench
from team_harness.knowledge_chat import answer


class CompanyTest(unittest.TestCase):
    def test_company_switch(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, HARNESS_DATA_CATALOG="old"):
            first, second = [location(Path(directory), name) for name in ("first", "second")]
            for base in (first, second):
                initialize(base)
                (base / "knowledge/INDEX.md").write_text(base.name, encoding="utf-8")
            with self.assertRaises(FileExistsError):
                initialize(first)
            with self.assertRaises(ValueError):
                location(first.parent, "../second")
            with self.assertRaises(ValueError):
                inside(first / "cases", "../second")
            store = Store(first / "runtime/tasks.sqlite3")
            store.create("first")
            configure(first, profile(first))
            token = os.environ["HARNESS_TOKEN"]
            self.assertIsNone(Workbench.configured(store).codex_model)
            other = Store(second / "runtime/tasks.sqlite3")
            configure(second, profile(second))
            self.assertNotEqual(token, os.environ["HARNESS_TOKEN"])
            self.assertEqual(other.list(), [])
            self.assertNotIn("HARNESS_DATA_CATALOG", os.environ)
            projects = json.loads(Path(os.environ["HARNESS_REPORT_PROJECTS"]).read_text())["projects"]
            self.assertEqual([p["id"] for p in projects], ["second"])
            self.assertNotIn("evidence", answer(Workbench.configured(other), "test", explicit=True))
            (second / "knowledge/out.md").symlink_to(first / "knowledge/INDEX.md")
            with self.assertRaises(ValueError):
                inside(second / "knowledge", "out.md")
