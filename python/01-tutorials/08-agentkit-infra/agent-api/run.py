"""独立完成 Agent 创建、会话创建和 SSE 调用，不依赖上级教程。"""

import argparse
import hashlib
import json
import os
import sys
import uuid
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import requests
from configuration import (
    agent_payload,
    load_config,
    mapping,
    required_text,
    resolve,
    resource_ids,
)
from control import ControlClient
from runtime import RuntimeClient, create_session, run_sse


def read_state(path):
    """读取本地资源定位状态。

    输入：状态文件路径；输出：对象，尚无文件时为空对象。
    边界：不从父目录读取状态，不忽略损坏的状态文件。
    """
    if not path.exists():
        return {}
    try:
        return mapping(json.loads(path.read_text(encoding="utf-8")), "state")
    except (OSError, ValueError, TypeError):
        raise ValueError("状态文件无效，请检查 --state 指向的文件") from None


def save_state(path, value):
    """原子保存资源标识与幂等请求摘要。

    输入：仅含 ID、版本、地域、ClientToken 和 SHA256 的对象。
    输出：本地状态文件；不保存配置、API Key、AK/SK 或 STS Token。
    """
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as output:
        os.chmod(temporary, 0o600)
        json.dump(value, output, ensure_ascii=False, indent=2)
        output.write("\n")
    temporary.replace(path)


def check_scope(state, runtime_id, environment_id, region):
    """防止误用其他资源组的状态。

    输入：本地状态和当前资源；输出：校验成功，否则停止。
    """
    scope = {
        "runtime_id": runtime_id,
        "environment_id": environment_id,
        "region": region,
    }
    if state and any(state.get(key) != value for key, value in scope.items()):
        raise ValueError(
            "状态文件与当前地域/Runtime/Environment 不一致，请使用新的 --state"
        )
    return scope


def check_agent(agent, runtime_id, environment_id):
    """核验控制面 Agent 绑定。

    输入：CreateAgent/GetAgent 结果；输出：AgentID 和正整数版本。
    """
    agent_id = required_text(agent.get("AgentID"), "Result.AgentID")
    version = agent.get("AgentVersion")
    if type(version) is not int or version < 1 or agent.get("Status") != "Active":
        raise ValueError("Agent 非 Active 或返回版本无效")
    if (
        agent.get("RuntimeId") != runtime_id
        or agent.get("EnvironmentId") != environment_id
    ):
        raise ValueError("Agent 的 Runtime/Environment 绑定不一致")
    return agent_id, version


