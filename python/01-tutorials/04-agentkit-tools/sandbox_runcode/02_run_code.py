#!/usr/bin/env python3
"""Resolve GetSession.Endpoint and execute Python directly in the sandbox."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from _common import (
    READY_STATUSES,
    get_session,
    load_state,
    new_control_client,
    positive_int_env,
    resolve_session_id,
    resolve_tool_id,
)
from _runcode_client import execute_code


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    source = cli.add_mutually_exclusive_group()
    source.add_argument("--code", help="inline Python code")
    source.add_argument("--code-file", type=Path, help="local UTF-8 Python file")
    cli.add_argument("--kernel-name", help="Jupyter kernel name; defaults to python3")
    cli.add_argument("--timeout", type=int, help="code execution timeout in seconds")
    cli.add_argument(
        "--kernel-session-id",
        help="optional Jupyter session ID for variable reuse across calls",
    )
    args = cli.parse_args()
    if args.code_file is not None:
        code = args.code_file.expanduser().read_text(encoding="utf-8")
    elif args.code is not None:
        code = args.code
    else:
        code = os.getenv(
            "AGENTKIT_RUNCODE_CODE", "print('Hello from AgentKit sandbox!')"
        )
    timeout = (
        args.timeout
        if args.timeout is not None
        else positive_int_env("AGENTKIT_RUNCODE_TIMEOUT_SECONDS", 30)
    )
    if timeout <= 0:
        raise ValueError("--timeout must be a positive integer")
    http_timeout = positive_int_env(
        "AGENTKIT_RUNCODE_HTTP_TIMEOUT_SECONDS", max(60, timeout + 15)
    )
    if http_timeout <= timeout:
        raise ValueError("HTTP timeout must be greater than code execution timeout")
    kernel_name = (
        args.kernel_name
        if args.kernel_name is not None
        else os.getenv("AGENTKIT_RUNCODE_KERNEL_NAME", "python3")
    ).strip()
    if not kernel_name:
        raise ValueError("kernel name must not be empty")
    body = {"code": code, "timeout": timeout, "kernel_name": kernel_name}
    if args.kernel_session_id is not None:
        if not args.kernel_session_id.strip():
            raise ValueError("--kernel-session-id must not be empty")
        body["session_id"] = args.kernel_session_id.strip()
    state = load_state()
    tool_id = resolve_tool_id(state)
    session_id = resolve_session_id(state)
    session = get_session(new_control_client(), tool_id, session_id)
    if (session.status or "").lower() not in READY_STATUSES or not session.endpoint:
        raise RuntimeError("Session is not ready or has no public Endpoint")
    execute_code(session.endpoint, body, http_timeout)


if __name__ == "__main__":
    main()
