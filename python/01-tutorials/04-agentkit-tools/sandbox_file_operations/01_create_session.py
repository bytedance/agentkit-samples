#!/usr/bin/env python3
"""Create a sandbox session and wait for its public Endpoint."""

from __future__ import annotations

import argparse
import os
import uuid

from _common import (
    load_state,
    new_control_client,
    positive_int_env,
    print_json,
    resolve_tool_id,
    save_state,
    state_path,
    utc_now,
    wait_for_session,
)


def main() -> None:
    argparse.ArgumentParser(description=__doc__).parse_args()
    from agentkit.sdk.tools.types import CreateSessionRequest

    state = load_state()
    if state and state.get("status") != "deleted":
        raise ValueError(
            "existing session record; clean it up or use AGENTKIT_FILE_STATE"
        )
    tool_id = resolve_tool_id(state)
    ttl = positive_int_env("AGENTKIT_SESSION_TTL_SECONDS", 28800)
    user_session_id = os.getenv("AGENTKIT_USER_SESSION_ID", "").strip()
    user_session_id = user_session_id or f"file-demo-{uuid.uuid4().hex[:16]}"
    client = new_control_client()
    state = {
        "tool_id": tool_id,
        "user_session_id": user_session_id,
        "ttl_seconds": ttl,
        "status": "create_requested",
        "created_at": utc_now(),
    }
    save_state(state)
    response = client.create_session(
        CreateSessionRequest(
            tool_id=tool_id, ttl=ttl, ttl_unit="second", user_session_id=user_session_id
        )
    )
    if not response.session_id:
        raise RuntimeError("CreateSession response is missing SessionId")
    state.update(instance_id=response.session_id, status="creating")
    save_state(state)
    session = wait_for_session(client, tool_id, response.session_id)
    state.update(status="ready", updated_at=utc_now())
    save_state(state)
    print_json(
        {
            "state_file": str(state_path()),
            **state,
            "endpoint": session.endpoint,
        }
    )


if __name__ == "__main__":
    main()
