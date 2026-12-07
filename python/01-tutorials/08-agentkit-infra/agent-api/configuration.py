"""独立配置加载，保留 Agent JSON 原始字段名和 JSON Schema 属性名。"""

import json
import os
import re
from pathlib import Path

import yaml

CREATE_FIELDS = {
    "Name",
    "Description",
    "Model",
    "AgentLoop",
    "System",
    "Tools",
    "McpServers",
    "Skills",
    "KnowledgeContexts",
    "MultiAgent",
    "Metadata",
    "Type",
    "Payload",
    "ClientToken",
    "ProjectName",
}


def mapping(value, label):
    """校验映射类型。

    输入：配置值和字段路径；输出：映射；不输出字段内容。
    """
    if not isinstance(value, dict):
        raise TypeError(f"{label} 必须为对象")
    return value


def required_text(value, label):
    """校验非空单行字符串。

    输入：字段值和路径；输出：去首尾空白的字符串。
    """
    if (
        not isinstance(value, str)
        or not value.strip()
        or any(ord(c) < 32 for c in value)
    ):
        raise ValueError(f"{label} 必须为非空单行字符串")
    return value.strip()


def resolve(value, path="config"):
    """递归解析完整环境变量引用。

    输入：YAML 对象；输出：同结构配置，不变更键名。
    边界：未设置的显式引用立即失败；多行提示词原样保留。
    """
    if isinstance(value, str):
        match = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", value)
        if match:
            return required_text(os.environ.get(match[1]), f"{path} 的环境变量")
        return value
    if isinstance(value, list):
        return [resolve(item, f"{path}[{index}]") for index, item in enumerate(value)]
    if isinstance(value, dict):
        if any(not isinstance(key, str) for key in value):
            raise ValueError(f"{path} 的键必须为字符串")
        return {key: resolve(item, f"{path}.{key}") for key, item in value.items()}
    return value


def load_config(path):
    """加载当前目录配置。

    输入：显式配置路径；输出：原始配置，不读取上级文件。
    """
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except OSError:
        raise ValueError("无法读取配置，请先复制 config.yaml.example") from None
    except yaml.YAMLError:
        raise ValueError("配置不是有效 YAML") from None
    return mapping(raw, "config")


def resource_ids(raw):
    """读取既有资源 ID。

    输入：runtime/environment 配置；输出：RuntimeId 与 EnvironmentId。
    """
    runtime = resolve(mapping(raw.get("runtime"), "runtime"), "runtime")
    env = resolve(mapping(raw.get("environment"), "environment"), "environment")
    return (
        required_text(runtime.get("id"), "runtime.id"),
        required_text(env.get("id"), "environment.id"),
    )


def agent_payload(raw):
    """生成 CreateAgent 请求。

    输入：Agent 配置和既有资源 ID；输出：不改写嵌套结构的请求对象。
    边界：所有配置均写入 Agent，不注入 Runtime，也不转成请求级覆盖。
    """
    runtime_id, environment_id = resource_ids(raw)
    payload = resolve(mapping(raw.get("agent"), "agent"), "agent")
    if set(payload) - CREATE_FIELDS:
        raise ValueError("agent 包含未声明的顶层字段，参见 agent-api.md")
    payload["Name"] = required_text(payload.get("Name"), "agent.Name")
    model = mapping(payload.get("Model"), "agent.Model")
    required_text(model.get("Id"), "agent.Model.Id")
    if model.get("Effort") is not None:
        effort = model["Effort"]
        if isinstance(effort, dict):
            if set(effort) != {"Type"}:
                raise ValueError("agent.Model.Effort 只允许 Type")
            effort = effort["Type"]
        if effort not in ("low", "medium", "high", "xhigh", "max"):
            raise ValueError("agent.Model.Effort 无效")
    if model.get("Speed", "standard") not in ("standard", "fast"):
        raise ValueError("agent.Model.Speed 无效")
    if model.get("InferenceGeo") not in (None, "us", "global"):
        raise ValueError("agent.Model.InferenceGeo 无效")
    if "CompactThreshold" in model:
        threshold = model["CompactThreshold"]
        if type(threshold) is not int or not 1 <= threshold <= 9007199254740991:
            raise ValueError("agent.Model.CompactThreshold 必须为正整数")
    if payload.get("Type", "shared-runtime") not in (
        "shared-runtime",
        "dedicated-runtime",
    ):
        raise ValueError("agent.Type 无效")
    if payload.get("AgentLoop", "adk") not in ("adk", "codex", "dsh", "piagent"):
        raise ValueError("agent.AgentLoop 无效")
    for key, limit in (
        ("Tools", 128),
        ("McpServers", 20),
        ("Skills", 20),
        ("KnowledgeContexts", 1),
    ):
        entries = payload.get(key)
        if entries is None:
            entries = []
        if (
            not isinstance(entries, list)
            or len(entries) > limit
            or any(not isinstance(item, dict) for item in entries)
        ):
            raise ValueError(f"agent.{key} 必须为最多 {limit} 项的对象列表")
        payload[key] = entries
    for context in payload["KnowledgeContexts"]:
        if (
            context.get("type") != "openviking_context"
            or context.get("usage") != "knowledge"
        ):
            raise ValueError(
                "KnowledgeContexts 需使用 type=openviking_context、usage=knowledge"
            )
        ref = mapping(context.get("credential_ref"), "KnowledgeContexts.credential_ref")
        if (
            set(ref) != {"type", "Name", "PoolName"}
            or ref["type"] != "identity_api_key_provider"
        ):
            raise ValueError(
                "KnowledgeContexts.credential_ref 必须为 Identity provider 引用"
            )
        required_text(ref["Name"], "credential_ref.Name")
        required_text(ref["PoolName"], "credential_ref.PoolName")
        if not required_text(context.get("context_id"), "context_id").startswith("ov-"):
            raise ValueError("KnowledgeContexts.context_id 必须以 ov- 开头")
        if context.get("path", "resources") != "resources" or "target_uri" in context:
            raise ValueError(
                "KnowledgeContexts 只允许 resources 路径，不允许 target_uri"
            )
    payload.update(RuntimeId=runtime_id, EnvironmentId=environment_id)
    try:
        json.dumps(payload, allow_nan=False)
    except (ValueError, TypeError):
        raise ValueError("Agent 配置包含不能表示为 JSON 的值") from None
    return payload
