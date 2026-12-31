"""Acceptance contract loader and verifier registry.

Loads ``AcceptanceContract`` documents (docs/blueprint-contract.md section 4),
rejects unregistered verifiers and anything that looks like an executable
script, and evaluates assertions against *observed facts* supplied by the
caller.

Verifiers are pure functions. They never open a socket, start a process or
call Terraform: the caller collects facts (HTTP status, trace query result,
plan summary, ...) and passes them in. This keeps contract evaluation
reproducible and keeps the "Terraform is the only writer" rule intact.

Facts protocol, one entry per assertion id::

    {"observation": {...}, "evidence": {...}}   # collected
    {"blocked_by": "...", "code": "..."}         # could not be collected
    {"unknown": "...", "code": "..."}            # not attempted / undecidable

``evidence`` uses the field names of ``evidence.require`` (``request_id``,
``trace_id``, ``audit_id``, ``plan_summary``, ``resource_ids``,
``observed_at``, ``stage_durations``, ``compared_cases``).

An assertion may name a positive ``twin``; ``denied`` assertions must. After
evaluation, a twin-bearing assertion only keeps ``passed`` when its twin
passed in the same evaluation (``apply_positive_twins``), so an environment
that rejects everything cannot make every denial pass.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from pathlib import Path

try:  # package import (engine.verify.acceptance) or flat import from engine/
    from . import report as _report
except ImportError:  # pragma: no cover - exercised only when imported flat
    import report as _report  # type: ignore[no-redef]

API_VERSION = "agentinfra.example/v1alpha1"
KIND = "AcceptanceContract"
SUITE_TYPES = ("smoke", "scenario", "negative")
APPLIES_TO = ("terraform", "manual")
OPERATORS = ("equals", "exists", "less_or_equal", "denied", "matches")
UNITS = {"seconds": 1.0, "milliseconds": 0.001}
# Declared denial layer -> the only HTTP status that proves it.
DENIAL_LAYERS = {"authentication": 401, "authorization": 403}
DENIAL_HTTP = tuple(DENIAL_LAYERS.values())

# Model Gateway Consumer API Key (gck-): control plane (Get/DeleteGatewayConsumerApiKey)
# and data plane (InnerGetModelGatewayConsumer) query the same gateway_consumer_api_keys
# table (`deleted_at IS NULL`), bounded by a 30s data-plane Redis cache TTL.
MODEL_GATEWAY_KEY_ID = re.compile(r"gck-[A-Za-z0-9-]+")
MODEL_GATEWAY_KEY_ABSENCE = (
    ("GetGatewayConsumerApiKey", "ResourceNotFound.GatewayConsumerApiKey"),
    ("CloudControl.GetResource", "NotFound"),
    ("GetResource", "NotFound"),
)
MODEL_GATEWAY_KEY_CACHE_TTL_SECONDS = 30

# KeyAuth Runtime inbound API Key (CRED-02): managed by appo via customer STS
# on native Identity (`service=id`, `version=2025-10-30`) with InstanceId=<RuntimeId>.
RUNTIME_ID_PATTERN = re.compile(r"r-[A-Za-z0-9-]+")
INBOUND_AUTH_CONFIG_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{1,127}")
IDENTITY_INBOUND_AUTH_SERVICE = "id"
IDENTITY_INBOUND_AUTH_VERSION = "2025-10-30"
IDENTITY_INBOUND_AUTH_ABSENT_CODES = frozenset(
    {
        "NotFound",
        "ResourceNotFound.InboundAuthConfig",
        "InboundAuthConfigNotFound",
    }
)

_TOP_KEYS = {"apiVersion", "kind", "metadata", "spec"}
_METADATA_KEYS = {"name", "version"}
_SPEC_KEYS = {"suites", "faultInjections"}
_SUITE_KEYS = {"type", "appliesTo", "assertions"}
_ASSERTION_KEYS = {"id", "verifier", "input", "expected", "evidence", "twin"}
_EXPECTED_KEYS = {"operator", "path", "value", "unit"}
_EVIDENCE_KEYS = {"require"}

# Contracts must not carry executable content (docs/blueprint-contract.md section 4).
_EXECUTABLE_KEYS = {
    "shell",
    "sh",
    "bash",
    "zsh",
    "powershell",
    "pwsh",
    "script",
    "scripts",
    "command",
    "commands",
    "cmd",
    "exec",
    "execute",
    "python",
    "py",
    "javascript",
    "js",
    "node",
    "eval",
    "entrypoint",
    "run",
    "hook",
    "hooks",
}
_EXECUTABLE_VALUE = re.compile(
    r"^\s*(?:#!|(?:shell|sh|bash|zsh|python|py|js|node|cmd|exec|script):)", re.I
)
_ID = re.compile(r"[a-z0-9][a-z0-9-]*(?:\.[a-z0-9][a-z0-9-]*)+")
_PATH = re.compile(r"\$(?:\.[A-Za-z_][A-Za-z0-9_-]*(?:\[\d+\])*)*")
_PATH_TOKEN = re.compile(r"\.([A-Za-z_][A-Za-z0-9_-]*)|\[(\d+)\]")
_E_COMMENT = re.compile(r"^\s*-\s*id:\s*([A-Za-z0-9_.-]+)\s*#\s*(E\d{2})\b")

_MISSING = object()


class ContractError(ValueError):
    """Contract or facts validation failure with a stable code."""

    def __init__(self, code, detail=""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


@dataclass(frozen=True)
class Assertion:
    id: str
    verifier: str
    suite: str
    applies_to: str | None
    expected: dict
    evidence_require: tuple
    input: dict = field(default_factory=dict)
    evidence_id: str | None = None
    twin: str | None = None


@dataclass(frozen=True)
class AcceptanceContract:
    name: str
    version: str | None
    assertions: tuple

    def assertion(self, assertion_id):
        for item in self.assertions:
            if item.id == assertion_id:
                return item
        raise KeyError(assertion_id)

    @property
    def label(self):
        return f"{self.name}@{self.version}" if self.version else self.name


# --------------------------------------------------------------------------
# Registry
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Verifier:
    name: str
    function: object
    operators: tuple
    terraform_only: bool = False
    description: str = ""


_REGISTRY: dict = {}


def register(name, *, operators, terraform_only=False, description=""):
    """Register a reviewed verifier. Names are unique; re-registration fails."""

    def wrap(function):
        if name in _REGISTRY:
            raise ContractError("VERIFIER_ALREADY_REGISTERED", name)
        _REGISTRY[name] = Verifier(
            name, function, tuple(operators), terraform_only, description
        )
        return function

    return wrap


def registry():
    return dict(_REGISTRY)


# --------------------------------------------------------------------------
# Paths and operators
# --------------------------------------------------------------------------


def resolve_path(obj, path):
    """Resolve the ``$.a.b[0]`` subset used by contracts. Returns ``_MISSING``."""
    if not _PATH.fullmatch(path or ""):
        raise ContractError("CONTRACT_PATH_INVALID", repr(path))
    current = obj
    for key, index in _PATH_TOKEN.findall(path[1:]):
        if key:
            if not isinstance(current, dict) or key not in current:
                return _MISSING
            current = current[key]
        else:
            i = int(index)
            if not isinstance(current, list) or i >= len(current):
                return _MISSING
            current = current[i]
    return current


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def apply_operator(expected, observation, *, value_override=_MISSING):
    """Return ``(status, observed_value, note)`` for a generic operator."""
    op = expected["operator"]
    path = expected.get("path")
    observed = (
        value_override
        if value_override is not _MISSING
        else (resolve_path(observation, path) if path else _MISSING)
    )
    if op == "exists":
        if (
            observed is _MISSING
            or observed is None
            or observed == ""
            or observed == []
            or observed == {}
        ):
            return "failed", None, f"{path} 不存在"
        return "passed", observed, None
    if observed is _MISSING:
        return "blocked", None, f"观测事实缺少 {path or '比较值'}"
    if op == "equals":
        value = expected["value"]
        # Keep True/1 and False/0 distinct.
        ok = (
            observed is value
            if isinstance(observed, bool) or isinstance(value, bool)
            else observed == value
        )
        return ("passed" if ok else "failed"), observed, None
    if op == "less_or_equal":
        if not _number(observed):
            return "blocked", None, "比较值不是数字"
        limit = (
            expected["value"] * UNITS[expected.get("unit", "seconds")]
            if expected.get("unit")
            else expected["value"]
        )
        return ("passed" if observed <= limit else "failed"), observed, None
    if op == "matches":
        if not isinstance(observed, (str, int, float)) or isinstance(observed, bool):
            return "failed", None, "比较值不是文本"
        ok = re.fullmatch(str(expected["value"]), str(observed)) is not None
        return ("passed" if ok else "failed"), observed, None
    raise ContractError("CONTRACT_OPERATOR_UNSUPPORTED", op)


def _flat(name, value):
    return (
        {name: value}
        if isinstance(value, (str, int, float, bool)) or value is None
        else {}
    )


# --------------------------------------------------------------------------
# Verifiers: pure functions (assertion, observation) -> (status, observations, note)
# A verifier may append a fourth element, a stable code for its own verdict.
# --------------------------------------------------------------------------


def _http_status(observation):
    status = observation.get("status", _MISSING)
    if _number(status) and int(status) == status and 100 <= status <= 599:
        return int(status)
    return None


@register(
    "http-invoke",
    operators=("equals", "exists", "matches", "less_or_equal"),
    description="调用入口的返回（HTTP 状态、响应字段）满足 expected",
)
def verify_http_invoke(assertion, observation):
    status_code = _http_status(observation)
    if status_code is None:
        return "blocked", {}, "观测事实缺少实测 HTTP 状态"
    status, observed, note = apply_operator(assertion.expected, observation)
    return status, {"http_status": status_code} | _flat("observed", observed), note


@register(
    "observed-match",
    operators=("equals",),
    description="核对只读探针按能力契约产生的机器可读事实",
)
def verify_observed_match(assertion, observation):
    status, observed, note = apply_operator(assertion.expected, observation)
    return status, _flat("observed", observed), note


@register(
    "trace-exists",
    operators=("exists", "equals", "matches"),
    description="用调用返回的 traceId 在观测系统查询到 Trace",
)
def verify_trace_exists(assertion, observation):
    found = observation.get("found", _MISSING)
    if found is _MISSING or not isinstance(found, bool):
        return "blocked", {}, "观测事实缺少 Trace 查询结果（found）"
    if found is False:
        return "failed", {"found": False}, "观测系统未查到该 traceId"
    status, observed, note = apply_operator(assertion.expected, observation)
    return status, {"found": True} | _flat("observed", observed), note


def _total_seconds(stages):
    if not isinstance(stages, list) or not stages:
        return None
    total = 0.0
    for stage in stages:
        if (
            not isinstance(stage, dict)
            or not _number(stage.get("duration_ms"))
            or stage["duration_ms"] < 0
        ):
            return None
        try:
            total += stage["duration_ms"]
        except OverflowError:
            return None
    return total / 1000.0 if math.isfinite(total) else None


@register(
    "stage-duration",
    operators=("less_or_equal",),
    description="分段耗时（stage_durations 的 duration_ms 之和）不超过阈值",
)
def verify_stage_duration(assertion, observation):
    total = _total_seconds(observation.get("stage_durations"))
    if total is None:
        return "blocked", {}, "观测事实缺少有效的分段耗时"
    status, _, note = apply_operator(
        assertion.expected, observation, value_override=total
    )
    return status, {"total_seconds": round(total, 3)}, note


@register(
    "gateway-denial",
    operators=("denied",),
    description="入口在声明的层次拒绝调用（authentication=401，authorization=403），并有审计记录",
)
def verify_gateway_denial(assertion, observation):
    layer = assertion.expected.get("value")
    status_code = _http_status(observation)
    if status_code is None:
        # A literal `denied: true` is not a measurement.
        return "blocked", {}, "反向断言需要实测的 HTTP 状态，不接受写死的布尔值"
    observed = {"http_status": status_code, "expected_layer": layer}
    if status_code == DENIAL_LAYERS.get(layer):
        return "passed", observed, None
    if 200 <= status_code < 400:
        return "failed", observed, f"调用没有被拒绝（实测 {status_code}），控制缺失"
    if status_code in DENIAL_HTTP:
        note = (
            "期望授权层拒绝（403），实测 401：认证层拒绝不能证明授权，测试身份可能无效"
            if layer == "authorization"
            else "期望认证层拒绝（401），实测 403：该拒绝来自授权层，不能证明入口按凭据拒绝"
        )
        return "blocked", observed, note, "VERIFY_DENIAL_LAYER_MISMATCH"
    return (
        "blocked",
        observed,
        f"实测 {status_code} 不是拒绝证据：404、参数校验、冲突、限流和 5xx 都可能与鉴权无关",
        "VERIFY_DENIAL_NOT_PROVEN",
    )


@register(
    "replay-compare",
    operators=("equals", "less_or_equal"),
    description="对迁入前后两个入口回放同一批请求并对比（S02）",
)
def verify_replay_compare(assertion, observation):
    if observation.get("rules_defined") is False:
        return "unknown", {}, "没有对比规则，只报告差异，不判定通过"
    cases = observation.get("compared_cases")
    if not (isinstance(cases, int) and not isinstance(cases, bool) and cases > 0):
        return "blocked", {}, "没有实际对比的用例"
    status, observed, note = apply_operator(assertion.expected, observation)
    return status, {"compared_cases": cases} | _flat("observed", observed), note


@register(
    "tf-plan-empty",
    operators=("equals",),
    terraform_only=True,
    description="执行后再做一次计划，确认无变更（E05）",
)
def verify_tf_plan_empty(assertion, observation):
    status, observed, note = apply_operator(assertion.expected, observation)
    return status, _flat("observed", observed), note


@register(
    "tf-destroy-excludes-referenced",
    operators=("equals",),
    terraform_only=True,
    description="销毁计划里不包含引用的资源（E07）",
)
def verify_tf_destroy_excludes_referenced(assertion, observation):
    status, observed, note = apply_operator(assertion.expected, observation)
    return status, _flat("observed", observed), note


@register(
    "tags-present",
    operators=("exists", "equals", "matches"),
    terraform_only=True,
    description="蓝图创建的资源带有归因标签（E15）",
)
def verify_tags_present(assertion, observation):
    if not isinstance(observation.get("tags"), dict):
        return "blocked", {}, "观测事实缺少资源标签"
    status, observed, note = apply_operator(assertion.expected, observation)
    return status, _flat("observed", observed), note


@register(
    "model-gateway-key-revoked",
    operators=("equals",),
    description="模型网关 Consumer API Key 删除后经精确读回 404 确认已吊销（控制面与数据面查同表，数据面缓存 TTL 30 秒）",
)
def verify_model_gateway_key_revoked(assertion, observation):
    key_id = observation.get("consumer_api_key_id")
    if not isinstance(key_id, str) or not MODEL_GATEWAY_KEY_ID.fullmatch(key_id):
        return (
            "blocked",
            {},
            "观测事实缺少有效的模型网关 Consumer API Key ID（gck-…）；该规则仅适用于模型网关 Consumer API Key",
            "VERIFY_KEY_REVOCATION_NOT_PROVEN",
        )
    if observation.get("delete_confirmed") is not True:
        return (
            "blocked",
            {"consumer_api_key_id": key_id},
            "缺少模型网关控制面删除确认（DeleteGatewayConsumerApiKey 或受管销毁回执），不能仅凭读回判定已吊销",
            "VERIFY_KEY_DELETE_UNCONFIRMED",
        )
    raw_http = observation.get("readback_http", _MISSING)
    if raw_http is _MISSING:
        status_code = _http_status(observation)
    else:
        status_code = (
            int(raw_http)
            if _number(raw_http)
            and int(raw_http) == raw_http
            and 100 <= raw_http <= 599
            else None
        )
    operation = observation.get("readback_operation")
    code = observation.get("readback_code")
    observed = {
        "consumer_api_key_id": key_id,
        "delete_confirmed": True,
        "shared_backing_store": True,
        "data_plane_cache_ttl_seconds": MODEL_GATEWAY_KEY_CACHE_TTL_SECONDS,
    }
    if isinstance(operation, str) and operation:
        observed["readback_operation"] = operation
    if status_code is not None:
        observed["readback_http"] = status_code
    if isinstance(code, str) and code:
        observed["readback_code"] = code
    if status_code is None:
        return (
            "blocked",
            observed,
            "缺少独立只读读回的实测 HTTP 状态，不接受写死的 revoked=true",
            "VERIFY_EVIDENCE_MISSING",
        )
    if status_code == 200:
        observed["revoked"] = False
        return (
            "failed",
            observed,
            "独立读回仍返回 200，旧模型网关 Consumer API Key 仍存在，尚未吊销",
        )
    if status_code != 404 or (operation, code) not in MODEL_GATEWAY_KEY_ABSENCE:
        return (
            "blocked",
            observed,
            f"独立读回 {operation!r} 返回 HTTP {status_code} / {code!r}，不是模型网关 Consumer API Key 的资源特定 404 NotFound",
            "VERIFY_KEY_REVOCATION_NOT_PROVEN",
        )
    elapsed = observation.get("elapsed_seconds", _MISSING)
    if elapsed is _MISSING or elapsed is None:
        return (
            "blocked",
            observed,
            f"缺少删除完成到独立 404 读回的间隔 elapsed_seconds，无法确认模型网关数据面 {MODEL_GATEWAY_KEY_CACHE_TTL_SECONDS} 秒缓存窗口已过期",
            "VERIFY_EVIDENCE_MISSING",
        )
    if not _number(elapsed) or elapsed < 0:
        return (
            "blocked",
            observed,
            "删除与读回间隔 elapsed_seconds 无效，不能核对数据面缓存窗口",
            "VERIFY_KEY_REVOCATION_NOT_PROVEN",
        )
    observed["elapsed_seconds"] = round(float(elapsed), 3)
    observed["cache_window_elapsed"] = elapsed >= MODEL_GATEWAY_KEY_CACHE_TTL_SECONDS
    if elapsed < MODEL_GATEWAY_KEY_CACHE_TTL_SECONDS:
        return (
            "blocked",
            observed,
            f"删除与独立 404 读回仅间隔 {observed['elapsed_seconds']} 秒，未满模型网关数据面 {MODEL_GATEWAY_KEY_CACHE_TTL_SECONDS} 秒缓存 TTL 窗口，需满窗口后复核 404",
            "VERIFY_KEY_CACHE_WINDOW_UNELAPSED",
        )
    observed["revoked"] = True
    status, matched, note = apply_operator(
        assertion.expected, dict(observation, revoked=True)
    )
    if status == "passed" and not note:
        note = (
            "模型网关控制面删除且满数据面 30 秒缓存 TTL 窗口后独立读回返回资源特定 404 NotFound，与数据面 "
            "InnerGetModelGatewayConsumer 查询同一张 gateway_consumer_api_keys 表（deleted_at IS NULL），旧 Key 已吊销，无需重放明文"
        )
    return status, observed | _flat("observed", matched), note


@register(
    "identity-inbound-key-reclaimed",
    operators=("equals",),
    description="KeyAuth Runtime 删除后经同账号 CloudTrail 与 Identity ListInboundAuthConfigs（返回 0 且列表为空）及精确 GetInboundAuthConfig（404 NotFound）确认入站 API Key 已回收",
)
def verify_identity_inbound_key_reclaimed(assertion, observation):
    runtime_id = observation.get("runtime_id")
    if not isinstance(runtime_id, str) or not RUNTIME_ID_PATTERN.fullmatch(runtime_id):
        return (
            "blocked",
            {},
            "观测事实缺少有效的 Runtime ID（r-…）；该规则用于校验 KeyAuth Runtime 入站 API Key 回收",
            "VERIFY_INBOUND_KEY_RECLAIM_NOT_PROVEN",
        )
    auth_type = observation.get("auth_type", "ApiKey")
    if auth_type != "ApiKey":
        return (
            "blocked",
            {"runtime_id": runtime_id, "auth_type": auth_type},
            f"入站鉴权类型为 {auth_type!r}，不是 ApiKey；该规则仅校验 KeyAuth Runtime 入站 API Key",
            "VERIFY_INBOUND_KEY_RECLAIM_NOT_PROVEN",
        )

    observed = {
        "runtime_id": runtime_id,
        "auth_type": "ApiKey",
        "identity_service": IDENTITY_INBOUND_AUTH_SERVICE,
        "identity_version": IDENTITY_INBOUND_AUTH_VERSION,
    }
    ct_create = observation.get("cloudtrail_create_event_id")
    ct_delete = observation.get("cloudtrail_delete_event_id")
    has_ct_create = isinstance(ct_create, str) and bool(ct_create.strip())
    has_ct_delete = isinstance(ct_delete, str) and bool(ct_delete.strip())
    has_cloudtrail = has_ct_create and has_ct_delete
    if has_ct_create:
        observed["cloudtrail_create_event_id"] = ct_create.strip()
    if has_ct_delete:
        observed["cloudtrail_delete_event_id"] = ct_delete.strip()
    delete_confirmed = observation.get("delete_confirmed") is True
    observed["delete_confirmed"] = delete_confirmed or has_cloudtrail

    if has_cloudtrail and ct_create.strip() == ct_delete.strip():
        return (
            "blocked",
            observed,
            "同账号 CloudTrail CreateInboundAuthConfig 与 DeleteInboundAuthConfig 事件 ID 相同，不能证明两条独立事件",
            "VERIFY_INBOUND_KEY_DELETE_UNCONFIRMED",
        )
    if (has_ct_create != has_ct_delete) and not delete_confirmed:
        return (
            "blocked",
            observed,
            "同账号 CloudTrail 须同时命中 CreateInboundAuthConfig 与 DeleteInboundAuthConfig 事件，缺任一条不能确认同一把 Key 已回收",
            "VERIFY_INBOUND_KEY_DELETE_UNCONFIRMED",
        )
    if not (has_cloudtrail or delete_confirmed):
        return (
            "blocked",
            observed,
            "缺少同账号 CloudTrail Create/DeleteInboundAuthConfig 事件或受管销毁回执，不能仅凭列表查空判定已回收",
            "VERIFY_INBOUND_KEY_DELETE_UNCONFIRMED",
        )

    ct_delete_err = observation.get("cloudtrail_delete_error_code", _MISSING)
    if ct_delete_err not in (_MISSING, None, ""):
        return (
            "blocked",
            observed,
            f"CloudTrail DeleteInboundAuthConfig 包含错误码 {ct_delete_err!r}，删除未确认成功",
            "VERIFY_INBOUND_KEY_DELETE_UNCONFIRMED",
        )
    ct_same_acct = observation.get("cloudtrail_same_account", _MISSING)
    ct_create_acct = observation.get("cloudtrail_create_account_id", _MISSING)
    ct_delete_acct = observation.get("cloudtrail_delete_account_id", _MISSING)
    if ct_same_acct not in (_MISSING, None) and type(ct_same_acct) is not bool:
        return (
            "blocked",
            observed,
            "CloudTrail cloudtrail_same_account 字段必须为布尔值",
            "VERIFY_INBOUND_KEY_DELETE_UNCONFIRMED",
        )
    if ct_same_acct is False:
        return (
            "blocked",
            observed,
            "CloudTrail Create/DeleteInboundAuthConfig 不属于同一账号，拒绝关联",
            "VERIFY_INBOUND_KEY_DELETE_UNCONFIRMED",
        )
    has_acct_pair = (
        isinstance(ct_create_acct, str)
        and bool(ct_create_acct.strip())
        and isinstance(ct_delete_acct, str)
        and bool(ct_delete_acct.strip())
    )
    if ct_create_acct not in (_MISSING, None) or ct_delete_acct not in (_MISSING, None):
        if not has_acct_pair or ct_create_acct.strip() != ct_delete_acct.strip():
            return (
                "blocked",
                observed,
                "CloudTrail Create/DeleteInboundAuthConfig 账号标识不完整或不一致",
                "VERIFY_INBOUND_KEY_DELETE_UNCONFIRMED",
            )
    same_account_proven = (ct_same_acct is True) or (
        has_acct_pair and ct_create_acct.strip() == ct_delete_acct.strip()
    )
    if same_account_proven:
        observed["cloudtrail_same_account"] = True
    if has_cloudtrail and not delete_confirmed and not same_account_proven:
        return (
            "blocked",
            observed,
            "CloudTrail 审计模式须确认 Create/DeleteInboundAuthConfig 属于同一账号（cloudtrail_same_account=true 或一致的账号标识）",
            "VERIFY_INBOUND_KEY_DELETE_UNCONFIRMED",
        )

    ct_create_cid = observation.get("cloudtrail_create_config_id", _MISSING)
    ct_delete_cid = observation.get("cloudtrail_delete_config_id", _MISSING)
    if ct_create_cid not in (_MISSING, None) or ct_delete_cid not in (_MISSING, None):
        if (
            not isinstance(ct_create_cid, str)
            or not INBOUND_AUTH_CONFIG_ID.fullmatch(ct_create_cid)
            or not isinstance(ct_delete_cid, str)
            or not INBOUND_AUTH_CONFIG_ID.fullmatch(ct_delete_cid)
            or ct_create_cid != ct_delete_cid
        ):
            return (
                "blocked",
                observed,
                "CloudTrail Create/DeleteInboundAuthConfig 关联的 InboundAuthConfigId 缺失、无效或不一致",
                "VERIFY_INBOUND_KEY_DELETE_UNCONFIRMED",
            )
    elif has_cloudtrail and not delete_confirmed:
        return (
            "blocked",
            observed,
            "CloudTrail 审计模式须提供一致的 cloudtrail_create_config_id 与 cloudtrail_delete_config_id 以关联同一把入站 Key",
            "VERIFY_INBOUND_KEY_DELETE_UNCONFIRMED",
        )

    raw_list_http = observation.get("list_http", _MISSING)
    list_http = (
        int(raw_list_http)
        if raw_list_http is not _MISSING
        and _number(raw_list_http)
        and int(raw_list_http) == raw_list_http
        and 100 <= raw_list_http <= 599
        else None
    )
    if list_http is not None:
        observed["list_http"] = list_http
    if list_http is None:
        return (
            "blocked",
            observed,
            "缺少 Identity ListInboundAuthConfigs 的实测 HTTP 状态，不接受写死的 reclaimed=true",
            "VERIFY_EVIDENCE_MISSING",
        )
    if list_http != 200:
        return (
            "blocked",
            observed,
            f"Identity ListInboundAuthConfigs 返回 HTTP {list_http}，未能完成按 InstanceId 的列表查无",
            "VERIFY_INBOUND_KEY_RECLAIM_NOT_PROVEN",
        )

    total = observation.get("list_total_count", _MISSING)
    if total is _MISSING:
        return (
            "blocked",
            observed,
            "缺少 ListInboundAuthConfigs 的实测 TotalCount，无法确认列表查无",
            "VERIFY_EVIDENCE_MISSING",
        )
    if type(total) is not int or total < 0:
        return (
            "blocked",
            observed,
            f"ListInboundAuthConfigs 返回的 TotalCount={total!r} 无效",
            "VERIFY_INBOUND_KEY_RECLAIM_NOT_PROVEN",
        )
    observed["list_total_count"] = total

    items_empty = observation.get("list_items_empty", _MISSING)
    items_count = observation.get("list_items_count", _MISSING)
    if items_count is not _MISSING and (
        type(items_count) is not int or items_count < 0
    ):
        return (
            "blocked",
            observed,
            f"ListInboundAuthConfigs 返回的列表长度 {items_count!r} 无效",
            "VERIFY_INBOUND_KEY_RECLAIM_NOT_PROVEN",
        )
    if items_empty is not _MISSING and type(items_empty) is not bool:
        return (
            "blocked",
            observed,
            f"ListInboundAuthConfigs 的 list_items_empty={items_empty!r} 无效",
            "VERIFY_INBOUND_KEY_RECLAIM_NOT_PROVEN",
        )
    if items_empty is not _MISSING:
        observed["list_items_empty"] = items_empty
    if items_count is not _MISSING:
        observed["list_items_count"] = items_count

    if (
        total > 0
        or items_empty is False
        or (type(items_count) is int and items_count > 0)
    ):
        observed["reclaimed"] = False
        return (
            "failed",
            observed,
            "Identity ListInboundAuthConfigs 仍返回该 Runtime 的 ApiKey 入站配置，旧入站 API Key 尚未回收",
        )
    if items_empty is not True and items_count != 0:
        return (
            "blocked",
            observed,
            "缺少 ListInboundAuthConfigs 列表为空（InboundAuthConfigs=[]）的实测断言，不能仅凭 TotalCount 判定",
            "VERIFY_EVIDENCE_MISSING",
        )
    observed["list_items_empty"] = True

    config_id = observation.get("inbound_auth_config_id")
    has_config_id = config_id is not None and config_id != ""
    require_exact = (
        has_cloudtrail or bool(assertion.input.get("require_exact_id")) or has_config_id
    )
    if require_exact:
        if not isinstance(config_id, str) or not INBOUND_AUTH_CONFIG_ID.fullmatch(
            config_id
        ):
            return (
                "blocked",
                observed,
                "已要求精确 ID 核对或存在 CloudTrail 记录，但缺少有效的 InboundAuthConfigId",
                "VERIFY_INBOUND_KEY_RECLAIM_NOT_PROVEN",
            )
        if ct_create_cid not in (_MISSING, None) and ct_create_cid != config_id:
            return (
                "blocked",
                observed,
                "CloudTrail Create/DeleteInboundAuthConfig 关联的 InboundAuthConfigId 与精确读回目标不一致",
                "VERIFY_INBOUND_KEY_DELETE_UNCONFIRMED",
            )
        observed["inbound_auth_config_id"] = config_id
        raw_get_http = observation.get("get_http", _MISSING)
        get_http = (
            int(raw_get_http)
            if raw_get_http is not _MISSING
            and _number(raw_get_http)
            and int(raw_get_http) == raw_get_http
            and 100 <= raw_get_http <= 599
            else None
        )
        get_code = observation.get("get_code")
        if get_http is not None:
            observed["get_http"] = get_http
        if isinstance(get_code, str) and get_code:
            observed["get_code"] = get_code
        if get_http is None:
            return (
                "blocked",
                observed,
                "已取得 InboundAuthConfigId，但缺少 Identity GetInboundAuthConfig 的实测 HTTP 状态",
                "VERIFY_EVIDENCE_MISSING",
            )
        if get_http == 200:
            observed["reclaimed"] = False
            return (
                "failed",
                observed,
                "Identity GetInboundAuthConfig 仍返回 200，精确 ID 对应的入站 API Key 仍存在，尚未回收",
            )
        if get_http != 404 or get_code not in IDENTITY_INBOUND_AUTH_ABSENT_CODES:
            return (
                "blocked",
                observed,
                f"Identity GetInboundAuthConfig 返回 HTTP {get_http} / {get_code!r}，不是可核对的 404 NotFound",
                "VERIFY_INBOUND_KEY_RECLAIM_NOT_PROVEN",
            )
        observed["get_verified_absent"] = True
    else:
        observed["get_verified_absent"] = False

    observed["reclaimed"] = True
    status, matched, note = apply_operator(
        assertion.expected, dict(observation, reclaimed=True)
    )
    if status == "passed" and not note:
        if observed["get_verified_absent"]:
            note = (
                "同账号删除确认与 Identity ListInboundAuthConfigs（TotalCount=0 且列表为空）"
                "及精确 ID GetInboundAuthConfig（HTTP 404 NotFound）全部核对通过，入站 API Key 已回收"
            )
        else:
            note = (
                "受管销毁确认且 Identity ListInboundAuthConfigs（InstanceId=RuntimeId, AuthType=ApiKey）"
                "返回 TotalCount=0 且列表为空，入站 API Key 已查无"
            )
    return status, observed | _flat("observed", matched), note


# --------------------------------------------------------------------------
# Loading
# --------------------------------------------------------------------------


def _require(condition, code, detail=""):
    if not condition:
        raise ContractError(code, detail)


def _keys(obj, allowed, where):
    _require(
        isinstance(obj, dict), "CONTRACT_FIELD_INVALID", f"{where} must be a mapping"
    )
    unknown = set(obj) - allowed
    _require(
        not unknown, "CONTRACT_FIELD_UNKNOWN", f"{where}: {sorted(map(str, unknown))}"
    )


def _reject_executable(obj, where="$"):
    if isinstance(obj, dict):
        for key, value in obj.items():
            _require(
                not (isinstance(key, str) and key.lower() in _EXECUTABLE_KEYS),
                "CONTRACT_EXECUTABLE_FORBIDDEN",
                f"{where}.{key}",
            )
            _reject_executable(value, f"{where}.{key}")
    elif isinstance(obj, list):
        for index, value in enumerate(obj):
            _reject_executable(value, f"{where}[{index}]")
    elif isinstance(obj, str):
        _require(
            not _EXECUTABLE_VALUE.match(obj), "CONTRACT_EXECUTABLE_FORBIDDEN", where
        )


def evidence_ids_from_comments(text):
    """Map assertion id -> E number from ``- id: x   # Exx`` comments.

    The current contracts carry the E number only in YAML comments; there is
    no machine-readable field for it.
    """
    mapping = {}
    for line in text.splitlines():
        match = _E_COMMENT.match(line)
        if match:
            mapping[match.group(1)] = match.group(2)
    return mapping


def _check_expected(expected, verifier, where):
    _keys(expected, _EXPECTED_KEYS, where + ".expected")
    op = expected.get("operator")
    _require(op in OPERATORS, "CONTRACT_OPERATOR_UNSUPPORTED", f"{where}: {op!r}")
    _require(
        op in verifier.operators,
        "CONTRACT_OPERATOR_UNSUPPORTED",
        f"{where}: {op} is not supported by {verifier.name}",
    )
    if "path" in expected:
        _require(
            isinstance(expected["path"], str) and _PATH.fullmatch(expected["path"]),
            "CONTRACT_PATH_INVALID",
            f"{where}: {expected.get('path')!r}",
        )
    if op in ("equals", "exists", "matches"):
        _require(
            "path" in expected, "CONTRACT_FIELD_INVALID", f"{where}: {op} requires path"
        )
    if op in ("equals", "less_or_equal", "matches"):
        _require(
            "value" in expected,
            "CONTRACT_FIELD_INVALID",
            f"{where}: {op} requires value",
        )
    if op == "less_or_equal":
        _require(
            _number(expected["value"]),
            "CONTRACT_FIELD_INVALID",
            f"{where}: value must be a number",
        )
    if op == "matches":
        _require(
            isinstance(expected["value"], str),
            "CONTRACT_FIELD_INVALID",
            f"{where}: pattern must be text",
        )
        try:
            re.compile(expected["value"])
        except re.error:
            raise ContractError(
                "CONTRACT_FIELD_INVALID", f"{where}: invalid pattern"
            ) from None
    if "unit" in expected:
        _require(
            expected["unit"] in UNITS,
            "CONTRACT_UNIT_UNSUPPORTED",
            f"{where}: {expected['unit']!r}",
        )
    if op == "exists":
        _require(
            "value" not in expected,
            "CONTRACT_FIELD_INVALID",
            f"{where}: {op} takes no value",
        )
    if op == "denied":
        # The declared layer decides which status proves the denial (DENIAL_LAYERS).
        _require(
            isinstance(expected.get("value"), str)
            and expected["value"] in DENIAL_LAYERS,
            "CONTRACT_FIELD_INVALID",
            f"{where}: denied requires value in {sorted(DENIAL_LAYERS)}",
        )


def parse_contract(obj, *, evidence_ids=None):
    """Validate a parsed contract mapping and return an ``AcceptanceContract``."""
    evidence_ids = dict(evidence_ids or {})
    _reject_executable(obj)
    _keys(obj, _TOP_KEYS, "$")
    _require(
        obj.get("apiVersion") == API_VERSION and obj.get("kind") == KIND,
        "CONTRACT_VERSION_UNSUPPORTED",
        f"{obj.get('apiVersion')!r}/{obj.get('kind')!r}",
    )
    metadata = obj.get("metadata")
    _keys(metadata, _METADATA_KEYS, "metadata")
    _require(
        isinstance(metadata.get("name"), str) and metadata["name"],
        "CONTRACT_FIELD_INVALID",
        "metadata.name",
    )
    version = metadata.get("version")
    _require(
        version is None or isinstance(version, str),
        "CONTRACT_FIELD_INVALID",
        "metadata.version",
    )
    spec = obj.get("spec")
    _keys(spec, _SPEC_KEYS, "spec")
    if "faultInjections" in spec:
        rows = spec["faultInjections"]
        _require(isinstance(rows, list) and rows, "CONTRACT_FAULT_REGISTRY_INVALID")
        ids = set()
        for row in rows:
            _keys(
                row,
                {
                    "id",
                    "action",
                    "target",
                    "expectedNode",
                    "expectedCode",
                    "restore",
                    "status",
                    "blockedBy",
                },
                "spec.faultInjections",
            )
            _require(
                all(
                    isinstance(row.get(key), str) and row[key]
                    for key in (
                        "id",
                        "target",
                        "expectedNode",
                        "expectedCode",
                        "restore",
                    )
                )
                and row["id"] not in ids
                and row.get("action")
                in (
                    "omit-invoke-credential",
                    "set-missing-image-tag",
                    "remove-model-provider-grant",
                )
                and row.get("status") in ("supported", "blocked")
                and (
                    row["status"] != "blocked"
                    or isinstance(row.get("blockedBy"), str)
                    and row["blockedBy"]
                ),
                "CONTRACT_FAULT_REGISTRY_INVALID",
            )
            ids.add(row["id"])
    suites = spec.get("suites")
    _require(
        isinstance(suites, list) and suites, "CONTRACT_FIELD_INVALID", "spec.suites"
    )
    assertions, seen = [], set()
    for s_index, suite in enumerate(suites):
        where = f"spec.suites[{s_index}]"
        _keys(suite, _SUITE_KEYS, where)
        _require(
            suite.get("type") in SUITE_TYPES, "CONTRACT_FIELD_INVALID", f"{where}.type"
        )
        applies_to = suite.get("appliesTo")
        _require(
            applies_to is None or applies_to in APPLIES_TO,
            "CONTRACT_FIELD_INVALID",
            f"{where}.appliesTo",
        )
        items = suite.get("assertions")
        _require(
            isinstance(items, list) and items,
            "CONTRACT_FIELD_INVALID",
            f"{where}.assertions",
        )
        for a_index, item in enumerate(items):
            assertions.append(
                _parse_assertion(
                    item,
                    f"{where}.assertions[{a_index}]",
                    suite["type"],
                    applies_to,
                    seen,
                    evidence_ids,
                )
            )
    _check_twins(assertions)
    return AcceptanceContract(metadata["name"], version, tuple(assertions))


def _check_twins(assertions):
    """A twin must be a positive assertion of the same (merged) contract.

    Positive means: not in a ``negative`` suite, not ``denied`` and without a
    twin of its own, so twin results never depend on each other.
    """
    by_id = {item.id: item for item in assertions}
    for item in assertions:
        if item.twin is None:
            continue
        twin = by_id.get(item.twin)
        _require(
            twin is not None,
            "CONTRACT_TWIN_INVALID",
            f"{item.id}: twin {item.twin!r} is not in the contract",
        )
        _require(
            twin.suite != "negative"
            and twin.expected.get("operator") != "denied"
            and twin.twin is None,
            "CONTRACT_TWIN_INVALID",
            f"{item.id}: twin {item.twin!r} is not a positive assertion",
        )


def _parse_assertion(item, here, suite_type, applies_to, seen, evidence_ids):
    _keys(item, _ASSERTION_KEYS, here)
    aid = item.get("id")
    _require(
        isinstance(aid, str) and _ID.fullmatch(aid),
        "CONTRACT_FIELD_INVALID",
        f"{here}.id",
    )
    _require(aid not in seen, "CONTRACT_ASSERTION_DUPLICATE", aid)
    seen.add(aid)
    name = item.get("verifier")
    _require(
        isinstance(name, str) and name in _REGISTRY,
        "CONTRACT_VERIFIER_UNREGISTERED",
        f"{aid}: {name!r}",
    )
    verifier = _REGISTRY[name]
    _check_expected(item.get("expected"), verifier, aid)
    evidence = item.get("evidence")
    _keys(evidence, _EVIDENCE_KEYS, f"{aid}.evidence")
    require = evidence.get("require")
    _require(
        isinstance(require, list) and require and len(set(require)) == len(require),
        "CONTRACT_FIELD_INVALID",
        f"{aid}.evidence.require",
    )
    unknown = [r for r in require if r not in _report.EVIDENCE_FIELDS]
    _require(not unknown, "CONTRACT_EVIDENCE_FIELD_UNKNOWN", f"{aid}: {unknown}")
    inputs = item.get("input", {})
    _require(
        isinstance(inputs, dict)
        and all(isinstance(v, (str, int, float, bool)) for v in inputs.values()),
        "CONTRACT_FIELD_INVALID",
        f"{aid}.input must map to scalars",
    )
    eid = evidence_ids.get(aid)
    _require(
        eid is None or eid in _report.KNOWN_EVIDENCE,
        "CONTRACT_EVIDENCE_ID_UNKNOWN",
        f"{aid}: {eid}",
    )
    twin = item.get("twin")
    if item["expected"]["operator"] == "denied":
        _require(
            twin is not None,
            "CONTRACT_TWIN_REQUIRED",
            f"{aid}: denied requires a positive twin",
        )
    _require(
        twin is None or isinstance(twin, str) and _ID.fullmatch(twin) and twin != aid,
        "CONTRACT_TWIN_INVALID",
        f"{aid}.twin",
    )
    return Assertion(
        aid,
        name,
        suite_type,
        applies_to,
        dict(item["expected"]),
        tuple(require),
        dict(inputs),
        eid,
        twin,
    )


def extend_contract(contract, extra, *, evidence_ids=None):
    """Append ``case.yaml`` ``spec.acceptance.extra`` assertions to a base contract.

    Extras are validated with the same rules; they carry no suite, so their
    ``suite`` is recorded as ``"extra"`` and they have no ``appliesTo``.
    """
    _reject_executable(extra, "acceptance.extra")
    _require(
        isinstance(extra, list),
        "CONTRACT_FIELD_INVALID",
        "acceptance.extra must be a list",
    )
    seen = {a.id for a in contract.assertions}
    added = [
        _parse_assertion(
            item,
            f"acceptance.extra[{i}]",
            "extra",
            None,
            seen,
            dict(evidence_ids or {}),
        )
        for i, item in enumerate(extra)
    ]
    _check_twins(contract.assertions + tuple(added))
    return AcceptanceContract(
        contract.name, contract.version, contract.assertions + tuple(added)
    )


def load_case_acceptance(case_path):
    """Load ``spec.acceptance`` of a ``SampleCase``: ``base`` contract plus ``extra``.

    ``base`` is resolved relative to the case file and must stay inside the
    repository that contains it.
    """
    case_path = Path(case_path)
    _require(
        case_path.is_file() and not case_path.is_symlink(),
        "CONTRACT_NOT_FOUND",
        str(case_path),
    )
    text = case_path.read_text(encoding="utf-8")
    case = load_yaml(text)
    _require(
        isinstance(case, dict) and isinstance(case.get("spec"), dict),
        "CONTRACT_FIELD_INVALID",
    )
    acceptance = case["spec"].get("acceptance")
    _require(
        isinstance(acceptance, dict) and isinstance(acceptance.get("base"), str),
        "CONTRACT_FIELD_INVALID",
        f"{case_path}: spec.acceptance.base",
    )
    _require(
        set(acceptance) <= {"base", "extra"},
        "CONTRACT_FIELD_UNKNOWN",
        f"{case_path}: {sorted(set(acceptance) - {'base', 'extra'})}",
    )
    reference = Path(acceptance["base"])
    root = next(
        (p.parent for p in case_path.resolve().parents if p.name == "samples"),
        case_path.resolve().parent,
    )
    path = case_path.parent / reference
    base = path.resolve()
    _require(
        not reference.is_absolute()
        and not path.is_symlink()
        and base.is_relative_to(root),
        "CONTRACT_FIELD_INVALID",
        "base escapes repository",
    )
    contract = load_contract(base)
    return extend_contract(
        contract,
        acceptance.get("extra", []),
        evidence_ids=evidence_ids_from_comments(text),
    )


def load_yaml(text):
    """Do not let duplicate fields silently replace an approved target or assertion."""
    try:
        import yaml
    except ImportError:
        raise ContractError("CONTRACT_YAML_UNAVAILABLE") from None

    class Loader(yaml.SafeLoader):
        def construct_mapping(self, node, deep=False):
            mapping = super().construct_mapping(node, deep)
            _require(len(mapping) == len(node.value), "CONTRACT_FIELD_DUPLICATE")
            return mapping

        def compose_node(self, parent, index):
            _require(
                not self.check_event(yaml.AliasEvent), "CONTRACT_ALIAS_UNSUPPORTED"
            )
            return super().compose_node(parent, index)

    try:
        return yaml.load(text, Loader=Loader)
    except (yaml.YAMLError, RecursionError):
        raise ContractError("CONTRACT_PARSE_FAILED") from None


def parse_contract_text(text):
    obj = load_yaml(text)
    return parse_contract(obj, evidence_ids=evidence_ids_from_comments(text))


def load_contract(path):
    path = Path(path)
    _require(path.is_file() and not path.is_symlink(), "CONTRACT_NOT_FOUND", str(path))
    return parse_contract_text(path.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------

_FACT_KEYS = {"observation", "evidence", "blocked_by", "unknown", "code", "note"}


def evaluate_assertion(assertion, facts, provisioned_by):
    """Evaluate one assertion; return a delivery-report/v1 assertion dict."""
    _require(
        provisioned_by in _report.PROVISIONED_BY,
        "PROVISIONED_BY_INVALID",
        repr(provisioned_by),
    )
    verifier = _REGISTRY.get(assertion.verifier)
    _require(verifier is not None, "CONTRACT_VERIFIER_UNREGISTERED", assertion.verifier)
    common = dict(
        evidence_id=assertion.evidence_id,
        verifier=assertion.verifier,
        required_evidence=assertion.evidence_require,
    )
    needs_terraform = assertion.applies_to == "terraform" or verifier.terraform_only
    if needs_terraform and provisioned_by != "terraform":
        return _report.make_assertion(
            assertion.id,
            "not_applicable",
            **common,
            note=f"仅适用于 provisionedBy: terraform；当前为 {provisioned_by}",
        )
    if assertion.applies_to == "manual" and provisioned_by != "manual":
        return _report.make_assertion(
            assertion.id,
            "not_applicable",
            **common,
            note=f"仅适用于 provisionedBy: manual；当前为 {provisioned_by}",
        )
    if facts is None:
        return _report.make_assertion(
            assertion.id,
            "blocked",
            **common,
            code="VERIFY_EVIDENCE_MISSING",
            blocked_by="调用方未提供该断言的观测事实",
        )
    _require(
        isinstance(facts, dict) and not set(facts) - _FACT_KEYS,
        "FACTS_INVALID",
        f"{assertion.id}: {sorted(set(facts) - _FACT_KEYS) if isinstance(facts, dict) else type(facts).__name__}",
    )
    states = [k for k in ("observation", "blocked_by", "unknown") if k in facts]
    _require(
        len(states) == 1,
        "FACTS_INVALID",
        f"{assertion.id}: exactly one of observation/blocked_by/unknown",
    )
    evidence = facts.get("evidence") or {}
    _require(isinstance(evidence, dict), "FACTS_INVALID", f"{assertion.id}.evidence")
    if "blocked_by" in facts:
        return _report.make_assertion(
            assertion.id,
            "blocked",
            **common,
            evidence=evidence,
            blocked_by=str(facts["blocked_by"]),
            code=facts.get("code"),
            note=facts.get("note"),
        )
    if "unknown" in facts:
        return _report.make_assertion(
            assertion.id,
            "unknown",
            **common,
            evidence=evidence,
            code=facts.get("code"),
            note=str(facts["unknown"]),
        )
    observation = facts["observation"]
    _require(
        isinstance(observation, dict), "FACTS_INVALID", f"{assertion.id}.observation"
    )
    outcome = verifier.function(assertion, observation)
    _require(
        isinstance(outcome, tuple) and len(outcome) in (3, 4),
        "VERIFIER_RESULT_INVALID",
        assertion.id,
    )
    status, observed, note = outcome[:3]
    verdict_code = outcome[3] if len(outcome) == 4 else None
    _require(
        status in ("passed", "failed", "blocked", "unknown")
        and (verdict_code is None or isinstance(verdict_code, str) and verdict_code),
        "VERIFIER_RESULT_INVALID",
        assertion.id,
    )
    code = verdict_code or facts.get("code")
    blocked_by = None
    if status == "blocked":
        code = code or "VERIFY_EVIDENCE_MISSING"
        blocked_by = note
    notes = "；".join(n for n in (note, facts.get("note")) if n) or None
    return _report.make_assertion(
        assertion.id,
        status,
        **common,
        evidence=evidence,
        observations=observed,
        blocked_by=blocked_by,
        code=code,
        note=notes,
    )


def evaluate_contract(contract, facts_by_id, provisioned_by):
    """Evaluate every assertion of ``contract``; unknown fact ids are rejected.

    The result already went through ``apply_positive_twins``. A caller that
    lowers results afterwards (for example capping by a source verdict) must
    call ``apply_positive_twins`` again on the final list.
    """
    facts_by_id = dict(facts_by_id or {})
    ids = {a.id for a in contract.assertions}
    extra = set(facts_by_id) - ids
    _require(not extra, "FACTS_ASSERTION_UNKNOWN", str(sorted(extra)))
    results = [
        evaluate_assertion(a, facts_by_id.get(a.id), provisioned_by)
        for a in contract.assertions
    ]
    return apply_positive_twins(contract, results)


def apply_positive_twins(contract, results):
    """Return ``results`` with twin-bearing assertions blocked unless their twin passed.

    A denial only proves a control when the same entry accepted the correct
    identity in the same evaluation; otherwise a broken environment would make
    every denial pass. ``passed``/``unknown`` become ``blocked`` with
    ``VERIFY_POSITIVE_TWIN_MISSING``; ``failed`` and ``not_applicable`` stay;
    an already ``blocked`` result keeps its own code and gains a note.
    Idempotent, so callers may re-apply it after adjusting results.
    """
    twins = {a.id: a.twin for a in contract.assertions if a.twin}
    status = {r["assertion_id"]: r["status"] for r in results}
    out = []
    for result in results:
        twin = twins.get(result["assertion_id"])
        if (
            twin is None
            or status.get(twin) == "passed"
            or result["status"] in ("failed", "not_applicable")
        ):
            out.append(result)
            continue
        marker = f"正向孪生 {twin} "
        reason = f"{marker}在本次评估中为 {status.get(twin, '未评估')}，不是 passed；拒绝结果不能排除环境整体不可用"
        if (
            result["status"] == "blocked"
            and result.get("code") != "VERIFY_POSITIVE_TWIN_MISSING"
        ):
            note = result.get("note") or ""
            out.append(
                result
                if marker in note
                else dict(result, note="；".join(n for n in (note, reason) if n))
            )
        else:
            out.append(
                dict(
                    result,
                    status="blocked",
                    code="VERIFY_POSITIVE_TWIN_MISSING",
                    blocked_by=reason,
                )
            )
    return out
