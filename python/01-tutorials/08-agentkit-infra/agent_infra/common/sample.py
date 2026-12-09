"""三个模式共用的命令入口、配置隔离和控制面步骤。"""

import argparse
import json
import os
import uuid
from dataclasses import replace
from pathlib import Path
from tempfile import NamedTemporaryFile

from .clients import HarnessInfraError, TopClient
from .config import validated_config
from .configuration import configure_integrations
from .deletions import DELETE_COMMANDS, delete_resource
from .dispatcher import deploy
from .state import load_state, new_state, run, save_state, state_path
from .stream import HarnessApp, run_queue_sse
from .updates import (
    update_environment,
    update_route,
    update_runtime_template,
    update_session_store,
)
from .workflow import (
    _create_session_store,
    _not_found,
    _prepare_endpoint,
    cleanup_resources,
    create_environment,
    create_environment_api_key,
    create_harness,
    create_queue_session,
    create_runtime_template,
    update_agent,
)

ROOT = Path(__file__).resolve().parents[1]


def configure_paths(mode):
    """三个模式读取 agent_infra 根配置，分别保存运行状态与 Dispatcher 记录。"""
    folder = ROOT / ".local" / mode
    path = ROOT / "config.yaml"
    os.environ.update(
        HARNESS_INFRA_CONFIG=str(path),
        HARNESS_INFRA_STATE=str(folder / "resources.json"),
        HARNESS_INFRA_BACKEND_STATE=str(folder / "dispatcher.json"),
    )
    return path


def key_path():
    """返回当前模式的私有凭据文件；它不是用户配置。"""
    return state_path().with_name("environment-key.json")


def save_environment_key(key_id, key):
    """以 0600 原子写入本轮签发的密钥，不修改共享 YAML。"""
    path = key_path()
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, delete=False
    ) as file:
        temporary = Path(file.name)
        try:
            json.dump({"id": key_id, "value": key}, file)
            file.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def restore_run_config(config, client, state):
    """按控制面项目校验本轮状态，恢复 Direct 绑定并只加载 ID 匹配的环境密钥。"""
    workspace = state.get("workspace_id")
    if (
        workspace
        and config.control.workspace_id
        and workspace != config.control.workspace_id
    ):
        raise RuntimeError("本轮状态与共享配置中的 Direct Workspace 绑定不一致")
    if workspace and not config.control.workspace_id:
        client.config = replace(client.config, workspace_id=workspace)
        config = replace(config, control=client.config)
    if state.get("control_scope") != client.scope:
        # 旧版以 Workspace 记录 scope；只在地址、地域、服务、版本和绑定精确
        # 匹配且未切换到显式项目时迁移，其他范围差异仍拒绝续跑。
        legacy_scope = f"{client.scope}/workspace/{workspace}" if workspace else ""
        if (
            not client.config.project_name
            and workspace == config.control.workspace_id
            and state.get("control_scope") == legacy_scope
        ):
            state["control_scope"] = client.scope
            save_state(state)
        else:
            raise RuntimeError("本轮状态与共享配置中的控制面地址或项目不一致")
    key_id = state["resources"].get("api_key", {}).get("id")
    key = ""
    if key_id and key_path().is_file():
        private = json.loads(key_path().read_text(encoding="utf-8"))
        if isinstance(private, dict) and private.get("id") == key_id:
            value = private.get("value")
            if isinstance(value, str):
                key = value
    return replace(
        config,
        environment=replace(
            config.environment,
            env_api_key_id=key_id if key else "",
            env_api_key_value=key,
        ),
    )


def initialize_sample(client, config, mode):
    """初始化本轮资源状态；后续命令复用同一组 ID 和幂等 token。"""
    state = new_state(
        client,
        prefix=mode,
        model_id=config.model_id,
        model_base_url=config.model_base_url,
        role_name=config.runtime_role_name,
        agent_loop="adk" if mode == "direct" else config.harness.agent_loop,
        environment_type=config.environment.type,
    )
    state["sample_mode"] = mode
    save_state(state)
    return state