def create_agent(control, raw, state_path):
    """以稳定 ClientToken 创建 Agent，重复运行复用同一资源。

    输入：完整配置和本地状态；输出：AgentID、AgentVersion。
    边界：先检查资源；请求前保存幂等令牌；失败不自动更换令牌。
    """
    payload = agent_payload(raw)
    runtime_id, environment_id = resource_ids(raw)
    state = read_state(state_path)
    scope = check_scope(state, runtime_id, environment_id, control.region)
    digest = hashlib.sha256(
        json.dumps(
            payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()
    if state.get("request_sha256") and state["request_sha256"] != digest:
        raise ValueError(
            "Agent 配置已变化；请更新已有 Agent 或用新的 --state 创建另一 Agent"
        )
    if state.get("agent_id"):
        agent = control.call(
            "GetAgent",
            {
                "AgentID": state["agent_id"],
                "AgentVersion": state["agent_version"],
            },
        )
        return check_agent(agent, runtime_id, environment_id)
    # 控制面资源与 Runtime 连接配置在写入前核验。
    runtime = control.call("GetRuntime", {"RuntimeId": runtime_id})
    RuntimeClient(runtime)
    environment = control.call("GetEnvironment", {"EnvironmentId": environment_id})
    if (
        environment.get("Status") != "Active"
        or mapping(environment.get("Config"), "Environment.Config").get("Type")
        != "Cloud"
        or not environment.get("ToolId")
    ):
        raise ValueError("Direct 会话需要 Active 的 Cloud Environment，且已绑定 ToolId")
    token = payload.get("ClientToken") or state.get("client_token") or uuid.uuid4().hex
    required_text(token, "ClientToken")
    payload["ClientToken"] = token
    state = {**scope, "client_token": token, "request_sha256": digest}
    save_state(state_path, state)
    agent = control.call("CreateAgent", payload)
    agent_id, version = check_agent(agent, runtime_id, environment_id)
    state.update(agent_id=agent_id, agent_version=version)
    save_state(state_path, state)
    return agent_id, version


def sensitive_values(value, sensitive=False):
    """收集配置中的已知凭据，仅用于输出脱敏。

    输入：已解析配置；输出：内存字符串列表。
    边界：Header 值、密钥字段和 URL 查询值均纳入，不保存此列表。
    """
    result = []
    if isinstance(value, dict):
        for key, item in value.items():
            label = key.lower().replace("_", "")
            result.extend(
                sensitive_values(
                    item,
                    sensitive
                    or any(
                        part in label
                        for part in (
                            "apikey",
                            "accesskey",
                            "secretkey",
                            "token",
                            "password",
                            "headers",
                            "authorization",
                        )
                    ),
                )
            )
    elif isinstance(value, list):
        for item in value:
            result.extend(sensitive_values(item, sensitive))
    elif isinstance(value, str):
        if sensitive and value:
            result.append(value)
        if value.startswith(("https://", "http://")):
            result.extend(v for _, v in parse_qsl(urlsplit(value).query) if v)
    return result


def main():
    """执行独立 CLI。

    输入：命令、配置、状态及可选会话/Agent/消息覆盖。
    输出：资源标识或 SSE；发生配置、请求或解析错误时非零退出。
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=(
            "validate",
            "create-agent",
            "get-agent",
            "get-runtime",
            "create-session",
            "run-sse",
            "run",
        ),
    )
    parser.add_argument(
        "--config", type=Path, default=Path(__file__).with_name("config.yaml")
    )
    parser.add_argument(
        "--state", type=Path, help="默认使用配置文件旁的 .agent-state.json"
    )
    parser.add_argument("--agent-id", help="使用既有 Agent，替代本地状态中的 ID")
    parser.add_argument("--session-id", help="覆盖配置中的会话 ID")
    parser.add_argument("--prompt", help="覆盖配置中的用户消息")
    args = parser.parse_args()
    try:
        config_path = args.config.expanduser().resolve()
        raw = load_config(config_path)
        if args.command == "validate":
            agent_payload(raw)
            print("Agent 请求配置校验通过；未发起网络请求。")
            return 0
        control = ControlClient(mapping(raw.get("volcengine", {}), "volcengine"))
        runtime_id, environment_id = resource_ids(raw)
        state_path = (
            args.state.expanduser()
            if args.state
            else config_path.with_name(".agent-state.json")
        )
        if args.command == "get-runtime":
            client = RuntimeClient(
                control.call("GetRuntime", {"RuntimeId": runtime_id})
            )
            print(f"Runtime Endpoint：{client.base}")
            print(f"Runtime 鉴权头：{next(iter(client.headers))}；Key 仅保留在内存。")
            return 0
        if args.command == "create-agent" or (
            args.command == "run" and not args.agent_id
        ):
            agent_id, version = create_agent(control, raw, state_path)
        else:
            state = read_state(state_path) if not args.agent_id else {}
            check_scope(state, runtime_id, environment_id, control.region)
            agent_id = required_text(args.agent_id or state.get("agent_id"), "AgentID")
            params = {"AgentID": agent_id}
            if state.get("agent_version"):
                params["AgentVersion"] = state["agent_version"]
            agent = control.call("GetAgent", params)
            agent_id, version = check_agent(agent, runtime_id, environment_id)
        print(f"AgentID：{agent_id}，AgentVersion：{version}", flush=True)
        if args.command in ("create-agent", "get-agent"):
            return 0
        session = resolve(mapping(raw.get("session"), "session"), "session")
        session["app_name"] = required_text(
            session.get("app_name", "harness_agent"), "session.app_name"
        )
        session["user_id"] = required_text(session.get("user_id"), "session.user_id")
        session["id"] = required_text(
            args.session_id or session.get("id"), "session.id"
        )
        client = RuntimeClient(control.call("GetRuntime", {"RuntimeId": runtime_id}))
        if args.command in ("run", "create-session"):
            create_session(client, session, agent_id, environment_id, version)
        if args.command in ("run", "run-sse"):
            # 发送前只读核对会话，防止在别的 Agent/版本上执行消息。
            from runtime import session_path

            with client.call("GET", session_path(session)) as response:
                saved = mapping(response.json(), "Session").get("state")
            expected = {
                "agentId": agent_id,
                "environmentId": environment_id,
                "agentVersion": version,
            }
            if not isinstance(saved, dict) or any(
                saved.get(k) != v for k, v in expected.items()
            ):
                raise ValueError(
                    "目标会话未绑定当前 Agent/Environment/版本，请先创建新会话"
                )
            prompt = args.prompt if args.prompt is not None else session.get("prompt")
            if not isinstance(prompt, str) or not prompt.strip():
                raise ValueError("prompt 不能为空")
            secrets = [control.ak, control.sk, control.token]
            # 以会话实际绑定的快照脱敏，不要求本地模板的可选引用已设置。
            snapshot = control.call(
                "GetAgent", {"AgentID": agent_id, "AgentVersion": version}
            )
            secrets.extend(sensitive_values(snapshot))
            run_sse(client, session, prompt, secrets)
    except requests.RequestException:
        print("网络请求失败，请核对资源/会话状态后再决定是否重试。", file=sys.stderr)
        return 1
    except (ValueError, TypeError, KeyError, OSError) as error:
        message = (
            "响应 JSON 无效"
            if isinstance(error, json.JSONDecodeError)
            else (
                "配置或响应结构无效"
                if isinstance(error, (KeyError, TypeError, OSError))
                else str(error)
            )
        )
        print(f"错误：{message}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
