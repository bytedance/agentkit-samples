"""Independent, read-only S01/S02 checks. No deployment, state or Terraform dependencies."""

import argparse
import os
from pathlib import Path
import sys
import time
from uuid import uuid4

from engine.verify import (
    acceptance,
    fundamentals as f,
    report,
    security_probe as security,
)
from engine.errors import Blocked, CREDENTIALS, require
from engine.provision.scope_draft import DraftBlocked, write_private

INVOCATION_RECEIPT = "environment-invocation"
TRACE_EVIDENCE = "apmplus-structured-spans-v1"


def description(path, scenario, *, draft=False):
    doc = acceptance.load_yaml(f.private_bytes(path))
    require(
        isinstance(doc, dict)
        and set(doc) == {"apiVersion", "kind", "metadata", "spec"}
        and isinstance(doc["metadata"], dict)
        and set(doc["metadata"]) == {"name"}
        and isinstance(doc["spec"], dict),
        "ENVIRONMENT_HEADER_INVALID",
    )
    require(
        isinstance(doc, dict)
        and doc.get("kind") == "Environment"
        and doc.get("apiVersion") == "agentinfra.example/v1alpha1"
        and f.valid_id(doc["metadata"]["name"]),
        "ENVIRONMENT_HEADER_INVALID",
    )
    spec = doc["spec"]
    fields = {
        "scenario",
        "environment",
        "cell",
        "expected_account_id",
        "region",
        "model_route",
        "endpoint",
        "runtime",
        "telemetry",
        "provisionedBy",
        "authentication_probe_protocol",
    }
    terraform = spec.get("terraform", {})
    require(
        set(spec) - {"terraform"} == fields
        and isinstance(terraform, dict)
        and set(terraform) <= {"stateRef", "blueprintVersion", "providerVersion"}
        and all(
            value is None or isinstance(value, str) for value in terraform.values()
        ),
        "ENVIRONMENT_FIELDS_INVALID",
    )
    require(
        (
            spec["provisionedBy"] in ("manual", "terraform")
            or draft
            and spec["provisionedBy"] == "UNKNOWN"
        )
        and spec["environment"] == "validation"
        and spec["cell"] == "shared"
        and spec["scenario"] == scenario
        and f.valid_id(spec["expected_account_id"], r"[0-9]{5,20}")
        and f.valid_id(spec["region"], r"[a-z]{2}(?:-[a-z0-9]+)+"),
        "ENVIRONMENT_SCOPE_INVALID",
    )
    require(
        spec["endpoint"]
        == {"urlRef": "env:AGENT_ENDPOINT_URL", "authRef": "env:AGENT_INVOKE_AUTH"}
        and spec["runtime"] == {"idRef": "env:AGENT_RUNTIME_ID"}
        and spec["telemetry"] == {"queryRef": "env:TRACE_QUERY_REF"}
        and (
            spec["authentication_probe_protocol"] == security.PROTOCOL
            or draft
            and spec["authentication_probe_protocol"] == "UNKNOWN"
        ),
        "ENVIRONMENT_REFERENCE_INVALID",
    )
    route = spec["model_route"]
    from engine.provision.cloud import trusted_url

    require(
        set(route)
        == {"gateway_id", "provider_id", "model_id", "model_name", "api_base_url"}
        and all(
            f.valid_id(route[k]) and route[k] != "UNKNOWN"
            for k in route
            if k != "api_base_url"
        )
        and trusted_url(route["api_base_url"]),
        "ENVIRONMENT_MODEL_ROUTE_INVALID",
    )
    report.assert_no_secrets(doc)
    return doc


