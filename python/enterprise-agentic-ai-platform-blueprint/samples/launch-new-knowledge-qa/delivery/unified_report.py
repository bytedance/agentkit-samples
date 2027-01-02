"""Map an S04 ``delivery-report.json`` (``s04-delivery/v1``) to ``delivery-report/v1``.

Read-only and pure over the already-built S04 report. Only checks that the
S04 report proves with evidence fields become ``passed``; everything else is
``blocked`` or ``unknown`` with the missing piece named. The original report
and its files are never changed here.
"""

from pathlib import Path
import sys

sys.path.insert(
    1, str(Path(__file__).resolve().parents[3])
)  # repository root: shared `engine` package

from engine.verify import acceptance as _acceptance  # noqa: E402
from engine.verify import report as _report  # noqa: E402
from engine.verify import report_adapters as _report_adapters  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CASE = ROOT / "case.yaml"
FILENAME = "delivery-report.v1.json"


def _blocked(reason, code=None):
    return {"blocked_by": reason, **({"code": code} if code else {})}


def _unknown(reason, code=None):
    return {"unknown": reason, **({"code": code} if code else {})}


def _call(row):
    """Evidence fields one S04 request row actually carries."""
    return {
        "request_id": row.get("request_receipt"),
        "trace_id": row.get("trace_id"),
        "observed_at": row.get("started_at"),
    }


def _requests(acceptance):
    if acceptance.get("status") != "passed":
        return {}
    rows = acceptance.get("requests")
    if isinstance(rows, dict):
        return rows
    if acceptance.get(
        "schemaVersion"
    ) != "s04-openviking-evidence/v1" or not isinstance(rows, list):
        return {}
    labels = {"faq": "write", "session_read": "resume", "unknown": "unknown_question"}
    expected = {"write": 200, "resume": 200, "denied": 403, "missing": 404}
    normalized = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(step := row.get("step"), str):
            continue
        key = labels.get(step, step)
        normalized[key] = {
            **row,
            "http": row.get("status"),
            "request_receipt": row.get("request_id"),
            "expected_http": key in expected and row.get("status") == expected[key],
        }
    return normalized


def _facts(report, *, destroy_receipt=None):
    code = report.get("code") or "UNKNOWN"
    acceptance = (
        report.get("acceptance") if isinstance(report.get("acceptance"), dict) else {}
    )
    requests = _requests(acceptance)
    missing = f"S04 验收未完成（{code}），原结果没有逐请求证据"
    facts = {}
    observed_at = None
    if requests:
        write, anonymous, unknown = (
            requests.get(k) or {} for k in ("write", "anonymous", "unknown_question")
        )
        observed_at = write.get("started_at")
        facts["agent.endpoint-reachable"] = {
            "observation": {"status": write.get("http")},
            "evidence": _call(write),
            "note": "S04 以员工 A 的知识检索与会话写入请求作为入口可达证据；共享网关可能不返回请求号",
        }
        facts["telemetry.trace-queryable"] = (
            {
                "observation": {"traceId": write.get("trace_id"), "found": True},
                "evidence": {
                    "trace_id": write.get("trace_id"),
                    "observed_at": write.get("started_at"),
                },
                "note": "APMPlus 已按同一 trace_id 关联",
            }
            if isinstance(write.get("apmplus"), dict) or write.get("list_span_receipt")
            else _blocked("原结果没有平台 Trace 关联记录")
        )
        # hosted_verify only returns status=passed after it enforced output.status == "answered".
        facts["agent.sample-task"] = {
            "observation": {
                "status": write.get("http"),
                "output": {"status": "answered"},
            },
            "evidence": {
                "trace_id": write.get("trace_id"),
                "observed_at": write.get("started_at"),
            },
            "note": "响应体未落盘；答疑状态由验收器在通过前校验",
        }
        facts["access.denies-unauthorized"] = {
            "observation": {"status": anonymous.get("http")},
            "evidence": {
                "request_id": anonymous.get("request_receipt"),
                "observed_at": anonymous.get("started_at"),
            },
            "note": "匿名调用的实测 HTTP 状态；原结果没有审计记录 ID",
        }
        source_id = acceptance.get("knowledge_source_id")
        facts["faq.answer-with-source"] = (
            {
                "observation": {
                    "status": write.get("http"),
                    "output": {"source": {"id": source_id}},
                },
                "evidence": _call(write),
                "note": "验收器已核对答案、来源条目及语料子树",
            }
            if source_id and acceptance.get("knowledge_source")
            else _unknown("原结果未记录已验证的来源条目")
        )
        facts["faq.unknown-needs-human"] = (
            {
                "observation": {
                    "status": unknown.get("http"),
                    "output": {"status": "needs_human"},
                },
                "evidence": _call(unknown),
                "note": "needs_human 且无来源由验收器强制校验",
            }
            if unknown.get("needs_human_without_source") is True
            else _blocked("原结果没有未知问题兜底结论")
        )
    else:
        for aid in (
            "agent.endpoint-reachable",
            "telemetry.trace-queryable",
            "agent.sample-task",
            "access.denies-unauthorized",
            "faq.answer-with-source",
            "faq.unknown-needs-human",
        ):
            facts[aid] = _blocked(missing, report.get("code"))
    stages = report.get("stage_durations")
    names = [s.get("name") for s in stages or [] if isinstance(s, dict)]
    facts["delivery.ready-within"] = (
        {
            "observation": {"stage_durations": stages},
            "evidence": {"stage_durations": stages},
            "note": "本次进程内分段耗时；分次执行（先 plan 后批准 deploy）时只含本次进程",
        }
        if report.get("status") == "passed" and "acceptance" in names
        else _blocked("原结果没有完整的分段耗时（验收未完成）")
    )
    plan = report.get("convergence_plan")
    facts["terraform.reapply-no-change"] = (
        {
            "observation": {"changes": 0},
            "evidence": {
                "plan_summary": {"plan_sha256": plan.get("sha256"), "changes": 0},
                "observed_at": plan.get("observed_at"),
            },
        }
        if report.get("convergence") == "zero-changes" and isinstance(plan, dict)
        else _blocked("原结果没有零变更计划结论")
    )
    facts["terraform.destroy-keeps-referenced"] = (
        _report_adapters._destroy_fact(
            destroy_receipt,
            observed_at,
            "本次交付未执行销毁；--mode destroy 的保留与残留结论见 destroy-receipt.json",
        )
        if isinstance(destroy_receipt, dict)
        else _blocked(
            "本次交付未执行销毁；--mode destroy 的保留与残留结论见 destroy-receipt.json"
        )
    )
    key_fact, key_na = _report_adapters.consumer_key_revocation_for_receipt(
        destroy_receipt,
        observed_at,
        "本次交付未执行销毁；模型网关 Consumer API Key 吊销读回见 destroy-receipt.json",
    )
    facts["credential.model-gateway-key-revoked"] = key_fact
    facts["credential.runtime-inbound-key-reclaimed"] = _blocked(
        "S04 Runtime 使用 UserPool JWT，不创建 KeyAuth 入站 API Key"
    )
    facts["attribution.tags-present"] = _blocked(
        "原结果未记录资源标签读回；计划校验的标签含 blueprint/blueprint-version/delivery-run，真实环境尚未读回"
    )
    return facts, key_na


