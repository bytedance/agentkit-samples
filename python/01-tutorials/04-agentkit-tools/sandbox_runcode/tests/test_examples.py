"""RunCode HTTP contracts and lifecycle tests without cloud resources."""

import importlib.util
import json
import os
import subprocess
import sys
import threading
from types import SimpleNamespace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

import _common
from _runcode_client import execute_code

ROOT = Path(__file__).resolve().parents[1]


def entrypoint(filename):
    spec = importlib.util.spec_from_file_location(filename, ROOT / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def success():
    return {
        "success": True,
        "message": "Code executed",
        "data": {
            "status": "ok",
            "session_id": "kernel-test",
            "outputs": [{"output_type": "stream", "name": "stdout", "text": "6\n"}],
        },
    }


@pytest.fixture
def server():
    calls = []
    responses = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            parsed = urlsplit(self.path)
            calls.append(
                {
                    "path": parsed.path,
                    "query": parse_qs(parsed.query),
                    "body": json.loads(raw),
                }
            )
            status, payload = responses.pop(0) if responses else (200, success())
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Location", "/unexpected")
            self.end_headers()
            self.wfile.write(
                payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            )

    http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    endpoint = (
        f"http://127.0.0.1:{http.server_port}/"
        "?faasInstanceName=instance-test&Authorization=test%2Bsecret"
    )
    try:
        yield endpoint, calls, responses
    finally:
        http.shutdown()
        http.server_close()
        thread.join(timeout=5)


def test_direct_request_and_full_response(server, capsys):
    endpoint, calls, _ = server
    body = {"code": "print(sum([1, 2, 3]))", "kernel_name": "python3", "timeout": 30}
    payload = execute_code(endpoint, body, 60)
    assert payload["data"]["outputs"][0]["text"] == "6\n"
    assert calls == [
        {
            "path": "/v1/jupyter/execute",
            "query": {
                "faasInstanceName": ["instance-test"],
                "Authorization": ["test+secret"],
            },
            "body": body,
        }
    ]
    output = json.loads(capsys.readouterr().out)
    assert output == {"http_status": 200, "response": payload}


@pytest.mark.parametrize(
    ("status", "payload", "message"),
    [
        (401, {"success": False}, "HTTP 401"),
        (503, {"success": False}, "HTTP 503"),
        (302, {"success": False}, "HTTP 302"),
        (200, b"not JSON", "non-JSON"),
        (200, {"success": False}, "API reported failure"),
        (200, {"success": True}, "data object"),
        (200, {"success": True, "data": {"status": "ok"}}, "missing outputs"),
        (
            200,
            {"success": True, "data": {"status": "error", "outputs": []}},
            "execution failed",
        ),
        (
            200,
            {"success": True, "data": {"status": "timeout", "outputs": []}},
            "execution failed",
        ),
        (
            200,
            {
                "success": True,
                "data": {
                    "status": "ok",
                    "outputs": [{"output_type": "error", "ename": "ZeroDivisionError"}],
                },
            },
            "execution failed",
        ),
        (
            200,
            {"success": True, "data": {"status": "busy", "outputs": []}},
            "Unexpected RunCode status",
        ),
    ],
)
def test_http_and_execution_errors_are_not_retried(server, status, payload, message):
    endpoint, calls, responses = server
    responses.append((status, payload))
    with pytest.raises(RuntimeError, match=message):
        execute_code(endpoint, {"code": "1 / 0"}, 60)
    assert len(calls) == 1


@pytest.fixture
def environment(monkeypatch, tmp_path):
    for name in os.environ:
        if name.startswith(("AGENTKIT_", "VOLC", "BYTEPLUS_")):
            monkeypatch.delenv(name)
    path = tmp_path / "state.json"
    monkeypatch.setenv("AGENTKIT_RUNCODE_STATE", str(path))
    monkeypatch.setenv("AGENTKIT_TOOL_ID", "tool-test")
    return path


def test_execution_refreshes_endpoint_and_reads_utf8_file(
    server, environment, monkeypatch, tmp_path
):
    from agentkit.sdk.tools.types import GetSessionResponse

    endpoint, calls, _ = server
    control_calls = []

    class Client:
        def get_session(self, request):
            control_calls.append(request.model_dump(by_alias=True))
            return GetSessionResponse(
                SessionId="sandbox-test", Status="Ready", Endpoint=endpoint
            )

    _common.save_state(
        {"tool_id": "tool-test", "instance_id": "sandbox-test", "status": "ready"}
    )
    original = environment.read_bytes()
    code_file = tmp_path / "hello.py"
    code_file.write_text("print('你好')\n", encoding="utf-8")
    run = entrypoint("02_run_code.py")
    monkeypatch.setattr(run, "new_control_client", Client)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "02_run_code.py",
            "--code-file",
            str(code_file),
            "--timeout",
            "90",
            "--kernel-session-id",
            "shared-kernel",
        ],
    )
    run.main()
    assert control_calls == [{"ToolId": "tool-test", "SessionId": "sandbox-test"}]
    assert calls[0]["body"] == {
        "code": "print('你好')\n",
        "timeout": 90,
        "kernel_name": "python3",
        "session_id": "shared-kernel",
    }
    assert environment.read_bytes() == original


