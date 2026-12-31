"""Declared customer replay rules. No executable expressions or raw response receipts."""

import hashlib
import json
import math
import re
import time
from urllib.parse import urlsplit
from uuid import uuid4

from engine.errors import require


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def image_reference(config):
    deployment = config["runtime_deployment"]
    tag, digest = deployment.get("image"), deployment.get("expected_image_digest")
    require(
        isinstance(tag, str)
        and isinstance(digest, str)
        and re.fullmatch(r"sha256:[a-f0-9]{64}", digest),
        "S02_IMAGE_PAIR_REQUIRED",
    )
    match = re.fullmatch(
        r"([a-z][a-z0-9-]{1,28}[a-z0-9])-"
        + re.escape(config["region"])
        + r"\.cr\.volces\.com/([a-z0-9]+(?:[._-][a-z0-9]+)*)/"
        r"([a-z0-9]+(?:(?:[./]|-+|_{1,2})[a-z0-9]+)*):([A-Za-z0-9_][A-Za-z0-9_.-]{0,127})",
        tag,
    )
    require(match is not None, "S02_APPROVED_CR_IMAGE_REQUIRED")
    registry, namespace, repository, _ = match.groups()
    return {
        "registry": registry,
        "namespace": namespace,
        "repository": repository,
        "existing_registry": True,
        "existing_namespace": True,
        "existing_repository": True,
    }


def baseline_url(value):
    require(isinstance(value, str), "S02_BASELINE_HTTPS_REQUIRED")
    parsed = urlsplit(value)
    require(
        parsed.scheme == "https"
        and parsed.hostname
        and not parsed.username
        and not parsed.password
        and not parsed.query
        and not parsed.fragment
        and parsed.port in (None, 443)
        and not any(c.isspace() for c in value),
        "S02_BASELINE_HTTPS_REQUIRED",
    )
    return value.rstrip("/")


def validate_application(application):
    require(
        isinstance(application, dict)
        and set(application)
        == {"framework", "version", "port", "protocol", "authentication_probe_protocol"}
        and all(
            isinstance(application[k], str) and 0 < len(application[k]) <= 100
            for k in ("framework", "version")
        )
        and type(application["port"]) is int
        and application["port"] == 8000
        and application["protocol"] == "s02-http-json/v1"
        and application["authentication_probe_protocol"] == "authentication-v1",
        "S02_CUSTOMER_APPLICATION_PROTOCOL_REQUIRED",
    )


def field_path(path):
    require(
        isinstance(path, str)
        and re.fullmatch(
            r"\$\.[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*){0,7}", path
        ),
        "S02_REPLAY_FIELD_PATH_INVALID",
    )
    require(
        not any(
            re.search(
                r"secret|token|password|credential|api.?key|authorization", part, re.I
            )
            for part in path.split(".")[1:]
        ),
        "S02_REPLAY_SECRET_FIELD_FORBIDDEN",
    )
    return path.split(".")[1:]


