"""独立访问 Runtime Harness App，不依赖父目录代码、配置或资源状态。"""

import argparse
import fcntl
import json
import os
import re
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlsplit

import requests
import yaml
from control import get_runtime
from response_log import capture_response

HEADER_PATTERN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
ENV_PATTERN = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
REQUEST_LOG_PATH = (
    Path(__file__).resolve().parents[2] / ".local/direct/run-sse-requests.jsonl"
)


def log_run_sse_request(method, url, body):
    """独立脚本也完整记录每次发送尝试；文件仅当前用户可读写。"""
    request_id = uuid.uuid4().hex
    record = {
        "request_id": request_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "method": method,
        "url": url,
        "body": body,
    }
    append_record(REQUEST_LOG_PATH, record)
    return request_id


def append_record(path, record):
    line = json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(
        path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600
    )
    with os.fdopen(fd, "a", encoding="utf-8") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        os.fchmod(file.fileno(), 0o600)
        file.write(line)
        file.flush()
        os.fsync(file.fileno())


def text(value, label, *, optional=False):
    """解析配置字符串。

    输入：字面值或完整的 ${ENV_NAME} 引用。
    输出：去除首尾空白的字符串；必填引用未设置时立即报错。
    """
    if value is None and optional:
        return ""
    if not isinstance(value, str):
        raise TypeError(f"{label} 必须是字符串")
    value = value.strip()
    reference = ENV_PATTERN.fullmatch(value)
    if reference:
        value = os.environ.get(reference.group(1), "").strip()
    if not optional and not value:
        raise ValueError(f"{label} 不能为空")
    if any(ord(char) < 32 for char in value):
        raise ValueError(f"{label} 不得包含控制字符")
    return value


def mapping(value, label):
    """校验 YAML 对象。

    输入：解析后的字段值；输出：映射；非映射在网络请求前报错。
    """
    if not isinstance(value, dict):
        raise TypeError(f"{label} 必须是映射")
    return value


def endpoint(value, label, *, runtime=False):
    """校验调用地址。

    输入：Runtime 根地址或 MCP 地址；输出：合法 HTTP(S) 地址。
    边界：Runtime 仅允许 HTTPS 或本机 HTTP，不允许凭据、查询或片段。
    """
    value = text(value, label)
    try:
        url = urlsplit(value)
        valid = (
            url.scheme in {"http", "https"}
            and url.hostname
            and url.username is None
            and url.password is None
            and not url.fragment
            and not any(char.isspace() for char in value)
        )
        _ = url.port
        if runtime:
            valid = (
                valid
                and not url.query
                and (
                    url.scheme == "https"
                    or url.hostname in {"localhost", "127.0.0.1", "::1"}
                )
            )
            valid = valid and not url.path.rstrip("/").endswith("/run_sse")
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(f"{label} 地址无效；Runtime 应填写 Harness App 根地址")
    return value.rstrip("/") if runtime else value


def auth_options(config, label):
    """解析 Runtime 或 MCP 的鉴权字段。

    输入：连接配置；输出：Key、HTTP Header 名称和 Bearer 开关。
    边界：Bearer 开关必须为布尔值；Key 与 Header 不允许换行。
    """
    key = text(config.get("api_key", ""), f"{label}.api_key", optional=True)
    header = text(
        config.get("api_key_header", "Authorization"), f"{label}.api_key_header"
    )
    if not HEADER_PATTERN.fullmatch(header):
        raise ValueError(f"{label}.api_key_header 无效")
    bearer = config.get("api_key_bearer", True)
    if not isinstance(bearer, bool):
        raise TypeError(f"{label}.api_key_bearer 必须是布尔值")
    return key, header, bearer


def load_config(path):
    """加载独立配置。

    输入：本目录 config.yaml 或显式 --config 路径。
    输出：配置映射；不读取父目录配置或资源状态。
    """
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError:
        raise ValueError(f"无法读取 {path}，请先复制 config.yaml.example") from None
    except yaml.YAMLError:
        raise ValueError(f"{path} 不是有效 YAML") from None
    return mapping(raw, "config")