def resource_steps(environment_type, direct):
    """列出各模式支持的控制面步骤及 dry-run 计划。"""
    steps = {
        "create-route": "ListEndpoints → 按需 CreateRoute",
        "create-environment": f"CreateEnvironment（{environment_type}）→ 等待 Active",
        "create-session-store": "CreateSessionStore（SERVERLESS_PG）→ 等待 Ready",
        "create-runtime-template": "准备 IAM 执行角色 → CreateRuntimeTemplate → GetRuntime Ready",
    }
    if environment_type == "Cloud":
        if direct:
            steps["create-environment"] = (
                "检查 Endpoint ready → " + steps["create-environment"]
            )
        steps["create-environment"] += " → 等待 Sandbox Ready"
    steps["create-harness"] = (
        "检查 Runtime Ready / Environment Active → "
        + (
            "CreateAgent（RuntimeId / EnvironmentId / Payload）"
            if direct
            else "CreateAgent（RuntimeId / EnvironmentId / Model / Tools / Skills / McpServers）"
        )
        + "→ 核验绑定 → 保存 AgentID / AgentVersion"
    )
    if not direct:
        steps.update(
            {
                "create-api-key": "CreateAPIKey → 保存 Environment Key",
            }
        )
    return steps


def require_resource(resources, key, status, step):
    """下游步骤只使用本轮已登记且就绪的资源。"""
    resource = resources.get(key, {})
    if resource.get("status") != status or not resource.get("id"):
        raise RuntimeError(f"请先执行 {step}")
    return resource


def create_resource_step(client, config, state, command, *, direct):
    """所有模式先准备 Runtime 和环境，再创建绑定两者的 Agent。"""
    resources = state["resources"]
    if command == "create-route":
        _prepare_endpoint(
            client,
            state,
            endpoint_id=config.route.endpoint_id,
            apig_gateway_id=config.route.apig_gateway_id,
            json_output=False,
        )
    elif command == "create-environment":
        if direct:
            require_resource(resources, "endpoint", "ready", "create-route")
        create_environment(client, state, config, write_workspace=False)
        if direct and not resources["environment_resource"].get("tool_id"):
            raise RuntimeError("Cloud Sandbox Ready，但尚未返回 ToolId")
    elif command == "create-session-store":
        _create_session_store(client, state, config, json_output=False)
    elif command == "create-harness":
        environment = require_resource(
            resources, "environment", "Active", "create-environment"
        )
        runtime = require_resource(
            resources, "runtime", "Ready", "create-runtime-template"
        )
        create_harness(
            client,
            state,
            config,
            runtime_id=runtime["id"],
            environment_id=environment["id"],
        )
        if direct:
            state["status"] = "control_plane_ready"
            save_state(state)
    elif command == "create-runtime-template":
        tool_id = ""
        if direct:
            sandbox = require_resource(
                resources, "environment_resource", "Ready", "create-environment"
            )
            tool_id = sandbox.get("tool_id")
            if not tool_id:
                raise RuntimeError("请先执行 create-environment，取得 Sandbox ToolId")
        store = require_resource(
            resources, "session_store", "Ready", "create-session-store"
        )
        create_runtime_template(client, state, config, store["id"], tool_id=tool_id)
    elif command == "create-api-key":
        require_resource(resources, "endpoint", "ready", "create-route")
        environment = require_resource(
            resources, "environment", "Active", "create-environment"
        )
        if config.environment.type == "Cloud":
            require_resource(
                resources, "environment_resource", "Ready", "create-environment"
            )
        require_resource(resources, "harness", "Active", "create-harness")
        require_resource(resources, "runtime", "Ready", "create-runtime-template")
        create_environment_api_key(
            client, state, config, environment["id"], save_key=save_environment_key
        )
        if state["status"] != "resources_ready":
            state["status"] = "control_plane_ready"
            save_state(state)


