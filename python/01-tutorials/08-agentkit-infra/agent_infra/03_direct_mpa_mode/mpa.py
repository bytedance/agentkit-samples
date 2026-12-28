"""Direct MPA 模式核心编排：分阶段创建 Main Runtime、验收与安全清理。"""

from __future__ import annotations

import argparse
import copy
import hashlib
import html
import json
import os
import re
import secrets as py_secrets
import sys
import time
import uuid
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

import requests

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from mpa_client import (  # noqa: E402
    PG_ALL_KEYS,
    PG_REQUIRED_KEYS,
    SHARED_MPA_ROLE_NAME,
    AidapClient,
    MpaRuntimeClient,
    SecretsStore,
    StateLock,
    VolcServiceClient,
    ensure_mpa_runtime_role,
    env_list,
    env_map,
    is_not_found,
    matches_fields,
    matches_ingress,
    pin_images,
    private_only_enabled,
    probe_postgres_tls,
    runtime_api_key,
    runtime_endpoint,
    verify_existing_mpa_runtime_role,
)

from common.clients import HarnessInfraError  # noqa: E402
from common.config import (  # noqa: E402
    DEFAULT_MODEL_BASE_URL,
    _list,
    _mapping,
    _network_config,
    _read_yaml,
    _string,
    validated_config,
)
from common.state import (  # noqa: E402
    emit,
    load_state,
    new_state,
    redact,
    report_resource,
    run,
    save_state,
    state_path,
    update_resource,
    wait_progress,
    wait_until,
)
from common.workflow import (  # noqa: E402
    _list_all,
    agent_configuration,
    agent_configuration_matches,
)

MODE = "direct-mpa"
STATE_DIR = ROOT / ".local" / MODE
OPEN_CHAT_CMD = "create-" + "session"
WORKER_CRED_RESOURCE = "api" + "_key"
DEFAULT_MAIN_IMAGE = (
    "agentkit-platform-2112682748-cn-beijing.cr.volces.com/mpa/mpa_agent:latest"
)
DEFAULT_WORKER_IMAGE = (
    "agentkit-platform-2112682748-cn-beijing.cr.volces.com/mpa/mpa_codex_worker:latest"
)
DEFAULT_AGENTNATIVE_URL = (
    "https://sfnkh2hrp5ek2d0updbhp.apigateway-cn-beijing.volceapi.com"
)
DEFAULT_RUNTIME_COMMAND = "bash /app/run-runtime.sh"
STUDIO_WORKLOAD_POOL_NAME = "agentkit-studio-workload"
STUDIO_WORKLOAD_IDENTITY_NAME = "mi-a16e09c32def5f879e680d55-studio"
MPA_RUNTIME_TAGS = [
    {"Key": "veadk:agent-type", "Value": "mpa"},
    {"Key": "veadk:managed", "Value": "true"},
]
RESERVED_ENV_PREFIXES = (
    "MA_",
    "MANAGED_AGENT_",
    "ANTHROPIC_",
    "AGENTKIT_",
    "VOLCENGINE_",
    "X_TOP_",
)
RESERVED_ENV_KEYS = {
    "PORT",
    "PROJECT_NAME",
    "ACCESSKEYID",
    "SECRETACCESSKEY",
    "RESOURCEACCESSKEYID",
    "RESOURCESECRETACCESSKEY",
}
_ENV_REF_RE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
_NAME_RE = re.compile(r"[a-z][a-z0-9-]{3,39}")
_GATEWAY_ID_RE = re.compile(r"g-[a-zA-Z0-9-]{1,126}")
_RESOURCE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
OPENVIKING_DATA_URL = "https://api.vikingdb.cn-beijing.volces.com/openviking"
OPENVIKING_SUPPORTED_REGION = "cn-beijing"
_OPENVIKING_RESOURCE_ID_RE = re.compile(r"^ov-[A-Za-z0-9_-]{1,125}$")
_OPENVIKING_EXPLICIT_REJECTION_CODES = frozenset(
    {
        "AccessDenied",
        "AccessDeniedException",
        "Forbidden",
        "Forbidden.AccessDenied",
        "Unauthorized",
        "UnauthorizedOperation",
        "Forbidden.Unauthorized",
        "NoPermission",
        "InvalidAccessKeyId",
        "SignatureDoesNotMatch",
        "InvalidToken",
        "ExpiredToken",
        "InvalidParameter",
        "InvalidParameterValue",
        "MissingParameter",
        "QuotaExceeded",
        "LimitExceeded",
        "Throttling",
        "ThrottlingException",
        "TooManyRequests",
        "RequestLimitExceeded",
        "AccountFlowLimitExceeded",
        "ServiceNotOpened",
        "ServiceNotEnabled",
    }
)

DRY_RUN_PLANS = {
    "preflight": "GetCallerIdentity → ListGatewayInstances + ListEndpoints → 只读检查",
    "create-route": "选择/自动发现独享 Runtime 网关 → ListEndpoints → 按需 CreateRoute（含 409 回读）",
    "create-database": "AgentKit CreateSessionStore(SERVERLESS_PG) → GetSessionStore Ready",
    "create-environment": (
        "锁定 Worker 镜像 → 复用 Main 执行角色并关闭 Worker APM 自动注入 → CreateEnvironment(Cloud, 公私网) → GetTool Ready → "
        "UpdateTool(Port=8000, MPA_AGENT_ID, CLAW_SPACE_ID) → CreateAPIKey"
    ),
    "bootstrap-runtime": (
        "准备 Main Runtime IAM Role → CreateRuntimeTemplate(独享网关 + 基础 Env) → "
        "回读并保存 RuntimeId，等待最终发布"
    ),
    "create-agent": (
        "复用 config.yaml 显式模型 Key（缺失时 ark:CreateApiKey）→ 模型探活 → "
        "CreateAgent(RuntimeId + 完整 config.yaml Payload) / 或 --agent-id 复用 → "
        "复用/CreateSkillSpace（或 --skill-space-id 复用）"
    ),
    "update-agent": "GetAgent 回读当前版本 → 对比 config.yaml 完整 Agent Payload → 按需调用 UpdateAgent",
    "create-openviking": (
        "vikingdb:CreateOpenVikingCollection → GetOpenVikingCollection READY → "
        "AccessOpenVikingApiKey（默认开启，仅支持 cn-beijing，可用 --disable-openviking 关闭）"
    ),
    "create-runtime-template": (
        "回读 Main Runtime → UpdateRuntime(ReleaseEnable=True) 发布 Agent、SkillSpace 与全量 Env "
        "→ TagResources → /health"
    ),
    "bind-feishu": (
        "GetRuntime → GetIMChannelGatewayStatus → POST /api/v1/channels/feishu/bindings → "
        "本地二维码扫码 → 校验云端绑定与 Main 诊断"
    ),
    "verify-worker": "Main 创建验收会话 → 执行 317*29 与 uname -s → 校验 commandExecution 回执",
    "create-mpa": (
        "一键顺序执行：create-route → create-database → create-environment → "
        "bootstrap-runtime → create-agent → create-openviking（默认开启，可 --disable-openviking 关闭）→ "
        "create-runtime-template →（可选 --bind-feishu）→（默认 verify-worker）"
    ),
    OPEN_CHAT_CMD: "Main POST /api/v1/sessions 创建会话",
    "run-sse": "Main POST /api/v1/sessions/{id}/run → POST /sse 流式对话",
    "status": "只读展示当前 .local/direct-mpa 状态与下一步建议",
    "cleanup": (
        "逆依赖回收本轮自建资源：解绑飞书 → DeleteRuntime → DeleteAPIKey → "
        "清理 Worker 会话/Environment → ArchiveAgent → DeleteSkillSpace → DeleteSessionStore；"
        "失败时提示具体步骤并继续清理其他资源，保留未完成的部署记录；"
        "保留独享网关、Account Endpoint、共享 IAM Role、OpenViking 知识库与外部复用资源"
    ),
}


def configure_paths() -> Path:
    """将配置指向共享 agent_infra/config.yaml，状态隔离到 .local/direct-mpa/。"""
    config_file = ROOT / "config.yaml"
    os.environ.update(
        HARNESS_INFRA_CONFIG=str(config_file),
        HARNESS_INFRA_STATE=str(STATE_DIR / "resources.json"),
    )
    return config_file


def secrets_store() -> SecretsStore:
    return SecretsStore(state_path().with_name("secrets.json"))


def lock_path() -> Path:
    return state_path().with_name("lock")


def _expand_env_ref(value: Any, label: str, *, strict: bool = False) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise TypeError(f"{label} 必须是字符串")
    stripped = value.strip()
    match = _ENV_REF_RE.fullmatch(stripped)
    if not match:
        return stripped
    var_name = match.group(1)
    resolved = os.getenv(var_name, "").strip()
    if strict and not resolved:
        raise RuntimeError(f"{label} 引用的环境变量 {var_name} 未设置或为空")
    return resolved


def load_mpa_settings(args: argparse.Namespace, config: Any) -> dict[str, Any]:
    """读取 config.yaml 可选的 mpa: 配置段并应用 CLI 参数覆盖。"""
    raw = _read_yaml()
    section = raw.get("mpa") or {}
    if not isinstance(section, dict):
        raise TypeError("mpa must be a YAML mapping")
    agent_section = raw.get("agent") or {}
    if not isinstance(agent_section, dict):
        raise TypeError("agent must be a YAML mapping")
    gateway_id = (
        getattr(args, "exclusive_gateway_id", None)
        or _expand_env_ref(
            section.get("exclusive_gateway_id", ""), "mpa.exclusive_gateway_id"
        )
    ).strip()
    runtime_role_name = (getattr(args, "runtime_role_name", None) or "").strip()
    if not runtime_role_name:
        runtime_role_name = _expand_env_ref(
            section.get("runtime_role_name", ""), "mpa.runtime_role_name", strict=True
        )
    name = (
        getattr(args, "name", None)
        or _expand_env_ref(section.get("name", ""), "mpa.name")
    ).strip()
    if name and not _NAME_RE.fullmatch(name):
        raise RuntimeError(
            "部署名称必须匹配 [a-z][a-z0-9-]{3,39}（4~40 位小写字母、数字或短横线）"
        )
    main_image = (
        getattr(args, "main_image", None)
        or _expand_env_ref(section.get("main_image", ""), "mpa.main_image")
        or DEFAULT_MAIN_IMAGE
    ).strip()
    worker_image = (
        getattr(args, "worker_image", None)
        or _expand_env_ref(section.get("worker_image", ""), "mpa.worker_image")
        or DEFAULT_WORKER_IMAGE
    ).strip()
    model = (
        getattr(args, "model", None)
        or _expand_env_ref(section.get("model", ""), "mpa.model")
        or config.model_id
    ).strip()
    agent_name = _expand_env_ref(agent_section.get("name", ""), "agent.name").strip()
    agent_description = _expand_env_ref(
        agent_section.get("description", ""), "agent.description"
    ).strip()
    agent_id = (
        getattr(args, "agent_id", None)
        or _expand_env_ref(section.get("agent_id", ""), "mpa.agent_id")
    ).strip()
    if agent_id and not _RESOURCE_ID_RE.fullmatch(agent_id):
        raise RuntimeError(f"AgentID 格式无效：{agent_id}")
    skill_space_id = (
        getattr(args, "skill_space_id", None)
        or _expand_env_ref(section.get("skill_space_id", ""), "mpa.skill_space_id")
    ).strip()
    if skill_space_id and not _RESOURCE_ID_RE.fullmatch(skill_space_id):
        raise RuntimeError(f"SkillSpace ID 格式无效：{skill_space_id}")
    ov_section = section.get("openviking")
    if ov_section is None:
        ov_section = {}
    if not isinstance(ov_section, dict):
        raise TypeError("mpa.openviking must be a YAML mapping")
    ov_enabled = ov_section.get("enabled", True)
    if not isinstance(ov_enabled, bool):
        raise TypeError("mpa.openviking.enabled must be a boolean")
    enable_flag = bool(getattr(args, "enable_openviking", False))
    disable_flag = bool(getattr(args, "disable_openviking", False))
    if enable_flag and disable_flag:
        raise RuntimeError("不能同时指定 --enable-openviking 和 --disable-openviking")
    if disable_flag:
        ov_enabled = False
    elif enable_flag:
        ov_enabled = True
    command = getattr(args, "command", None)
    worker_vpc = None
    if command in {"preflight", "create-mpa", "create-environment"}:
        worker_vpc = _configured_vpc(raw, "environment")
    egress_vpc = None
    if command in {
        "preflight",
        "create-mpa",
        "bootstrap-runtime",
        "create-runtime-template",
    }:
        egress_vpc = _configured_vpc(raw, "runtime_template")
    return {
        "exclusive_gateway_id": gateway_id,
        "private_only": private_only_enabled(
            section, getattr(args, "private_only", False)
        ),
        "runtime_egress_vpc": egress_vpc,
        "worker_vpc": worker_vpc,
        "runtime_role_name": runtime_role_name,
        "name": name,
        "main_image": main_image,
        "worker_image": worker_image,
        "model": model,
        "agent_name": agent_name,
        "agent_description": agent_description,
        "agent_id": agent_id,
        "skill_space_id": skill_space_id,
        "openviking_enabled": ov_enabled,
    }


def _validate_gateway_row(
    client: VolcServiceClient, row: dict[str, Any], *, private_only: bool = False
) -> dict[str, Any]:
    gateway_id = str(row.get("GatewayInstanceId") or "")
    if (
        not _GATEWAY_ID_RE.fullmatch(gateway_id)
        or row.get("Type") != "Exclusive"
        or row.get("Status") != "Running"
        or row.get("Region", client.control.region) != client.control.region
        or "RuntimeGateway" not in (row.get("GatewayInstanceTypes") or [])
    ):
        raise RuntimeError(f"独享网关 {gateway_id or '<unknown>'} 状态或类型不符合条件")
    vpc_id = str(row.get("VpcId") or "")
    subnets = row.get("Subnets") or []
    subnet_ids = [
        str(item.get("SubnetId") or "") for item in subnets if isinstance(item, dict)
    ]
    if (
        not matches_ingress(row, private_only)
        or not re.fullmatch(r"vpc-[a-zA-Z0-9-]+", vpc_id)
        or not 1 <= len(subnet_ids) <= 5
        or len(subnet_ids) != len(subnets)
        or any(not re.fullmatch(r"subnet-[a-zA-Z0-9-]+", s) for s in subnet_ids)
        or len(subnet_ids) != len(set(subnet_ids))
    ):
        mode = "仅开启私网" if private_only else "同时开启公私网"
        raise RuntimeError(f"独享网关 {gateway_id} 必须{mode}并具备 1~5 个有效子网")
    return {
        "id": gateway_id,
        "private_only": private_only,
        "vpc_id": vpc_id,
        "subnet_ids": sorted(subnet_ids),
        "apig_gateway_id": str(row.get("ApigGatewayId") or "").strip(),
        "gateway_project": str(row.get("ProjectName") or "").strip(),
    }


def select_exclusive_gateway(
    client: VolcServiceClient, requested_id: str = "", *, private_only: bool = False
) -> dict[str, Any]:
    """显式校验或自动发现唯一满足网络要求的 Running 独享 Runtime 网关。"""
    if requested_id:
        if not _GATEWAY_ID_RE.fullmatch(requested_id):
            raise RuntimeError(f"独享网关 ID 格式无效：{requested_id}")
        res = client.call_agentkit(
            "ListGatewayInstances",
            {
                "GatewayInstanceIds": [requested_id],
                "GatewayInstanceTypes": ["RuntimeGateway"],
                "Status": "Running",
                "PageNumber": 1,
                "PageSize": 100,
            },
        )
        rows = res.get("GatewayInstances") or []
        if res.get("Total") != 1 or len(rows) != 1:
            raise RuntimeError(f"未找到就绪的独享 Runtime 网关：{requested_id}")
        return _validate_gateway_row(client, rows[0], private_only=private_only)

    candidates: list[dict[str, Any]] = []
    page = 1
    while True:
        res = client.call_agentkit(
            "ListGatewayInstances",
            {
                "GatewayInstanceTypes": ["RuntimeGateway"],
                "Status": "Running",
                "PageNumber": page,
                "PageSize": 100,
            },
        )
        batch = res.get("GatewayInstances") or []
        for row in batch:
            if (
                isinstance(row, dict)
                and row.get("Type") == "Exclusive"
                and row.get("Region", client.control.region) == client.control.region
                and "RuntimeGateway" in (row.get("GatewayInstanceTypes") or [])
            ):
                candidates.append(row)
        total = res.get("Total")
        if not batch or (isinstance(total, int) and page * 100 >= total) or page >= 20:
            break
        page += 1
    if not candidates:
        raise RuntimeError(
            "当前地域未发现就绪的独享 Runtime 网关，请先在控制台创建或指定 --exclusive-gateway-id"
        )

    ready: list[dict[str, Any]] = []
    for row in candidates:
        try:
            ready.append(_validate_gateway_row(client, row, private_only=private_only))
        except RuntimeError:
            continue
    if not ready:
        ids = ", ".join(str(r.get("GatewayInstanceId")) for r in candidates)
        mode = "仅私网" if private_only else "公私网"
        raise RuntimeError(
            f"发现 {len(candidates)} 个独享网关（{ids}），但均不满足{mode}或 VPC/子网配置要求"
        )
    if len(ready) > 1:
        ids = ", ".join(item["id"] for item in ready)
        raise RuntimeError(
            f"当前账号存在多个可用独享网关（{ids}），请在 config.yaml mpa.exclusive_gateway_id 或 --exclusive-gateway-id 中指定"
        )
    return ready[0]