@pytest.mark.parametrize(
    "arguments",
    [
        ["--timeout", "0"],
        ["--kernel-name", ""],
        ["--kernel-session-id", " "],
        ["--code-file", "/nonexistent/example.py"],
    ],
)
def test_invalid_arguments_fail_before_cloud_calls(environment, monkeypatch, arguments):
    run = entrypoint("02_run_code.py")

    def unexpected_call():
        pytest.fail("invalid arguments must not query cloud resources")

    monkeypatch.setattr(run, "new_control_client", unexpected_call)
    monkeypatch.setattr(sys, "argv", ["02_run_code.py", *arguments])
    with pytest.raises((ValueError, OSError)):
        run.main()


@pytest.mark.parametrize("mismatch", [False, True])
def test_unready_or_wrong_session_never_executes(environment, monkeypatch, mismatch):
    from agentkit.sdk.tools.types import GetSessionResponse

    run = entrypoint("02_run_code.py")
    monkeypatch.setenv("AGENTKIT_SESSION_ID", "sandbox-test")
    monkeypatch.setattr(sys, "argv", ["02_run_code.py"])

    class Client:
        def get_session(self, request):
            return GetSessionResponse(
                SessionId="other" if mismatch else "sandbox-test",
                Status="Creating",
                Endpoint="https://sandbox.example/",
            )

    def unexpected_execution(*args):
        pytest.fail("unready or mismatched session must not execute code")

    monkeypatch.setattr(run, "new_control_client", Client)
    monkeypatch.setattr(run, "execute_code", unexpected_execution)
    with pytest.raises(RuntimeError):
        run.main()


def test_creation_and_deletion_with_sdk_wrapped_not_found(environment, monkeypatch):
    from agentkit.sdk.tools.types import CreateSessionResponse, GetSessionResponse
    from agentkit.toolkit.errors import ApiError

    class Client:
        deleted = False

        def create_session(self, request):
            assert _common.load_state()["status"] == "create_requested"
            assert request.ttl == 28800
            return CreateSessionResponse(SessionId="sandbox-test")

        def get_session(self, request):
            if self.deleted:
                try:
                    raise Exception(
                        b'{"ResponseMetadata":{"Error":{"Code":"InvalidResource.NotFound"}}}'
                    )
                except Exception as exc:
                    raise ApiError("not found") from exc
            return GetSessionResponse(
                SessionId="sandbox-test",
                Status="Ready",
                Endpoint="https://sandbox.example/?Authorization=test-secret",
            )

        def delete_session(self, request):
            assert request.session_id == "sandbox-test"
            self.deleted = True

    client = Client()
    create = entrypoint("01_create_session.py")
    monkeypatch.setattr(create, "new_control_client", lambda: client)
    monkeypatch.setattr(sys, "argv", ["01_create_session.py"])
    create.main()
    assert _common.load_state()["status"] == "ready"
    assert environment.stat().st_mode & 0o777 == 0o600
    assert "test-secret" not in environment.read_text()
    with pytest.raises(ValueError, match="existing session"):
        create.main()
    delete = entrypoint("03_delete_session.py")
    monkeypatch.setattr(delete, "new_control_client", lambda: client)
    monkeypatch.setattr(sys, "argv", ["03_delete_session.py"])
    delete.main()
    assert _common.load_state()["status"] == "deleted"


