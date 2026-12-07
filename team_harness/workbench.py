"""Single-instance background execution for the metric workbench."""

from datetime import date
import os
import re
from threading import Event, Thread
from urllib.error import URLError

from .ask import NoToolCall, choose_deepseek_tool
from .data_sources import QUERY_TOOL, catalog
from .report import ReportError
from .store import RequestError, encode
import sqlite3


class Workbench:
    def __init__(self, store, api_key, model):
        self.store = store
        self.api_key = api_key
        self.model = model
        self.stop = Event()
        self.ready = Event()
        self.worker = Thread(target=self.run, name="metric-workbench", daemon=True)

    @classmethod
    def configured(cls, store):
        api_key = os.getenv("DEEPSEEK_API_KEY")
        if not api_key or os.getenv("HARNESS_WORKBENCH_SAVE_RESULTS") != "1":
            return None
        return cls(store, api_key, os.getenv("HARNESS_WORKBENCH_MODEL", "deepseek-flash"))

    def __enter__(self):
        self.store.recover_jobs()
        self.worker.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.ready.set()
        self.worker.join()

    def submit(self, question):
        task = self.store.create(question, enqueue=True)
        self.ready.set()
        return task

    def run(self):
        while not self.stop.is_set():
            task = None
            try:
                task = self.store.claim_job()
                if task:
                    self.execute(task)
                    continue
            except sqlite3.Error:
                if task:
                    try:
                        self.store.finish_job(task["id"], "failed", "任务记录暂时无法写入，请重试。")
                    except sqlite3.Error:
                        # A restart will make interrupted jobs eligible again.
                        pass
            self.ready.wait(1)
            self.ready.clear()

    def execute(self, task):
        task_id = task["id"]
        if task["status"] != "ready":
            self.store.finish_job(task_id, "done")
            return
        dates = set(re.findall(r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)", task["title"]))
        try:
            if len(dates) != 1:
                raise ValueError
            day = dates.pop()
            date.fromisoformat(day)
        except ValueError:
            self.store.finish_job(task_id, "needs_input", "请补充一个明确的业务日期，例如 2026-12-06。")
            return

        try:
            sources = catalog()
            if not sources:
                self.store.finish_job(task_id, "failed", "服务端还没有配置可查的数据目录。")
                return
            question = encode({"question": task["title"], "data_catalog": sources})
            tool, arguments = choose_deepseek_tool(question, self.api_key, self.model, tools=(QUERY_TOOL,))
            if tool != QUERY_TOOL["name"] or arguments["date"] != day:
                raise ValueError("unexpected tool or date")
            evidence = next((
                {"source_description": source["description"], "metric_description": metric["description"]}
                for source in sources if source["source"] == arguments["source"]
                for metric in source["metrics"] if metric["metric"] == arguments["metric"]
            ), None)
            if evidence is None:
                raise NoToolCall("unregistered source and metric")
            self.store.command(task_id, {
                "kind": "run_tool", "key": "workbench-run", "revision": task["revision"],
                "tool": tool, "arguments": arguments,
            }, metric_evidence=evidence)
        except NoToolCall:
            self.store.finish_job(task_id, "needs_input", "请说明要查询的指标，例如出票量或间夜量。")
        except RequestError as error:
            message = "取数失败，请检查数据源配置和连接。"
            if error.status == 409:
                self.store.finish_job(task_id, "done")
            else:
                self.store.finish_job(task_id, "failed", message)
        except (URLError, OSError, ValueError, KeyError, ReportError):
            self.store.finish_job(task_id, "failed", "没能完成查询，请检查模型和数据源配置。")
