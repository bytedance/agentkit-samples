"""Correlate APMPlus span details and tags without persisting telemetry payloads."""

import re
import time

from engine.verify.fundamentals import valid_id

SOURCE = "apmplus-structured-spans-v2"
SPAN_LIMIT = 40
MODEL_TAGS = ("gen_ai.request.model", "gen_ai.response.model")
TOOL_TAG = "gen_ai.tool.name"


def _client_span_id(value):
    return (
        isinstance(value, str)
        and re.fullmatch(r"[0-9a-f]{16}", value)
        and value != "0" * 16
    )


def _indexed_spans(spans, trace_id, count, *, detail=False):
    if not isinstance(spans, list) or len(spans) != count:
        return {}
    indexed = {}
    for span in spans:
        if not isinstance(span, dict):
            return {}
        span_id = span.get("SpanId")
        if (
            not valid_id(span_id)
            or span_id == "UNKNOWN"
            or span_id in indexed
            or span.get("TraceId", trace_id if detail else None) != trace_id
        ):
            return {}
        indexed[span_id] = span
    return indexed


def _span_paths(
    trace, listed_spans, count, runtime_prefix, model, tools, trace_parent_id
):
    trace_id = trace["TraceId"]
    by_id = _indexed_spans(trace.get("SpanList"), trace_id, count, detail=True)
    listed = _indexed_spans(listed_spans, trace_id, count)
    if not by_id or by_id.keys() != listed.keys():
        return None

    roots = []
    for span_id, span in by_id.items():
        listed_span = listed[span_id]
        if any(
            key in listed_span and listed_span[key] != span.get(key)
            for key in ("OperationName", "ParentSpanId", "ServiceName")
        ):
            return None
        parent = span.get("ParentSpanId")
        if parent in (None, ""):
            roots.append((span_id, None))
        elif not valid_id(parent):
            return None
        elif parent not in by_id:
            if parent != trace_parent_id or not _client_span_id(trace_parent_id):
                return None
            roots.append((span_id, parent))
    if len(roots) != 1 or trace_parent_id in by_id:
        return None
    root_id, root_parent = roots[0]

    def runtime_span(span):
        service = span.get("ServiceName")
        return isinstance(service, str) and service.startswith(runtime_prefix)

    if not runtime_span(by_id[root_id]):
        return None

    def path_to_root(start):
        path = [start]
        while path[-1] != root_id:
            parent = by_id[path[-1]].get("ParentSpanId")
            if parent in path or parent not in by_id:
                return None
            path.append(parent)
        return path

    model_path, tool_paths = [], {}
    for span_id, span in by_id.items():
        kind = str(span.get("GenAISpanKind", "")).casefold()
        if (
            span_id == root_id
            or kind not in ("llm", "chat", "tool")
            or type(span.get("Status")) is not int
            or span["Status"] != 0
            or span.get("ErrorInfoList")
            or not runtime_span(span)
        ):
            continue
        path = path_to_root(span_id)
        if not path:
            continue
        operation = span.get("OperationName")
        tags = listed[span_id].get("Tags")
        if not isinstance(tags, dict):
            tags = {}
        if kind == "tool":
            tool = tags.get(TOOL_TAG, operation)
            if isinstance(tool, str) and tool in tools:
                tool_paths.setdefault(tool, path)
        elif model and not model_path:
            names = [tags[key] for key in MODEL_TAGS if key in tags]
            # Match the requested model first. VeADK qualifies it with the configured provider.
            if (
                names[0] in (model, "openai/" + model)
                if names
                else operation in (model, "chat " + model)
            ):
                model_path = path
    if (model and not model_path) or set(tools) != set(tool_paths):
        return None
    return {
        "root_span_id": root_id,
        "root_parent_span_id": root_parent,
        "model_span_path": model_path,
        "tool_span_paths": tool_paths,
    }


def _query(cloud, action, body):
    try:
        out, status, headers = cloud.api.call_api(
            f"/{action}/2026-01-01/apmplus_server/post/application_json/",
            "POST",
            {},
            [],
            {"Accept": "application/json", "Content-Type": "application/json"},
            body=body,
            response_type="object",
            auth_settings=["volcengineSign"],
            _return_http_data_only=False,
            _request_timeout=(5, 20),
        )
    except Exception:
        return {}, {}
    return (out, headers or {}) if status == 200 and isinstance(out, dict) else ({}, {})


