"""Reuse the reviewed loopback OIDC login; retain verified tokens only in memory."""

import getpass
import os
from pathlib import Path
import stat
import time
import webbrowser
from contextlib import contextmanager
from threading import Lock, Thread
from urllib.parse import urlsplit

import httpx

from oidc_app import Login, make_server

REPO = Path(__file__).resolve().parents[3]
LOGIN_URL = "http://localhost:18764/login"
CREDENTIAL_FIELDS = (
    "CLIENT_SECRET",
    "A_USERNAME",
    "A_PASSWORD",
    "B_USERNAME",
    "B_PASSWORD",
)


def valid_credential(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= 8192
        and not any(c in value for c in ("\x00", "\r", "\n"))
    )


def read_credentials(env=None):
    """Read injected secrets without prompts; private files are bounded and no-follow."""
    env = os.environ if env is None else env
    result = {}
    try:
        for field in CREDENTIAL_FIELDS:
            key = "S04_LOGIN_" + field
            if (key in env) == (key + "_FILE" in env):
                raise RuntimeError("S04_LOGIN_CREDENTIALS_MISSING_OR_CONFLICT")
            value = env.get(key)
            if value is None:
                path = Path(env[key + "_FILE"])
                if path.is_symlink() or path.resolve().is_relative_to(REPO):
                    raise RuntimeError("S04_LOGIN_CREDENTIALS_FILE")
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as handle:
                    info = os.fstat(handle.fileno())
                    if (
                        not stat.S_ISREG(info.st_mode)
                        or info.st_uid != os.getuid()
                        or info.st_mode & 0o077
                        or info.st_size > 8192
                    ):
                        raise RuntimeError("S04_LOGIN_CREDENTIALS_FILE")
                    value = handle.read(8193).decode("utf-8").removesuffix("\n")
            if not valid_credential(value):
                raise RuntimeError("S04_LOGIN_CREDENTIALS_VALUE")
            result[field.lower()] = value
        if result["a_username"] == result["b_username"]:
            raise RuntimeError("S04_LOGIN_CREDENTIALS_IDENTITIES")
        return result
    except (OSError, UnicodeError, ValueError):
        raise RuntimeError("S04_LOGIN_CREDENTIALS_FILE") from None


def browser_environment(env):
    return {
        k: v
        for k, v in env.items()
        if not k.startswith(("S04_LOGIN_", "VOLCENGINE_", "TF_"))
        and k not in ("SDK_DEBUG", "DEBUG", "PWDEBUG")
    }


@contextmanager
def automatic_browser():
    """Do not pass injected credentials to the Playwright driver or Chrome."""
    channel = os.environ.get("S04_LOGIN_BROWSER_CHANNEL", "chrome")
    if channel not in ("chrome", "chromium"):
        raise RuntimeError("S04_AUTOMATIC_LOGIN_BROWSER_CHANNEL")
    from playwright.sync_api import sync_playwright

    clean = browser_environment(os.environ)
    removed = {k: v for k, v in os.environ.items() if k not in clean}
    driver = browser = None
    try:
        for key in removed:
            del os.environ[key]
        try:
            driver = sync_playwright().start()
        finally:
            os.environ.update(removed)
        browser = driver.chromium.launch(channel=channel, headless=True, env=clean)
        yield browser
    finally:
        try:
            if browser is not None:
                browser.close()
        finally:
            if driver is not None:
                driver.stop()
            removed.clear()


def automatic_login_ready():
    values = read_credentials()
    values.clear()
    try:
        with automatic_browser():
            pass
    except Exception:
        raise RuntimeError("S04_AUTOMATIC_LOGIN_BROWSER_UNAVAILABLE") from None


def require_origin(page, issuer):
    actual, expected = urlsplit(page.url), urlsplit(issuer)
    if (actual.scheme, actual.netloc) != ("https", expected.netloc):
        raise RuntimeError("S04_AUTOMATIC_LOGIN_ORIGIN")


def login_employee(browser, identity, credentials, name):
    context = browser.new_context()
    stage = "PAGE"
    try:
        page = context.new_page()
        page.set_default_timeout(20000)
        signed_in = []
        page.on(
            "response",
            lambda r: signed_in.append(r.status)
            if r.url == "http://localhost:18764/signed-in"
            else None,
        )
        host = urlsplit(identity["issuer"]).netloc

        def permitted(route):
            target = urlsplit(route.request.url)
            allowed = (target.scheme == "https" and target.netloc == host) or (
                target.scheme == "http"
                and target.netloc == "localhost:18764"
                and target.path in ("/login", "/callback", "/signed-in")
            )
            route.continue_() if allowed else route.abort()

        context.route("**/*", permitted)
        page.goto(LOGIN_URL, wait_until="domcontentloaded")
        require_origin(page, identity["issuer"])
        stage = "CREDENTIAL_SUBMISSION"
        page.locator("input[name=username]").fill(credentials[name + "_username"])
        page.locator("input[type=password]").first.fill(credentials[name + "_password"])
        page.locator("button[type=submit]").click()
        stage = "CONSENT_PAGE"
        page.wait_for_url("**/login/consent**", wait_until="domcontentloaded")
        require_origin(page, identity["issuer"])
        stage = "CONSENT_SCROLL"
        panel = page.evaluate_handle("consentScroll").as_element()
        if panel is None:
            raise RuntimeError("S04_AUTOMATIC_LOGIN_CONSENT")
        shape = panel.evaluate(
            "(e)=>({top:e.scrollTop,height:e.clientHeight,total:e.scrollHeight})"
        )
        if shape["total"] - shape["height"] - shape["top"] > 2:
            bounds = panel.bounding_box()
            if not bounds:
                raise RuntimeError("S04_AUTOMATIC_LOGIN_CONSENT")
            page.mouse.move(
                bounds["x"] + bounds["width"] / 2, bounds["y"] + bounds["height"] / 2
            )
            page.mouse.wheel(0, shape["total"] + 100)
            page.wait_for_function(
                "(e)=>e.scrollHeight-e.clientHeight-e.scrollTop<=2", arg=panel
            )
        stage = "CALLBACK"
        with page.expect_response(
            lambda r: urlsplit(r.url).netloc == "localhost:18764"
            and urlsplit(r.url).path == "/callback"
        ) as callback:
            page.locator("#approve-button").click()
        if callback.value.status != 303:
            raise RuntimeError("S04_AUTOMATIC_LOGIN_CALLBACK")
        stage = "SIGNED_IN"
        page.wait_for_url("http://localhost:18764/signed-in", wait_until="load")
        if signed_in != [200]:
            raise RuntimeError("S04_AUTOMATIC_LOGIN_SIGNED_IN")
    except Exception:
        raise RuntimeError("S04_AUTOMATIC_LOGIN_" + stage) from None
    finally:
        context.close()


