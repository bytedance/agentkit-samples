"""File HTTP protocol and session lifecycle tests without cloud resources."""

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import threading
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

import _common
from _file_client import SandboxFileClient

ROOT = Path(__file__).resolve().parents[1]


def entrypoint(filename):
    spec = importlib.util.spec_from_file_location(filename, ROOT / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def file_server():
    calls = []
    files = {}
    responses = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            self.respond()

        def do_GET(self):
            self.respond()

        def respond(self):
            parsed = urlsplit(self.path)
            query = parse_qs(parsed.query)
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            operation = parsed.path.rsplit("/", 1)[-1]
            body = None
            if operation == "upload":
                message = BytesParser().parsebytes(
                    f"Content-Type: {self.headers['Content-Type']}\r\n\r\n".encode()
                    + raw
                )
                parts = {
                    part.get_param("name", header="content-disposition"): part
                    for part in message.get_payload()
                }
                body = {
                    "path": parts["path"].get_payload(decode=True).decode(),
                    "file": parts["file"].get_payload(decode=True),
                    "filename": parts["file"].get_filename(),
                }
                files[body["path"]] = body["file"]
            elif raw:
                body = json.loads(raw)
            calls.append(
                {
                    "operation": operation,
                    "method": self.command,
                    "query": query,
                    "body": body,
                }
            )
            if responses:
                status, payload, headers = responses.pop(0)
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(payload)
                return
            if operation == "download":
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.end_headers()
                self.wfile.write(files[query["path"][0]])
                return
            data = {}
            if operation == "upload":
                data = {
                    "success": True,
                    "file_path": body["path"],
                    "file_size": len(body["file"]),
                }
            elif operation == "list":
                data = {"files": list(files), "truncated": True}
            elif operation == "read":
                data = {"content": files[body["file"]].decode()}
            elif operation == "delete":
                files.pop(body["path"], None)
            payload = json.dumps(
                {"success": True, "message": "ok", "data": data}
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    endpoint = (
        f"http://127.0.0.1:{server.server_port}/"
        "?faasInstanceName=test-instance&Authorization=test-secret"
    )
    try:
        yield SandboxFileClient(endpoint), calls, responses
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_multipart_binary_roundtrip_and_auth_query(file_server, tmp_path):
    client, calls, _ = file_server
    content = bytes(range(256)) * 4097
    local_file = tmp_path / "binary.dat"
    local_file.write_bytes(content)
    remote_path = "/tmp/files/带空格 & report.dat"
    client.post("mkdir", {"path": "/tmp/files", "parents": True})
    uploaded = client.upload(local_file, remote_path)
    assert uploaded["data"]["file_size"] == len(content)
    downloaded = client.download(remote_path, tmp_path / "download.dat")
    assert (tmp_path / "download.dat").read_bytes() == content
    assert downloaded["sha256"] == hashlib.sha256(content).hexdigest()
    assert downloaded["bytes_downloaded"] == len(content)
    assert calls[1]["body"] == {
        "path": remote_path,
        "file": content,
        "filename": "binary.dat",
    }
    assert calls[2]["query"]["path"] == [remote_path]
    for call in calls:
        assert call["query"]["Authorization"] == ["test-secret"]
        assert call["query"]["faasInstanceName"] == ["test-instance"]


@pytest.mark.parametrize(
    ("status", "payload", "expected"),
    [
        (401, b'{"success":false,"message":"unauthorized"}', "HTTP 401"),
        (422, b'{"success":false,"message":"invalid path"}', "HTTP 422"),
        (200, b'{"success":false,"message":"file missing"}', "file missing"),
        (200, b'{"success":true,"data":{"success":false}}', "operation failed"),
        (200, b"invalid JSON", "response is not JSON"),
        (302, b"", "HTTP 302"),
    ],
)
def test_http_and_business_errors(file_server, status, payload, expected):
    client, calls, responses = file_server
    responses.append(
        (status, payload, {"Location": client.url("stat") + "&redirected=true"})
    )
    with pytest.raises(RuntimeError, match=expected):
        client.post("stat", {"path": "/missing"})
    assert len(calls) == 1


def test_download_failure_preserves_destination_and_removes_temporary(
    file_server, tmp_path
):
    client, _, responses = file_server
    destination = tmp_path / "result.bin"
    destination.write_bytes(b"original")
    with pytest.raises(FileExistsError):
        client.download("/remote", destination)
    responses.append((200, b"partial", {"Content-Length": "100"}))
    with pytest.raises(RuntimeError, match="transfer interrupted"):
        client.download("/remote", destination, overwrite=True)
    assert destination.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [destination]


def test_all_file_entrypoints(file_server, monkeypatch, tmp_path):
    client, calls, _ = file_server
    monkeypatch.setattr(_common, "new_file_client", lambda: client)
    download = tmp_path / "download.txt"
    scripts = [
        ("02_mkdir.py", []),
        ("03_upload_file.py", []),
        ("04_query_files.py", ["--recursive"]),
        ("05_read_file.py", []),
        ("06_download_file.py", ["--local-file", str(download)]),
        ("07_delete_file.py", []),
    ]
    for filename, arguments in scripts:
        monkeypatch.setattr(sys, "argv", [filename, *arguments])
        entrypoint(filename).main()
    assert [call["operation"] for call in calls] == [
        "mkdir",
        "upload",
        "list",
        "stat",
        "read",
        "download",
        "delete",
    ]
    assert calls[2]["body"]["recursive"] is True
    assert calls[4]["body"] == {"file": _common.DEFAULT_REMOTE_FILE}
    assert download.read_bytes() == (ROOT / "assets/hello.txt").read_bytes()


@pytest.fixture
def session_env(monkeypatch, tmp_path):
    for name in os.environ:
        if name.startswith(("AGENTKIT_", "VOLC", "BYTEPLUS_")):
            monkeypatch.delenv(name)
    state = tmp_path / "state.json"
    monkeypatch.setenv("AGENTKIT_FILE_STATE", str(state))
    monkeypatch.setenv("AGENTKIT_TOOL_ID", "tool-test")
    monkeypatch.setenv("AGENTKIT_POLL_INTERVAL_SECONDS", "1")
    return state


def test_session_creation_refresh_endpoint_and_deletion(
    session_env, monkeypatch, capsys
):
    from agentkit.sdk.tools.types import CreateSessionResponse, GetSessionResponse
    from agentkit.toolkit.errors import ApiError

    requests = []

    class ControlClient:
        deleted = False

        def create_session(self, request):
            requests.append(request.model_dump(by_alias=True, exclude_none=True))
            assert _common.load_state()["status"] == "create_requested"
            return CreateSessionResponse(SessionId="session-test")

        def get_session(self, request):
            requests.append(request.model_dump(by_alias=True, exclude_none=True))
            if self.deleted:
                raise ApiError("missing", error_code="InvalidResource.NotFound")
            return GetSessionResponse(
                SessionId="session-test",
                Status="Ready",
                Endpoint="https://sandbox.example/?Authorization=fresh-secret",
            )

        def delete_session(self, request):
            requests.append(request.model_dump(by_alias=True, exclude_none=True))
            self.deleted = True

    client = ControlClient()
    monkeypatch.setattr(_common, "new_control_client", lambda: client)
    monkeypatch.setattr(sys, "argv", ["01_create_session.py"])
    create = entrypoint("01_create_session.py")
    create.main()
    state = _common.load_state()
    assert state["status"] == "ready"
    assert state["instance_id"] == "session-test"
    assert session_env.stat().st_mode & 0o777 == 0o600
    assert "fresh-secret" not in session_env.read_text()
    assert "fresh-secret" not in capsys.readouterr().out
    assert requests[0]["Ttl"] == 28800
    assert requests[0]["TtlUnit"] == "second"
    assert _common.new_file_client().endpoint.query == "Authorization=fresh-secret"
    with pytest.raises(ValueError, match="existing session"):
        create.main()
    monkeypatch.setattr(sys, "argv", ["08_delete_session.py"])
    entrypoint("08_delete_session.py").main()
    assert _common.load_state()["status"] == "deleted"


def test_creation_timeout_retains_id(session_env, monkeypatch):
    from agentkit.sdk.tools.types import CreateSessionResponse

    class ControlClient:
        def create_session(self, request):
            return CreateSessionResponse(SessionId="session-timeout")

    create = entrypoint("01_create_session.py")
    monkeypatch.setattr(create, "new_control_client", ControlClient)
    monkeypatch.setattr(sys, "argv", ["01_create_session.py"])

    def timeout(*args):
        raise TimeoutError("not ready")

    monkeypatch.setattr(create, "wait_for_session", timeout)
    with pytest.raises(TimeoutError):
        create.main()
    assert _common.load_state()["instance_id"] == "session-timeout"
    assert _common.load_state()["status"] == "creating"


def test_deletion_does_not_treat_auth_error_as_deleted(session_env, monkeypatch):
    from agentkit.toolkit.errors import ApiError

    _common.save_state(
        {"tool_id": "tool-test", "instance_id": "session-test", "status": "ready"}
    )
    delete = entrypoint("08_delete_session.py")

    class ControlClient:
        def delete_session(self, request):
            raise ApiError("denied", error_code="AccessDenied")

    monkeypatch.setattr(delete, "new_control_client", ControlClient)
    monkeypatch.setattr(sys, "argv", ["08_delete_session.py"])
    with pytest.raises(ApiError):
        delete.main()
    assert _common.load_state()["status"] == "delete_requested"


@pytest.mark.parametrize("action", ["delete", "get"])
@pytest.mark.parametrize("code", ["InvalidResource.NotFound", "AccessDenied"])
def test_deletion_handles_sdk_wrapped_http_errors(
    session_env, monkeypatch, action, code
):
    from agentkit.toolkit.errors import ApiError

    _common.save_state(
        {"tool_id": "tool-test", "instance_id": "session-test", "status": "ready"}
    )
    delete = entrypoint("08_delete_session.py")

    def fail():
        payload = {"ResponseMetadata": {"Error": {"Code": code}}}
        try:
            raise Exception(json.dumps(payload).encode())
        except Exception as exc:
            raise ApiError(f"Failed request: {exc}") from exc

    class ControlClient:
        def delete_session(self, request):
            if action == "delete":
                fail()

        def get_session(self, request):
            fail()

    monkeypatch.setattr(delete, "new_control_client", ControlClient)
    monkeypatch.setattr(sys, "argv", ["08_delete_session.py"])
    if code == "AccessDenied":
        with pytest.raises(ApiError):
            delete.main()
        assert _common.load_state()["status"] == "delete_requested"
    else:
        delete.main()
        assert _common.load_state()["status"] == "deleted"


def test_target_mismatch_and_not_ready(session_env, monkeypatch):
    from agentkit.sdk.tools.types import GetSessionResponse

    state = {"tool_id": "tool-other", "instance_id": "session-test"}
    with pytest.raises(ValueError, match="ToolId differs"):
        _common.resolve_tool_id(state)
    monkeypatch.setenv("AGENTKIT_SESSION_ID", "session-other")
    with pytest.raises(ValueError, match="SessionId differs"):
        _common.resolve_session_id(state)
    monkeypatch.setenv("AGENTKIT_SESSION_ID", "session-test")
    monkeypatch.setenv("AGENTKIT_SANDBOX_TOOL_ID", "conflicting")
    with pytest.raises(ValueError, match="must match"):
        _common.resolve_tool_id({})
    monkeypatch.delenv("AGENTKIT_SANDBOX_TOOL_ID")

    class ControlClient:
        def get_session(self, request):
            return GetSessionResponse(SessionId="session-test", Status="Creating")

    monkeypatch.setattr(_common, "new_control_client", ControlClient)
    with pytest.raises(RuntimeError, match="not ready"):
        _common.new_file_client()


def test_every_script_help():
    for script in ROOT.glob("[0-9][0-9]_*.py"):
        result = subprocess.run(
            [sys.executable, str(script), "--help"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        assert result.returncode == 0, result.stderr
