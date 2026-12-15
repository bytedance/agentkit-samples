"""Offline operation mapping, HTTP, and public interface contracts."""

import importlib
import json
import runpy
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest
import requests

import invoke_tool
from invoke_tool import InvokeTool, InvokeToolError

ROOT = Path(__file__).resolve().parents[1]
CASES = [
    (
        "RunCode",
        "Jupyter.ExecuteCode",
        "/v1/jupyter/execute",
        {
            "code": "print('你好')",
            "timeout": 60,
            "kernel_name": "python3",
            "session_id": "kernel-test",
            "cwd": "/tmp",
        },
    ),
    (
        "CreateShellSession",
        "Shell.CreateSession",
        "/v1/shell/sessions/create",
        {
            "id": "shell-test",
            "exec_dir": "/tmp",
            "no_change_timeout": 300,
            "preserve_symlinks": False,
        },
    ),
    (
        "ExecShell",
        "Shell.ExecCommand",
        "/v1/shell/exec",
        {
            "command": "pwd",
            "id": "shell-test",
            "exec_dir": "/tmp",
            "async_mode": False,
            "timeout": 60,
            "hard_timeout": 120,
        },
    ),
    ("ViewShell", "Shell.View", "/v1/shell/view", {"id": "shell-test"}),
    (
        "ExecBash",
        "Bash.Exec",
        "/v1/bash/exec",
        {
            "command": "printf '%s' \"$MESSAGE\"",
            "session_id": "bash-test",
            "exec_dir": "/tmp",
            "env": {"MESSAGE": "你好"},
            "async_mode": False,
            "timeout": 60,
            "hard_timeout": 120,
        },
    ),
]


def success(operation_type):
    data = (
        {
            "status": "ok",
            "session_id": "kernel-test",
            "outputs": [{"output_type": "stream", "name": "stdout", "text": "你好\n"}],
        }
        if operation_type == "RunCode"
        else {"status": "completed", "id": "shell-test", "exit_code": 0}
    )
    return {"success": True, "data": data}


@pytest.fixture
def control():
    return SimpleNamespace(
        get_session=Mock(
            return_value=SimpleNamespace(
                session_id="instance-test",
                status="Ready",
                endpoint="https://sandbox.example/old/path?"
                "faasInstanceName=instance-test&Authorization=opaque%2Bvalue&extra=1&extra=2",
            )
        )
    )


@pytest.fixture
def http(monkeypatch):
    response = Mock()
    response.status_code = 200
    response.json.return_value = success("RunCode")
    response.__enter__ = Mock(return_value=response)
    response.__exit__ = Mock(return_value=False)
    request = Mock(return_value=response)
    monkeypatch.setattr(invoke_tool.requests, "request", request)
    return request, response


def call(control, operation_type="RunCode", payload=None, **kwargs):
    return InvokeTool(
        ToolId="tool-test",
        SessionId="instance-test",
        OperationType=operation_type,
        OperationPayload={"code": "print(6)"} if payload is None else payload,
        client=control,
        **kwargs,
    )


@pytest.mark.parametrize(("operation_type", "sdk_method", "path", "body"), CASES)
@pytest.mark.parametrize("as_string", [False, True])
def test_all_operations_mapping_and_response(
    control, http, operation_type, sdk_method, path, body, as_string, capsys
):
    request, response = http
    result = success(operation_type)
    response.json.return_value = result
    payload = json.dumps(body, ensure_ascii=False) if as_string else body
    original = json.dumps(body)
    actual = call(control, operation_type, payload)
    assert actual["SessionId"] == "instance-test"
    assert type(actual["Result"]) is str
    assert json.loads(actual["Result"]) == result
    assert json.dumps(body) == original
    assert invoke_tool.OPERATIONS[operation_type].sdk_method == sdk_method
    assert invoke_tool.OPERATIONS[operation_type].fields == tuple(body)
    request.assert_called_once()
    assert request.call_args.args == (
        "POST",
        "https://sandbox.example" + path + "?"
        "faasInstanceName=instance-test&Authorization=opaque%2Bvalue&extra=1&extra=2",
    )
    assert request.call_args.kwargs["json"] == body
    assert request.call_args.kwargs["allow_redirects"] is False
    assert request.call_args.kwargs["timeout"] > max(
        body.get("timeout", 0), body.get("hard_timeout", 0)
    )
    session_request = control.get_session.call_args.args[0]
    assert session_request.tool_id == "tool-test"
    assert session_request.session_id == "instance-test"
    assert capsys.readouterr().out == ""


