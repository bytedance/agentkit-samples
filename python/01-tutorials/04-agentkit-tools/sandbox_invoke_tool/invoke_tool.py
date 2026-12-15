"""InvokeTool-compatible execution through a sandbox's GetSession.Endpoint."""

from __future__ import annotations

import json
from dataclasses import dataclass
from types import MappingProxyType
from urllib.parse import urlsplit, urlunsplit

import requests

__all__ = ["InvokeTool", "InvokeToolError", "OPERATIONS"]


@dataclass(frozen=True)
class Operation:
    sdk_method: str
    path: str
    fields: tuple[str, ...]
    required_fields: tuple[str, ...]
    method: str = "POST"


OPERATIONS = MappingProxyType(
    {
        "RunCode": Operation(
            "Jupyter.ExecuteCode",
            "/v1/jupyter/execute",
            ("code", "timeout", "kernel_name", "session_id", "cwd"),
            ("code",),
        ),
        "CreateShellSession": Operation(
            "Shell.CreateSession",
            "/v1/shell/sessions/create",
            ("id", "exec_dir", "no_change_timeout", "preserve_symlinks"),
            (),
        ),
        "ExecShell": Operation(
            "Shell.ExecCommand",
            "/v1/shell/exec",
            ("command", "id", "exec_dir", "async_mode", "timeout", "hard_timeout"),
            ("command",),
        ),
        "ViewShell": Operation(
            "Shell.View",
            "/v1/shell/view",
            ("id",),
            ("id",),
        ),
        "ExecBash": Operation(
            "Bash.Exec",
            "/v1/bash/exec",
            (
                "command",
                "session_id",
                "exec_dir",
                "env",
                "async_mode",
                "timeout",
                "hard_timeout",
            ),
            ("command",),
        ),
    }
)


class InvokeToolError(RuntimeError):
    """A sanitized session, HTTP, or execution failure."""


def _payload(operation: Operation, value: str | dict) -> dict:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            raise ValueError("OperationPayload must be valid JSON") from None
    if not isinstance(value, dict):
        raise ValueError("OperationPayload must be a JSON object")
    if any(not isinstance(key, str) for key in value):
        raise ValueError("OperationPayload keys must be strings")
    for name in operation.required_fields:
        if not isinstance(value.get(name), str) or not value[name].strip():
            raise ValueError(f"OperationPayload.{name} must be a non-empty string")
    for name in (
        "code",
        "command",
        "id",
        "kernel_name",
        "session_id",
        "cwd",
        "exec_dir",
    ):
        if name in value and value[name] is not None:
            if not isinstance(value[name], str) or not value[name].strip():
                raise ValueError(f"OperationPayload.{name} must be a non-empty string")
    for name in ("timeout", "hard_timeout", "no_change_timeout"):
        if name in value and value[name] is not None:
            minimum = 0 if name == "no_change_timeout" else 1
            if type(value[name]) is not int or value[name] < minimum:
                raise ValueError(
                    f"OperationPayload.{name} must be an integer >= {minimum}"
                )
    for name in ("async_mode", "preserve_symlinks"):
        if name in value and value[name] is not None and type(value[name]) is not bool:
            raise ValueError(f"OperationPayload.{name} must be a boolean")
    if value.get("env") is not None:
        environment = value["env"]
        if not isinstance(environment, dict) or any(
            not isinstance(key, str) or not isinstance(item, str)
            for key, item in environment.items()
        ):
            raise ValueError("OperationPayload.env must map strings to strings")
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError):
        raise ValueError(
            "OperationPayload must contain JSON-serializable values"
        ) from None
    return value


def _http_timeout(body: dict, configured: int | None) -> int:
    execution_timeout = max(body.get("timeout") or 0, body.get("hard_timeout") or 0)
    asynchronous = body.get("async_mode") is True
    if configured is None:
        return 60 if asynchronous else max(60, execution_timeout + 30)
    if type(configured) is not int or configured <= 0:
        raise ValueError("http_timeout must be a positive integer")
    if not asynchronous and configured <= execution_timeout:
        raise ValueError("http_timeout must exceed synchronous execution timeouts")
    return configured


