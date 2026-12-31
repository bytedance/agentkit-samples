"""Read-only adapters from existing scenario outputs to ``delivery-report/v1``.

Each adapter is a pure function over an already-parsed JSON object. It never
reads the run directory, Terraform State or the cloud; it only re-states what
the scenario output already proves, then runs the reviewed verifiers from
``acceptance`` over the extracted facts. S02 also checks the reviewed product
decision registry, which is shipped alongside the acceptance contracts.

Mapping rules:

* An E-evidence with no corresponding field in the source output becomes
  ``blocked`` (the scenario did not produce it) or ``unknown`` (the scenario
  deliberately skipped it), never ``passed``.
* An adapter never upgrades a source result: if the scenario recorded
  ``failed``/``blocked``/``not-verified`` for a check, the unified result is
  at most that, even when the extracted facts alone would pass.
* Fields whose meaning is uncertain are not mapped.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

try:
    from . import acceptance as _acceptance
    from . import report as _report
except ImportError:  # pragma: no cover - flat import from engine/
    import acceptance as _acceptance  # type: ignore[no-redef]
    import report as _report  # type: ignore[no-redef]

ROOT = Path(__file__).resolve().parents[2]
CONTRACTS = {
    "launch-new": ROOT / "blueprints/launch/new/acceptance.yaml",
    "launch-existing": ROOT / "blueprints/launch/existing/acceptance.yaml",
}
UNKNOWN = _report.UNKNOWN


class AdapterError(ValueError):
    def __init__(self, code, detail=""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def _require(condition, code, detail=""):
    if not condition:
        raise AdapterError(code, detail)


def _contract(contract, name):
    return (
        contract if contract is not None else _acceptance.load_contract(CONTRACTS[name])
    )


def _blocked(reason, code=None):
    return {"blocked_by": reason, **({"code": code} if code else {})}


def _unknown(reason, code=None):
    return {"unknown": reason, **({"code": code} if code else {})}


_RANK = {"passed": 0, "not_applicable": 0, "unknown": 1, "blocked": 2, "failed": 3}


def _cap(result, source_status, source_code=None):
    """Never report better than the scenario's own verdict for the same check."""
    mapped = {"passed": "passed", "failed": "failed", "blocked": "blocked"}.get(
        source_status, "unknown"
    )
    if result["status"] == "not_applicable" or _RANK[result["status"]] >= _RANK[mapped]:
        return result
    capped = dict(result, status=mapped)
    reason = f"原输出对该项的判定为 {source_status!r}" + (
        f"（{source_code}）" if source_code else ""
    )
    if mapped == "blocked":
        capped["blocked_by"] = reason
        capped["code"] = source_code or result.get("code")
    else:
        capped["note"] = "；".join(n for n in (result.get("note"), reason) if n)
        capped["code"] = source_code or result.get("code")
    return capped


def _scenario_item(assertion_id, entry, evidence_id=None):
    """Scenario-specific check without a contract counterpart.

    ``evidence_id`` is set only for a check that belongs to a planned platform-evidence number
    (REPO_PLAN.md 6.2); planned evidence is never graded ``passed``.
    """
    status = entry.get("status") if isinstance(entry, dict) else None
    mapped = status if status in ("passed", "failed", "blocked") else "unknown"
    planned = evidence_id in _report.PLANNED_EVIDENCE and mapped == "passed"
    if planned:
        mapped = "blocked"
    observations = {
        k: v
        for k, v in (entry or {}).items()
        if k not in ("status", "request_id", "cases")
        and isinstance(v, (str, int, float, bool))
    }
    evidence = {}
    if isinstance(entry, dict) and isinstance(entry.get("request_id"), str):
        evidence["request_id"] = entry["request_id"]
    return _report.make_assertion(
        assertion_id,
        mapped,
        origin="scenario",
        evidence_id=evidence_id,
        evidence=evidence,
        observations=observations,
        code=entry.get("code") if isinstance(entry, dict) else None,
        blocked_by=(
            f"{evidence_id} 仍为 planned，不判定通过"
            if planned
            else "原输出记录为 blocked"
            + (f"（{entry.get('code')}）" if entry.get("code") else "")
        )
        if mapped == "blocked"
        else None,
        note=None
        if status in ("passed", "failed", "blocked")
        else f"原输出状态 {status!r}，不折算为通过",
    )


_DESTROY_PLANNED = (
    "awaiting-destroy-confirmation",
    "destroyed",
    "destroyed-unverified",
    "no-changes",
)
_KEY_ADDRESS_PREFIX = "volcenginecc_agentkit_gateway_consumer_api_key."
_RUNTIME_ADDRESS_PREFIX = "volcenginecc_agentkit_runtime."
_KEY_REVOKED_ID = "credential.model-gateway-key-revoked"
_INBOUND_RECLAIMED_ID = "credential.runtime-inbound-key-reclaimed"
_KEY_REFERENCED_NOTE = "本次销毁未包含自建模型网关 Consumer API Key；引用 Consumer（reference.consumer）已只读保留并读回在位，不由本蓝图吊销"
_KEY_REVOKED_SPEC = _acceptance.Assertion(
    _KEY_REVOKED_ID,
    "model-gateway-key-revoked",
    "scenario",
    "terraform",
    {"operator": "equals", "path": "$.revoked", "value": True},
    ("resource_ids", "request_id", "observed_at"),
)
_INBOUND_RECLAIMED_SPEC = _acceptance.Assertion(
    _INBOUND_RECLAIMED_ID,
    "identity-inbound-key-reclaimed",
    "scenario",
    "terraform",
    {"operator": "equals", "path": "$.reclaimed", "value": True},
    ("resource_ids", "request_id", "observed_at"),
)


def _single_key_fact(ev, fallback_observed_at):
    key_id = ev.get("consumer_api_key_id") or ev.get("resource_id")
    observation = {
        "consumer_api_key_id": key_id,
        "delete_confirmed": True,
        "readback_operation": ev.get("readback_operation") or ev.get("operation"),
        "readback_http": ev.get("readback_http")
        if "readback_http" in ev
        else ev.get("http"),
        "readback_code": ev.get("readback_code")
        or ev.get("code")
        or ev.get("api_code"),
    }
    if "elapsed_seconds" in ev and ev["elapsed_seconds"] is not None:
        observation["elapsed_seconds"] = ev["elapsed_seconds"]
    evidence = {
        "resource_ids": [key_id] if isinstance(key_id, str) and key_id else None,
        "request_id": ev.get("request_id"),
        "observed_at": ev.get("observed_at") or fallback_observed_at,
    }
    if isinstance(ev.get("audit_id"), str) and ev["audit_id"]:
        evidence["audit_id"] = ev["audit_id"]
    return {
        "observation": observation,
        "evidence": {k: v for k, v in evidence.items() if v is not None},
    }