def test_unknown_fields_are_forwarded_without_dropping(control, http):
    body = {"code": "print(6)", "future_option": {"enabled": True}}
    call(control, payload=body)
    assert http[0].call_args.kwargs["json"] == body


@pytest.mark.parametrize(
    ("operation_type", "body", "message"),
    [
        ("Other", {}, "OperationType"),
        ("RunCode", "{", "valid JSON"),
        ("RunCode", "[]", "JSON object"),
        ("RunCode", "null", "JSON object"),
        ("RunCode", 1, "JSON object"),
        ("RunCode", {1: "value"}, "keys must be strings"),
        ("RunCode", {}, "code"),
        ("RunCode", {"code": None}, "code"),
        ("RunCode", {"code": " "}, "code"),
        ("ExecShell", {}, "command"),
        ("ExecBash", {"command": 3}, "command"),
        ("ViewShell", {}, "id"),
        ("RunCode", {"code": "print(6)", "timeout": True}, "timeout"),
        ("RunCode", {"code": "print(6)", "timeout": 0}, "timeout"),
        ("ExecShell", {"command": "printf test", "hard_timeout": -1}, "hard_timeout"),
        ("CreateShellSession", {"no_change_timeout": -1}, "no_change_timeout"),
        ("CreateShellSession", {"preserve_symlinks": 1}, "preserve_symlinks"),
        ("ExecShell", {"command": "printf test", "async_mode": "false"}, "async_mode"),
        ("ExecBash", {"command": "printf test", "env": []}, "env"),
        ("ExecBash", {"command": "printf test", "env": {"NUMBER": 1}}, "env"),
        ("RunCode", {"code": "print(6)", "kernel_name": ""}, "kernel_name"),
        ("RunCode", {"code": "print(6)", "extra": object()}, "JSON-serializable"),
        ("RunCode", {"code": "print(6)", "extra": float("nan")}, "JSON-serializable"),
    ],
)
def test_invalid_payload_fails_before_control_or_http(
    control, http, operation_type, body, message
):
    with pytest.raises(ValueError, match=message):
        call(control, operation_type, body)
    control.get_session.assert_not_called()
    http[0].assert_not_called()


@pytest.mark.parametrize(("name", "value"), [("ToolId", ""), ("SessionId", None)])
def test_identifiers_required(control, http, name, value):
    args = {
        "ToolId": "tool-test",
        "SessionId": "instance-test",
        "OperationType": "RunCode",
        "OperationPayload": {"code": "print(6)"},
        "client": control,
    }
    args[name] = value
    with pytest.raises(ValueError, match=name):
        InvokeTool(**args)
    control.get_session.assert_not_called()
    http[0].assert_not_called()


def test_each_call_resolves_fresh_endpoint(control, http):
    call(control)
    control.get_session.return_value.endpoint = "https://next.example/?route=fresh"
    call(control)
    assert control.get_session.call_count == 2
    assert (
        http[0].call_args.args[1]
        == "https://next.example/v1/jupyter/execute?route=fresh"
    )


@pytest.mark.parametrize("status", ["Paused", "Creating", "Failed", "", None])
def test_not_ready_does_not_change_lifecycle(control, http, status):
    control.get_session.return_value.status = status
    with pytest.raises(InvokeToolError, match="must be Ready"):
        call(control)
    http[0].assert_not_called()
    assert vars(control).keys() == {"get_session"}


def test_mismatched_instance_never_executes(control, http):
    control.get_session.return_value.session_id = "different-instance"
    with pytest.raises(InvokeToolError, match="different SessionId"):
        call(control)
    http[0].assert_not_called()


def test_control_error_propagates_without_create_or_retry(control, http):
    error = RuntimeError("GetSession denied")
    control.get_session.side_effect = error
    with pytest.raises(RuntimeError) as caught:
        call(control)
    assert caught.value is error
    control.get_session.assert_called_once()
    http[0].assert_not_called()


