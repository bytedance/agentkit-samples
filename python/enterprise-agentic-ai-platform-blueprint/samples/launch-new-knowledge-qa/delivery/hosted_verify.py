"""Trace and request receipt helpers for S04 v2."""

import re


RECEIPT = re.compile(r"[A-Za-z0-9_.-]{1,128}")
TRACE_TIMEOUT = {"_request_timeout": (5, 20)}
SPAN_LIMIT = 40


def require(condition, code):
    if not condition:
        raise RuntimeError(code)


def receipt(headers, required=True):
    value = next(
        (
            headers.get(k)
            for k in (
                "x-faas-request-id",
                "x-request-id",
                "X-TT-LOGID",
                "x-volc-request-id",
                "request-id",
            )
            if headers.get(k)
        ),
        "",
    )
    if RECEIPT.fullmatch(value):
        return value
    require(not required, "S04_REQUEST_RECEIPT_MISSING")
    return None


def list_trace_spans(cloud, trace_id, started):
    # GetTraceDetail omits custom Tags; ListSpan supports exact TraceId filtering.
    data, status, headers = cloud.api.call_api(
        "/ListSpan/2026-01-01/apmplus_server/post/application_json/",
        "POST",
        {},
        [],
        {"Accept": "application/json", "Content-Type": "application/json"},
        body={
            "StartTime": started - 3,
            "EndTime": started + 45,
            "Filters": [{"Op": "in", "Key": "trace_id", "Values": [trace_id]}],
            "Order": "DESC",
            "OrderBy": "start_time_millisecond",
            "Offset": 0,
            "Limit": SPAN_LIMIT,
            "MinCallCostMillisecond": 0,
            "MaxCallCostMillisecond": 0,
            "TagFilters": [],
            "BusinessCarrier": "agentkit_runtime",
        },
        response_type="object",
        auth_settings=["volcengineSign"],
        _return_http_data_only=False,
        **TRACE_TIMEOUT,
    )
    return (data.get("SpanList") or [], headers) if status == 200 else ([], headers)