def runtime_config(raw, *, force_fetch=False):
    """选择显式 KeyAuth 或通过 GetRuntime 获取连接。

    输入：本目录 runtime、可选 volcengine 配置。
    输出：完整的 Endpoint 和 Header KeyAuth；自动获取的 Key 仅保留在内存。
    边界：手工 Endpoint 和 Key 均已填写时不访问控制面，否则整组回读。
    """
    config = mapping(raw.get("runtime"), "runtime")
    url = text(config.get("endpoint", ""), "runtime.endpoint", optional=True)
    key = text(config.get("api_key", ""), "runtime.api_key", optional=True)
    if not force_fetch and url and key:
        return config
    runtime_id = text(config.get("id"), "runtime.id")
    runtime = get_runtime(runtime_id, mapping(raw.get("volcengine", {}), "volcengine"))
    if runtime.get("Status") != "Ready":
        raise ValueError("GetRuntime 返回的 Runtime 尚未 Ready")
    authorizer = mapping(
        runtime.get("AuthorizerConfiguration"), "Runtime.AuthorizerConfiguration"
    )
    key_auth = mapping(authorizer.get("KeyAuth"), "Runtime.KeyAuth")
    location = text(key_auth.get("ApiKeyLocation", "header"), "Runtime.ApiKeyLocation")
    if location.lower() != "header":
        raise ValueError("本示例仅支持 Runtime Header KeyAuth")
    resolved = {
        "endpoint": endpoint(runtime.get("Endpoint"), "Runtime.Endpoint", runtime=True),
        "api_key": text(key_auth.get("ApiKey"), "Runtime.ApiKey"),
        "api_key_header": text(
            key_auth.get("ApiKeyName") or "x-api-key", "Runtime.ApiKeyName"
        ),
        "api_key_bearer": True,
    }
    # 在调用数据面前校验服务端回读的鉴权字段。
    auth_options(resolved, "Runtime")
    return resolved


class RuntimeClient:
    """用显式配置的 KeyAuth 访问 Runtime 数据面。"""

    def __init__(self, config):
        """准备连接。

        输入：runtime 配置；输出：根地址、鉴权头；缺少 Key 时拒绝请求。
        """
        self.base = endpoint(config.get("endpoint"), "runtime.endpoint", runtime=True)
        self.key, header, bearer = auth_options(config, "runtime")
        if not self.key:
            raise ValueError("runtime.api_key 不能为空")
        value = (
            f"Bearer {self.key}"
            if header.lower() == "authorization" and bearer
            else self.key
        )
        self.headers = {header: value}

    def call(self, method, path, *, allowed=(), stream=False, **kwargs):
        """发送一次请求。

        输入：相对路径与请求体；输出：成功响应，由调用者负责关闭。
        边界：仅鉴权返回 401 时按原 Direct 约定改用 Bearer 重试一次；
        不跟随重定向，不重试网络异常或已开始的 SSE，失败仅输出状态。
        """
        bearer = {"Authorization": f"Bearer {self.key}"}
        for auth in (self.headers, bearer):
            logged_request_id = None
            if method.upper() == "POST" and path == "/run_sse":
                logged_request_id = log_run_sse_request(
                    method, self.base + path, kwargs.get("json")
                )
            response = requests.request(
                method,
                self.base + path,
                headers={
                    **auth,
                    "Accept": "text/event-stream" if stream else "application/json",
                },
                timeout=(10, 90),
                allow_redirects=False,
                stream=stream,
                **kwargs,
            )
            if logged_request_id is not None:
                capture_response(
                    response, logged_request_id, REQUEST_LOG_PATH, append_record
                )
            if response.status_code == 401 and auth != bearer:
                response.close()
                continue
            if not (
                200 <= response.status_code < 300 or response.status_code in allowed
            ):
                status = response.status_code
                response.close()
                raise ValueError(f"{method} {path}: HTTP {status}")
            self.headers = auth
            return response


def session_config(raw, override):
    """解析会话定位信息。

    输入：session 配置和可选 --session-id；输出：固定的 app/user/id。
    边界：不随机生成 ID，不在调用后改写 YAML，便于复用上下文。
    """
    config = mapping(raw.get("session"), "session")
    return {
        "app_name": text(config.get("app_name", "harness_agent"), "session.app_name"),
        "user_id": text(config.get("user_id"), "session.user_id"),
        "id": text(override or config.get("id"), "session.id"),
    }


