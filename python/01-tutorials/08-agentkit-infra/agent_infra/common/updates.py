"""按共享 YAML 校验并更新已登记资源；不可变字段不自动删除重建。"""

import uuid

from .state import redact, update_resource, wait_until
from .workflow import _prepare_endpoint, _wait_environment_resource


def _recorded(state, key, command):
    """取得当前资源 ID；更新命令不隐式创建缺失资源。"""
    record = state["resources"].get(key) or {}
    if not record.get("id"):
        raise RuntimeError(f"请先执行 {command}")
    return record


def _runtime_changes_applied(item, changes):
    """确认更新字段已回读生效，避免异步发布开始前的旧 Ready 被误判成功。"""
    envs = item.get("Envs") or {}
    if isinstance(envs, list):
        envs = {entry["Key"]: entry.get("Value") for entry in envs}
    return all(
        (
            all(
                entry["Key"] not in envs
                if entry["Value"] is None
                else envs.get(entry["Key"]) == entry["Value"]
                for entry in value
            )
            if key == "Envs"
            else item.get(key) == value
        )
        for key, value in changes.items()
    )


def _ready_runtime(client, runtime_id, changes=None):
    """等待更新发布完成，并保留失败状态的具体诊断。"""
    return wait_until(
        lambda: client.call("GetRuntime", {"RuntimeId": runtime_id}),
        lambda item: (
            item.get("Status") == "Ready"
            and _runtime_changes_applied(item, changes or {})
        ),
        lambda item: (
            str(item.get("StatusMessage") or item.get("Status"))
            if item.get("Status")
            in {"Error", "Aborted", "Failed", "Deleting", "Deleted"}
            else None
        ),
        description="Runtime 更新 Ready",
        json_output=False,
        report_result=False,
    )


def update_route(client, state, config):
    """回查 Endpoint 选择；有下游绑定时禁止切换共享入口。

    route 声明的是 Endpoint 选择器，不包含 APIG 路由规则。
    同一入口只回查；尚无下游资源时可选择其他已就绪入口。
    """
    record = _recorded(state, "endpoint", "create-route")
    endpoint = client.call("GetEndpoint", {"EndpointId": record["id"]})
    selected = config.route.endpoint_id or record["id"]
    if selected != record["id"]:
        if any(
            state["resources"].get(key, {}).get("id")
            for key in ("environment", "runtime", "harness")
        ):
            raise RuntimeError(
                "route.endpoint_id 已改变，但已有下游资源绑定原入口；请清理并重建本轮资源"
            )
        _prepare_endpoint(client, state, endpoint_id=selected, json_output=False)
        return
    gateway = config.route.apig_gateway_id
    if gateway and endpoint.get("ApigGatewayId") != gateway:
        raise RuntimeError(
            "route.apig_gateway_id 与现有 Endpoint 不一致；不能原地迁移网关，请选择正确入口或重建"
        )
    if endpoint.get("Status") != "ready":
        raise RuntimeError(f"Endpoint 未就绪：{endpoint.get('Status')}")
    update_resource(
        state, "endpoint", {"base_url": endpoint["BaseUrl"], "status": "ready"}
    )
    print("Route 选择一致，保持不变")


def update_session_store(client, state, config):
    """回查 SessionStore；项目和 VPC 为创建属性，变化时明确要求重建。"""
    record = _recorded(state, "session_store", "create-session-store")
    current = client.call("GetSessionStore", {"SessionStoreId": record["id"]})
    network = current.get("VpcConfig") or {}
    desired = config.session_store
    differences = []
    if (current.get("VpcId") or network.get("VpcId") or "") != desired.vpc_id:
        differences.append("session_store.network.vpc_id")
    subnets = network.get("SubnetIds")
    if subnets is None:
        subnets = record.get("parameters", {}).get("SubnetIds")
    if subnets is None and desired.subnet_ids and not differences:
        raise RuntimeError(
            "GetSessionStore 不返回子网，本地创建记录也缺少 SubnetIds，无法确认子网配置一致；请核验该 SessionStore 的创建配置"
        )
    if sorted(subnets or []) != sorted(desired.subnet_ids):
        differences.append("session_store.network.subnet_ids")
    if current.get("ProjectName", desired.project_name) != desired.project_name:
        differences.append("session_store.project_name")
    if differences:
        raise RuntimeError(
            "SessionStore 创建属性已改变："
            + "、".join(differences)
            + "；当前接口不支持原地修改，请创建新的 SessionStore 并重建绑定它的 Runtime"
        )
    if current.get("Status") != "Ready":
        raise RuntimeError(
            f"SessionStore 未就绪：{current.get('Status')}；{current.get('StatusMessage') or ''}"
        )
    update_resource(state, "session_store", {"status": "Ready"})
    print("SessionStore 配置一致，保持不变")