def _configured_vpc(raw: dict[str, Any], section: str) -> dict[str, Any] | None:
    """03 忽略共享模板的入口开关。Main 和 Worker 各自指定安全组，创建时补齐网关网络。"""
    label = f"{section}.network"
    network = _mapping(raw[section].get("network", {}), label)
    has_vpc = bool(network.get("vpc_id"))
    has_subnets = bool(network.get("subnet_id") or network.get("subnet_ids"))
    if has_vpc != has_subnets:
        raise RuntimeError(
            f"{label} 必须同时填写 vpc_id 和 subnet_id 或 subnet_ids，也可全部留空沿用专享网关"
        )
    result: dict[str, Any] = {}
    group_label = f"{label}.security_group_ids"
    network = network.copy()
    groups = _list(network.pop("security_group_ids", []), group_label)
    if groups:
        group = _string(groups[0], f"{group_label}[0]")
        if len(groups) != 1 or not re.fullmatch(r"sg-[a-zA-Z0-9-]+", group):
            raise RuntimeError(f"{group_label} 只能填写一个有效的安全组 ID（sg-...）")
        result["SecurityGroupIds"] = [group]
    if has_vpc:
        parsed = _network_config(
            {**network, "use_private_network": True}, label, allow_subnet_list=True
        )
        vpc = parsed["VpcConfiguration"]
        result.update(VpcId=vpc["VpcId"], SubnetIds=vpc["SubnetIds"])
    if not result:
        return None
    return {**result, "EnableSharedInternetAccess": False}


def verify_runtime_gateway(
    runtime: dict[str, Any],
    *,
    gateway_id: str,
    vpc_id: str,
    subnet_ids: list[str],
    egress_vpc: dict[str, Any] | None = None,
    private_only: bool = False,
) -> None:
    """核验 Main Runtime 的独享网关绑定、预期私网与 IM 环境变量。"""
    if (
        runtime.get("GatewayMode") != "Exclusive"
        or runtime.get("GatewayInstanceId") != gateway_id
    ):
        raise RuntimeError(
            f"Runtime 独享网关绑定不一致（actual={runtime.get('GatewayInstanceId')}, expected={gateway_id}）"
        )
    networks = runtime.get("NetworkConfigurations") or []
    if private_only and not runtime_endpoint(runtime, private_only=True):
        raise RuntimeError("GetRuntime 未返回私网 Endpoint")
    private = [
        item.get("VpcConfiguration") or {}
        for item in networks
        if isinstance(item, dict)
        and str(item.get("NetworkType") or "").lower() == "private"
    ]
    actual = private[0] if len(private) == 1 else {}
    actual_vpc_id = actual.get("VpcId")
    actual_subnet_ids = actual.get("SubnetIds") or []
    if actual_vpc_id != vpc_id or sorted(actual_subnet_ids) != sorted(subnet_ids):
        raise RuntimeError(
            "Runtime 私网 VPC 或子网与部署预期不一致"
            f"（预期 VpcId={vpc_id}, SubnetIds={subnet_ids}；"
            f"实际 VpcId={actual_vpc_id}, SubnetIds={actual_subnet_ids}）"
        )
    if egress_vpc:
        egress = runtime.get("EgressNetworkConfiguration") or {}
        actual_egress = egress.get("VpcConfiguration") or {}
        if (
            egress.get("EnablePrivateNetwork") is not True
            or actual_egress.get("VpcId") != egress_vpc["VpcId"]
            or sorted(actual_egress.get("SubnetIds") or [])
            != sorted(egress_vpc["SubnetIds"])
        ):
            raise RuntimeError(
                f"Runtime 出口网络与部署预期不一致（预期 VpcId={egress_vpc['VpcId']}, "
                f"SubnetIds={egress_vpc['SubnetIds']}；实际 EnablePrivateNetwork={egress.get('EnablePrivateNetwork')}, "
                f"VpcId={actual_egress.get('VpcId')}, SubnetIds={actual_egress.get('SubnetIds')}）"
            )
        expected_groups = egress_vpc.get("SecurityGroupIds")
        if expected_groups and actual_egress.get("SecurityGroupIds") != expected_groups:
            raise RuntimeError(
                f"Runtime 出口安全组不一致（预期 SecurityGroupIds={expected_groups}，"
                f"实际 SecurityGroupIds={actual_egress.get('SecurityGroupIds')}）"
            )
    env = env_map(runtime)
    if (
        env.get("MPA_FEISHU_EXCLUSIVE_GATEWAY_ID") != gateway_id
        or env.get("MPA_FEISHU_EXCLUSIVE_PUBLIC_IM_ENDPOINT")
        != ("false" if private_only else "true")
        or env.get("IM_GATEWAY_STARTUP_ENABLED") != "false"
        or env.get("SHARED_APIG_DATABASE_URL")
        or env.get("MPA_APIG_INSTANCE_ID")
    ):
        raise RuntimeError("Runtime 独享网关环境变量校验失败")


def compute_internal_identity(account_id: str, deployment_name: str) -> tuple[str, str]:
    """内部生成稳定的 CLAW_SPACE_ID 和 MPA_AGENT_ID，不暴露到用户配置。"""
    claw_space_id = f"csi-{account_id}"
    seed = json.dumps([str(account_id), deployment_name], separators=(",", ":"))
    mpa_agent_id = "mi-" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]
    return claw_space_id, mpa_agent_id


def bootstrap_environment(values: dict[str, str]) -> dict[str, str]:
    """过滤 CreateRuntimeTemplate 禁止的保留环境变量前缀与保留键。"""
    filtered = {
        key: value
        for key, value in values.items()
        if not key.upper().startswith(RESERVED_ENV_PREFIXES)
        and key.upper() not in RESERVED_ENV_KEYS
    }
    if values.get("PGHOST"):
        filtered["DATABASE_POSTGRESQL_HOST"] = values["PGHOST"]
    return filtered


def ensure_account_id(
    client: VolcServiceClient, state: dict[str, Any] | None = None
) -> str:
    """通过 sts:GetCallerIdentity 核实云账号 ID，防止跨账号续跑同一状态目录。"""
    identity = client.call("sts", "GetCallerIdentity")
    account_id = str(identity.get("AccountId") or "").strip()
    if not re.fullmatch(r"[0-9]+", account_id):
        raise RuntimeError("sts:GetCallerIdentity 返回了无效的 AccountId")
    if state is not None:
        recorded = state.get("account_id")
        if recorded and str(recorded) != account_id:
            raise RuntimeError(
                f"当前账号（{account_id}）与本轮状态记录账号（{recorded}）不一致"
            )
        if not recorded:
            state["account_id"] = account_id
            save_state(state)
    return account_id


def init_or_load_state(
    client: VolcServiceClient,
    config: Any,
    settings: dict[str, Any],
    *,
    create_if_missing: bool,
) -> dict[str, Any]:
    """加载有效状态或初始化新部署状态，并在 secrets.json 生成本轮 mcp_secret。"""
    store = secrets_store()
    state = load_state() if state_path().exists() else None
    if state and state.get("sample_mode") != MODE:
        raise RuntimeError("当前状态文件不属于 direct-mpa 模式")
    if state and not state.get("cleaned"):
        if state.get("control_scope") != client.agentkit.scope:
            raise RuntimeError("本轮状态与共享 config.yaml 中的控制面区域或项目不一致")
        if state.get("cleanup_started"):
            raise RuntimeError("本轮已开始清理，请先执行 cleanup 完成回收")
        gateway = state["resources"].get("exclusive_gateway")
        if gateway and settings.get("private_only") and not gateway.get("private_only"):
            raise RuntimeError("本轮已选择公私网网关，无法原地切换为仅私网入口")
        if not store.load().get("mcp_secret"):
            store.update(mcp_secret=py_secrets.token_urlsafe(48))
        return state
    if not create_if_missing:
        raise RuntimeError(
            "尚未初始化 direct-mpa 部署，请先执行 create-route 或 create-mpa"
        )

    store.remove()
    deployment_name = settings["name"] or time.strftime(
        "mpa-%Y%m%d-%H%M%S", time.gmtime()
    )
    if not _NAME_RE.fullmatch(deployment_name):
        raise RuntimeError("部署名称必须匹配 [a-z][a-z0-9-]{3,39}")
    state = new_state(
        client.agentkit,
        prefix="mpa",
        model_id=settings["model"],
        model_base_url=config.model_base_url,
        role_name=settings.get("runtime_role_name") or "",
        agent_loop=config.harness.agent_loop,
        environment_type="Cloud",
    )
    state["sample_mode"] = MODE
    state["deployment_name"] = deployment_name
    save_state(state)
    store.save({"mcp_secret": py_secrets.token_urlsafe(48)})
    return state


def _require_resource(state: dict[str, Any], key: str, step_cmd: str) -> dict[str, Any]:
    resource = state.get("resources", {}).get(key) or {}
    if not resource.get("id"):
        raise RuntimeError(f"缺少前置资源 {key}，请先执行：{step_cmd}")
    return resource


def _private_only(state: dict[str, Any]) -> bool:
    """分步部署及后续对话沿用建网时的选择；旧状态默认公私网。"""
    gateway = state["resources"].get("exclusive_gateway") or {}
    return gateway.get("private_only", False)


def step_preflight(
    client: VolcServiceClient,
    settings: dict[str, Any],
    *,
    json_output: bool = False,
) -> None:
    """只读检查云账号身份、独享 Runtime 网关与基础读权限，不写入本地或云端资源。"""
    emit("step", "只读预检", json_output=json_output, step=1)
    ov_enabled = bool(settings.get("openviking_enabled", True))
    if ov_enabled and client.control.region != OPENVIKING_SUPPORTED_REGION:
        raise RuntimeError(
            "OpenViking 自动建库当前仅支持火山引擎 cn-beijing 地域；如需跳过请传入 "
            "--disable-openviking 或在 config.yaml 中设置 mpa.openviking.enabled: false"
        )
    account_id = ensure_account_id(client)
    gateway = select_exclusive_gateway(
        client,
        settings["exclusive_gateway_id"],
        private_only=settings.get("private_only", False),
    )
    role_name = settings.get("runtime_role_name")
    probes: list[dict[str, Any]] = []
    if role_name:
        verify_existing_mpa_runtime_role(client, account_id, role_name)
        probes.append({"action": "iam:GetRole", "status": "passed"})
    client.call("agentkit", "ListEndpoints", {"MaxResults": 1})
    probes.append({"action": "agentkit:ListEndpoints", "status": "passed"})
    emit(
        "completed",
        "只读预检通过",
        json_output=json_output,
        account_id=account_id,
        gateway=gateway,
        probes=probes,
        openviking_enabled=ov_enabled,
    )


def step_create_route(
    client: VolcServiceClient,
    state: dict[str, Any],
    config: Any,
    settings: dict[str, Any],
    *,
    json_output: bool = False,
) -> None:
    """步骤 1：选定/校验独享网关并准备账号级 APIG Endpoint。"""
    emit("step", "准备独享网关与 Endpoint", json_output=json_output, step=1)
    ensure_account_id(client, state)
    resources = state["resources"]
    recorded_gw = resources.get("exclusive_gateway") or {}
    target_gw_id = settings["exclusive_gateway_id"] or str(recorded_gw.get("id") or "")
    gateway = select_exclusive_gateway(
        client,
        target_gw_id,
        private_only=_private_only(state) or settings.get("private_only", False),
    )
    if recorded_gw.get("id") and (
        recorded_gw["id"] != gateway["id"]
        or recorded_gw.get("vpc_id") != gateway["vpc_id"]
        or recorded_gw.get("subnet_ids") != gateway["subnet_ids"]
    ):
        raise RuntimeError("独享网关或网络配置与已记录状态不一致，请先清理后再变更")
    update_resource(
        state,
        "exclusive_gateway",
        {**gateway, "status": "Running", "owned": False, "shared": True},
    )

    recorded_ep = resources.get("endpoint") or {}
    if (
        recorded_ep.get("id")
        and recorded_ep.get("base_url")
        and recorded_ep.get("status") == "ready"
    ):
        report_resource(state, "endpoint", json_output=json_output)
        return

    def _list_endpoints() -> list[dict[str, Any]]:
        return _list_all(client.agentkit, "ListEndpoints")

    endpoints = _list_endpoints()
    preferred_ep_id = (config.route.endpoint_id or "").strip()
    if preferred_ep_id:
        endpoints = [ep for ep in endpoints if ep.get("EndpointId") == preferred_ep_id]
        if len(endpoints) != 1:
            raise RuntimeError(f"指定的 route.endpoint_id 不可见：{preferred_ep_id}")
    elif len(endpoints) > 1:
        raise RuntimeError(
            "账号存在多个 Endpoint，请先清理多余 Endpoint 或在 config.yaml route.endpoint_id 指定"
        )

    ep_id: str | None = endpoints[0].get("EndpointId") if endpoints else None
    owned = False
    if not endpoints:
        apig_gw_id = gateway["apig_gateway_id"] or config.route.apig_gateway_id.strip()
        if not apig_gw_id:
            raise RuntimeError("独享网关未返回 ApigGatewayId，无法调用 CreateRoute")
        if recorded_ep.get("intent"):
            raise RuntimeError("CreateRoute 上次结果未知，请核对控制台 Endpoint 后重跑")
        update_resource(state, "endpoint", {"intent": True})
        try:
            with wait_progress("创建 Account Endpoint", json_output=json_output):
                created = client.call_agentkit(
                    "CreateRoute", {"ApigGatewayId": apig_gw_id}
                )
            ep_id = str(created.get("EndpointId") or "")
            if not ep_id:
                raise RuntimeError("CreateRoute 响应缺少 EndpointId")
            owned = True
        except HarnessInfraError as exc:
            if exc.status_code != 409 and exc.code != "Conflict":
                raise
            ep_id = None
            owned = False

    def _fetch_ep() -> dict[str, Any]:
        rows = _list_endpoints()
        if preferred_ep_id:
            rows = [ep for ep in rows if ep.get("EndpointId") == preferred_ep_id]
        elif len(rows) > 1:
            raise RuntimeError("账号存在多个 Endpoint")
        row = rows[0] if rows else {}
        if ep_id and row.get("EndpointId") and row.get("EndpointId") != ep_id:
            return {}
        return row

    ready_ep = wait_until(
        _fetch_ep,
        lambda r: bool(r.get("EndpointId"))
        and str(r.get("Status") or "").lower() == "ready"
        and bool(r.get("BaseUrl")),
        lambda r: (
            str(r.get("Status"))
            if str(r.get("Status") or "").lower() in {"failed", "error", "deleted"}
            else None
        ),
        description="Endpoint Ready",
        json_output=json_output,
        report_result=False,
    )
    update_resource(
        state,
        "endpoint",
        {
            "id": ready_ep["EndpointId"],
            "name": ready_ep.get("Name"),
            "base_url": str(ready_ep["BaseUrl"]).rstrip("/"),
            "status": "ready",
            "owned": owned,
            "intent": False,
        },
    )
    report_resource(state, "endpoint", json_output=json_output)


def _recover_session_store_id(
    client: VolcServiceClient, name: str, project: str
) -> str:
    matches = []
    for page in range(1, 101):
        response = client.call_agentkit(
            "ListSessionStores",
            {"PageNumber": page, "PageSize": 100, "ProjectName": project},
        )
        rows = response["SessionStores"]
        matches.extend(row for row in rows if row.get("Name") == name)
        if page * 100 >= response["TotalCount"]:
            break
    else:
        raise RuntimeError("ListSessionStores 分页超出限制")
    if len(matches) != 1:
        raise RuntimeError("CreateSessionStore 结果未知，请在控制台核对本轮资源")
    return matches[0]["SessionStoreId"]