def direct_session(client, state, command, prompt, *, config=None):
    """保存会话身份，并使用会话绑定的 Agent 版本执行对话。

    输入：本轮状态与已适配配置；清理及旧调用方可省略配置。
    行为：模型、Skill 和 MCP 使用会话绑定的 Agent Payload 快照。
    """
    runtime_id = state["resources"].get("runtime", {}).get("id")
    session = state.get("direct_session")
    if command == "cleanup" and (not session or session.get("deleted")):
        return
    if not runtime_id:
        raise RuntimeError("没有 RuntimeId，请先执行 create-runtime-template")
    binding = {}
    if command == "create-session":
        harness = require_resource(
            state["resources"], "harness", "Active", "create-harness"
        )
        environment = require_resource(
            state["resources"], "environment", "Active", "create-environment"
        )
        binding = {
            "agentId": harness["id"],
            "environmentId": environment["id"],
        }
        version = harness.get("version")
        if isinstance(version, int) and not isinstance(version, bool) and version > 0:
            binding["agentVersion"] = version
    try:
        runtime = client.call("GetRuntime", {"RuntimeId": runtime_id})
    except HarnessInfraError as exc:
        if command != "cleanup" or not _not_found(exc):
            raise
        # Runtime 已被外部删除，无法调用其中的会话 API；下一步删除其 SessionStore。
        print("Runtime 已不存在，将继续回收 SessionStore。")
        return
    app = HarnessApp(runtime)
    if command == "create-session":
        if not session or session.get("deleted"):
            session = {
                "id": str(uuid.uuid4()),
                "user_id": "agent-infra-sample",
                "app_name": "harness_agent",
            }
            state["direct_session"] = session
            save_state(state)
        session["ready"] = False
        save_state(state)
        with app.call("GET", "/list-apps") as response:
            apps = response.json()
        if not isinstance(apps, list) or session["app_name"] not in apps:
            raise RuntimeError("Runtime 未发布 harness_agent；检查部署镜像")
        path = app.session_path(session)
        with app.call("POST", path, json=binding, allowed=(400, 409)) as response:
            duplicate = response.status_code in {400, 409}
            created = None if duplicate else response.json()
        if duplicate:
            with app.call("GET", path) as response:
                created = response.json()
        saved = (created.get("state") or {}) if isinstance(created, dict) else {}
        if not isinstance(saved, dict) or any(
            saved.get(name) != value for name, value in binding.items()
        ):
            raise RuntimeError(
                "会话未绑定本轮 Agent / Environment 或 Agent 版本；请检查 Runtime 镜像，"
                "旧会话需 cleanup 后重建"
            )
        session["ready"] = True
        save_state(state)
        print(f"Harness App SessionId: {session['id']}")
    elif command == "cleanup":
        with app.call("DELETE", app.session_path(session), allowed=(404,)):
            pass
        session["deleted"] = True
        save_state(state)
    else:
        if not session or not session.get("ready") or session.get("deleted"):
            raise RuntimeError("请先执行 create-session")
        if config is None:
            app.run_sse(session, prompt)
        else:
            app.run_sse(
                session,
                prompt,
                secrets=(
                    config.harness.model_api_key,
                    config.runtime_template.envs.get("MODEL_API_KEY", ""),
                ),
            )