def _trace_matches(trace, summary, spec, runtime_prefix):
    spans = trace.get("SpanList")
    if not isinstance(spans, list) or summary["SpanNums"] != len(spans):
        return False
    by_id = {
        s["SpanId"]: s
        for s in spans
        if isinstance(s, dict) and f.valid_id(s.get("SpanId"))
    }
    if len(by_id) != len(spans):
        return False

    def runtime_span(span):
        service = span.get("ServiceName")
        return isinstance(service, str) and service.startswith(runtime_prefix)

    def from_runtime_root(span):
        seen = {span["SpanId"]}
        while parent := span.get("ParentSpanId"):
            if not isinstance(parent, str) or parent in seen or parent not in by_id:
                return False
            seen.add(parent)
            span = by_id[parent]
        return runtime_span(span)

    model = spec["model_route"]["model_name"]
    model_seen = tool_seen = False
    for span in spans:
        kind = str(span.get("GenAISpanKind", "")).casefold()
        if (
            kind not in ("llm", "chat", "tool")
            or type(span.get("Status")) is not int
            or span["Status"] != 0
            or span.get("ErrorInfoList")
            or not runtime_span(span)
            or not from_runtime_root(span)
        ):
            continue
        operation = span.get("OperationName")
        if kind == "tool":
            tool_seen |= operation == "lookup_order"
        else:
            # Accept exact model identifiers from semantic attributes or the model-specific operation.
            tags = [span.get("Tags")]
            events = span.get("EventList")
            if isinstance(events, list):
                tags.extend(
                    e.get("Tags")
                    for e in events
                    if isinstance(e, dict) and e.get("TraceId") == trace["TraceId"]
                )
            names = [
                tag[key]
                for tag in tags
                if isinstance(tag, dict)
                for key in ("gen_ai.request.model", "gen_ai.response.model")
                if key in tag
            ]
            model_seen |= (
                model in names if names else operation in (model, "chat " + model)
            )
    return model_seen and (spec["scenario"] == "s01" or tool_seen)


def lookup_trace(cloud, trace, started, runtime_id, spec):
    from engine.provision.cloud import request_id

    runtime_prefix = runtime_id + "."
    last = {}
    for attempt in range(8):
        try:
            # The SDK's typed event Tags model drops attributes it does not declare.
            out, _, headers = cloud.api.call_api(
                "/GetTraceDetail/2026-01-01/apmplus_server/post/application_json/",
                "POST",
                {},
                [],
                {"Accept": "application/json", "Content-Type": "application/json"},
                body={"TraceId": trace, "SuggestTime": int(started)},
                response_type="object",
                auth_settings=["volcengineSign"],
                _return_http_data_only=False,
                _request_timeout=(5, 20),
            )
        except Exception:
            out = {}
        detail, summary = (
            (out.get("Trace"), out.get("Summary"))
            if isinstance(out, dict)
            else (None, None)
        )
        if (
            isinstance(detail, dict)
            and isinstance(summary, dict)
            and type(summary.get("SpanNums")) is int
            and summary["SpanNums"] > 0
        ):
            service = detail.get("ServiceName")
            bound = (
                detail.get("TraceId") == trace
                and isinstance(service, str)
                and service.startswith(runtime_prefix)
                and not summary.get("ErrorSpanIds")
            )
            matched = bound and _trace_matches(detail, summary, spec, runtime_prefix)
            last = {
                "matched": matched,
                "request_id": request_id(headers),
                "observed_at": time.time(),
                "source": TRACE_EVIDENCE,
            }
            # Model and tool spans can arrive later than the root span.
            if matched or not bound:
                return last
        if attempt < 7:
            time.sleep(3)
    return last


