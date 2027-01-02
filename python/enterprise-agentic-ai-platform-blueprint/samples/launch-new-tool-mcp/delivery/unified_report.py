"""Map S03 ``deployment.json`` and its sibling receipts to ``delivery-report/v1``.

Read-only over files already in the run directory. Only facts the S03 outputs
actually record become evidence; anything else is ``blocked`` or ``unknown``
with the missing piece named. Never upgrades the scenario's own verdict.
"""

import json
from pathlib import Path

from engine.verify import acceptance, report as unified, report_adapters, runtime_trace
from engine.verify.delivery_attribution import reference_id

from run_evidence import cold_fact

ROOT = Path(__file__).resolve().parents[1]
FILENAME = "delivery-report.v1.json"
COLD_FILENAME = "delivery-report.cold.v1.json"
AFTER_DESTROY_FILENAME = "delivery-report.after-destroy.v1.json"
TOOL = "sample-order-tools_lookup_order"


def _read(path):
    try:
        if path.is_file() and not path.is_symlink():
            value = json.loads(path.read_text())
            return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        pass
    return {}


def _request(requests, case):
    rows = [r for r in requests or [] if isinstance(r, dict) and r.get("case") == case]
    return rows[-1] if rows else {}


def _runtime_inbound_reclaim_fact(destroy_receipt, observed_at):
    return report_adapters.runtime_inbound_reclaim_for_receipt(
        destroy_receipt,
        observed_at,
        "本次交付未执行销毁；KeyAuth Runtime 入站 API Key 回收读回见 destroy-receipt.json",
    )


def _facts(obj, directory, provisioned_by, *, mode="deploy", destroy_receipt=None):
    observed_at = obj.get("observed_at")
    if isinstance(destroy_receipt, dict):
        receipt = destroy_receipt
    elif mode == "destroy":
        receipt = _read(directory / "destroy-receipt.json")
    else:
        receipt = {}
    key_fact, key_na = report_adapters.consumer_key_revocation_for_receipt(
        receipt or None,
        observed_at,
        "本次交付未执行销毁；模型网关 Consumer API Key 吊销读回见 destroy-receipt.json",
    )
    requests = obj.get("requests")
    lookup = _request(requests, "model-order-lookup")
    result = lookup.get("result") if isinstance(lookup.get("result"), dict) else {}
    output = result.get("output") if isinstance(result.get("output"), dict) else {}
    call = {
        "request_id": lookup.get("request_id"),
        "trace_id": lookup.get("trace_id"),
        "trace_parent_id": lookup.get("trace_parent_id"),
        "observed_at": lookup.get("observed_at", observed_at),
    }
    trace = obj.get("trace") if isinstance(obj.get("trace"), dict) else {}
    proof = trace.get("proof")
    query_id = trace.get("request_id")
    trace_passed = (
        obj.get("trace_status") == "passed"
        and trace.get("matched") is True
        and reference_id(call["request_id"])
        and call["request_id"] not in ("UNKNOWN", query_id)
        and runtime_trace.valid_release_proof(
            proof,
            trace_id=call["trace_id"],
            runtime_id=(obj.get("outputs") or {}).get("agent_id"),
            query_id=query_id,
            trace_parent_id=call["trace_parent_id"],
            tools=(TOOL,),
        )
        and proof["span_query_request_id"] != call["request_id"]
    )
    denied = _request(requests, "missing-key")
    facts = {
        "agent.endpoint-reachable": {
            "observation": {"status": lookup.get("http")},
            "evidence": call,
        }
        if lookup
        else {"blocked_by": "deployment.json 没有 model-order-lookup 调用记录"},
        "telemetry.trace-queryable": {
            "observation": {"traceId": call["trace_id"], "found": True},
            "evidence": {
                "trace_id": call["trace_id"],
                "request_id": query_id,
                "observed_at": trace.get("observed_at"),
                "trace_proof": proof,
            },
        }
        if trace_passed
        else {
            "blocked_by": "缺少绑定本次模型与 MCP 工具调用的 Trace 证据",
            "code": trace.get("code") or "S03_TRACE_PROOF_REQUIRED",
        },
        "agent.sample-task": {
            "observation": {
                "status": lookup.get("http"),
                "output": "DEMO-1001/shipped",
            },
            "evidence": call,
        }
        if lookup.get("business_verified") is True and call["trace_id"]
        else {"blocked_by": "缺少带 trace_id 的本轮查单结果"},
        "mcp.order-tool-used": {
            "observation": {
                "status": lookup.get("http"),
                "output": {"called_tools": output.get("called_tools")},
            },
            "evidence": call,
        }
        if lookup
        else {"blocked_by": "deployment.json 没有工具调用记录"},
        "delivery.ready-within": cold_fact(directory, obj, mode),
        # gateway-denial requires audit_id; S03 has only the HTTP status and request ID.
        "access.denies-unauthorized": {
            "observation": {"status": denied.get("http")},
            "evidence": {
                "request_id": denied.get("request_id"),
                "observed_at": observed_at,
            },
            "note": "S03 只有入口拒绝的 HTTP 状态，没有审计记录 ID",
        }
        if denied
        else {"blocked_by": "deployment.json 没有未授权调用记录"},
        "terraform.destroy-keeps-referenced": (
            report_adapters._destroy_fact(
                receipt,
                observed_at,
                "本次交付未执行销毁；--mode destroy 的保留与残留结论见 destroy-receipt.json",
            )
            if receipt
            else {
                "blocked_by": "本次交付未执行销毁；--mode destroy 的保留与残留结论见 destroy-receipt.json"
            }
        ),
        "credential.model-gateway-key-revoked": key_fact,
        "credential.runtime-inbound-key-reclaimed": _runtime_inbound_reclaim_fact(
            receipt, observed_at
        ),
        "attribution.tags-present": {"blocked_by": "S03 未读回资源标签"},
    }
    review = _read(directory / "complete-review.json")
    if (
        provisioned_by == "terraform"
        and review.get("status") == "no_changes"
        and review.get("changes") == []
        and review.get("plan_sha256")
    ):
        facts["terraform.reapply-no-change"] = {
            "observation": {"changes": 0},
            "evidence": {
                "plan_summary": {"plan_sha256": review["plan_sha256"], "changes": 0},
                "observed_at": review.get("observed_at"),
            },
        }
    else:
        facts["terraform.reapply-no-change"] = {
            "blocked_by": "运行目录没有零变更计划记录（complete-review.json）"
        }
    return facts, key_na


