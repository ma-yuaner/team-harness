"""SQLite task authority and execution receipts."""

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import re
import sqlite3
from uuid import uuid4

from .demand_routing import CATEGORIES
from .demand_images import image_metadata, validate_images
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
                    status TEXT NOT NULL, message TEXT NOT NULL,
                    kind TEXT NOT NULL DEFAULT 'metric'
                );
                CREATE TABLE IF NOT EXISTS demand_sources (
                    task_id TEXT NOT NULL UNIQUE REFERENCES tasks(id),
                    system TEXT NOT NULL, demand_id TEXT NOT NULL, version INTEGER NOT NULL,
                    title TEXT NOT NULL, requirement TEXT NOT NULL,
                    PRIMARY KEY (system, demand_id, version)
                );
                CREATE TABLE IF NOT EXISTS mobile_notices (
                    id INTEGER PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
                    revision INTEGER NOT NULL, kind TEXT NOT NULL, created_at TEXT NOT NULL,
                    delivery TEXT NOT NULL DEFAULT 'pending',
                    UNIQUE(task_id, revision, kind)
                );
                CREATE TABLE IF NOT EXISTS ios_device (
                    id INTEGER PRIMARY KEY CHECK (id = 1), token TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS mobile_subscription (
                    id INTEGER PRIMARY KEY CHECK (id = 1), details TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS report_previews (
                    task_id TEXT PRIMARY KEY REFERENCES tasks(id), image BLOB NOT NULL
                );
                CREATE TABLE IF NOT EXISTS report_review_previews (
                    task_id TEXT NOT NULL REFERENCES tasks(id), revision INTEGER NOT NULL, image BLOB NOT NULL,
                    PRIMARY KEY (task_id, revision)
                );
                CREATE TABLE IF NOT EXISTS demand_routing (
                    task_id TEXT PRIMARY KEY REFERENCES tasks(id),
                    classification TEXT NOT NULL DEFAULT '{}',
                    settings TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS model_attempts (
                    id INTEGER PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
                    revision INTEGER NOT NULL, stage TEXT NOT NULL, provider TEXT NOT NULL,
                    model TEXT NOT NULL, result TEXT NOT NULL, reason TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS receipts (
                    task_id TEXT NOT NULL REFERENCES tasks(id), key TEXT NOT NULL,
                    request TEXT NOT NULL, result TEXT NOT NULL,
                    PRIMARY KEY (task_id, key)
                );
            """)
        with self.connection(write=True) as conn:
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(jobs)")}
            source_columns = {row["name"] for row in conn.execute("PRAGMA table_info(demand_sources)")}
            if "images" not in source_columns:
                conn.execute("ALTER TABLE demand_sources ADD COLUMN images TEXT NOT NULL DEFAULT '[]'")
            notice_columns = {row["name"] for row in conn.execute("PRAGMA table_info(mobile_notices)")}
            if "apns_delivery" not in notice_columns:
                conn.execute("ALTER TABLE mobile_notices ADD COLUMN apns_delivery TEXT NOT NULL DEFAULT 'skipped'")
                conn.execute("ALTER TABLE mobile_notices ADD COLUMN apns_attempts INTEGER NOT NULL DEFAULT 0")
                conn.execute("ALTER TABLE mobile_notices ADD COLUMN apns_after TEXT")
            if "kind" not in columns:
                conn.execute("ALTER TABLE jobs ADD COLUMN kind TEXT NOT NULL DEFAULT 'metric'")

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

    def create(self, title, *, enqueue=False, job_kind="metric", source=None, await_instruction=False):
        if not isinstance(title, str) or not title.strip() or len(title) > 200:
            raise RequestError(400, "title must contain 1–200 characters")
        task = {"id": uuid4().hex, "title": title.strip(), "status": "ready",
                "revision": 1, "created_at": now()}
        with self.connection(write=True) as conn:
            if source:
                prior = conn.execute("""
                    SELECT * FROM demand_sources WHERE system=? AND demand_id=? AND version=?
                """, (source["system"], source["demand_id"], source["version"])).fetchone()
                if prior:
                    if (prior["title"], prior["requirement"], json.loads(prior["images"])) != (
                        source["title"], source["requirement"], source["images"]
                    ):
                        raise RequestError(409, "同一需求版本已导入，内容不同。请核对需求系统的版本。")
                    return {**self._task(conn, prior["task_id"]), "reused": True}
            conn.execute("INSERT INTO tasks VALUES (:id, :title, :status, :revision, :created_at)", task)
            self._event(conn, task, "created", {})
            if enqueue:
                status = "queued"
                if await_instruction and job_kind != "classify_demand":
                    status = "awaiting_instruction" if job_kind == "report_investigation" else "needs_input"
                message = ""
                if status == "awaiting_instruction":
                    message = "收到图文需求。点击「开始调查」后，Harness 才会执行只读调查。"
                elif status == "needs_input":
                    message = "收到新需求。请回复是否按这项需求开工，也可以补充范围。"
                conn.execute("INSERT INTO jobs VALUES (?, ?, ?, ?)", (task["id"], status, message, job_kind))
            if await_instruction:
                self._mobile_notice(conn, task["id"], task["revision"], "new_request")
            if source:
                if job_kind == "classify_demand":
                    conn.execute("INSERT INTO demand_routing (task_id) VALUES (?)", (task["id"],))
                conn.execute("""
                    INSERT INTO demand_sources (task_id, system, demand_id, version, title, requirement, images)
                    VALUES (:task_id, :system, :demand_id, :version, :title, :requirement, :images)
                """, {**source, "task_id": task["id"], "images": encode(source["images"])})
        return task

    def import_demand(self, snapshot, *, await_instruction=False, investigation_enabled=False, routing=False):
        fields = {"schema", "system", "demand_id", "version", "title", "requirement"}
        if not isinstance(snapshot, dict) or snapshot.get("system") != "demand_intake":
            raise RequestError(400, "请选择需求系统导出的需求文件。")
        schema = snapshot.get("schema")
        is_image = schema == "team-harness-demand-v2"
        if set(snapshot) != (fields | {"images"} if is_image else fields) or (
            not is_image and schema != "team-harness-demand-v1"
        ):
            raise RequestError(400, "不支持的需求系统交接格式。")
        if is_image and not (investigation_enabled or routing):
            raise RequestError(503, "图片调查未配置。")
        try:
            images = validate_images(snapshot["images"]) if is_image else []
        except ValueError as error:
            raise RequestError(400, str(error)) from error
        demand_id, version = snapshot["demand_id"], snapshot["version"]
        title, requirement = snapshot["title"], snapshot["requirement"]
        if (
            not isinstance(demand_id, str) or not re.fullmatch(r"TASK-[A-Za-z0-9]{1,64}", demand_id)
            or type(version) is not int or not 1 <= version <= 2_147_483_647
            or not isinstance(title, str) or not 1 <= len(title.strip()) <= 200
            or not isinstance(requirement, str) or not 1 <= len(requirement.strip()) <= 4000
        ):
            raise RequestError(400, "需求文件缺少有效编号、版本、标题或原文。")
        source = {**snapshot, "title": title.strip(), "requirement": requirement.strip(), "images": images}
        kind = "classify_demand" if routing else ("report_investigation" if is_image else "development_demo")
        return self.create(source["title"], enqueue=True, job_kind=kind, source=source,
                           await_instruction=await_instruction)

    def list(self):
        with self.connection() as conn:
            return [dict(row) for row in conn.execute(
                "SELECT * FROM tasks ORDER BY created_at DESC, id DESC LIMIT 100"
            )]

    def detail(self, task_id):
        with self.connection() as conn:
            task = self._task(conn, task_id)
            job = conn.execute("SELECT status, message, kind FROM jobs WHERE task_id=?", (task_id,)).fetchone()
            if job:
                task["job"] = dict(job)
            source = conn.execute("SELECT system, demand_id, version, requirement, images FROM demand_sources WHERE task_id=?",
                                  (task_id,)).fetchone()
            if source:
                task["source"] = dict(source)
                task["source"]["images"] = image_metadata(json.loads(source["images"]))
            routing = self._routing(conn, task_id)
            if routing is not None:
                task["routing"] = routing
                task["model_attempts"] = [dict(row) for row in conn.execute(
                    "SELECT * FROM model_attempts WHERE task_id=? ORDER BY id", (task_id,)
                )]
            task["events"] = [
                {**dict(row), "detail": json.loads(row["detail"])}
                for row in conn.execute(
                    "SELECT revision, kind, recorded_at, detail FROM events WHERE task_id=? ORDER BY revision",
                    (task_id,),
                )
            ]
        return task

    def demand_image(self, task_id, index):
        with self.connection() as conn:
            source = conn.execute("SELECT images FROM demand_sources WHERE task_id=?", (task_id,)).fetchone()
        images = json.loads(source["images"]) if source else []
        if index >= len(images):
            raise RequestError(404, "找不到需求图片。")
        return images[index]

    def _routing(self, conn, task_id):
        row = conn.execute("SELECT classification, settings FROM demand_routing WHERE task_id=?", (task_id,)).fetchone()
        return {key: json.loads(row[key]) for key in row.keys()} if row else None

    def record_model(self, task, stage, provider, model, result, reason):
        with self.connection(write=True) as conn:
            conn.execute("""INSERT INTO model_attempts (task_id, revision, stage, provider, model, result, reason)
                            VALUES (?, ?, ?, ?, ?, ?, ?)""",
                         (task["id"], task["revision"], stage, provider, model, result, reason))

    def complete_classification(self, task, classification):
        with self.connection(write=True) as conn:
            task_id = task["id"]
            changed = conn.execute("UPDATE tasks SET revision=revision+1 WHERE id=? AND revision=?",
                                   (task_id, task["revision"]))
            if not changed.rowcount:
                raise RequestError(409, "分类期间任务已更新。")
            self._set_classification(conn, task_id, classification)
            current = self._task(conn, task_id)
            self._event(conn, current, "classify_demand", classification)
            if classification["category"] == "unclassified":
                self._notify_mobile_task(conn, task_id, "needs_input")

    def _set_classification(self, conn, task_id, classification):
        pending = classification["category"] == "unclassified"
        conn.execute("UPDATE demand_routing SET classification=? WHERE task_id=?",
                     (encode(classification), task_id))
        conn.execute("UPDATE jobs SET kind=?, status=?, message=? WHERE task_id=?", (
            "classify_demand" if pending else "report_investigation",
            "needs_input" if pending else "awaiting_instruction",
            (classification.get("question") or "请补充希望完成的动作和目标。") if pending
            else "已分类。点击「开始调查」执行只读调查。", task_id,
        ))

    def workbench_tasks(self):
        with self.connection() as conn:
            return [dict(row) for row in conn.execute("""
                SELECT tasks.*, jobs.status AS job_status, jobs.kind AS job_kind,
                       json_extract(demand_routing.classification, '$.category') AS category
                FROM tasks JOIN jobs ON jobs.task_id = tasks.id
                LEFT JOIN demand_routing ON demand_routing.task_id = tasks.id
                ORDER BY tasks.created_at DESC, tasks.id DESC LIMIT 100
            """)]

    def recover_jobs(self):
        with self.connection(write=True) as conn:
            conn.execute("""UPDATE jobs SET status='unknown', message='发布进程中断，请先只读核对。'
                            WHERE status='running' AND kind='report_publication'""")
            conn.execute("UPDATE jobs SET status='queued', message='' WHERE status='running'")

    def claim_job(self):
        with self.connection(write=True) as conn:
            row = conn.execute("""
                SELECT tasks.*, jobs.kind AS job_kind FROM jobs JOIN tasks ON tasks.id = jobs.task_id
                WHERE jobs.status='queued' ORDER BY tasks.created_at, tasks.id LIMIT 1
            """).fetchone()
            if row:
                conn.execute("UPDATE jobs SET status='running' WHERE task_id=?", (row["id"],))
                task = dict(row)
                task["routing"] = self._routing(conn, task["id"])
                if task["job_kind"] in ("development_demo", "report_investigation", "classify_demand"):
                    source = conn.execute("SELECT requirement, images FROM demand_sources WHERE task_id=?", (task["id"],)).fetchone()
                    if source:
                        task["request_text"] = source["requirement"]
                        task["images"] = json.loads(source["images"])
                    task["clarifications"] = [
                        json.loads(event["detail"]) for event in conn.execute(
                            "SELECT detail FROM events WHERE task_id=? AND kind='clarify' ORDER BY revision",
                            (task["id"],),
                        )
                    ]
                if task["job_kind"] in ("report_delivery", "report_delivery_live"):
                    row = conn.execute("""
                        SELECT detail FROM events WHERE task_id=? AND kind='investigation_run'
                        ORDER BY revision DESC LIMIT 1
                    """, (task["id"],)).fetchone()
                    task["plan"] = json.loads(row["detail"]) if row else None
                if task["job_kind"] in ("release_rehearsal", "report_publication", "publication_verify"):
                    for key, event in (("plan", "investigation_run"), ("delivery", "report_delivery"),
                                       ("approved", "approve_release_rehearsal"),
                                       ("rehearsal", "release_rehearsal"), ("publication", "approve_publication")):
                        row = self._latest_event(conn, task["id"], event)
                        task[key] = json.loads(row["detail"]) if row else None
                return task
        return None

    def formal_release_candidate(self, task_id, projects):
        with self.connection() as conn:
            task = self._task(conn, task_id)
            return self._formal_candidate(conn, task, projects)

    def _formal_candidate(self, conn, task, projects):
        from .report_publication import publication_candidate
        job = conn.execute("SELECT kind,status FROM jobs WHERE task_id=?", (task["id"],)).fetchone()
        plan = self._latest_event(conn, task["id"], "investigation_run")
        rehearsal = self._latest_event(conn, task["id"], "release_rehearsal")
        if (task["status"] != "accepted" or not job or (job["kind"], job["status"]) != ("release_rehearsal", "done")
                or not plan or not rehearsal or self._latest_event(conn, task["id"], "approve_publication")):
            return None
        project_id = json.loads(plan["detail"]).get("project")
        project = next((item for item in projects if item["id"] == project_id), None)
        return publication_candidate(project, json.loads(rehearsal["detail"]), rehearsal["revision"]) if project else None

    def publication_receipt(self, task_id, revision, evidence, *, verify=False):
        event = "publication_verify" if verify else "publication_run"
        job_status = "done" if evidence["status"] in ("verified", "deployed") else "unknown"
        with self.connection(write=True) as conn:
            task = self._task(conn, task_id)
            job = conn.execute("SELECT kind,status FROM jobs WHERE task_id=?", (task_id,)).fetchone()
            expected = "publication_verify" if verify else "report_publication"
            if task["revision"] != revision or not job or (job["kind"], job["status"]) != (expected, "running"):
                raise RequestError(409, "发布或核验状态已变化。")
            task.update(status="published" if evidence["status"] == "verified" else "release_pending",
                        revision=revision + 1)
            conn.execute("UPDATE tasks SET status=?,revision=? WHERE id=?",
                         (task["status"], task["revision"], task_id))
            self._event(conn, task, event, evidence)
            conn.execute("UPDATE jobs SET status=?, message='' WHERE task_id=?", (job_status, task_id))
            self._notify_mobile_task(conn, task_id, "delivery_ready" if job_status == "done" else "needs_input")

    def release_candidate(self, task_id):
        from .release_rehearsal import candidate
        with self.connection() as conn:
            task = self._task(conn, task_id)
            job = conn.execute("SELECT kind,status FROM jobs WHERE task_id=?", (task_id,)).fetchone()
            row = self._latest_event(conn, task_id, "report_delivery")
        if not job or not row or (
            (task["status"], job["kind"], job["status"]) not in (
                ("accepted", "report_delivery_live", "done"), ("ready", "release_rehearsal", "failed"),
            )
        ):
            return None
        return candidate(json.loads(row["detail"]), row["revision"])

    def _latest_event(self, conn, task_id, kind):
        return conn.execute("""
            SELECT revision,detail FROM events WHERE task_id=? AND kind=? ORDER BY revision DESC LIMIT 1
        """, (task_id, kind)).fetchone()

    def complete_release_rehearsal(self, task_id, revision, evidence):
        with self.connection(write=True) as conn:
            task = self._task(conn, task_id)
            job = conn.execute("SELECT kind,status FROM jobs WHERE task_id=?", (task_id,)).fetchone()
            if task["revision"] != revision or task["status"] != "ready" or not job or (
                job["kind"], job["status"]
            ) != ("release_rehearsal", "running"):
                raise RequestError(409, "发版演练任务已变化。")
            task.update(revision=revision + 1, status="accepted")
            conn.execute("UPDATE tasks SET status=?,revision=? WHERE id=?",
                         (task["status"], task["revision"], task_id))
            self._event(conn, task, "release_rehearsal", evidence)
            conn.execute("UPDATE jobs SET status='done', message='' WHERE task_id=?", (task_id,))
            self._notify_mobile_task(conn, task_id, "delivery_ready")

    def finish_job(self, task_id, status, message=""):
        with self.connection(write=True) as conn:
            updated = conn.execute("UPDATE jobs SET status=?, message=? WHERE task_id=? AND status='running'",
                                   (status, message, task_id))
            if updated.rowcount and status in ("needs_input", "failed"):
                self._notify_mobile_task(conn, task_id, status)

    def complete_development(self, task_id, revision, evidence, *, investigation=False):
        kind = "report_investigation" if investigation else "development_demo"
        with self.connection(write=True) as conn:
            task = self._task(conn, task_id)
            job = conn.execute("SELECT status, kind FROM jobs WHERE task_id=?", (task_id,)).fetchone()
            if (task["status"], task["revision"]) != ("ready", revision) or not job or (
                job["status"], job["kind"]
            ) != ("running", kind):
                raise RequestError(409, "development task is no longer eligible")
            task.update(status="awaiting_review", revision=revision + 1)
            conn.execute("UPDATE tasks SET status=?, revision=? WHERE id=?",
                         (task["status"], task["revision"], task_id))
            self._event(conn, task, "investigation_run" if investigation else "development_run", evidence)
            conn.execute("UPDATE jobs SET status='done', message='' WHERE task_id=?", (task_id,))
            self._notify_mobile_task(conn, task_id, "delivery_ready")

    def report_preview(self, task_id):
        with self.connection() as conn:
            row = conn.execute("""
                SELECT image FROM report_review_previews WHERE task_id=? ORDER BY revision DESC LIMIT 1
            """, (task_id,)).fetchone()
            if row is None:
                row = conn.execute("SELECT image FROM report_previews WHERE task_id=?", (task_id,)).fetchone()
        if row is None:
            raise RequestError(404, "报告预览尚未生成。")
        return row["image"]

    def complete_report_delivery(self, task_id, revision, evidence, image):
        if len(image) > 4 * 1024 * 1024 or not image.startswith(b"\x89PNG\r\n\x1a\n"):
            raise ValueError("报表预览不是大小合规的 PNG。")
        with self.connection(write=True) as conn:
            task = self._task(conn, task_id)
            job = conn.execute("SELECT kind, status FROM jobs WHERE task_id=?", (task_id,)).fetchone()
            if (task["status"], task["revision"]) != ("ready", revision) or not job or (
                job["status"] != "running" or job["kind"] not in ("report_delivery", "report_delivery_live")
            ):
                raise RequestError(409, "开发任务已变化。")
            task.update(status="awaiting_review", revision=revision + 1)
            conn.execute("INSERT INTO report_review_previews VALUES (?, ?, ?)", (task_id, task["revision"], image))
            conn.execute("UPDATE tasks SET status=?,revision=? WHERE id=?",
                         (task["status"], task["revision"], task_id))
            self._event(conn, task, "report_delivery", evidence)
            conn.execute("UPDATE jobs SET status='done', message='' WHERE task_id=?", (task_id,))
            self._notify_mobile_task(conn, task_id, "delivery_ready")

    def pause_investigation(self, task_id, revision, evidence):
        with self.connection(write=True) as conn:
            task = self._task(conn, task_id)
            if (task["status"], task["revision"]) != ("ready", revision):
                raise RequestError(409, "调查任务已变化。")
            updated = conn.execute("""
                UPDATE jobs SET status='needs_input', message=?
                WHERE task_id=? AND kind='report_investigation' AND status='running'
            """, (evidence["question"], task_id))
            if not updated.rowcount:
                raise RequestError(409, "调查任务已变化。")
            task["revision"] += 1
            conn.execute("UPDATE tasks SET revision=? WHERE id=?", (task["revision"], task_id))
            self._event(conn, task, "investigation_pending", evidence)
            self._notify_mobile_task(conn, task_id, "needs_input")

    def _mobile_notice(self, conn, task_id, revision, kind):
        conn.execute("INSERT OR IGNORE INTO mobile_notices (task_id, revision, kind, created_at, apns_delivery) VALUES (?, ?, ?, ?, CASE WHEN EXISTS (SELECT 1 FROM ios_device) THEN 'pending' ELSE 'skipped' END)",
                     (task_id, revision, kind, now()))

    def _notify_mobile_task(self, conn, task_id, kind):
        enrolled = conn.execute(
            "SELECT 1 FROM mobile_notices WHERE task_id=? AND kind='new_request'", (task_id,),
        ).fetchone()
        if enrolled or conn.execute("SELECT 1 FROM ios_device WHERE id=1").fetchone():
            self._mobile_notice(conn, task_id, self._task(conn, task_id)["revision"], kind)

    def mobile_notices(self):
        with self.connection() as conn:
            return [dict(row) for row in conn.execute("""
                SELECT n.*, t.title, json_extract(r.classification, '$.category') AS category
                FROM mobile_notices n JOIN tasks t ON n.task_id = t.id
                LEFT JOIN demand_routing r ON r.task_id = t.id
                ORDER BY n.id DESC LIMIT 50
            """)]

    def register_ios_device(self, token):
        with self.connection(write=True) as conn:
            previous = conn.execute("SELECT token FROM ios_device WHERE id=1").fetchone()
            if previous and previous["token"] != token:
                conn.execute("UPDATE mobile_notices SET apns_delivery='skipped' WHERE apns_delivery IN ('pending','retry','sending')")
            conn.execute("INSERT OR REPLACE INTO ios_device VALUES (1, ?)", (token,))

    def revoke_ios_device(self, token=None):
        with self.connection(write=True) as conn:
            deleted = conn.execute("DELETE FROM ios_device WHERE id=1 AND (? IS NULL OR token=?)",
                                   (token, token))
            if deleted.rowcount:
                conn.execute("UPDATE mobile_notices SET apns_delivery='skipped' WHERE apns_delivery IN ('pending','retry','sending')")

    def recover_apns(self):
        with self.connection(write=True) as conn:
            conn.execute("UPDATE mobile_notices SET apns_delivery='unknown' WHERE apns_delivery='sending'")

    def claim_apns(self):
        with self.connection(write=True) as conn:
            device = conn.execute("SELECT token FROM ios_device WHERE id=1").fetchone()
            if not device:
                return None
            notice = conn.execute("""
                SELECT * FROM mobile_notices WHERE apns_delivery='pending'
                   OR (apns_delivery='retry' AND apns_after <= CURRENT_TIMESTAMP)
                ORDER BY id LIMIT 1
            """).fetchone()
            if notice:
                conn.execute("""
                    UPDATE mobile_notices SET apns_delivery='sending', apns_attempts=apns_attempts+1
                    WHERE id=?
                """, (notice["id"],))
                return {**dict(notice), "apns_attempts": notice["apns_attempts"] + 1}, device["token"]
        return None

    def finish_apns(self, notice_id, state, *, attempt):
        with self.connection(write=True) as conn:
            conn.execute("""
                UPDATE mobile_notices SET apns_delivery=?, apns_after=datetime('now', ?)
                WHERE id=? AND apns_delivery='sending'
            """, (state, f"+{30 * attempt} seconds", notice_id))

    def save_mobile_subscription(self, subscription):
        with self.connection(write=True) as conn:
            conn.execute("INSERT OR REPLACE INTO mobile_subscription VALUES (1, ?)", (encode(subscription),))

    def recover_push(self):
        with self.connection(write=True) as conn:
            conn.execute("UPDATE mobile_notices SET delivery='unknown' WHERE delivery='sending'")

    def claim_push(self):
        with self.connection(write=True) as conn:
            subscription = conn.execute("SELECT details FROM mobile_subscription WHERE id=1").fetchone()
            if not subscription:
                return None
            notice = conn.execute("SELECT * FROM mobile_notices WHERE delivery='pending' ORDER BY id LIMIT 1").fetchone()
            if notice:
                conn.execute("UPDATE mobile_notices SET delivery='sending' WHERE id=?", (notice["id"],))
                return dict(notice), json.loads(subscription["details"])
        return None

    def finish_push(self, notice_id, state):
        with self.connection(write=True) as conn:
            conn.execute("UPDATE mobile_notices SET delivery=? WHERE id=? AND delivery='sending'",
                         (state, notice_id))

    def command(self, task_id, request, *, metric_evidence=None, report_delivery=False, real_preview=False, release_rehearsal=False, publication_projects=()):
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
            elif kind in ("set_classification", "set_model"):
                routing = self._routing(conn, task_id)
                job = conn.execute("SELECT kind,status FROM jobs WHERE task_id=?", (task_id,)).fetchone()
                if not job or job["status"] in ("queued", "running"):
                    raise RequestError(409, "请等待本次执行结束。")
                if routing is None:
                    if not conn.execute("SELECT 1 FROM demand_sources WHERE task_id=?", (task_id,)).fetchone():
                        raise RequestError(409, "仅支持需求系统任务。")
                    conn.execute("INSERT INTO demand_routing (task_id) VALUES (?)", (task_id,))
                if kind == "set_model":
                    provider, fallback = request.get("provider"), request.get("fallback")
                    if provider not in ("codex", "deepseek") or type(fallback) is not bool:
                        raise RequestError(400, "请选择模型和兜底设置。")
                    detail = {"provider": provider, "fallback": fallback}
                    conn.execute("UPDATE demand_routing SET settings=? WHERE task_id=?", (encode(detail), task_id))
                else:
                    category = request.get("category")
                    if not isinstance(category, str) or category not in CATEGORIES:
                        raise RequestError(400, "请选择有效的任务分类。")
                    detail = {"category": category, "subtype": "", "reason": "人工分类", "question": ""}
                    if task["status"] == "ready" and job["kind"] in ("report_investigation", "classify_demand", "development_demo"):
                        self._set_classification(conn, task_id, detail)
                    else:
                        conn.execute("UPDATE demand_routing SET classification=? WHERE task_id=?", (encode(detail), task_id))
                status = task["status"]
            elif kind == "start_investigation":
                updated = conn.execute("""
                    UPDATE jobs SET status='queued', message=''
                    WHERE task_id=? AND kind='report_investigation' AND status IN ('awaiting_instruction','failed')
                """, (task_id,))
                if task["status"] != "ready" or not updated.rowcount:
                    raise RequestError(409, "任务当前不等待调查指令。")
                status, detail = "ready", {"scope": "read_only"}
            elif kind == "start_development":
                if not report_delivery:
                    raise RequestError(503, "此服务尚未配置日报开发预览。")
                job = conn.execute("SELECT kind, status FROM jobs WHERE task_id=?", (task_id,)).fetchone()
                current = (job["kind"], job["status"]) if job else None
                is_plan = current == ("report_investigation", "done") and task["status"] in ("accepted", "awaiting_review")
                is_retry = current == ("report_delivery", "failed") and task["status"] == "ready"
                plan_row = conn.execute("""
                    SELECT revision,detail FROM events WHERE task_id=? AND kind='investigation_run'
                    ORDER BY revision DESC LIMIT 1
                """, (task_id,)).fetchone()
                from .report_delivery import supported_plan
                if not (is_plan or is_retry) or not plan_row or not supported_plan(json.loads(plan_row["detail"])):
                    raise RequestError(409, "该任务没有可用于开发的受支持调查计划。")
                conn.execute("""
                    UPDATE jobs SET kind='report_delivery', status='queued', message='' WHERE task_id=?
                """, (task_id,))
                status, detail = "ready", {"plan_revision": plan_row["revision"], "scope": "isolated_preview"}
            elif kind == "start_real_preview":
                if not real_preview:
                    raise RequestError(503, "请先在服务端录入 demo_metrics 只读连接。")
                job = conn.execute("SELECT kind, status FROM jobs WHERE task_id=?", (task_id,)).fetchone()
                current = (job["kind"], job["status"]) if job else None
                previous = conn.execute("""
                    SELECT revision,detail FROM events WHERE task_id=? AND kind='report_delivery'
                    ORDER BY revision DESC LIMIT 1
                """, (task_id,)).fetchone()
                accepted_fixture = current == ("report_delivery", "done") and task["status"] == "accepted"
                retry = current == ("report_delivery_live", "failed") and task["status"] == "ready"
                if not (accepted_fixture or retry) or not previous or json.loads(previous["detail"]).get("data_mode") != "fixture":
                    raise RequestError(409, "请先接受合成预览，才能请求真实数据复验。")
                conn.execute("""
                    UPDATE jobs SET kind='report_delivery_live', status='queued', message='' WHERE task_id=?
                """, (task_id,))
                status, detail = "ready", {"fixture_revision": previous["revision"], "scope": "live_read_only_preview"}
            elif kind == "approve_release_rehearsal":
                from .release_rehearsal import candidate
                if not release_rehearsal:
                    raise RequestError(503, "发版演练未启用。")
                job = conn.execute("SELECT kind,status FROM jobs WHERE task_id=?", (task_id,)).fetchone()
                current = (task["status"], job["kind"], job["status"]) if job else None
                row = self._latest_event(conn, task_id, "report_delivery")
                verified = candidate(json.loads(row["detail"]), row["revision"]) if row else None
                if (current not in (("accepted", "report_delivery_live", "done"),
                                    ("ready", "release_rehearsal", "failed"))
                        or not verified or request.get("candidate_id") != verified["id"]):
                    raise RequestError(409, "可审批版本已变化，请刷新任务。")
                conn.execute("UPDATE jobs SET kind='release_rehearsal',status='queued',message='' WHERE task_id=?",
                             (task_id,))
                status, detail = "ready", verified
            elif kind == "approve_publication":
                try:
                    approved = self._formal_candidate(conn, task, publication_projects)
                except (ValueError, OSError) as error:
                    raise RequestError(409, "正式发布配置不可用。") from error
                if not approved or approved["id"] != request.get("candidate_id"):
                    raise RequestError(409, "正式发布路线或候选版本已变化。")
                conn.execute("UPDATE jobs SET kind='report_publication',status='queued',message='' WHERE task_id=?",
                             (task_id,))
                status, detail = "release_pending", approved
            elif kind == "verify_publication":
                approved = self._latest_event(conn, task_id, "approve_publication")
                job = conn.execute("SELECT kind,status FROM jobs WHERE task_id=?", (task_id,)).fetchone()
                if (not approved or not job or job["kind"] not in ("report_publication", "publication_verify")
                        or job["status"] not in ("done", "unknown") or task["status"] != "release_pending"):
                    raise RequestError(409, "任务当前不等待上线核验。")
                conn.execute("UPDATE jobs SET kind='publication_verify',status='queued',message='' WHERE task_id=?",
                             (task_id,))
                status, detail = "release_pending", {"operation_id": json.loads(approved["detail"])["id"]}
            elif kind == "clarify":
                answer = request.get("answer")
                if not isinstance(answer, str) or not answer.strip() or len(answer) > 400:
                    raise RequestError(400, "请填写 1–400 字的需求补充。")
                job = conn.execute("SELECT status, kind, message FROM jobs WHERE task_id=?", (task_id,)).fetchone()
                if (task["status"] != "ready" or not job or job["status"] != "needs_input"
                        or job["kind"] not in ("development_demo", "report_investigation", "classify_demand")):
                    raise RequestError(409, "任务当前不等待开发需求补充。")
                status = "ready"
                detail = {"question": job["message"], "answer": answer.strip()}
                conn.execute("UPDATE jobs SET status='queued', message='' WHERE task_id=?", (task_id,))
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
                self._notify_mobile_task(conn, task_id, "delivery_ready")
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
