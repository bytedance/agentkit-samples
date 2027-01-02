"""Loopback application for S04 UserPool login and knowledge authorization."""

from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
from secrets import compare_digest, token_urlsafe
from threading import Lock
from time import monotonic, sleep, time
from urllib.parse import parse_qs, quote_plus, urlencode, urlsplit

import httpx
import jwt

try:  # checkout: shared `engine` package at the repository root
    from engine.verify.oidc import (
        pkce_challenge,
        userpool_signing_keys as userpool_signing_keys,
        verify_userpool_jwt,
    )
except ModuleNotFoundError as exc:
    if exc.name != "engine":
        raise
    # Runtime images vendor engine/verify/oidc.py as blueprint_oidc.py (see publish_image.py).
    from blueprint_oidc import (
        pkce_challenge,
        userpool_signing_keys as userpool_signing_keys,
        verify_userpool_jwt,
    )

from agent import FAQ_PATH, answer_for_topic, answer_offline


CALLBACK = "http://localhost:18764/callback"
CALLBACK_TOKEN_RECHECK_SECONDS = 2
ID_HOST = re.compile(
    r"userpool-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\.userpool\.auth\.id\.cn-beijing\.volces\.com"
)


def identity_endpoint(url, host=None):
    p = urlsplit(url)
    if (
        p.scheme != "https"
        or not ID_HOST.fullmatch(p.netloc)
        or (host is not None and host != p.netloc)
        or p.query
        or p.fragment
    ):
        raise ValueError("Unexpected Identity endpoint")
    return url


def verified_id_claims(token, issuer, client_id, jwks):
    return verify_userpool_jwt(token, issuer, client_id, jwks)


class Login:
    def __init__(self, config, http=None):
        self.issuer = identity_endpoint(config["issuer"])
        host = urlsplit(self.issuer).netloc
        self.client_id = config["client_id"]
        self.secret = config["client_secret"]
        self.http = (
            http
            if http is not None
            else httpx.Client(timeout=10, follow_redirects=False, trust_env=False)
        )
        response = self.http.get(identity_endpoint(config["discovery"], host))
        response.raise_for_status()
        metadata = response.json()
        if metadata["issuer"] != self.issuer:
            raise ValueError("Unexpected discovery issuer")
        self.authorize = identity_endpoint(metadata["authorization_endpoint"], host)
        self.token = identity_endpoint(metadata["token_endpoint"], host)
        self.jwks = identity_endpoint(metadata["jwks_uri"], host)
        methods = metadata.get(
            "token_endpoint_auth_methods_supported", ["client_secret_basic"]
        )
        self.method = next(
            (m for m in ("client_secret_basic", "client_secret_post") if m in methods),
            None,
        )
        if (
            self.method is None
            or "S256" not in metadata.get("code_challenge_methods_supported", ["S256"])
            or "RS256"
            not in metadata.get("id_token_signing_alg_values_supported", ["RS256"])
        ):
            raise ValueError("Unsupported Identity protocol")
        self.pending = {}
        self.lock = Lock()

    def begin(self):
        state, nonce, verifier, browser = (token_urlsafe(32) for _ in range(4))
        challenge = pkce_challenge(verifier)
        now = monotonic()
        with self.lock:
            self.pending = {
                s: entry for s, entry in self.pending.items() if entry[0] > now
            }
            if len(self.pending) >= 32:
                raise ValueError("Too many pending logins")
            self.pending[state] = (now + 300, browser, nonce, verifier)
        return browser, self.authorize + "?" + urlencode(
            {
                "response_type": "code",
                "scope": "openid",
                "client_id": self.client_id,
                "redirect_uri": CALLBACK,
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "prompt": "login",
            }
        )

    def complete(self, state, browser, code):
        if (
            not state
            or not browser
            or not code
            or len(state) > 128
            or len(code) > 4096
            or not browser.isascii()
        ):
            raise ValueError("Invalid login callback")
        with self.lock:
            entry = self.pending.get(state)
            if (
                entry is None
                or entry[0] <= monotonic()
                or not compare_digest(entry[1], browser)
            ):
                raise ValueError("Invalid login state")
            del self.pending[state]
        _, _, nonce, verifier = entry
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": CALLBACK,
            "code_verifier": verifier,
        }
        auth = None
        if self.method == "client_secret_basic":
            auth = httpx.BasicAuth(quote_plus(self.client_id), quote_plus(self.secret))
        else:
            form.update(client_id=self.client_id, client_secret=self.secret)
        response = self.http.post(self.token, data=form, auth=auth)
        response.raise_for_status()
        token = response.json()["id_token"]
        response = self.http.get(self.jwks)
        response.raise_for_status()
        jwks = response.json()
        try:
            claims = verified_id_claims(token, self.issuer, self.client_id, jwks)
        except jwt.ImmatureSignatureError:
            # Exchange the one-use code only once and recheck without leeway.
            if entry[0] - monotonic() <= CALLBACK_TOKEN_RECHECK_SECONDS:
                raise
            sleep(CALLBACK_TOKEN_RECHECK_SECONDS)
            claims = verified_id_claims(token, self.issuer, self.client_id, jwks)
        if claims.get("nonce") != nonce:
            raise ValueError("Invalid token claims")
        duration = min(claims["exp"] - time(), 600)
        if duration <= 0 or entry[0] <= monotonic():
            raise ValueError("Expired login")
        return (claims["iss"], claims["sub"]), duration


