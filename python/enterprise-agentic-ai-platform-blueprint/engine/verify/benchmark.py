"""Bounded, serial, single-use benchmark for an existing dedicated quote Runtime."""

from decimal import Decimal
import hmac
import json
import math
import os
from pathlib import Path
import re
import time
from uuid import uuid4

from engine.verify import benchmark_app as app, fundamentals as f, report
from engine.errors import Blocked, CREDENTIALS, digest, require
from engine.provision.scope_draft import write_private

STAGES = (("warmup", 5, 1), ("control", 10, 5), ("step", 30, 1))
LIMITS = {
    "max_requests": 45,
    "concurrency": 1,
    "model_calls": 0,
    "tool_calls": 0,
    "max_rps": 1,
}
TARGET = ("scenario", "region", "runtime_id", "runtime_version", "authorization_id")


def pins():
    return {
        "source_sha256": digest(Path(app.__file__).read_bytes()),
        "request_sha256": f.fingerprint(app.REQUEST),
    }


def money(value):
    require(
        isinstance(value, str)
        and re.fullmatch(r"(0|[1-9][0-9]{0,11})(\.[0-9]{1,8})?", value),
        "BASELINE_AMOUNT_INVALID",
    )
    return Decimal(value)


def validate(scope, scenario, directory, *, offline=False):
    from engine.provision.cloud import trusted_url

    fields = {
        "schema_version",
        "environment",
        "scenario",
        "purpose",
        "approved",
        "authorization_id",
        "approved_by",
        "limits",
        "expires_at",
        "run_dir",
        "expected_account_id",
        "region",
        "runtime_id",
        "runtime_version",
        "endpoint",
        "image_digest",
        "provider_sha256",
        "budget_cny",
        *pins(),
    }
    require(
        set(scope) - {"estimated_upper_cny"} == fields
        and type(scope["schema_version"]) is int
        and scope["schema_version"] == 1
        and scope.get("environment") == "non-production"
        and scope["approved_by"] != "UNKNOWN"
        and scope["authorization_id"] != "UNKNOWN"
        and isinstance(scope["limits"], dict)
        and all(type(n) is int for n in scope["limits"].values())
        and scope.get("scenario") == scenario
        and scope.get("purpose") == "dedicated-quote-v1"
        and scope.get("approved") is True
        and f.valid_id(scope["authorization_id"])
        and f.valid_id(scope["approved_by"])
        and scope["limits"] == LIMITS
        and type(scope["expires_at"]) is int
        and (offline or scope["expires_at"] > time.time())
        and Path(scope["run_dir"]).is_absolute()
        and str(directory) == scope["run_dir"],
        "BASELINE_AUTHORIZATION_INVALID",
    )
    require(
        f.valid_id(scope["expected_account_id"], r"[0-9]{5,20}")
        and f.valid_id(scope["region"], r"[a-z]{2}(?:-[a-z0-9]+)+")
        and f.valid_id(scope["runtime_id"], r"r-[a-zA-Z0-9-]+")
        and type(scope["runtime_version"]) is int
        and scope["runtime_version"] > 0
        and trusted_url(scope["endpoint"]) == scope["endpoint"]
        and f.valid_id(scope["image_digest"], r"sha256:[a-f0-9]{64}")
        and f.valid_id(scope["provider_sha256"], r"[a-f0-9]{64}")
        and all(scope[k] == v for k, v in pins().items()),
        "BASELINE_TARGET_INVALID",
    )
    if scope["budget_cny"] != "unlimited":
        require(
            0 < money(scope["estimated_upper_cny"]) <= money(scope["budget_cny"]),
            "BASELINE_BUDGET_INVALID",
        )
    report.assert_no_secrets(scope)


def check_target(cloud, scope, key):
    from engine.provision.cloud import request_id
    from engine.verify.data_plane import runtime_key, runtime_reference

    rid, version = scope["runtime_id"], scope["runtime_version"]
    runtime, read = runtime_reference(cloud, rid, scope["endpoint"])
    require(
        read
        and runtime["CurrentVersionNumber"] == version
        and hmac.compare_digest(runtime_key(runtime), key),
        "BASELINE_IDENTITY_OR_VERSION_CHANGED",
    )
    obj, _, headers = cloud.agent(
        "GetRuntimeVersion", {"RuntimeId": rid, "VersionNumber": version}
    )
    artifact = request_id(headers)
    require(
        artifact
        and obj.get("RuntimeId") == rid
        and obj.get("VersionNumber") == version
        and obj.get("ArtifactType") == "image"
        and re.fullmatch(
            r"[^\s@]+@" + re.escape(scope["image_digest"]), obj.get("ArtifactUrl") or ""
        ),
        "BASELINE_IMAGE_UNVERIFIED",
    )
    return {"runtime_read_id": read, "artifact_read_id": artifact}