def business(scenario, endpoint, key, trace):
    from engine.verify import data_plane as plane

    if scenario == "s01":
        http, req, raw = plane.runtime_http(
            endpoint, "/invoke", key, plane.S01_SMOKE_PROMPT, trace, use_proxy=False
        )
    else:
        http, req, raw = plane.exchange(
            endpoint + "/invoke",
            key=key,
            data={"input": "订单 A1001 到哪了"},
            headers={
                "traceparent": f"00-{trace}-{uuid4().hex[:16]}-01",
                "user_id": "s02-validation",
                "session_id": "s02-" + uuid4().hex,
            },
        )
    matched = False
    if http == 200:
        try:
            if scenario == "s01":
                matched = plane.runtime_reply(raw, plane.S01_SMOKE_MARKER) > 0
            else:
                reply = report.strict_json(raw)
                model = reply["model"]
                matched = (
                    reply["output"] == "Order A1001 is shipped, arriving in 2 days."
                    and reply["tool_calls"]
                    == [
                        {
                            "name": "lookup_order",
                            "args": {"order_id": "A1001"},
                            "result": {"status": "shipped", "eta": "2 days"},
                        }
                    ]
                    and model["validated"] is True
                    and type(model["total_tokens"]) is int
                    and model["total_tokens"] > 0
                )
        except (Blocked, ValueError, KeyError, TypeError, AttributeError):
            pass
    return {
        "status": http,
        "matched": matched,
        "request_id": req,
        "observed_at": time.time(),
        "trace_id": trace,
    }


def observe(spec, directory, secrets):
    from engine.verify import data_plane as plane
    from engine.provision.cloud import trusted_url

    scenario = spec["scenario"]
    rid = os.getenv("AGENT_RUNTIME_ID")
    endpoint = trusted_url(os.getenv("AGENT_ENDPOINT_URL", ""))
    require(
        f.valid_id(rid, r"r-[a-zA-Z0-9-]+")
        and os.getenv("TRACE_QUERY_REF") == "apmplus",
        "ENVIRONMENT_RUNTIME_OR_TRACE_INVALID",
    )
    key = f.credential("AGENT_INVOKE_AUTH")
    cloud = f.approved_cloud(spec)
    runtime, read_id = plane.runtime_reference(cloud, rid, endpoint)
    version = runtime["CurrentVersionNumber"]
    route_id = cloud.model_route(spec["model_route"])
    require(read_id and route_id, "ENVIRONMENT_READBACK_INCOMPLETE")
    target = security.target(scenario, rid, endpoint, version=version)
    record = dict(
        runtime_id=rid,
        runtime_version=version,
        endpoint_sha256=target["endpoint_sha256"],
        runtime_read_id=read_id,
        model_read_id=route_id,
    )
    try:
        denial = security.check(
            lambda: plane.exchange(
                endpoint + "/invoke",
                data=security.BODY,
                headers=security.HEADERS,
                read_error_body=True,
                return_headers=True,
            ),
            directory,
            target,
            secrets=secrets,
        )
        record["anonymous"] = dict(
            status=denial["http"],
            request_id=denial["request_id"],
            observed_at=time.time(),
        )
        # Three verified 401s permit the approved positive check. A missing
        # correlation ID still blocks the denial assertion and audit import.
        trace, started = uuid4().hex, time.time()
        f.save_receipt(
            directory,
            INVOCATION_RECEIPT,
            spec,
            trace_id=trace,
            started_at=started,
            runtime_id=rid,
            runtime_version=version,
            endpoint_sha256=target["endpoint_sha256"],
        )
        call = business(scenario, endpoint, key, trace)
        record["call"] = call
        require(
            call["request_id"]
            and call["request_id"] not in ("UNKNOWN", denial["request_id"]),
            "ENVIRONMENT_CALL_ID_REQUIRED",
        )
        if call["status"] == 200:
            record["trace"] = lookup_trace(cloud, trace, started, rid, spec)
        after, after_id = plane.runtime_reference(cloud, rid, endpoint)
        require(
            after["CurrentVersionNumber"] == version and after_id,
            "ENVIRONMENT_RUNTIME_CHANGED",
        )
        record["runtime_after_id"] = after_id
    except Blocked as exc:
        record["blocked"] = str(exc)
    return record


