"""S02 HTTP replay, declared dependency preflight, and ownership checks."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import time
from urllib import error, parse, request
import uuid

import yaml

CASE = Path(__file__).resolve().parents[1]
ENVIRONMENT = {
    "MODEL_AGENT_PROVIDER",
    "MODEL_AGENT_API_BASE",
    "MODEL_AGENT_NAME",
    "PORT",
}
SESSION_FAILURES = {
    "S02_SESSION_CONTEXT_MISSING",
    "S02_SESSION_REQUEST_FAILED",
    "S02_SESSION_STORE_UNAVAILABLE",
    "S02_INVALID_SESSION_ID",
}


def emit_receipt(event, receipt):
    """Serialize versioned receipts without passing duplicate keyword fields."""
    if receipt.get("schema_version") != 1:
        raise ValueError("RECEIPT_VERSION")
    print(json.dumps(dict(receipt, event=event), ensure_ascii=False), flush=True)


def source_digest():
    # Bind to the logical build archive, independent of checkout path changes.
    inputs = json.loads((CASE / "runtime/build-inputs.json").read_text())
    parts = [
        f"{item['archive']}:{hashlib.sha256((CASE / item['source']).read_bytes()).hexdigest()}"
        for item in inputs
    ]
    shared = CASE.parents[1] / "engine/runtime_model_key.py"
    parts.append(
        f"engine/runtime_model_key.py:{hashlib.sha256(shared.read_bytes()).hexdigest()}"
    )
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def dependency_inventory(declared, *, defer_egress=False):
    unknown = []
    if not isinstance(declared, dict):
        return {"schema_version": 1, "status": "blocked", "unknown": ["declaration"]}
    env = declared.get("environment")
    if not isinstance(env, dict):
        unknown.append("environment")
    else:
        unknown.extend(sorted(set(env) - ENVIRONMENT))
    if declared.get("source_sha256") != source_digest():
        unknown.append("source_sha256")
    egress = declared.get("egress")
    if defer_egress and egress is None:
        pass  # An exact egress URL is checked after the route exists.
    elif not isinstance(egress, list) or not egress:
        unknown.append("egress")
    elif any(
        parse.urlsplit(url).scheme != "https"
        or not parse.urlsplit(url).hostname
        or parse.urlsplit(url).username
        or parse.urlsplit(url).query
        for url in egress
    ):
        unknown.append("egress_url")
    return {
        "schema_version": 1,
        "status": "blocked" if unknown else "passed",
        "source_sha256": source_digest(),
        "unknown": unknown,
        "framework": {
            "veadk": "1.0.10",
            "google-adk": "2.2.0",
            "agentkit-sdk-python": "0.8.1",
        },
        "protocol": 'GET /healthz; POST /invoke {"input": "<text>"}',
        "environment_names": sorted(env) if isinstance(env, dict) else [],
        "egress": egress,
        "credential": "Runtime process environment; binding UNKNOWN until verified",
        "persistent_state": False,
        "limitations": [
            "Declared inputs checked against a fixed candidate; not arbitrary source analysis",
            "Egress reachability does not prove network restriction enforcement",
        ],
    }


def compare_response(baseline, candidate, expected):
    mismatches = []
    if baseline[0] != expected["status"]:
        mismatches.append("baseline_status")
    if candidate[0] != expected["status"]:
        mismatches.append("candidate_status")
    for field in ("output", "tool_calls"):
        if field not in expected:
            continue
        if (
            not isinstance(baseline[1], dict)
            or baseline[1].get(field) != expected[field]
        ):
            mismatches.append("baseline_" + field)
        if (
            not isinstance(candidate[1], dict)
            or candidate[1].get(field) != expected[field]
        ):
            mismatches.append("candidate_" + field)
        if (
            not isinstance(baseline[1], dict)
            or not isinstance(candidate[1], dict)
            or field not in baseline[1]
            or field not in candidate[1]
            or baseline[1][field] != candidate[1][field]
        ):
            mismatches.append(field)
    return mismatches


def inspect_destroy_plan(plan, owned):
    if (
        plan.get("errored")
        or plan.get("deferred_changes")
        or plan.get("complete") is False
    ):
        raise ValueError("DESTROY_PLAN_INCOMPLETE")
    deletions = []
    for row in plan.get("resource_changes", []):
        actions = row["change"]["actions"]
        if actions == ["no-op"] or (actions == ["read"] and row.get("mode") == "data"):
            continue
        if (
            actions != ["delete"]
            or row.get("mode") != "managed"
            or row["address"] not in owned
        ):
            raise ValueError("DESTROY_OUTSIDE_OWNERSHIP")
        deletions.append(row["address"])
    return sorted(deletions)


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def endpoint_url(value, local=False):
    parsed = parse.urlsplit(value)
    valid_local = (
        local
        and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        and parsed.scheme == "http"
    )
    valid_cloud = (
        parsed.scheme == "https"
        and parsed.hostname
        and parsed.hostname.endswith(
            (".volces.com", ".volceapi.com", ".volcengine.com")
        )
    )
    if (
        not (valid_local or valid_cloud)
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("UNTRUSTED_REPLAY_ENDPOINT")
    return value.rstrip("/")


def invoke(endpoint, row, key=None, trace_id=None, *, loopback=False):
    headers = {
        "Accept": "application/json",
        "user_id": "s02-validation",
        "session_id": "s02-" + uuid.uuid4().hex,
    }
    if key:
        headers["Authorization"] = "Bearer " + key
    if trace_id:
        headers["traceparent"] = f"00-{trace_id}-{uuid.uuid4().hex[:16]}-01"
    body = row.get("body")
    raw = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
    if raw:
        headers["Content-Type"] = "application/json"
    req = request.Request(
        endpoint + row["path"], data=raw, method=row["method"], headers=headers
    )
    handlers = [NoRedirect]
    if loopback:
        handlers.append(request.ProxyHandler({}))
    try:
        response = request.build_opener(*handlers).open(req, timeout=90)
    except error.HTTPError as exc:
        response = exc
    with response:
        payload = response.read(262145)
        if len(payload) > 262144:
            raise ValueError("REPLAY_RESPONSE_TOO_LARGE")
        try:
            result = json.loads(payload)
        except ValueError:
            result = {"error": "non_json"}
        return (
            response.status,
            result,
            response.headers.get("x-faas-request-id")
            or response.headers.get("x-request-id"),
        )


def verify_demo(endpoint, key, progress=None):
    """Verify the deployed fixed Demo against fixtures, without inventing a baseline."""
    endpoint = endpoint_url(endpoint)
    fixture = yaml.safe_load((CASE / "fixtures/requests.yaml").read_text())
    records, last_model_request = [], None
    for row in fixture["replay"]["cases"]:
        if row["expect"]["status"] == 200:
            if last_model_request is not None:
                while time.monotonic() - last_model_request < 61:
                    if progress:
                        progress("quota_wait", case=row["name"])
                    time.sleep(
                        max(0, min(20, 61 - (time.monotonic() - last_model_request)))
                    )
        trace_id, started = uuid.uuid4().hex, int(time.time())
        try:
            status, response, request_id = invoke(
                endpoint, row["request"], key, trace_id
            )
            # Compare only to the known business fixture, never the target to itself.
            mismatches = compare_response(
                (row["expect"]["status"], row["expect"]),
                (status, response),
                row["expect"],
            )
            model = response.get("model", {}) if isinstance(response, dict) else {}
            if row["expect"]["status"] == 200 and (
                not isinstance(model, dict)
                or model.get("validated") is not True
                or type(model.get("total_tokens")) is not int
                or model["total_tokens"] <= 0
            ):
                mismatches.append("model_not_verified")
            record = {
                "case": row["name"],
                "http": status,
                "request_id": request_id,
                "mismatches": mismatches,
                "trace_id": trace_id,
                "observed_at": started,
                "model_validated": isinstance(model, dict)
                and model.get("validated") is True,
                "total_tokens": model.get("total_tokens")
                if isinstance(model, dict) and type(model.get("total_tokens")) is int
                else None,
            }
            # Record fact equality, not arbitrary upstream response bodies.
            record["business_facts_match"] = not any(
                item.startswith("candidate_") or item in ("output", "tool_calls")
                for item in mismatches
            )
        except (OSError, ValueError):
            record = {
                "case": row["name"],
                "http": None,
                "request_id": None,
                "mismatches": ["REQUEST_FAILED"],
                "trace_id": trace_id,
                "observed_at": started,
            }
        finally:
            if row["expect"]["status"] == 200:
                # A slow or failed request may consume model quota until it ends.
                last_model_request = time.monotonic()
        records.append(record)
        if progress:
            progress("demo_case", case=row["name"], mismatches=record["mismatches"])
    failures = sum(bool(row["mismatches"]) for row in records)
    return {
        "schema_version": 1,
        "status": "failed" if failures else "passed",
        "checked_cases": len(records),
        "failed_cases": failures,
        "cases": records,
    }


def replay(
    baseline,
    candidate,
    *,
    baseline_key=None,
    candidate_key=None,
    require_model=True,
    progress=None,
):
    fixture = yaml.safe_load((CASE / "fixtures/requests.yaml").read_text())
    records = []
    last_model_request = None

    def paced(endpoint, row, key, trace_id=None):
        nonlocal last_model_request
        if require_model and row["expect"]["status"] == 200:
            if last_model_request is not None:
                # Bound the fixed candidate's 60-second model quota, even if both
                # endpoints happen to share a Consumer. Never automatically raise it.
                while time.monotonic() - last_model_request < 61:
                    if progress:
                        progress("quota_wait", case=row["name"])
                    time.sleep(
                        max(0, min(20, 61 - (time.monotonic() - last_model_request)))
                    )
        started = int(time.time())
        try:
            response = invoke(endpoint, row["request"], key, trace_id)
            return response, started, int(time.time())
        finally:
            if require_model and row["expect"]["status"] == 200:
                last_model_request = time.monotonic()

    for row in fixture["replay"]["cases"]:
        baseline_trace, trace_id = uuid.uuid4().hex, uuid.uuid4().hex
        before, baseline_started, baseline_finished = paced(
            baseline, row, baseline_key, baseline_trace
        )
        after, started, finished = paced(candidate, row, candidate_key, trace_id)
        mismatches = compare_response(before[:2], after[:2], row["expect"])
        if require_model and row["expect"]["status"] == 200:
            for label, result in (("baseline", before), ("candidate", after)):
                model = (
                    result[1].get("model", {}) if isinstance(result[1], dict) else {}
                )
                if (
                    not isinstance(model, dict)
                    or model.get("validated") is not True
                    or not isinstance(model.get("total_tokens"), int)
                    or model["total_tokens"] <= 0
                ):
                    mismatches.append(label + "_model_not_verified")
        # An upstream 502 needs its own correlation data. A client-supplied
        # traceparent is not proof that the platform recorded a Trace.
        baseline_id = before[2]
        if (
            not isinstance(baseline_id, str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{6,128}", baseline_id)
            or baseline_id in (baseline_key, candidate_key, "UNKNOWN")
        ):
            baseline_id = None
        records.append(
            {
                "case": row["name"],
                "input": row["request"].get("body"),
                "baseline": {
                    "http": before[0],
                    "response": before[1],
                    "request_id": baseline_id,
                    "client_trace_id": baseline_trace,
                    "observed_at": baseline_started,
                    "finished_at": baseline_finished,
                },
                "candidate": {
                    "http": after[0],
                    "response": after[1],
                    "request_id": after[2],
                },
                "trace_id": trace_id,
                "observed_at": started,
                "finished_at": finished,
                "mismatches": mismatches,
            }
        )
        if progress:
            progress("replay_case", case=row["name"], mismatches=mismatches)
    return {
        "schema_version": 1,
        "compared_cases": len(records),
        "mismatches": sum(bool(row["mismatches"]) for row in records),
        "cases": records,
    }


def replay_sessions(baseline, candidate):
    """Compare three loopback migration routes to an independent baseline session."""
    endpoints = {
        "baseline": endpoint_url(baseline, local=True),
        "candidate": endpoint_url(candidate, local=True),
    }
    if any(parse.urlsplit(url).scheme != "http" for url in endpoints.values()):
        raise ValueError("S02_SESSION_REPLAY_LOOPBACK_REQUIRED")
    if endpoints["baseline"] == endpoints["candidate"]:
        raise ValueError("S02_SESSION_REPLAY_DISTINCT_ENDPOINTS_REQUIRED")
    fixture = yaml.safe_load((CASE / "fixtures/requests.yaml").read_text())
    records = []
    run_id = uuid.uuid4().hex

    def turn(side, session_id, row):
        request_row = {
            "path": "/invoke",
            "method": "POST",
            "body": {"input": row["input"], "session_id": session_id},
        }
        try:
            return invoke(endpoints[side], request_row, loopback=True)[:2]
        except (OSError, ValueError):
            return None, {"error": "S02_SESSION_REQUEST_FAILED"}

    for case in fixture["session_replay"]["cases"]:
        prefix = f"{case['session_id']}-{run_id}"
        turns = case["turns"]
        reference = [turn("baseline", prefix + "-reference", row) for row in turns]
        for route, first, rest in (
            ("candidate", "candidate", "candidate"),
            ("continue", "baseline", "candidate"),
            ("rollback", "candidate", "baseline"),
        ):
            for i, row in enumerate(turns):
                side = first if i == 0 else rest
                result = turn(side, f"{prefix}-{route}", row)
                mismatches = compare_response(reference[i], result, row["expect"])
                baseline_body = reference[i][1]
                baseline_code = (
                    baseline_body.get("error")
                    if isinstance(baseline_body, dict)
                    else None
                )
                target_code = (
                    result[1].get("error") if isinstance(result[1], dict) else None
                )
                if isinstance(baseline_code, str) and baseline_code in SESSION_FAILURES:
                    mismatches.append("baseline_" + baseline_code)
                if isinstance(target_code, str) and target_code in SESSION_FAILURES:
                    mismatches.append(target_code)
                records.append(
                    {
                        "case": case["name"],
                        "route": route,
                        "turn": i + 1,
                        "endpoint": side,
                        "baseline_http": reference[i][0],
                        "actual_http": result[0],
                        "mismatches": mismatches,
                    }
                )
    failed = sum(bool(record["mismatches"]) for record in records)
    return {
        "schema_version": 1,
        "scope": "s02_local_session_replay",
        "status": "failed" if failed else "passed",
        "compared_turns": len(records),
        "failed_turns": failed,
        "turns": records,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=replay_sessions.__doc__)
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--candidate", required=True)
    args = parser.parse_args()
    try:
        report = replay_sessions(args.baseline, args.candidate)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False))
    raise SystemExit(0 if report["status"] == "passed" else 1)
