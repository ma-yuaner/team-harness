"""SQLite task authority and execution receipts."""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import sqlite3
from uuid import uuid4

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

    def create(self, title):
        if not isinstance(title, str) or not title.strip() or len(title) > 200:
            raise RequestError(400, "title must contain 1–200 characters")
        task = {"id": uuid4().hex, "title": title.strip(), "status": "ready",
                "revision": 1, "created_at": now()}
        with self.connection(write=True) as conn:
            conn.execute("INSERT INTO tasks VALUES (:id, :title, :status, :revision, :created_at)", task)
            self._event(conn, task, "created", {})
        return task

    def list(self):
        with self.connection() as conn:
            return [dict(row) for row in conn.execute(
                "SELECT * FROM tasks ORDER BY created_at DESC, id DESC LIMIT 100"
            )]

    def detail(self, task_id):
        with self.connection() as conn:
            task = self._task(conn, task_id)
            task["events"] = [
                {**dict(row), "detail": json.loads(row["detail"])}
                for row in conn.execute(
                    "SELECT revision, kind, recorded_at, detail FROM events WHERE task_id=? ORDER BY revision",
                    (task_id,),
                )
            ]
        return task

    def command(self, task_id, request):
        kind = request.get("kind")
        key = request.get("key")
        revision = request.get("revision")
        if not isinstance(key, str) or not key.strip() or len(key) > 100 or type(revision) is not int:
            raise RequestError(400, "command requires a key and integer revision")
        fingerprint = hashlib.sha256(encode(request).encode()).hexdigest()
        with self.connection(write=True) as conn:
            task = self._task(conn, task_id)
            receipt = conn.execute(
                "SELECT request, result FROM receipts WHERE task_id=? AND key=?", (task_id, key),
            ).fetchone()
            if receipt is not None:
                if receipt["request"] != fingerprint:
                    raise RequestError(409, "command key already used with different inputs")
                return json.loads(receipt["result"])
            if revision != task["revision"]:
                raise RequestError(409, "stale revision, read task again")
            if kind == "run_tool":
                if task["status"] != "ready":
                    raise RequestError(409, "task is not ready")
                tool = request.get("tool")
                args = request.get("arguments")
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
            return result