def step_create_database(
    client: VolcServiceClient,
    state: dict[str, Any],
    *,
    json_output: bool = False,
) -> None:
    """步骤 2：创建并等待本轮专属的 AgentKit Session Store。"""
    emit("step", "准备 PostgreSQL 会话资源", json_output=json_output, step=2)
    ensure_account_id(client, state)
    if state["resources"].get("postgres"):
        _resume_legacy_postgres(client, state, json_output=json_output)
        return

    project = (
        (state["resources"].get("exclusive_gateway") or {}).get("gateway_project")
        or client.control.project_name
        or "default"
    )
    recorded = state["resources"].get("session_store") or {}
    name = recorded.get("name") or (
        "mpa-" + hashlib.sha256(state["run_id"].encode()).hexdigest()[:16] + "-session"
    )
    if recorded and recorded.get("project_name") != project:
        raise RuntimeError("Session Store 项目与本轮部署项目不一致")
    store_id = recorded.get("id")
    if not store_id:
        if recorded.get("intent"):
            store_id = _recover_session_store_id(client, name, project)
        else:
            gateway = _require_resource(state, "exclusive_gateway", "create-route")
            update_resource(
                state,
                "session_store",
                {"name": name, "project_name": project, "intent": True},
            )
            created = client.call_agentkit(
                "CreateSessionStore",
                {
                    "Name": name,
                    "ProviderType": "SERVERLESS_PG",
                    "Description": state["deployment_name"],
                    "ProjectName": project,
                    "VpcConfig": {
                        "VpcId": gateway["vpc_id"],
                        "SubnetIds": gateway["subnet_ids"][:1],
                    },
                },
            )
            store_id = created.get("SessionStoreId")
        if not store_id:
            raise RuntimeError("Session Store 响应缺少 SessionStoreId")
        update_resource(
            state,
            "session_store",
            {"id": store_id, "status": "Creating", "owned": True, "intent": False},
        )

    def fetch_store() -> dict[str, Any]:
        resource = client.call_agentkit("GetSessionStore", {"SessionStoreId": store_id})
        expected = {
            "SessionStoreId": store_id,
            "Name": name,
            "ProjectName": project,
            "ProviderType": "SERVERLESS_PG",
            "Managed": True,
        }
        mismatches = {
            field: {"expected": value, "actual": resource.get(field, "<missing>")}
            for field, value in expected.items()
            if not matches_fields(resource.get(field), value)
        }
        if mismatches:
            response_for_log = {
                field: "<redacted>" if field == "DatabaseConfiguration" else value
                for field, value in resource.items()
            }
            raise RuntimeError(
                "Session Store 身份或存储类型核验失败\n"
                f"字段差异：{json.dumps(redact(mismatches), ensure_ascii=False)}\n"
                f"GetSessionStore resp (Result)："
                f"{json.dumps(redact(response_for_log), ensure_ascii=False)}"
            )
        return resource

    wait_until(
        fetch_store,
        lambda r: r.get("Status") == "Ready",
        lambda r: r["Status"]
        if r.get("Status") in {"Error", "Failed", "Deleting", "Deleted"}
        else None,
        description="Session Store Ready",
        json_output=json_output,
        report_result=False,
    )
    update_resource(state, "session_store", {"status": "Ready"})
    report_resource(state, "session_store", json_output=json_output)


def _resume_legacy_postgres(
    client: VolcServiceClient, state: dict[str, Any], *, json_output: bool
) -> None:
    """Resume deployments that already recorded an AIDAP workspace."""
    deployment_name = state["deployment_name"]
    aidap = AidapClient(client)
    store = secrets_store()
    recorded = state["resources"].get("postgres") or {}
    ws_name = recorded.get("name") or (
        "mpa-"
        + hashlib.sha256(state["run_id"].encode("utf-8")).hexdigest()[:16]
        + "-pg"
    )
    wid = recorded.get("id")
    if not wid:
        if recorded.get("intent"):
            wid = aidap.find_workspace_by_name(ws_name)
            if not wid:
                raise RuntimeError(
                    f"上次 CreateWorkspace({ws_name}) 结果未知且未检索到工作区，请核对 AIDAP 控制台"
                )
        else:
            update_resource(state, "postgres", {"name": ws_name, "intent": True})
            with wait_progress("创建 AIDAP PG Workspace", json_output=json_output):
                wid = aidap.create_workspace(ws_name, deployment_name)
        update_resource(
            state,
            "postgres",
            {
                "id": wid,
                "name": ws_name,
                "database": "aidb",
                "status": "Creating",
                "owned": True,
                "intent": False,
            },
        )
    pg = store.load().get("pg")
    if not isinstance(pg, dict) or not all(pg.get(k) for k in PG_REQUIRED_KEYS):
        pg = aidap.wait_connection(str(wid))
        store.update(pg=pg)
    probe_postgres_tls(pg)
    update_resource(
        state,
        "postgres",
        {
            "id": wid,
            "name": ws_name,
            "database": "aidb",
            "status": "Ready",
            "owned": True,
        },
    )
    emit(
        "completed",
        "AIDAP PostgreSQL 已就绪",
        json_output=json_output,
        workspace_id=wid,
        database="aidb",
        host=pg["PGHOST"],
    )


def _runtime_role_name(state: dict[str, Any], settings: dict[str, Any]) -> str:
    requested = settings.get("runtime_role_name")
    recorded = (state["resources"].get("runtime_role") or {}).get("id")
    if requested and recorded not in (None, requested):
        raise RuntimeError("指定的 Runtime IAM 角色与本轮已记录角色不一致")
    # 仅在未指定且未记录角色时，才允许自动创建默认角色。
    return requested or recorded or state["config"].get("role_name") or ""


def _prepare_runtime_role(
    client: VolcServiceClient,
    state: dict[str, Any],
    account_id: str,
    role_name: str,
    *,
    json_output: bool,
) -> str:
    with wait_progress("准备 Main Runtime 执行角色", json_output=json_output):
        if role_name:
            verify_existing_mpa_runtime_role(client, account_id, role_name)
            role_reused = True
        else:
            role_name, role_reused = ensure_mpa_runtime_role(client, account_id)
    state["config"]["role_name"] = role_name
    update_resource(
        state,
        "runtime_role",
        {
            "id": role_name,
            "name": role_name,
            "status": "reused" if role_reused else "created",
            "shared": role_name == SHARED_MPA_ROLE_NAME,
            "owned": False,
        },
    )
    return role_name


def step_create_environment(
    client: VolcServiceClient,
    state: dict[str, Any],
    config: Any,
    settings: dict[str, Any],
    *,
    json_output: bool = False,
) -> None:
    """步骤 3：锁定 Worker 镜像、创建 Cloud Environment、配置 Tool 8000 并签发 API Key。"""
    emit("step", "创建 Worker Environment 与 Tool", json_output=json_output, step=3)
    account_id = ensure_account_id(client, state)
    endpoint = _require_resource(state, "endpoint", "create-route")
    gateway = _require_resource(state, "exclusive_gateway", "create-route")
    deployment_name = state["deployment_name"]
    claw_space_id, mpa_agent_id = compute_internal_identity(account_id, deployment_name)

    _, worker_image = pin_images(
        state,
        main_image=settings["main_image"],
        worker_image=settings["worker_image"],
        save_fn=save_state,
    )
    env_name = f"{deployment_name}-worker"
    expected_cfg = {
        "Type": "Cloud",
        "ImageUrl": worker_image,
        "Resources": {
            "CpuMilli": config.environment.resources.get("CpuMilli", 2000),
            "MemoryMb": config.environment.resources.get("MemoryMb", 4096),
        },
    }
    recorded_env = state["resources"].get("environment") or {}
    eid = recorded_env.get("id")
    # 已有或创建中的旧记录未保存网络，按原来的网关网络核验。
    worker_vpc = recorded_env.get("vpc_configuration")
    if not eid and not recorded_env.get("intent"):
        worker_vpc = settings.get("worker_vpc")
    if not worker_vpc or "VpcId" not in worker_vpc:
        worker_vpc = {
            **(worker_vpc or {}),
            "VpcId": gateway["vpc_id"],
            "SubnetIds": list(gateway["subnet_ids"]),
            "EnableSharedInternetAccess": False,
        }
    private_only = _private_only(state)
    expected_agentkit = {
        "Networking": {
            "EnablePublicNetwork": not private_only,
            "EnablePrivateNetwork": True,
            "VpcConfiguration": worker_vpc,
        },
    }
    worker_role_name = recorded_env.get("runtime_role_name")
    if not eid:
        if recorded_env.get("intent"):
            rows = _list_all(
                client.agentkit, "ListEnvironments", {"IncludeArchived": True}
            )
            matches = [
                item
                for item in rows
                if item.get("Name") == env_name
                and (item.get("Metadata") or {}).get("deployment") == deployment_name
            ]
            if len(matches) != 1:
                raise RuntimeError(
                    "CreateEnvironment 结果未知，请核对云端 Environment 后重试"
                )
            eid = matches[0]["EnvironmentId"]
        else:
            worker_role_name = _prepare_runtime_role(
                client,
                state,
                account_id,
                _runtime_role_name(state, settings),
                json_output=json_output,
            )
            update_resource(
                state,
                "environment",
                {
                    "name": env_name,
                    "intent": True,
                    "vpc_configuration": worker_vpc,
                    "runtime_role_name": worker_role_name,
                },
            )
            with wait_progress(
                "创建 Cloud Worker Environment", json_output=json_output
            ):
                created = client.call_agentkit(
                    "CreateEnvironment",
                    {
                        "Name": env_name,
                        "ClientToken": state["tokens"]["environment_create"],
                        "Config": {
                            **expected_cfg,
                            "AgentKit": {**expected_agentkit, "ApmplusEnable": False},
                            "Iam": {
                                "RoleArn": f"arn:iam::{account_id}:role/{worker_role_name}"
                            },
                        },
                        "Metadata": {"deployment": deployment_name},
                    },
                )
            eid = str(created.get("EnvironmentId") or "")
            if not eid:
                raise RuntimeError("CreateEnvironment 响应缺少 EnvironmentId")
        update_resource(
            state,
            "environment",
            {
                "id": eid,
                "name": env_name,
                "status": "Creating",
                "owned": True,
                "intent": False,
            },
        )

    def _read_env() -> dict[str, Any]:
        env = client.call_agentkit("GetEnvironment", {"EnvironmentId": eid})
        if env.get("EnvironmentId") != eid or env.get("Name") != env_name:
            raise RuntimeError("GetEnvironment 返回的身份与本轮记录不一致")
        current_cfg = env.get("Config") or {}
        if not matches_fields(current_cfg, expected_cfg):
            raise RuntimeError("Worker Environment 配置与当前预期不一致")
        actual = (current_cfg.get("AgentKit") or {}).get("Networking") or {}
        actual_vpc = actual.get("VpcConfiguration") or {}
        subnets = actual_vpc.get("SubnetIds")
        if not (
            matches_ingress(actual, private_only)
            and actual_vpc.get("EnableSharedInternetAccess") is False
            and actual_vpc.get("VpcId") == worker_vpc["VpcId"]
            and isinstance(subnets, list)
            and sorted(subnets) == sorted(worker_vpc["SubnetIds"])
        ):
            raise RuntimeError(
                f"Worker Environment 网络与部署预期不一致（预期 VpcId={worker_vpc['VpcId']}, "
                f"SubnetIds={worker_vpc['SubnetIds']}；实际 VpcId={actual_vpc.get('VpcId')}, "
                f"SubnetIds={subnets}）。入口须为{'仅私网' if private_only else '公私网同时开启'}、共享公网出口须关闭。"
                "如需切换网络，请新建 Worker Environment"
            )
        expected_groups = worker_vpc.get("SecurityGroupIds")
        if expected_groups and actual_vpc.get("SecurityGroupIds") != expected_groups:
            raise RuntimeError(
                f"Worker Environment 出口安全组不一致（预期 SecurityGroupIds={expected_groups}，"
                f"实际 SecurityGroupIds={actual_vpc.get('SecurityGroupIds')}）。"
                "如需切换安全组，请新建 Worker Environment"
            )
        return env

    env = wait_until(
        _read_env,
        lambda e: e.get("Status") == "Active" and bool(e.get("ToolId")),
        lambda e: (
            str(e.get("StatusMessage") or e.get("Status"))
            if str(e.get("Status") or "").lower()
            in {"failed", "error", "deleted", "archived"}
            else None
        ),
        description="Worker Environment Active",
        json_output=json_output,
        report_result=False,
    )
    update_resource(
        state, "environment", {"id": eid, "status": "Active", "owned": True}
    )
    tool_id = str(env["ToolId"])
    update_resource(state, "tool", {"id": tool_id, "status": "Creating", "owned": True})

    def _verify_tool_ingress(tool: dict[str, Any]) -> None:
        if private_only and any(
            str(item.get("NetworkType")).lower() == "public"
            for item in tool.get("NetworkConfigurations") or []
        ):
            raise RuntimeError("仅私网模式下 Worker Tool 仍有公网入口")

    tool = wait_until(
        lambda: client.call_agentkit("GetTool", {"ToolId": tool_id}),
        lambda t: t.get("Status") == "Ready",
        lambda t: (
            str(t.get("Status"))
            if str(t.get("Status") or "").lower() in {"failed", "error", "deleted"}
            else None
        ),
        description="Worker Tool Ready",
        json_output=json_output,
        report_result=False,
    )
    if worker_role_name and tool.get("RoleName") != worker_role_name:
        raise RuntimeError("Worker Tool 执行角色与 Main Runtime 不一致")
    _verify_tool_ingress(tool)
    desired_tool_env = {
        **env_map(tool),
        "MPA_AGENT_ID": mpa_agent_id,
        "CLAW_SPACE_ID": claw_space_id,
    }
    if tool.get("Port") != 8000 or env_map(tool) != desired_tool_env:
        client.call_agentkit(
            "UpdateTool",
            {"ToolId": tool_id, "Port": 8000, "Envs": env_list(desired_tool_env)},
        )
        check = client.call_agentkit("GetTool", {"ToolId": tool_id})
        _verify_tool_ingress(check)
        if check.get("Port") != 8000 or any(
            env_map(check).get(k) != v for k, v in desired_tool_env.items()
        ):
            raise RuntimeError("UpdateTool 回读校验失败")
    update_resource(state, "tool", {"id": tool_id, "status": "Ready", "owned": True})

    store = secrets_store()
    recorded_key = state["resources"].get("api_key") or {}
    if recorded_key.get("id"):
        if not store.load().get("environment_key"):
            raise RuntimeError("Environment API Key 明文缺失，请执行 cleanup 后重建")
    else:
        if recorded_key.get("intent"):
            raise RuntimeError("CreateAPIKey 上次结果未知，请执行 cleanup 后重建")
        update_resource(state, "api_key", {"intent": True})
        key_res = client.call_agentkit(
            "CreateAPIKey",
            {
                "Name": f"{deployment_name}-worker-key",
                "Description": "MPA worker sandbox access",
                "EnvironmentId": eid,
                "EndpointId": endpoint["id"],
                "ClientToken": state["tokens"]["api_key_create"],
            },
        )
        api_key_id = str(key_res.get("ApiKeyId") or "")
        key_val = str(key_res.get("Key") or "")
        if not api_key_id or not key_val:
            raise RuntimeError("CreateAPIKey 未返回 ApiKeyId 或明文 Key")
        store.update(environment_key=key_val)
        update_resource(
            state,
            "api_key",
            {
                "id": api_key_id,
                "name": key_res.get("Name") or f"{deployment_name}-worker-key",
                "status": "active",
                "owned": True,
                "intent": False,
            },
        )
    report_resource(state, "environment", json_output=json_output)
    report_resource(state, "api_key", json_output=json_output)


def _require_ark_endpoint_for_auto_key(base_url: str) -> None:
    endpoint = urlsplit(base_url)
    ark_host = urlsplit(DEFAULT_MODEL_BASE_URL).netloc
    if endpoint.scheme != "https" or endpoint.netloc.lower() not in {
        ark_host,
        f"{ark_host}:443",
    }:
        raise RuntimeError(
            "自动签发的 Ark Key 仅用于方舟官方模型地址，自定义 modelBaseUrl 请显式配置模型 Key"
        )