def measure(
    scope, check, send, *, clock=time.monotonic, now=time.time, sleep=time.sleep
):
    rows, stages, ids = [], [], set()
    last = None
    code = None
    for name, count, interval in STAGES:
        start = clock()
        stage = {"name": name, "started_at": now()}
        stages.append(stage)
        try:
            for _ in range(count):
                if last is not None:
                    sleep(max(0, last + interval - clock()))
                require(now() < scope["expires_at"], "BASELINE_AUTHORIZATION_EXPIRED")
                reads = check()
                require(now() < scope["expires_at"], "BASELINE_AUTHORIZATION_EXPIRED")
                if clock() - start >= count * interval:
                    break
                last = clock()
                row = dict(
                    reads,
                    stage=name,
                    started_at=now(),
                    http=None,
                    request_id=None,
                    success=False,
                )
                rows.append(row)
                try:
                    status, req, raw = send()
                    row.update(http=status, request_id=req)
                    require(status == 200, "BASELINE_HTTP_STOP")
                    require(
                        f.valid_id(req) and req not in ids,
                        "BASELINE_REQUEST_ID_INVALID",
                    )
                    ids.add(req)
                    require(
                        report.strict_json(raw) == app.EXPECTED,
                        "BASELINE_QUOTE_MISMATCH",
                    )
                    row["success"] = True
                except (ValueError, TypeError):
                    raise Blocked("BASELINE_QUOTE_INVALID") from None
                finally:
                    row.update(
                        ended_at=now(), latency_ms=round((clock() - last) * 1000, 3)
                    )
            sleep(max(0, start + count * interval - clock()))
        except Blocked as exc:
            code = str(exc)
        stage.update(ended_at=now(), duration_s=clock() - start)
        if code:
            break
    return {
        "rows": rows,
        "stages": stages,
        "stop_code": code,
        "recovery": {
            "new_requests": 0,
            "client_inflight": 0,
            "observed_at": now(),
            "runtime_metrics": "UNKNOWN",
            "gateway_metrics": "UNKNOWN",
            "recovery_seconds": "UNKNOWN",
        },
    }


def check_measurements(data, scope):
    stages, rows = data["stages"], data["rows"]
    require(
        1 <= len(stages) <= len(STAGES) and len(rows) <= LIMITS["max_requests"],
        "BASELINE_MEASUREMENTS_INVALID",
    )
    offset, last, ids, previous = 0, None, set(), None
    for stage, (name, cap, interval) in zip(stages, STAGES):
        require(
            stage["name"] == name
            and stage["duration_s"] >= 0
            and abs(stage["ended_at"] - stage["started_at"] - stage["duration_s"])
            <= 0.1
            and (not previous or stage["started_at"] >= previous["ended_at"])
            and (
                data["stop_code"]
                and stage is stages[-1]
                or stage["duration_s"] >= cap * interval - 0.001
            ),
            "BASELINE_STAGE_INVALID",
        )
        previous = stage
        count = 0
        while offset < len(rows) and rows[offset]["stage"] == name:
            row = rows[offset]
            require(
                count < cap
                and stage["started_at"]
                <= row["started_at"]
                <= row["ended_at"]
                <= stage["ended_at"]
                and row["started_at"] < scope["expires_at"]
                and row["latency_ms"] >= 0
                and (
                    last is None
                    or (
                        last["ended_at"] <= row["started_at"]
                        and row["started_at"] - last["started_at"] >= interval - 0.001
                    )
                ),
                "BASELINE_MEASUREMENT_WINDOW_INVALID",
            )
            require(
                row["started_at"] - stage["started_at"] < cap * interval + 0.001
                and abs(
                    row["latency_ms"] / 1000 - (row["ended_at"] - row["started_at"])
                )
                <= 0.1,
                "BASELINE_TIMING_INVALID",
            )
            if row["success"] is True:
                req = row["request_id"]
                require(
                    row["http"] == 200
                    and f.valid_id(req)
                    and req not in ids
                    and f.valid_id(row["runtime_read_id"])
                    and f.valid_id(row["artifact_read_id"]),
                    "BASELINE_MEASUREMENT_PROOF_INVALID",
                )
                ids.add(req)
            else:
                require(
                    row["success"] is False
                    and data["stop_code"]
                    and offset == len(rows) - 1,
                    "BASELINE_STOP_INVALID",
                )
            count += 1
            offset += 1
            last = row
    require(offset == len(rows), "BASELINE_MEASUREMENT_STAGE_INVALID")


def summarize(data):
    stats = []
    for stage in data["stages"]:
        rows = [r for r in data["rows"] if r["stage"] == stage["name"]]
        n = len(rows)
        times = sorted(r["latency_ms"] for r in rows)
        ok = sum(r["success"] for r in rows)
        elapsed = stage["duration_s"]
        stats.append(
            dict(
                stage=stage["name"],
                sent=n,
                successes=ok,
                retries=0,
                errors=n - ok,
                rate_limited=sum(r["http"] == 429 for r in rows),
                success_rate=ok / n if n else None,
                actual_rps=n / elapsed if elapsed else None,
                successful_rps=ok / elapsed if elapsed else None,
                p50_ms=times[math.ceil(0.5 * n) - 1] if n else None,
                p95_ms=times[math.ceil(0.95 * n) - 1] if n else None,
            )
        )
    return stats


