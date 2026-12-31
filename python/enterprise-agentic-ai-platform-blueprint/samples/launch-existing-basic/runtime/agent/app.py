"""Preserved order business core and legacy HTTP regression baseline for S02.

It answers order-status questions with a single local tool. It calls no model,
so its output is deterministic and can be compared field by field before and
after a migration. managed_app.py adds the VeADK candidate adapter while
retaining the matching, lookup and output behavior below.

Standard library only. Run: python3 app.py   (PORT env var, default 8080)
"""

from contextlib import closing
import json
import os
import re
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ORDERS = {
    "A1001": {"status": "shipped", "eta": "2 days"},
    "A1002": {"status": "processing", "eta": "5 days"},
}

# Lookarounds instead of \b: CJK characters count as word characters, so \b
# would miss an id written directly after Chinese text.
ORDER_ID = re.compile(r"(?<![A-Za-z0-9])([A-Z]\d{4})(?![A-Za-z0-9])")
SESSION_ID = re.compile(r"[A-Za-z0-9_-]{1,100}")


class SessionError(Exception):
    def __init__(self, code, status):
        super().__init__(code)
        self.status = status


class LocalSessionStore:
    """Persist only the last verified order ID for each local replay session."""

    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS order_context_v1 "
                "(session_id TEXT PRIMARY KEY, order_id TEXT NOT NULL)"
            )

    def read(self, session_id):
        try:
            with closing(sqlite3.connect(self.path)) as db:
                row = db.execute(
                    "SELECT order_id FROM order_context_v1 WHERE session_id = ?",
                    (session_id,),
                ).fetchone()
                return row[0] if row else None
        except sqlite3.Error:
            raise SessionError("S02_SESSION_STORE_UNAVAILABLE", 503) from None

    def write(self, session_id, order_id):
        try:
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute(
                    "INSERT INTO order_context_v1 VALUES (?, ?) ON CONFLICT(session_id) "
                    "DO UPDATE SET order_id = excluded.order_id",
                    (session_id, order_id),
                )
        except sqlite3.Error:
            raise SessionError("S02_SESSION_STORE_UNAVAILABLE", 503) from None


def session_input(body, store):
    """Resolve an order reference using the optional shared application context."""
    user_input = body["input"]
    if "session_id" not in body:
        return user_input, None
    session_id = body["session_id"]
    if not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id):
        raise SessionError("S02_INVALID_SESSION_ID", 400)
    if store is None:
        raise SessionError("S02_SESSION_STORE_UNAVAILABLE", 503)
    match = ORDER_ID.search(user_input)
    if match:
        return user_input, match[1]
    order_id = store.read(session_id)
    if order_id is None:
        raise SessionError("S02_SESSION_CONTEXT_MISSING", 409)
    return f"{user_input} (order {order_id})", None


def lookup_order(order_id: str) -> dict:
    """The agent's only tool."""
    return ORDERS.get(order_id, {"status": "not_found"})


def run_agent(user_input: str) -> dict:
    match = ORDER_ID.search(user_input)
    if not match:
        return {"output": "Please provide an order id like A1001.", "tool_calls": []}

    order_id = match.group(1)
    result = lookup_order(order_id)
    call = {"name": "lookup_order", "args": {"order_id": order_id}, "result": result}

    if result["status"] == "not_found":
        output = f"Order {order_id} was not found."
    else:
        output = f"Order {order_id} is {result['status']}, arriving in {result['eta']}."
    return {"output": output, "tool_calls": [call]}


class Handler(BaseHTTPRequestHandler):
    def _send(self, status: int, body: dict) -> None:
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        if self.path == "/healthz":
            self._send(200, {"status": "ok"})
        else:
            self._send(404, {"error": "not_found"})

    def do_POST(self) -> None:
        if self.path != "/invoke":
            self._send(404, {"error": "not_found"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length) or b"{}")
            user_input = body["input"]
            if not isinstance(user_input, str):
                raise TypeError("input must be a string")
        except (ValueError, KeyError, TypeError):
            self._send(
                400,
                {"error": "invalid_request", "detail": 'expected {"input": "<text>"}'},
            )
            return
        store = getattr(self.server, "session_store", None)
        try:
            effective_input, order_id = session_input(body, store)
            result = run_agent(effective_input)
            if order_id is not None:
                store.write(body["session_id"], order_id)
        except SessionError as exc:
            self._send(exc.status, {"error": str(exc)})
            return
        self._send(200, result)

    def log_message(self, format: str, *args: object) -> None:
        """Keep sample output quiet."""


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    session_db = os.environ.get("S02_LOCAL_SESSION_DB")
    if session_db:
        os.umask(0o077)
    with ThreadingHTTPServer(
        ("127.0.0.1" if session_db else "0.0.0.0", port), Handler
    ) as http:
        if session_db:
            http.session_store = LocalSessionStore(session_db)
        http.serve_forever()
