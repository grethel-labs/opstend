"""A small application with a database, for tests of OpsTend.

It counts and remembers the last value that was saved. Environment variables make it misbehave on request:
START_DELAY_S (slow start), FAIL_START=1 (the start fails), IGNORE_STOP=1 (a request to stop is ignored) and
MEMORY_MIB (takes this much memory).
"""

import html
import json
import os
import signal
import sqlite3
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

MAX_BODY = 4096
MAX_VALUE = 200


def number(name: str) -> int:
    return int(os.environ.get(name, "0"))


VERSION = os.environ.get("VERSION", "1")
DATABASE = os.path.join(os.environ.get("DATA_DIR", "/data"), "counter.db")


def database() -> sqlite3.Connection:
    connection = sqlite3.connect(DATABASE, timeout=10)
    # A confirmed value must survive a power cut.
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA synchronous=FULL")
    return connection


def prepare() -> None:
    connection = database()
    with connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY CHECK (id = 1),"
            " count INTEGER NOT NULL, last TEXT NOT NULL) STRICT"
        )
        connection.execute("INSERT OR IGNORE INTO state VALUES (1, 0, '')")
    connection.close()


def read() -> dict:
    connection = database()
    count, last = connection.execute("SELECT count, last FROM state").fetchone()
    connection.close()
    return {"version": VERSION, "count": count, "last": last}


def save(value: str) -> dict:
    connection = database()
    with connection:
        connection.execute("UPDATE state SET count = count + 1, last = ?", (value,))
    connection.close()
    return read()


class Handler(BaseHTTPRequestHandler):
    timeout = 10

    def send(self, status: int, kind: str, body: str) -> None:
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.path == "/health":
            self.send(200, "text/plain", "ok\n")
        elif self.path == "/state":
            self.send(200, "application/json", json.dumps(read()) + "\n")
        elif self.path == "/":
            state = read()
            page = (
                "<!doctype html><title>Counter</title>"
                f"<p>Version {html.escape(state['version'])}</p>"
                f"<p>Saved {state['count']} times. Last value: {html.escape(state['last'])}</p>"
                '<form method="post" action="/count"><input name="value" maxlength="200">'
                "<button>Save</button></form>"
            )
            self.send(200, "text/html", page)
        else:
            self.send(404, "text/plain", "not found\n")

    def do_POST(self) -> None:
        length = self.headers.get("Content-Length", "")
        if self.path != "/count" or not length.isdigit() or int(length) > MAX_BODY:
            self.send(400, "text/plain", "refused\n")
            return
        fields = parse_qs(self.rfile.read(int(length)).decode(errors="replace"))
        value = fields.get("value", [""])[0][:MAX_VALUE]
        # The answer is sent only after the value is on the disk.
        self.send(200, "application/json", json.dumps(save(value)) + "\n")


def leave(*_: object) -> None:
    sys.exit(0)


def main() -> None:
    # The first process of a container gets no default action for signals, so both cases need a handler.
    stop = signal.SIG_IGN if os.environ.get("IGNORE_STOP") == "1" else leave
    signal.signal(signal.SIGTERM, stop)
    if os.environ.get("FAIL_START") == "1":
        print("FAIL_START is set: the start fails", file=sys.stderr)
        sys.exit(1)
    time.sleep(number("START_DELAY_S"))
    # Written to, so the pages are really taken.
    ballast = bytearray(b"x") * (number("MEMORY_MIB") * 1024 * 1024)
    prepare()
    server = ThreadingHTTPServer((os.environ.get("HOST", "127.0.0.1"), number("PORT") or 8080), Handler)
    print(f"counter {VERSION} is listening, holding {len(ballast)} bytes of ballast", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