def validate_contract(contract):
    require(
        isinstance(contract, dict)
        and set(contract) == {"schema_version", "cases"}
        and type(contract["schema_version"]) is int
        and contract["schema_version"] == 1
        and isinstance(contract["cases"], list)
        and 0 < len(contract["cases"]) <= 100,
        "S02_REPLAY_CONTRACT_INVALID",
    )
    ids = set()
    for case in contract["cases"]:
        require(
            isinstance(case, dict)
            and set(case)
            == {
                "id",
                "request",
                "expected_status",
                "rules",
                "tools",
                "forbidden_tools",
                "denial",
                "positive_case",
                "max_duration_ms",
                "require_model",
            },
            "S02_REPLAY_CASE_FIELDS_INVALID",
        )
        require(
            isinstance(case["id"], str)
            and re.fullmatch(r"[a-z][a-z0-9-]{0,63}", case["id"])
            and case["id"] not in ids,
            "S02_REPLAY_CASE_ID_INVALID",
        )
        ids.add(case["id"])
        require(
            isinstance(case["request"], dict)
            and set(case["request"]) == {"input"}
            and isinstance(case["request"]["input"], str)
            and 0 < len(case["request"]["input"]) <= 4096,
            "S02_REPLAY_REQUEST_INVALID",
        )
        require(
            type(case["expected_status"]) is int
            and case["expected_status"] in (200, 400, 401, 403, 404, 422)
            and type(case["max_duration_ms"]) is int
            and 0 < case["max_duration_ms"] <= 120000
            and type(case["require_model"]) is bool,
            "S02_REPLAY_EXPECTATION_INVALID",
        )
        require(
            isinstance(case["rules"], list) and case["rules"],
            "S02_REPLAY_RULES_REQUIRED",
        )
        paths = set()
        for rule in case["rules"]:
            require(
                isinstance(rule, dict)
                and set(rule) == {"path", "operator", "type", "value"}
                and rule["operator"] in ("equals", "contains", "one_of")
                and rule["type"] in ("string", "number", "boolean", "object", "array"),
                "S02_REPLAY_RULE_INVALID",
            )
            field_path(rule["path"])
            require(rule["path"] not in paths, "S02_REPLAY_DUPLICATE_FIELD")
            paths.add(rule["path"])
            require(
                rule["operator"] != "contains" or rule["type"] == "string",
                "S02_REPLAY_RULE_INVALID",
            )
            require(
                rule["operator"] != "one_of"
                or isinstance(rule["value"], list)
                and rule["value"],
                "S02_REPLAY_RULE_INVALID",
            )
            values = rule["value"] if rule["operator"] == "one_of" else [rule["value"]]
            require(
                all(type_matches(value, rule["type"]) for value in values),
                "S02_REPLAY_RULE_TYPE_INVALID",
            )
        require(
            isinstance(case["tools"], list)
            and isinstance(case["forbidden_tools"], list),
            "S02_REPLAY_TOOLS_INVALID",
        )
        names = set()
        for tool in case["tools"]:
            require(
                isinstance(tool, dict)
                and set(tool) == {"name", "args", "result"}
                and isinstance(tool["name"], str)
                and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,79}", tool["name"])
                and tool["name"] not in names
                and isinstance(tool["args"], dict)
                and isinstance(tool["result"], dict),
                "S02_REPLAY_TOOLS_INVALID",
            )
            names.add(tool["name"])
        require(
            all(
                isinstance(name, str)
                and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]{0,79}", name)
                and name not in names
                for name in case["forbidden_tools"]
            ),
            "S02_REPLAY_TOOLS_INVALID",
        )
        require(
            case["denial"] in (None, "authentication", "authorization")
            and (
                case["positive_case"] is None or isinstance(case["positive_case"], str)
            ),
            "S02_REPLAY_DENIAL_INVALID",
        )
        if case["expected_status"] in (401, 403):
            require(
                case["denial"]
                == (
                    "authentication"
                    if case["expected_status"] == 401
                    else "authorization"
                )
                and bool(case["positive_case"]),
                "S02_REPLAY_DENIAL_TWIN_REQUIRED",
            )
        if case["denial"]:
            require(
                case["positive_case"]
                and case["expected_status"]
                == (401 if case["denial"] == "authentication" else 403),
                "S02_REPLAY_DENIAL_INVALID",
            )
        else:
            require(case["positive_case"] is None, "S02_REPLAY_DENIAL_INVALID")
    for case in contract["cases"]:
        if case["denial"]:
            twins = [
                row for row in contract["cases"] if row["id"] == case["positive_case"]
            ]
            require(
                len(twins) == 1
                and twins[0]["expected_status"] == 200
                and not twins[0]["denial"],
                "S02_REPLAY_POSITIVE_CASE_INVALID",
            )
    # Reject non-finite values and bound the declaration before any request.
    require(
        len(json.dumps(contract, allow_nan=False).encode()) <= 262144,
        "S02_REPLAY_CONTRACT_TOO_LARGE",
    )
    return contract


def type_matches(value, name):
    return {
        "string": lambda: isinstance(value, str),
        "number": lambda: type(value) in (int, float) and math.isfinite(value),
        "boolean": lambda: type(value) is bool,
        "object": lambda: isinstance(value, dict),
        "array": lambda: isinstance(value, list),
    }[name]()


def same_value(left, right):
    """JSON truth keeps booleans distinct from numbers, including nested tool facts."""
    if type(left) is bool or type(right) is bool:
        return type(left) is type(right) and left == right
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(
            same_value(left[k], right[k]) for k in left
        )
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            same_value(a, b) for a, b in zip(left, right)
        )
    return left == right


def assess(case, status, body, duration_ms):
    mismatches = []
    if status != case["expected_status"]:
        mismatches.append("http_status")
    if duration_ms > case["max_duration_ms"]:
        mismatches.append("duration")
    for rule in case["rules"]:
        value = body
        for part in field_path(rule["path"]):
            value = value.get(part) if isinstance(value, dict) else None
        matched = type_matches(value, rule["type"])
        if matched:
            expected, op = rule["value"], rule["operator"]
            matched = (
                same_value(value, expected)
                if op == "equals"
                else expected in value
                if op == "contains"
                else any(same_value(value, item) for item in expected)
            )
        if not matched:
            mismatches.append("field:" + rule["path"])
    calls = body.get("tool_calls") if isinstance(body, dict) else None
    if case["tools"] or case["forbidden_tools"]:
        if not isinstance(calls, list) or any(
            not isinstance(call, dict) for call in calls
        ):
            mismatches.append("tool_evidence_missing")
        else:
            for tool in case["tools"]:
                found = [call for call in calls if call.get("name") == tool["name"]]
                if (
                    len(found) != 1
                    or not same_value(found[0].get("args"), tool["args"])
                    or not same_value(found[0].get("result"), tool["result"])
                ):
                    mismatches.append("tool:" + tool["name"])
            if any(call.get("name") in case["forbidden_tools"] for call in calls):
                mismatches.append("forbidden_tool")
    return mismatches


