"""Authenticated HTTP adapter."""

import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sqlite3

from .data_sources import QUERY_TOOL, catalog
from .report import REPORT_TOOL, ReportError
from .store import RequestError, encode
from .tools import TOOLS


ASSETS = {
    "/workbench": ("workbench.html", "text/html; charset=utf-8"),
    "/workbench.css": ("workbench.css", "text/css; charset=utf-8"),
    "/workbench.js": ("workbench.js", "text/javascript; charset=utf-8"),
}


def make_server(host, port, token, store, workbench=None):
    expected = ("Bearer " + token).encode()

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
            self.send_header("Content-Security-Policy", "default-src 'self'; object-src 'none'; frame-ancestors 'none'")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def payload(self):
            length = self.headers.get("Content-Length", "")
            if not length.isascii() or not length.isdecimal() or len(length) > 5 or int(length) > 32768:
                raise RequestError(400, "valid content length up to 32768 bytes required")
            try:
                obj = json.loads(self.rfile.read(int(length)))
                if not isinstance(obj, dict):
                    raise ValueError
                encode(obj)
            except (ValueError, UnicodeError, RecursionError) as error:
                raise RequestError(400, "valid JSON object required") from error
            return obj

        def route(self, method):
            if method == "GET" and self.path == "/health":
                return self.respond(200, {"status": "ok"})
            if method == "GET" and self.path in ASSETS:
                filename, media_type = ASSETS[self.path]
                body = (Path(__file__).with_name("web") / filename).read_bytes()
                return self.send_body(200, body, media_type)
            authorization = self.headers.get("Authorization", "").encode()
            if not hmac.compare_digest(authorization, expected):
                return self.respond(401, {"error": "authorization required"})
            if method == "GET" and self.path == "/tools":
                return self.respond(200, {"tools": sorted([*TOOLS, REPORT_TOOL["name"], *([QUERY_TOOL["name"]] if catalog() else [])])})
            if method == "GET" and self.path == "/data-catalog":
                return self.respond(200, {"sources": catalog()})
            if self.path == "/workbench/tasks":
                if method == "POST":
                    if workbench is None:
                        raise RequestError(503, "任务执行未启用，请检查服务端模型和结果留存配置。")
                    return self.respond(202, workbench.submit(self.payload().get("question")))
                return self.respond(200, {"tasks": store.workbench_tasks()})
            if self.path == "/tasks":
                if method == "POST":
                    return self.respond(201, store.create(self.payload().get("title")))
                return self.respond(200, {"tasks": store.list()})
            match = re.fullmatch(r"/tasks/([0-9a-f]{32})(/commands)?", self.path)
            if match and method == "GET" and not match[2]:
                return self.respond(200, store.detail(match[1]))
            if match and method == "POST" and match[2]:
                return self.respond(200, store.command(match[1], self.payload()))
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

    return ThreadingHTTPServer((host, port), Handler)
