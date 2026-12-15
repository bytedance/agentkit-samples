#!/usr/bin/env python3
"""Execute Python through POST /v1/jupyter/execute."""

import os

from invoke_tool import InvokeTool

if __name__ == "__main__":
    response = InvokeTool(
        ToolId=os.environ["AGENTKIT_TOOL_ID"],
        SessionId=os.environ["AGENTKIT_SESSION_ID"],
        OperationType="RunCode",
        OperationPayload={
            "code": "answer = sum([1, 2, 3]); print(answer)",
            "timeout": 60,
            "kernel_name": "python3",
            "session_id": "invoke-demo-kernel",
            "cwd": "/tmp",
        },
    )
    print(response["Result"])