def lookup(
    cloud, trace_id, started, runtime_id, *, model=None, tools=(), trace_parent_id=None
):
    """Retry late spans within the invocation window and retain only correlation evidence."""
    from engine.provision.cloud import request_id

    prefix = runtime_id + "."
    started = int(started)
    list_query = {
        "StartTime": started - 3,
        "EndTime": min(started + 185, max(started + 45, int(time.time()) + 3)),
        "Filters": [{"Op": "in", "Key": "trace_id", "Values": [trace_id]}],
        "Order": "DESC",
        "OrderBy": "start_time_millisecond",
        "Offset": 0,
        "Limit": SPAN_LIMIT,
        "MinCallCostMillisecond": 0,
        "MaxCallCostMillisecond": 0,
        "TagFilters": [],
        "BusinessCarrier": "agentkit_runtime",
    }
    last = {"matched": False, "source": SOURCE, "code": "TRACE_NOT_FOUND"}
    for attempt in range(8):
        out, headers = _query(
            cloud, "GetTraceDetail", {"TraceId": trace_id, "SuggestTime": started}
        )
        detail, summary = out.get("Trace"), out.get("Summary")
        count = summary.get("SpanNums") if isinstance(summary, dict) else None
        if isinstance(detail, dict) and type(count) is int and count > 0:
            service = detail.get("ServiceName")
            query_id = request_id(headers)
            last.update(request_id=query_id, observed_at=time.time())
            if summary.get("ErrorSpanIds"):
                return {**last, "code": "TRACE_HAS_ERROR"}
            if (
                detail.get("TraceId") != trace_id
                or not isinstance(service, str)
                or not service.startswith(prefix)
            ):
                return {**last, "code": "TRACE_RUNTIME_OR_MODEL_MISMATCH"}
            if count > SPAN_LIMIT:
                return {**last, "code": "TRACE_SPAN_LIMIT_EXCEEDED"}
            listed, listed_headers = _query(cloud, "ListSpan", list_query)
            span_query_id = request_id(listed_headers)
            paths = _span_paths(
                detail,
                listed.get("SpanList"),
                count,
                prefix,
                model,
                tools,
                trace_parent_id,
            )
            if paths is not None:
                if query_id != span_query_id and all(
                    valid_id(ref) and ref != "UNKNOWN"
                    for ref in (query_id, span_query_id)
                ):
                    observed_at = time.time()
                    return {
                        "matched": True,
                        "source": SOURCE,
                        "request_id": query_id,
                        "observed_at": observed_at,
                        "proof": {
                            "source": SOURCE,
                            "trace_id": trace_id,
                            "runtime_id": runtime_id,
                            "query_request_id": query_id,
                            "span_query_request_id": span_query_id,
                            "trace_parent_id": trace_parent_id,
                            "span_count": count,
                            **paths,
                        },
                    }
                last["code"] = "TRACE_QUERY_REQUEST_ID_MISSING"
            else:
                last["code"] = "TRACE_RUNTIME_OR_MODEL_MISMATCH"
        if attempt < 7:
            time.sleep(3)
    return last


def valid_release_proof(
    proof, *, trace_id, runtime_id, query_id, trace_parent_id, tools
):
    """Validate the joined span evidence against the independently recorded invocation."""
    if (
        not isinstance(proof, dict)
        or set(proof)
        != {
            "source",
            "trace_id",
            "runtime_id",
            "query_request_id",
            "span_query_request_id",
            "trace_parent_id",
            "span_count",
            "root_span_id",
            "root_parent_span_id",
            "model_span_path",
            "tool_span_paths",
        }
        or proof["source"] != SOURCE
        or (
            proof["trace_id"],
            proof["runtime_id"],
            proof["query_request_id"],
            proof["trace_parent_id"],
        )
        != (trace_id, runtime_id, query_id, trace_parent_id)
        or any(
            not valid_id(value) or value == "UNKNOWN"
            for value in (
                trace_id,
                runtime_id,
                query_id,
                proof["span_query_request_id"],
                proof["root_span_id"],
            )
        )
        or proof["span_query_request_id"] == query_id
        or not _client_span_id(trace_parent_id)
        or proof["root_parent_span_id"] not in (None, trace_parent_id)
        or type(proof["span_count"]) is not int
        or not 1 <= proof["span_count"] <= SPAN_LIMIT
        or not isinstance(proof["tool_span_paths"], dict)
        or set(proof["tool_span_paths"]) != set(tools)
    ):
        return False
    paths = [proof["model_span_path"], *proof["tool_span_paths"].values()]
    if any(
        not isinstance(path, list)
        or len(path) < 2
        or not all(valid_id(span) and span != "UNKNOWN" for span in path)
        or len(path) != len(set(path))
        or path[-1] != proof["root_span_id"]
        or trace_parent_id in path
        for path in paths
    ):
        return False
    parents = {}
    for path in paths:
        for span, parent in zip(path, [*path[1:], proof["root_parent_span_id"]]):
            if span in parents and parents[span] != parent:
                return False
            parents[span] = parent
    return len(parents) <= proof["span_count"] and len(
        {path[0] for path in paths}
    ) == len(paths)
