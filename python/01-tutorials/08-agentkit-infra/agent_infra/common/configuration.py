"""把共享 YAML 中的模型、MCP 和 Skill 转换为各模式的部署参数。"""

import json
import re
from dataclasses import replace
from urllib.parse import urlsplit

from .config import _read_yaml, _string


MANAGED_ENVS = {
    "MODEL_NAME",
    "MODEL_PROVIDER",
    "MODEL_API_BASE",
    "MODEL_API_KEY",
    "MODEL_AGENT_NAME",
    "MODEL_AGENT_PROVIDER",
    "MODEL_AGENT_API_BASE",
    "MODEL_AGENT_API_KEY",
    "MODEL_AGENT_API_KEY_NAME",
    "SYSTEM_PROMPT",
    "MCP_SERVERS",
    "SKILLS",
    "RUNTIME",
    "HARNESS_SANDBOX_TOOL_ID",
}


def _mcp_servers(entries):
    """校验 Direct 的远程 MCP，并生成 Harness App 配置。

    输入：共享的 name / endpoint / protocol 配置，兼容已有 Name / Type / Url。
    输出：服务定义；支持 Streamable HTTP、SSE、自定义鉴权头和 Bearer 开关。
    异常：重复名称、无效地址及不支持的配置在部署前报错。
    """
    servers, names = [], set()
    aliases = {
        "Name": "name",
        "Url": "endpoint",
        "url": "endpoint",
        "Type": "type",
        "ApiKey": "api_key",
        "ApiKeyHeader": "api_key_header",
        "ApiKeyBearer": "api_key_bearer",
    }
    for index, entry in enumerate(entries):
        label = f"agent.mcp_servers[{index}]"
        if not isinstance(entry, dict):
            raise TypeError(f"{label} 必须是映射")
        server = {}
        for key, value in entry.items():
            normalized = aliases.get(key, key)
            if normalized in server:
                raise RuntimeError(f"{label} 重复定义 {normalized}")
            server[normalized] = value
        if set(server) - {
            "name",
            "endpoint",
            "type",
            "protocol",
            "api_key",
            "api_key_header",
            "api_key_bearer",
        }:
            raise RuntimeError(
                f"{label} 仅支持 name、endpoint、protocol、api_key、api_key_header、api_key_bearer"
            )
        if server.get("type", "url") != "url":
            raise RuntimeError(f"{label} 仅支持远程 URL MCP")
        name = _string(server.get("name"), f"{label}.name")
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", name) or name in names:
            raise RuntimeError(
                f"{label}.name 必须唯一且匹配 [A-Za-z][A-Za-z0-9_-]{{0,63}}"
            )
        names.add(name)
        endpoint = _string(server.get("endpoint"), f"{label}.endpoint")
        try:
            url = urlsplit(endpoint)
            valid = (
                url.scheme in {"https", "http"}
                and url.hostname
                and url.username is None
                and url.password is None
                and not url.fragment
                and not any(c.isspace() or ord(c) < 32 for c in endpoint)
            )
            url.port
        except ValueError:
            valid = False
        if not valid:
            raise RuntimeError(f"{label}.endpoint 必须是无内嵌凭据的 HTTP(S) 地址")
        protocol = server.get("protocol", "streamable-http")
        if protocol not in {"streamable-http", "sse"}:
            raise RuntimeError(f"{label}.protocol 仅支持 streamable-http 或 sse")
        definition = {"protocol": protocol, "endpoint": endpoint}
        if "api_key_header" in server:
            header = _string(server["api_key_header"], f"{label}.api_key_header")
            if not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", header):
                raise RuntimeError(
                    f"{label}.api_key_header 必须是合法的 HTTP Header 名称"
                )
            definition["api_key_header"] = header
        if "api_key_bearer" in server:
            if not isinstance(server["api_key_bearer"], bool):
                raise RuntimeError(f"{label}.api_key_bearer 必须是布尔值")
            definition["api_key_bearer"] = server["api_key_bearer"]
        if server.get("api_key"):
            key = _string(server["api_key"], f"{label}.api_key")
            if any(c in key for c in "\r\n"):
                raise RuntimeError(f"{label}.api_key 必须是单行字符串")
            definition["api_key"] = key
        servers.append(definition)
    return servers