def audit_id(export, record, spec):
    denial = record["anonymous"]
    require(
        f.valid_id(denial["request_id"]) and denial["request_id"] != "UNKNOWN",
        "ENVIRONMENT_DENIAL_ID_REQUIRED",
    )
    require(
        type(export.get("schema_version")) is int
        and type(export.get("runtime_version")) is int
        and export.get("audit_id") not in ("UNKNOWN", denial["request_id"])
        and export.get("source") == "platform-audit-export"
        and export.get("schema_version") == 1
        and export.get("account_id") == spec["expected_account_id"]
        and export.get("region") == spec["region"]
        and export.get("runtime_id") == record["runtime_id"]
        and export.get("runtime_version") == record["runtime_version"]
        and export.get("action") == "invoke"
        and export.get("subject") == "anonymous"
        and export.get("decision") == "deny"
        and export.get("http") == denial["status"] == 401
        and export.get("request_id") == denial["request_id"]
        and f.valid_id(export.get("audit_id"))
        and type(export.get("observed_at")) in (int, float)
        and abs(export["observed_at"] - denial["observed_at"]) <= 60,
        "ENVIRONMENT_AUDIT_MISMATCH",
    )
    return export["audit_id"]


def assemble(doc, record, audit=None):
    spec = doc["spec"]
    scenario, provenance = spec["scenario"], spec["provisionedBy"]
    kind = "new" if scenario == "s01" else "existing"
    base = acceptance.load_contract(
        f.ROOT / "blueprints" / "launch" / kind / "acceptance.yaml"
    )
    names = (
        "agent.endpoint-reachable",
        "telemetry.trace-queryable",
        "access.denies-unauthorized",
    )
    contract = acceptance.AcceptanceContract(
        "independent-" + scenario, "1", tuple(base.assertion(k) for k in names)
    )
    facts = {}
    rid, call, trace = record["runtime_id"], record.get("call"), record.get("trace")
    if record.get("blocked"):
        facts = {
            k: f.blocked(record["blocked"], "同轮调用或版本复核未完成") for k in names
        }
    else:
        require(
            record["runtime_after_id"]
            and record["runtime_read_id"]
            and record["model_read_id"]
            and call["request_id"]
            and call["request_id"] != record["anonymous"]["request_id"]
            and f.valid_id(call["trace_id"], r"[0-9a-f]{32}"),
            "ENVIRONMENT_RECEIPT_INCOMPLETE",
        )
        evidence = {k: call[k] for k in ("observed_at", "trace_id", "request_id")}
        facts[names[0]] = {
            "observation": {"status": call["status"]},
            "evidence": evidence,
        }
        if trace and trace.get("source") == TRACE_EVIDENCE and trace.get("request_id"):
            facts[names[1]] = {
                "observation": {"found": trace["matched"], "traceId": call["trace_id"]},
                "evidence": dict(
                    evidence,
                    request_id=trace["request_id"],
                    observed_at=trace["observed_at"],
                ),
            }
        anonymous = record["anonymous"]
        linked = audit_id(audit, record, spec) if audit is not None else None
        if anonymous["status"] == 401 and (
            not f.valid_id(anonymous["request_id"])
            or anonymous["request_id"] == "UNKNOWN"
        ):
            facts[names[2]] = f.blocked(
                "ENVIRONMENT_DENIAL_ID_REQUIRED",
                "匿名探针返回 401，缺少关联平台审计的请求号",
            )
        else:
            facts[names[2]] = {
                "observation": {"status": anonymous["status"]},
                "evidence": {
                    "request_id": anonymous["request_id"],
                    "observed_at": anonymous["observed_at"],
                    "audit_id": linked,
                },
            }
    rows = acceptance.evaluate_contract(contract, facts, provenance)
    if record.get("blocked"):
        rows.append(
            report.make_assertion(
                "environment.business",
                "blocked",
                origin="scenario",
                code=record["blocked"],
                blocked_by="同轮业务验收未完成",
            )
        )
    else:
        rows.append(
            report.make_assertion(
                "environment.business",
                "passed"
                if call["matched"] is True and call["status"] == 200
                else "failed",
                origin="scenario",
                required_evidence=("trace_id", "request_id", "observed_at"),
                evidence=evidence,
            )
        )
    rows.append(
        report.make_assertion(
            "environment.receipts-clean",
            "passed",
            evidence_id="E10",
            origin="scenario",
            evidence={"resource_ids": [rid], "observed_at": time.time()},
            required_evidence=("resource_ids", "observed_at"),
        )
    )
    source = {
        k: record[k]
        for k in (
            "runtime_id",
            "runtime_version",
            "endpoint_sha256",
            "runtime_read_id",
            "model_read_id",
        )
    }
    source.update(
        adapter="independent-environment",
        environment_sha256=f.fingerprint(doc),
        receipt_sha256=f.fingerprint(record),
        e10_scope="independent-receipt-and-report",
    )
    return report.new_report(
        subject_id=scenario.upper(),
        run_id=uuid4().hex,
        provisioned_by=provenance,
        environment="validation",
        contract=contract.label,
        assertions=rows,
        source=source,
        resources=[
            {"kind": "runtime", "id": rid, "ownership": "referenced"},
            {
                "kind": "model-provider",
                "id": spec["model_route"]["provider_id"],
                "ownership": "referenced",
            },
        ],
        cleanup={"responsibility": "owner", "retained": True},
        known_limitations=[
            "只验已有入口，未验证迁移等价、交付耗时、Terraform 生命周期或完整链路。"
        ],
    )


