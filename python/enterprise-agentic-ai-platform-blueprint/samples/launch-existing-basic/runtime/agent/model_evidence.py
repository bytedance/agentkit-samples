"""Validate actual ADK model/tool events against the preserved order core."""

import json

from app import run_agent


def failure_details(exc):
    """Fixed diagnostic codes only; upstream messages and bodies may contain secrets."""
    status = None
    for field in ("status_code", "status", "code"):
        try:
            value = getattr(exc, field, None)
        except Exception:
            continue
        if type(value) is int and 100 <= value <= 599:
            status = value
            break
    known = {
        "MODEL_EVENT_ERROR",
        "MODEL_TOOL_OR_USAGE_MISMATCH",
        "MODEL_FACTS_MISMATCH",
    }
    if status == 429:
        code = "MODEL_UPSTREAM_RATE_LIMITED"
    elif status in (401, 403):
        code = "MODEL_UPSTREAM_CREDENTIAL_REJECTED"
    elif status is not None:
        code = "MODEL_UPSTREAM_HTTP_ERROR"
    elif isinstance(exc, TimeoutError):
        code = "MODEL_TIMEOUT"
    elif isinstance(exc, json.JSONDecodeError):
        code = "MODEL_OUTPUT_JSON_INVALID"
    elif isinstance(exc, ValueError) and str(exc) in known:
        code = str(exc)
    else:
        code = "MODEL_FAILURE_UNCLASSIFIED"
    return {"code": code, "upstream_http": status}


def validate_events(user_input, events):
    expected = run_agent(user_input)
    calls, results, text, tokens = [], [], "", 0
    for event in events:
        if not isinstance(event, dict) or event.get("errorCode") or event.get("error"):
            raise ValueError("MODEL_EVENT_ERROR")
        if event.get("partial"):
            continue
        usage = event.get("usageMetadata") or {}
        tokens += usage.get("totalTokenCount", 0)
        content = event.get("content") or {}
        for part in content.get("parts") or []:
            if part.get("functionCall"):
                call = part["functionCall"]
                calls.append({"name": call["name"], "args": call["args"]})
            if part.get("functionResponse"):
                response = part["functionResponse"]
                results.append(
                    {"name": response["name"], "result": response["response"]}
                )
            if part.get("text") and not part.get("thought"):
                text = part["text"]
    expected_calls = [
        {"name": call["name"], "args": call["args"]} for call in expected["tool_calls"]
    ]
    expected_results = [
        {"name": call["name"], "result": call["result"]}
        for call in expected["tool_calls"]
    ]
    if (
        calls != expected_calls
        or results != expected_results
        or not isinstance(tokens, int)
        or tokens <= 0
    ):
        raise ValueError("MODEL_TOOL_OR_USAGE_MISMATCH")
    # No fuzzy prose heuristic: the model must produce the agreed business facts.
    facts = json.loads(text.strip())
    wanted = (
        {
            "order_id": expected_calls[0]["args"]["order_id"],
            **expected_results[0]["result"],
        }
        if expected_calls
        else {"status": "needs_order_id"}
    )
    if facts != wanted:
        raise ValueError("MODEL_FACTS_MISMATCH")
    return dict(
        expected, model={"validated": True, "facts": facts, "total_tokens": tokens}
    )
