"""Shared AgentKit Toolset readback and Streamable HTTP probes."""

from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from engine.errors import require


def read_toolset(cloud, resource_id, *, prefix):
    from engine.provision.cloud import request_id

    obj, _, headers = cloud.agent("GetMCPToolset", {"MCPToolsetId": resource_id})
    obj = obj.get("MCPToolset", obj)
    require(
        obj.get("MCPToolsetId") == resource_id and obj.get("Status") == "Ready",
        prefix + "_TOOLSET_READBACK",
    )
    return obj, request_id(headers)


def public_toolset_endpoint(obj, *, prefix):
    from engine.provision.cloud import trusted_url

    networks = obj.get("NetworkConfigurations")
    if networks is not None:
        require(isinstance(networks, list), prefix + "_TOOLSET_ENDPOINT_UNAVAILABLE")
        public = [
            row
            for row in networks
            if isinstance(row, dict)
            and str(row.get("NetworkType", "")).lower() == "public"
        ]
        require(len(public) == 1, prefix + "_TOOLSET_ENDPOINT_AMBIGUOUS")
        endpoint = trusted_url(public[0].get("Endpoint"))
    else:
        endpoint = trusted_url(obj.get("Endpoint"))
    if not urlsplit(endpoint).path or urlsplit(endpoint).path == "/":
        path = obj.get("Path")
        require(
            isinstance(path, str)
            and path.startswith("/")
            and not path.startswith("//")
            and not any(c in path for c in "?#\x00\r\n"),
            prefix + "_TOOLSET_PATH_INVALID",
        )
        endpoint = trusted_url(endpoint.rstrip("/") + path)
    return endpoint


@asynccontextmanager
async def session(url, token, *, transport=None, on_response=None):
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    headers = {"Authorization": f"Bearer {token}"} if token else {}
    hooks = {"response": [on_response]} if on_response is not None else None
    async with httpx.AsyncClient(
        headers=headers,
        timeout=10,
        trust_env=False,
        follow_redirects=False,
        transport=transport,
        event_hooks=hooks,
    ) as http:
        async with streamable_http_client(url, http_client=http) as (read, write, _):
            async with ClientSession(read, write) as client:
                yield client


def http_status(error):
    import httpx

    if isinstance(error, httpx.HTTPStatusError):
        return error.response.status_code
    if isinstance(error, BaseExceptionGroup):
        statuses = {
            status
            for child in error.exceptions
            if (status := http_status(child)) is not None
        }
        return next(iter(statuses)) if len(statuses) == 1 else None
    return None


def tool_reply(reply):
    import json

    payload = reply.structuredContent
    if payload is None and len(reply.content) == 1 and reply.content[0].type == "text":
        payload = json.loads(reply.content[0].text)
    return payload