def direct_mcp_test(client, state, config, prompt):
    """在临时绑定会话中测试 Agent Payload 的 MCP，结束后回收会话。

    输入：本轮 Runtime、Agent 版本和 Environment 引用。
    行为：会话绑定 Agent，run_sse 只发送用户消息。
    边界：不修改 Agent、Runtime 或正式会话状态。
    """
    agent = require_resource(state["resources"], "harness", "Active", "create-agent")
    environment = require_resource(
        state["resources"], "environment", "Active", "create-environment"
    )
    version = agent.get("version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise RuntimeError("test-mcp 需要有效 AgentVersion，请先创建或更新 Agent")
    selected = client.call(
        "GetAgent", {"AgentID": agent["id"], "AgentVersion": version}
    )
    if not (selected.get("Payload") or {}).get("mcpServers"):
        raise RuntimeError("test-mcp 需要绑定 Agent Payload 中配置至少一个 MCP")
    binding = {
        "agentId": agent["id"],
        "agentVersion": version,
        "environmentId": environment["id"],
    }
    runtime = require_resource(
        state["resources"], "runtime", "Ready", "create-runtime-template"
    )
    app = HarnessApp(client.call("GetRuntime", {"RuntimeId": runtime["id"]}))
    session = {
        "id": str(uuid.uuid4()),
        "user_id": "agent-infra-mcp-test",
        "app_name": "harness_agent",
    }
    calls, results = set(), set()

    def observe(event):
        """记录真实 MCP 调用与成功结果，不把模型文本视为验收证据。"""
        for part in (event.get("content") or {}).get("parts") or []:
            call = part.get("functionCall") or {}
            returned = part.get("functionResponse") or {}
            name = call.get("name", "")
            if name.startswith("mcp_"):
                calls.add(name)
            name = returned.get("name", "")
            response = returned.get("response") or {}
            if (
                name.startswith("mcp_")
                and isinstance(response, dict)
                and not response.get("isError")
                and not response.get("is_error")
                and not response.get("error")
            ):
                results.add(name)

    print("test-mcp：使用临时绑定会话，验证 Agent Payload 的 MCP 调用。")
    try:
        with app.call("POST", app.session_path(session), json=binding):
            pass
        with app.call("GET", app.session_path(session)) as response:
            saved = response.json().get("state") or {}
        if any(saved.get(name) != value for name, value in binding.items()):
            raise RuntimeError("test-mcp 会话未绑定指定 Agent 版本和 Environment")
        app.run_sse(session, prompt, on_event=observe)
        if not calls.intersection(results):
            raise RuntimeError("test-mcp 未观察到 MCP 的真实调用及成功工具结果")
        print("test-mcp 通过：" + ", ".join(sorted(calls.intersection(results))))
    finally:
        with app.call("DELETE", app.session_path(session), allowed=(404,)):
            pass


def dispatcher(config, state):
    """通过 OMA Tool/Runtime 部署 Dispatcher，使用本轮环境连接参数。"""
    deploy(
        config,
        {
            "base_url": state["resources"]["endpoint"]["base_url"],
            "environment_id": state["resources"]["environment"]["id"],
            "environment_key": config.environment.env_api_key_value,
        },
        resource_state=state,
    )


def execute(mode):
    """按资源、会话、流式对话、清理四阶段执行；dry-run 无副作用。"""
    direct = mode == "direct"
    selfhost = mode == "queue-selfhost"
    environment_type = "SelfHosted" if selfhost else "Cloud"
    steps = resource_steps(environment_type, direct)
    plans = {
        **steps,
        "update-agent": "读取 YAML agent → GetAgent 核验版本 → UpdateAgent → 保存新 AgentVersion",
        "create-session": (
            "Runtime GET /list-apps → POST /apps/{app}/users/{user}/sessions/{id}"
            "（绑定 agentId / environmentId / agentVersion）"
            if direct
            else "APIG POST /v1/sessions"
        ),
        "run-sse": (
            "Runtime POST /run_sse"
            if direct
            else "APIG POST /v1/sessions/{id}/events → GET /v1/sessions/{id}/events/stream"
        ),
        "cleanup": (
            "删除 Harness App Session → DeleteRuntime → DeleteSessionStore → "
            "DeleteEnvironmentResource → DeleteEnvironment → ArchiveAgent；保留 Route / IAM 角色"
            if direct
            else "删除 APIG Session → DeleteAPIKey → DeleteRuntime → DeleteSessionStore → "
            + ("回收 Cloud Sandbox → " if not selfhost else "")
            + "DeleteEnvironment → ArchiveAgent；保留 Route / IAM 角色"
        ),
    }
    if selfhost:
        plans["cleanup"] = (
            "删除 APIG Session → 删除 OMA Dispatcher Runtime / Tool → "
            "回收旧 EnvironmentResource → "
            "DeleteAPIKey → DeleteRuntime → DeleteSessionStore → DeleteEnvironment → ArchiveAgent；保留 Route / IAM 角色"
        )
        plans["dispatcher"] = (
            "CreateTool → CreateRuntime（OMA 轮询 / x-api-key 鉴权）→ 等待 Ready"
        )
    if direct:
        plans.update(
            {
                "update-route": "回读 Endpoint → 比较 route 选择 → 一致时保持不变",
                "update-environment": "回读环境和资源 → 比较配置 → 更新支持字段并等待 Ready；网络变化须重建",
                "update-session-store": "回读 SessionStore → 比较项目 / VPC / 子网；变化须重建",
                "update-runtime-template": "回读 Runtime → 比较镜像 / 规格 / 环境变量 → UpdateRuntime 发布；网络变化须重建",
                "delete-agent": "检查本轮会话已删除 → ArchiveAgent → 保存归档状态",
                "delete-runtime-template": "检查会话和 Agent 已回收 → DeleteRuntime → 等待不存在",
                "delete-session-store": "检查 Runtime 已回收 → DeleteSessionStore → 等待不存在",
                "delete-environment": "检查 Agent / Runtime 已回收 → 删除 Cloud Sandbox → DeleteEnvironment → 等待不存在",
            }
        )
        plans["delete-session"] = (
            "只删除本轮 Direct 会话，保留 Agent、Runtime 和 Environment"
        )
        plans["test-mcp"] = (
            "创建绑定 Agent 版本的临时会话 → POST /run_sse → 删除测试会话；"
            "验证 Agent Payload 中的 MCP"
        )
    plans["create-agent"] = plans["create-harness"]
    cli = argparse.ArgumentParser(description=f"AgentKit Infra / {mode}")
    cli.add_argument("command", choices=plans)
    cli.add_argument(
        "--dry-run", action="store_true", help="预览，不读取配置、不访问网络"
    )
    cli.add_argument("--prompt")
    args = cli.parse_args()
    if args.prompt is None:
        args.prompt = (
            "请实际调用已配置 MCP 的一个只读工具，返回真实工具结果；"
            "若需要 challenge 参数，使用 LOCAL_MCP_CHECK。"
            if args.command == "test-mcp"
            else "请只回复 AGENT_INFRA_OK"
        )
    # 新教程使用 create-agent，旧命令复用同一执行分支和持久化状态。
    if args.command == "create-agent":
        args.command = "create-harness"
    path = configure_paths(mode)
    if args.dry_run:
        print(f"{mode}: {plans[args.command]}\n配置：{path}")
        return
    if not path.is_file():
        raise RuntimeError(f"缺少 {path}，请从 {ROOT / 'config.yaml.example'} 复制")
    config = validated_config(
        environment_type=environment_type,
        require_model_key_name=not direct
        and args.command in {"create-harness", "create-session"},
    )
    deleting = args.command in DELETE_COMMANDS or args.command == "delete-session"
    if args.command != "cleanup" and not deleting:
        config = configure_integrations(
            config,
            mode,
            require_model_key=args.command in {"create-harness", "create-session"},
        )
    if args.command in {"run-sse", "test-mcp"} and not args.prompt.strip():
        raise RuntimeError("--prompt 不能为空")
    client = TopClient(config.control)
    state = load_state() if state_path().exists() else None
    if state and state.get("sample_mode") != mode:
        raise RuntimeError("当前状态不属于本模式")
    if state and not state.get("cleaned"):
        config = restore_run_config(config, client, state)
    if not state or state.get("cleaned"):
        if args.command == "cleanup" or deleting:
            key_path().unlink(missing_ok=True)
            print("没有待清理的本轮资源。")
            return
        if args.command not in {
            "create-route",
            "create-environment",
            "create-session-store",
        }:
            raise RuntimeError("请先执行 create-environment 创建本轮资源")
        key_path().unlink(missing_ok=True)
        state = initialize_sample(client, config, mode)
    if args.command == "cleanup":
        state["cleanup_started"] = True
        save_state(state)
        if direct:
            direct_session(client, state, "cleanup", "")
        cleanup_resources(
            client, state, environment_api_key=config.environment.env_api_key_value
        )
        if selfhost and state.get("selfhost_backend"):
            Path(state["selfhost_backend"]["state_path"]).unlink(missing_ok=True)
        key_path().unlink(missing_ok=True)
        return
    if state.get("cleanup_started"):
        raise RuntimeError("本轮已开始清理，请先执行 cleanup 完成回收")
    if args.command in DELETE_COMMANDS:
        delete_resource(client, state, args.command)
        return
    updates = {
        "update-route": update_route,
        "update-environment": update_environment,
        "update-session-store": update_session_store,
        "update-runtime-template": update_runtime_template,
    }
    if args.command in updates:
        updates[args.command](client, state, config)
        return
    if args.command == "update-agent":
        update_agent(client, state, config)
        return
    if args.command == "delete-session":
        direct_session(client, state, "cleanup", "")
        return
    if args.command in steps:
        create_resource_step(client, config, state, args.command, direct=direct)
        return
    if state.get("status") not in {"control_plane_ready", "resources_ready"}:
        step = "create-agent" if direct else "create-api-key"
        raise RuntimeError(f"控制面资源未就绪，请先检查 {step} 的结果")
    if direct:
        if args.command == "test-mcp":
            direct_mcp_test(client, state, config, args.prompt)
            return
        direct_session(client, state, args.command, args.prompt, config=config)
        return
    api_key = state["resources"].get("api_key", {})
    if (
        not api_key.get("id")
        or api_key["id"] != config.environment.env_api_key_id
        or not config.environment.env_api_key_value
    ):
        raise RuntimeError("本轮 Environment API Key 不可用，请检查本地配置")
    if args.command == "dispatcher":
        dispatcher(config, state)
        return
    session = state["resources"].get("session", {})
    key = config.environment.env_api_key_value
    if args.command == "create-session":
        session_id = session.get("id") or create_queue_session(
            state, config, key, write_session=False
        )
        print(f"AgentKit SessionId: {session_id}")
    elif not session.get("id"):
        raise RuntimeError("请先执行 create-session")
    else:
        run_queue_sse(
            state["resources"]["endpoint"]["base_url"], key, session["id"], args.prompt
        )


def main(mode):
    """将共享错误处理应用到各目录的独立脚本。"""
    run(lambda: execute(mode))