def _runtime_network_matches(current, desired):
    """比较实际公网、私网入口及 VPC，安全组列表按集合比较。"""
    networks = current.get("NetworkConfigurations") or []
    types = {item.get("NetworkType") for item in networks}
    public = "public" in types or bool(current.get("Endpoint"))
    private = "private" in types
    if (
        public != desired["EnablePublicNetwork"]
        or private != desired["EnablePrivateNetwork"]
    ):
        return False
    if not private:
        return True
    expected = desired["VpcConfiguration"]
    actual = (
        next(item for item in networks if item.get("NetworkType") == "private").get(
            "VpcConfiguration"
        )
        or {}
    )
    return (
        actual.get("VpcId") == expected["VpcId"]
        and sorted(actual.get("SubnetIds") or []) == sorted(expected["SubnetIds"])
        and (
            not expected["SecurityGroupIds"]
            or sorted(actual.get("SecurityGroupIds") or [])
            == sorted(expected["SecurityGroupIds"])
        )
    )


def update_runtime_template(client, state, config):
    """使用真实 Runtime ID 调用 UpdateRuntime，更新镜像、规格和声明环境变量。

    网络、执行角色、SessionStore 和 Runtime 启动声明不能原地修改。
    更新前回查真实配置，仅提交差异；ReleaseEnable 保证新版本发布。
    """
    record = _recorded(state, "runtime", "create-runtime-template")
    current = client.call("GetRuntime", {"RuntimeId": record["id"]})
    desired = config.runtime_template
    immutable = []
    if not _runtime_network_matches(current, desired.network_configuration):
        immutable.append("runtime_template.network")
    if current.get("RoleName") != desired.role_name:
        immutable.append("runtime_template.role_name")
    store = state["resources"].get("session_store", {}).get("id")
    if store and current.get("SessionStoreId") != store:
        immutable.append("SessionStoreId")
    if desired.runtime != (record.get("parameters", {}).get("Runtime") or {}):
        immutable.append("runtime_template.runtime")
    if immutable:
        raise RuntimeError(
            "Runtime 不支持原地修改：" + "、".join(immutable) + "；请清理并按新配置重建"
        )
    changes = {}
    mapping = {
        "CpuMilli": "CpuMilli",
        "MemoryMiB": "MemoryMb",
        "MinReplicas": "MinInstance",
        "MaxReplicas": "MaxInstance",
    }
    for source, target in mapping.items():
        if current.get(target) != desired.resources[source]:
            changes[target] = desired.resources[source]
    if (
        desired.image_url is not None
        and current.get("ArtifactUrl") != desired.image_url
    ):
        changes["ArtifactUrl"] = desired.image_url
    envs = current.get("Envs") or {}
    if isinstance(envs, list):
        envs = {item["Key"]: item.get("Value") for item in envs}
    previous = record.get("declared_env_names", [])
    env_changes = [
        {"Key": key, "Value": value}
        for key, value in desired.envs.items()
        if envs.get(key) != value
    ]
    env_changes.extend(
        {"Key": key, "Value": None}
        for key in previous
        if key not in desired.envs and key in envs
    )
    if env_changes:
        changes["Envs"] = env_changes
    if changes:
        client.call(
            "UpdateRuntime",
            {"RuntimeId": record["id"], "ReleaseEnable": True, **changes},
        )
        ready = _ready_runtime(client, record["id"], changes)
        for key, value in changes.items():
            if key not in {"Envs"} and ready.get(key) != value:
                raise RuntimeError(f"Runtime 更新回读不一致：{key}；请检查已发布版本")
        ready_envs = ready.get("Envs") or {}
        if isinstance(ready_envs, list):
            ready_envs = {item["Key"]: item.get("Value") for item in ready_envs}
        if any(
            (
                entry["Key"] in ready_envs
                if entry["Value"] is None
                else ready_envs.get(entry["Key"]) != entry["Value"]
            )
            for entry in env_changes
        ):
            raise RuntimeError("Runtime 更新回读不一致：Envs")
    elif current.get("Status") != "Ready":
        _ready_runtime(client, record["id"])
    update_resource(
        state,
        "runtime",
        {
            "status": "Ready",
            "declared_env_names": sorted(desired.envs),
            "parameters": {
                **record.get("parameters", {}),
                **desired.resources,
                "ImageUrl": desired.image_url,
                "Runtime": desired.runtime,
                "Envs": {
                    key: "<redacted>"
                    for key in (set(envs) - (set(previous) - set(desired.envs)))
                    | set(desired.envs)
                },
            },
        },
    )
    print("Runtime 已更新并发布" if changes else "Runtime 配置一致，保持不变")


