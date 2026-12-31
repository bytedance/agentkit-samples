"""Dedicated non-production quote benchmark. Run behind the approved Runtime's KeyAuth boundary."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os

REQUEST = {
    "operation": "quote-v1",
    "items": [{"sku": "paper", "qty": 4}, {"sku": "pen", "qty": 2}],
}
EXPECTED = {"subtotal_fen": 1300, "discount_fen": 130, "total_fen": 1170}
PRICES = {"paper": 250, "pen": 150}


def quote(body):
    if body != REQUEST:
        raise ValueError
    subtotal = sum(PRICES[row["sku"]] * row["qty"] for row in body["items"])
    discount = subtotal // 10 if subtotal >= 1000 else 0
    return {
        "subtotal_fen": subtotal,
        "discount_fen": discount,
        "total_fen": subtotal - discount,
    }


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *args):
        pass

    def respond(self, status, result):
        raw = json.dumps(result).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.respond(200 if self.path in ("/healthz", "/ping") else 404, {})

    def do_POST(self):
        if self.path != "/invoke":
            return self.respond(404, {})
        try:
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 1024:
                raise ValueError
            result = quote(json.loads(self.rfile.read(size)))
        except (ValueError, TypeError):
            return self.respond(400, {})
        self.respond(200, result)


if __name__ == "__main__":
    ThreadingHTTPServer(
        ("0.0.0.0", int(os.getenv("PORT", "8080"))), Handler
    ).serve_forever()
