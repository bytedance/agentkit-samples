"""Configuration, session discovery and local state for file examples."""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
DEFAULT_DIRECTORY = "/tmp/agentkit-file-demo"
DEFAULT_REMOTE_FILE = f"{DEFAULT_DIRECTORY}/hello.txt"
READY_STATUSES = {"ready", "running", "available", "active", "succeeded", "success"}
FAILED_STATUSES = {"failed", "error", "deleted", "terminated"}


def positive_int_env(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        raise ValueError(f"{name} must be a positive integer") from None
    if value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: redact(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, str):
        return re.sub(
            r"(?i)([?&](?:authorization|token|api_key|signature)=)[^&#\s]+",
            r"\1<redacted>",
            value,
        )
    return value


def print_json(value: Any) -> None:
    print(json.dumps(redact(value), indent=2, ensure_ascii=False))


def api_error_code(error: Exception) -> str:
    code = getattr(error, "error_code", None)
    if code:
        return str(code)
    cause = error.__cause__
    if cause is None or len(cause.args) != 1:
        return ""
    raw = cause.args[0]
    if not isinstance(raw, (str, bytes)):
        return ""
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return ""
    metadata = payload.get("ResponseMetadata") if isinstance(payload, dict) else None
    detail = metadata.get("Error") if isinstance(metadata, dict) else None
    return str(detail.get("Code") or "") if isinstance(detail, dict) else ""


def state_path() -> Path:
    configured = os.getenv("AGENTKIT_FILE_STATE", "").strip()
    return (
        Path(configured).expanduser().resolve()
        if configured
        else (ROOT / ".sandbox_file_state.json")
    )


def load_state() -> dict:
    path = state_path()
    if not path.exists():
        return {}
    state = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(state, dict):
        raise ValueError("state file must contain a JSON object")
    return state


def save_state(state: dict) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(redact(state), stream, indent=2, ensure_ascii=False)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def resolve_tool_id(state: dict) -> str:
    configured = {
        os.getenv(name, "").strip()
        for name in ("AGENTKIT_TOOL_ID", "AGENTKIT_SANDBOX_TOOL_ID")
        if os.getenv(name, "").strip()
    }
    if len(configured) > 1:
        raise ValueError("AGENTKIT_TOOL_ID and AGENTKIT_SANDBOX_TOOL_ID must match")
    tool_id = next(iter(configured), "") or state.get("tool_id", "")
    if not tool_id:
        raise ValueError("set AGENTKIT_TOOL_ID to an existing sandbox template ID")
    if state.get("tool_id") and state["tool_id"] != tool_id:
        raise ValueError(
            "ToolId differs from state; use a separate AGENTKIT_FILE_STATE"
        )
    return tool_id


def resolve_session_id(state: dict) -> str:
    session_id = os.getenv("AGENTKIT_SESSION_ID", "").strip() or state.get(
        "instance_id", ""
    )
    if not session_id:
        raise ValueError("run 01_create_session.py or set AGENTKIT_SESSION_ID")
    if state.get("instance_id") and state["instance_id"] != session_id:
        raise ValueError(
            "SessionId differs from state; use a separate AGENTKIT_FILE_STATE"
        )
    return session_id


def new_control_client():
    from agentkit.platform import VolcConfiguration
    from agentkit.sdk.tools.client import AgentkitToolsClient

    provider = VolcConfiguration().provider
    region = os.getenv(f"{provider.value.upper()}_AGENTKIT_REGION", "").strip()
    region = region or os.getenv("AGENTKIT_REGION", "").strip()
    return AgentkitToolsClient(region=region)


def get_session(client, tool_id: str, session_id: str):
    from agentkit.sdk.tools.types import GetSessionRequest

    session = client.get_session(
        GetSessionRequest(tool_id=tool_id, session_id=session_id)
    )
    if session.session_id != session_id:
        raise RuntimeError("GetSession returned a different SessionId")
    return session


def wait_for_session(client, tool_id: str, session_id: str):
    timeout = positive_int_env("AGENTKIT_WAIT_TIMEOUT_SECONDS", 600)
    interval = positive_int_env("AGENTKIT_POLL_INTERVAL_SECONDS", 5)
    deadline = time.monotonic() + timeout
    while True:
        session = get_session(client, tool_id, session_id)
        status = (session.status or "").lower()
        if status in READY_STATUSES and session.endpoint:
            return session
        if status in FAILED_STATUSES:
            raise RuntimeError(f"Session entered {status}")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("Session readiness timed out; its ID is saved in state")
        time.sleep(min(interval, remaining))


def new_file_client():
    from _file_client import SandboxFileClient

    state = load_state()
    tool_id = resolve_tool_id(state)
    session_id = resolve_session_id(state)
    session = get_session(new_control_client(), tool_id, session_id)
    if (session.status or "").lower() not in READY_STATUSES or not session.endpoint:
        raise RuntimeError("Session is not ready or has no public Endpoint")
    return SandboxFileClient(session.endpoint)