def build(obj, directory, *, mode, destroy_receipt=None):
    """Return a validated ``delivery-report/v1`` for an S03 deploy/verify/destroy result."""
    directory = Path(directory)
    contract = acceptance.load_case_acceptance(ROOT / "case.yaml")
    provisioned_by = obj.get("provisionedBy") or (
        "external" if mode == "verify" else "terraform"
    )
    status = obj.get("status")
    extras, resources = [], []
    if status == "passed":
        facts, key_na = _facts(
            obj, directory, provisioned_by, mode=mode, destroy_receipt=destroy_receipt
        )
        results = report_adapters.apply_key_revocation_na(
            acceptance.evaluate_contract(contract, facts, provisioned_by),
            provisioned_by,
            key_na,
        )
        checks = obj.get("mcp_checks") or []
        extras.append(
            unified.make_assertion(
                "s03.mcp-gateway-allow-and-deny",
                "passed"
                if checks and all(r.get("status") == "pass" for r in checks)
                else "failed",
                origin="scenario",
                evidence={"observed_at": obj.get("observed_at")},
                observations={
                    "checks": len(checks),
                    "evidence_file": "mcp-business-checks.json",
                },
            )
        )
        ownership = "created" if provisioned_by == "terraform" else "unknown"
        for key, kind in (
            ("backend_id", "runtime"),
            ("service_id", "mcp-service"),
            ("toolset_id", "mcp-toolset"),
            ("agent_id", "runtime"),
        ):
            value = (obj.get("outputs") or {}).get(key)
            if isinstance(value, str) and value:
                resources.append({"id": value, "kind": kind, "ownership": ownership})
    else:
        code = obj.get("code") or "UNKNOWN"
        facts = {
            a.id: {"blocked_by": f"S03 在验收前阻断（{code}）", "code": code}
            for a in contract.assertions
        }
        receipt = (
            destroy_receipt
            if isinstance(destroy_receipt, dict)
            else (
                _read(directory / "destroy-receipt.json") if mode == "destroy" else {}
            )
        )
        key_na = None
        if receipt:
            obs_at = receipt.get("observed_at")
            facts["terraform.destroy-keeps-referenced"] = report_adapters._destroy_fact(
                receipt, obs_at, f"S03 在验收前阻断（{code}）"
            )
            key_fact, key_na = report_adapters.consumer_key_revocation_for_receipt(
                receipt, obs_at, f"S03 在验收前阻断（{code}）"
            )
            facts["credential.model-gateway-key-revoked"] = key_fact
            facts["credential.runtime-inbound-key-reclaimed"] = (
                _runtime_inbound_reclaim_fact(receipt, obs_at)
            )
        results = report_adapters.apply_key_revocation_na(
            acceptance.evaluate_contract(contract, facts, provisioned_by),
            provisioned_by,
            key_na,
        )
    profile = _read(directory / "profile.json")
    run_id = obj.get("delivery_run") or profile.get("run_name") or directory.name
    return unified.new_report(
        subject_id="S03",
        run_id=run_id,
        provisioned_by=provisioned_by,
        assertions=results + extras,
        provider_sha256=obj.get("provider_sha256"),
        contract=contract.label,
        stage_durations=obj.get("stage_durations") or (),
        resources=resources,
        cleanup={
            "responsibility": "customer",
            "retained": True,
            "command": "python3 samples/launch-new-tool-mcp/deploy.py --mode destroy",
        },
        known_limitations=["后端日志关联、主体隔离、审计 ID 与资源标签需独立验证"],
        source={
            "adapter": "samples/launch-new-tool-mcp/unified_report.py",
            "file": "deployment.json",
            "mode": mode,
            "status": status,
            "code": obj.get("code"),
        },
    )


def write(obj, directory, *, mode, known_secrets=()):
    directory = Path(directory).resolve()
    report = build(obj, directory, mode=mode)
    if obj.get("status") == "passed" and "evidence" in cold_fact(directory, obj, mode):
        if not (directory / COLD_FILENAME).exists():
            from run_evidence import save_once

            save_once(directory / COLD_FILENAME, report, known_secrets)
    return unified.write_report(directory / FILENAME, report, known_secrets)


def write_after_destroy(directory, destroy_receipt=None, *, known_secrets=()):
    """Write ``delivery-report.after-destroy.v1.json`` without overwriting ``delivery-report.v1.json``."""
    directory = Path(directory)
    deployment = _read(directory / "deployment.json")
    if not deployment:
        return None
    receipt = (
        destroy_receipt
        if isinstance(destroy_receipt, dict)
        else _read(directory / "destroy-receipt.json")
    )
    if not receipt:
        return None
    return unified.write_report(
        directory / AFTER_DESTROY_FILENAME,
        build(deployment, directory, mode="destroy", destroy_receipt=receipt),
        known_secrets,
    )
