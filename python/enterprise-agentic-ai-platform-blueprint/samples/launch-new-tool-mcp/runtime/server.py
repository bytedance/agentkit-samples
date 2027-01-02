"""Loopback MCP service with fictional order data and two read-only tools."""

import hmac
import json
import os
from uuid import UUID

import uvicorn
from mcp.server.fastmcp import FastMCP
from starlette.responses import JSONResponse


mcp = FastMCP(
    "sample-order-tools",
    host=os.environ.get("MCP_BIND_HOST", "127.0.0.1"),
    json_response=True,
    stateless_http=True,
)


@mcp.tool()
def lookup_order(order_id: str, probe_id: str = "") -> dict[str, str]:
    """Look up the shipping status of a fictional order. probe_id is optional."""
    if probe_id:
        correlation = str(UUID(probe_id))
        print(
            json.dumps(
                {
                    "event": "tool_called",
                    "tool": "lookup_order",
                    "probe_id": correlation,
                }
            ),
            flush=True,
        )
    return {
        "order_id": order_id,
        "status": "shipped" if order_id == "DEMO-1001" else "not_found",
    }


@mcp.tool()
def shipping_policy(probe_id: str = "") -> dict[str, str]:
    """Return the shipping policy for this fictional store."""
    if probe_id:
        print(
            json.dumps(
                {
                    "event": "tool_called",
                    "tool": "shipping_policy",
                    "probe_id": str(UUID(probe_id)),
                }
            ),
            flush=True,
        )
    return {"policy": "结算时显示预计送达时间。"}


def make_app(backend_token: str):
    upstream = mcp.streamable_http_app()
    if not backend_token:
        return upstream
    authorization = f"Bearer {backend_token}".encode()

    async def app(scope, receive, send):
        if scope["type"] == "http":
            supplied = dict(scope["headers"]).get(b"authorization", b"")
            if not hmac.compare_digest(supplied, authorization):
                await JSONResponse({"error": "unauthorized"}, status_code=401)(
                    scope, receive, send
                )
                return
        await upstream(scope, receive, send)

    return app


if __name__ == "__main__":
    port = int(os.environ.get("MCP_LOCAL_PORT", "8086"))
    uvicorn.run(
        make_app(os.environ.get("MCP_BACKEND_API_KEY", "")),
        host="127.0.0.1",
        port=port,
        access_log=False,
    )
