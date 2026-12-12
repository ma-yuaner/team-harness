"""Exercise a known development workflow with a disposable sample project."""

from difflib import unified_diff
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory


ASSESS_TOOL = {
    "type": "function",
    "name": "assess_development_request",
    "description": "Review the request against the supplied demo project and report whether implementation is clear.",
    "parameters": {
        "type": "object",
        "properties": {
            "decision": {"type": "string", "enum": ["implement", "clarify"]},
            "question": {"type": "string"},
        },
        "required": ["decision", "question"],
        "additionalProperties": False,
    },
}


BASELINE = """\
def visible_tasks(tasks):
    return tasks
"""

IMPLEMENTATION = """\
SUPPORTED_STATES = {"awaiting_review", "accepted", "rejected"}


def visible_tasks(tasks, state=None):
    if state is None:
        return tasks
    if state not in SUPPORTED_STATES:
        raise ValueError("unsupported task status")
    return [task for task in tasks if task["status"] == state]
"""

ACCEPTANCE = """\
import unittest
from task_list import visible_tasks


class FilterTest(unittest.TestCase):
    def setUp(self):
        self.tasks = [{"status": state} for state in ("awaiting_review", "accepted", "rejected")]

    def test_keep_all_by_default(self):
        self.assertEqual(visible_tasks(self.tasks), self.tasks)

    def test_each_requested_state(self):
        for task in self.tasks:
            with self.subTest(state=task["status"]):
                self.assertEqual(visible_tasks(self.tasks, task["status"]), [task])

    def test_reject_unknown_state(self):
        with self.assertRaises(ValueError):
            visible_tasks(self.tasks, "invented")
"""


def assess_requirement(question):
    if "任务列表" not in question or "筛选" not in question:
        return "请明确要改的是任务列表的筛选，还是任务状态和流转规则。演练只支持任务列表的状态筛选。"
    missing = [label for label in ("待验收", "已接受", "已退回") if label not in question]
    if missing:
        return "请明确是否支持以下状态：" + "、".join(missing) + "。"
    phrasing = re.sub(r"[\s，,。；;！!、]", "", question)
    if not re.fullmatch(r"(请)?给(现有|模拟项目的)?任务列表(加|增加)状态筛选(支持|包含)待验收已接受(和|及)?已退回",
                        phrasing):
        return "演练只接受一项任务列表修改。请确认本次是否只添加待验收、已接受、已退回三个状态筛选。"
    return None


def develop_filter(*, implementation=IMPLEMENTATION):
    with TemporaryDirectory(prefix="team-harness-development-") as folder:
        root = Path(folder)
        source = root / "task_list.py"
        source.write_text(BASELINE, encoding="utf-8")
        original = source.read_text(encoding="utf-8")
        source.write_text(implementation, encoding="utf-8")
        (root / "test_task_list.py").write_text(ACCEPTANCE, encoding="utf-8")
        try:
            run = subprocess.run(
                [sys.executable, "-E", "-m", "unittest", "-v"],
                cwd=root, env={}, capture_output=True, text=True, timeout=10,
            )
        except subprocess.TimeoutExpired as error:
            raise RuntimeError("演练项目测试超时，未提交交付。") from error
        output = (run.stdout + run.stderr).strip()
        if run.returncode:
            raise RuntimeError("演练项目测试失败，未提交交付。\n" + output[-2000:])
        diff = "".join(unified_diff(
            original.splitlines(keepends=True), implementation.splitlines(keepends=True),
            fromfile="before/task_list.py", tofile="after/task_list.py",
        ))
    return {
        "task_type": "已有功能修改",
        "scope": "模拟项目的任务列表状态筛选",
        "criteria": ["默认显示全部", "按待验收、已接受和已退回筛选", "拒绝未知状态"],
        "steps": ["读取模拟项目现有列表", "确认目标与三种状态", "修改模拟项目 task_list.py", "运行验收测试"],
        "diff": diff,
        "test_command": "python -m unittest -v",
        "test_output": output,
    }