def test_all_scripts_help():
    for script in ROOT.glob("[0-9][0-9]_*.py"):
        result = subprocess.run(
            [sys.executable, str(script), "--help"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        assert result.returncode == 0, result.stderr


def test_veadk_tool_schema_and_endpoint_execution(
    server, environment, monkeypatch, capsys
):
    pytest.importorskip("google.adk")
    from agentkit.sdk.tools.types import GetSessionResponse
    from google.adk.tools import FunctionTool
    import veadk_run_code

    endpoint, calls, responses = server
    monkeypatch.setenv("AGENTKIT_SESSION_ID", "sandbox-test")

    class Client:
        def get_session(self, request):
            assert request.session_id == "sandbox-test"
            return GetSessionResponse(
                SessionId="sandbox-test", Status="Ready", Endpoint=endpoint
            )

    monkeypatch.setattr(veadk_run_code, "new_control_client", Client)
    declaration = FunctionTool(veadk_run_code.run_code)._get_declaration()
    schema = declaration.parameters_json_schema or declaration.parameters.model_dump()
    assert "tool_context" not in schema["properties"]
    assert {"code", "language", "timeout", "hard_timeout"} <= schema[
        "properties"
    ].keys()
    context = SimpleNamespace(
        _invocation_context=SimpleNamespace(
            agent=SimpleNamespace(name="agent"),
            user_id="user",
            session=SimpleNamespace(id="conversation"),
        )
    )
    result = veadk_run_code.run_code(
        code="print(6)",
        language="python3",
        tool_context=context,
        timeout=60,
        hard_timeout=60,
    )
    assert json.loads(result)["data"]["outputs"][0]["text"] == "6\n"
    assert calls[0]["body"]["timeout"] == 60
    assert calls[0]["query"]["Authorization"] == ["test+secret"]
    assert capsys.readouterr().out == ""
    veadk_run_code.run_code("print(7)", "python3", context)
    assert calls[0]["body"]["session_id"] == calls[1]["body"]["session_id"]
    context._invocation_context.user_id = "another-user"
    veadk_run_code.run_code("print(8)", "python3", context)
    assert calls[0]["body"]["session_id"] != calls[2]["body"]["session_id"]
    responses.append(
        (200, {"success": True, "data": {"status": "error", "outputs": []}})
    )
    with pytest.raises(RuntimeError, match="execution failed"):
        veadk_run_code.run_code("1 / 0", "python3", context)


@pytest.mark.parametrize(
    "overrides",
    [{"timeout": 0}, {"hard_timeout": 301}, {"language": " bash "}, {"language": ""}],
)
def test_veadk_invalid_input_never_queries_cloud(monkeypatch, overrides):
    pytest.importorskip("google.adk")
    import veadk_run_code

    def unexpected_call():
        pytest.fail("invalid arguments must not query the cloud")

    monkeypatch.setattr(veadk_run_code, "new_control_client", unexpected_call)
    arguments = {
        "code": "print(1)",
        "language": "python3",
        "tool_context": None,
        **overrides,
    }
    with pytest.raises(ValueError):
        veadk_run_code.run_code(**arguments)


@pytest.fixture
def veadk_lifecycle(environment, monkeypatch):
    pytest.importorskip("google.adk")
    from agentkit.sdk.tools.types import CreateSessionResponse, ResumeSessionResponse
    import veadk_run_code

    calls = []
    sessions = []
    listings = []
    execution_calls = []

    class Client:
        def list_sessions(self, request):
            calls.append(("list", request))
            response = listings.pop(0)
            if isinstance(response, Exception):
                raise response
            return response

        def get_session(self, request):
            calls.append(("get", request.session_id))
            response = sessions.pop(0)
            if isinstance(response, Exception):
                raise response
            return response

        def create_session(self, request):
            calls.append(("create", request))
            assert _common.load_state()["status"] == "create_requested"
            return CreateSessionResponse(SessionId="sandbox-new")

        def resume_session(self, request):
            calls.append(("resume", request.session_id))
            return ResumeSessionResponse(SessionId=request.session_id)

    def execute(endpoint, body, **kwargs):
        execution_calls.append((endpoint, body))
        return success()

    client = Client()
    monkeypatch.setattr(veadk_run_code, "new_control_client", lambda: client)
    monkeypatch.setattr(veadk_run_code, "execute_code", execute)
    monkeypatch.setattr(_common.time, "sleep", lambda seconds: None)
    context = SimpleNamespace(
        _invocation_context=SimpleNamespace(
            agent=SimpleNamespace(name="agent"),
            user_id="user",
            session=SimpleNamespace(id="conversation"),
        )
    )
    return SimpleNamespace(
        module=veadk_run_code,
        client=client,
        calls=calls,
        sessions=sessions,
        listings=listings,
        executions=execution_calls,
        run=lambda: veadk_run_code.run_code("print(6)", "python3", context),
    )


def test_veadk_creates_when_no_session_is_configured(veadk_lifecycle, monkeypatch):
    from agentkit.sdk.tools.types import GetSessionResponse, ListSessionsResponse

    lifecycle = veadk_lifecycle
    monkeypatch.setenv("AGENTKIT_SESSION_TTL_SECONDS", "300")
    monkeypatch.setenv("AGENTKIT_USER_SESSION_ID", "logical-test")
    lifecycle.listings.extend(
        [
            ListSessionsResponse(SessionInfos=[]),
            ListSessionsResponse(
                SessionInfos=[
                    {"SessionId": "sandbox-new", "UserSessionId": "logical-test"}
                ]
            ),
        ]
    )
    lifecycle.sessions.extend(
        [
            GetSessionResponse(SessionId="sandbox-new", Status="Creating"),
            GetSessionResponse(
                SessionId="sandbox-new",
                Status="Ready",
                Endpoint="https://fresh/",
                UserSessionId="logical-test",
            ),
            GetSessionResponse(
                SessionId="sandbox-new",
                Status="Running",
                Endpoint="https://next/",
                UserSessionId="logical-test",
            ),
        ]
    )
    assert json.loads(lifecycle.run()) == success()
    request = lifecycle.calls[1][1]
    assert request.tool_id == "tool-test"
    assert request.ttl == 300
    assert request.ttl_unit == "second"
    assert request.user_session_id == "logical-test"
    state = _common.load_state()
    assert state["instance_id"] == "sandbox-new"
    assert state["status"] == "ready"
    assert "endpoint" not in state
    lifecycle.run()
    assert [operation for operation, _ in lifecycle.calls] == [
        "list",
        "create",
        "get",
        "get",
        "list",
        "get",
    ]
    assert [endpoint for endpoint, _ in lifecycle.executions] == [
        "https://fresh/",
        "https://next/",
    ]


@pytest.mark.parametrize(
    "code", ["InvalidResource.NotFound", "ResourceNotFound", "SessionNotFound"]
)
@pytest.mark.parametrize("wrapped", [False, True])
def test_veadk_replaces_missing_session_and_reuses_it(
    veadk_lifecycle, environment, monkeypatch, code, wrapped
):
    from agentkit.sdk.tools.types import GetSessionResponse
    from agentkit.toolkit.errors import ApiError

    lifecycle = veadk_lifecycle
    monkeypatch.setenv("AGENTKIT_SESSION_ID", "sandbox-old")
    _common.save_state(
        {"tool_id": "tool-test", "instance_id": "sandbox-old", "status": "ready"}
    )
    error = ApiError("not found")
    if wrapped:
        error.__cause__ = Exception(
            json.dumps({"ResponseMetadata": {"Error": {"Code": code}}}).encode()
        )
    else:
        error.error_code = code
    lifecycle.sessions.extend(
        [
            error,
            GetSessionResponse(
                SessionId="sandbox-new", Status="Ready", Endpoint="https://fresh/"
            ),
            GetSessionResponse(
                SessionId="sandbox-new", Status="Ready", Endpoint="https://fresh/"
            ),
        ]
    )
    lifecycle.run()
    lifecycle.run()
    assert [operation for operation, _ in lifecycle.calls] == [
        "get",
        "create",
        "get",
        "get",
    ]
    assert _common.load_state()["replaced_session_id"] == "sandbox-old"
    assert _common.resolve_session_id(_common.load_state()) == "sandbox-new"
    assert os.environ["AGENTKIT_SESSION_ID"] == "sandbox-old"
    assert environment.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("status", ["Paused", "paused", "PAUSED"])
def test_veadk_resumes_paused_session_with_fresh_endpoint(
    veadk_lifecycle, monkeypatch, status
):
    from agentkit.sdk.tools.types import GetSessionResponse

    lifecycle = veadk_lifecycle
    monkeypatch.setenv("AGENTKIT_SESSION_ID", "sandbox-test")
    lifecycle.sessions.extend(
        [
            GetSessionResponse(
                SessionId="sandbox-test", Status=status, Endpoint="https://stale/"
            ),
            GetSessionResponse(SessionId="sandbox-test", Status="Resuming"),
            GetSessionResponse(
                SessionId="sandbox-test", Status="Ready", Endpoint="https://fresh/"
            ),
        ]
    )
    lifecycle.run()
    assert lifecycle.calls == [
        ("get", "sandbox-test"),
        ("resume", "sandbox-test"),
        ("get", "sandbox-test"),
        ("get", "sandbox-test"),
    ]
    assert lifecycle.executions[0][0] == "https://fresh/"
    assert _common.load_state()["status"] == "ready"
    assert "resume_requested_at" in _common.load_state()


@pytest.mark.parametrize("status", ["Creating", "Resuming", "Ready"])
def test_veadk_waits_for_endpoint_without_mutations(
    veadk_lifecycle, monkeypatch, status
):
    from agentkit.sdk.tools.types import GetSessionResponse

    lifecycle = veadk_lifecycle
    monkeypatch.setenv("AGENTKIT_SESSION_ID", "sandbox-test")
    lifecycle.sessions.extend(
        [
            GetSessionResponse(SessionId="sandbox-test", Status=status),
            GetSessionResponse(
                SessionId="sandbox-test", Status="Ready", Endpoint="https://fresh/"
            ),
        ]
    )
    lifecycle.run()
    assert lifecycle.calls == [("get", "sandbox-test"), ("get", "sandbox-test")]
    assert lifecycle.executions[0][0] == "https://fresh/"


@pytest.mark.parametrize("code", ["AccessDenied", "InternalError", ""])
def test_veadk_query_errors_never_create_or_execute(veadk_lifecycle, monkeypatch, code):
    from agentkit.toolkit.errors import ApiError

    lifecycle = veadk_lifecycle
    monkeypatch.setenv("AGENTKIT_SESSION_ID", "sandbox-test")
    error = ApiError("query failed")
    error.error_code = code
    lifecycle.sessions.append(error)
    with pytest.raises(ApiError):
        lifecycle.run()
    assert lifecycle.calls == [("get", "sandbox-test")]
    assert lifecycle.executions == []
    assert _common.load_state() == {}


@pytest.mark.parametrize("status", ["Failed", "Deleted", "Terminated", "Error"])
def test_veadk_terminal_sessions_never_execute(veadk_lifecycle, monkeypatch, status):
    from agentkit.sdk.tools.types import GetSessionResponse

    lifecycle = veadk_lifecycle
    monkeypatch.setenv("AGENTKIT_SESSION_ID", "sandbox-test")
    lifecycle.sessions.append(
        GetSessionResponse(
            SessionId="sandbox-test", Status=status, Endpoint="https://stale/"
        )
    )
    with pytest.raises(RuntimeError, match="Session entered"):
        lifecycle.run()
    assert lifecycle.calls == [("get", "sandbox-test")]
    assert lifecycle.executions == []


def test_veadk_unknown_create_result_blocks_duplicate_creation(
    veadk_lifecycle, monkeypatch
):
    from agentkit.sdk.tools.types import CreateSessionResponse

    lifecycle = veadk_lifecycle
    monkeypatch.setattr(
        lifecycle.client, "create_session", lambda request: CreateSessionResponse()
    )
    with pytest.raises(RuntimeError, match="missing SessionId"):
        lifecycle.run()
    state = _common.load_state()
    assert state["status"] == "create_requested"
    assert state["user_session_id"].startswith("runcode-demo-")
    with pytest.raises(RuntimeError, match="recover it with ListSessions"):
        lifecycle.run()
    assert lifecycle.executions == []


def test_veadk_create_wait_timeout_preserves_id_for_retry(veadk_lifecycle, monkeypatch):
    from agentkit.sdk.tools.types import GetSessionResponse

    lifecycle = veadk_lifecycle
    wait_for_session = lifecycle.module.wait_for_session

    def timed_out(*args):
        assert _common.load_state()["instance_id"] == "sandbox-new"
        raise TimeoutError("not ready yet")

    monkeypatch.setattr(lifecycle.module, "wait_for_session", timed_out)
    with pytest.raises(TimeoutError):
        lifecycle.run()
    assert _common.load_state()["status"] == "creating"
    assert lifecycle.executions == []
    monkeypatch.setattr(lifecycle.module, "wait_for_session", wait_for_session)
    lifecycle.sessions.append(
        GetSessionResponse(
            SessionId="sandbox-new", Status="Ready", Endpoint="https://fresh/"
        )
    )
    lifecycle.run()
    assert [operation for operation, _ in lifecycle.calls] == ["create", "get"]


def test_veadk_resume_checks_returned_session_id(veadk_lifecycle, monkeypatch):
    from agentkit.sdk.tools.types import GetSessionResponse, ResumeSessionResponse

    lifecycle = veadk_lifecycle
    monkeypatch.setenv("AGENTKIT_SESSION_ID", "sandbox-test")
    lifecycle.sessions.append(
        GetSessionResponse(SessionId="sandbox-test", Status="Paused")
    )
    monkeypatch.setattr(
        lifecycle.client,
        "resume_session",
        lambda request: ResumeSessionResponse(SessionId="other"),
    )
    with pytest.raises(RuntimeError, match="ResumeSession returned a different"):
        lifecycle.run()
    assert lifecycle.executions == []


def test_veadk_replacement_does_not_allow_unrelated_session(
    veadk_lifecycle, monkeypatch
):
    monkeypatch.setenv("AGENTKIT_SESSION_ID", "sandbox-unrelated")
    _common.save_state(
        {
            "tool_id": "tool-test",
            "instance_id": "sandbox-new",
            "replaced_session_id": "sandbox-old",
        }
    )
    with pytest.raises(ValueError, match="SessionId differs"):
        veadk_lifecycle.run()
    assert veadk_lifecycle.calls == []


def test_veadk_create_transport_failure_blocks_duplicate_creation(
    veadk_lifecycle, monkeypatch
):
    lifecycle = veadk_lifecycle
    create_calls = []

    def failed_create(request):
        create_calls.append(request)
        raise TimeoutError("creation response lost")

    monkeypatch.setattr(lifecycle.client, "create_session", failed_create)
    with pytest.raises(TimeoutError):
        lifecycle.run()
    with pytest.raises(RuntimeError, match="recover it with ListSessions"):
        lifecycle.run()
    assert len(create_calls) == 1
    assert lifecycle.executions == []


@pytest.mark.parametrize("resume_error", [False, True])
def test_veadk_resume_failure_never_executes(
    veadk_lifecycle, monkeypatch, resume_error
):
    from agentkit.sdk.tools.types import GetSessionResponse

    lifecycle = veadk_lifecycle
    monkeypatch.setenv("AGENTKIT_SESSION_ID", "sandbox-test")
    lifecycle.sessions.append(
        GetSessionResponse(SessionId="sandbox-test", Status="Paused")
    )

    def timed_out(*args):
        raise TimeoutError("resume timed out")

    if resume_error:
        monkeypatch.setattr(lifecycle.client, "resume_session", timed_out)
    else:
        monkeypatch.setattr(lifecycle.module, "wait_for_session", timed_out)
    with pytest.raises(TimeoutError):
        lifecycle.run()
    assert all(operation != "create" for operation, _ in lifecycle.calls)
    assert lifecycle.executions == []
    if not resume_error:
        assert _common.load_state()["status"] == "resuming"
        assert _common.load_state()["instance_id"] == "sandbox-test"


def test_veadk_get_session_mismatch_never_executes(veadk_lifecycle, monkeypatch):
    from agentkit.sdk.tools.types import GetSessionResponse

    lifecycle = veadk_lifecycle
    monkeypatch.setenv("AGENTKIT_SESSION_ID", "sandbox-test")
    lifecycle.sessions.append(
        GetSessionResponse(SessionId="other", Status="Ready", Endpoint="https://wrong/")
    )
    with pytest.raises(RuntimeError, match="GetSession returned a different"):
        lifecycle.run()
    assert lifecycle.calls == [("get", "sandbox-test")]
    assert lifecycle.executions == []


@pytest.mark.parametrize("status", ["Ready", "Paused"])
@pytest.mark.parametrize("saved_id", [None, "sandbox-stale"])
def test_veadk_finds_logical_session_without_local_id(
    veadk_lifecycle, monkeypatch, status, saved_id
):
    from agentkit.sdk.tools.types import GetSessionResponse, ListSessionsResponse

    lifecycle = veadk_lifecycle
    monkeypatch.setenv("AGENTKIT_USER_SESSION_ID", " logical-test ")
    if saved_id:
        _common.save_state(
            {
                "tool_id": "tool-test",
                "instance_id": saved_id,
                "user_session_id": "logical-test",
            }
        )
    lifecycle.listings.append(
        ListSessionsResponse(
            SessionInfos=[
                {
                    "SessionId": "sandbox-existing",
                    "UserSessionId": "logical-test",
                    "Endpoint": "https://listed-stale/",
                }
            ]
        )
    )
    lifecycle.sessions.append(
        GetSessionResponse(
            SessionId="sandbox-existing",
            Status=status,
            Endpoint="https://fresh/",
            UserSessionId="logical-test",
        )
    )
    if status == "Paused":
        lifecycle.sessions.append(
            GetSessionResponse(
                SessionId="sandbox-existing",
                Status="Ready",
                Endpoint="https://resumed/",
                UserSessionId="logical-test",
            )
        )
    lifecycle.run()
    request = lifecycle.calls[0][1]
    assert request.model_dump(by_alias=True, exclude_none=True) == {
        "ToolId": "tool-test",
        "MaxResults": 100,
        "Filters": [{"Name": "UserSessionId", "Values": ["logical-test"]}],
    }
    assert lifecycle.calls[1] == ("get", "sandbox-existing")
    assert all(operation != "create" for operation, _ in lifecycle.calls)
    assert lifecycle.executions[0][0] == (
        "https://resumed/" if status == "Paused" else "https://fresh/"
    )
    state = _common.load_state()
    assert state["instance_id"] == "sandbox-existing"
    assert state["user_session_id"] == "logical-test"
    assert _common.resolve_session_id(state) == "sandbox-existing"


def test_veadk_logical_lookup_paginates_before_creating(veadk_lifecycle, monkeypatch):
    from agentkit.sdk.tools.types import GetSessionResponse, ListSessionsResponse

    lifecycle = veadk_lifecycle
    monkeypatch.setenv("AGENTKIT_USER_SESSION_ID", "logical-test")
    lifecycle.listings.extend(
        [
            ListSessionsResponse(SessionInfos=[], NextToken="next-page"),
            ListSessionsResponse(
                SessionInfos=[
                    {"SessionId": "sandbox-existing", "UserSessionId": "logical-test"}
                ]
            ),
        ]
    )
    lifecycle.sessions.append(
        GetSessionResponse(
            SessionId="sandbox-existing",
            Status="Ready",
            Endpoint="https://fresh/",
            UserSessionId="logical-test",
        )
    )
    lifecycle.run()
    assert [operation for operation, _ in lifecycle.calls] == ["list", "list", "get"]
    assert lifecycle.calls[1][1].next_token == "next-page"


@pytest.mark.parametrize("across_pages", [False, True])
def test_veadk_duplicate_logical_sessions_fail_without_mutation(
    veadk_lifecycle, monkeypatch, across_pages
):
    from agentkit.sdk.tools.types import ListSessionsResponse

    lifecycle = veadk_lifecycle
    monkeypatch.setenv("AGENTKIT_USER_SESSION_ID", "logical-test")
    matches = [
        {"SessionId": "sandbox-first", "UserSessionId": "logical-test"},
        {"SessionId": "sandbox-second", "UserSessionId": "logical-test"},
    ]
    if across_pages:
        lifecycle.listings.extend(
            [
                ListSessionsResponse(SessionInfos=matches[:1], NextToken="next-page"),
                ListSessionsResponse(SessionInfos=matches[1:]),
            ]
        )
    else:
        lifecycle.listings.append(ListSessionsResponse(SessionInfos=matches))
    with pytest.raises(RuntimeError, match="Multiple sessions"):
        lifecycle.run()
    assert all(operation == "list" for operation, _ in lifecycle.calls)
    assert lifecycle.executions == []
    assert _common.load_state() == {}


def test_veadk_logical_lookup_errors_never_create(veadk_lifecycle, monkeypatch):
    from agentkit.toolkit.errors import ApiError

    lifecycle = veadk_lifecycle
    monkeypatch.setenv("AGENTKIT_USER_SESSION_ID", "logical-test")
    error = ApiError("permission denied", error_code="AccessDenied")
    lifecycle.listings.append(error)
    with pytest.raises(ApiError):
        lifecycle.run()
    assert len(lifecycle.calls) == 1
    assert lifecycle.calls[0][0] == "list"
    assert lifecycle.executions == []
    assert _common.load_state() == {}


@pytest.mark.parametrize(
    "match",
    [
        {"SessionId": "sandbox-other", "UserSessionId": "different"},
        {"SessionId": "sandbox-other"},
        {"UserSessionId": "logical-test"},
    ],
)
def test_veadk_invalid_logical_lookup_response_fails(
    veadk_lifecycle, monkeypatch, match
):
    from agentkit.sdk.tools.types import ListSessionsResponse

    lifecycle = veadk_lifecycle
    monkeypatch.setenv("AGENTKIT_USER_SESSION_ID", "logical-test")
    lifecycle.listings.append(ListSessionsResponse(SessionInfos=[match]))
    with pytest.raises(RuntimeError, match="invalid UserSessionId match"):
        lifecycle.run()
    assert lifecycle.executions == []


def test_veadk_logical_get_identity_mismatch_fails(veadk_lifecycle, monkeypatch):
    from agentkit.sdk.tools.types import GetSessionResponse, ListSessionsResponse

    lifecycle = veadk_lifecycle
    monkeypatch.setenv("AGENTKIT_USER_SESSION_ID", "logical-test")
    lifecycle.listings.append(
        ListSessionsResponse(
            SessionInfos=[
                {"SessionId": "sandbox-existing", "UserSessionId": "logical-test"}
            ]
        )
    )
    lifecycle.sessions.append(
        GetSessionResponse(
            SessionId="sandbox-existing",
            Status="Ready",
            Endpoint="https://wrong/",
            UserSessionId="different",
        )
    )
    with pytest.raises(RuntimeError, match="different UserSessionId"):
        lifecycle.run()
    assert lifecycle.executions == []
    assert _common.load_state() == {}


def test_veadk_logical_lookup_repeated_token_fails(veadk_lifecycle, monkeypatch):
    from agentkit.sdk.tools.types import ListSessionsResponse

    lifecycle = veadk_lifecycle
    monkeypatch.setenv("AGENTKIT_USER_SESSION_ID", "logical-test")
    lifecycle.listings.extend(
        [ListSessionsResponse(SessionInfos=[], NextToken="same")] * 2
    )
    with pytest.raises(RuntimeError, match="repeated NextToken"):
        lifecycle.run()
    assert lifecycle.executions == []


def test_veadk_logical_config_conflict_fails_before_cloud(veadk_lifecycle, monkeypatch):
    monkeypatch.setenv("AGENTKIT_USER_SESSION_ID", "logical-new")
    _common.save_state({"tool_id": "tool-test", "user_session_id": "logical-old"})
    with pytest.raises(ValueError, match="UserSessionId differs"):
        veadk_lifecycle.run()
    assert veadk_lifecycle.calls == []


def test_veadk_logical_lookup_conflicting_explicit_id_fails(
    veadk_lifecycle, monkeypatch
):
    from agentkit.sdk.tools.types import ListSessionsResponse

    lifecycle = veadk_lifecycle
    monkeypatch.setenv("AGENTKIT_USER_SESSION_ID", "logical-test")
    monkeypatch.setenv("AGENTKIT_SESSION_ID", "sandbox-other")
    lifecycle.listings.append(
        ListSessionsResponse(
            SessionInfos=[
                {"SessionId": "sandbox-existing", "UserSessionId": "logical-test"}
            ]
        )
    )
    with pytest.raises(ValueError, match="does not match"):
        lifecycle.run()
    assert lifecycle.executions == []
    assert _common.load_state() == {}


@pytest.mark.parametrize("found", [False, True])
def test_veadk_logical_lookup_recovers_unknown_creation(
    veadk_lifecycle, monkeypatch, found
):
    from agentkit.sdk.tools.types import GetSessionResponse, ListSessionsResponse

    lifecycle = veadk_lifecycle
    monkeypatch.setenv("AGENTKIT_USER_SESSION_ID", "logical-test")
    _common.save_state(
        {
            "tool_id": "tool-test",
            "user_session_id": "logical-test",
            "status": "create_requested",
        }
    )
    matches = (
        [{"SessionId": "sandbox-existing", "UserSessionId": "logical-test"}]
        if found
        else []
    )
    lifecycle.listings.append(ListSessionsResponse(SessionInfos=matches))
    if found:
        lifecycle.sessions.append(
            GetSessionResponse(
                SessionId="sandbox-existing",
                Status="Ready",
                Endpoint="https://fresh/",
                UserSessionId="logical-test",
            )
        )
        lifecycle.run()
        assert _common.load_state()["instance_id"] == "sandbox-existing"
        assert _common.load_state()["status"] == "ready"
    else:
        with pytest.raises(RuntimeError, match="recover it with ListSessions"):
            lifecycle.run()
        assert _common.load_state()["status"] == "create_requested"
    assert all(operation != "create" for operation, _ in lifecycle.calls)


def test_veadk_logical_match_disappears_before_get(veadk_lifecycle, monkeypatch):
    from agentkit.sdk.tools.types import GetSessionResponse, ListSessionsResponse
    from agentkit.toolkit.errors import ApiError

    lifecycle = veadk_lifecycle
    monkeypatch.setenv("AGENTKIT_USER_SESSION_ID", "logical-test")
    lifecycle.listings.append(
        ListSessionsResponse(
            SessionInfos=[
                {"SessionId": "sandbox-gone", "UserSessionId": "logical-test"}
            ]
        )
    )
    lifecycle.sessions.extend(
        [
            ApiError("missing", error_code="SessionNotFound"),
            GetSessionResponse(
                SessionId="sandbox-new",
                Status="Ready",
                Endpoint="https://fresh/",
                UserSessionId="logical-test",
            ),
        ]
    )
    lifecycle.run()
    assert [operation for operation, _ in lifecycle.calls] == [
        "list",
        "get",
        "create",
        "get",
    ]
    assert lifecycle.calls[2][1].user_session_id == "logical-test"


def test_veadk_logical_empty_lookup_does_not_use_cached_instance(
    veadk_lifecycle, monkeypatch
):
    from agentkit.sdk.tools.types import GetSessionResponse, ListSessionsResponse

    lifecycle = veadk_lifecycle
    monkeypatch.setenv("AGENTKIT_USER_SESSION_ID", "logical-test")
    _common.save_state(
        {
            "tool_id": "tool-test",
            "instance_id": "sandbox-cached",
            "user_session_id": "logical-test",
        }
    )
    lifecycle.listings.append(ListSessionsResponse(SessionInfos=[]))
    lifecycle.sessions.append(
        GetSessionResponse(
            SessionId="sandbox-new",
            Status="Ready",
            Endpoint="https://fresh/",
            UserSessionId="logical-test",
        )
    )
    lifecycle.run()
    assert [operation for operation, _ in lifecycle.calls] == ["list", "create", "get"]
    assert _common.load_state()["replaced_session_id"] == "sandbox-cached"


def test_veadk_logical_identity_checked_after_resume(veadk_lifecycle, monkeypatch):
    from agentkit.sdk.tools.types import GetSessionResponse, ListSessionsResponse

    lifecycle = veadk_lifecycle
    monkeypatch.setenv("AGENTKIT_USER_SESSION_ID", "logical-test")
    lifecycle.listings.append(
        ListSessionsResponse(
            SessionInfos=[
                {"SessionId": "sandbox-existing", "UserSessionId": "logical-test"}
            ]
        )
    )
    lifecycle.sessions.extend(
        [
            GetSessionResponse(
                SessionId="sandbox-existing",
                Status="Paused",
                UserSessionId="logical-test",
            ),
            GetSessionResponse(
                SessionId="sandbox-existing",
                Status="Ready",
                Endpoint="https://wrong/",
                UserSessionId="different",
            ),
        ]
    )
    with pytest.raises(RuntimeError, match="different UserSessionId"):
        lifecycle.run()
    assert lifecycle.executions == []