def replay(
    contract,
    baseline,
    candidate,
    *,
    invoke,
    trace,
    baseline_key=None,
    candidate_key=None,
    model_interval=61,
):
    validate_contract(contract)
    if baseline is not None:
        baseline = baseline_url(baseline)
        require(baseline != candidate, "S02_BASELINE_MUST_BE_INDEPENDENT")
    rows, last_model = [], None
    for case in contract["cases"]:
        sides = {}
        for side, endpoint, key in (
            ("baseline", baseline, baseline_key),
            ("candidate", candidate, candidate_key),
        ):
            if endpoint is None:
                continue
            if case["require_model"] and last_model is not None:
                while time.monotonic() - last_model < model_interval:
                    time.sleep(
                        min(
                            20, max(0, model_interval - (time.monotonic() - last_model))
                        )
                    )
            trace_id, observed = uuid4().hex, int(time.time())
            started = time.monotonic()
            try:
                # Authentication denials deliberately omit the otherwise valid credential.
                status, body, rid = invoke(
                    endpoint,
                    {"method": "POST", "path": "/invoke", "body": case["request"]},
                    None if case["denial"] == "authentication" else key,
                    trace_id,
                )
                duration = round((time.monotonic() - started) * 1000)
                mismatches = assess(case, status, body, duration)
                telemetry = (
                    trace(trace_id, observed, case)
                    if trace is not None and side == "candidate" and status == 200
                    else None
                )
                model = body.get("model", {}) if isinstance(body, dict) else {}
                tokens = model.get("total_tokens") if isinstance(model, dict) else None
                tokens = tokens if type(tokens) is int and tokens > 0 else None
                rid = (
                    rid
                    if isinstance(rid, str)
                    and re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", rid)
                    else None
                )
                verdict = "failed" if mismatches else "passed"
                if (
                    type(status) is not int
                    or status >= 500
                    or status == 429
                    or status in (401, 403)
                    and case["denial"]
                    and status != case["expected_status"]
                ):
                    verdict = "blocked"
                if (
                    not rid
                    or case["require_model"]
                    and (type(tokens) is not int or tokens <= 0)
                ):
                    verdict = "blocked" if verdict == "passed" else verdict
                if telemetry is not None and (
                    telemetry.get("trace_id") != trace_id
                    or telemetry.get("status") != "passed"
                ):
                    verdict = "blocked" if verdict == "passed" else verdict
                sides[side] = {
                    "status": verdict,
                    "http": status,
                    "request_id": rid,
                    "trace_id": trace_id
                    if telemetry
                    and telemetry.get("status") == "passed"
                    and telemetry.get("trace_id") == trace_id
                    else None,
                    "requested_trace_id": trace_id,
                    "observed_at": observed,
                    "duration_ms": duration,
                    "total_tokens": tokens,
                    "trace": telemetry,
                    "mismatches": mismatches,
                }
            except (OSError, ValueError):
                sides[side] = {
                    "status": "blocked",
                    "code": "S02_REPLAY_REQUEST_FAILED",
                    "http": None,
                    "request_id": None,
                    "trace_id": None,
                    "requested_trace_id": trace_id,
                    "observed_at": observed,
                    "mismatches": [],
                }
            finally:
                if case["require_model"]:
                    last_model = time.monotonic()
        rows.append({"case": case["id"], **sides})
    by_id = {row["case"]: row for row in rows}
    for case, row in zip(contract["cases"], rows):
        if case["denial"]:
            for side in ("baseline", "candidate"):
                if (
                    side in row
                    and row[side]["status"] != "failed"
                    and by_id[case["positive_case"]].get(side, {}).get("status")
                    != "passed"
                ):
                    row[side].update(
                        status="blocked", code="S02_REPLAY_POSITIVE_CASE_MISSING"
                    )
    statuses = [
        result["status"]
        for row in rows
        for side, result in row.items()
        if side != "case"
    ]
    status = (
        "failed"
        if "failed" in statuses
        else "blocked"
        if "blocked" in statuses
        else "passed"
    )
    if baseline is None and status == "passed":
        status = "blocked"
    return {
        "schema_version": 1,
        "status": status,
        "contract_sha256": fingerprint(contract),
        "scope": "customer-migration" if baseline else "customer-target-only",
        "compared_cases": len(rows),
        "mismatches": sum(
            any(
                result["status"] == "failed"
                for side, result in row.items()
                if side != "case"
            )
            for row in rows
        ),
        "cases": rows,
    }
