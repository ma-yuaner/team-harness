import io
import json
import os
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from team_harness.report import ReportError, read_report
from team_harness.store import RequestError, Store


class JsonResponse(io.BytesIO):
    headers = Message()
    headers["Content-Type"] = "application/json"


class ReportTest(TestCase):
    def test_https_request_and_missing_credential(self):
        endpoint = "https://reports.example.com/api/v1/analysis/comprehensive"
        with patch.dict(os.environ, {"HARNESS_REPORT_URL": endpoint}, clear=True):
            with self.assertRaises(ReportError) as error:
                read_report({"date": "2026-12-05"})
            self.assertEqual(error.exception.status, 503)
        with patch.dict(os.environ, {"HARNESS_REPORT_URL": endpoint, "HARNESS_REPORT_BEARER": "test-token"}, clear=True):
            with patch("team_harness.report.build_opener") as opener:
                opener.return_value.open.return_value = JsonResponse(b'{"tickets": 12}')
                self.assertEqual(read_report({"date": "2026-12-05"}), {"tickets": 12})
                request = opener.return_value.open.call_args.args[0]
                url = urlparse(request.full_url)
                self.assertEqual((url.scheme, url.hostname), ("https", "reports.example.com"))
                self.assertEqual(json.loads(parse_qs(url.query)["platform"][0]), ["CTRIP", "携程"])
                self.assertEqual(request.get_header("Authorization"), "Bearer test-token")

    def test_report_payload_is_transient_and_replay_skips_upstream(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / "tasks.sqlite3"
            store = Store(database)
            task = store.create("Report")
            request = {"kind": "run_tool", "key": "report-1", "revision": 1,
                       "tool": "ctrip_daily_report", "arguments": {"date": "2026-12-05"}}
            with patch("team_harness.store.read_report") as fetch:
                fetch.side_effect = ReportError(502, "upstream rejected session")
                with self.assertRaises(RequestError):
                    store.command(task["id"], request)
                self.assertEqual(store.detail(task["id"])["status"], "ready")
                fetch.side_effect = None
                fetch.return_value = {"marker": "private-report-payload"}
                receipt = store.command(task["id"], request)
                replay = store.command(task["id"], request)
                self.assertEqual(fetch.call_count, 2)
                self.assertEqual(receipt["report"], fetch.return_value)
                self.assertNotIn("report", replay)
                self.assertEqual(replay["task"]["status"], "awaiting_review")
                self.assertNotIn(b"private-report-payload", database.read_bytes())
