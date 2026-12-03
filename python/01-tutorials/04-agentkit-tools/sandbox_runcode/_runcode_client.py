"""Direct HTTP access to the sandbox Jupyter execution endpoint."""

from __future__ import annotations

from urllib.parse import urlsplit, urlunsplit

import requests

from _common import print_json, redact


def execute_code(
    endpoint: str, body: dict, http_timeout: int, *, print_response: bool = True
) -> dict:
    parsed = urlsplit(endpoint)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.fragment
    ):
        raise ValueError("Endpoint must be an HTTP(S) URL without userinfo or fragment")
    url = urlunsplit(
        (parsed.scheme, parsed.netloc, "/v1/jupyter/execute", parsed.query, "")
    )
    try:
        response = requests.post(
            url,
            json=body,
            timeout=http_timeout,
            allow_redirects=False,
        )
    except requests.RequestException:
        raise RuntimeError(
            "RunCode network request failed; execution may have started, not retried"
        ) from None
    with response:
        try:
            payload = response.json()
        except ValueError:
            raise RuntimeError(
                f"RunCode returned non-JSON HTTP {response.status_code}"
            ) from None
        if print_response:
            print_json({"http_status": response.status_code, "response": payload})
        if not 200 <= response.status_code < 300:
            raise RuntimeError(f"RunCode HTTP {response.status_code}")
    if not isinstance(payload, dict) or payload.get("success") is not True:
        raise RuntimeError("RunCode API reported failure")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise RuntimeError("RunCode response is missing a data object")
    status = str(data.get("status", "")).lower()
    outputs = data.get("outputs")
    if not isinstance(outputs, list):
        raise RuntimeError("RunCode response is missing outputs")
    if (
        status in {"error", "failed", "timeout", "timed_out"}
        or data.get("error")
        or any(
            isinstance(output, dict) and output.get("output_type") == "error"
            for output in outputs
        )
    ):
        message = "Sandbox code execution failed"
        if print_response:
            message += "; see the response above"
        raise RuntimeError(message)
    if status not in {"ok", "idle", "success", "succeeded"}:
        raise RuntimeError(f"Unexpected RunCode status: {redact(status) or 'missing'}")
    return payload
