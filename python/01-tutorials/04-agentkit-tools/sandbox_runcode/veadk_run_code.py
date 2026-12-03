"""VeADK-compatible Python tool using the current sandbox Endpoint."""

import hashlib
import json
import os
import uuid

from google.adk.tools import ToolContext

from _common import (
    FAILED_STATUSES,
    READY_STATUSES,
    api_error_code,
    get_session,
    load_state,
    new_control_client,
    positive_int_env,
    resolve_session_id,
    resolve_tool_id,
    save_state,
    utc_now,
    wait_for_session,
)
from _runcode_client import execute_code


def _find_session_id(client, tool_id: str, user_session_id: str) -> str:
    from agentkit.sdk.tools.types import FiltersItemForListSessions, ListSessionsRequest

    session_ids = set()
    next_token = None
    seen_tokens = set()
    while True:
        response = client.list_sessions(
            ListSessionsRequest(
                tool_id=tool_id,
                filters=[
                    FiltersItemForListSessions(
                        name="UserSessionId", values=[user_session_id]
                    )
                ],
                max_results=100,
                next_token=next_token,
            )
        )
        for session in response.session_infos or []:
            if session.user_session_id != user_session_id or not session.session_id:
                raise RuntimeError(
                    "ListSessions returned an invalid UserSessionId match"
                )
            session_ids.add(session.session_id)
        if len(session_ids) > 1:
            raise RuntimeError(
                "Multiple sessions match UserSessionId; use AGENTKIT_SESSION_ID "
                "without AGENTKIT_USER_SESSION_ID to select one explicitly"
            )
        next_token = response.next_token
        if not next_token:
            return next(iter(session_ids), "")
        if next_token in seen_tokens:
            raise RuntimeError("ListSessions returned a repeated NextToken")
        seen_tokens.add(next_token)


def _ensure_session(client, tool_id: str, state: dict):
    from agentkit.sdk.tools.types import CreateSessionRequest, ResumeSessionRequest

    user_session_id = os.getenv("AGENTKIT_USER_SESSION_ID", "").strip()
    if (
        user_session_id
        and state.get("user_session_id")
        and state["user_session_id"] != user_session_id
    ):
        raise ValueError(
            "UserSessionId differs from state; use a separate AGENTKIT_RUNCODE_STATE"
        )
    pending_create = state.get("status") == "create_requested" and not state.get(
        "instance_id"
    )
    if pending_create and not user_session_id:
        raise RuntimeError(
            "Previous CreateSession result is unknown; recover it with ListSessions "
            "using the saved user_session_id before retrying"
        )
    saved_session_id = resolve_session_id(state, required=False)
    session_id = (
        _find_session_id(client, tool_id, user_session_id)
        if user_session_id
        else saved_session_id
    )
    configured_session_id = os.getenv("AGENTKIT_SESSION_ID", "").strip()
    if (
        user_session_id
        and session_id
        and configured_session_id
        and configured_session_id != state.get("replaced_session_id")
        and configured_session_id != session_id
    ):
        raise ValueError("AGENTKIT_SESSION_ID does not match the UserSessionId lookup")
    if pending_create and not session_id:
        raise RuntimeError(
            "Previous CreateSession result is unknown; recover it with ListSessions "
            "using the saved user_session_id before retrying"
        )
    session = None
    if session_id:
        try:
            session = get_session(client, tool_id, session_id)
        except Exception as error:
            if api_error_code(error) not in {
                "InvalidResource.NotFound",
                "ResourceNotFound",
                "SessionNotFound",
            }:
                raise
    if user_session_id and session is not None:
        if session.user_session_id != user_session_id:
            raise RuntimeError("GetSession returned a different UserSessionId")
        if state.get("user_session_id") != user_session_id:
            state = {"tool_id": tool_id, "user_session_id": user_session_id}
        if saved_session_id and saved_session_id != session_id:
            state["replaced_session_id"] = (
                state.get("replaced_session_id") or saved_session_id
            )
        state.update(instance_id=session_id, status=(session.status or "").lower())
        save_state(state)
    if session is None:
        if pending_create:
            raise RuntimeError(
                "Previous CreateSession result is unknown; recover it with ListSessions "
                "using the saved user_session_id before retrying"
            )
        ttl = positive_int_env("AGENTKIT_SESSION_TTL_SECONDS", 28800)
        state = {
            "tool_id": tool_id,
            "user_session_id": user_session_id
            or f"runcode-demo-{uuid.uuid4().hex[:16]}",
            "ttl_seconds": ttl,
            "status": "create_requested",
            "created_at": utc_now(),
            "replaced_session_id": state.get("replaced_session_id") or saved_session_id,
        }
        save_state(state)
        response = client.create_session(
            CreateSessionRequest(
                tool_id=tool_id,
                ttl=ttl,
                ttl_unit="second",
                user_session_id=state["user_session_id"],
            )
        )
        if not response.session_id:
            raise RuntimeError("CreateSession response is missing SessionId")
        session_id = response.session_id
        state.update(instance_id=session_id, status="creating")
        save_state(state)
    else:
        status = (session.status or "").lower()
        if status in READY_STATUSES and session.endpoint:
            return session
        if status in FAILED_STATUSES:
            raise RuntimeError(f"Session entered {status}")
        if status == "paused":
            response = client.resume_session(
                ResumeSessionRequest(tool_id=tool_id, session_id=session_id)
            )
            if response.session_id and response.session_id != session_id:
                raise RuntimeError("ResumeSession returned a different SessionId")
            state.update(
                tool_id=tool_id,
                instance_id=session_id,
                status="resuming",
                resume_requested_at=utc_now(),
            )
            save_state(state)
    session = wait_for_session(client, tool_id, session_id)
    if user_session_id and session.user_session_id != user_session_id:
        raise RuntimeError("GetSession returned a different UserSessionId")
    state.update(
        tool_id=tool_id, instance_id=session_id, status="ready", updated_at=utc_now()
    )
    save_state(state)
    return session


def run_code(
    code: str,
    language: str,
    tool_context: ToolContext,
    timeout: int = 60,
    hard_timeout: int = 60,
) -> str:
    """Execute Python in AgentKit, creating or resuming the sandbox as needed.

    Args:
        code: Python source code to execute.
        language: Jupyter kernel name, such as python3.
        tool_context: Context injected by ADK.
        timeout: Python execution timeout in seconds, between 1 and 300.
        hard_timeout: Compatibility parameter; Python uses timeout only.

    Returns:
        The Jupyter execution result as a JSON string.
    """
    for name, value in (("timeout", timeout), ("hard_timeout", hard_timeout)):
        if type(value) is not int or not 1 <= value <= 300:
            raise ValueError(f"{name} must be an integer between 1 and 300")
    language = language.strip()
    if not language or language.lower() in {"bash", "shell"}:
        raise ValueError("language must be a Python Jupyter kernel name")
    state = load_state()
    tool_id = resolve_tool_id(state)
    session = _ensure_session(new_control_client(), tool_id, state)
    invocation = tool_context._invocation_context
    identity = [invocation.agent.name, invocation.user_id, invocation.session.id]
    kernel_session_id = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    result = execute_code(
        session.endpoint,
        {
            "code": code,
            "kernel_name": language,
            "timeout": timeout,
            "session_id": f"veadk-{kernel_session_id}",
        },
        http_timeout=timeout + 30,
        print_response=False,
    )
    return json.dumps(result, ensure_ascii=False)
