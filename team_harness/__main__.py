from contextlib import nullcontext
import argparse
import os
from pathlib import Path

from .apns import APNs
from .http import make_server
from .mobile import MobilePush
from .store import Store
from .workbench import Workbench


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=8080, type=int)
    parser.add_argument("--database", default="data/tasks.sqlite3", type=Path)
    args = parser.parse_args()
    token = os.environ.get("HARNESS_TOKEN", "")
    if len(token) < 32 or not token.isascii() or not token.isalnum():
        parser.error("set HARNESS_TOKEN to at least 32 ASCII letters or digits")
    args.database.parent.mkdir(parents=True, exist_ok=True)
    store = Store(args.database)
    workbench = Workbench.configured(store)
    mobile = MobilePush.configured(store)
    apns = APNs.configured(store)
    with (
        make_server(args.host, args.port, token, store, workbench, mobile, apns=bool(apns)) as server,
        workbench or nullcontext(),
        mobile or nullcontext(),
        apns or nullcontext(),
    ):
        print(f"Harness listening on {args.host}:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