def billing(export, scope, rows):
    require(
        rows
        and type(export.get("schema_version")) is int
        and export.get("schema_version") == 1
        and type(export.get("runtime_version")) is int
        and all(
            type(export.get(k)) in (int, float) and math.isfinite(export[k])
            for k in ("window_start", "window_end")
        )
        and export.get("source") == "platform-billing-export"
        and export.get("account_id") == scope["expected_account_id"]
        and all(export.get(k) == scope[k] for k in TARGET)
        and export["window_start"]
        <= rows[0]["started_at"]
        <= rows[-1]["ended_at"]
        <= export["window_end"]
        and len(export["charges"]) == len(rows),
        "BASELINE_BILLING_SCOPE_MISMATCH",
    )
    pending = {r["request_id"] for r in rows}
    require(
        len(pending) == len(rows) and None not in pending,
        "BASELINE_BILLING_REQUESTS_INVALID",
    )
    total, meters, bills = Decimal(0), set(), set()
    for line in export["charges"]:
        meter, bill = line["metering_record_id"], line["billing_record_id"]
        require(
            meter != "UNKNOWN"
            and bill != "UNKNOWN"
            and f.valid_id(meter)
            and f.valid_id(bill)
            and meter not in meters
            and bill not in bills
            and line["billing_metering_record_id"] == meter
            and line["request_id"] in pending,
            "BASELINE_BILLING_LINK_INVALID",
        )
        pending.remove(line["request_id"])
        meters.add(meter)
        bills.add(bill)
        total += money(line["amount_cny"])
    successes = sum(r["success"] for r in rows)
    return {
        "actual_cny": str(total),
        "per_success_cny": str(total / successes) if successes else "UNKNOWN",
        "export_sha256": f.fingerprint(export),
        "over_budget": scope["budget_cny"] != "unlimited"
        and total > money(scope["budget_cny"]),
    }


def run(args, result):
    result.update(pins(), limits=LIMITS)
    from engine.provision.discovery import private_directory

    scope = f.private_json(args.baseline_authorization)
    directory = args.run_dir.expanduser() if args.run_dir else Path(scope["run_dir"])
    require(not directory.is_symlink(), "RUN_DIRECTORY_SYMLINK")
    validate(
        scope, result["scenario"], directory.resolve(), offline=args.mode == "report"
    )
    if args.mode == "preflight":
        return f.finish(
            result,
            "ready-offline",
            verify_requires=[*CREDENTIALS[:2], "AGENT_INVOKE_AUTH"],
        )
    directory = private_directory(directory)
    secrets = [os.getenv(k) for k in (*CREDENTIALS, "AGENT_INVOKE_AUTH")]
    if args.mode == "verify":
        from engine.verify.data_plane import exchange

        key = f.credential("AGENT_INVOKE_AUTH")
        cloud = f.approved_cloud(scope)
        with f.unused_receipt(directory, "baseline"):
            # Consume before any traffic, even if the client is killed during a request.
            f.save_receipt(directory, "baseline", scope, started_at=time.time())
            data = measure(
                scope,
                lambda: check_target(cloud, scope, key),
                lambda: exchange(
                    scope["endpoint"] + "/invoke", key=key, data=app.REQUEST, timeout=10
                ),
            )
            report.assert_no_secrets(data, secrets)
            f.save_receipt(
                directory,
                "measurements",
                scope,
                data=data,
                data_sha256=f.fingerprint(data),
            )
    f.receipt(directory, "baseline", scope)
    receipt = f.receipt(directory, "measurements", scope)
    data = receipt["data"]
    require(
        receipt["data_sha256"] == f.fingerprint(data), "BASELINE_MEASUREMENTS_CHANGED"
    )
    check_measurements(data, scope)
    stats = summarize(data)
    cost = (
        billing(f.private_json(args.billing_export), scope, data["rows"])
        if args.billing_export
        else {"actual_cny": "UNKNOWN", "per_success_cny": "UNKNOWN"}
    )
    code = data["stop_code"]
    if cost.get("over_budget"):
        code = "BASELINE_BUDGET_EXCEEDED"
    elif not code and (len(stats) != 3 or any(not s["sent"] for s in stats)):
        code = "BASELINE_STAGE_EMPTY"
    status = (
        "failed"
        if cost.get("over_budget") or any(not r["success"] for r in data["rows"])
        else (
            "blocked"
            if code or len(stats) != 3 or any(not s["sent"] for s in stats)
            else "passed"
        )
    )
    output = dict(
        result,
        status=status,
        kind="ExistingRuntimeBaseline",
        code=code,
        target={k: scope[k] for k in (*TARGET, "provider_sha256", "image_digest")},
        input_sha256=f.fingerprint(scope),
        stats=stats,
        cost=cost,
        measurements_sha256=f.fingerprint(data),
        recovery=data["recovery"],
        cold_start="UNKNOWN",
        capacity_limit="UNKNOWN",
        slo="UNKNOWN",
    )
    report.assert_no_secrets(output, secrets)
    path = directory / ("baseline-report-" + uuid4().hex + ".json")
    write_private(path, json.dumps(output, indent=2).encode())
    return f.finish(result, status, code, report=str(path), stats=stats, cost=cost)
