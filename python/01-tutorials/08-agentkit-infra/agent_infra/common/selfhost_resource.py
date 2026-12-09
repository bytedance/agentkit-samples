"""通过 EnvironmentResource 部署并回收 SelfHosted 工具后端。"""

from __future__ import annotations

import uuid
from typing import Any

from .clients import TopClient
from .config import _mapping, _positive_integer, _read_yaml, _string
from .dispatcher import validate_connection
from .iam import ensure_runtime_role
from .state import emit, save_state, update_resource, wait_until

REGISTRY = "enterprise-public-cn-beijing.cr.volces.com/vefaas-public"
SANDBOX_IMAGE = f"{REGISTRY}/agentkit-selfhostsandbox:tool-ark-skills-0.0.2"
RUNTIME_IMAGE = f"{REGISTRY}/agentkit-selfhostsandbox:runtime-ark-skills-0.0.2"


def deploy(
    config,
    state: dict[str, Any],
    conn: dict[str, str],
    *,
    json_output: bool = False,
) -> None:
    """复用 HTTP 示例的 Ark Target 契约；凭据仅发送，不落入资源状态。"""
    client = TopClient(config.control)
    validate_connection(client, conn)
    raw = _mapping(_read_yaml().get("self_host", {}), "self_host")
    options = _mapping(
        raw.get("environment_resource", {}), "self_host.environment_resource"
    )
    resource = state["resources"].get("environment_resource", {})
    if not resource.get("id"):
        role, _ = ensure_runtime_role(
            config.control,
            _string(
                options.get("role_name", config.runtime_role_name),
                "self_host.environment_resource.role_name",
            ),
        )
        token = state["tokens"].setdefault("resource_create", uuid.uuid4().hex)
        save_state(state)
        body = {
            "Name": state["names"]["environment"] + "-backend",
            "ClientToken": token,
            "RoleName": role,
            "Target": {
                "Type": "Ark",
                "EnvironmentId": conn["environment_id"],
                "BaseUrl": conn["base_url"],
                "EnvironmentKey": conn["environment_key"],
            },
            "Sandbox": {
                "ImageUrl": _string(
                    options.get("sandbox_image", SANDBOX_IMAGE),
                    "self_host.environment_resource.sandbox_image",
                ),
                "EnvVars": config.environment.env_vars,
                "Resources": {
                    "CpuMilli": _positive_integer(
                        options.get("sandbox_cpu_milli", 2000), "sandbox_cpu_milli"
                    ),
                    "MemoryMb": _positive_integer(
                        options.get("sandbox_memory_mb", 4096), "sandbox_memory_mb"
                    ),
                },
            },
            "Runtime": {
                "ImageUrl": _string(
                    options.get("runtime_image", RUNTIME_IMAGE),
                    "self_host.environment_resource.runtime_image",
                ),
            },
        }
        emit("request", "创建 SelfHosted EnvironmentResource", json_output=json_output)
        created = client.call("CreateEnvironmentResource", body)
        resource_id = created.get("ResourceId")
        if not isinstance(resource_id, str) or not resource_id:
            raise RuntimeError(
                "CreateEnvironmentResource response is missing ResourceId"
            )
        update_resource(
            state,
            "environment_resource",
            {
                "id": resource_id,
                "status": created.get("Status"),
                "owned": True,
                "environment_id": conn["environment_id"],
                "target_type": "Ark",
            },
        )
        resource = state["resources"]["environment_resource"]
    if (
        resource.get("environment_id") != conn["environment_id"]
        or resource.get("target_type") != "Ark"
    ):
        raise RuntimeError("SelfHosted EnvironmentResource 与本轮 Environment 不一致")
    ready = wait_until(
        lambda: client.call("GetEnvironmentResource", {"ResourceId": resource["id"]}),
        lambda value: (
            value.get("Status") == "Ready"
            and isinstance(value.get("DesiredGeneration"), int)
            and value["DesiredGeneration"] == value.get("ObservedGeneration")
            and not value.get("ErrorCode")
        ),
        lambda value: (
            str(value.get("ErrorCode") or value.get("Status"))
            if value.get("Status") in {"Failed", "DeleteFailed", "Deleted"}
            or value.get("ErrorCode")
            else None
        ),
        description="SelfHosted EnvironmentResource Ready",
        json_output=json_output,
        report_result=False,
    )
    update_resource(
        state,
        "environment_resource",
        {
            "status": ready["Status"],
            "revision": ready.get("Revision"),
            "desired_generation": ready["DesiredGeneration"],
            "observed_generation": ready["ObservedGeneration"],
            "tool_id": ready.get("ToolId"),
            "runtime_id": ready.get("RuntimeId"),
        },
    )
    emit(
        "completed",
        "SelfHosted 后端已就绪，请执行 create-session 和 run-sse",
        json_output=json_output,
        resource_id=resource["id"],
        tool_id=ready.get("ToolId"),
        runtime_id=ready.get("RuntimeId"),
    )