def make_server(login, allowed_subject, retrieve, audit):
    faq = json.loads(FAQ_PATH.read_text(encoding="utf-8"))
    sessions = {}
    lock = Lock()

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(6)

        def log_message(self, *_):
            pass

        def reply(self, status, payload=None, **headers):
            body = (
                json.dumps(payload, ensure_ascii=False).encode()
                if payload is not None
                else b""
            )
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            for name, value in headers.items():
                self.send_header(name.replace("_", "-"), value)
            self.end_headers()
            self.wfile.write(body)

        def cookie(self, name):
            jar = SimpleCookie()
            jar.load(self.headers.get("Cookie", ""))
            return jar[name].value if name in jar else ""

        def do_GET(self):
            path = urlsplit(self.path)
            if path.path == "/login":
                try:
                    browser, target = login.begin()
                except (ValueError, httpx.HTTPError):
                    self.reply(503, {"error": "login_unavailable"})
                    return
                self.reply(
                    302,
                    Location=target,
                    Set_Cookie=f"s04_login={browser}; Path=/callback; Max-Age=300; HttpOnly; Secure; SameSite=Lax",
                )
            elif path.path == "/callback":
                try:
                    fields = parse_qs(path.query, max_num_fields=8)
                    [state], [code] = fields["state"], fields["code"]
                    identity, duration = login.complete(
                        state, self.cookie("s04_login"), code
                    )
                except (
                    ValueError,
                    TypeError,
                    KeyError,
                    httpx.HTTPError,
                    jwt.PyJWTError,
                ):
                    self.reply(401, {"error": "login_failed"})
                    return
                handle = token_urlsafe(32)
                now = monotonic()
                with lock:
                    for expired in [
                        key for key, (_, end) in sessions.items() if end <= now
                    ]:
                        del sessions[expired]
                    if len(sessions) >= 32:
                        self.reply(503, {"error": "session_limit"})
                        return
                    sessions[handle] = (identity, now + duration)
                self.reply(
                    303,
                    Location="/signed-in",
                    Set_Cookie=f"s04_session={handle}; Path=/; Max-Age={int(duration)}; HttpOnly; Secure; SameSite=Lax",
                )
            elif path.path == "/signed-in":
                self.reply(200 if self.session() else 401, {"application": "s04"})
            else:
                self.reply(404, {"error": "not_found"})

        def session(self):
            handle = self.cookie("s04_session")
            with lock:
                entry = sessions.get(handle)
                return entry[0] if entry and entry[1] > monotonic() else None

        def do_POST(self):
            if self.path != "/invoke":
                self.reply(404, {"error": "not_found"})
                return
            identity = self.session()
            request_id = token_urlsafe(16)
            if not identity or identity != (login.issuer, allowed_subject):
                status = 403 if identity else 401
                audit(
                    {
                        "request_id": request_id,
                        "decision": "deny",
                        "status": status,
                        "retrieval_started": False,
                    }
                )
                self.reply(
                    status,
                    {
                        "error": "forbidden" if identity else "unauthorized",
                        "request_id": request_id,
                    },
                )
                return
            try:
                n = int(self.headers.get("Content-Length", "0"))
                if (
                    not 0 < n <= 8192
                    or self.headers.get_content_type() != "application/json"
                ):
                    raise ValueError
                question = json.loads(self.rfile.read(n))["input"]
                if (
                    not isinstance(question, str)
                    or not 0 < len(question.strip()) <= 1000
                ):
                    raise ValueError
            except (ValueError, TypeError, KeyError):
                self.reply(400, {"error": "invalid_request"})
                return
            # Match the approved FAQ topic against the indexed source. Never turn
            # an arbitrary vector match into a supported answer.
            expected = answer_offline(faq, question)["source"]
            if expected is None:
                self.reply(
                    200, {"output": answer_for_topic(faq, ""), "request_id": request_id}
                )
                return
            audit(
                {
                    "request_id": request_id,
                    "decision": "allow",
                    "retrieval_started": True,
                }
            )
            try:
                doc, receipt = retrieve(question)
            except Exception:
                audit(
                    {
                        "request_id": request_id,
                        "decision": "retrieval_failed",
                        "status": 502,
                    }
                )
                self.reply(502, {"error": "retrieval_failed", "request_id": request_id})
                return
            valid_topic = (
                expected["id"] if doc == expected["id"].replace("-", "_") else ""
            )
            if not isinstance(receipt, str) or not re.fullmatch(
                r"[A-Za-z0-9_-]{1,128}", receipt
            ):
                receipt = None
            audit(
                {
                    "request_id": request_id,
                    "decision": "retrieval_complete",
                    "status": 200,
                    "viking_receipt": receipt,
                }
            )
            self.reply(
                200,
                {
                    "output": answer_for_topic(faq, valid_topic),
                    "request_id": request_id,
                },
            )

    return ThreadingHTTPServer(("127.0.0.1", 18764), Handler)