def _resolve_model_key(
    client: VolcServiceClient,
    state: dict[str, Any],
    config: Any,
    settings: dict[str, Any],
    *,
    skip_probe: bool,
) -> str:
    """优先复用 config.yaml 中的显式模型 Key；未提供时自动签发 Ark API Key。"""
    store = secrets_store()
    project = config.model_project_name or "default"
    explicit = (config.harness.model_api_key or "").strip()
    source = "agent.model[0].apiKey"
    if not explicit:
        raw_runtime_key = config.runtime_template.envs.get("MODEL_API_KEY", "")
        explicit = _expand_env_ref(
            raw_runtime_key, "runtime_template.envs.MODEL_API_KEY", strict=True
        )
        source = "runtime_template.envs.MODEL_API_KEY"

    if explicit:
        model_key = explicit
        update_resource(
            state,
            "model_key",
            {"id": "config", "status": "reused", "source": source, "owned": False},
        )
    else:
        _require_ark_endpoint_for_auto_key(config.model_base_url)
        recorded = state["resources"].get("model_key") or {}
        if recorded.get("id") and recorded.get("owned"):
            saved_key = str(store.load().get("model_api_key") or "")
            if not saved_key:
                raw = client.call(
                    "ark",
                    "GetRawApiKey",
                    {"Id": int(recorded["id"]), "ProjectName": project},
                )
                saved_key = str(raw.get("ApiKey") or "")
            if not saved_key:
                raise RuntimeError("无法获取已创建的 Ark 模型 API Key")
            model_key = saved_key
        else:
            if recorded.get("intent"):
                raise RuntimeError(
                    "ark:CreateApiKey 上次结果未知，请核对 Ark 控制台后重试"
                )
            update_resource(state, "model_key", {"intent": True})
            created = client.call(
                "ark",
                "CreateApiKey",
                {
                    "Name": state["deployment_name"],
                    "ProjectName": project,
                    "Description": "Dedicated MPA deployment",
                    "ResourceInstances": [{"ResourceType": "all", "ResourceId": "*"}],
                },
            )
            key_id = created.get("Id")
            if not key_id:
                raise RuntimeError("ark:CreateApiKey 响应缺少 Id")
            raw = client.call(
                "ark", "GetRawApiKey", {"Id": int(key_id), "ProjectName": project}
            )
            model_key = str(raw.get("ApiKey") or "")
            if not model_key:
                raise RuntimeError("ark:GetRawApiKey 未返回 ApiKey")
            update_resource(
                state,
                "model_key",
                {
                    "id": str(key_id),
                    "status": "active",
                    "source": "ark",
                    "owned": True,
                    "intent": False,
                },
            )

    store.update(model_api_key=model_key)
    model_id = str(settings.get("model") or config.model_id)
    if not skip_probe:
        url = config.model_base_url.rstrip("/") + "/chat/completions"
        try:
            resp = requests.post(
                url,
                headers={"Authorization": "Bearer " + model_key},
                json={
                    "model": model_id,
                    "messages": [{"role": "user", "content": "Reply OK."}],
                    "max_tokens": 8,
                    "thinking": {"type": "disabled"},
                },
                timeout=60,
            )
        except requests.RequestException as exc:
            raise RuntimeError(f"模型推理探活网络错误：{type(exc).__name__}") from None
        if resp.status_code != 200 or not (resp.json() or {}).get("choices"):
            raise RuntimeError(
                f"模型推理探活失败（HTTP {resp.status_code}, model={model_id}）"
            )
    return model_key


def _ensure_skill_space(
    client: VolcServiceClient,
    state: dict[str, Any],
    account_id: str,
    mpa_agent_id: str,
) -> str:
    seed = json.dumps(
        [str(account_id), str(client.control.region), str(mpa_agent_id)],
        separators=(",", ":"),
        ensure_ascii=False,
    )
    space_name = "mpa_skills_" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]
    recorded = state["resources"].get("skill_space") or {}
    if recorded.get("id"):
        return str(recorded["id"])

    matches: list[dict[str, Any]] = []
    page = 1
    while True:
        res = client.call_agentkit(
            "ListSkillSpaces",
            {"Filter": {"Name": space_name}, "PageNumber": page, "PageSize": 100},
            preserve_project=True,
        )
        batch = res.get("Items") or []
        matches.extend(
            item
            for item in batch
            if isinstance(item, dict) and item.get("Name") == space_name
        )
        total = res.get("TotalCount")
        if not batch or (isinstance(total, int) and page * 100 >= total):
            break
        page += 1
    if len(matches) > 1:
        raise RuntimeError(f"发现多个同名 SkillSpace：{space_name}")
    if matches:
        sid = str(matches[0].get("Id") or "")
        if not sid:
            raise RuntimeError("ListSkillSpaces 返回记录缺少 Id")
        update_resource(
            state,
            "skill_space",
            {"id": sid, "name": space_name, "status": "reused", "owned": False},
        )
        return sid

    if recorded.get("intent"):
        raise RuntimeError(
            "CreateSkillSpace 上次结果未知，请核对云端 SkillSpace 后重试"
        )
    gateway = state["resources"].get("exclusive_gateway") or {}
    project = gateway.get("gateway_project") or client.control.project_name or "default"
    update_resource(state, "skill_space", {"name": space_name, "intent": True})
    created = client.call_agentkit(
        "CreateSkillSpace",
        {
            "Name": space_name,
            "Description": f"Skills for MPA agent {state['deployment_name']}-main",
            "Tags": [
                {"Key": "managed_by", "Value": "mpa-deployment"},
                {
                    "Key": "mpa_agent_key",
                    "Value": space_name.removeprefix("mpa_skills_"),
                },
                {"Key": "display_name", "Value": f"{mpa_agent_id} 技能空间"},
            ],
            "ProjectName": project,
        },
        preserve_project=True,
    )
    sid = str(created.get("Id") or "")
    if not sid:
        raise RuntimeError("CreateSkillSpace 响应缺少 Id")
    update_resource(
        state,
        "skill_space",
        {
            "id": sid,
            "name": space_name,
            "status": "Ready",
            "owned": True,
            "intent": False,
        },
    )
    return sid


def _mpa_agent_configuration(
    config: Any, settings: dict[str, Any], state: dict[str, Any]
) -> dict[str, Any]:
    """构建自建 Agent 的 Payload，沿用本轮自动签发的 Ark Key。"""
    desired = copy.deepcopy(agent_configuration(config))
    model_override = str(settings.get("model") or "").strip()
    models = desired["Payload"].get("model")
    if isinstance(models, list) and models and isinstance(models[0], dict):
        model = models[0]
        if model_override:
            model["model"] = model_override
        recorded = state["resources"].get("model_key") or {}
        if (
            recorded.get("source") == "ark"
            and recorded.get("owned") is True
            and not (model.get("apiKey") or model.get("apiKeyName"))
        ):
            _require_ark_endpoint_for_auto_key(model["modelBaseUrl"])
            key = secrets_store().load().get("model_api_key")
            if not key:
                raise RuntimeError(
                    "缺少本轮自动签发的 Ark Key，请先运行 create-agent 恢复"
                )
            model["apiKey"] = key
    return desired


def _bind_existing_agent(
    client: VolcServiceClient,
    state: dict[str, Any],
    agent_id: str,
) -> str:
    """只读核验并绑定用户指定的已有 Active Agent，绝不覆盖修改或标记 owned。"""
    if not _RESOURCE_ID_RE.fullmatch(agent_id):
        raise RuntimeError(f"AgentID 格式无效：{agent_id}")
    recorded = state["resources"].get("agent") or {}
    if recorded.get("id") and recorded["id"] != agent_id:
        raise RuntimeError(
            f"当前部署已绑定 Agent {recorded['id']}，与指定的 --agent-id ({agent_id}) 不一致，请先清理后再更换"
        )
    current = client.call_agentkit("GetAgent", {"AgentID": agent_id})
    returned_id = str(current.get("AgentID") or "").strip()
    if returned_id and returned_id != agent_id:
        raise RuntimeError(f"GetAgent 返回的 AgentID 与指定值不一致：{returned_id}")
    if current.get("Status") != "Active":
        raise RuntimeError(f"指定的 Agent {agent_id} 状态异常：{current.get('Status')}")
    owned = (
        bool(recorded.get("owned", False)) if recorded.get("id") == agent_id else False
    )
    update_resource(
        state,
        "agent",
        {
            "id": agent_id,
            "name": str(current.get("Name") or recorded.get("name") or agent_id),
            "version": current.get("AgentVersion"),
            "status": "Active",
            "owned": owned,
        },
    )
    return agent_id


def _bind_existing_skill_space(
    client: VolcServiceClient,
    state: dict[str, Any],
    skill_space_id: str,
) -> str:
    """只读核验并绑定用户指定的已有 SkillSpace，绝不覆盖修改或标记 owned。"""
    if not _RESOURCE_ID_RE.fullmatch(skill_space_id):
        raise RuntimeError(f"SkillSpace ID 格式无效：{skill_space_id}")
    recorded = state["resources"].get("skill_space") or {}
    if recorded.get("id") and recorded["id"] != skill_space_id:
        raise RuntimeError(
            f"当前部署已绑定 SkillSpace {recorded['id']}，与指定的 --skill-space-id ({skill_space_id}) 不一致，请先清理后再更换"
        )
    current = client.call_agentkit(
        "GetSkillSpace", {"Id": skill_space_id}, preserve_project=True
    )
    returned_id = str(current.get("Id") or "").strip()
    if returned_id and returned_id != skill_space_id:
        raise RuntimeError(f"GetSkillSpace 返回的 Id 与指定值不一致：{returned_id}")
    status = str(current.get("Status") or "").strip()
    if status.lower() in {"deleted", "deleting", "failed", "error", "archived"}:
        raise RuntimeError(f"指定的 SkillSpace {skill_space_id} 状态异常：{status}")
    owned = (
        bool(recorded.get("owned", False))
        if recorded.get("id") == skill_space_id
        else False
    )
    update_resource(
        state,
        "skill_space",
        {
            "id": skill_space_id,
            "name": str(current.get("Name") or recorded.get("name") or skill_space_id),
            "status": "reused",
            "owned": owned,
        },
    )
    return skill_space_id


def _sync_owned_agent_payload(
    client: VolcServiceClient,
    state: dict[str, Any],
    config: Any,
    settings: dict[str, Any],
    *,
    agent_id: str,
    require_agent_loop_match: bool = False,
) -> tuple[int, bool]:
    """回读当前 Active Agent，对比完整 config.yaml Payload，仅在有差异时调用 UpdateAgent。"""
    current = client.call_agentkit("GetAgent", {"AgentID": agent_id})
    returned_id = str(current.get("AgentID") or "").strip()
    if returned_id and returned_id != agent_id:
        raise RuntimeError(f"GetAgent 返回的 AgentID 与指定值不一致：{returned_id}")
    if current.get("Status") != "Active":
        raise RuntimeError(f"Agent {agent_id} 状态异常：{current.get('Status')}")
    version = current.get("AgentVersion")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise RuntimeError("GetAgent 缺少有效的 AgentVersion，无法更新 Agent")
    if (
        require_agent_loop_match
        and current.get("AgentLoop")
        and current.get("AgentLoop") != config.harness.agent_loop
    ):
        raise RuntimeError(
            "agent.agent_loop 仅支持创建时设置，不能通过 update-agent 修改"
        )

    desired = _mpa_agent_configuration(config, settings, state)
    if agent_configuration_matches(current, desired):
        update_resource(state, "agent", {"version": version, "status": "Active"})
        return version, False

    try:
        updated = client.call_agentkit(
            "UpdateAgent",
            {
                "AgentID": agent_id,
                "AgentVersion": version,
                "ClientToken": uuid.uuid4().hex,
                **desired,
            },
        )
    except HarnessInfraError as exc:
        if exc.status_code != 409:
            raise
        recheck = client.call_agentkit("GetAgent", {"AgentID": agent_id})
        if not agent_configuration_matches(recheck, desired):
            raise
        recheck_version = recheck.get("AgentVersion")
        if (
            not isinstance(recheck_version, int)
            or isinstance(recheck_version, bool)
            or recheck_version < 1
        ):
            raise RuntimeError(
                "GetAgent 缺少有效的 AgentVersion，无法更新 Agent"
            ) from exc
        update_resource(
            state, "agent", {"version": recheck_version, "status": "Active"}
        )
        return recheck_version, True

    updated_id = str(updated.get("AgentID") or "").strip()
    new_version = updated.get("AgentVersion")
    if (
        (updated_id and updated_id != agent_id)
        or updated.get("Status") != "Active"
        or not isinstance(new_version, int)
        or isinstance(new_version, bool)
        or new_version <= version
    ):
        raise RuntimeError("UpdateAgent 未返回当前 Active Agent 的新版本")
    update_resource(state, "agent", {"version": new_version, "status": "Active"})
    return new_version, True


def step_create_agent(
    client: VolcServiceClient,
    state: dict[str, Any],
    config: Any,
    settings: dict[str, Any],
    *,
    skip_model_probe: bool = False,
    json_output: bool = False,
) -> None:
    """步骤 5：准备模型 Key，创建或复用 Agent 与 SkillSpace。"""
    emit(
        "step",
        "准备模型 Key、CreateAgent 与 SkillSpace",
        json_output=json_output,
        step=5,
    )
    account_id = ensure_account_id(client, state)
    deployment_name = state["deployment_name"]
    _, mpa_agent_id = compute_internal_identity(account_id, deployment_name)

    requested_agent_id = str(settings.get("agent_id") or "").strip()
    requested_skill_space_id = str(settings.get("skill_space_id") or "").strip()
    recorded_agent = state["resources"].get("agent") or {}
    agent_id = recorded_agent.get("id")
    runtime = (
        _require_resource(state, "runtime", "bootstrap-runtime")
        if not requested_agent_id and not agent_id
        else {}
    )
    _resolve_model_key(client, state, config, settings, skip_probe=skip_model_probe)

    if requested_agent_id:
        agent_id = _bind_existing_agent(client, state, requested_agent_id)
    elif agent_id:
        if recorded_agent.get("owned") is False:
            agent_id = _bind_existing_agent(client, state, str(agent_id))
        else:
            _sync_owned_agent_payload(
                client,
                state,
                config,
                settings,
                agent_id=str(agent_id),
            )
    else:
        env = _require_resource(state, "environment", "create-environment")
        desired = _mpa_agent_configuration(config, settings, state)
        agent_name = (
            str(settings.get("agent_name") or "").strip() or f"{deployment_name}-agent"
        )
        agent_description = (
            str(settings.get("agent_description") or "").strip()
            or "MPA runtime configuration"
        )
        res = client.call_agentkit(
            "CreateAgent",
            {
                "Name": agent_name,
                "Description": agent_description,
                **desired,
                "AgentLoop": config.harness.agent_loop,
                "RuntimeId": runtime["id"],
                "EnvironmentId": env["id"],
                "Metadata": {
                    "default_environment_id": env["id"],
                    "deployment": deployment_name,
                },
                "ClientToken": state["tokens"]["harness_create"],
            },
        )
        agent_id = str(res.get("AgentID") or "")
        if not agent_id or res.get("Status") != "Active":
            raise RuntimeError("CreateAgent 未返回 Active 状态的 AgentID")
        update_resource(
            state,
            "agent",
            {
                "id": agent_id,
                "name": res.get("Name") or agent_name,
                "version": res.get("AgentVersion"),
                "status": res.get("Status"),
                "owned": True,
            },
        )

    if requested_skill_space_id:
        skill_space_id = _bind_existing_skill_space(
            client, state, requested_skill_space_id
        )
    else:
        skill_space_id = _ensure_skill_space(client, state, account_id, mpa_agent_id)
    emit(
        "completed",
        "Agent 与 SkillSpace 已就绪",
        json_output=json_output,
        agent_id=agent_id,
        skill_space_id=skill_space_id,
    )


def step_update_agent(
    client: VolcServiceClient,
    state: dict[str, Any],
    config: Any,
    settings: dict[str, Any],
    *,
    json_output: bool = False,
) -> None:
    """按共享 config.yaml 的 agent 配置更新当前自建 Agent Payload，拒绝修改外部复用 Agent。"""
    emit("step", "更新 Agent Payload", json_output=json_output)
    ensure_account_id(client, state)
    recorded = state["resources"].get("agent") or {}
    agent_id = str(recorded.get("id") or "")
    if not agent_id:
        raise RuntimeError("尚未创建 Agent，请先执行 create-agent 或 create-mpa")
    requested_agent_id = str(settings.get("agent_id") or "").strip()
    if requested_agent_id and requested_agent_id != agent_id:
        raise RuntimeError(
            f"当前部署已绑定 Agent {agent_id}，与指定的 --agent-id ({requested_agent_id}) 不一致"
        )
    if recorded.get("owned") is False:
        raise RuntimeError(
            f"当前绑定的 Agent {agent_id} 为外部复用资源，update-agent 不会修改外部 Agent"
        )
    version, updated = _sync_owned_agent_payload(
        client,
        state,
        config,
        settings,
        agent_id=agent_id,
        require_agent_loop_match=True,
    )
    emit(
        "completed",
        "Agent Payload 已更新" if updated else "Agent Payload 配置一致，保持不变",
        json_output=json_output,
        agent_id=agent_id,
        version=version,
        updated=updated,
    )