def _skills(entries):
    """分离 Direct 的 Hub/Space 引用与外部 ZIP 包。

    输入：字符串引用或 Type / Source / Url 对象，兼容对应小写字段。
    输出：运行时的 SKILLS 字符串和写入 Agent 的外部 Skill 对象。
    异常：未知字段、非 public_url 来源及非法 HTTPS 下载地址在请求前报错。
    """
    refs, packages = [], []
    for index, entry in enumerate(entries):
        label = f"agent.skills[{index}]"
        if isinstance(entry, dict):
            package = {}
            aliases = {"type": "Type", "source": "Source", "url": "Url"}
            for key, value in entry.items():
                normalized = aliases.get(key, key)
                if normalized in package:
                    raise RuntimeError(f"{label} 重复定义 {normalized}")
                package[normalized] = value
            if set(package) - {"Type", "Source", "Url"}:
                raise RuntimeError(f"{label} 外部 Skill 仅支持 Type、Source、Url")
            if package.get("Type") != "external_skill_package":
                raise RuntimeError(f"{label}.Type 必须是 external_skill_package")
            if package.get("Source", "public_url") != "public_url":
                raise RuntimeError(f"{label}.Source 仅支持 public_url")
            address = _string(package.get("Url"), f"{label}.Url")
            try:
                url = urlsplit(address)
                valid = (
                    url.scheme == "https"
                    and url.hostname
                    and url.username is None
                    and url.password is None
                    and not url.fragment
                    and not any(c.isspace() or ord(c) < 32 for c in address)
                )
                url.port
            except ValueError:
                valid = False
            if not valid:
                raise RuntimeError(f"{label}.Url 必须是无内嵌凭据的 HTTPS 下载地址")
            canonical = {
                "Type": "external_skill_package",
                "Source": "public_url",
                "Url": address,
            }
            if canonical not in packages:
                packages.append(canonical)
            continue
        if not isinstance(entry, str):
            raise RuntimeError(f"{label} 必须是 Hub/Space 字符串引用或外部 Skill 对象")
        ref = _string(entry, label)
        if "," in ref or "://" in ref or any(c.isspace() for c in ref):
            raise RuntimeError(f"{label} 必须是单个 Skill 引用，不能是 URL")
        if ref.startswith("ss-") and not re.fullmatch(
            r"ss-[A-Za-z0-9_-]+(?::s-[A-Za-z0-9_-]+)?", ref
        ):
            raise RuntimeError(f"{label} 的 Skill Space 引用格式无效")
        if ref not in refs:
            refs.append(ref)
    return ",".join(refs), packages


def configure_integrations(config, mode, *, require_model_key=False):
    """转换配置，不修改 YAML 或向工具 Worker 注入模型密钥。

    输入：已校验的资源配置及模式。读取同一个 config.yaml 的模型扩展字段。
    输出：模型地址与凭据保留在 Agent；仅 Direct 注入 MCP 和 Skill。
    冲突：能力配置必须写在 agent 下，不能同时通过 runtime_template.envs 覆盖。
    """
    direct = mode == "direct"
    raw = _read_yaml()
    model = raw["agent"]["model"]
    provider = _string(model.get("provider", "openai"), "agent.model.provider")
    if not direct and provider != "openai":
        raise RuntimeError("Queue 示例使用方舟命名 Key，只支持 openai 兼容协议")
    conflicts = sorted(MANAGED_ENVS.intersection(config.runtime_template.envs))
    if conflicts:
        raise RuntimeError(
            "请将模型、Skill、MCP 配置移到 agent，移除 runtime_template.envs 中的："
            + ", ".join(conflicts)
        )
    envs = dict(config.runtime_template.envs)
    envs.update(
        {
            "MODEL_AGENT_NAME": config.model_id,
            "MODEL_AGENT_PROVIDER": provider,
        }
    )
    tools = list(config.harness.tools)
    packages = []
    if direct:
        skills, packages = _skills(config.harness.skills)
        envs.update(
            {
                "MODEL_PROVIDER": provider,
                "MCP_SERVERS": json.dumps(
                    _mcp_servers(config.harness.mcp_servers), ensure_ascii=False
                ),
                "SKILLS": skills,
            }
        )
    else:
        # 共享 YAML 中的 Direct MCP 配置及工具绑定不进入 Queue Harness。
        tools = [
            tool
            for tool in tools
            if not isinstance(tool, dict)
            or tool.get("Type", tool.get("type")) != "mcp_toolset"
        ]
        if require_model_key and not config.model_api_key_name:
            raise RuntimeError("Queue 模式必须填写 agent.model.api_key_name")
    return replace(
        config,
        harness=replace(config.harness, tools=tools, mcp_servers=[], skills=packages),
        runtime_template=replace(config.runtime_template, envs=envs),
    )
