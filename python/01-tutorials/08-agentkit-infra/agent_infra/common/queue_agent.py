"""将共享配置转换为 akx 队列执行器使用的独立 Agent 字段。"""

from copy import deepcopy
import re

from .configuration import _mcp_servers, _skills


def public_fields(value):
    """按 akx 公共响应拼写比较字段；JSON Schema 和 Header 名保持原样。"""
    if isinstance(value, list):
        return [public_fields(item) for item in value]
    if not isinstance(value, dict):
        return value
    result = {}
    for key, item in value.items():
        words = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key).split("_")
        name = "".join(word[:1].upper() + word[1:] for word in words)
        if name in result:
            raise RuntimeError(f"Agent 配置包含重复字段：{name}")
        result[name] = (
            deepcopy(item)
            if name in {"InputSchema", "Headers"}
            else public_fields(item)
        )
    return result


def configuration(config):
    """队列只发送执行字段；模型使用首个条目，Key 在创建 Session 时关联。"""
    agent = config.harness
    skills = _skills(agent.skills)
    for skill in skills:
        if skill["type"] not in {"custom", "anthropic"}:
            raise RuntimeError(
                "Queue Skills 必须使用已注册的 custom / anthropic 引用；"
                "请先注册 external_skill_package，再填写 type、skillId、version"
            )
    servers = []
    for server in _mcp_servers(agent.mcp_servers):
        if server.get("type", "url") != "url":
            raise RuntimeError("Queue McpServers 必须使用 type: url 和具体 URL")
        servers.append(public_fields({"type": "url", **server}))
    tools = public_fields(agent.tools)
    for tool in tools:
        if tool.get("Type") != "agent_toolset_20260401":
            continue
        for item in tool.get("Configs", []):
            if "Name" not in item and "Type" in item:
                item["Name"] = item["Type"]
            if "Type" in item and item.get("Name") != item["Type"]:
                raise RuntimeError("Queue 内置工具的 Name 与 Type 必须一致")
    referenced = {
        tool.get("McpServerName") for tool in tools if tool.get("Type") == "mcp_toolset"
    }
    for server in servers:
        if server["Name"] not in referenced:
            tools.append(
                {
                    "Type": "mcp_toolset",
                    "McpServerName": server["Name"],
                    "DefaultConfig": {
                        "Enabled": True,
                        "PermissionPolicy": {"Type": "always_allow"},
                    },
                }
            )
    web_search_configured = any(
        tool.get("Type") == "agent_toolset_20260401"
        and (
            tool.get("DefaultConfig", {}).get("Enabled", True)
            or any(
                item.get("Type", item.get("Name")) == "web_search"
                for item in tool.get("Configs", [])
            )
        )
        for tool in tools
    )
    if agent.web_search and not web_search_configured:
        tools.append(
            {
                "Type": "agent_toolset_20260401",
                "DefaultConfig": {"Enabled": False},
                "Configs": [
                    {
                        "Name": "web_search",
                        "Enabled": True,
                        "PermissionPolicy": {"Type": "always_allow"},
                    }
                ],
            }
        )
    return {
        "Model": {"Id": config.model_id, "BaseUrl": config.model_base_url},
        "System": "\n\n".join(
            part for part in (agent.system_prompt, agent.soul) if part
        ),
        "Tools": tools,
        "McpServers": servers,
        "Skills": public_fields(skills),
        "KnowledgeContexts": public_fields(agent.knowledge),
    }