def create_session(client, session, raw):
    """创建并核对会话绑定。

    输入：Agent、Environment 和可选版本；输出：绑定一致的可用会话。
    边界：400/409 必须回读确认；已有会话绑定不一致时拒绝继续。
    """
    agent = mapping(raw.get("agent"), "agent")
    binding = {
        "agentId": text(agent.get("id"), "agent.id"),
        "environmentId": text(agent.get("environment_id"), "agent.environment_id"),
    }
    version = agent.get("version")
    if version is not None:
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise ValueError("agent.version 必须为正整数或 null")
        binding["agentVersion"] = version
    with client.call("GET", "/list-apps") as response:
        apps = response.json()
    if not isinstance(apps, list) or session["app_name"] not in apps:
        raise ValueError("Runtime 未发布指定的 Harness App")
    app, user, session_id = (
        quote(session[key], safe="") for key in ("app_name", "user_id", "id")
    )
    path = f"/apps/{app}/users/{user}/sessions/{session_id}"
    with client.call("POST", path, json=binding, allowed=(400, 409)) as response:
        duplicate = response.status_code in {400, 409}
        created = None if duplicate else response.json()
    if duplicate:
        with client.call("GET", path) as response:
            created = response.json()
    saved = created.get("state") if isinstance(created, dict) else None
    if not isinstance(saved, dict) or any(
        saved.get(key) != value for key, value in binding.items()
    ):
        raise ValueError(
            "会话绑定与配置不一致；请检查 Agent/Environment 或使用新会话 ID"
        )
    print(f"会话已就绪：{session['id']}", flush=True)


def mcp_config(raw):
    """生成每轮 MCP 覆盖。

    输入：YAML agent.mcp_servers URL 列表。
    输出：/run_sse 请求的 harness.mcp_servers 与待隐藏凭据。
    边界：name 仅用于本地配置标识，不传入请求；空列表禁用默认 MCP。
    不接受平台 MCPServiceId 引用。
    """
    agent = mapping(raw.get("agent", {}), "agent")
    entries = agent.get("mcp_servers", [])
    if not isinstance(entries, list) or len(entries) > 20:
        raise ValueError("agent.mcp_servers 必须是最多 20 项的列表")
    servers, secrets = [], []
    names = set()
    for index, entry in enumerate(entries):
        label = f"agent.mcp_servers[{index}]"
        server = mapping(entry, label)
        if set(server) - {
            "name",
            "endpoint",
            "protocol",
            "api_key",
            "api_key_header",
            "api_key_bearer",
        }:
            raise ValueError(f"{label} 包含不支持的字段")
        if "name" in server:
            name = text(server["name"], f"{label}.name")
            if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", name) or name in names:
                raise ValueError(f"{label}.name 格式无效或重复")
            names.add(name)
        url = endpoint(server.get("endpoint"), f"{label}.endpoint")
        protocol = server.get("protocol", "streamable-http")
        if protocol not in {"streamable-http", "sse"}:
            raise ValueError(f"{label}.protocol 仅支持 streamable-http 或 sse")
        key, header, bearer = auth_options(server, label)
        # 显式填写了 Key 引用就必须解析成功，避免悄悄变成无鉴权调用。
        if server.get("api_key") and not key:
            raise ValueError(f"{label}.api_key 的环境变量未设置")
        connection = {"endpoint": url, "protocol": protocol}
        if key:
            connection.update(api_key=key, api_key_header=header, api_key_bearer=bearer)
            secrets.append(key)
        secrets.extend(value for _, value in parse_qsl(urlsplit(url).query) if value)
        servers.append(connection)
    return {"mcp_servers": servers}, secrets