def _openviking_suffix(account_id: str, region: str, mpa_agent_id: str) -> str:
    seed = json.dumps(
        [str(account_id), str(region), str(mpa_agent_id)],
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:24]


def _openviking_request_body(
    account_id: str, region: str, mpa_agent_id: str, project: str
) -> dict[str, Any]:
    """构建不含密钥的 OpenViking 建库非秘密意图。"""
    suffix = _openviking_suffix(account_id, region, mpa_agent_id)
    return {
        "Name": "mpa_ov_" + suffix,
        "Description": "mpa-openviking:v1:" + suffix,
        "Project": project,
        "Version": "enterprise",
        "VLM": {
            "ModelName": "doubao-seed-2.0-lite",
            "ModelVersion": "260428",
            "Credentials": [
                {
                    "Source": "volcengine",
                    "EndpointID": "doubao-seed-2-0-lite-260428",
                }
            ],
        },
        "Embedding": {
            "ModelName": "doubao-embedding-vision",
            "ModelVersion": "251215",
            "Credentials": [
                {
                    "Source": "volcengine",
                    "EndpointID": "doubao-embedding-vision-251215",
                }
            ],
        },
    }


def _validate_openviking_model_key(value: Any) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 512
        or value.startswith("<")
        or "*" in value
        or any(ch.isspace() for ch in value)
    ):
        raise RuntimeError(
            "secrets.json 中的模型 API Key 无效，无法创建 OpenViking 知识库"
        )
    return value


def _validate_openviking_library(
    row: dict[str, Any], resource_id: str, expected: dict[str, Any]
) -> None:
    if row.get("ResourceID") != resource_id or any(
        row.get(key) != expected[key]
        for key in ("Name", "Description", "Project", "Version")
    ):
        raise RuntimeError(
            f"OpenViking 知识库 {resource_id} 归属或配置与当前部署不一致"
        )
    for field in ("VLM", "Embedding"):
        actual = row.get(field)
        want = expected[field]
        if not isinstance(actual, dict) or not isinstance(want, dict):
            raise RuntimeError(f"OpenViking 知识库 {resource_id} 的 {field} 字段无效")
        if actual.get("ModelVersion") != want["ModelVersion"] or str(
            actual.get("ModelName", "")
        ).replace(".", "-") != str(want["ModelName"]).replace(".", "-"):
            raise RuntimeError(f"OpenViking 知识库 {resource_id} 的 {field} 模型不匹配")
        actual_creds = actual.get("Credentials")
        want_creds = want.get("Credentials")
        if (
            not isinstance(actual_creds, list)
            or not isinstance(want_creds, list)
            or len(actual_creds) != len(want_creds)
        ):
            raise RuntimeError(
                f"OpenViking 知识库 {resource_id} 的 {field} 凭据结构无效"
            )
        for cred, desired in zip(actual_creds, want_creds, strict=True):
            if (
                not isinstance(cred, dict)
                or cred.get("Source") != desired["Source"]
                or cred.get("EndpointID") != desired["EndpointID"]
            ):
                raise RuntimeError(
                    f"OpenViking 知识库 {resource_id} 的 {field} 凭据配置不匹配"
                )


def _with_openviking_wire_model_key(
    expected: dict[str, Any], model_key: str
) -> dict[str, Any]:
    wire = copy.deepcopy(expected)
    for field in ("VLM", "Embedding"):
        for credential in wire[field]["Credentials"]:
            credential["ApiKey"] = model_key
    return wire


def step_create_openviking(
    client: VolcServiceClient,
    state: dict[str, Any],
    config: Any,
    settings: dict[str, Any],
    *,
    skip_model_probe: bool = False,
    json_output: bool = False,
) -> None:
    """步骤 6：自动创建并校验 OpenViking 知识库，默认开启，可通过配置或参数关闭。"""
    emit("step", "创建并校验 OpenViking 知识库", json_output=json_output, step=6)
    if not settings.get("openviking_enabled", True):
        emit("completed", "已关闭 OpenViking 自动建库，跳过", json_output=json_output)
        return
    if client.control.region != OPENVIKING_SUPPORTED_REGION:
        raise RuntimeError(
            "OpenViking 自动建库当前仅支持火山引擎 cn-beijing 地域；如需跳过请传入 "
            "--disable-openviking 或在 config.yaml 中设置 mpa.openviking.enabled: false"
        )
    account_id = ensure_account_id(client, state)
    requested_agent_id = str(settings.get("agent_id") or "").strip()
    if requested_agent_id:
        _bind_existing_agent(client, state, requested_agent_id)
    _require_resource(state, "agent", "create-agent 或传入 --agent-id")
    _, mpa_agent_id = compute_internal_identity(account_id, state["deployment_name"])
    project = (config.control.project_name or "default").strip() or "default"
    expected = _openviking_request_body(
        account_id, client.control.region, mpa_agent_id, project
    )
    recorded = state["resources"].get("openviking") or {}
    if recorded.get("request") and recorded["request"] != expected:
        raise RuntimeError("OpenViking 建库配置已变化，无法沿用当前部署状态")

    store = secrets_store()
    resource_id = str(recorded.get("id") or "")
    if not resource_id:
        if recorded.get("intent"):
            raise RuntimeError(
                "CreateOpenVikingCollection 上次结果未知，请先在 OpenViking 控制台核对后再重试"
            )
        if not store.load().get("model_api_key") and (
            requested_agent_id
            or (state["resources"].get("agent") or {}).get("owned") is False
        ):
            _resolve_model_key(
                client, state, config, settings, skip_probe=skip_model_probe
            )
        model_key = _validate_openviking_model_key(store.load().get("model_api_key"))
        update_resource(
            state,
            "openviking",
            {
                "name": expected["Name"],
                "project": project,
                "request": expected,
                "intent": True,
                "owned": True,
            },
        )
        wire = _with_openviking_wire_model_key(expected, model_key)
        try:
            with wait_progress(
                "调用 vikingdb:CreateOpenVikingCollection", json_output=json_output
            ):
                created = client.call("vikingdb", "CreateOpenVikingCollection", wire)
        except HarnessInfraError as exc:
            if (exc.code or "") in _OPENVIKING_EXPLICIT_REJECTION_CODES:
                update_resource(state, "openviking", {"intent": False})
                raise
            raise RuntimeError(
                "CreateOpenVikingCollection 结果未知，请先在 OpenViking 控制台核对后再重试"
            ) from None
        except RuntimeError:
            raise RuntimeError(
                "CreateOpenVikingCollection 结果未知，请先在 OpenViking 控制台核对后再重试"
            ) from None

        ident = created.get("ResourceID")
        if (
            created.get("Success") is not True
            or not isinstance(ident, str)
            or not _OPENVIKING_RESOURCE_ID_RE.fullmatch(ident)
        ):
            raise RuntimeError(
                "CreateOpenVikingCollection 返回结果异常，请核对 OpenViking 控制台"
            )
        resource_id = ident
        update_resource(
            state,
            "openviking",
            {
                "id": resource_id,
                "name": expected["Name"],
                "project": project,
                "url": OPENVIKING_DATA_URL,
                "request": expected,
                "status": "INIT",
                "owned": True,
                "intent": False,
            },
        )

    def _read_ov() -> dict[str, Any]:
        row = client.call(
            "vikingdb", "GetOpenVikingCollection", {"ResourceID": resource_id}
        )
        _validate_openviking_library(row, resource_id, expected)
        return row

    def _ov_failed(row: dict[str, Any]) -> str | None:
        status = str(row.get("Status") or "")
        if status == "FAILED":
            return f"OpenViking 知识库 {resource_id} 初始化失败"
        if status not in {"INIT", "READY"}:
            return f"OpenViking 知识库 {resource_id} 返回异常状态：{status}"
        return None

    wait_until(
        _read_ov,
        lambda row: row.get("Status") == "READY",
        _ov_failed,
        description="OpenViking 知识库 READY",
        json_output=json_output,
        report_result=False,
    )

    if not store.load().get("openviking_api_key"):
        key_result = client.call(
            "vikingdb",
            "AccessOpenVikingApiKey",
            {"ResourceID": resource_id, "UserID": "default"},
        )
        raw_key = key_result.get("ApiKey")
        if (
            key_result.get("UserID", "default") != "default"
            or not isinstance(raw_key, str)
            or not raw_key.strip()
            or len(raw_key) > 4096
            or "*" in raw_key
        ):
            raise RuntimeError("AccessOpenVikingApiKey 返回了无效的数据面 API Key")
        store.update(openviking_api_key=raw_key)

    update_resource(
        state,
        "openviking",
        {
            "id": resource_id,
            "name": expected["Name"],
            "project": project,
            "url": OPENVIKING_DATA_URL,
            "request": expected,
            "status": "READY",
            "owned": True,
            "intent": False,
        },
    )
    emit(
        "completed",
        "OpenViking 知识库已就绪",
        json_output=json_output,
        resource_id=resource_id,
        name=expected["Name"],
        url=OPENVIKING_DATA_URL,
    )


def _build_mpa_runtime_envs(
    *,
    account_id: str,
    region: str,
    deployment_name: str,
    gateway_id: str,
    tool_id: str,
    agent_id: str,
    skill_space_id: str,
    model_id: str,
    model_base_url: str,
    pg: dict[str, str],
    model_api_key: str,
    mcp_secret: str,
    private_only: bool = False,
    openviking_resource_id: str = "",
    openviking_url: str = "",
    openviking_api_key: str = "",
) -> dict[str, str]:
    """构建 MPA Main Runtime 环境变量（不包含 O11YAGENT_ATTR_CLAW_SPACE_ID）。"""
    claw_space_id, mpa_agent_id = compute_internal_identity(account_id, deployment_name)
    envs = {
        **pg,
        "MODEL_AGENT_API_BASE": model_base_url,
        "MODEL_AGENT_PROVIDER": "openai",
        "MODEL_AGENT_NAME": model_id,
        "MPA_CODEX_WORKER_DEFAULT_MODEL": model_id,
        "MCP_TOKEN_SECRET": mcp_secret,
        "MPA_MAIN_RUNTIME": "codex_main",
        "MPA_EXECUTION_ARCHITECTURE": "codex_worker",
        "MPA_AGENTKIT_MODE": "false",
        "MPA_CODEX_WORKER_TOOL_ID": tool_id,
        "MPA_CODEX_WORKER_ENDPOINT_PREFERENCE": "private" if private_only else "public",
        "MPA_CODEX_WORKER_ALLOW_PUBLIC_FALLBACK": "false" if private_only else "true",
        "MPA_SANDBOX_PAUSE_RESUME_ENABLED": "true",
        "SESSION_BACKEND": "postgresql",
        "CHANNEL_BACKEND": "postgresql",
        "SCHEDULED_TASK_BACKEND": "postgresql",
        "MPA_META_STARTUP_ENABLED": "false",
        "IDENTITY_STARTUP_ENABLED": "false",
        "IM_GATEWAY_STARTUP_ENABLED": "false",
        "CHANNEL_ADMIN_AUTH_MODE": "runtime_key",
        "MPA_AUTH_WATCH_ENABLED": "true",
        "AGENTNATIVE_MANAGED_AUTH": "true",
        "AGENTNATIVE_SERVER_URL": DEFAULT_AGENTNATIVE_URL,
        "A2A_TIP_VERIFY_ENABLED": "false",
        "DISABLE_JWT_AUTH": "true",
        "ENABLE_A2A": "true",
        "LLM_PREWARM": "false",
        "OPENVIKING_ENABLED": "false",
        "APPCENTER_RESOURCE_DISCOVERY_ENABLED": "false",
        "CLAW_SPACE_ID": claw_space_id,
        "MPA_AGENT_ID": mpa_agent_id,
        "MPA_WORKLOAD_POOL_NAME": STUDIO_WORKLOAD_POOL_NAME,
        "MPA_WORKLOAD_IDENTITY_NAME": STUDIO_WORKLOAD_IDENTITY_NAME,
        "MPA_FEISHU_EXCLUSIVE_GATEWAY_ID": gateway_id,
        "MPA_FEISHU_EXCLUSIVE_PUBLIC_IM_ENDPOINT": "false" if private_only else "true",
        "ENABLE_APMPLUS": "true",
        "FORCE_APMPLUS_EXPORTER_REGISTRATION": "true",
        "APMPLUS_TRACE_CONTENT": "false",
        "OBSERVABILITY_OPENTELEMETRY_TRACE_CONTENT": "true",
        "OBSERVABILITY_OPENTELEMETRY_APMPLUS_ENDPOINT": f"http://apmplus-{region}.volces.com:4317",
        "OTEL_EXPERIMENTAL_RESOURCE_DETECTORS": "otel,process",
        "OTEL_PYTHON_DISABLED_INSTRUMENTATIONS": "sqlalchemy,asyncpg,psycopg,psycopg2,dbapi",
        "OTEL_RESOURCE_ATTRIBUTES": "apmplus.business_carrier=agentkit_runtime",
        "OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT": "2048",
    }
    if model_api_key:
        envs["MODEL_AGENT_API_KEY"] = model_api_key
    if agent_id:
        envs["MPA_HARNESS_ID"] = agent_id
        envs["MPA_AKX_DEFAULT_AGENT_ID"] = agent_id
    if skill_space_id:
        envs["SKILL_SPACE_ID"] = skill_space_id
    if openviking_resource_id:
        if not openviking_url or not openviking_api_key:
            raise ValueError("OpenViking 配置不完整：缺少 URL 或 API Key")
        envs.update(
            {
                "OPENVIKING_ENABLED": "true",
                "OPENVIKING_URL": openviking_url,
                "OPENVIKING_RESOURCE_ID": openviking_resource_id,
                "OPENVIKING_API_KEY": openviking_api_key,
                "OPENVIKING_USER": "default",
            }
        )
    return envs


def runtime_storage_matches(runtime: dict[str, Any], session_store_id: str) -> bool:
    if not session_store_id:
        return True
    env = {key.upper(): value for key, value in env_map(runtime).items()}
    return runtime.get("SessionStoreId") == session_store_id and not any(
        env.get(key) for key in PG_ALL_KEYS
    )