@pytest.mark.parametrize(
    "endpoint",
    [
        None,
        "",
        "file:///tmp",
        "https:///missing",
        "https://user:password@sandbox.example/",
        "https://sandbox.example/#fragment",
        "https://sandbox.example:invalid/",
        "https://[broken/",
    ],
)
def test_invalid_endpoint_is_sanitized(control, http, endpoint):
    control.get_session.return_value.endpoint = endpoint
    with pytest.raises(InvokeToolError, match="Endpoint"):
        call(control)
    http[0].assert_not_called()


@pytest.mark.parametrize("status", [302, 400, 401, 403, 404, 500, 503])
def test_http_error_no_redirect_retry_or_response_leak(control, http, status):
    request, response = http
    response.status_code = status
    response.json.return_value = {"message": "Authorization=opaque-value"}
    with pytest.raises(InvokeToolError, match=f"HTTP {status}") as caught:
        call(control)
    assert "opaque" not in str(caught.value)
    request.assert_called_once()
    response.json.assert_not_called()
    response.__exit__.assert_called_once()


@pytest.mark.parametrize("error_type", [requests.Timeout, requests.ConnectionError])
def test_network_failure_suppresses_url_and_never_retries(control, http, error_type):
    request, _ = http
    request.side_effect = error_type("https://sandbox.example/?Authorization=opaque")
    with pytest.raises(
        InvokeToolError, match="may have started, not retried"
    ) as caught:
        call(control)
    assert "opaque" not in str(caught.value)
    assert caught.value.__suppress_context__
    request.assert_called_once()


def test_non_json_response(control, http):
    http[1].json.side_effect = ValueError("sensitive response")
    with pytest.raises(InvokeToolError, match="non-JSON") as caught:
        call(control)
    assert "sensitive" not in str(caught.value)
    http[0].assert_called_once()


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ([], "API reported failure"),
        ({}, "API reported failure"),
        ({"success": False}, "API reported failure"),
        ({"success": True}, "data object"),
        ({"success": True, "data": {}}, "outputs"),
        ({"success": True, "data": {"outputs": [], "status": "busy"}}, "unexpected"),
        ({"success": True, "data": {"outputs": [], "status": "timeout"}}, "failed"),
        (
            {
                "success": True,
                "data": {"outputs": [{"output_type": "error"}], "status": "ok"},
            },
            "failed",
        ),
    ],
)
def test_runcode_api_and_execution_failures(control, http, body, message):
    http[1].json.return_value = body
    with pytest.raises(InvokeToolError, match=message):
        call(control)
    http[0].assert_called_once()


@pytest.mark.parametrize("operation_type", ["ExecShell", "ViewShell", "ExecBash"])
@pytest.mark.parametrize(
    "data",
    [
        {"status": "failed"},
        {"status": "timed_out"},
        {"error": "command failure"},
        {"status": "completed", "exit_code": 2},
    ],
)
def test_shell_and_bash_failures(control, http, operation_type, data):
    http[1].json.return_value = {"success": True, "data": data}
    with pytest.raises(InvokeToolError, match="execution failed"):
        call(control, operation_type, {"command": "false", "id": "shell-test"})


@pytest.mark.parametrize("operation_type", ["ExecShell", "ViewShell", "ExecBash"])
def test_running_shell_or_bash_is_not_reported_as_failure(
    control, http, operation_type
):
    data = {"status": "running", "id": "shell-test", "exit_code": None}
    http[1].json.return_value = {"success": True, "data": data}
    response = call(
        control,
        operation_type,
        {"command": "sleep 1", "id": "shell-test", "async_mode": True, "timeout": 300},
    )
    assert json.loads(response["Result"])["data"] == data
    assert http[0].call_args.kwargs["timeout"] == 60


@pytest.mark.parametrize("configured", [0, -1, True, "60", 60])
def test_invalid_http_timeout_before_network(control, http, configured):
    with pytest.raises(ValueError, match="http_timeout"):
        call(
            control,
            payload={"code": "print(6)", "timeout": 60},
            http_timeout=configured,
        )
    control.get_session.assert_not_called()
    http[0].assert_not_called()