def _endpoint_url(endpoint: str, path: str) -> str:
    if not isinstance(endpoint, str):
        raise InvokeToolError("GetSession did not return a valid Endpoint")
    try:
        parsed = urlsplit(endpoint)
        valid = (
            parsed.scheme in {"http", "https"}
            and parsed.hostname
            and not parsed.username
            and not parsed.password
            and not parsed.fragment
        )
        parsed.port
    except ValueError:
        raise InvokeToolError("GetSession returned an invalid Endpoint") from None
    if not valid:
        raise InvokeToolError("GetSession returned an invalid Endpoint")
    return urlunsplit((parsed.scheme, parsed.netloc, path, parsed.query, ""))


def _check_result(operation_type: str, payload: object) -> dict:
    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise InvokeToolError(f"{operation_type} data-plane API reported failure")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise InvokeToolError(f"{operation_type} response is missing a data object")
    status = str(data.get("status") or "").lower()
    if (
        status in {"error", "failed", "timeout", "timed_out", "cancelled", "canceled"}
        or data.get("error")
        or (type(data.get("exit_code")) is int and data["exit_code"] != 0)
    ):
        raise InvokeToolError(f"{operation_type} sandbox execution failed")
    if operation_type == "RunCode":
        outputs = data.get("outputs")
        if not isinstance(outputs, list):
            raise InvokeToolError("RunCode response is missing outputs")
        if any(
            isinstance(output, dict) and output.get("output_type") == "error"
            for output in outputs
        ):
            raise InvokeToolError("RunCode sandbox execution failed")
        if status not in {"ok", "idle", "success", "succeeded"}:
            raise InvokeToolError("RunCode returned an unexpected execution status")
    return payload


def InvokeTool(
    ToolId: str,
    SessionId: str,
    OperationType: str,
    OperationPayload: str | dict,
    *,
    client=None,
    http_timeout: int | None = None,
) -> dict:
    """Execute one operation; return SessionId and a JSON-string Result.

    Pass an existing AgentkitToolsClient as client, or use SDK environment
    configuration. The instance must already be Ready. No lifecycle changes,
    retries, polling, or response logging are performed.
    """
    for name, value in (("ToolId", ToolId), ("SessionId", SessionId)):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must be a non-empty string")
    if not isinstance(OperationType, str) or OperationType not in OPERATIONS:
        raise ValueError("OperationType must be one of: " + ", ".join(OPERATIONS))
    operation = OPERATIONS[OperationType]
    body = _payload(operation, OperationPayload)
    timeout = _http_timeout(body, http_timeout)

    from agentkit.sdk.tools.types import GetSessionRequest

    if client is None:
        import os

        from agentkit.platform import VolcConfiguration
        from agentkit.sdk.tools.client import AgentkitToolsClient

        provider = VolcConfiguration().provider
        region = os.getenv(f"{provider.value.upper()}_AGENTKIT_REGION", "").strip()
        region = region or os.getenv("AGENTKIT_REGION", "").strip()
        client = AgentkitToolsClient(region=region)
    session = client.get_session(
        GetSessionRequest(tool_id=ToolId, session_id=SessionId)
    )
    if session.session_id != SessionId:
        raise InvokeToolError("GetSession returned a different SessionId")
    if (session.status or "").lower() != "ready":
        raise InvokeToolError("Sandbox must be Ready; manage its lifecycle separately")
    url = _endpoint_url(session.endpoint, operation.path)
    try:
        response = requests.request(
            operation.method,
            url,
            json=body,
            timeout=timeout,
            allow_redirects=False,
        )
    except requests.RequestException:
        raise InvokeToolError(
            f"{OperationType} network request failed; execution may have started, "
            "not retried"
        ) from None
    with response:
        if not 200 <= response.status_code < 300:
            raise InvokeToolError(f"{OperationType} HTTP {response.status_code}")
        try:
            result = response.json()
        except ValueError:
            raise InvokeToolError(f"{OperationType} returned non-JSON data") from None
    result = _check_result(OperationType, result)
    return {"SessionId": SessionId, "Result": json.dumps(result, ensure_ascii=False)}
