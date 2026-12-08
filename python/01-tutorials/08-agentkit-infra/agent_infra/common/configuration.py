"""把共享 YAML 中的模型、MCP 和 Skill 转换为各模式的部署参数。"""

import re
from dataclasses import replace
from urllib.parse import urlsplit

from .config import _string

MANAGED_ENVS = {
    "MODEL_NAME",
    "MODEL_PROVIDER",
    "MODEL_API_BASE",
    "MODEL_AGENT_NAME",
    "MODEL_AGENT_PROVIDER",
    "MODEL_AGENT_API_BASE",
    "MODEL_AGENT_API_KEY",
    "MODEL_AGENT_API_KEY_NAME",
    "SYSTEM_PROMPT",
    "MCP_SERVERS",
    "MCP_TOOLSET_ID",
    "SKILLS",
    "RUNTIME",
    "HARNESS_SANDBOX_TOOL_ID",
}


def _mcp_servers(entries):
    """校验 MCP，并生成 CreateAgent / UpdateAgent 的 Payload.mcpServers。

    输入：远程 URL 配置或平台 MCPServiceId 引用，兼容 API 字段拼写。
    输出：保留服务名称的 Agent 配置，不生成 Runtime 环境变量。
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
        "Protocol": "protocol",
        "MCPServiceId": "mcp_service_id",
        "mcpServiceId": "mcp_service_id",
        "Headers": "headers",
        "apiKey": "api_key",
        "apiKeyHeader": "api_key_header",
        "apiKeyBearer": "api_key_bearer",
    }
    for index, entry in enumerate(entries):
        label = f"agent.mcpServers[{index}]"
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
            "mcp_service_id",
            "headers",
        }:
            raise RuntimeError(f"{label} 包含不支持的 MCP 字段")
        if "mcp_service_id" in server:
            if set(server) - {"mcp_service_id", "name", "type"}:
                raise RuntimeError(f"{label} 平台引用不能同时包含 URL 或鉴权配置")
            if server.get("type", "custom") != "custom":
                raise RuntimeError(f"{label}.Type 必须是 custom")
            service_id = _string(server["mcp_service_id"], f"{label}.MCPServiceId")
            if not re.fullmatch(r"m-[A-Za-z0-9_-]+", service_id):
                raise RuntimeError(f"{label}.MCPServiceId 格式无效")
            definition = {"Type": "custom", "MCPServiceId": service_id}
            if "name" in server:
                name = _string(server["name"], f"{label}.name")
                if (
                    not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", name)
                    or name in names
                ):
                    raise RuntimeError(f"{label}.name 格式无效或重复")
                names.add(name)
                definition["Name"] = name
            servers.append(definition)
            continue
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
            _ = url.port
        except ValueError:
            valid = False
        if not valid:
            raise RuntimeError(f"{label}.endpoint 必须是无内嵌凭据的 HTTP(S) 地址")
        protocol = _string(
            server.get("protocol", "streamable_http"), f"{label}.protocol"
        ).replace("-", "_")
        if protocol not in {"streamable_http", "sse"}:
            raise RuntimeError(f"{label}.protocol 仅支持 streamable_http 或 sse")
        definition = {
            "Name": name,
            "Type": "url",
            "Url": endpoint,
            "Protocol": protocol,
        }
        if "api_key_header" in server:
            header = _string(server["api_key_header"], f"{label}.api_key_header")
            if not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", header):
                raise RuntimeError(
                    f"{label}.api_key_header 必须是合法的 HTTP Header 名称"
                )
            definition["ApiKeyHeader"] = header
        if "api_key_bearer" in server:
            if not isinstance(server["api_key_bearer"], bool):
                raise RuntimeError(f"{label}.api_key_bearer 必须是布尔值")
            definition["ApiKeyBearer"] = server["api_key_bearer"]
        if server.get("api_key"):
            key = _string(server["api_key"], f"{label}.api_key")
            if any(c in key for c in "\r\n"):
                raise RuntimeError(f"{label}.api_key 必须是单行字符串")
            definition["ApiKey"] = key
        if "headers" in server:
            headers = server["headers"]
            if not isinstance(headers, dict):
                raise TypeError(f"{label}.Headers 必须是映射")
            definition["Headers"] = {}
            for header, value in headers.items():
                if not isinstance(header, str) or not re.fullmatch(
                    r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", header
                ):
                    raise RuntimeError(f"{label}.Headers 包含非法 Header 名称")
                text = _string(value, f"{label}.Headers.{header}")
                if any(c in text for c in "\r\n"):
                    raise RuntimeError(f"{label}.Headers 的值必须是单行字符串")
                definition["Headers"][header] = text
        servers.append(definition)
    if len(servers) > 20:
        raise RuntimeError("agent.mcpServers 最多 20 项")
    connections = []
    for server in servers:
        if server["Type"] == "custom":
            definition = {"type": "custom", "mcpServiceId": server["MCPServiceId"]}
            if "Name" in server:
                definition["name"] = server["Name"]
        else:
            definition = {
                "name": server["Name"],
                "url": server["Url"],
                "protocol": server["Protocol"],
            }
            headers = dict(server.get("Headers", {}))
            if "ApiKey" in server:
                header = server.get("ApiKeyHeader", "Authorization")
                if any(key.lower() == header.lower() for key in headers):
                    raise RuntimeError("MCP headers 与 api_key 重复定义鉴权头")
                bearer = server.get("ApiKeyBearer", header.lower() == "authorization")
                headers[header] = ("Bearer " if bearer else "") + server["ApiKey"]
            if headers:
                definition["headers"] = headers
        connections.append(definition)
    return connections


def _skills(entries):
    """将技能转换为 CreateAgent / UpdateAgent 的 Payload.skills 对象数组。

    输入：custom / anthropic 引用或 external_skill_package 对象。
    输出：统一 API 字段，不把技能选择写入 Runtime。
    异常：裸字符串、缺少完整引用版本及非法下载地址在请求前报错。
    """
    packages = []
    for index, entry in enumerate(entries):
        label = f"agent.skills[{index}]"
        if isinstance(entry, dict):
            package = {}
            aliases = {
                "type": "Type",
                "source": "Source",
                "url": "Url",
                "skill_id": "SkillId",
                "skillId": "SkillId",
                "version": "Version",
            }
            for key, value in entry.items():
                normalized = aliases.get(key, key)
                if normalized in package:
                    raise RuntimeError(f"{label} 重复定义 {normalized}")
                package[normalized] = value
            if package.get("Type") in {"custom", "anthropic"}:
                if set(package) - {"Type", "SkillId", "Version"}:
                    raise RuntimeError(f"{label} 技能引用仅支持 Type、SkillId、Version")
                skill_id = _string(package.get("SkillId"), f"{label}.SkillId")
                canonical = {"Type": package["Type"], "SkillId": skill_id}
                version = package.get("Version")
                if version is not None:
                    canonical["Version"] = _string(version, f"{label}.Version")
                if package["Type"] == "custom":
                    qualified = "/" in skill_id or "." in skill_id
                    if qualified and not re.fullmatch(
                        r"[A-Za-z0-9_-]+[/.][A-Za-z0-9_-]+", skill_id
                    ):
                        raise RuntimeError(f"{label}.SkillId 必须是两段完整技能引用")
                    if qualified and (
                        not canonical.get("Version") or canonical["Version"] == "latest"
                    ):
                        raise RuntimeError(
                            f"{label}.Version 完整技能引用必须指定固定版本"
                        )
                if canonical not in packages:
                    packages.append(canonical)
                continue
            if set(package) - {"Type", "Source", "Url", "Version"}:
                raise RuntimeError(
                    f"{label} 外部 Skill 仅支持 type、source、url、version"
                )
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
                _ = url.port
            except ValueError:
                valid = False
            if not valid:
                raise RuntimeError(f"{label}.Url 必须是无内嵌凭据的 HTTPS 下载地址")
            canonical = {
                "Type": "external_skill_package",
                "Source": "public_url",
                "Url": address,
                "Version": _string(package.get("Version", "v1"), f"{label}.version"),
            }
            if canonical not in packages:
                packages.append(canonical)
            continue
        raise RuntimeError(
            f"{label} 必须是 Agent Skill 对象；Hub/Space 字符串请改为 "
            "Type: custom、SkillId 和 Version，外部 ZIP 使用 external_skill_package"
        )
    if len(packages) > 20:
        raise RuntimeError("agent.skills 最多 20 项")
    aliases = {
        "Type": "type",
        "Source": "source",
        "Url": "url",
        "SkillId": "skillId",
        "Version": "version",
    }
    return [
        {aliases[key]: value for key, value in package.items()} for package in packages
    ]


def configure_integrations(config, mode, *, require_model_key=False):
    """转换配置，不修改 YAML 或向工具 Worker 注入模型密钥。

    输入：已校验的资源配置及模式。
    输出：模型、Skill 和 MCP 写入 Agent Payload。
    凭据：显式 MODEL_API_KEY 保留在 Runtime 环境变量，不复制到 Agent。
    冲突：其他能力配置必须写在 agent 下，不能通过 runtime_template.envs 覆盖。
    """
    direct = mode == "direct"
    provider = "openai"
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
    if direct:
        envs["MODEL_PROVIDER"] = provider
    elif require_model_key and not config.model_api_key_name:
        raise RuntimeError("Queue 模式必须填写 agent.model[0].apiKeyName")
    servers = _mcp_servers(config.harness.mcp_servers)
    packages = _skills(config.harness.skills)
    return replace(
        config,
        harness=replace(config.harness, mcp_servers=servers, skills=packages),
        runtime_template=replace(config.runtime_template, envs=envs),
    )
