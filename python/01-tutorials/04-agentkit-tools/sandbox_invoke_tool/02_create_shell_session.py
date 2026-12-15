#!/usr/bin/env python3
"""Create a shell session inside an existing sandbox instance."""

import os

from invoke_tool import InvokeTool

if __name__ == "__main__":
    response = InvokeTool(
        ToolId=os.environ["AGENTKIT_TOOL_ID"],
        SessionId=os.environ["AGENTKIT_SESSION_ID"],
        OperationType="CreateShellSession",
        OperationPayload={
            "id": "invoke-demo-shell",
            "exec_dir": "/tmp",
            "no_change_timeout": 300,
            "preserve_symlinks": False,
        },
    )
    print(response["Result"])