def readback(spec, result):
    """Check existing references without sending probes, retrieving an invoke key or querying a Trace."""
    from engine.verify.data_plane import runtime_reference

    checks = {"account": "blocked", "model_route": "blocked", "runtime": "blocked"}
    result.update(checks=checks, business_calls=0)
    missing = [
        k
        for k in ("provisionedBy", "authentication_probe_protocol")
        if spec[k] == "UNKNOWN"
    ]
    missing += [
        k
        for k in (
            "AGENT_RUNTIME_ID",
            "AGENT_ENDPOINT_URL",
            "AGENT_INVOKE_AUTH",
            "TRACE_QUERY_REF",
        )
        if not os.getenv(k)
    ]
    result["missing"] = missing
    cloud = f.approved_cloud(spec)
    checks["account"] = "passed"
    require(
        cloud.model_route(spec["model_route"]), "ENVIRONMENT_MODEL_READBACK_INCOMPLETE"
    )
    checks["model_route"] = "passed"
    rid, url = os.getenv("AGENT_RUNTIME_ID"), os.getenv("AGENT_ENDPOINT_URL")
    if rid and url:
        require(
            f.valid_id(rid, r"r-[a-zA-Z0-9-]+"), "ENVIRONMENT_RUNTIME_OR_TRACE_INVALID"
        )
        runtime, req = runtime_reference(cloud, rid, url)
        require(req, "ENVIRONMENT_READBACK_INCOMPLETE")
        checks["runtime"] = "passed"
        result["runtime_version"] = runtime["CurrentVersionNumber"]
    if missing:
        return f.finish(result, "blocked", "ENVIRONMENT_VERIFY_INPUTS_REQUIRED")
    require(
        os.getenv("TRACE_QUERY_REF") == "apmplus",
        "ENVIRONMENT_RUNTIME_OR_TRACE_INVALID",
    )
    f.credential("AGENT_INVOKE_AUTH")
    return f.finish(result, "passed")


