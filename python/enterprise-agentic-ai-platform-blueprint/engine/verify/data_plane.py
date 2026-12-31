"""Bounded data-plane requests and the shared Runtime smoke protocol."""

from http.client import HTTPException
import json
from urllib import error, request
from uuid import uuid4

from engine.provision.cloud import request_id, trusted_url
from engine.errors import Blocked, require

MAX_BODY = 262144
S01_SMOKE_MARKER = "S01_OK"
S01_SMOKE_PROMPT = "这是连通性测试。请原样输出 S01_OK；不要加标点、格式或其他文字。"


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def exchange(
    url,
    *,
    key=None,
    data=None,
    headers=None,
    timeout=45,
    use_proxy=False,
    read_error_body=False,
    return_headers=False,
):
    headers = dict(headers or {})
    if key:
        headers["Authorization"] = "Bearer " + key
    body = None
    if data is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(data, ensure_ascii=False).encode()
    opener = (
        request.build_opener(NoRedirect)
        if use_proxy
        else request.build_opener(request.ProxyHandler({}), NoRedirect)
    )
    try:
        try:
            out = opener.open(
                request.Request(url, data=body, headers=headers), timeout=timeout
            )
        except error.HTTPError as response:
            out = response
        read_body = not isinstance(out, error.HTTPError) or read_error_body
        with out as response:
            raw = response.read(MAX_BODY + 1) if read_body else b""
            require(
                return_headers or len(raw) <= MAX_BODY, "DATA_PLANE_RESPONSE_TOO_LARGE"
            )
            # A bounded read may return early without raising for a short Content-Length body.
            length = getattr(response, "length", None)
            if (
                read_body
                and type(length) is int
                and length > 0
                and len(raw) <= MAX_BODY
            ):
                raise Blocked("DATA_PLANE_RESPONSE_INCOMPLETE")
            return (
                (response.status, dict(response.headers), raw)
                if return_headers
                else (response.status, request_id(response.headers), raw)
            )
    except HTTPException:
        raise Blocked("DATA_PLANE_RESPONSE_INCOMPLETE") from None
    except (OSError, ValueError):
        raise Blocked("DATA_PLANE_UNAVAILABLE") from None


def runtime_http(
    endpoint, path, key=None, prompt=None, trace_id=None, *, use_proxy=True
):
    headers = {"Accept": "text/event-stream, application/json"}
    if trace_id:
        headers.update(
            traceparent=f"00-{trace_id}-{uuid4().hex[:16]}-01",
            user_id="s01-validation",
            session_id=f"s01-{uuid4().hex}",
        )
    return exchange(
        endpoint + path,
        key=key,
        data={"prompt": prompt} if prompt else None,
        headers=headers,
        use_proxy=use_proxy,
    )


def runtime_reference(cloud, runtime_id, endpoint):
    obj, _, headers = cloud.agent("GetRuntime", {"RuntimeId": runtime_id})
    version = obj.get("CurrentVersionNumber")
    require(
        obj.get("RuntimeId") == runtime_id
        and obj.get("Status") == "Ready"
        and obj.get("CurrentVersionType") == "Formal"
        and type(version) is int
        and version > 0,
        "RUNTIME_FORMAL_READBACK_MISMATCH",
    )
    require(
        isinstance(obj.get("Endpoint"), str)
        and trusted_url(obj["Endpoint"]) == trusted_url(endpoint),
        "RUNTIME_PUBLIC_ENDPOINT_MISMATCH",
    )
    return obj, request_id(headers)


def runtime_key(obj):
    auth = obj.get("AuthorizerConfiguration", {}).get("KeyAuth", {})
    key = auth.get("ApiKey")
    if auth.get("ApiKeys") is not None:
        keys = auth["ApiKeys"]
        require(
            isinstance(keys, list) and len(keys) == 1 and isinstance(keys[0], dict),
            "RUNTIME_INBOUND_KEY_AMBIGUOUS",
        )
        key = keys[0].get("Key")
    require(
        isinstance(key, str)
        and key
        and key.isascii()
        and not any(ord(c) < 33 or ord(c) == 127 for c in key),
        "RUNTIME_INBOUND_KEY_EMPTY",
    )
    return key


def runtime_stream(raw):
    """Extract structured VeADK results in memory for smoke and release replay."""
    events = [
        json.loads(row[6:])
        for row in raw.splitlines()
        if row.startswith(b"data: ") and row.rstrip() != b"data: [DONE]"
    ]
    require(
        events
        and all(
            isinstance(event, dict)
            and not event.get("error")
            and not event.get("errorCode")
            for event in events
        ),
        "INVOKE_STREAM_ERROR",
    )

    def text(event):
        return "".join(
            part.get("text", "")
            for part in event.get("content", {}).get("parts", [])
            if not part.get("thought")
        )

    final = [text(event).strip() for event in events if not event.get("partial")]
    reply = (
        next((line for line in reversed(final) if line), "")
        or "".join(text(event) for event in events if event.get("partial")).strip()
    )
    tokens = [
        event.get("usageMetadata", {}).get("totalTokenCount", 0) for event in events
    ]
    require(
        all(type(value) is int and value >= 0 for value in tokens),
        "INVOKE_STREAM_ERROR",
    )
    calls = [
        part["functionCall"]
        for event in events
        if not event.get("partial")
        for part in event.get("content", {}).get("parts", [])
        if "functionCall" in part
    ]
    return {"output": reply, "tokens": max(tokens), "tool_calls": calls}


def runtime_reply(raw, marker):
    """Evaluate the S01 VeADK stream without retaining raw model content."""
    result = runtime_stream(raw)
    require(
        result["output"] == marker and result["tokens"] > 0,
        "MODEL_REPLY_OR_USAGE_NOT_VERIFIED",
    )
    return result["tokens"]
