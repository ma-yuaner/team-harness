"""SQLite task authority and execution receipts."""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import sqlite3
from uuid import uuid4

from .data_sources import QUERY_TOOL, read_metric
from .report import REPORT_TOOL, ReportError, read_report
from .tools import TOOLS


class RequestError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def now():
    return datetime.now(timezone.utc).isoformat()


class Store:
    def __init__(self, path):
        self.path = path
        with self.connection() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY, title TEXT NOT NULL, status TEXT NOT NULL,
                    revision INTEGER NOT NULL, created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS events (
                    task_id TEXT NOT NULL REFERENCES tasks(id), revision INTEGER NOT NULL,
                    kind TEXT NOT NULL, recorded_at TEXT NOT NULL, detail TEXT NOT NULL,
                    PRIMARY KEY (task_id, revision)
                );
                CREATE TABLE IF NOT EXISTS jobs (
                    task_id TEXT PRIMARY KEY REFERENCES tasks(id),
                    status TEXT NOT NULL, message TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS receipts (
                    task_id TEXT NOT NULL REFERENCES tasks(id), key TEXT NOT NULL,
                    request TEXT NOT NULL, result TEXT NOT NULL,
                    PRIMARY KEY (task_id, key)
                );
            """)

    @contextmanager
    def connection(self, write=False):
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _task(self, conn, task_id):
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            raise RequestError(404, "task not found")
        return dict(row)

    def _event(self, conn, task, kind, detail):
        conn.execute("INSERT INTO events VALUES (?, ?, ?, ?, ?)", (
            task["id"], task["revision"], kind, now(), encode(detail),
        ))

    def create(self, title, *, enqueue=False):
        if not isinstance(title, str) or not title.strip() or len(title) > 200:
            raise RequestError(400, "title must contain 1–200 characters")
        task = {"id": uuid4().hex, "title": title.strip(), "status": "ready",
                "revision": 1, "created_at": now()}
        with self.connection(write=True) as conn:
            conn.execute("INSERT INTO tasks VALUES (:id, :title, :status, :revision, :created_at)", task)
            self._event(conn, task, "created", {})
            if enqueue:
                conn.execute("INSERT INTO jobs VALUES (?, 'queued', '')", (task["id"],))
        return task

    def list(self):
        with self.connection() as conn:
            return [dict(row) for row in conn.execute(
                "SELECT * FROM tasks ORDER BY created_at DESC, id DESC LIMIT 100"
            )]

    def detail(self, task_id):
        with self.connection() as conn:
            task = self._task(conn, task_id)
            job = conn.execute("SELECT status, message FROM jobs WHERE task_id=?", (task_id,)).fetchone()
            if job:
                task["job"] = dict(job)
            task["events"] = [
                {**dict(row), "detail": json.loads(row["detail"])}
                for row in conn.execute(
                    "SELECT revision, kind, recorded_at, detail FROM events WHERE task_id=? ORDER BY revision",
                    (task_id,),
                )
            ]
        return task

    def workbench_tasks(self):
        with self.connection() as conn:
            return [dict(row) for row in conn.execute("""
                SELECT tasks.*, jobs.status AS job_status FROM tasks JOIN jobs ON jobs.task_id = tasks.id
                ORDER BY tasks.created_at DESC, tasks.id DESC LIMIT 100
            """)]

    def recover_jobs(self):
        with self.connection(write=True) as conn:
            conn.execute("UPDATE jobs SET status='queued', message='' WHERE status='running'")

    def claim_job(self):
        with self.connection(write=True) as conn:
            row = conn.execute("""
                SELECT tasks.* FROM jobs JOIN tasks ON tasks.id = jobs.task_id
                WHERE jobs.status='queued' ORDER BY tasks.created_at, tasks.id LIMIT 1
            """).fetchone()
            if row:
                conn.execute("UPDATE jobs SET status='running' WHERE task_id=?", (row["id"],))
                return dict(row)
        return None

    def finish_job(self, task_id, status, message=""):
        with self.connection(write=True) as conn:
            conn.execute("UPDATE jobs SET status=?, message=? WHERE task_id=? AND status='running'",
                         (status, message, task_id))

    def command(self, task_id, request, *, metric_evidence=None):
        kind = request.get("kind")
        key = request.get("key")
        revision = request.get("revision")
        if not isinstance(key, str) or not key.strip() or len(key) > 100 or type(revision) is not int:
            raise RequestError(400, "command requires a key and integer revision")
        fingerprint = hashlib.sha256(encode(request).encode()).hexdigest()
        tool = request.get("tool")
        report_command = kind == "run_tool" and tool == REPORT_TOOL["name"]
        metric_command = kind == "run_tool" and tool == QUERY_TOOL["name"]
        if report_command or metric_command:
            with self.connection() as conn:
                task, replay = self._check_command(conn, task_id, key, revision, fingerprint)
                if replay is not None:
                    return replay
                if task["status"] != "ready":
                    raise RequestError(409, "task is not ready")
            arguments = request.get("arguments")
            if not isinstance(arguments, dict):
                raise RequestError(400, "report arguments must be an object")
            try:
                data = read_report(arguments) if report_command else read_metric(arguments)
                encode(data)
            except ReportError as error:
                raise RequestError(error.status, str(error)) from error
            except (ValueError, RecursionError) as error:
                raise RequestError(502, "report response is not valid JSON") from error

        with self.connection(write=True) as conn:
            task, replay = self._check_command(conn, task_id, key, revision, fingerprint)
            if replay is not None:
                return replay
            if kind == "run_tool":
                if task["status"] != "ready":
                    raise RequestError(409, "task is not ready")
                tool = request.get("tool")
                args = request.get("arguments")
                if report_command:
                    result = {"date": args["date"], "platform": "CTRIP", "report_saved": False}
                elif metric_command:
                    result = {**args, "result_saved": metric_evidence is not None}
                    if metric_evidence is not None:
                        result["evidence"] = {
                            **metric_evidence, "status": data["status"], "value": data["value"],
                        }
                else:
                    if not isinstance(tool, str) or tool not in TOOLS or not isinstance(args, dict):
                        raise RequestError(400, "registered tool and object arguments required")
                    try:
                        result = TOOLS[tool](args)
                    except (ValueError, UnicodeError) as error:
                        raise RequestError(400, str(error)) from error
                status, detail = "awaiting_review", {"tool": tool, "result": result}
            elif kind == "review":
                if task["status"] != "awaiting_review":
                    raise RequestError(409, "task is not awaiting review")
                decision = request.get("decision")
                if decision not in ("accept", "reject"):
                    raise RequestError(400, "decision must be accept or reject")
                status = "accepted" if decision == "accept" else "rejected"
                detail = {"decision": decision}
                reason = request.get("reason")
                if reason is not None:
                    if decision != "reject" or not isinstance(reason, str) or not reason.strip() or len(reason) > 400:
                        raise RequestError(400, "provide a rejection reason of 1–400 characters")
                    detail["reason"] = reason.strip()
            else:
                raise RequestError(400, "unknown command")
            task.update(status=status, revision=revision + 1)
            conn.execute("UPDATE tasks SET status=?, revision=? WHERE id=?", (status, task["revision"], task_id))
            self._event(conn, task, kind, detail)
            result = {"task": task, "detail": detail}
            # Keep a request fingerprint for replay without storing the tool input.
            conn.execute("INSERT INTO receipts VALUES (?, ?, ?, ?)", (
                task_id, key, fingerprint, encode(result),
            ))
            if metric_evidence is not None:
                conn.execute("UPDATE jobs SET status='done', message='' WHERE task_id=?", (task_id,))
        if report_command:
            return {**result, "report": data}
        if metric_command:
            return {**result, "data": data}
        return result

    def _check_command(self, conn, task_id, key, revision, fingerprint):
        task = self._task(conn, task_id)
        receipt = conn.execute(
            "SELECT request, result FROM receipts WHERE task_id=? AND key=?", (task_id, key),
        ).fetchone()
        if receipt is not None:
            if receipt["request"] != fingerprint:
                raise RequestError(409, "command key already used with different inputs")
            return task, json.loads(receipt["result"])
        if revision != task["revision"]:
            raise RequestError(409, "stale revision, read task again")
        return task, None