def _scenario(report):
    acceptance = (
        report.get("acceptance") if isinstance(report.get("acceptance"), dict) else {}
    )
    requests = _requests(acceptance)
    items = []
    for aid, key, note in (
        (
            "s04.session-cross-instance-resume",
            "resume",
            "同主体在另一 Runtime 实例续读会话",
        ),
        ("s04.cross-subject-denied", "denied", "员工 B 读取员工 A 的会话被应用拒绝"),
        ("s04.unknown-session", "missing", "未知会话返回 session_not_found"),
    ):
        row = requests.get(key)
        if isinstance(row, dict) and row.get("expected_http") is True:
            items.append(
                _report.make_assertion(
                    aid,
                    "passed",
                    origin="scenario",
                    required_evidence=("trace_id", "observed_at"),
                    evidence=_call(row),
                    observations={"http_status": row.get("http")},
                    note=note,
                )
            )
        else:
            items.append(
                _report.make_assertion(
                    aid,
                    "blocked",
                    origin="scenario",
                    code=report.get("code"),
                    blocked_by=f"原结果没有该检查的通过记录（{report.get('code') or 'UNKNOWN'}）",
                    note=note,
                )
            )
    return items


def build(
    report,
    *,
    mode,
    runtimes=None,
    generated_at=None,
    contract=None,
    destroy_receipt=None,
):
    """Return a validated ``delivery-report/v1`` dict for one S04 delivery report."""
    contract = contract or _acceptance.load_case_acceptance(CASE)
    provisioned = report.get("provisionedBy")
    if provisioned not in _report.PROVISIONED_BY:
        provisioned = "external" if mode == "verify" else "terraform"
    facts, key_na = _facts(report, destroy_receipt=destroy_receipt)
    results = _report_adapters.apply_key_revocation_na(
        _acceptance.evaluate_contract(contract, facts, provisioned), provisioned, key_na
    )
    results = [
        _report.make_assertion(
            "credential.runtime-inbound-key-reclaimed",
            "not_applicable",
            verifier="identity-inbound-key-reclaimed",
            required_evidence=("resource_ids", "request_id", "observed_at"),
            observations={"inbound_auth_type": "CustomJwt"},
            note="S04 Runtime 采用 UserPool CustomJwtAuthorizer（非 KeyAuth），不生成入站 API Key",
        )
        if item["assertion_id"] == "credential.runtime-inbound-key-reclaimed"
        else item
        for item in results
    ]
    resources = []
    if report.get("status") == "passed" and isinstance(runtimes, dict):
        ownership = "created" if provisioned == "terraform" else "unknown"
        for node in ("writer", "reader"):
            rid = (runtimes.get(node) or {}).get("id")
            if isinstance(rid, str) and rid:
                resources.append({"id": rid, "kind": "runtime", "ownership": ownership})
    limitations = [x for x in report.get("limitations") or [] if isinstance(x, str)]
    return _report.new_report(
        subject_id="S04",
        run_id=report.get("run_id") or _report.UNKNOWN,
        provisioned_by=provisioned,
        assertions=results + _scenario(report),
        provider_sha256=report.get("provider_sha256"),
        contract=contract.label,
        resources=resources,
        stage_durations=report.get("stage_durations") or (),
        cleanup={
            "responsibility": "customer",
            "retained": True,
            "command": "python3 deploy.py s04 --mode destroy --run-dir <运行目录>（先预览，再加 --yes --plan-approval <预览摘要>）",
        },
        known_limitations=limitations,
        source={
            "adapter": "s04-unified-report",
            "schema_version": report.get("schema_version"),
            "mode": mode,
            "status": report.get("status"),
            "code": report.get("code"),
        },
        generated_at=generated_at,
    )


def write(directory, report, *, mode, runtimes=None):
    return _report.write_report(
        Path(directory) / FILENAME, build(report, mode=mode, runtimes=runtimes)
    )
