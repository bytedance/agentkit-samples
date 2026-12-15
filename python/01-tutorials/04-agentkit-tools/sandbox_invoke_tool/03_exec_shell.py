#!/usr/bin/env python3
"""Execute a command in the shell created by 02_create_shell_session.py."""

import os

from invoke_tool import InvokeTool

if __name__ == "__main__":
    response = InvokeTool(
        ToolId=os.environ["AGENTKIT_TOOL_ID"],
        SessionId=os.environ["AGENTKIT_SESSION_ID"],
        OperationType="ExecShell",
        OperationPayload={
            "command": "printf 'Hello from Shell\\n'; pwd",
            "id": "invoke-demo-shell",
            "exec_dir": "/tmp",
            "async_mode": False,
            "timeout": 60,
            "hard_timeout": 60,
        },
    )
    print(response["Result"])