def test_explicit_async_http_timeout(control, http):
    http[1].json.return_value = success("ExecBash")
    call(
        control,
        "ExecBash",
        {"command": "sleep 1", "async_mode": True, "hard_timeout": 300},
        http_timeout=10,
    )
    assert http[0].call_args.kwargs["timeout"] == 10


def test_default_sdk_client_uses_provider_region(monkeypatch, control, http):
    platform = importlib.import_module("agentkit.platform")
    sdk_client = importlib.import_module("agentkit.sdk.tools.client")
    monkeypatch.setattr(
        platform,
        "VolcConfiguration",
        lambda: SimpleNamespace(provider=SimpleNamespace(value="byteplus")),
    )
    factory = Mock(return_value=control)
    monkeypatch.setattr(sdk_client, "AgentkitToolsClient", factory)
    monkeypatch.setenv("BYTEPLUS_AGENTKIT_REGION", "ap-southeast-1")
    InvokeTool("tool-test", "instance-test", "RunCode", {"code": "print(6)"})
    factory.assert_called_once_with(region="ap-southeast-1")


def test_package_exposes_public_method(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT.parent))
    package = importlib.import_module("sandbox_invoke_tool")
    assert callable(package.InvokeTool)
    assert package.__all__ == ["InvokeTool", "InvokeToolError", "OPERATIONS"]


def test_json_post_over_real_local_http(control):
    calls = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            calls.append(
                (
                    self.command,
                    self.path,
                    json.loads(self.rfile.read(int(self.headers["Content-Length"]))),
                )
            )
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            operation_type = next(
                name
                for name, operation in invoke_tool.OPERATIONS.items()
                if operation.path == urlsplit(self.path).path
            )
            self.wfile.write(json.dumps(success(operation_type)).encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    control.get_session.return_value.endpoint = (
        f"http://127.0.0.1:{server.server_port}/old?"
        "faasInstanceName=local&Authorization=local%2Bvalue"
    )
    try:
        for operation_type, _, path, body in CASES:
            result = call(control, operation_type, json.dumps(body))
            assert json.loads(result["Result"]) == success(operation_type)
            assert calls[-1] == (
                "POST",
                path + "?faasInstanceName=local&Authorization=local%2Bvalue",
                body,
            )
        assert len(calls) == 5
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.parametrize(
    ("filename", "operation_type"),
    [
        ("01_run_code.py", "RunCode"),
        ("02_create_shell_session.py", "CreateShellSession"),
        ("03_exec_shell.py", "ExecShell"),
        ("04_view_shell.py", "ViewShell"),
        ("05_exec_bash.py", "ExecBash"),
    ],
)
def test_entrypoint_defaults_use_public_method(
    monkeypatch, capsys, filename, operation_type
):
    result = success(operation_type)
    captured = Mock(
        return_value={"SessionId": "instance-test", "Result": json.dumps(result)}
    )
    monkeypatch.setattr(invoke_tool, "InvokeTool", captured)
    monkeypatch.setenv("AGENTKIT_TOOL_ID", "tool-test")
    monkeypatch.setenv("AGENTKIT_SESSION_ID", "instance-test")
    runpy.run_path(str(ROOT / filename), run_name="__main__")
    captured.assert_called_once()
    arguments = captured.call_args.kwargs
    assert arguments["ToolId"] == "tool-test"
    assert arguments["SessionId"] == "instance-test"
    assert arguments["OperationType"] == operation_type
    assert isinstance(arguments["OperationPayload"], dict)
    assert set(arguments["OperationPayload"]) == set(
        invoke_tool.OPERATIONS[operation_type].fields
    )
    assert json.loads(capsys.readouterr().out) == result


@pytest.mark.parametrize("filename", sorted(path.name for path in ROOT.glob("0*.py")))
def test_importing_entrypoints_does_not_execute(monkeypatch, filename):
    captured = Mock()
    monkeypatch.setattr(invoke_tool, "InvokeTool", captured)
    runpy.run_path(str(ROOT / filename), run_name="imported_example")
    captured.assert_not_called()