def automatic_tokens(identity):
    credentials = read_credentials()
    client = TokenClient(timeout=20, follow_redirects=False, trust_env=False)
    login = server = thread = None
    try:
        login = TokenLogin(
            {**identity, "client_secret": credentials["client_secret"]}, client
        )
        server = make_server(
            login, identity["allowed_subject"], disabled_retrieval, lambda _: None
        )
        thread = Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True
        )
        thread.start()
        with automatic_browser() as browser:
            for name in ("a", "b"):
                login_employee(browser, identity, credentials, name)
                with login.lock:
                    subjects = set(login.tokens)
                    if (name == "a" and subjects != {identity["allowed_subject"]}) or (
                        name == "b"
                        and (
                            identity["allowed_subject"] not in subjects
                            or len(subjects) != 2
                        )
                    ):
                        raise RuntimeError("S04_AUTOMATIC_LOGIN_SUBJECT")
                print(
                    f'{{"schema_version":1,"event":"automatic_login_verified","employee":"{name}"}}',
                    flush=True,
                )
        with login.lock:
            return {
                "a": login.tokens[identity["allowed_subject"]],
                "b": next(
                    token
                    for subject, token in login.tokens.items()
                    if subject != identity["allowed_subject"]
                ),
            }
    except RuntimeError as exc:
        if str(exc) in {
            "S04_AUTOMATIC_LOGIN_" + stage
            for stage in (
                "PAGE",
                "CREDENTIAL_SUBMISSION",
                "CONSENT_PAGE",
                "CONSENT_SCROLL",
                "CALLBACK",
                "SIGNED_IN",
                "SUBJECT",
            )
        }:
            raise RuntimeError(str(exc)) from None
        raise RuntimeError("S04_AUTOMATIC_LOGIN_FAILED") from None
    except Exception:
        raise RuntimeError("S04_AUTOMATIC_LOGIN_FAILED") from None
    finally:
        try:
            if thread is not None:
                server.shutdown()
                thread.join(timeout=5)
            if server is not None:
                server.server_close()
        finally:
            if login is not None:
                login.close()
            client.close()
            credentials.clear()


class TokenClient(httpx.Client):
    candidate = None

    def post(self, *args, **kwargs):
        response = super().post(*args, **kwargs)
        response.raise_for_status()
        body = response.json()
        if not isinstance(body, dict) or not isinstance(body.get("id_token"), str):
            raise ValueError("Invalid Identity token response")
        self.candidate = body["id_token"]
        return response


class TokenLogin(Login):
    def __init__(self, config, http):
        super().__init__(config, http)
        self.tokens = {}
        self.token_lock = Lock()
        self.closed = False

    def complete(self, *args):
        with self.token_lock:
            try:
                if getattr(self, "closed", False):
                    raise RuntimeError("S04_LOGIN_CLOSED")
                # Original complete verifies state/browser, PKCE, nonce, RS256,
                # issuer/audience and expiry before a token enters the accepted set.
                identity, duration = super().complete(*args)
                with self.lock:
                    self.tokens[identity[1]] = self.http.candidate
                return identity, duration
            finally:
                self.http.candidate = None

    def close(self):
        with self.token_lock, self.lock:
            self.closed = True
            self.tokens.clear()
            self.pending.clear()
            self.secret = ""
            self.http.candidate = None


def disabled_retrieval(_):
    raise ValueError("Login only")


def browser_tokens(identity):
    secret = getpass.getpass("OIDC Client Secret (hidden, memory only): ")
    client = TokenClient(timeout=20, follow_redirects=False, trust_env=False)
    login = None
    try:
        login = TokenLogin({**identity, "client_secret": secret}, client)
        server = make_server(
            login, identity["allowed_subject"], disabled_retrieval, lambda _: None
        )
        try:
            server.timeout = 1
            for name in ("a", "b"):
                print(
                    f"Log in as employee {name.upper()} at http://localhost:18764/login",
                    flush=True,
                )
                webbrowser.open("http://localhost:18764/login")
                deadline = time.monotonic() + 300
                while time.monotonic() < deadline:
                    with login.lock:
                        allowed = login.tokens.get(identity["allowed_subject"])
                        others = [
                            token
                            for subject, token in login.tokens.items()
                            if subject != identity["allowed_subject"]
                        ]
                    if (name == "a" and allowed) or (
                        name == "b" and allowed and len(others) == 1
                    ):
                        break
                    server.handle_request()
                else:
                    raise RuntimeError("S04_BROWSER_LOGIN_TIMEOUT")
            return {"a": allowed, "b": others[0]}
        finally:
            server.server_close()
    finally:
        client.close()
        if login is not None:
            login.close()
        secret = ""