def events(response):
    """读取 SSE 事件。

    输入：流式 HTTP 响应；输出：按空行边界拼接的 JSON 对象。
    边界：忽略心跳，支持多行 data 和 [DONE]，拒绝 error 事件与残缺帧。
    """
    content_type = response.headers.get("Content-Type", "").split(";")[0].strip()
    if content_type != "text/event-stream":
        raise ValueError("响应不是 SSE")
    data, kind = [], ""
    deadline = time.monotonic() + 300
    for line in response.iter_lines(chunk_size=1):
        if time.monotonic() > deadline:
            raise ValueError("等待本轮结束超时；请检查会话后再决定是否重发")
        if line.startswith(b"data:"):
            data.append(line[5:].lstrip())
        elif line.startswith(b"event:"):
            kind = line[6:].strip().decode("utf-8")
        elif not line:
            if kind == "error":
                raise ValueError("服务端返回 SSE error")
            kind = ""
            if not data:
                continue
            payload = b"\n".join(data)
            data.clear()
            if payload == b"[DONE]":
                return
            event = json.loads(payload)
            if not isinstance(event, dict):
                raise ValueError("SSE data 必须是 JSON 对象")
            yield event
    if data or kind:
        raise ValueError("SSE 在事件结束前断开；请检查会话后再决定是否重发")


def run_sse(client, session, raw, prompt):
    """执行一轮对话。

    输入：固定会话与用户消息；输出：包含真实工具调用/返回的 JSON 事件。
    验证：必须收到非 partial 的模型文本；已知调用 Key 从输出隐藏。
    """
    harness, secrets = mcp_config(raw)
    payload = {
        "app_name": session["app_name"],
        "user_id": session["user_id"],
        "session_id": session["id"],
        "new_message": {"role": "user", "parts": [{"text": prompt}]},
        "streaming": True,
        "harness": harness,
    }
    complete = False
    with client.call("POST", "/run_sse", json=payload, stream=True) as response:
        for event in events(response):
            if any(event.get(key) for key in ("error", "errorCode", "error_code")):
                raise ValueError("Harness App 执行失败")
            content = event.get("content")
            parts = content.get("parts", []) if isinstance(content, dict) else []
            if isinstance(parts, list) and not event.get("partial"):
                complete |= any(
                    isinstance(part, dict)
                    and part.get("text")
                    and not part.get("thought")
                    for part in parts
                )
            output = json.dumps(event, ensure_ascii=False)
            for secret in sorted([client.key, *secrets], key=len, reverse=True):
                output = output.replace(
                    json.dumps(secret, ensure_ascii=False)[1:-1], "<redacted>"
                )
                output = output.replace(secret, "<redacted>")
            print(output, flush=True)
    if not complete:
        raise ValueError("SSE 已关闭，但未收到完整模型文本；请检查会话后再决定是否重发")


def main():
    """独立命令入口。

    输入：get-runtime、create-session 或 run-sse，以及配置/会话/消息覆盖参数。
    输出：操作结果；配置、网络和流解析失败时返回非零退出码。
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("get-runtime", "create-session", "run-sse"))
    parser.add_argument(
        "--config", type=Path, default=Path(__file__).with_name("config.yaml")
    )
    parser.add_argument("--session-id", default="", help="覆盖配置中的会话 ID")
    parser.add_argument("--prompt", help="覆盖配置中的默认消息")
    args = parser.parse_args()
    try:
        raw = load_config(args.config.expanduser())
        connection = runtime_config(raw, force_fetch=args.command == "get-runtime")
        if args.command == "get-runtime":
            print(f"Runtime Endpoint：{connection['endpoint']}")
            print(f"Runtime 鉴权头：{connection['api_key_header']}")
            print("Runtime Key 已获取，仅保留在内存，不输出或写入配置。")
            return 0
        client = RuntimeClient(connection)
        session = session_config(raw, args.session_id)
        if args.command == "create-session":
            create_session(client, session, raw)
        else:
            prompt = text(
                args.prompt
                if args.prompt is not None
                else raw["session"].get("prompt"),
                "prompt",
            )
            run_sse(client, session, raw, prompt)
    except requests.RequestException:
        print(
            "网络请求失败或 SSE 连接中断；请检查会话后再决定是否重发", file=sys.stderr
        )
        return 1
    except (ValueError, TypeError, KeyError) as error:
        # 配置错误信息由校验器生成，不输出服务端正文或异常中的请求头。
        message = (
            str(error) if not isinstance(error, KeyError) else "配置或响应结构无效"
        )
        if isinstance(error, json.JSONDecodeError):
            message = "服务端返回了无效 JSON"
        print(f"错误：{message}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