def _reconcile_runtime_by_name(
    client: VolcServiceClient,
    *,
    runtime_name: str,
    runtime_project: str,
    role_name: str,
    mcp_secret: str,
    gateway_id: str,
    vpc_id: str,
    subnet_ids: list[str],
    session_store_id: str = "",
    egress_vpc: dict[str, Any] | None = None,
    private_only: bool = False,
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    seen_tokens: set[str] = set()
    next_token: str | None = None
    while True:
        req: dict[str, Any] = {"Name": runtime_name, "MaxResults": 100}
        if next_token:
            req["NextToken"] = next_token
        res = client.call_agentkit("ListRuntimes", req, project_name=runtime_project)
        page = res.get("AgentKitRuntimes")
        if page is None:
            page = res.get("Items")
        if not isinstance(page, list):
            raise TypeError("ListRuntimes 响应缺少 AgentKitRuntimes/Items 列表")
        rows.extend(item for item in page if isinstance(item, dict))
        token = res.get("NextToken")
        if not token:
            break
        if not isinstance(token, str) or token in seen_tokens:
            raise RuntimeError("ListRuntimes 返回了重复或无效的 NextToken")
        seen_tokens.add(token)
        next_token = token
    matches = [item for item in rows if item.get("Name") == runtime_name]
    if len(matches) != 1:
        raise RuntimeError(
            f"CreateRuntimeTemplate 结果未知，且按名称 {runtime_name} 未找到唯一 Runtime"
        )
    rid = str(matches[0].get("RuntimeId") or "")
    runtime = client.call_agentkit("GetRuntime", {"RuntimeId": rid})
    if (
        runtime.get("RuntimeId") != rid
        or runtime.get("RoleName") != role_name
        or env_map(runtime).get("MCP_TOKEN_SECRET") != mcp_secret
        or not runtime_storage_matches(runtime, session_store_id)
    ):
        raise RuntimeError("云端同名 Runtime 与本轮部署身份或配置不一致")
    verify_runtime_gateway(
        runtime,
        gateway_id=gateway_id,
        vpc_id=vpc_id,
        subnet_ids=subnet_ids,
        egress_vpc=egress_vpc,
        private_only=private_only,
    )
    return runtime


def step_create_runtime_template(
    client: VolcServiceClient,
    state: dict[str, Any],
    config: Any,
    settings: dict[str, Any],
    *,
    bootstrap_only: bool = False,
    skip_model_probe: bool = False,
    skip_verify: bool = False,
    json_output: bool = False,
) -> dict[str, Any]:
    """创建 Main Runtime，或将已创建的 Runtime 更新为完整配置并发布。"""
    emit(
        "step",
        "创建 Main Runtime (CreateRuntimeTemplate)"
        if bootstrap_only
        else "更新并发布 Main Runtime (UpdateRuntime)",
        json_output=json_output,
        step=4 if bootstrap_only else 7,
    )
    account_id = ensure_account_id(client, state)
    role_name = _runtime_role_name(state, settings)
    gateway = _require_resource(state, "exclusive_gateway", "create-route")
    private_only = _private_only(state)
    endpoint = _require_resource(state, "endpoint", "create-route")
    session_store = state["resources"].get("session_store")
    session_store_id = ""
    if session_store:
        if session_store.get("status") != "Ready":
            raise RuntimeError("Session Store 尚未就绪，请先执行 create-database")
        session_store_id = _require_resource(state, "session_store", "create-database")[
            "id"
        ]
    else:
        _require_resource(state, "postgres", "create-database")
    runtime_project = (
        gateway.get("gateway_project") or config.control.project_name or "default"
    )
    if session_store and session_store["project_name"] != runtime_project:
        raise RuntimeError("Session Store 与 Main Runtime 必须位于同一项目")
    _require_resource(state, "environment", "create-environment")
    tool = _require_resource(state, "tool", "create-environment")
    _require_resource(state, WORKER_CRED_RESOURCE, "create-environment")
    secrets = secrets_store().load()
    agent: dict[str, Any] = {}
    skill_space: dict[str, Any] = {}
    if not bootstrap_only:
        requested_agent_id = str(settings.get("agent_id") or "").strip()
        requested_skill_space_id = str(settings.get("skill_space_id") or "").strip()
        if requested_agent_id:
            _bind_existing_agent(client, state, requested_agent_id)
        if requested_skill_space_id:
            _bind_existing_skill_space(client, state, requested_skill_space_id)
        agent = _require_resource(state, "agent", "create-agent 或传入 --agent-id")
        skill_space = _require_resource(
            state, "skill_space", "create-agent 或传入 --skill-space-id"
        )
        if not secrets.get("model_api_key") and (
            requested_agent_id or agent.get("owned") is False
        ):
            _resolve_model_key(
                client, state, config, settings, skip_probe=skip_model_probe
            )
            secrets = secrets_store().load()
    pg = {} if session_store_id else secrets.get("pg") or {}
    env_key = str(secrets.get("environment_key") or "")
    model_api_key = str(secrets.get("model_api_key") or "")
    mcp_secret = str(secrets.get("mcp_secret") or "")
    if (not session_store_id and not pg) or not env_key or not mcp_secret:
        raise RuntimeError("私有 secrets.json 缺少 PG、Worker Key 或 MCP Secret")
    if not bootstrap_only and not model_api_key:
        raise RuntimeError("私有 secrets.json 缺少 Model Key，请先执行 create-agent")

    ov_toggle = settings.get("openviking_enabled")
    ov_res = state["resources"].get("openviking") or {}
    ov_resource_id = ""
    ov_url = ""
    ov_api_key = ""
    if not bootstrap_only and (
        ov_toggle is True or (ov_toggle is None and ov_res.get("id"))
    ):
        if ov_toggle is True:
            ov_res = _require_resource(state, "openviking", "create-openviking")
        ov_resource_id = str(ov_res.get("id") or "")
        ov_url = str(ov_res.get("url") or OPENVIKING_DATA_URL)
        ov_api_key = str(secrets.get("openviking_api_key") or "")
        if not ov_api_key:
            raise RuntimeError(
                "私有 secrets.json 缺少 OpenViking API Key，请先执行 create-openviking"
            )

    role_name = _prepare_runtime_role(
        client, state, account_id, role_name, json_output=json_output
    )

    deployment_name = state["deployment_name"]
    runtime_name = f"{deployment_name}-main"
    base_values = _build_mpa_runtime_envs(
        account_id=account_id,
        region=client.control.region,
        deployment_name=deployment_name,
        gateway_id=gateway["id"],
        tool_id=tool["id"],
        agent_id=agent.get("id", ""),
        skill_space_id=skill_space.get("id", ""),
        model_id=settings["model"],
        model_base_url=config.model_base_url,
        pg=pg,
        model_api_key=model_api_key,
        mcp_secret=mcp_secret,
        private_only=private_only,
        openviking_resource_id=ov_resource_id,
        openviking_url=ov_url,
        openviking_api_key=ov_api_key,
    )
    bootstrap_envs = bootstrap_environment(base_values)

    recorded_rt = state["resources"].get("runtime") or {}
    rid = recorded_rt.get("id")
    # 续跑时核对首次提交的网络，兼容已有部署记录。
    recorded_vpc = recorded_rt.get("vpc_configuration") or {}
    vpc_id = recorded_vpc.get("VpcId") or gateway["vpc_id"]
    subnet_ids = recorded_vpc.get("SubnetIds") or gateway["subnet_ids"]
    egress_vpc = recorded_rt.get("egress_vpc_configuration")
    if not rid:
        if recorded_rt.get("intent"):
            reconciled = _reconcile_runtime_by_name(
                client,
                runtime_name=runtime_name,
                runtime_project=runtime_project,
                role_name=role_name,
                mcp_secret=mcp_secret,
                gateway_id=gateway["id"],
                vpc_id=vpc_id,
                subnet_ids=subnet_ids,
                session_store_id=session_store_id,
                egress_vpc=egress_vpc,
                private_only=private_only,
            )
            rid = str(reconciled["RuntimeId"])
        else:
            main_image, _ = pin_images(
                state,
                main_image=settings["main_image"],
                worker_image=settings["worker_image"],
                save_fn=save_state,
            )
            egress_vpc = settings.get("runtime_egress_vpc")
            if egress_vpc and "VpcId" not in egress_vpc:
                egress_vpc = {**egress_vpc, "VpcId": vpc_id, "SubnetIds": subnet_ids}
            update_resource(
                state,
                "runtime",
                {
                    "name": runtime_name,
                    "project_name": runtime_project,
                    "vpc_configuration": {"VpcId": vpc_id, "SubnetIds": subnet_ids},
                    "egress_vpc_configuration": egress_vpc,
                    "intent": True,
                },
            )
            request_body = {
                "Name": runtime_name,
                "ClientToken": state["tokens"]["runtime_create"],
                "ArtifactType": "image",
                "GatewayMode": "Exclusive",
                "GatewayInstanceId": gateway["id"],
                "ImageUrl": main_image,
                **({"SessionStoreId": session_store_id} if session_store_id else {}),
                "RoleName": role_name,
                "Command": DEFAULT_RUNTIME_COMMAND,
                "Resources": {
                    "CpuMilli": 2000,
                    "MemoryMiB": 4096,
                    "MinReplicas": 1,
                    "MaxReplicas": 1,
                },
                "MaxConcurrency": 100,
                "ApmplusEnable": True,
                "AuthorizerConfiguration": {
                    "KeyAuth": {
                        "ApiKeyLocation": "Header",
                        "ApiKeyName": "Authorization",
                    }
                },
                "NetworkConfiguration": {
                    "EnablePublicNetwork": not private_only,
                    "EnablePrivateNetwork": True,
                    "VpcConfiguration": {
                        "VpcId": vpc_id,
                        "SubnetIds": subnet_ids,
                        "EnableSharedInternetAccess": False,
                    },
                },
                "Tags": MPA_RUNTIME_TAGS,
                "Envs": bootstrap_envs,
            }
            if egress_vpc:
                request_body["EgressNetworkConfiguration"] = {
                    "EnablePrivateNetwork": True,
                    "VpcConfiguration": egress_vpc,
                }
            with wait_progress("调用 CreateRuntimeTemplate", json_output=json_output):
                created = client.call_agentkit(
                    "CreateRuntimeTemplate",
                    request_body,
                    project_name=runtime_project,
                )
            rid = str(created.get("RuntimeId") or "")
            if not rid:
                raise RuntimeError("CreateRuntimeTemplate 响应缺少 RuntimeId")
        update_resource(
            state,
            "runtime",
            {
                "id": rid,
                "name": runtime_name,
                "project_name": runtime_project,
                "status": "Creating",
                "owned": True,
                "intent": False,
            },
        )

    runtime = wait_until(
        lambda: client.call_agentkit("GetRuntime", {"RuntimeId": rid}),
        lambda r: (
            r.get("Status") in {"Ready", "UnReleased"}
            and bool(runtime_endpoint(r, private_only=private_only))
        ),
        lambda r: (
            str(r.get("StatusMessage") or r.get("Status"))
            if r.get("Status") in {"Error", "Aborted", "Failed", "Deleting", "Deleted"}
            else None
        ),
        description="Runtime 初始就绪",
        json_output=json_output,
        report_result=False,
    )
    verify_runtime_gateway(
        runtime,
        gateway_id=gateway["id"],
        vpc_id=vpc_id,
        subnet_ids=subnet_ids,
        egress_vpc=egress_vpc,
        private_only=private_only,
    )
    if (
        runtime.get("RuntimeId") != rid
        or runtime.get("RoleName") != role_name
        or env_map(runtime).get("MCP_TOKEN_SECRET") != mcp_secret
        or not runtime_storage_matches(runtime, session_store_id)
    ):
        raise RuntimeError("Runtime 所有权或配置核验失败")

    if bootstrap_only:
        if recorded_rt.get("status") != "Ready":
            update_resource(state, "runtime", {"status": "Bootstrapped"})
        emit(
            "completed",
            "Main Runtime 已取得 RuntimeId",
            json_output=json_output,
            runtime_id=rid,
        )
        return runtime

    base_url = runtime_endpoint(runtime, private_only=private_only)
    runtime_key = runtime_api_key(runtime)
    final_values = {
        **base_values,
        "ANTHROPIC_BASE_URL": endpoint["base_url"],
        "ANTHROPIC_ENVIRONMENT_KEY": env_key,
        "MA_SANDBOX_ENVIRONMENT_KEY": env_key,
        "AGENTKIT_RUNTIME_ID": rid,
        "OBSERVABILITY_OPENTELEMETRY_APMPLUS_SERVICE_NAME": (
            f"{rid}.{runtime.get('Name') or runtime_name}"
        ),
        "CODEX_WORKER_MCP_PUBLIC_URL": base_url + "/mcp/",
        "A2A_PUBLIC_URL": base_url,
        "CODEX_MCP_RUNTIME_API_KEY": runtime_key,
        "MPA_META_STARTUP_ENABLED": "true",
        "IM_GATEWAY_STARTUP_ENABLED": "false",
    }

    current_envs = env_map(runtime)
    current_tags = {
        str(t.get("Key")): str(t.get("Value"))
        for t in (runtime.get("Tags") or [])
        if isinstance(t, dict) and t.get("Key") is not None
    }
    managed_tags = {t["Key"]: t["Value"] for t in MPA_RUNTIME_TAGS}
    merged_tags = [
        {"Key": k, "Value": v} for k, v in (current_tags | managed_tags).items()
    ]

    needs_update = (
        any(current_envs.get(k) != v for k, v in final_values.items())
        or (
            ov_toggle is False
            and any(
                k in current_envs
                for k in (
                    "OPENVIKING_URL",
                    "OPENVIKING_RESOURCE_ID",
                    "OPENVIKING_API_KEY",
                    "OPENVIKING_USER",
                )
            )
        )
        or runtime.get("ApmplusEnable") is not True
        or runtime.get("MaxConcurrency") != 100
        or any(current_tags.get(k) != v for k, v in managed_tags.items())
    )
    if needs_update:
        merged_envs = {**current_envs, **final_values}
        if session_store_id:
            # The platform re-injects credentials from the binding on release.
            merged_envs = {
                k: v
                for k, v in merged_envs.items()
                if not k.upper().startswith("DATABASE_POSTGRESQL_")
            }
        if ov_toggle is False:
            for stale_ov_key in (
                "OPENVIKING_URL",
                "OPENVIKING_RESOURCE_ID",
                "OPENVIKING_API_KEY",
                "OPENVIKING_USER",
            ):
                merged_envs.pop(stale_ov_key, None)
        with wait_progress("UpdateRuntime 发布完整配置", json_output=json_output):
            client.call_agentkit(
                "UpdateRuntime",
                {
                    "RuntimeId": rid,
                    "ReleaseEnable": True,
                    **(
                        {"SessionStoreId": session_store_id} if session_store_id else {}
                    ),
                    "ApmplusEnable": True,
                    "MaxConcurrency": 100,
                    "Envs": env_list(merged_envs),
                    "Tags": merged_tags,
                },
            )
    elif runtime.get("Status") == "UnReleased":
        client.call_agentkit("ReleaseRuntime", {"RuntimeId": rid})

    runtime = wait_until(
        lambda: client.call_agentkit("GetRuntime", {"RuntimeId": rid}),
        lambda r: (
            r.get("Status") == "Ready"
            and runtime_storage_matches(r, session_store_id)
            and r.get("ApmplusEnable") is True
            and r.get("MaxConcurrency") == 100
            and all(env_map(r).get(k) == v for k, v in final_values.items())
        ),
        lambda r: (
            str(r.get("StatusMessage") or r.get("Status"))
            if r.get("Status")
            in {
                "Error",
                "Aborted",
                "Failed",
                "UpdateFailed",
                "ReleaseFailed",
                "Deleting",
                "Deleted",
            }
            else None
        ),
        description="Runtime 发布 Ready",
        json_output=json_output,
        report_result=False,
    )
    verify_runtime_gateway(
        runtime,
        gateway_id=gateway["id"],
        vpc_id=vpc_id,
        subnet_ids=subnet_ids,
        egress_vpc=egress_vpc,
        private_only=private_only,
    )
    if private_only and runtime_endpoint(runtime, private_only=True) != base_url:
        raise RuntimeError(
            "Runtime 发布后私网地址发生变化，请重新执行 create-runtime-template"
        )

    trn = f"trn:agentkit:{client.control.region}:{account_id}:runtime/{rid}"
    client.call(
        "tag", "TagResources", {"ResourceTrnList": [trn], "Tags": MPA_RUNTIME_TAGS}
    )

    mpa_http = MpaRuntimeClient(runtime, private_only=private_only)

    def _poll_health() -> dict[str, Any]:
        try:
            res = mpa_http.health()
            return {
                "Status": "Ready"
                if res.get("status") in {"healthy", "ready", "ok"}
                or res.get("ready") is True
                else "Waiting"
            }
        except RuntimeError:
            return {"Status": "Waiting"}

    if private_only and skip_verify:
        emit(
            "warning",
            "已跳过私网 Main /health 检查，请在能访问该 VPC 的环境中执行 verify-worker",
            json_output=json_output,
        )
    else:
        wait_until(
            _poll_health,
            lambda r: r.get("Status") == "Ready",
            lambda _: None,
            description="Main 私网 /health 就绪（执行机需能访问网关 VPC）"
            if private_only
            else "Main /health 就绪",
            json_output=json_output,
            report_result=False,
        )
    update_resource(
        state,
        "runtime",
        {"id": rid, "status": "Ready", "endpoint": base_url, "owned": True},
    )
    state["status"] = "control_plane_ready"
    save_state(state)
    report_resource(state, "runtime", json_output=json_output)
    return runtime


def _get_ready_runtime(
    client: VolcServiceClient, state: dict[str, Any]
) -> dict[str, Any]:
    rt_record = _require_resource(state, "runtime", "create-runtime-template")
    if rt_record.get("status") == "Bootstrapped":
        raise RuntimeError("Main Runtime 尚未发布，请先完成 create-runtime-template")
    runtime = client.call_agentkit("GetRuntime", {"RuntimeId": rt_record["id"]})
    if runtime.get("Status") != "Ready":
        raise RuntimeError(
            f"Main Runtime 当前状态为 {runtime.get('Status')}，请先完成 create-runtime-template"
        )
    return runtime


def _feishu_bindings(resources: dict[str, Any]) -> list[dict[str, Any]]:
    bindings = list(resources.get("previous_feishu_bindings", {}).values())
    current = resources.get("feishu_binding")
    if current:
        bindings.append(current)
    return bindings


def step_bind_feishu(
    client: VolcServiceClient,
    state: dict[str, Any],
    *,
    new: bool = False,
    binding_type: str | None = None,
    json_output: bool = False,
) -> None:
    """步骤 8（可选）：通过二维码绑定飞书，并校验云端绑定与 Main 路由诊断。"""
    emit("step", "飞书扫码绑定", json_output=json_output, step=8)
    runtime = _get_ready_runtime(client, state)
    gateway_id = runtime.get("GatewayInstanceId")
    if not gateway_id:
        raise RuntimeError("Main Runtime 缺少独享网关 ID，无法检查 IM 通道")
    im = client.call_agentkit(
        "GetIMChannelGatewayStatus", {"GatewayInstanceId": gateway_id}
    )
    if im.get("Status") != "RUNNING" or not im.get("IMGatewayId"):
        raise RuntimeError(
            f"独享网关 {gateway_id} 的 IM 通道未就绪（Status={im.get('Status')}），"
            "请在网关开启 IM 通道并等待 RUNNING 后重试 bind-feishu"
        )
    mpa_http = MpaRuntimeClient(runtime, private_only=_private_only(state))
    qr_path = STATE_DIR / "feishu-bind.html"
    qr_path.unlink(missing_ok=True)
    app_id = ""
    binding_id = ""

    resources = state["resources"]
    last = resources.get("feishu_binding") or {}
    if last.get("status") == "PENDING" or (last.get("status") == "BOUND" and not new):
        previous_type = last.get("binding_type") or "shared"
        if binding_type and binding_type != previous_type:
            if last["status"] == "BOUND":
                raise RuntimeError(
                    "已有 Bot 的绑定类型不同，请用 bind-feishu --new 追加"
                )
            raise RuntimeError(f"请先完成当前 {previous_type} 类型的飞书扫码绑定")
        binding_type = previous_type
    binding_type = binding_type or "shared"
    for attempt in range(3):
        recorded = resources.get("feishu_binding") or {}
        start_new = new and recorded.get("status") == "BOUND"
        if start_new and not recorded.get("app_id"):
            raise RuntimeError("已有飞书绑定缺少 app_id，请先执行 bind-feishu 回读")
        if (
            recorded.get("id")
            and recorded.get("status") not in {"EXPIRED", "FAILED"}
            and not start_new
        ):
            binding_id = str(recorded["id"])
        else:
            created = mpa_http.request(
                "POST",
                "/api/v1/channels/feishu/bindings",
                {"domain": "feishu", "bindingType": binding_type},
            )
            binding_id = str(created.get("id") or "")
            if not binding_id:
                raise RuntimeError("创建飞书绑定未返回 id")
            if start_new:
                previous = resources.setdefault("previous_feishu_bindings", {})
                previous[recorded["app_id"]] = recorded
            resources["feishu_binding"] = {
                "id": binding_id,
                "status": "PENDING",
                "binding_type": binding_type,
                "owned": True,
            }
            save_state(state)

        def _read_binding(target_id: str = binding_id) -> dict[str, Any]:
            res = mpa_http.request(
                "GET", f"/api/v1/channels/feishu/bindings/{target_id}"
            )
            status = res.get("status")
            if (
                status == "FAILED"
                and resources["feishu_binding"].get("status") == "PENDING"
            ):
                update_resource(state, "feishu_binding", {"status": "FAILED"})
            if status not in {
                "PENDING",
                "SCANNED",
                "AUTHORIZED",
                "REGISTERING",
                "BOUND",
                "EXPIRED",
            }:
                raise RuntimeError(f"飞书绑定状态异常：{status}")
            return res

        current = _read_binding()
        try:
            if current["status"] not in {"BOUND", "EXPIRED"}:
                qr = current.get("qrCodeImage")
                if not qr:
                    raise RuntimeError("飞书绑定响应缺少 qrCodeImage")
                page = (
                    '<!doctype html><meta charset="utf-8"><title>MPA 飞书绑定</title>'
                    '<h1>请扫描本页最新二维码并确认授权</h1><img width="320" src="'
                    + html.escape(str(qr), quote=True)
                    + '">'
                )
                qr_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                fd = os.open(qr_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(page)
                os.chmod(qr_path, 0o600)
                webbrowser.open(qr_path.as_uri())
                print(f"请使用飞书扫码完成授权（二维码文件：{qr_path}）", flush=True)
                current = wait_until(
                    _read_binding,
                    lambda b: b.get("status") in {"BOUND", "EXPIRED"},
                    lambda _: None,
                    description="飞书扫码授权",
                    json_output=json_output,
                    report_result=False,
                )
        finally:
            qr_path.unlink(missing_ok=True)

        if current["status"] == "BOUND":
            app_id = str(current.get("appId") or "")
            if not app_id:
                raise RuntimeError("飞书绑定状态已为 BOUND，但缺少 appId")
            resources.get("previous_feishu_bindings", {}).pop(app_id, None)
            update_resource(
                state,
                "feishu_binding",
                {
                    "id": binding_id,
                    "app_id": app_id,
                    "status": "BOUND",
                    "owned": True,
                    "binding_type": current.get("bindingType") or binding_type,
                },
            )
            break
        if attempt == 2:
            raise RuntimeError("飞书二维码连续 3 次过期未完成扫码")
        update_resource(state, "feishu_binding", {"id": "", "status": "EXPIRED"})

    try:
        im_cfg = client.call_agentkit(
            "GetRuntimeIMChannelConfig", {"RuntimeId": runtime["RuntimeId"]}
        )
    except HarnessInfraError:
        im_cfg = None
    if im_cfg is not None and im_cfg.get("RuntimeId") != runtime["RuntimeId"]:
        raise RuntimeError("GetRuntimeIMChannelConfig 返回了其他 Runtime 的配置")
    matches = [
        row
        for row in ((im_cfg or {}).get("IMChannels") or [])
        if isinstance(row, dict)
        and row.get("ChannelType") == "Feishu"
        and ((row.get("ChannelConfig") or {}).get("Feishu") or {}).get("AppId")
        == app_id
    ]
    diag = mpa_http.request(
        "GET", "/api/v1/channels/feishu/diagnostics?" + urlencode({"appId": app_id})
    )
    diag_ok = (
        diag.get("appId") == app_id
        and diag.get("gatewayConfigured") is True
        and diag.get("routeConfigured") is True
        and diag.get("missingConfiguration") == []
    )
    if not diag_ok:
        raise RuntimeError(f"Main 飞书渠道诊断未通过：{redact(diag)}")
    if matches and (
        len(matches) != 1
        or not matches[0].get("BindingId")
        or not matches[0].get("IMChannelResourceId")
    ):
        raise RuntimeError("GetRuntimeIMChannelConfig 返回的飞书原生绑定不完整或重复")
    if matches:
        update_resource(
            state,
            "feishu_binding",
            {"account_resource": matches[0]["IMChannelResourceId"]},
        )
    else:
        emit(
            "warning",
            "部署身份未读到飞书原生记录，已通过 Main 路由校验",
            json_output=json_output,
        )
    emit("completed", "飞书绑定校验通过", json_output=json_output, app_id=app_id)


_PRIVATE_IMAGE_TIMEOUT = "RequestTimeout.CreatePrivateImageSession"


class _RetryableWorkerError(RuntimeError):
    """本次验收会话需要重建。"""


def _private_image_timed_out(
    http: MpaRuntimeClient, session_id: str, invocation_id: str
) -> bool:
    # Main 可能仍在等待沙箱恢复，/events 尚未返回终态。
    query = urlencode({"invocationId": invocation_id})
    try:
        lifecycle = http.request(
            "GET",
            f"/api/v1/runtime-console/sessions/{quote(session_id, safe='')}/lifecycle?{query}",
            timeout=(3, 5),
        )
    except RuntimeError:
        # 旧版 Main 或无诊断权限时，保留原有事件轮询。
        return False
    if (
        lifecycle.get("sessionId") != session_id
        or lifecycle.get("invocationId") != invocation_id
    ):
        return False
    return any(
        stage.get("key") == "sandbox.retry"
        and re.search(
            rf"(?<![\w.]){re.escape(_PRIVATE_IMAGE_TIMEOUT)}(?![\w.])",
            str((stage.get("details") or {}).get("errorReason", "")),
        )
        for stage in lifecycle.get("stages") or []
    )


def step_verify_worker(
    client: VolcServiceClient,
    state: dict[str, Any],
    *,
    json_output: bool = False,
) -> dict[str, Any]:
    """向 Main 发起验证会话，确认 Worker 真实执行命令并回传 exitCode=0 回执。"""
    emit("step", "验收 Main → Worker 执行", json_output=json_output)
    runtime = _get_ready_runtime(client, state)
    mpa_http = MpaRuntimeClient(runtime, private_only=_private_only(state))
    try:
        return _verify_worker_once(mpa_http, json_output=json_output)
    except _RetryableWorkerError as exc:
        emit(
            "warning",
            f"{exc}，5 秒后新建会话重试一次",
            json_output=json_output,
            retry=1,
        )
        time.sleep(5)
        return _verify_worker_once(mpa_http, json_output=json_output)


def _verify_worker_once(
    mpa_http: MpaRuntimeClient, *, json_output: bool
) -> dict[str, Any]:
    session_id = str(mpa_http.create_session().get("sessionId") or "")
    if not session_id:
        raise RuntimeError("Main POST /api/v1/sessions 未返回 sessionId")
    try:
        return _verify_worker_turn(mpa_http, session_id, json_output=json_output)
    finally:
        try:
            mpa_http.request(
                "DELETE",
                f"/api/v1/sessions/{quote(session_id, safe='')}",
                allowed=(404,),
            )
        except RuntimeError:
            emit("warning", "清理 Worker 验收会话失败", json_output=json_output)


def _verify_worker_turn(
    mpa_http: MpaRuntimeClient, session_id: str, *, json_output: bool
) -> dict[str, Any]:
    run_res = mpa_http.run_turn(
        session_id,
        "请让 Worker 沙箱实际运行命令计算 317 * 29，并执行 uname -s，回复结果。",
        uuid.uuid4().hex,
    )
    invocation_id = str(run_res.get("invocationId") or "")
    if not invocation_id:
        raise RuntimeError("Main POST /run 未返回 invocationId")

    def _poll_turn() -> dict[str, Any]:
        commands: list[dict[str, Any]] = []
        texts: list[str] = []
        completed = False
        for evt in mpa_http.get_events(session_id):
            if evt.get("invocationId") != invocation_id:
                continue
            code = evt.get("errorCode")
            if code in ("main_runtime_cancelled", _PRIVATE_IMAGE_TIMEOUT):
                raise _RetryableWorkerError(f"Worker 验收轮次执行失败：{code}")
            if code:
                raise RuntimeError(f"Worker 验收轮次执行失败：{code}")
            for part in (evt.get("content") or {}).get("parts") or []:
                resp = part.get("functionResponse") or {}
                item = resp.get("response") or {}
                if resp.get("name") in {"commandExecution", "exec_command"} or (
                    isinstance(item, dict)
                    and item.get("toolType") == "commandExecution"
                ):
                    commands.append(
                        {k: item.get(k) for k in ("commandId", "status", "exitCode")}
                        if isinstance(item, dict)
                        else {}
                    )
                if evt.get("turnComplete"):
                    completed = True
                    if isinstance(part.get("text"), str):
                        texts.append(part["text"])
        if (
            not completed
            and not commands
            and _private_image_timed_out(mpa_http, session_id, invocation_id)
        ):
            raise _RetryableWorkerError(
                f"Worker 验收沙箱创建超时：{_PRIVATE_IMAGE_TIMEOUT}"
            )
        return {
            "completed": completed,
            "commands": commands,
            "contains9193": any("9193" in t for t in texts),
            "containsLinux": any("Linux" in t for t in texts),
        }

    result = wait_until(
        _poll_turn,
        lambda r: r["completed"],
        lambda _: None,
        description="Worker 命令验收完成",
        json_output=json_output,
        report_result=False,
    )
    if not (
        result["contains9193"]
        and result["containsLinux"]
        and result["commands"]
        and all(
            c.get("status") == "completed" and c.get("exitCode") == 0
            for c in result["commands"]
        )
    ):
        raise RuntimeError(
            "Worker 验收未观察到完整的 commandExecution 成功回执或计算结果"
        )
    emit("completed", "Main → Worker 命令验收通过", json_output=json_output, **result)
    return result


def step_create_session(
    client: VolcServiceClient,
    state: dict[str, Any],
    *,
    json_output: bool = False,
) -> str:
    runtime = _get_ready_runtime(client, state)
    mpa_http = MpaRuntimeClient(runtime, private_only=_private_only(state))
    recorded = state["resources"].get("session") or {}
    if recorded.get("id") and recorded.get("status") == "active":
        print(f"MPA SessionId: {recorded['id']}")
        return str(recorded["id"])
    sid = str(mpa_http.create_session().get("sessionId") or "")
    if not sid:
        raise RuntimeError("Main POST /api/v1/sessions 未返回 sessionId")
    update_resource(
        state,
        "session",
        {"id": sid, "status": "active", "owned": True},
    )
    state["status"] = "resources_ready"
    save_state(state)
    emit("resource", "MPA Session", json_output=json_output, id=sid, status="active")
    return sid


def step_run_sse(
    client: VolcServiceClient,
    state: dict[str, Any],
    prompt: str,
    *,
    json_output: bool = False,
) -> None:
    runtime = _get_ready_runtime(client, state)
    mpa_http = MpaRuntimeClient(runtime, private_only=_private_only(state))
    session = state["resources"].get("session") or {}
    sid = str(session.get("id") or "")
    if not sid or session.get("status") != "active":
        sid = step_create_session(client, state, json_output=json_output)
    run_res = mpa_http.run_turn(sid, prompt, uuid.uuid4().hex)
    invocation_id = str(run_res.get("invocationId") or "")
    if not invocation_id:
        raise RuntimeError("Main POST /run 未返回 invocationId")
    events = mpa_http.stream_sse(sid, invocation_id)
    if not events:
        raise RuntimeError("SSE 流结束但未收到有效回复事件")


def step_status(state: dict[str, Any] | None, *, json_output: bool = False) -> None:
    if not state or state.get("cleaned"):
        emit("status", "当前没有活跃的 direct-mpa 部署", json_output=json_output)
        return
    keys = (
        "exclusive_gateway",
        "endpoint",
        "postgres",
        "session_store",
        "environment",
        "tool",
        "api_key",
        "model_key",
        "agent",
        "skill_space",
        "openviking",
        "runtime_role",
        "runtime",
        "session",
    )
    summary = []
    resources = state.get("resources") or {}
    for k in keys:
        rec = resources.get(k) or {}
        if rec:
            summary.append(
                {
                    "resource": k,
                    "id": rec.get("id") or "-",
                    "status": rec.get("status") or "-",
                    "owned": rec.get("owned"),
                }
            )
    for binding in _feishu_bindings(resources):
        binding_type = binding.get("binding_type") or "shared"
        summary.append(
            {
                "resource": "feishu_binding",
                "name": binding.get("app_id"),
                "binding_type": binding_type,
                "title": "私有 Bot" if binding_type == "private" else "共享 Bot",
                "id": binding.get("id") or "-",
                "status": binding.get("status"),
                "owned": binding.get("owned"),
            }
        )
    emit(
        "status",
        f"当前部署：{state.get('deployment_name')}",
        json_output=json_output,
        deployment_name=state.get("deployment_name"),
        resources=summary,
        endpoint=(state.get("resources", {}).get("runtime") or {}).get("endpoint"),
    )


def _delete_and_wait_absent(
    client: VolcServiceClient,
    *,
    delete_action: str,
    delete_body: dict[str, Any],
    get_action: str,
    get_body: dict[str, Any],
    description: str,
    json_output: bool,
) -> None:
    """删除控制面资源并轮询 Get 直到明确不存在或处于终态。"""
    with wait_progress(f"{description} 删除完成", json_output=json_output):
        try:
            client.call_agentkit(delete_action, delete_body)
        except HarnessInfraError as exc:
            if not is_not_found(exc):
                raise
        deadline = time.monotonic() + 15 * 60
        while time.monotonic() < deadline:
            try:
                observed = client.call_agentkit(get_action, get_body)
            except HarnessInfraError as exc:
                if is_not_found(exc):
                    return
                raise
            status = str(observed.get("Status") or "").lower()
            if status in {"deleted", "archived"}:
                return
            if status in {"deletefailed", "failed", "error"}:
                raise RuntimeError(f"删除 {description} 失败：{observed.get('Status')}")
            time.sleep(5)
        raise TimeoutError(f"等待 {description} 删除超时")


def _unbind_feishu(
    client: VolcServiceClient,
    runtime_id: str,
    binding: dict[str, Any],
    *,
    private_only: bool = False,
) -> None:
    runtime = client.call_agentkit("GetRuntime", {"RuntimeId": runtime_id})
    http = MpaRuntimeClient(runtime, private_only=private_only)
    params = {"channel": "feishu", "appId": binding["app_id"]}
    if binding.get("binding_type") == "private":
        resource = binding.get("account_resource")
        if not resource:
            accounts = http.request("GET", "/api/v1/channels")
            for row in accounts.get("channels") or []:
                if (
                    row.get("channel") == "feishu"
                    and row.get("appId") == binding["app_id"]
                ):
                    resource = row.get("imGatewayUuid")
                    break
        if not resource:
            raise RuntimeError("未找到飞书私有 Bot 的网关资源 ID")
        params["accountResource"] = resource
    http.request("DELETE", "/api/v1/channels?" + urlencode(params), allowed=(404,))


def step_cleanup(
    client: VolcServiceClient,
    state: dict[str, Any],
    *,
    json_output: bool = False,
) -> None:
    """回收本轮自有资源，逐步报告失败并保留未完成的清理状态。"""
    state["cleanup_started"] = True
    save_state(state)
    resources = state.get("resources") or {}
    failures: list[str] = []

    def attempt(
        operation: str,
        action: Callable[[], Any],
        *,
        missing_ok: bool = False,
        retryable: bool = True,
    ) -> bool:
        try:
            action()
        except (RuntimeError, ValueError, OSError) as exc:
            if missing_ok and isinstance(exc, HarnessInfraError) and is_not_found(exc):
                return True
            emit(
                "warning",
                f"警告：{operation} 失败：{exc}",
                json_output=json_output,
                operation=operation,
            )
            if retryable:
                failures.append(operation)
            return False
        return True

    def delete_resource(
        name: str,
        delete_action: str,
        get_action: str,
        body: dict[str, Any],
        description: str,
        *,
        token_name: str | None = None,
    ) -> None:
        delete_body = dict(body)
        if token_name:
            delete_body["ClientToken"] = state["tokens"][token_name]
        if attempt(
            delete_action,
            lambda: _delete_and_wait_absent(
                client,
                delete_action=delete_action,
                delete_body=delete_body,
                get_action=get_action,
                get_body=body,
                description=description,
                json_output=json_output,
            ),
        ):
            update_resource(state, name, {"status": "deleted"})

    emit("step", "清理 Runtime 与可选飞书绑定", json_output=json_output, step=1)
    rt = resources.get("runtime") or {}
    if rt.get("id") and rt.get("status") != "deleted":
        for binding in _feishu_bindings(resources):
            if (
                not binding.get("app_id")
                or binding.get("status") != "BOUND"
                or binding.get("owned") is False
            ):
                continue
            if attempt(
                f"解绑飞书 {binding['app_id']}（失败后请在飞书侧确认）",
                lambda record=binding: _unbind_feishu(
                    client, rt["id"], record, private_only=_private_only(state)
                ),
                missing_ok=True,
                retryable=False,
            ):
                binding["status"] = "deleted"
                save_state(state)
        delete_resource(
            "runtime",
            "DeleteRuntime",
            "GetRuntime",
            {"RuntimeId": rt["id"]},
            "Main Runtime",
            token_name="runtime_delete",
        )

    emit("step", "清理 Worker API Key 与归档 Agent", json_output=json_output, step=2)
    api_key = resources.get("api_key") or {}
    if (
        api_key.get("id")
        and api_key.get("status") != "deleted"
        and api_key.get("owned", True)
    ):
        if attempt(
            "DeleteAPIKey",
            lambda: client.call_agentkit(
                "DeleteAPIKey",
                {
                    "ApiKeyId": api_key["id"],
                    "ClientToken": state["tokens"]["api_key_delete"],
                },
            ),
            missing_ok=True,
        ):
            update_resource(state, "api_key", {"status": "deleted"})

    tool = resources.get("tool") or {}
    sessions_cleaned = True
    if tool.get("id") and tool.get("status") != "deleted":
        sessions: list[dict[str, Any]] = []

        def list_worker_sessions() -> None:
            sessions.extend(
                _list_all(
                    client.agentkit,
                    "ListSessions",
                    {"ToolId": tool["id"]},
                    items_key="SessionInfos",
                )
            )

        sessions_cleaned = attempt(
            "ListSessions", list_worker_sessions, missing_ok=True
        )
        for sess in sessions:
            sid = sess.get("SessionId")
            if sid:
                deleted = attempt(
                    f"DeleteSession({sid})",
                    lambda sid=sid: client.call_agentkit(
                        "DeleteSession", {"ToolId": tool["id"], "SessionId": sid}
                    ),
                    missing_ok=True,
                )
                sessions_cleaned = sessions_cleaned and deleted

    agent = resources.get("agent") or {}
    if (
        agent.get("id")
        and agent.get("status") not in {"Archived", "not_found"}
        and agent.get("owned", True)
    ):

        def archive_agent() -> None:
            client.call_agentkit(
                "ArchiveAgent",
                {
                    "AgentID": agent["id"],
                    "ClientToken": state["tokens"]["harness_archive"],
                },
            )

            def _read_agent() -> dict[str, Any]:
                try:
                    return client.call_agentkit("GetAgent", {"AgentID": agent["id"]})
                except HarnessInfraError as exc:
                    if is_not_found(exc):
                        return {"Status": "not_found"}
                    raise

            wait_until(
                _read_agent,
                lambda a: a.get("Status") in {"Archived", "not_found"},
                lambda _: None,
                description="Agent Archived",
                json_output=json_output,
                report_result=False,
            )

        if attempt("ArchiveAgent", archive_agent, missing_ok=True):
            update_resource(state, "agent", {"status": "Archived"})

    emit(
        "step",
        "清理 Cloud Environment、SkillSpace 与 PG",
        json_output=json_output,
        step=3,
    )
    env = resources.get("environment") or {}
    if (
        sessions_cleaned
        and env.get("id")
        and env.get("status") != "deleted"
        and env.get("owned", True)
    ):
        delete_resource(
            "environment",
            "DeleteEnvironment",
            "GetEnvironment",
            {"EnvironmentId": env["id"]},
            "Worker Environment",
            token_name="environment_delete",
        )

    if (
        sessions_cleaned
        and tool.get("id")
        and tool.get("status") != "deleted"
        and tool.get("owned", True)
    ):
        delete_resource(
            "tool",
            "DeleteTool",
            "GetTool",
            {"ToolId": tool["id"]},
            "Worker Tool",
        )

    skill_space = resources.get("skill_space") or {}
    if (
        skill_space.get("id")
        and skill_space.get("owned") is True
        and skill_space.get("status") != "deleted"
    ):
        delete_resource(
            "skill_space",
            "DeleteSkillSpace",
            "GetSkillSpace",
            {"Id": skill_space["id"]},
            "SkillSpace",
        )

    def cleanup_session_store() -> None:
        session_store = resources["session_store"]
        runtime = resources.get("runtime") or {}
        if runtime.get("intent") or (
            runtime.get("id") and runtime.get("status") != "deleted"
        ):
            raise RuntimeError("Main Runtime 尚未确认删除，保留 Session Store 供重试")
        if session_store.get("intent"):
            store_id = _recover_session_store_id(
                client, session_store["name"], session_store["project_name"]
            )
            update_resource(
                state,
                "session_store",
                {"id": store_id, "owned": True, "intent": False},
            )
            session_store = resources["session_store"]
        delete_resource(
            "session_store",
            "DeleteSessionStore",
            "GetSessionStore",
            {"SessionStoreId": session_store["id"]},
            "Session Store",
        )

    session_store = resources.get("session_store") or {}
    if session_store.get("intent") or (
        session_store.get("id")
        and session_store.get("owned") is True
        and session_store.get("status") != "deleted"
    ):
        attempt("清理 Session Store", cleanup_session_store)

    pg_ws = resources.get("postgres") or {}
    if (
        pg_ws.get("id")
        and pg_ws.get("owned") is True
        and pg_ws.get("status") != "deleted"
    ):
        if attempt(
            "DeleteWorkspace",
            lambda: AidapClient(client).delete_workspace(str(pg_ws["id"])),
        ):
            update_resource(state, "postgres", {"status": "deleted"})

    if failures:
        state["status"] = "cleanup_incomplete"
        save_state(state)
        emit(
            "warning",
            "Direct MPA 部分资源清理失败，可再次执行 cleanup 重试",
            json_output=json_output,
            failed_steps=failures,
        )
        return

    secrets_store().remove()
    state["status"] = "cleaned"
    state["cleaned"] = True
    state["cleaned_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    save_state(state)
    emit(
        "completed",
        "Direct MPA 清理完成（已保留独享网关、Account Endpoint、共享 IAM Role、OpenViking 知识库与外部复用资源）",
        json_output=json_output,
    )


def execute(argv: list[str] | None = None) -> None:
    cli = argparse.ArgumentParser(description="AgentKit Infra / 03 Direct MPA")
    cli.add_argument("command", choices=sorted(DRY_RUN_PLANS))
    cli.add_argument(
        "--dry-run", action="store_true", help="只输出执行计划，不读配置不联网"
    )
    cli.add_argument(
        "--json", dest="json_output", action="store_true", help="输出脱敏 JSON 事件"
    )
    cli.add_argument(
        "--exclusive-gateway-id", help="指定已就绪的独享 Runtime 网关 g-..."
    )
    cli.add_argument(
        "--private-only",
        action="store_true",
        help="网关、Main 和 Worker 仅使用私网入口，默认同时开启公私网",
    )
    cli.add_argument(
        "--runtime-role-name",
        help="只读复用指定的已有 IAM 角色，留空时仅在默认共享角色不存在时创建",
    )
    cli.add_argument("--name", help="指定部署名称 [a-z][a-z0-9-]{3,39}")
    cli.add_argument("--main-image", help="覆盖 Main Runtime 镜像")
    cli.add_argument("--worker-image", help="覆盖 Worker Sandbox 镜像")
    cli.add_argument("--model", help="覆盖模型 ID")
    cli.add_argument(
        "--agent-id",
        help="复用已有 Active AgentID（跳过 CreateAgent，cleanup 时不归档）",
    )
    cli.add_argument(
        "--skill-space-id",
        help="复用已有 SkillSpace ID（跳过 CreateSkillSpace，cleanup 时不删除）",
    )
    cli.add_argument("--prompt", help="run-sse 发送的用户消息")
    cli.add_argument(
        "--new",
        action="store_true",
        help="bind-feishu 时追加一个 Bot，未完成的扫码会继续本次绑定",
    )
    cli.add_argument(
        "--binding-type",
        choices=("shared", "private"),
        help="新飞书 Bot 的绑定类型，默认 shared（共享），可选 private（私有）",
    )
    cli.add_argument(
        "--bind-feishu",
        action="store_true",
        help="create-mpa 时额外执行飞书二维码绑定（默认不绑定）",
    )
    cli.add_argument(
        "--skip-verify",
        action="store_true",
        help="跳过 create-mpa 的 Worker 验收；仅私网模式下也跳过 Main /health 检查",
    )
    cli.add_argument(
        "--skip-model-probe",
        action="store_true",
        help="跳过模型推理探活（默认开启）",
    )
    cli.add_argument(
        "--disable-openviking",
        action="store_true",
        help="关闭 OpenViking 自动建库（默认开启）",
    )
    cli.add_argument(
        "--enable-openviking",
        action="store_true",
        help="强制开启 OpenViking 自动建库（覆盖 config.yaml）",
    )
    cli.add_argument(
        "--allow-main-diagnostics-fallback",
        action="store_true",
        help="兼容旧命令；原生记录不可读时默认使用 Main 路由复验",
    )
    args = cli.parse_args(argv)
    if args.new and args.command != "bind-feishu":
        cli.error("--new 仅适用于 bind-feishu")
    if args.binding_type and not (
        args.command == "bind-feishu"
        or (args.command == "create-mpa" and args.bind_feishu)
    ):
        cli.error("--binding-type 仅适用于 bind-feishu 或 create-mpa --bind-feishu")
    config_file = configure_paths()

    if args.dry_run:
        plan = DRY_RUN_PLANS[args.command]
        if args.private_only:
            plan = "仅私网入口，禁止公网回退。 " + plan.replace("公私网", "仅私网")
        print(
            f"direct-mpa ({args.command}): {plan}\n配置：{config_file}",
            flush=True,
        )
        return

    if args.command == "status":
        state = load_state() if state_path().exists() else None
        step_status(state, json_output=args.json_output)
        return

    if args.command == "run-sse" and not (args.prompt or "").strip():
        raise RuntimeError("--prompt 不能为空")

    if not config_file.is_file():
        raise RuntimeError(
            f"缺少 {config_file}，请从 {ROOT / 'config.yaml.example'} 复制"
        )

    config = validated_config(
        require_model_key_name=False,
        require_credentials=True,
        use_runtime_template_network=False,
        use_environment_network=False,
    )
    settings = load_mpa_settings(args, config)
    client = VolcServiceClient(config.control)

    if args.command == "preflight":
        step_preflight(client, settings, json_output=args.json_output)
        return

    if args.command == "cleanup":
        if not state_path().exists():
            secrets_store().remove()
            print("没有待清理的本轮资源。", flush=True)
            return
        with StateLock(lock_path()):
            state = load_state()
            if state.get("cleaned"):
                secrets_store().remove()
                print("没有待清理的本轮资源。", flush=True)
                return
            if state.get("sample_mode") != MODE:
                raise RuntimeError("当前状态不属于 direct-mpa 模式")
            if state.get("control_scope") != client.agentkit.scope:
                raise RuntimeError(
                    "本轮状态与共享 config.yaml 中的控制面区域或项目不一致"
                )
            step_cleanup(client, state, json_output=args.json_output)
        return

    with StateLock(lock_path()):
        create_if_missing = args.command in {"create-mpa", "create-route"}
        state = init_or_load_state(
            client, config, settings, create_if_missing=create_if_missing
        )
        if args.command == "create-route":
            step_create_route(
                client, state, config, settings, json_output=args.json_output
            )
        elif args.command == "create-database":
            step_create_database(client, state, json_output=args.json_output)
        elif args.command == "create-environment":
            step_create_environment(
                client, state, config, settings, json_output=args.json_output
            )
        elif args.command == "create-agent":
            step_create_agent(
                client,
                state,
                config,
                settings,
                skip_model_probe=args.skip_model_probe,
                json_output=args.json_output,
            )
        elif args.command == "update-agent":
            step_update_agent(
                client,
                state,
                config,
                settings,
                json_output=args.json_output,
            )
        elif args.command == "create-openviking":
            step_create_openviking(
                client,
                state,
                config,
                settings,
                skip_model_probe=args.skip_model_probe,
                json_output=args.json_output,
            )
        elif args.command in {"bootstrap-runtime", "create-runtime-template"}:
            step_create_runtime_template(
                client,
                state,
                config,
                settings,
                bootstrap_only=args.command == "bootstrap-runtime",
                skip_model_probe=args.skip_model_probe,
                skip_verify=args.skip_verify,
                json_output=args.json_output,
            )
        elif args.command == "bind-feishu":
            step_bind_feishu(
                client,
                state,
                new=args.new,
                binding_type=args.binding_type,
                json_output=args.json_output,
            )
        elif args.command == "verify-worker":
            step_verify_worker(client, state, json_output=args.json_output)
        elif args.command == "create-session":
            step_create_session(client, state, json_output=args.json_output)
        elif args.command == "run-sse":
            step_run_sse(
                client, state, args.prompt.strip(), json_output=args.json_output
            )
        elif args.command == "create-mpa":
            step_create_route(
                client, state, config, settings, json_output=args.json_output
            )
            step_create_database(client, state, json_output=args.json_output)
            step_create_environment(
                client, state, config, settings, json_output=args.json_output
            )
            step_create_runtime_template(
                client,
                state,
                config,
                settings,
                bootstrap_only=True,
                json_output=args.json_output,
            )
            step_create_agent(
                client,
                state,
                config,
                settings,
                skip_model_probe=args.skip_model_probe,
                json_output=args.json_output,
            )
            step_create_openviking(
                client,
                state,
                config,
                settings,
                skip_model_probe=args.skip_model_probe,
                json_output=args.json_output,
            )
            step_create_runtime_template(
                client,
                state,
                config,
                settings,
                skip_model_probe=args.skip_model_probe,
                skip_verify=args.skip_verify,
                json_output=args.json_output,
            )
            if args.bind_feishu:
                step_bind_feishu(
                    client,
                    state,
                    binding_type=args.binding_type,
                    json_output=args.json_output,
                )
            if not args.skip_verify:
                step_verify_worker(client, state, json_output=args.json_output)
            emit(
                "completed",
                "Direct MPA 部署完成",
                json_output=args.json_output,
                deployment_name=state["deployment_name"],
                runtime_id=state["resources"]["runtime"]["id"],
                runtime_endpoint=state["resources"]["runtime"]["endpoint"],
                gateway_id=state["resources"]["exclusive_gateway"]["id"],
                agent_id=state["resources"]["agent"]["id"],
                openviking_enabled=bool(settings.get("openviking_enabled", True)),
                openviking_resource_id=(state["resources"].get("openviking") or {}).get(
                    "id"
                ),
                feishu_bound=bool(args.bind_feishu),
            )


def main() -> None:
    """复用共享错误处理入口，确保 traceback 或凭据不泄露到终端。"""
    run(execute)
