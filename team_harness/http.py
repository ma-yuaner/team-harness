"""Authenticated HTTP adapter."""

import base64
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sqlite3

from .chat import chat
from .demand_images import MAX_SNAPSHOT
from .demand_routing import CATEGORIES, models
from .data_sources import QUERY_TOOL, catalog
from .mobile import NOTICE_LABELS, validate_subscription
from .report import REPORT_TOOL, ReportError
from .report_delivery import live_available, supported_plan
from .store import RequestError, encode
from .tools import TOOLS


ASSETS = {
    "/workbench": ("workbench.html", "text/html; charset=utf-8"),
    "/workbench.css": ("workbench.css", "text/css; charset=utf-8"),
    "/workbench.js": ("workbench.js", "text/javascript; charset=utf-8"),
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json"),
    "/mobile-worker.js": ("mobile-worker.js", "text/javascript; charset=utf-8"),
    "/harness-icon.png": ("harness-icon.png", "image/png"),
}


def make_server(host, port, token, store, workbench=None, mobile_push=None, *, apns=None):
    expected = ("Bearer " + token).encode()
    ingress_token = os.getenv("HARNESS_DEMAND_INGRESS_TOKEN")
    if ingress_token and (not re.fullmatch(r"[A-Za-z0-9]{32,}", ingress_token) or ingress_token == token):
        raise ValueError("set a separate ingress token of at least 32 characters")
    ingress = ("Bearer " + ingress_token).encode() if ingress_token else None
    ios_token = os.getenv("HARNESS_IOS_TOKEN", "")
    if ios_token and (not re.fullmatch(r"[A-Za-z0-9]{32,}", ios_token) or ios_token in (token, ingress_token)):
        raise ValueError("set an independent HARNESS_IOS_TOKEN with at least 32 ASCII letters or digits")
    ios_auth = ("Bearer " + ios_token).encode() if ios_token else None

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(10)

        def respond(self, status, value):
            self.send_body(status, encode(value).encode(), "application/json; charset=utf-8")

        def send_body(self, status, body, media_type):
            self.send_response(status)
            self.send_header("Content-Type", media_type)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' blob:; object-src 'none'; frame-ancestors 'none'")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def payload(self, limit=32768):
            length = self.headers.get("Content-Length", "")
            if not length.isascii() or not length.isdecimal() or len(length) > len(str(limit)) or int(length) > limit:
                raise RequestError(400, f"valid content length up to {limit} bytes required")
            try:
                obj = json.loads(self.rfile.read(int(length)))
                if not isinstance(obj, dict):
                    raise ValueError
                encode(obj)
            except (ValueError, UnicodeError, RecursionError) as error:
                raise RequestError(400, "valid JSON object required") from error
            return obj

        def task_detail(self, task_id):
            task = store.detail(task_id)
            if task.get("source") and workbench and workbench.demand_routing:
                task["model_options"] = models()
                task["categories"] = CATEGORIES
            plan = next((event["detail"] for event in reversed(task["events"])
                         if event["kind"] == "investigation_run"), None)
            task["can_develop"] = bool(workbench and workbench.report_delivery_mode and supported_plan(plan))
            task["real_preview_ready"] = bool(task["can_develop"] and live_available())
            task["release_candidate"] = (store.release_candidate(task_id) if workbench and
                                         workbench.release_rehearsal else None)
            try:
                task["publication_candidate"] = store.formal_release_candidate(
                    task_id, workbench.report_projects or []
                ) if workbench else None
            except (ValueError, OSError):
                task["publication_candidate"] = None
            task["can_verify_publication"] = task["status"] == "release_pending" and task.get("job", {}).get(
                "status"
            ) in ("done", "unknown")
            return task

        def task_command(self, task_id, request):
            if request.get("kind") in ("set_model", "set_classification") and not (workbench and workbench.demand_routing):
                raise RequestError(503, "V7 来件分类与模型切换尚未启用。")
            enabled = bool(workbench and workbench.report_delivery_mode)
            return store.command(task_id, request, report_delivery=enabled,
                                 real_preview=enabled and live_available(),
                                 release_rehearsal=bool(workbench and workbench.release_rehearsal),
                                 publication_projects=(workbench.report_projects or []) if workbench else ())

        def route(self, method):
            if method == "GET" and self.path == "/health":
                return self.respond(200, {"status": "ok"})
            asset_path = self.path.partition("?")[0]
            if method == "GET" and asset_path in ASSETS:
                filename, media_type = ASSETS[asset_path]
                body = (Path(__file__).with_name("web") / filename).read_bytes()
                return self.send_body(200, body, media_type)
            authorization = self.headers.get("Authorization", "").encode()
            if method == "POST" and self.path == "/inbox/demand":
                if ingress is None or workbench is None:
                    raise RequestError(503, "需求接收入口未启用。")
                if not hmac.compare_digest(authorization, ingress):
                    raise RequestError(401, "authorization required")
                task = workbench.import_demand(self.payload(MAX_SNAPSHOT), await_instruction=True)
                return self.respond(200 if task.get("reused") else 202, {"id": task["id"], "reused": bool(task.get("reused"))})
            if self.path.startswith("/ios/"):
                return self.route_ios(method, authorization)
            if not hmac.compare_digest(authorization, expected):
                return self.respond(401, {"error": "authorization required"})
            if method == "GET" and self.path == "/tools":
                return self.respond(200, {"tools": sorted([*TOOLS, REPORT_TOOL["name"], *([QUERY_TOOL["name"]] if catalog() else [])])})
            if method == "GET" and self.path == "/data-catalog":
                return self.respond(200, {"sources": catalog()})
            if method == "POST" and self.path == "/workbench/ios/revoke":
                store.revoke_ios_device()
                return self.respond(200, {"status": "removed"})
            if method == "GET" and self.path == "/workbench/notices":
                items = [{**notice, "label": NOTICE_LABELS[notice["kind"]]} for notice in store.mobile_notices()]
                return self.respond(200, {"items": items, "push_public_key": mobile_push.public_key if mobile_push else None})
            if method == "POST" and self.path == "/workbench/push-subscription":
                if mobile_push is None:
                    raise RequestError(503, "服务端尚未配置 Web Push。")
                store.save_mobile_subscription(validate_subscription(self.payload()))
                return self.respond(200, {"status": "subscribed"})
            if method == "POST" and self.path == "/workbench/chat":
                if workbench is None:
                    raise RequestError(503, "对话尚未启用。")
                payload = self.payload()
                return self.respond(200, chat(workbench, payload.get("message"), payload.get("history", [])))
            if method == "POST" and self.path == "/workbench/import":
                if workbench is None:
                    raise RequestError(503, "开发演练未启用。")
                task = workbench.import_demand(self.payload(MAX_SNAPSHOT))
                return self.respond(200 if task.get("reused") else 202, task)
            if self.path == "/workbench/tasks":
                if method == "POST":
                    if workbench is None:
                        raise RequestError(503, "任务执行未启用，请检查服务端模型和结果留存配置。")
                    payload = self.payload()
                    return self.respond(202, workbench.submit(payload.get("question"), payload.get("kind", "metric")))
                return self.respond(200, {"tasks": store.workbench_tasks()})
            if self.path == "/tasks":
                if method == "POST":
                    return self.respond(201, store.create(self.payload().get("title")))
                return self.respond(200, {"tasks": store.list()})
            preview = re.fullmatch(r"/tasks/([0-9a-f]{32})/preview", self.path)
            if preview and method == "GET":
                return self.send_body(200, store.report_preview(preview[1]), "image/png")
            image = re.fullmatch(r"/tasks/([0-9a-f]{32})/images/([0-9])", self.path)
            if image and method == "GET":
                record = store.demand_image(image[1], int(image[2]))
                return self.send_body(200, base64.b64decode(record["body"]), record["media_type"])
            match = re.fullmatch(r"/tasks/([0-9a-f]{32})(/commands)?", self.path)
            if match and method == "GET" and not match[2]:
                return self.respond(200, self.task_detail(match[1]))
            if match and method == "POST" and match[2]:
                return self.respond(200, self.task_command(match[1], self.payload()))
            return self.respond(404, {"error": "not found"})

        def route_ios(self, method, authorization):
            if ios_auth is None:
                raise RequestError(503, "原生手机入口未启用。")
            if not hmac.compare_digest(authorization, ios_auth):
                raise RequestError(401, "手机凭据无效。")
            if method == "GET" and self.path == "/ios/notices":
                items = [{**item, "label": NOTICE_LABELS[item["kind"]]} for item in store.mobile_notices()]
                return self.respond(200, {"items": items})
            if method == "POST" and self.path == "/ios/device":
                body = self.payload(2048)
                device = body.get("device_token")
                if set(body) != {"device_token"} or not isinstance(device, str) or not re.fullmatch(
                    r"(?:[a-f0-9]{2}){1,256}", device
                ):
                    raise RequestError(400, "APNs 设备令牌无效。")
                if apns is False:
                    raise RequestError(503, "服务端未启用 APNs 推送。")
                store.register_ios_device(device)
                return self.respond(200, {"status": "registered"})
            if method == "DELETE" and self.path == "/ios/device":
                body = self.payload(2048)
                device = body.get("device_token")
                if not isinstance(device, str) or not re.fullmatch(r"(?:[a-f0-9]{2}){1,256}", device):
                    raise RequestError(400, "APNs 设备令牌无效。")
                store.revoke_ios_device(device)
                return self.respond(200, {"status": "removed"})
            match = re.fullmatch(r"/ios/tasks/([0-9a-f]{32})(/commands|/preview|/images/([0-9]))?", self.path)
            if match:
                task_id, suffix, image_index = match.groups()
                if method == "GET" and suffix is None:
                    return self.respond(200, self.task_detail(task_id))
                if method == "GET" and suffix == "/preview":
                    return self.send_body(200, store.report_preview(task_id), "image/png")
                if method == "GET" and image_index is not None:
                    item = store.demand_image(task_id, int(image_index))
                    return self.send_body(200, base64.b64decode(item["body"]), item["media_type"])
                if method == "POST" and suffix == "/commands":
                    request = self.payload(8192)
                    if request.get("kind") not in ("set_classification", "set_model", "start_investigation", "start_development", "start_real_preview", "approve_release_rehearsal", "approve_publication", "verify_publication", "clarify", "review"):
                        raise RequestError(403, "手机端仅支持调查、补充需求和验收。")
                    return self.respond(200, self.task_command(task_id, request))
            return self.respond(404, {"error": "not found"})

        def dispatch(self, method):
            try:
                self.route(method)
            except (RequestError, ReportError) as error:
                self.respond(error.status, {"error": str(error)})
            except sqlite3.Error:
                self.respond(503, {"error": "storage unavailable"})

        def do_GET(self):
            self.dispatch("GET")

        def do_POST(self):
            self.dispatch("POST")

        def do_DELETE(self):
            self.dispatch("DELETE")

    return ThreadingHTTPServer((host, port), Handler)
