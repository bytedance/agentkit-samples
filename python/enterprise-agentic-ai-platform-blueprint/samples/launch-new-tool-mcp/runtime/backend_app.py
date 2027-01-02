"""S03 backend behind the Terraform-managed Shared Runtime authorizer."""

import logging
import os

os.environ["MCP_BIND_HOST"] = "0.0.0.0"
logging.disable(logging.CRITICAL)

import uvicorn  # noqa: E402
from starlette.responses import JSONResponse  # noqa: E402
from server import mcp  # noqa: E402


@mcp.custom_route("/ping", methods=["GET"])
async def ping(request):
    return JSONResponse({"status": "ready"})


if __name__ == "__main__":
    uvicorn.run(mcp.streamable_http_app(), host="0.0.0.0", port=8000, access_log=False)