def independent(args, result):
    doc = description(args.environment_file, result["scenario"], draft=args.readback)
    if args.readback:
        return readback(doc["spec"], result)
    if args.mode == "preflight":
        return f.finish(
            result,
            "ready-offline",
            environment_sha256=f.fingerprint(doc),
            verify_requires=[
                *CREDENTIALS[:2],
                "AGENT_RUNTIME_ID",
                "AGENT_ENDPOINT_URL",
                "AGENT_INVOKE_AUTH",
                "TRACE_QUERY_REF=apmplus",
            ],
        )
    from engine.provision.discovery import private_directory

    directory = private_directory(args.run_dir.expanduser())
    secrets = [os.getenv(k) for k in (*CREDENTIALS, "AGENT_INVOKE_AUTH")]
    if args.mode == "verify":
        with f.unused_receipt(directory, "environment"):
            marker = directory / (INVOCATION_RECEIPT + ".json")
            require(
                not marker.exists() and not marker.is_symlink(),
                "ENVIRONMENT_INVOCATION_ALREADY_ATTEMPTED",
            )
            record = observe(doc["spec"], directory, secrets)
            report.assert_no_secrets(record, secrets)
            f.save_receipt(
                directory,
                "environment",
                doc,
                record=record,
                record_sha256=f.fingerprint(record),
            )
    receipt = f.receipt(directory, "environment", doc)
    record = receipt["record"]
    require(
        receipt["record_sha256"] == f.fingerprint(record), "ENVIRONMENT_RECEIPT_CHANGED"
    )
    report.assert_no_secrets(record, secrets)
    delivery = assemble(
        doc, record, f.private_json(args.evidence) if args.evidence else None
    )
    path = directory / ("report-" + delivery["run_id"] + ".json")
    report.write_report(path, delivery, secrets)
    summary = {a["assertion_id"]: a["status"] for a in delivery["assertions"]}
    lines = [
        "# " + result["scenario"].upper() + " 已有环境独立验收",
        "",
        delivery["known_limitations"][0],
        "",
        "| 断言 | 结果 |",
        "|---|---|",
        *(f"| {key} | {value} |" for key, value in summary.items()),
    ]
    write_private(path.with_suffix(".md"), ("\n".join(lines) + "\n").encode())
    code = record.get("blocked")
    if delivery["status"] == "blocked" and not code:
        code = next(
            (a.get("code") for a in delivery["assertions"] if a["status"] == "blocked"),
            None,
        )
    return f.finish(
        result, delivery["status"], code, report=str(path), assertions=summary
    )


def main(scenario, options):
    parser = argparse.ArgumentParser(allow_abbrev=False)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--environment-file", type=Path)
    group.add_argument("--baseline-authorization", type=Path)
    parser.add_argument(
        "--mode", choices=("preflight", "verify", "report"), default="preflight"
    )
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument(
        "--readback",
        action="store_true",
        help="preflight only, read STS and existing references",
    )
    parser.add_argument("--evidence", type=Path)
    parser.add_argument("--billing-export", type=Path)
    args = parser.parse_args(options)
    result = {"schema_version": 1, "scenario": scenario}
    fields = (
        "账号、地域、专用 Runtime ID/版本/入口、镜像/源码/Provider/请求摘要、费用、授权人、有效期与运行目录"
        if args.baseline_authorization
        else "账号、地域、Shared Runtime 与入口引用、模型路由、认证探针、Trace 引用"
    )
    print(
        f"仅限已授权非生产引用。必填 {fields}。配置 0600，运行目录 0700。"
        "verify 还需 STS 身份和入口凭据，缺项阻断。格式见本场景用户指南。",
        file=sys.stderr,
    )
    try:
        require(
            not args.readback or args.environment_file and args.mode == "preflight",
            "ENVIRONMENT_READBACK_MODE_INVALID",
        )
        require(
            args.mode == "preflight" or args.run_dir, "PRIVATE_RUN_DIRECTORY_REQUIRED"
        )
        require(
            not args.evidence or args.environment_file and args.mode == "report",
            "ENVIRONMENT_AUDIT_MODE_INVALID",
        )
        require(
            not args.billing_export
            or args.baseline_authorization
            and args.mode == "report",
            "BILLING_MODE_INVALID",
        )
        if args.baseline_authorization:
            from engine.verify import benchmark

            return benchmark.run(args, result)
        return independent(args, result)
    except Blocked as exc:
        return f.finish(result, "blocked", str(exc))
    except (DraftBlocked, acceptance.ContractError, report.ReportError) as exc:
        return f.finish(result, "blocked", exc.code)
    except ImportError:
        return f.finish(result, "blocked", "INDEPENDENT_DEPENDENCIES_UNAVAILABLE")
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
        OverflowError,
        RecursionError,
    ):
        return f.finish(result, "blocked", "INDEPENDENT_INPUT_OR_RECEIPT_INVALID")