def _consumer_key_revocation_fact(
    receipt, observed_at, default_reason, *, runtime_id=None
):
    """Map a destroy receipt's Consumer API Key delete + 404 readback to a verifier fact.

    Returns ``(fact, na_observations)``. ``na_observations`` is a non-empty proof dict only
    when a completed destroy receipt deleted/retained no owned Consumer API Key AND proved
    ``reference.consumer`` remained retained and present on readback.
    """
    if not isinstance(receipt, dict):
        return _blocked(default_reason), None
    if runtime_id and receipt.get("runtime_id") not in (None, runtime_id):
        return _blocked(
            "销毁回执来自另一个 Runtime", "DESTROY_RECEIPT_OTHER_RUNTIME"
        ), None
    status = receipt.get("status")
    stages = [s for s in receipt.get("stages") or [] if isinstance(s, dict)]
    deleted_keys = sorted(
        {
            a
            for a in (receipt.get("deleted") or ())
            if isinstance(a, str) and a.startswith(_KEY_ADDRESS_PREFIX)
        }
    )
    planned_keys = sorted(
        {
            a
            for s in stages
            for a in (s.get("delete") or ())
            if isinstance(a, str) and a.startswith(_KEY_ADDRESS_PREFIX)
        }
    )
    retained = [r for r in receipt.get("retained") or () if isinstance(r, dict)]
    retained_owned_keys = sorted(
        {
            r["address"]
            for r in retained
            if isinstance(r.get("address"), str)
            and r["address"].startswith(_KEY_ADDRESS_PREFIX)
            and r.get("reason") != "referenced"
        }
    )
    readback = (
        receipt.get("readback") if isinstance(receipt.get("readback"), dict) else {}
    )
    ev_map = (
        readback.get("evidence") if isinstance(readback.get("evidence"), dict) else {}
    )
    key_evidence = {
        a: ev
        for a, ev in ev_map.items()
        if isinstance(a, str)
        and a.startswith(_KEY_ADDRESS_PREFIX)
        and isinstance(ev, dict)
    }
    fallback_at = receipt.get("observed_at") or observed_at

    if status == "awaiting-destroy-confirmation":
        return _blocked(
            "销毁计划尚未执行，尚未确认模型网关 Consumer API Key 删除与独立 404 读回",
            receipt.get("code"),
        ), None
    if status not in _DESTROY_PLANNED:
        still_present = next(
            (
                ev
                for ev in key_evidence.values()
                if ev.get("readback_http", ev.get("http")) == 200
            ),
            None,
        )
        if still_present is not None:
            return _single_key_fact(still_present, fallback_at), None
        return _blocked(f"销毁回执状态为 {status!r}", receipt.get("code")), None
    if status == "no-changes":
        return _blocked(
            "本次销毁计划无变更（no-changes），未执行模型网关 Consumer API Key 删除，不折算为不适用或已吊销",
            "VERIFY_KEY_DELETE_UNCONFIRMED",
        ), None
    unapplied_keys = sorted(set(planned_keys) - set(deleted_keys))
    if unapplied_keys:
        return _blocked(
            "销毁计划包含模型网关 Consumer API Key，但该阶段未完成 Apply",
            "VERIFY_KEY_DELETE_UNCONFIRMED",
        ), None
    if retained_owned_keys:
        return _blocked(
            "销毁回执仍保留自建模型网关 Consumer API Key，未执行删除与吊销确认",
            "VERIFY_KEY_DELETE_UNCONFIRMED",
        ), None
    if not deleted_keys:
        ref_retained = any(
            r.get("address") == "reference.consumer" and r.get("reason") == "referenced"
            for r in retained
        )
        present = (
            readback.get("present") if isinstance(readback.get("present"), list) else []
        )
        ref_present = "reference.consumer" in present
        if (
            status in ("destroyed", "destroyed-unverified")
            and ref_retained
            and ref_present
        ):
            return None, {
                "consumer_key_ownership": "referenced",
                "referenced_present": True,
                "receipt_sha256": _receipt_sha256(receipt),
            }
        return _blocked(
            "销毁回执既未包含已删除的自建模型网关 Consumer API Key，也未包含引用 Consumer（reference.consumer）的保留与读回证据",
            "VERIFY_EVIDENCE_MISSING",
        ), None

    # Evaluate every deleted Consumer API Key individually so a failure/block on one key is never masked.
    evaluated = []
    for address in deleted_keys:
        ev = key_evidence.get(address)
        if ev is None:
            return _blocked(
                f"销毁回执缺少 {address} 的独立 404 读回证据（GetGatewayConsumerApiKey 或 CloudControl GetResource）",
                "VERIFY_EVIDENCE_MISSING",
            ), None
        fact = _single_key_fact(ev, fallback_at)
        graded = _acceptance.evaluate_assertion(_KEY_REVOKED_SPEC, fact, "terraform")
        evaluated.append((graded, fact))
    failed = next(
        (fact for graded, fact in evaluated if graded["status"] == "failed"), None
    )
    if failed is not None:
        return failed, None
    not_passed = next(
        (fact for graded, fact in evaluated if graded["status"] != "passed"), None
    )
    if not_passed is not None:
        return not_passed, None

    all_ids = [fact["observation"]["consumer_api_key_id"] for _, fact in evaluated]
    min_elapsed = min(fact["observation"]["elapsed_seconds"] for _, fact in evaluated)
    chosen = evaluated[0][1]
    merged_obs = dict(chosen["observation"], elapsed_seconds=min_elapsed)
    merged_ev = dict(chosen["evidence"], resource_ids=all_ids)
    return {"observation": merged_obs, "evidence": merged_ev}, None


def _apply_key_revocation_na(results, provisioned_by, na_observations):
    if not isinstance(na_observations, dict) or provisioned_by != "terraform":
        return results
    return [
        _report.make_assertion(
            _KEY_REVOKED_ID,
            "not_applicable",
            verifier="model-gateway-key-revoked",
            required_evidence=("resource_ids", "request_id", "observed_at"),
            observations=dict(na_observations),
            note=_KEY_REFERENCED_NOTE,
        )
        if item["assertion_id"] == _KEY_REVOKED_ID
        else item
        for item in results
    ]


def runtime_inbound_reclaim_for_receipt(
    receipt, observed_at, default_reason, *, runtime_id=None
):
    """Map a destroy receipt's KeyAuth Runtime Identity readback to a CRED-02 verifier fact."""
    if not isinstance(receipt, dict) or not receipt:
        return _blocked(default_reason)
    if runtime_id and receipt.get("runtime_id") not in (None, runtime_id):
        return _blocked("销毁回执来自另一个 Runtime", "DESTROY_RECEIPT_OTHER_RUNTIME")
    status = receipt.get("status")
    if status == "awaiting-destroy-confirmation":
        return _blocked(
            "销毁计划尚未执行，尚未确认 KeyAuth Runtime 入站 API Key 回收",
            receipt.get("code"),
        )
    deleted_runtimes = sorted(
        {
            a
            for a in receipt.get("deleted") or ()
            if isinstance(a, str) and a.startswith(_RUNTIME_ADDRESS_PREFIX)
        }
    )
    readback = (
        receipt.get("readback") if isinstance(receipt.get("readback"), dict) else {}
    )
    evidence_map = (
        readback.get("evidence") if isinstance(readback.get("evidence"), dict) else {}
    )
    try:
        from .cleanup_readback import runtime_inbound_key_reclaimed_fact
    except ImportError:  # pragma: no cover - flat import from engine/
        from cleanup_readback import runtime_inbound_key_reclaimed_fact  # type: ignore[no-redef]

    def _grade_record(ev):
        detail = dict(ev)
        detail.setdefault("observed_at", receipt.get("observed_at") or observed_at)
        fact = runtime_inbound_key_reclaimed_fact(detail, delete_confirmed=True)
        graded = _acceptance.evaluate_assertion(
            _INBOUND_RECLAIMED_SPEC, fact, "terraform"
        )
        return graded, fact

    if status not in ("destroyed", "destroyed-unverified"):
        # Surface real Identity residue (failed) rather than misreporting "destroy not run".
        candidate_addrs = deleted_runtimes or sorted(
            a
            for a in evidence_map
            if isinstance(a, str) and a.startswith(_RUNTIME_ADDRESS_PREFIX)
        )
        for addr in candidate_addrs:
            ev = evidence_map.get(addr)
            if isinstance(ev, dict):
                graded, fact = _grade_record(ev)
                if graded["status"] == "failed":
                    return fact
        return _blocked(
            f"销毁回执状态为 {status!r}，未完成 KeyAuth Runtime 入站 API Key 回收确认",
            receipt.get("code"),
        )
    if not deleted_runtimes:
        return _blocked(
            "销毁回执未包含已删除的 KeyAuth Runtime，无法判定入站 API Key 回收"
        )

    evaluated = []
    for addr in deleted_runtimes:
        ev = evidence_map.get(addr)
        if not isinstance(ev, dict):
            return _blocked(
                f"销毁回执缺少 {addr} 的 Identity ListInboundAuthConfigs／GetInboundAuthConfig 独立读回证据",
                "VERIFY_EVIDENCE_MISSING",
            )
        evaluated.append(_grade_record(ev))

    failed = next(
        (fact for graded, fact in evaluated if graded["status"] == "failed"), None
    )
    if failed is not None:
        return failed
    not_passed = next(
        (fact for graded, fact in evaluated if graded["status"] != "passed"), None
    )
    if not_passed is not None:
        return not_passed

    all_resource_ids = list(
        dict.fromkeys(
            rid
            for _, fact in evaluated
            for rid in (fact.get("evidence", {}).get("resource_ids") or ())
        )
    )
    primary = evaluated[0][1]
    merged_ev = dict(primary["evidence"], resource_ids=all_resource_ids)
    return {"observation": dict(primary["observation"]), "evidence": merged_ev}


