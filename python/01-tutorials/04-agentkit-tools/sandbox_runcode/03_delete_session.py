#!/usr/bin/env python3
"""Delete the sandbox session and wait for confirmed completion."""

import argparse
import time

from _common import (
    api_error_code,
    get_session,
    load_state,
    new_control_client,
    positive_int_env,
    print_json,
    resolve_session_id,
    resolve_tool_id,
    save_state,
    utc_now,
)


def main() -> None:
    argparse.ArgumentParser(description=__doc__).parse_args()
    from agentkit.sdk.tools.types import DeleteSessionRequest
    from agentkit.toolkit.errors import ApiError

    state = load_state()
    tool_id = resolve_tool_id(state)
    session_id = resolve_session_id(state)
    client = new_control_client()
    state.update(tool_id=tool_id, instance_id=session_id, status="delete_requested")
    save_state(state)
    not_found = {"InvalidResource.NotFound", "ResourceNotFound", "SessionNotFound"}
    try:
        client.delete_session(
            DeleteSessionRequest(tool_id=tool_id, session_id=session_id)
        )
    except ApiError as exc:
        if api_error_code(exc) not in not_found:
            raise
        state.update(status="deleted", updated_at=utc_now())
        save_state(state)
        print_json(state)
        return
    deadline = time.monotonic() + positive_int_env("AGENTKIT_WAIT_TIMEOUT_SECONDS", 600)
    interval = positive_int_env("AGENTKIT_POLL_INTERVAL_SECONDS", 5)
    while True:
        try:
            session = get_session(client, tool_id, session_id)
        except ApiError as exc:
            if api_error_code(exc) not in not_found:
                raise
            break
        if (session.status or "").lower() == "deleted":
            break
        if (session.status or "").lower() in {"failed", "error"}:
            raise RuntimeError("Session deletion entered a failure state")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(
                "Session deletion timed out; query it before creating again"
            )
        time.sleep(min(interval, remaining))
    state.update(status="deleted", updated_at=utc_now())
    save_state(state)
    print_json(state)


if __name__ == "__main__":
    main()
