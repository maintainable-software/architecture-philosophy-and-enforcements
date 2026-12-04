"""HTTP server, delayed worker and read-only smoke check for the counter demo."""

import argparse
import json
import os
import sqlite3
import sys
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import urlopen

from store import CounterStore


def serve(store, revision, host, port):
    page = Path(__file__).with_name("index.html").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def respond(self, status, content_type, body):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def send_counts(self, operation, status):
            try:
                counts = operation()
            except sqlite3.Error as error:
                self.log_error("counter database: %s", error)
                self.send_error(HTTPStatus.SERVICE_UNAVAILABLE)
                return
            body = json.dumps({**counts, "revision": revision}).encode()
            self.respond(status, "application/json", body)

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/":
                self.respond(HTTPStatus.OK, "text/html; charset=utf-8", page)
            elif path == "/api/counts":
                self.send_counts(store.read, HTTPStatus.OK)
            else:
                self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self):
            if urlsplit(self.path).path != "/api/increment":
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            origin = self.headers.get("Origin")
            if origin and urlsplit(origin).netloc != self.headers.get("Host"):
                self.send_error(HTTPStatus.FORBIDDEN)
                return
            if self.headers.get("Content-Length", "0") != "0" or "Transfer-Encoding" in self.headers:
                self.send_error(HTTPStatus.BAD_REQUEST, "Increment takes an empty request body")
                return
            self.send_counts(store.accept, HTTPStatus.ACCEPTED)

    with ThreadingHTTPServer((host, port), Handler) as server:
        address, port = server.server_address
        print(f"http://{address}:{port}", flush=True)
        server.serve_forever()


def work(store):
    while True:
        job_id = store.next_job()
        if job_id is None:
            time.sleep(0.25)
            continue
        # Leave the job pending and release the database during the fixed delay.
        time.sleep(5)
        store.complete(job_id)


def smoke(url, expected_revision):
    if urlsplit(url).scheme not in {"http", "https"}:
        raise ValueError("the counter endpoint must use HTTP or HTTPS")
    with urlopen(url.rstrip("/") + "/api/counts", timeout=5) as response:
        if response.status != HTTPStatus.OK:
            raise ValueError(f"unexpected HTTP status {response.status}")
        counts = json.loads(response.read(8192))
    if not isinstance(counts, dict) or counts.get("revision") != expected_revision:
        raise ValueError(f"counter is not serving expected revision {expected_revision}")
    accepted, completed = counts.get("accepted"), counts.get("completed")
    if type(accepted) is not int or type(completed) is not int or not 0 <= completed <= accepted:
        raise ValueError("counter returned invalid database counts")
    print(json.dumps(counts))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("serve", help="serve the counter page and HTTP API")
    commands.add_parser("worker", help="process pending increments")
    check = commands.add_parser("smoke", help="verify the serving revision and read both counts")
    check.add_argument("url")
    check.add_argument("expected_revision")
    args = parser.parse_args()
    if args.command == "smoke":
        smoke(args.url, args.expected_revision)
        return

    state = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state"))
    database = Path(os.environ.get("COUNTER_DATABASE", state / "homelab-counter/counter.sqlite3"))
    database.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    schema = int(os.environ.get("COUNTER_SCHEMA", "2"))
    if schema not in (1, 2):
        raise ValueError("COUNTER_SCHEMA must be 1 or 2")
    store = CounterStore(database, schema)
    if args.command == "worker":
        work(store)
    else:
        revision = os.environ.get("COUNTER_REVISION", f"development-v{schema}")
        serve(store, revision, os.environ.get("COUNTER_HOST", "127.0.0.1"),
              int(os.environ.get("COUNTER_PORT", "8080")))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (OSError, sqlite3.Error, URLError, ValueError) as error:
        sys.exit(str(error))