def update_environment(client, state, config):
    """更新环境元数据和 Cloud Sandbox 规格；网络变化在写入前拒绝。

    Cloud 配置必须通过 UpdateEnvironmentResource 更新；使用回读 Revision
    防止覆盖并发修改，等待 DesiredGeneration 与 ObservedGeneration 一致。
    """
    record = _recorded(state, "environment", "create-environment")
    current = client.call("GetEnvironment", {"EnvironmentId": record["id"]})
    env = config.environment
    existing = current.get("Config") or {}
    if existing.get("Type") != env.type:
        raise RuntimeError("Environment Type 不支持原地修改，请重建")
    if env.type == "Cloud":
        resource = _recorded(state, "environment_resource", "create-environment")
        actual = client.call("GetEnvironmentResource", {"ResourceId": resource["id"]})
        spec = actual.get("Config") or existing
        networking = (spec.get("AgentKit") or {}).get("Networking") or {}
        if networking != env.networking:
            raise RuntimeError(
                "environment.network 已改变；当前公开接口不支持原地更新 Cloud 网络，请重建 Environment"
            )
        sandbox = {}
        mask = []
        if spec.get("Resources") != env.resources:
            sandbox["Resources"] = env.resources
            mask.append("Sandbox.Resources")
        if (spec.get("EnvVars") or {}) != env.env_vars:
            sandbox["EnvVars"] = env.env_vars
            mask.append("Sandbox.EnvVars")
        if mask:
            client.call(
                "UpdateEnvironmentResource",
                {
                    "ResourceId": resource["id"],
                    "ExpectedRevision": actual["Revision"],
                    "ClientToken": uuid.uuid4().hex,
                    "UpdateMask": mask,
                    "Sandbox": sandbox,
                },
            )
            ready = _wait_environment_resource(
                client, state, record["id"], json_output=False
            )
            for name, expected in sandbox.items():
                if (ready.get("Config") or {}).get(name, {}) != expected:
                    raise RuntimeError(f"Environment 更新回读不一致：{name}")
        changes = bool(mask)
    else:
        changes = (existing.get("EnvVars") or {}) != env.env_vars
        if changes:
            client.call(
                "UpdateEnvironment",
                {
                    "EnvironmentId": record["id"],
                    "Config": {"EnvVars": env.env_vars},
                    "ClientToken": uuid.uuid4().hex,
                },
            )
    metadata = current.get("Metadata") or {}
    previous = record.get("declared_metadata_names", [])
    patch = {
        key: value for key, value in env.metadata.items() if metadata.get(key) != value
    }
    patch.update(
        {key: None for key in previous if key not in env.metadata and key in metadata}
    )
    if patch:
        client.call(
            "UpdateEnvironment",
            {
                "EnvironmentId": record["id"],
                "Metadata": patch,
                "ClientToken": uuid.uuid4().hex,
            },
        )
        latest = client.call("GetEnvironment", {"EnvironmentId": record["id"]})
        saved = latest.get("Metadata") or {}
        if any(
            (key in saved if value is None else saved.get(key) != value)
            for key, value in patch.items()
        ):
            raise RuntimeError("Environment 元数据更新回读不一致")
    update_resource(
        state,
        "environment",
        {
            "declared_metadata_names": sorted(env.metadata),
            "parameters": redact(
                {
                    "Type": env.type,
                    "Resources": env.resources,
                    "EnvVars": env.env_vars,
                    "AgentKit": {"Networking": env.networking},
                }
            ),
        },
    )
    print(
        "Environment 已更新" if changes or patch else "Environment 配置一致，保持不变"
    )
