"""Private mobile inbox and optional Web Push delivery."""

from contextlib import AbstractContextManager
import json
import os
import re
import sqlite3
from threading import Event, Thread
from urllib.parse import urlsplit

from .store import RequestError


NOTICE_LABELS = {
    "new_request": "收到新需求，等待你的指示",
    "needs_input": "任务需要补充信息",
    "delivery_ready": "任务已交付，请查收",
    "failed": "任务未完成，请查看详情",
}


def validate_subscription(value):
    if set(value) != {"endpoint", "keys"} or not isinstance(value["endpoint"], str) or not isinstance(
        value["keys"], dict
    ) or set(value["keys"]) != {"p256dh", "auth"}:
        raise RequestError(400, "推送订阅格式无效。")
    try:
        endpoint = urlsplit(value["endpoint"])
        host = endpoint.hostname or ""
        allowed = host in ("fcm.googleapis.com", "updates.push.services.mozilla.com", "web.push.apple.com")
        allowed |= host.endswith(".push.apple.com")
        valid = (
            len(value["endpoint"]) <= 2048 and endpoint.scheme == "https" and allowed
            and endpoint.port in (None, 443) and not endpoint.username and not endpoint.password
            and endpoint.path not in ("", "/") and not endpoint.fragment
        )
    except ValueError:
        valid = False
    if not valid or any(
        not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{20,100}", key)
        for key in value["keys"].values()
    ):
        raise RequestError(400, "推送服务地址或密钥不受支持。")
    return value


class MobilePush(AbstractContextManager):
    def __init__(self, store, config):
        self.store = store
        self.public_key, self.private_key, self.subject = config
        self.stop = Event()
        self.worker = Thread(target=self.run, daemon=True, name="mobile-push")
        from pywebpush import WebPushException, webpush
        self.send = webpush
        self.failure = WebPushException

    @classmethod
    def configured(cls, store):
        names = ("HARNESS_PUSH_PUBLIC_KEY", "HARNESS_PUSH_PRIVATE_KEY", "HARNESS_PUSH_SUBJECT")
        values = tuple(os.getenv(name) for name in names)
        if not any(values):
            return None
        if not all(values):
            raise ValueError("configure all three HARNESS_PUSH variables")
        return cls(store, values)

    def __enter__(self):
        self.store.recover_push()
        self.worker.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.worker.join()

    def run(self):
        while not self.stop.is_set():
            try:
                job = self.store.claim_push()
                if job:
                    self.deliver(*job)
                    continue
            except sqlite3.Error:
                pass
            self.stop.wait(1)

    def deliver(self, notice, subscription):
        import requests

        class NoRedirectSession(requests.Session):
            def post(self, url, **kwargs):
                return super().post(url, allow_redirects=False, **kwargs)

        data = {"title": "Team Harness", "body": NOTICE_LABELS[notice["kind"]],
                "path": "/workbench?task=" + notice["task_id"], "tag": str(notice["id"])}
        state = "sent"
        try:
            with NoRedirectSession() as session:
                response = self.send(subscription, data=json.dumps(data), vapid_private_key=self.private_key,
                                     vapid_claims={"sub": self.subject}, timeout=8, ttl=3600,
                                     requests_session=session)
                if response.status_code not in (200, 201, 202, 204):
                    state = "failed"
        except self.failure as error:
            state = "failed" if error.response is not None else "unknown"
        except (requests.RequestException, OSError, ValueError):
            state = "unknown"
        self.store.finish_push(notice["id"], state)
