"""Read-only adapter for the Ctrip comprehensive report."""

from datetime import date
import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


REPORT_TOOL = {
    "type": "function",
    "name": "ctrip_daily_report",
    "description": "Read the Ctrip (CTRIP/携程) comprehensive report for one explicit date.",
    "strict": True,
    "parameters": {
        "type": "object",
        "properties": {"date": {"type": "string", "description": "An explicit date in YYYY-MM-DD format"}},
        "required": ["date"],
        "additionalProperties": False,
    },
}


class ReportError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_report(arguments):
    if set(arguments) != {"date"} or not isinstance(arguments["date"], str):
        raise ReportError(400, "provide exactly one report date")
    day = arguments["date"]
    try:
        if date.fromisoformat(day).isoformat() != day:
            raise ValueError
    except ValueError as error:
        raise ReportError(400, "report date must be YYYY-MM-DD") from error

    endpoint = os.environ.get("HARNESS_REPORT_URL", "")
    try:
        url_parts = urlsplit(endpoint)
        valid_endpoint = (
            url_parts.scheme == "https" and url_parts.hostname and url_parts.path
            and not url_parts.username and not url_parts.password
            and not url_parts.query and not url_parts.fragment
        )
    except ValueError:
        valid_endpoint = False
    if not valid_endpoint:
        raise ReportError(503, "configure an HTTPS report URL without credentials or query parameters")

    token = os.environ.get("HARNESS_REPORT_BEARER")
    cookie = os.environ.get("HARNESS_REPORT_COOKIE")
    if bool(token) == bool(cookie):
        raise ReportError(503, "configure exactly one report credential on the server")
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    else:
        headers["Cookie"] = cookie

    params = urlencode({
        "startDate": day,
        "endDate": day,
        "platform": json.dumps(["CTRIP", "携程"], ensure_ascii=False, separators=(",", ":")),
    })
    url = endpoint + "?" + params
    try:
        with build_opener(NoRedirect()).open(Request(url, headers=headers), timeout=8) as response:
            if response.headers.get_content_type() != "application/json":
                raise ReportError(502, "report service did not return JSON")
            body = response.read(256 * 1024 + 1)
        if len(body) > 256 * 1024:
            raise ReportError(502, "report response exceeds 256 KiB")
        report = json.loads(body)
    except HTTPError as error:
        with error:
            status = error.code
        if status in (301, 302, 303, 307, 308, 401, 403):
            raise ReportError(502, "report service rejected the server session") from error
        raise ReportError(502, f"report service returned HTTP {status}") from error
    except (URLError, OSError, ValueError) as error:
        raise ReportError(502, "unable to read report service response") from error
    if not isinstance(report, (dict, list)):
        raise ReportError(502, "report service returned an unexpected JSON shape")
    return report