consumer_key_revocation_for_receipt = _consumer_key_revocation_fact
apply_key_revocation_na = _apply_key_revocation_na


def _receipt_sha256(receipt):
    """Digest the parsed receipt deterministically without copying private fields to the report."""
    return hashlib.sha256(
        json.dumps(receipt, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _address_set(values):
    if isinstance(values, list) and all(
        isinstance(value, str) and value for value in values
    ):
        return set(values)
    return None


def _cleanup_summary(
    receipt, stages, deleting, referenced, runtime_id, runtime_address
):
    if (
        receipt.get("schema_version") != 1
        or receipt.get("status") != "destroyed"
        or receipt.get("requires_reconciliation") is not False
        or type(receipt.get("observed_at")) is not int
        or receipt["observed_at"] <= 0
        or not runtime_id
        or receipt.get("runtime_id") != runtime_id
        or runtime_address not in deleting
    ):
        return None
    readback = receipt.get("readback")
    if not isinstance(readback, dict) or readback.get("status") != "passed":
        return None
    absent, present = (
        _address_set(readback.get("absent")),
        _address_set(readback.get("present")),
    )
    if (
        absent is None
        or present is None
        or not deleting <= absent
        or not referenced <= present
        or deleting & present
        or referenced & absent
        or _address_set(receipt.get("deleted")) != deleting
    ):
        return None
    if any(
        stage.get("delete")
        and (
            stage.get("status") != "applied"
            or not re.fullmatch(r"[a-f0-9]{64}", str(stage.get("plan_sha256")))
        )
        for stage in stages
    ):
        return None
    return {
        "status": "destroyed",
        "runtime_id": runtime_id,
        "readback_status": "passed",
        "receipt_sha256": _receipt_sha256(receipt),
        "deleted": len(deleting),
        "absent": len(deleting & absent),
        "referenced_present": len(referenced & present),
    }


def _destroy_fact(
    receipt, observed_at, default_reason, runtime_id=None, runtime_address=None
):
    """E07 fact from an ``engine.provision.destroy.run_destroy`` receipt; blocked without one.

    run_destroy blocks any plan that deletes a referenced address, so a non-blocked
    receipt with at least one inspected destroy plan proves the exclusion.
    """
    if not isinstance(receipt, dict):
        return _blocked(default_reason)
    if receipt.get("status") not in _DESTROY_PLANNED:
        return _blocked(
            f"销毁回执状态为 {receipt.get('status')!r}", receipt.get("code")
        )
    if runtime_id and receipt.get("runtime_id") not in (None, runtime_id):
        return _blocked("销毁回执来自另一个 Runtime", "DESTROY_RECEIPT_OTHER_RUNTIME")
    stages = [s for s in receipt.get("stages") or [] if isinstance(s, dict)]
    deleting = {a for s in stages for a in s.get("delete") or []}
    referenced = {
        r.get("address")
        for r in receipt.get("retained") or []
        if isinstance(r, dict) and r.get("reason") == "referenced"
    }
    plans = sorted(
        s["plan_sha256"]
        for s in stages
        if isinstance(s.get("plan_sha256"), str)
        and re.fullmatch(r"[a-f0-9]{64}", s["plan_sha256"])
    )
    overlap = len(deleting & referenced)
    summary = None
    if plans:
        summary = {
            "destroy_plans": len(plans),
            "plan_sha256s": plans,
            "delete": len(deleting),
            "referenced_retained": len(referenced),
            "referenced_in_destroy_plan": overlap,
        }
        cleanup = _cleanup_summary(
            receipt, stages, deleting, referenced, runtime_id, runtime_address
        )
        if cleanup:
            summary["cleanup"] = cleanup
    return {
        "observation": {"referencedInDestroyPlan": overlap},
        "evidence": {
            "plan_summary": summary,
            "observed_at": receipt.get("observed_at") or observed_at,
        },
    }


def _all_blocked(contract, provisioned_by, code, prefix):
    facts = {
        a.id: _blocked(f"{prefix}在验收前阻断（{code}）", code)
        for a in contract.assertions
    }
    return _acceptance.evaluate_contract(contract, facts, provisioned_by)


TIMING_SCOPES = ("fresh-deploy", "deploy-rerun", "verify")


def _valid_stages(raw, names):
    """Keep only well-formed timings whose stage names the scenario declares."""
    if not isinstance(raw, list) or any(
        not isinstance(stage, dict)
        or set(stage) != {"name", "duration_ms"}
        or stage["name"] not in names
        or type(stage["duration_ms"]) is not int
        or stage["duration_ms"] < 0
        for stage in raw
    ):
        return []
    return raw


def _duration_fact(stages, timing_scope, complete):
    """E13 fact: only a first deployment that created the Runtime, with one of the ``complete`` stage lists."""
    if not stages:
        return _blocked("原输出没有有效的分段耗时")
    if timing_scope != "fresh-deploy":
        return _blocked(
            "E13 需要本次首次创建 Runtime 的完整耗时，现有耗时仅用于复验或续跑"
        )
    if tuple(stage["name"] for stage in stages) not in complete:
        return _blocked("首次部署的分段计时不完整")
    return {
        "observation": {"stage_durations": stages},
        "evidence": {"stage_durations": stages},
    }


# --------------------------------------------------------------------------
# S01: samples/launch-new-basic/delivery/customer.py (deployment.json) and
#      samples/launch-new-basic/delivery/s01_replay.py (acceptance.json)
# --------------------------------------------------------------------------

S01_SCOPES = ("s01_demo_deployment", "s01_runtime_smoke")
S01_SETUP_STAGES = ("local-setup", "preflight", "runtime-dependencies")
S01_VERIFICATION_STAGES = ("business-verification", "convergence")
S01_STAGES = (
    *S01_SETUP_STAGES,
    "image-build",
    "runtime-release",
    *S01_VERIFICATION_STAGES,
)
S01_COMPLETE = (
    S01_STAGES,
    (*S01_SETUP_STAGES, "runtime-release", *S01_VERIFICATION_STAGES),
)


def deployment_duration(subject, stages, timing_scope, *, build=None):
    """Use the same first-deploy sequence in the adapter and the independent gate."""
    if subject == "S01":
        return _duration_fact(
            _valid_stages(stages, S01_STAGES), timing_scope, S01_COMPLETE
        )
    complete = (
        S02_COMPLETE
        if build != "not_applicable"
        else tuple(
            tuple(name for name in sequence if name != "image")
            for sequence in S02_COMPLETE
        )
    )
    return _duration_fact(_valid_stages(stages, S02_STAGES), timing_scope, complete)


def _cleanup_info(obj, results):
    """Retained refers to the delivered Runtime, never to referenced dependencies."""
    destroy = next(
        (
            r
            for r in results
            if r["assertion_id"] == "terraform.destroy-keeps-referenced"
        ),
        {},
    )
    summary = destroy.get("evidence", {}).get("plan_summary", {})
    retained = True if obj.get("environment_retained") is True else None
    if destroy.get("status") == "passed" and summary.get("cleanup"):
        retained = False
    elif summary.get("delete"):
        retained = None
    return {
        "responsibility": obj.get("cleanup") or UNKNOWN,
        "retained": retained,
        "command": None,
    }


def bound_source(current, obj, subject):
    """Only extend the exact original deployment or verification receipt."""
    runtimes = [
        r["id"]
        for r in current["resources"]
        if r.get("kind") == "runtime" and r["ownership"] == "created"
    ]
    return (
        current["subject"]["id"] == subject
        and current["provisioned_by"] == "terraform"
        and runtimes == [obj.get("runtime_id")]
        and obj.get("delivery_run", current["run_id"]) == current["run_id"]
        and current["source"].get("receipt_sha256") == _receipt_sha256(obj)
    )


def merge_evidence(current, refreshed, action):
    """Merge only the action's assertions, retaining the original facts and revision."""
    aid = (
        "migration.rollback"
        if action == "rollback"
        else "terraform.destroy-keeps-referenced"
    )
    ids = (
        {aid} if action == "rollback" else {aid, _KEY_REVOKED_ID, _INBOUND_RECLAIMED_ID}
    )
    updated = {
        a["assertion_id"]: a
        for a in refreshed["assertions"]
        if a["assertion_id"] in ids
    }
    if aid not in updated:
        return None
    rows = [updated.pop(a["assertion_id"], a) for a in current["assertions"]]
    rows.extend(updated.values())
    return {
        **current,
        "assertions": rows,
        "generated_at": refreshed["generated_at"],
        "cleanup": refreshed["cleanup"] if action == "destroy" else current["cleanup"],
        "status": _report.worst_status(a["status"] for a in rows),
        "delivery_status": _report.delivery_status(rows),
        "platform_evidence": _report.platform_evidence(rows),
    }


def _s01_zero_change_fact(obj):
    plan = obj.get("zero_change_plan")
    sha = plan.get("plan_sha256") if isinstance(plan, dict) else None
    changes = plan.get("changes") if isinstance(plan, dict) else None
    if (
        obj.get("no_drift") is not True
        or not isinstance(sha, str)
        or not re.fullmatch(r"[0-9a-f]{64}", sha)
        or type(changes) is not int
        or changes != 0
    ):
        return _blocked("原输出没有本次完整零变更计划的有效摘要")
    summary = {"plan_sha256": sha, "changes": changes}
    if plan.get("scope") in ("full", "unknown"):
        summary["scope"] = plan["scope"]
    return {
        "observation": {"changes": changes},
        "evidence": {"plan_summary": summary, "observed_at": plan.get("observed_at")},
    }


def _s01_denial_fact(obj, observed_at):
    """S01 E08: anonymous 401 correlated with a TLS denial log.

    ``denial`` is written by ``s01_cloud.verify`` only when an exclusive
    Runtime Gateway is configured; otherwise ``audit_id`` stays absent and the
    contract keeps this assertion blocked (never fabricated).
    """
    entry = obj.get("denial")
    http = obj.get("no_credential_http")
    if isinstance(entry, dict) and entry.get("http") is not None:
        if http is not None and http != entry["http"]:
            return _blocked(
                "匿名请求与审计回执的状态码不一致", "S01_DENIAL_STATUS_CONFLICT"
            )
        http = entry.get("http")
    from engine.verify.delivery_attribution import reference_id

    tls = (
        isinstance(entry, dict)
        and entry.get("source") == "TLS.SearchLogs"
        and http == 401
        and isinstance(entry.get("query_request_ids"), list)
        and bool(entry["query_request_ids"])
        and all(reference_id(ref) for ref in entry["query_request_ids"])
        and all(
            reference_id(entry.get(k))
            for k in (
                "gateway_read_request_id",
                "gateway_instance_id",
                "apig_gateway_id",
                "client_traceparent",
                "client_user_agent",
                "audit_id",
            )
        )
    )
    return {
        "observation": {"status": http},
        "evidence": {
            "request_id": entry.get("request_id") if isinstance(entry, dict) else None,
            "observed_at": observed_at,
            "audit_id": entry["audit_id"] if tls else None,
        },
    }


def adapt_s01(
    obj,
    *,
    run_id=None,
    contract=None,
    generated_at=None,
    destroy_receipt=None,
    first_deployment=None,
):
    """Map an S01 ``deployment.json`` / ``acceptance.json`` (schema_version 1).

    ``destroy_receipt`` (optional) is a ``destroy-receipt.json`` from ``engine.provision.destroy``;
    without it E07 stays blocked.
    """
    _require(
        isinstance(obj, dict)
        and obj.get("schema_version") == 1
        and obj.get("scope") in S01_SCOPES,
        "ADAPTER_SOURCE_UNSUPPORTED",
        "S01 expects schema_version=1 and scope in " + ", ".join(S01_SCOPES),
    )
    contract = _contract(contract, "launch-new")
    # Both S01 entries provision only through Terraform; blocked receipts omit the field.
    provisioned_by = obj.get("provisioned_by", "terraform")
    run_id = run_id or obj.get("delivery_run") or UNKNOWN
    status = obj.get("status")
    _require(
        status in ("passed", "blocked"), "ADAPTER_SOURCE_STATUS_UNKNOWN", repr(status)
    )
    limitations = list(obj.get("unverified") or [])
    extras = []
    resources = []
    stages = []
    timing_source = obj
    binding = (
        "delivery_run",
        "runtime_id",
        "runtime_version",
        "image_digest",
        "provider_sha256",
        "revision",
    )
    if (
        status == "passed"
        and obj.get("timing_scope") in ("verify", "deploy-rerun")
        and isinstance(first_deployment, dict)
        and first_deployment.get("status") == "passed"
        and first_deployment.get("timing_scope") == "fresh-deploy"
        and first_deployment.get("scope") == obj["scope"]
        and all(obj.get(k) and obj[k] == first_deployment.get(k) for k in binding)
    ):
        timing_source = first_deployment
    timing_scope = timing_source.get("timing_scope")
    if timing_scope not in ("fresh-deploy", "deploy-rerun", "verify"):
        timing_scope = None
    if status == "blocked":
        if isinstance(destroy_receipt, dict):
            code = obj.get("code") or UNKNOWN
            reason = f"S01 在验收前阻断（{code}）"
            observed_at = destroy_receipt.get("observed_at")
            facts = {a.id: _blocked(reason, code) for a in contract.assertions}
            facts["terraform.destroy-keeps-referenced"] = _destroy_fact(
                destroy_receipt, observed_at, reason
            )
            key_fact, key_na = _consumer_key_revocation_fact(
                destroy_receipt, observed_at, reason
            )
            facts[_KEY_REVOKED_ID] = key_fact
            results = _apply_key_revocation_na(
                _acceptance.evaluate_contract(contract, facts, provisioned_by),
                provisioned_by,
                key_na,
            )
        else:
            results = _all_blocked(
                contract, provisioned_by, obj.get("code") or UNKNOWN, "S01 "
            )
    else:
        stages = _valid_stages(timing_source.get("stage_durations"), S01_STAGES)
        observed_at = obj.get("accepted_at_unix")
        invoke = {"status": obj.get("invoke_http"), "output": obj.get("marker")}
        call_evidence = {
            "request_id": obj.get("invoke_request_id"),
            "trace_id": obj.get("trace_id"),
            "observed_at": observed_at,
        }
        trace_status = obj.get("trace_status")
        if trace_status == "passed":
            trace = {
                "observation": {"traceId": obj.get("trace_id"), "found": True},
                "evidence": {
                    "trace_id": obj.get("trace_id"),
                    "request_id": obj.get("trace_request_id"),
                    "observed_at": observed_at,
                },
            }
        elif trace_status == "not-verified":
            trace = _unknown(
                "本次未要求 Trace 校验（未使用 --require-trace）", obj.get("trace_code")
            )
        else:
            trace = _unknown(
                f"原输出 trace_status={trace_status!r}，含义未映射",
                obj.get("trace_code"),
            )
        facts = {
            "agent.endpoint-reachable": {
                "observation": {"status": invoke["status"]},
                "evidence": call_evidence,
                "note": "S01 使用固定连通性提示词调用 /invoke，不是 fixtures/requests.yaml 的 hello 用例",
            },
            "telemetry.trace-queryable": trace,
            "agent.sample-task": {
                "observation": invoke,
                "evidence": {
                    "trace_id": obj.get("trace_id"),
                    "request_id": obj.get("invoke_request_id"),
                    "observed_at": observed_at,
                },
            },
            "delivery.ready-within": deployment_duration("S01", stages, timing_scope),
            "access.denies-unauthorized": _s01_denial_fact(obj, observed_at),
            "terraform.reapply-no-change": _s01_zero_change_fact(obj),
            "terraform.destroy-keeps-referenced": _destroy_fact(
                destroy_receipt,
                observed_at,
                "本次交付未生成销毁计划",
                obj.get("runtime_id"),
                "volcenginecc_agentkit_runtime.s01[0]",
            ),
            "credential.model-gateway-key-revoked": None,
            "credential.runtime-inbound-key-reclaimed": runtime_inbound_reclaim_for_receipt(
                destroy_receipt,
                observed_at,
                "本次交付未生成 KeyAuth Runtime 销毁与 Identity 入站 API Key 回收读回回执",
                runtime_id=obj.get("runtime_id"),
            ),
            "attribution.tags-present": _blocked("原输出未记录资源标签"),
        }
        key_fact, key_na = _consumer_key_revocation_fact(
            destroy_receipt,
            observed_at,
            "本次交付未生成模型网关 Consumer API Key 销毁与独立 404 读回回执",
            runtime_id=obj.get("runtime_id"),
        )
        facts[_KEY_REVOKED_ID] = key_fact
        results = _apply_key_revocation_na(
            _acceptance.evaluate_contract(contract, facts, provisioned_by),
            provisioned_by,
            key_na,
        )
        health = obj.get("health_http")
        extras.append(
            _report.make_assertion(
                "s01.runtime-health",
                "passed" if health == 200 else "failed",
                origin="scenario",
                evidence={
                    "request_id": obj.get("health_request_id"),
                    "observed_at": observed_at,
                },
                required_evidence=("request_id",),
                observations={
                    "http_status": health,
                    "runtime_version": obj.get("runtime_version"),
                },
            )
        )
        if isinstance(obj.get("runtime_id"), str):
            resources.append(
                {"id": obj["runtime_id"], "kind": "runtime", "ownership": "created"}
            )
    from engine.verify import credential_scan

    extras.extend(credential_scan.assertions(obj, "S01", run_id))
    cleanup = _cleanup_info(obj, results)
    return _report.new_report(
        subject_id="S01",
        run_id=run_id,
        provisioned_by=provisioned_by,
        assertions=results + extras,
        provider_sha256=obj.get("provider_sha256"),
        contract=contract.label,
        resources=resources,
        stage_durations=stages,
        cleanup=cleanup,
        known_limitations=limitations,
        source={
            "adapter": "adapt_s01",
            "schema_version": 1,
            "scope": obj["scope"],
            "status": status,
            "runtime_version": obj.get("runtime_version"),
            "runtime_id": obj.get("runtime_id"),
            "receipt_sha256": _receipt_sha256(obj),
            "invocation_scope": obj.get("timing_scope"),
            "first_deployment_sha256": _receipt_sha256(timing_source)
            if timing_scope == "fresh-deploy"
            else None,
            "code": obj.get("code"),
            "region": obj.get("region"),
            "timing_scope": timing_scope,
        },
        generated_at=generated_at,
        revision=obj.get("revision"),
    )


# --------------------------------------------------------------------------
# S02: samples/launch-existing-basic/delivery/s02_replay.py
#      verify_deployment -> deployment.json, verify -> acceptance.json
# --------------------------------------------------------------------------

S02_SCOPES = ("s02_demo_deployment", "s02_candidate_acceptance")
# s02_replay.py StageTimer; local-setup is present only when launched through the sample's deploy.py.
S02_STAGES = (
    "local-setup",
    "preflight",
    "bootstrap",
    "image",
    "runtime",
    "business-verification",
    "convergence",
)
S02_COMPLETE = (S02_STAGES, S02_STAGES[1:])
# Scenario checks that belong to a planned platform-evidence number (REPO_PLAN.md 6.2 two layers).


def _s02_rollback(receipt, runtime_id):
    """``migration.rollback`` from ``rollback.json``: cleanup readback passed and the baseline replays unchanged."""
    replay = (
        receipt.get("baseline_replay")
        if isinstance(receipt.get("baseline_replay"), dict)
        else {}
    )
    cleanup = receipt.get("cleanup") if isinstance(receipt.get("cleanup"), dict) else {}
    cases, mismatches = replay.get("compared_cases"), replay.get("mismatches")
    entry = {"compared_cases": cases, "mismatches": mismatches}
    if not runtime_id or receipt.get("runtime_id") != runtime_id:
        return dict(entry, status="blocked", code="ROLLBACK_RECEIPT_OTHER_RUNTIME")
    if receipt.get("status") == "failed":
        return dict(
            entry, status="failed", code=receipt.get("code") or "ROLLBACK_FAILED"
        )
    if (
        receipt.get("schema_version") == 1
        and receipt.get("status") == "passed"
        and cleanup.get("status") == "passed"
        and type(receipt.get("observed_at")) is int
        and type(cases) is int
        and cases > 0
        and type(mismatches) is int
        and mismatches == 0
    ):
        return dict(
            entry,
            status="passed",
            observed_at=receipt["observed_at"],
            cleanup_status="passed",
            receipt_sha256=_receipt_sha256(receipt),
        )
    return dict(entry, status="blocked", code="ROLLBACK_RECEIPT_INCOMPLETE")


def _s02_http(entry, observed_at):
    if not isinstance(entry, dict):
        return _blocked("原输出没有该检查")
    if "http" not in entry:
        return _blocked("原输出记录为 " + repr(entry.get("status")), entry.get("code"))
    from engine.verify.delivery_attribution import reference_id

    tls = (
        entry.get("source") == "TLS.SearchLogs"
        and entry.get("http") == 401
        and isinstance(entry.get("query_request_ids"), list)
        and bool(entry["query_request_ids"])
        and all(reference_id(ref) for ref in entry["query_request_ids"])
        and all(
            reference_id(entry.get(k))
            for k in (
                "gateway_read_request_id",
                "gateway_instance_id",
                "apig_gateway_id",
                "client_traceparent",
                "client_user_agent",
                "audit_id",
            )
        )
    )
    return {
        "observation": {"status": entry["http"]},
        "evidence": {
            "request_id": entry.get("request_id"),
            "observed_at": observed_at,
            "audit_id": entry["audit_id"] if tls else None,
        },
    }


def full_tag_facts(entry, *, blueprint, runtime_id=None):
    """Require a complete ownership inventory and independent request IDs for E15."""
    from engine.verify.delivery_attribution import reference_id

    entry = entry if isinstance(entry, dict) else {}
    rows, addresses, keys, unsupported = (
        entry.get(k)
        for k in (
            "rows",
            "taggable_addresses",
            "required_keys",
            "unsupported_addresses",
        )
    )
    if not (
        entry.get("scope") == "all-tag-capable-owned-resources"
        and entry.get("status") == "passed"
        and all(isinstance(v, list) for v in (rows, addresses, keys, unsupported))
        and all(isinstance(v, str) for v in (*addresses, *keys, *unsupported))
        and len(addresses) == len(set(addresses))
        and not set(addresses).intersection(unsupported)
        and {"blueprint", "blueprint-version", "delivery-run"} <= set(keys)
        and bool(rows)
        and len(rows) == len(addresses)
        and all(
            isinstance(row, dict)
            and isinstance(row.get("address"), str)
            and reference_id(row.get("resource_id"))
            and reference_id(row.get("request_id"))
            and row.get("required_keys")
            == (
                ["blueprint", "delivery-run"]
                if row["address"]
                == "build-dependencies/volcenginecc_tos_bucket.build[0]"
                else sorted(keys)
            )
            and row.get("matched_keys") == row.get("required_keys")
            for row in rows
        )
        and {row["address"] for row in rows} == set(addresses)
        and (
            runtime_id is None or any(row["resource_id"] == runtime_id for row in rows)
        )
    ):
        return _blocked(
            "没有完整的本轮自有资源标签读回",
            entry.get("code") or "TAG_READBACK_INCOMPLETE",
        )
    return {
        "observation": {"tags": {"blueprint": blueprint}},
        "evidence": {
            "resource_ids": [row["resource_id"] for row in rows],
            "observed_at": entry.get("observed_at"),
        },
        "note": f"读回全部 {len(rows)} 个支持标签的自有资源；{len(unsupported)} 个不支持标签的资源不计入",
    }


S02_E01_NOTE = "S02 以本轮首个带 Key 的 POST /invoke 判定入口可调用，与 E08 匿名探针同一入口；/healthz 记为 s02.runtime-health"


def _s02_keyed_invoke(source, deployment):
    """This run's first keyed POST /invoke: ``agent.invoke-with-key`` or the first Demo case."""
    if not deployment:
        return source.get("agent.invoke-with-key")
    business = source.get("demo.business-model-tool")
    cases = business.get("cases") if isinstance(business, dict) else None
    first = cases[0] if isinstance(cases, list) and cases else None
    return first if isinstance(first, dict) else None


def _s02_trace(entry, observed_at):
    if not isinstance(entry, dict):
        return _blocked("原输出没有 Trace 检查")
    if entry.get("status") == "passed":
        return {
            "observation": {"traceId": entry.get("trace_id"), "found": True},
            "evidence": {
                "trace_id": entry.get("trace_id"),
                "request_id": entry.get("request_id"),
                "observed_at": observed_at,
            },
        }
    if entry.get("status") == "not-verified":
        return _unknown(
            "本次未要求 Trace 校验（未使用 --require-trace）", entry.get("code")
        )
    return _blocked("Trace 未查到或未完成", entry.get("code"))


def adapt_s02(
    obj,
    *,
    run_id=None,
    contract=None,
    generated_at=None,
    destroy_receipt=None,
    rollback_receipt=None,
):
    """Map an S02 ``deployment.json`` or ``acceptance.json`` (schema_version 1).

    A top-level ``status=blocked`` with ``code`` and no ``assertions`` maps every contract
    assertion to blocked, as in ``adapt_s01``. ``destroy_receipt`` is optional (see adapt_s01).
    ``rollback_receipt`` (optional ``rollback.json``) replaces the pending ``migration.rollback``.
    The caller binds both receipts to the receipt's Runtime. E13 comes from the receipt's
    ``timing_scope``/``stage_durations`` (``acceptance.json`` carries the first deployment's).
    """
    _require(
        isinstance(obj, dict)
        and obj.get("schema_version") == 1
        and obj.get("scope") in S02_SCOPES,
        "ADAPTER_SOURCE_UNSUPPORTED",
        "S02 expects schema_version=1 and scope in " + ", ".join(S02_SCOPES),
    )
    from engine.verify import credential_scan

    run_id = run_id or obj.get("delivery_run") or UNKNOWN
    contract = _contract(contract, "launch-existing")
    if obj.get("status") == "blocked" and "assertions" not in obj:
        # S02 entries provision only through Terraform; blocked receipts may omit the field.
        provisioned_by = obj.get("provisioned_by", "terraform")
        _require(
            provisioned_by in _report.PROVISIONED_BY,
            "ADAPTER_SOURCE_UNSUPPORTED",
            "provisioned_by",
        )
        return _report.new_report(
            subject_id="S02",
            run_id=run_id or obj.get("delivery_run") or UNKNOWN,
            provisioned_by=provisioned_by,
            assertions=_all_blocked(
                contract, provisioned_by, obj.get("code") or UNKNOWN, "S02 "
            )
            + credential_scan.assertions(obj, "S02", run_id),
            provider_sha256=obj.get("provider_sha256"),
            contract=contract.label,
            known_limitations=list(obj.get("unverified") or []),
            source={
                "adapter": "adapt_s02",
                "schema_version": 1,
                "scope": obj["scope"],
                "status": "blocked",
                "code": obj.get("code"),
            },
            generated_at=generated_at,
        )
    provisioned_by = obj.get("provisioned_by")
    _require(
        provisioned_by in _report.PROVISIONED_BY,
        "ADAPTER_SOURCE_UNSUPPORTED",
        "provisioned_by",
    )
    source = obj.get("assertions")
    _require(isinstance(source, dict), "ADAPTER_SOURCE_UNSUPPORTED", "assertions")
    # A later receipt supersedes the scenario's own "still pending" placeholder for the same check.
    rollback = None
    if isinstance(rollback_receipt, dict):
        rollback = _s02_rollback(rollback_receipt, obj.get("runtime_id"))
        source = dict(source, **{"migration.rollback": rollback})
    elif (
        isinstance(source.get("migration.rollback"), dict)
        and source["migration.rollback"].get("status") == "passed"
    ):
        source = dict(
            source,
            **{
                "migration.rollback": {
                    "status": "blocked",
                    "code": "ROLLBACK_RECEIPT_INCOMPLETE",
                }
            },
        )
    pending = source.get("terraform.destroy-keeps-referenced")
    if (
        destroy_receipt is not None
        and isinstance(pending, dict)
        and pending.get("code") == "DESTROY_PENDING"
    ):
        source = {
            name: entry
            for name, entry in source.items()
            if name != "terraform.destroy-keeps-referenced"
        }
    timing_scope = (
        obj.get("timing_scope") if obj.get("timing_scope") in TIMING_SCOPES else None
    )
    stages = _valid_stages(obj.get("stage_durations"), S02_STAGES)
    observed_at = obj.get("observed_at")
    deployment = obj["scope"] == "s02_demo_deployment"
    # E01 is the twin of E08, so both use POST /invoke; /healthz becomes s02.runtime-health.
    health_key = "endpoint-reachable" if deployment else "agent.endpoint-reachable"
    keys = {
        "agent.endpoint-reachable": None if deployment else "agent.invoke-with-key",
        "access.denies-unauthorized": "denies-unauthorized"
        if deployment
        else "access.denies-unauthorized",
    }
    keyed = _s02_keyed_invoke(source, deployment)
    health = source.get(health_key)
    facts = {
        "agent.endpoint-reachable": dict(
            _s02_http(keyed, observed_at), note=S02_E01_NOTE
        )
        if isinstance(keyed, dict)
        else _blocked(
            "原输出没有本轮带 Key 的 /invoke 调用；/healthz 与 E08 匿名探针不是同一入口，不作 E01",
            health.get("code") if isinstance(health, dict) else None,
        ),
        "telemetry.trace-queryable": _s02_trace(
            source.get("telemetry.trace-queryable", obj.get("trace")), observed_at
        ),
        "access.denies-unauthorized": _s02_http(
            source.get(keys["access.denies-unauthorized"]), observed_at
        ),
    }
    if isinstance(keyed, dict) and "evidence" in facts["agent.endpoint-reachable"]:
        facts["agent.endpoint-reachable"]["evidence"]["trace_id"] = keyed.get(
            "trace_id"
        )
    replay = source.get("migration.behavior-unchanged")
    if isinstance(replay, dict) and "mismatches" in replay:
        facts["migration.behavior-unchanged"] = {
            "observation": {
                "mismatches": replay["mismatches"],
                "compared_cases": replay.get("compared_cases"),
            },
            "evidence": {
                "compared_cases": replay.get("compared_cases"),
                "observed_at": observed_at,
            },
        }
    elif deployment:
        facts["migration.behavior-unchanged"] = _blocked(
            "Demo 部署范围不回放迁入前基线（见 scope=s02_candidate_acceptance）"
        )
    else:
        facts["migration.behavior-unchanged"] = _blocked(
            "原输出没有回放对比结果", (replay or {}).get("code")
        )
    drift = source.get("terraform.reapply-no-change")
    if isinstance(drift, dict) and "changes" in drift:
        summary = (
            {"plan_sha256": drift["plan_sha256"], "changes": drift["changes"]}
            if drift.get("plan_sha256")
            else None
        )
        if summary is not None and drift.get("scope") in ("full", "unknown"):
            summary["scope"] = drift["scope"]
        facts["terraform.reapply-no-change"] = {
            "observation": {"changes": drift["changes"]},
            "evidence": {"plan_summary": summary, "observed_at": observed_at},
        }
    else:
        facts["terraform.reapply-no-change"] = _blocked(
            "原输出没有零变更计划", (drift or {}).get("code")
        )
    duration = deployment_duration("S02", stages, timing_scope, build=obj.get("build"))
    if "blocked_by" in duration and isinstance(obj.get("timing_code"), str):
        duration["code"] = obj["timing_code"]
    facts["delivery.ready-within"] = duration
    pending = source.get("terraform.destroy-keeps-referenced")
    facts["terraform.destroy-keeps-referenced"] = _blocked(
        "原输出没有销毁计划结论",
        pending.get("code") if isinstance(pending, dict) else None,
    )
    facts["attribution.tags-present"] = full_tag_facts(
        source.get("attribution.tags-present"),
        blueprint="launch-existing-basic",
        runtime_id=obj.get("runtime_id"),
    )
    if destroy_receipt is not None:
        facts["terraform.destroy-keeps-referenced"] = _destroy_fact(
            destroy_receipt,
            observed_at,
            "",
            obj.get("runtime_id"),
            "volcenginecc_agentkit_runtime.s02",
        )
    key_fact, key_na = _consumer_key_revocation_fact(
        destroy_receipt,
        observed_at,
        "本次交付未生成模型网关 Consumer API Key 销毁与独立 404 读回回执",
        runtime_id=obj.get("runtime_id"),
    )
    facts[_KEY_REVOKED_ID] = key_fact
    facts[_INBOUND_RECLAIMED_ID] = runtime_inbound_reclaim_for_receipt(
        destroy_receipt,
        observed_at,
        "本次交付未生成 KeyAuth Runtime 销毁与 Identity 入站 API Key 回收读回回执",
        runtime_id=obj.get("runtime_id"),
    )
    results = []
    for result in _apply_key_revocation_na(
        _acceptance.evaluate_contract(contract, facts, provisioned_by),
        provisioned_by,
        key_na,
    ):
        name = keys.get(result["assertion_id"], result["assertion_id"])
        entry = (
            source.get(name) if name else None
        )  # Demo cases carry no per-case verdict
        if result["assertion_id"] == "telemetry.trace-queryable" and entry is None:
            entry = obj.get("trace")
        if isinstance(entry, dict):
            result = _cap(result, entry.get("status"), entry.get("code"))
        if obj.get("application") == "customer-image" and result["assertion_id"] in (
            "migration.behavior-unchanged",
            "delivery.ready-within",
        ):
            artifact = source.get("runtime.artifact-consistent") or {}
            result = _cap(
                result,
                artifact.get("status", "blocked"),
                artifact.get("code", "S02_RELEASE_DIGEST_NOT_EXPOSED"),
            )
        results.append(result)
    results = _acceptance.apply_positive_twins(
        contract, results
    )  # a capped twin no longer backs E08
    contract_ids = (
        {a.id for a in contract.assertions} | set(keys.values()) | {health_key}
    )
    from engine.verify.framework_support import framework_evidence, oci_digest

    framework = obj.get("framework_candidate")
    if (
        not isinstance(framework, dict)
        or framework.get("source_sha256") != obj.get("source_sha256")
        or framework.get("image_digest") != oci_digest(obj.get("image_digest"))
    ):
        framework = None
    extras = (
        [_scenario_item("s02.runtime-health", health)]
        if isinstance(health, dict)
        else []
    ) + [
        _scenario_item(name, entry)
        for name, entry in source.items()
        if name not in contract_ids
        and name not in {"framework.supported", "attribution.usage"}
        and not (rollback and name == "migration.rollback")
    ]
    if not deployment:
        framework_result = framework_evidence(framework)
        if framework is None and isinstance(source.get("framework.supported"), dict):
            old = source["framework.supported"]
            if old.get("status") == "blocked":
                framework_result["code"] = old.get("code") or framework_result["code"]
        extras.append(_scenario_item("framework.supported", framework_result))
    if rollback:
        item = _scenario_item("migration.rollback", rollback)
        if rollback["status"] == "passed":
            item = _report.make_assertion(
                "migration.rollback",
                "passed",
                origin="scenario",
                required_evidence=("compared_cases", "observed_at"),
                evidence={
                    "compared_cases": rollback["compared_cases"],
                    "observed_at": rollback["observed_at"],
                },
                observations={
                    "runtime_id": obj["runtime_id"],
                    "mismatches": rollback["mismatches"],
                    "cleanup_status": rollback["cleanup_status"],
                    "receipt_sha256": rollback["receipt_sha256"],
                },
            )
        extras.append(item)
    if obj.get("application") == "customer-image":
        for row in obj.get("replay_cases", []):
            for side in ("baseline", "candidate"):
                entry = row.get(side)
                if not isinstance(entry, dict):
                    continue
                extras.append(
                    _report.make_assertion(
                        "s02.customer." + row["case"] + "." + side,
                        entry["status"],
                        verifier="replay-compare",
                        origin="scenario",
                        required_evidence=("request_id", "observed_at", "trace_id")
                        if side == "candidate" and entry.get("http") == 200
                        else ("request_id", "observed_at"),
                        evidence={
                            "request_id": entry.get("request_id"),
                            "trace_id": entry.get("trace_id"),
                            "observed_at": entry.get("observed_at"),
                        },
                        observations={
                            "http": entry.get("http"),
                            "duration_ms": entry.get("duration_ms"),
                            "total_tokens": entry.get("total_tokens"),
                            "source": side,
                            "differences": ",".join(entry.get("mismatches", [])),
                        },
                        code=entry.get("code"),
                        blocked_by="S02_CUSTOMER_CASE_EVIDENCE_REQUIRED"
                        if entry["status"] == "blocked"
                        else None,
                    )
                )
    extras.extend(credential_scan.assertions(obj, "S02", run_id))
    resources = (
        [{"id": obj["runtime_id"], "kind": "runtime", "ownership": "created"}]
        if isinstance(obj.get("runtime_id"), str)
        else []
    )
    return _report.new_report(
        subject_id="S02",
        run_id=run_id or UNKNOWN,
        provisioned_by=provisioned_by,
        assertions=results + extras,
        provider_sha256=obj.get("provider_sha256"),
        contract=contract.label,
        resources=resources,
        stage_durations=stages,
        known_limitations=list(obj.get("unverified") or []),
        cleanup=_cleanup_info(obj, results),
        source={
            "adapter": "adapt_s02",
            "schema_version": 1,
            "scope": obj["scope"],
            "status": obj.get("status"),
            "model_key_binding": obj.get("model_key_binding"),
            "timing_scope": timing_scope,
            "receipt_sha256": _receipt_sha256(obj),
            "runtime_version": obj.get("runtime_version"),
            **(
                {
                    "application": "customer-image",
                    "customer_artifact_digest": obj.get("image_digest"),
                    "actual_runtime_image_digest": obj.get(
                        "actual_runtime_image_digest", "UNKNOWN"
                    ),
                    "contract_sha256": obj.get("contract_sha256"),
                    "input_sha256": obj.get("input_sha256"),
                    "build": "not_applicable",
                }
                if obj.get("application") == "customer-image"
                else {}
            ),
            "runtime_id": obj.get("runtime_id"),
            **{
                f"candidate_{key}": value
                for key, value in (framework or {}).items()
                if key in ("framework", "version", "source_sha256", "image_digest")
                and isinstance(value, str)
            },
        },
        generated_at=generated_at,
        revision=obj.get("revision"),
    )


# --------------------------------------------------------------------------
# F01: samples/fundamentals/userpool-runtime/deploy.py --mode verify|verify-revoked
#      (the JSON line printed by print_result; contract: the case's own acceptance.yaml)
# --------------------------------------------------------------------------

F01_CASE = ROOT / "samples/fundamentals/userpool-runtime/case.yaml"
F01_MODES = ("verify", "verify-revoked")
F01_CHECKS = {
    "userpool.authorized-user": "authorized_user",
    "userpool.revoked-user": "authorized_user_revoked",
    "userpool.ungranted-user": "ungranted_user",
    "userpool.anonymous": "anonymous",
}


def _f01_audit_id(audit, check, runtime_id):
    """Accept one bound TLS event with the denial cause appropriate to this probe."""
    if not isinstance(audit, dict) or audit.get("status") != "passed":
        return None
    assertion = check.get("assertion")
    detail = (
        "jwt_auth:missing_access_token"
        if check.get("http_status") == 401
        else "agent_authz:denied"
    )
    matching_rows = [
        row
        for row in audit.get("events") or []
        if isinstance(row, dict) and row.get("assertion") == assertion
    ]
    if len(matching_rows) != 1:
        return None
    for row in matching_rows:
        if (
            isinstance(row, dict)
            and row.get("assertion") == assertion
            and row.get("result_status") == "complete"
            and row.get("list_over") is True
            and isinstance(row.get("matches"), list)
            and len(row["matches"]) == 1
        ):
            event = row["matches"][0]
            if not isinstance(event, dict):
                return None
            value = event.get("request_id")
            matched = (
                str(event.get("response_code")) == str(check.get("http_status"))
                and event.get("response_code_details") == detail
                and event.get("path") == f"/runtime/{runtime_id}/invoke"
                and isinstance(check.get("traceparent"), str)
                and event.get("trace_id") == check["traceparent"]
                and isinstance(check.get("client_request_id"), str)
                and event.get("user_agent")
                == f"f01-stage2/{assertion}/{check['client_request_id']}"
            )
            return (
                value
                if (
                    matched
                    and isinstance(value, str)
                    and re.fullmatch(r"[A-Za-z0-9_-]{8,128}", value)
                    and value != check["client_request_id"]
                )
                else None
            )
    return None


def _f01_check_fact(check, audit, runtime_id):
    if not isinstance(check, dict):
        return None
    evidence = {"observed_at": check.get("observed_at")}
    if 200 in (check.get("expected") or []):
        evidence["request_id"] = check.get("request_id")
    else:
        evidence["audit_id"] = _f01_audit_id(audit, check, runtime_id)
    fact = {"observation": {"status": check.get("http_status")}, "evidence": evidence}
    if check.get("token_valid_at_response") is False:
        fact["note"] = "响应时 Token 已过期，F01 判定行为不通过"
    return fact


def adapt_f01(obj, *, run_id=None, contract=None, generated_at=None):
    """Map one F01 ``verify``/``verify-revoked`` result (schema_version 1) to ``delivery-report/v1``.

    Stage 1 only reads Identity back, so every gateway assertion stays blocked. Stage 2 maps each
    probe; ``audit_id`` is only the server request ID of exactly one correlated TLS denial event.
    Legacy revocation receipts can join a matching successful baseline. New receipts
    must prove the same-round authorized probe; missing readbacks remain blocked.
    """
    _require(
        isinstance(obj, dict)
        and obj.get("schema_version") == 1
        and obj.get("case") == "F01"
        and obj.get("mode") in F01_MODES,
        "ADAPTER_SOURCE_UNSUPPORTED",
        "F01 expects schema_version=1, case=F01 and mode in " + ", ".join(F01_MODES),
    )
    status = obj.get("status")
    _require(
        status in ("passed", "failed", "blocked"),
        "ADAPTER_SOURCE_STATUS_UNKNOWN",
        repr(status),
    )
    contract = (
        contract if contract is not None else _acceptance.load_case_acceptance(F01_CASE)
    )
    # Resources come from the customer's own Terraform runs outside this entry (ADR-0003).
    provisioned_by = "external"
    checks = obj.get("checks")
    extras = []
    if obj.get("stage") == 1 and status == "passed":
        facts = {
            a.id: _blocked(
                "Stage 1 只读回 Identity 池与用户，不调用网关；需 Stage 2 verify"
            )
            for a in contract.assertions
        }
        results = _acceptance.evaluate_contract(contract, facts, provisioned_by)
        users = obj.get("users") if isinstance(obj.get("users"), dict) else {}
        extras.append(
            _report.make_assertion(
                "f01.stage1-identity-readback",
                "passed",
                origin="scenario",
                evidence={"observed_at": obj.get("observed_at")},
                required_evidence=("observed_at",),
                observations={
                    "pool_enabled": obj.get("pool_enabled"),
                    "users": len(users),
                    "confirmed": sum(
                        1
                        for u in users.values()
                        if isinstance(u, dict) and u.get("state") == "CONFIRMED"
                    ),
                },
            )
        )
    elif isinstance(checks, list) and checks:
        audit = obj.get("audit") if isinstance(obj.get("audit"), dict) else {}
        by_name = {c.get("assertion"): c for c in checks if isinstance(c, dict)}
        baseline = obj.get("baseline")
        baseline_valid = (
            obj["mode"] == "verify-revoked"
            and isinstance(baseline, dict)
            and baseline.get("case") == "F01"
            and baseline.get("mode") == "verify"
            and baseline.get("status") == "passed"
            and all(
                isinstance(obj.get(key), str)
                and obj[key]
                and baseline.get(key) == obj[key]
                for key in ("runtime_id", "target_sha256", "allowed_token_sha256")
            )
        )
        same_round_recorded = (
            obj["mode"] == "verify-revoked" and "same_round_allowed" in obj
        )
        if same_round_recorded and obj.get("same_round_allowed") is not True:
            by_name.pop("authorized_user", None)
        if (
            not same_round_recorded
            and "authorized_user" not in by_name
            and baseline_valid
        ):
            previous = [
                c
                for c in baseline.get("checks") or []
                if isinstance(c, dict)
                and c.get("assertion") == "authorized_user"
                and c.get("behavior_passed") is True
                and c.get("token_valid_at_response") is True
            ]
            if len(previous) == 1:
                by_name["authorized_user"] = previous[0]
        facts = {}
        for assertion_id, name in F01_CHECKS.items():
            fact = _f01_check_fact(by_name.get(name), audit, obj.get("runtime_id"))
            if (
                fact is None
                and obj["mode"] == "verify-revoked"
                and name == "authorized_user"
            ):
                fact = _blocked(
                    "本轮没有同一 Token 的已授权调用（撤权前探针 HTTP "
                    f"{obj.get('pre_revocation_http', UNKNOWN)}）；先启动 verify-revoked 再执行撤权保存计划",
                    "F01_SAME_ROUND_ALLOWED_MISSING",
                )
            elif fact is None:
                other = (
                    "撤权复验（verify-revoked）"
                    if name == "authorized_user_revoked"
                    else "首次 verify"
                )
                fact = _blocked(f"本次 {obj['mode']} 未执行该探针，由{other}产生")
            facts[assertion_id] = fact
        results = []
        for result in _acceptance.evaluate_contract(contract, facts, provisioned_by):
            if (
                obj["mode"] == "verify"
                and status == "passed"
                and result["assertion_id"] == "userpool.revoked-user"
            ):
                result = _report.make_assertion(
                    result["assertion_id"],
                    "not_applicable",
                    origin="contract",
                    note="撤权断言由后续 verify-revoked 验证",
                )
            check = by_name.get(F01_CHECKS.get(result["assertion_id"]))
            # A layer mismatch stays blocked (F01_DENIAL_LAYER_MISMATCH), not a missing control.
            if (
                isinstance(check, dict)
                and check.get("behavior_passed") is False
                and not (
                    result.get("code") == "VERIFY_DENIAL_LAYER_MISMATCH"
                    and check.get("token_valid_at_response") is True
                )
            ):
                result = _cap(result, "failed")
            results.append(result)
        results = _acceptance.apply_positive_twins(
            contract, results
        )  # a capped twin no longer backs a denial
        denied = [
            c
            for c in checks
            if isinstance(c, dict) and c.get("http_status") in (401, 403)
        ]
        audit_valid = bool(denied) and all(
            _f01_audit_id(audit, c, obj.get("runtime_id")) for c in denied
        )
        extras.append(
            _report.make_assertion(
                "f01.denial-audit-readback",
                "passed" if audit_valid else "blocked",
                origin="scenario",
                code=audit.get("code"),
                observations={"events": len(audit.get("events") or [])},
                blocked_by=None
                if audit_valid
                else f"拒绝审计未完成关联（{audit.get('code') or UNKNOWN}）",
            )
        )
        from .f01_readback import validated_receipt

        deployment = obj.get("no_public_bypass")
        deployment_valid = validated_receipt(deployment, obj.get("runtime_id"))
        evidence = (
            {
                "observed_at": deployment["observed_at"],
                "request_id": deployment["request_ids"][0],
                "resource_ids": [
                    deployment["runtime_id"],
                    deployment["gateway_instance_id"],
                    deployment["binding_id"],
                ],
            }
            if deployment_valid
            else {}
        )
        extras.append(
            _report.make_assertion(
                "f01.no-public-bypass",
                "passed" if deployment_valid else "blocked",
                origin="scenario",
                evidence=evidence,
                required_evidence=("observed_at", "request_id", "resource_ids"),
                observations={"runtime_count": 1, "public_endpoint_count": 1}
                if deployment_valid
                else {},
                blocked_by=None
                if deployment_valid
                else "缺少完整且绑定当前 Runtime 的公开入口读回",
            )
        )
        if status != "passed":
            extras.append(
                _report.make_assertion(
                    "f01.stage2-result",
                    status,
                    origin="scenario",
                    code=obj.get("code"),
                    blocked_by="F01 入口尚未通过" if status == "blocked" else None,
                )
            )
    else:
        results = _all_blocked(
            contract, provisioned_by, obj.get("code") or UNKNOWN, "F01 "
        )
    return _report.new_report(
        subject_id="F01",
        run_id=run_id or UNKNOWN,
        provisioned_by=provisioned_by,
        assertions=results + extras,
        contract=contract.label,
        cleanup={
            "responsibility": "customer",
            "retained": True,
            "command": "python3 deploy.py f01 --mode destroy",
        },
        known_limitations=[
            "资源由客户自行运行 Terraform 管理，验证入口只读，不自动清理",
            "公开入口读回只覆盖当前 delivery-run 的 AgentKit Runtime 资源图",
        ],
        source={
            "adapter": "adapt_f01",
            "schema_version": 1,
            "mode": obj["mode"],
            "stage": obj.get("stage"),
            "status": status,
            "code": obj.get("code"),
            "scope": obj.get("scope"),
        },
        generated_at=generated_at,
    )
