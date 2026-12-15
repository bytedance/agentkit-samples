#!/usr/bin/env python3
"""Read the current output and status of an existing shell session."""

import os

from invoke_tool import InvokeTool

if __name__ == "__main__":
    response = InvokeTool(
        ToolId=os.environ["AGENTKIT_TOOL_ID"],
        SessionId=os.environ["AGENTKIT_SESSION_ID"],
        OperationType="ViewShell",
        OperationPayload={"id": "invoke-demo-shell"},
    )
    print(response["Result"])
