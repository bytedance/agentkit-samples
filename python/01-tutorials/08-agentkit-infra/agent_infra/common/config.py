"""加载并校验 Harness Infra 示例的 YAML 配置。"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from .clients import API_VERSION, ControlConfig

DEFAULT_MODEL_ID = "doubao-seed-evolving"
DEFAULT_MODEL_BASE_URL = "https://ark.cn-beijing.volces.com/api/v3"
DEFAULT_RUNTIME_ROLE_NAME = "AgentKitDefaultRuntimeAccess"
DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config.yaml"
EXAMPLE_CONFIG_PATH = DEFAULT_CONFIG_PATH.with_name("config.yaml.example")
MODEL_KEY_NAME_PATTERN = re.compile(r"[A-Za-z0-9_-]{1,128}")
ENV_REFERENCE_PATTERN = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
PLACEHOLDER_PATTERN = re.compile(
    r"(^[<[{].*[>\]}]$)|(^your[-_])|(^replace[-_]?me$)|(^change[-_]?me$)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class SessionConfig:
    id: str
    name: str
    endpoint_base_url: str
    title: str
    prompt: str
    expected_substring: str
    verify_sandbox_tools: bool


@dataclass(frozen=True)
class HarnessConfig:
    system_prompt: str
    model_id: str
    model_base_url: str
    model_api_key_name: str
    model_project_name: str
    agent_loop: str
    tools: list[Any]
    skills: list[Any]
    mcp_servers: list[Any]
    model_api_key: str = field(default="", repr=False)
    models: list[dict[str, str]] = field(default_factory=list, repr=False)
    version: str = "v1"
    soul: str = ""
    knowledge: list[Any] = field(default_factory=list)
    web_search: bool = True


@dataclass(frozen=True)
class RuntimeTemplateConfig:
    role_name: str
    resources: dict[str, int]
    image_url: str | None
    envs: dict[str, str]
    runtime: dict[str, Any]
    network_configuration: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SessionStoreConfig:
    project_name: str
    vpc_id: str
    subnet_ids: list[str]


@dataclass(frozen=True)
class EnvironmentConfig:
    type: str
    resources: dict[str, int]
    metadata: dict[str, str]
    endpoint_id: str
    apig_gateway_id: str
    env_api_key_id: str
    env_api_key_value: str
    env_vars: dict[str, str] = field(default_factory=dict)
    networking: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RouteConfig:
    """控制面 Route 的资源选择参数，不包含网关访问凭据。"""

    endpoint_id: str = ""
    apig_gateway_id: str = ""


@dataclass(frozen=True)
class ExampleConfig:
    """已通过前置校验的 YAML 配置；可能包含待清理的 Environment Key。"""

    control: ControlConfig
    session: SessionConfig
    harness: HarnessConfig
    session_store: SessionStoreConfig
    runtime_template: RuntimeTemplateConfig
    environment: EnvironmentConfig
    route: RouteConfig = field(default_factory=RouteConfig)

    @property
    def model_id(self) -> str:
        return self.harness.model_id

    @property
    def model_base_url(self) -> str:
        return self.harness.model_base_url

    @property
    def model_api_key_name(self) -> str:
        return self.harness.model_api_key_name

    @property
    def model_project_name(self) -> str:
        return self.harness.model_project_name

    @property
    def runtime_role_name(self) -> str:
        return self.runtime_template.role_name


def config_path(*fallback_paths: Path) -> Path:
    """显式配置优先，否则只读取本项目根目录的配置。"""
    configured = os.getenv("HARNESS_INFRA_CONFIG", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    return DEFAULT_CONFIG_PATH.resolve()


def _mapping(value: Any, name: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TypeError(f"{name} must be a YAML mapping")
    return value


def _list(value: Any, name: str) -> list[Any]:
    if not isinstance(value, list):
        raise TypeError(f"{name} must be a YAML list")
    return value


def _string(value: Any, name: str, *, allow_empty: bool = False) -> str:
    if value is None and allow_empty:
        return ""
    if not isinstance(value, str):
        raise TypeError(f"{name} must be a string")
    resolved = value.strip()
    reference = ENV_REFERENCE_PATTERN.fullmatch(resolved)
    if reference:
        resolved = os.getenv(reference.group(1), "").strip()
    elif "${" in resolved:

        def expand(match: re.Match[str]) -> str:
            value = os.getenv(match.group(1), "").strip()
            if not value:
                raise RuntimeError(f"{name} references an unset environment variable")
            return value

        resolved = re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", expand, resolved)
    if not resolved and not allow_empty:
        raise RuntimeError(f"{name} must be a non-empty string")
    return resolved


def _positive_integer(value: Any, name: str, *, minimum: int = 1) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise RuntimeError(f"{name} must be an integer >= {minimum}")
    return value


def _reject_placeholder(name: str, value: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise RuntimeError(f"missing required configuration: {name}")
    if PLACEHOLDER_PATTERN.search(normalized):
        raise RuntimeError(f"{name} still contains an example placeholder")
    if any(character.isspace() for character in normalized):
        raise RuntimeError(f"{name} must not contain whitespace")
    return normalized


def _validate_url(name: str, value: str) -> str:
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise RuntimeError(
            f"{name} must be an HTTPS URL without credentials, query, or fragment"
        )
    return value.rstrip("/")


def _validate_data_url(name: str, value: str) -> str:
    parsed = urlsplit(value)
    is_local_http = parsed.scheme == "http" and parsed.hostname in {
        "127.0.0.1",
        "localhost",
        "::1",
    }
    if (
        (parsed.scheme != "https" and not is_local_http)
        or not parsed.netloc
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise RuntimeError(
            f"{name} must be an HTTPS URL without credentials, query, or fragment"
        )
    return value.rstrip("/")


def _read_yaml() -> dict[str, Any]:
    path = config_path()
    try:
        parsed = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError:
        raise RuntimeError(
            f"cannot read config file: {path}; copy {EXAMPLE_CONFIG_PATH} "
            "to that path and fill in the required settings"
        ) from None
    except yaml.YAMLError:
        raise RuntimeError(f"cannot parse config file: {path}") from None
    root = _mapping(parsed, "config")
    if root.get("version") != 1:
        raise RuntimeError("config.version must be 1")
    return root


def _first_env(*names: str, default: str = "") -> str:
    for name in names:
        value = os.getenv(name, "").strip()
        if value:
            return value
    return default


def _control_config(raw: dict[str, Any], *, require_credentials: bool) -> ControlConfig:
    volcengine = _mapping(raw.get("volcengine"), "volcengine")
    access_key = _string(
        volcengine.get("access_key"), "volcengine.access_key", allow_empty=True
    ) or _first_env(
        "HARNESS_INFRA_ACCESS_KEY",
        "VOLCENGINE_AGENTKIT_ACCESS_KEY",
        "VOLCENGINE_ACCESS_KEY",
    )
    secret_key = _string(
        volcengine.get("secret_key"), "volcengine.secret_key", allow_empty=True
    ) or _first_env(
        "HARNESS_INFRA_SECRET_KEY",
        "VOLCENGINE_AGENTKIT_SECRET_KEY",
        "VOLCENGINE_SECRET_KEY",
    )
    region = _string(
        volcengine.get("region"), "volcengine.region", allow_empty=True
    ) or _first_env(
        "HARNESS_INFRA_REGION",
        "VOLCENGINE_AGENTKIT_REGION",
        "VOLCENGINE_REGION",
        default="cn-beijing",
    )
    if require_credentials:
        access_key = _reject_placeholder("volcengine.access_key", access_key)
        secret_key = _reject_placeholder("volcengine.secret_key", secret_key)
    return ControlConfig(
        project_name=_first_env(
            "HARNESS_INFRA_PROJECT_NAME",
            "AGENTKIT_PROJECT_NAME",
            default=_string(
                raw.get("project_name", ""), "project_name", allow_empty=True
            ),
        ),
        workspace_id=_first_env(
            "HARNESS_INFRA_WORKSPACE_ID",
            "AGENTKIT_WORKSPACE_ID",
            default=_string(
                raw.get("workspace_id", ""), "workspace_id", allow_empty=True
            ),
        ),
        access_key=access_key,
        secret_key=secret_key,
        session_token=_string(
            volcengine.get("session_token"),
            "volcengine.session_token",
            allow_empty=True,
        )
        or _first_env(
            "HARNESS_INFRA_SESSION_TOKEN",
            "VOLCENGINE_AGENTKIT_SESSION_TOKEN",
            "VOLCENGINE_SESSION_TOKEN",
        ),
        region=_reject_placeholder("volcengine.region", region),
        service=_first_env(
            "HARNESS_INFRA_SERVICE",
            "VOLCENGINE_AGENTKIT_SERVICE",
            default="agentkit",
        ),
        host=_first_env(
            "HARNESS_INFRA_CONTROL_HOST",
            "VOLCENGINE_AGENTKIT_HOST",
            default="open.volcengineapi.com",
        ),
        scheme=_first_env(
            "HARNESS_INFRA_CONTROL_SCHEME",
            "VOLCENGINE_AGENTKIT_SCHEME",
            default="https",
        ),
        api_version=_first_env(
            "HARNESS_INFRA_API_VERSION",
            "VOLCENGINE_AGENTKIT_API_VERSION",
            default=API_VERSION,
        ),
    )


def _harness_config(
    raw: dict[str, Any],
    *,
    model_id: str,
    model_base_url: str,
    model_api_key_name: str,
    require_model_key_name: bool,
) -> HarnessConfig:
    harness = _mapping(raw.get("agent"), "agent")
    entries = _list(harness.get("model"), "agent.model")
    if not entries:
        raise RuntimeError("agent.model must contain at least one model")
    models = []
    for index, entry in enumerate(entries):
        label = f"agent.model[{index}]"
        entry = _mapping(entry, label)
        if set(entry) - {"model", "modelBaseUrl", "apiKey", "apiKeyName"}:
            raise RuntimeError(f"{label} contains unsupported model fields")
        models.append(
            {
                "model": _reject_placeholder(
                    f"{label}.model",
                    (model_id if index == 0 else "")
                    or _string(entry.get("model", DEFAULT_MODEL_ID), f"{label}.model"),
                ),
                "modelBaseUrl": _validate_url(
                    f"{label}.modelBaseUrl",
                    (model_base_url if index == 0 else "")
                    or _string(
                        entry.get("modelBaseUrl", DEFAULT_MODEL_BASE_URL),
                        f"{label}.modelBaseUrl",
                    ),
                ),
                "apiKey": _string(
                    entry.get("apiKey", ""), f"{label}.apiKey", allow_empty=True
                ),
                "apiKeyName": (model_api_key_name if index == 0 else "")
                or _string(
                    entry.get("apiKeyName", ""), f"{label}.apiKeyName", allow_empty=True
                ),
            }
        )
    model = models[0]
    key_name = model["apiKeyName"]
    if require_model_key_name:
        key_name = _reject_placeholder("agent.model[0].apiKeyName", key_name)
        if MODEL_KEY_NAME_PATTERN.fullmatch(key_name) is None:
            raise RuntimeError(
                "agent.model[0].apiKeyName must match [A-Za-z0-9_-]{1,128}"
            )
    agent_loop = _string(harness.get("agent_loop"), "agent.agent_loop")
    if agent_loop not in {"adk", "codex", "piagent"}:
        raise RuntimeError("agent.agent_loop must be adk, codex, or piagent")
    version = _string(harness.get("version", "v1"), "agent.version")
    if version != "v1":
        raise RuntimeError("agent.version must be v1")
    web_search = harness.get("webSearch", True)
    if not isinstance(web_search, bool):
        raise TypeError("agent.webSearch must be a boolean")
    return HarnessConfig(
        system_prompt=_string(
            harness.get("systemPrompt"), "agent.systemPrompt", allow_empty=True
        ),
        model_id=model["model"],
        model_base_url=model["modelBaseUrl"],
        model_api_key_name=key_name,
        model_project_name=_reject_placeholder(
            "agent.model_project_name",
            _string(
                harness.get("model_project_name", "default"),
                "agent.model_project_name",
            ),
        ),
        agent_loop=agent_loop,
        tools=_list(harness.get("tools", []), "agent.tools"),
        skills=_list(harness.get("skills", []), "agent.skills"),
        mcp_servers=_list(harness.get("mcpServers", []), "agent.mcpServers"),
        model_api_key=_string(
            model.get("apiKey", ""), "agent.model[0].apiKey", allow_empty=True
        ),
        models=models,
        version=version,
        soul=_string(harness.get("soul", ""), "agent.soul", allow_empty=True),
        knowledge=_list(harness.get("knowledge", []), "agent.knowledge"),
        web_search=web_search,
    )


def _session_config(raw: dict[str, Any]) -> SessionConfig:
    session = _mapping(raw.get("session"), "session")
    endpoint_base_url = _string(
        session.get("endpoint_base_url"),
        "session.endpoint_base_url",
        allow_empty=True,
    )
    if endpoint_base_url:
        endpoint_base_url = _validate_data_url(
            "session.endpoint_base_url", endpoint_base_url
        )
    verify_sandbox_tools = session.get("verify_sandbox_tools", False)
    if not isinstance(verify_sandbox_tools, bool):
        raise TypeError("session.verify_sandbox_tools must be a boolean")
    return SessionConfig(
        id=_string(session.get("id"), "session.id", allow_empty=True),
        name=_string(session.get("name"), "session.name", allow_empty=True),
        endpoint_base_url=endpoint_base_url,
        title=_string(session.get("title"), "session.title"),
        prompt=_string(session.get("prompt"), "session.prompt"),
        expected_substring=_string(
            session.get("expected_substring"),
            "session.expected_substring",
            allow_empty=True,
        ),
        verify_sandbox_tools=verify_sandbox_tools,
    )


def _runtime_network_config(runtime: dict[str, Any]) -> dict[str, Any]:
    """解析 Runtime 网络声明，转换为 CreateRuntimeTemplate 的 API 参数。

    输入：runtime_template 映射；缺省为公网，启用 VPC 时默认只开启私网。
    输出：NetworkConfiguration；公网模式不携带未启用的 VPC 占位信息。
    校验：网络开关必须为布尔值，至少开启一种网络；私网必须填写真实
    VPC 和子网 ID，安全组为可选的非空字符串列表。
    """
    return _network_config(
        runtime.get("network", {}), "runtime_template.network", allow_subnet_list=True
    )


def _network_config(
    value: Any, label: str, *, allow_subnet_list: bool = False
) -> dict[str, Any]:
    """校验并转换 Runtime 或 Cloud Environment 的网络声明。

    输入：网络映射与配置路径；缺省开启公网，启用私网时默认关闭公网。
    输出：公开接口的网络开关及 VpcConfiguration，单个子网转换为数组。
    校验：拒绝未知字段、非布尔开关、全部关闭的网络与私网占位 ID。
    """
    network = _mapping(value, label)
    allowed = {
        "use_private_network",
        "use_public_network",
        "vpc_id",
        "subnet_id",
        "security_group_ids",
    }
    if allow_subnet_list:
        allowed.add("subnet_ids")
    unknown = set(network) - allowed
    if unknown:
        raise RuntimeError(f"{label} 包含不支持的字段：{', '.join(sorted(unknown))}")
    private = network.get("use_private_network", False)
    if not isinstance(private, bool):
        raise TypeError(f"{label}.use_private_network 必须是布尔值")
    public = network.get("use_public_network", not private)
    if not isinstance(public, bool):
        raise TypeError(f"{label}.use_public_network 必须是布尔值")
    if not public and not private:
        raise RuntimeError(f"{label} 必须至少启用公网或私网")
    result: dict[str, Any] = {
        "EnablePublicNetwork": public,
        "EnablePrivateNetwork": private,
    }
    if private:
        vpc_id = _reject_placeholder(
            f"{label}.vpc_id", _string(network.get("vpc_id"), f"{label}.vpc_id")
        )
        subnets = _list(network.get("subnet_ids", []), f"{label}.subnet_ids")
        if subnets and network.get("subnet_id"):
            raise RuntimeError(f"{label}.subnet_id 与 subnet_ids 只能填写一项")
        if subnets:
            subnet_label = f"{label}.subnet_ids"
        else:
            subnet_label = f"{label}.subnet_id"
            subnets = [network.get("subnet_id")]
        subnet_ids = [
            _reject_placeholder(subnet_label, _string(value, subnet_label))
            for value in subnets
        ]
        groups = _list(
            network.get("security_group_ids", []), f"{label}.security_group_ids"
        )
        security_group_ids = [
            _reject_placeholder(
                f"{label}.security_group_ids[{index}]",
                _string(group, f"{label}.security_group_ids[{index}]"),
            )
            for index, group in enumerate(groups)
        ]
        result["VpcConfiguration"] = {
            "VpcId": vpc_id,
            "SubnetIds": subnet_ids,
            "SecurityGroupIds": security_group_ids,
        }
    return result


def _runtime_template_config(
    raw: dict[str, Any], *, use_runtime_template_network: bool
) -> RuntimeTemplateConfig:
    runtime = _mapping(raw.get("runtime_template"), "runtime_template")
    resources = _mapping(runtime.get("resources"), "runtime_template.resources")
    min_replicas = _positive_integer(
        resources.get("min_replicas"),
        "runtime_template.resources.min_replicas",
        minimum=0,
    )
    max_replicas = _positive_integer(
        resources.get("max_replicas"), "runtime_template.resources.max_replicas"
    )
    if min_replicas > max_replicas:
        raise RuntimeError(
            "runtime_template.resources.min_replicas must not exceed max_replicas"
        )
    image_url = runtime.get("image_url")
    if image_url is not None:
        image_url = _string(image_url, "runtime_template.image_url")
    envs = _mapping(runtime.get("envs", {}), "runtime_template.envs")
    if not all(
        isinstance(key, str) and isinstance(value, str) for key, value in envs.items()
    ):
        raise RuntimeError("runtime_template.envs keys and values must be strings")
    return RuntimeTemplateConfig(
        role_name=_string(runtime.get("role_name"), "runtime_template.role_name"),
        resources={
            "CpuMilli": _positive_integer(
                resources.get("cpu_milli"),
                "runtime_template.resources.cpu_milli",
            ),
            "MemoryMiB": _positive_integer(
                resources.get("memory_mib"),
                "runtime_template.resources.memory_mib",
            ),
            "MinReplicas": min_replicas,
            "MaxReplicas": max_replicas,
        },
        image_url=image_url,
        envs=dict(envs),
        runtime=_mapping(runtime.get("runtime", {}), "runtime_template.runtime"),
        network_configuration=_runtime_network_config(runtime)
        if use_runtime_template_network
        else {},
    )


def _session_store_config(raw: dict[str, Any]) -> SessionStoreConfig:
    session_store = _mapping(raw.get("session_store", {}), "session_store")
    network = _mapping(session_store.get("network", {}), "session_store.network")
    use_private_network = network.get("use_private_network", False)
    if not isinstance(use_private_network, bool):
        raise TypeError("session_store.network.use_private_network must be a boolean")
    vpc_id = _string(
        network.get("vpc_id"),
        "session_store.network.vpc_id",
        allow_empty=True,
    )
    raw_subnet_ids = _list(
        network.get("subnet_ids", []),
        "session_store.network.subnet_ids",
    )
    if not all(isinstance(item, str) and item.strip() for item in raw_subnet_ids):
        raise RuntimeError(
            "session_store.network.subnet_ids must contain non-empty strings"
        )
    subnet_ids = [item.strip() for item in raw_subnet_ids]
    if use_private_network:
        if not vpc_id or len(subnet_ids) != 1:
            raise RuntimeError(
                "private SessionStore requires vpc_id and exactly one subnet_id"
            )
    elif vpc_id or subnet_ids:
        raise RuntimeError(
            "set session_store.network.use_private_network to use VPC settings"
        )
    return SessionStoreConfig(
        project_name=_string(
            session_store.get("project_name", "default"),
            "session_store.project_name",
        ),
        vpc_id=vpc_id,
        subnet_ids=subnet_ids,
    )


def _route_config(raw: dict[str, Any]) -> RouteConfig:
    """解析顶层 Route 配置，兼容旧 Environment 字段并拒绝冲突。"""
    route = _mapping(raw.get("route", {}), "route")
    if set(route) - {"endpoint_id", "apig_gateway_id"}:
        raise RuntimeError("route 仅支持 endpoint_id 和 apig_gateway_id")
    environment = _mapping(raw.get("environment"), "environment")

    def selector(new, old, key, label):
        """优先新结构；旧值仅作为兼容来源，避免静默选错资源。"""
        value = _string(new.get(key, ""), label, allow_empty=True)
        legacy = _string(old.get(key, ""), key, allow_empty=True)
        if value and legacy and value != legacy:
            raise RuntimeError(f"{label} 与旧字段 {key} 冲突，请仅保留新字段")
        return value or legacy

    return RouteConfig(
        endpoint_id=selector(route, environment, "endpoint_id", "route.endpoint_id"),
        apig_gateway_id=selector(
            route,
            environment,
            "apig_gateway_id",
            "route.apig_gateway_id",
        ),
    )


def _environment_config(
    raw: dict[str, Any],
    *,
    environment_type: str = "",
    use_environment_network: bool = True,
) -> EnvironmentConfig:
    environment = _mapping(raw.get("environment"), "environment")
    api_key = _mapping(environment.get("env_api_key"), "environment.env_api_key")
    environment_type = environment_type or _string(
        environment.get("type", "Cloud"), "environment.type"
    )
    if environment_type not in {"Cloud", "SelfHosted"}:
        raise RuntimeError("environment.type must be Cloud or SelfHosted")
    resources = {}
    if environment_type == "Cloud":
        raw_resources = _mapping(environment.get("resources"), "environment.resources")
        resources = {
            "CpuMilli": _positive_integer(
                raw_resources.get("cpu_milli"), "environment.resources.cpu_milli"
            ),
            "MemoryMb": _positive_integer(
                raw_resources.get("memory_mb"), "environment.resources.memory_mb"
            ),
        }
    metadata = _mapping(environment.get("metadata", {}), "environment.metadata")
    if not all(
        isinstance(key, str) and isinstance(value, str)
        for key, value in metadata.items()
    ):
        raise RuntimeError("environment.metadata keys and values must be strings")
    env_vars = _mapping(
        environment.get("env_vars", environment.get("envs", {})),
        "environment.env_vars",
    )
    if not all(
        isinstance(key, str)
        and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key)
        and isinstance(value, str)
        for key, value in env_vars.items()
    ):
        raise RuntimeError(
            "environment.env_vars requires valid variable names and string values"
        )
    if (
        "env_vars" in environment
        and "envs" in environment
        and environment["envs"] != env_vars
    ):
        raise RuntimeError("use only environment.env_vars; envs is a legacy alias")
    return EnvironmentConfig(
        type=environment_type,
        resources=resources,
        metadata=dict(metadata),
        env_vars=dict(env_vars),
        networking=(
            _network_config(environment.get("network", {}), "environment.network")
            if environment_type == "Cloud" and use_environment_network
            else {}
        ),
        endpoint_id=_string(
            _route_config(raw).endpoint_id,
            "route.endpoint_id",
            allow_empty=True,
        ),
        apig_gateway_id=_string(
            _route_config(raw).apig_gateway_id,
            "route.apig_gateway_id",
            allow_empty=True,
        ),
        env_api_key_id=_string(
            api_key.get("id"), "environment.env_api_key.id", allow_empty=True
        ),
        env_api_key_value=_string(
            api_key.get("value"),
            "environment.env_api_key.value",
            allow_empty=True,
        ),
    )


def validated_config(
    *,
    model_id: str = "",
    model_base_url: str = "",
    model_api_key_name: str = "",
    require_model_key_name: bool = True,
    require_credentials: bool = True,
    environment_type: str = "",
    use_runtime_template_network: bool = True,
    use_environment_network: bool = True,
) -> ExampleConfig:
    """读取 config.yaml，并让显式 CLI 参数覆盖对应 YAML 字段。"""

    raw = _read_yaml()
    return ExampleConfig(
        route=_route_config(raw),
        control=_control_config(raw, require_credentials=require_credentials),
        session=_session_config(raw),
        harness=_harness_config(
            raw,
            model_id=model_id,
            model_base_url=model_base_url,
            model_api_key_name=model_api_key_name,
            require_model_key_name=require_model_key_name,
        ),
        session_store=_session_store_config(raw),
        runtime_template=_runtime_template_config(
            raw, use_runtime_template_network=use_runtime_template_network
        ),
        environment=_environment_config(
            raw,
            environment_type=environment_type,
            use_environment_network=use_environment_network,
        ),
    )


def _write_runtime_values(
    *,
    api_key_id: str | None = None,
    api_key_value: str | None = None,
    environment_type: str | None = None,
    session_id: str | None = None,
    session_name: str | None = None,
    endpoint_base_url: str | None = None,
    workspace_id: str | None = None,
) -> None:
    path = config_path()
    raw = _read_yaml()
    if workspace_id is not None:
        raw["workspace_id"] = workspace_id
    if environment_type is not None:
        if environment_type not in {"Cloud", "SelfHosted"}:
            raise RuntimeError("environment.type must be Cloud or SelfHosted")
        _mapping(raw.get("environment"), "environment")["type"] = environment_type
    if api_key_id is not None or api_key_value is not None:
        environment = _mapping(raw.get("environment"), "environment")
        api_key = _mapping(environment.get("env_api_key"), "environment.env_api_key")
        if api_key_id is not None:
            api_key["id"] = api_key_id
        if api_key_value is not None:
            api_key["value"] = api_key_value
    if (
        session_id is not None
        or session_name is not None
        or endpoint_base_url is not None
    ):
        session = _mapping(raw.get("session"), "session")
        if session_id is not None:
            session["id"] = session_id
        if session_name is not None:
            session["name"] = session_name
        if endpoint_base_url is not None:
            session["endpoint_base_url"] = endpoint_base_url
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        yaml.safe_dump(
            raw,
            allow_unicode=True,
            sort_keys=False,
            default_flow_style=False,
        ),
        encoding="utf-8",
    )
    os.chmod(temporary, 0o600)
    temporary.replace(path)


def persist_environment_api_key(
    api_key_id: str, value: str, *, environment_type: str | None = None
) -> None:
    """将 01 创建的 Environment API Key 标识和明文写入 YAML。"""

    if not api_key_id or not value:
        raise RuntimeError("refusing to persist an empty Environment API Key")
    _write_runtime_values(
        api_key_id=api_key_id, api_key_value=value, environment_type=environment_type
    )


def persist_workspace(workspace_id: str) -> None:
    """固定已创建资源的服务端归属，后续对话与清理使用同一 Workspace。"""
    if workspace_id:
        _write_runtime_values(workspace_id=workspace_id)


def persist_session(
    session_id: str,
    name: str,
    endpoint_base_url: str,
    *,
    workspace_id: str | None = None,
) -> None:
    """将 01 创建的 Session 标识及其数据面地址写入 YAML。"""

    if not session_id or not endpoint_base_url:
        raise RuntimeError("refusing to persist incomplete Session data")
    _write_runtime_values(
        session_id=session_id,
        session_name=name,
        endpoint_base_url=endpoint_base_url,
        workspace_id=workspace_id,
    )


def clear_runtime_values() -> None:
    """清空 YAML 中由 01 写入的运行时凭据和 Session 标识。"""

    _write_runtime_values(
        api_key_id="",
        api_key_value="",
        session_id="",
        session_name="",
        endpoint_base_url="",
    )
