import argparse
import os
from pathlib import Path

from .http import make_server
from .store import Store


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
    with make_server(args.host, args.port, token, Store(args.database)) as server:
        print(f"Harness listening on {args.host}:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
