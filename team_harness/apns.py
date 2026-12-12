"""Single-device Apple Push Notification service adapter."""

import base64
from contextlib import AbstractContextManager
import json
import os
from pathlib import Path
import sqlite3
from threading import Event, Thread
import time
from uuid import NAMESPACE_URL, uuid5

from .mobile import NOTICE_LABELS


def b64(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=")


class APNs(AbstractContextManager):
    def __init__(self, store, configuration):
        import httpx
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        self.store = store
        self.team, self.key_id, self.topic, key_file, environment = configuration
        if environment not in ("development", "production"):
            raise ValueError("HARNESS_APNS_ENV must be development or production")
        self.host = "https://api.sandbox.push.apple.com" if environment == "development" else "https://api.push.apple.com"
        self.key = serialization.load_pem_private_key(Path(key_file).read_bytes(), password=None)
        if not isinstance(self.key, ec.EllipticCurvePrivateKey) or self.key.curve.name != "secp256r1":
            raise ValueError("APNs requires an Apple P-256 signing key")
        self.http = httpx.Client(http2=True, http1=False, timeout=8, trust_env=False)
        self.transport_error = httpx.HTTPError
        self.issued = 0
        self.jwt = ""
        self.stop = Event()
        self.worker = Thread(target=self.run, name="harness-apns", daemon=True)

    @classmethod
    def configured(cls, store):
        names = ("HARNESS_APNS_TEAM_ID", "HARNESS_APNS_KEY_ID", "HARNESS_APNS_TOPIC", "HARNESS_APNS_KEY_FILE")
        values = tuple(os.getenv(name) for name in names)
        if not any(values):
            return None
        if not all(values) or not os.getenv("HARNESS_IOS_TOKEN"):
            raise ValueError("configure the APNs signing fields and HARNESS_IOS_TOKEN")
        return cls(store, (*values, os.getenv("HARNESS_APNS_ENV", "development")))

    def __enter__(self):
        self.store.recover_apns()
        self.worker.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.worker.join()
        self.http.close()

    def bearer(self):
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec, utils

        now = int(time.time())
        if not self.jwt or not 0 <= now - self.issued < 2400:
            header = b64(json.dumps({"alg": "ES256", "kid": self.key_id}).encode())
            claims = b64(json.dumps({"iss": self.team, "iat": now}).encode())
            signing_input = header + b"." + claims
            r, s = utils.decode_dss_signature(self.key.sign(signing_input, ec.ECDSA(hashes.SHA256())))
            signature = b64(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
            self.jwt = (signing_input + b"." + signature).decode()
            self.issued = now
        return self.jwt

    def run(self):
        while not self.stop.is_set():
            try:
                job = self.store.claim_apns()
                if job:
                    self.deliver(*job)
                    continue
            except sqlite3.Error:
                pass
            self.stop.wait(1)

    def deliver(self, notice, token):
        payload = {"aps": {"alert": {"title": "Team Harness", "body": NOTICE_LABELS[notice["kind"]]},
                           "sound": "default"}, "task_id": notice["task_id"]}
        identity = f"harness/{notice['task_id']}/{notice['revision']}/{notice['kind']}"
        dedupe = str(uuid5(NAMESPACE_URL, identity))
        state = "unknown"
        try:
            response = self.http.post(
                self.host + "/3/device/" + token, json=payload,
                headers={"authorization": "bearer " + self.bearer(), "apns-topic": self.topic,
                         "apns-push-type": "alert", "apns-priority": "10", "apns-id": dedupe,
                         "apns-collapse-id": dedupe, "apns-expiration": str(int(time.time()) + 3600)},
            )
            if response.status_code == 200:
                state = "sent"
            elif response.status_code == 410:
                self.store.revoke_ios_device(token)
                state = "failed"
            elif response.status_code in (429, 500, 503) and notice["apns_attempts"] < 3:
                state = "retry"
            else:
                state = "failed"
        except self.transport_error:
            # A response may be lost after Apple accepted the request.
            pass
        self.store.finish_apns(notice["id"], state, attempt=notice["apns_attempts"])
