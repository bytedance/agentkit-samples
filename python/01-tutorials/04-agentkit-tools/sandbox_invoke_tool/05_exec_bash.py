#!/usr/bin/env python3
"""Execute Bash directly through POST /v1/bash/exec."""

import os

from invoke_tool import InvokeTool

if __name__ == "__main__":
    response = InvokeTool(
        ToolId=os.environ["AGENTKIT_TOOL_ID"],
        SessionId=os.environ["AGENTKIT_SESSION_ID"],
        OperationType="ExecBash",
        OperationPayload={
            "command": "printf '%s\\n' \"$DEMO_MESSAGE\"; pwd",
            "session_id": "invoke-demo-bash",
            "exec_dir": "/tmp",
            "env": {"DEMO_MESSAGE": "Hello from Bash"},
            "async_mode": False,
            "timeout": 60,
            "hard_timeout": 60,
        },
    )
    print(response["Result"])
