"""按既有 Runtime 的 KeyAuth 创建绑定会话并读取 SSE。"""

import json
import time
from urllib.parse import quote, urlsplit

import requests
from configuration import mapping, required_text


class RuntimeClient:
    """从 GetRuntime 结果建立数据面连接，Key 仅保存在内存。"""

    def __init__(self, runtime):
        """解析 Runtime 地址与鉴权。

        输入：GetRuntime.Result；输出：根地址、请求头。
        边界：仅支持 Header KeyAuth，不接受带凭据或查询的 Endpoint。
        """
        if runtime.get("Status") != "Ready":
            raise ValueError("Runtime 尚未 Ready")
        self.base = required_text(runtime.get("Endpoint"), "Runtime.Endpoint").rstrip(
            "/"
        )
        url = urlsplit(self.base)
        if (
            url.scheme not in ("https", "http")
            or not url.hostname
            or url.username is not None
            or url.password is not None
            or url.query
            or url.fragment
            or any(c.isspace() for c in self.base)
            or (
                url.scheme == "http"
                and url.hostname not in ("localhost", "127.0.0.1", "::1")
            )
        ):
            raise ValueError("Runtime Endpoint 无效")
        auth = mapping(
            runtime.get("AuthorizerConfiguration"), "Runtime.AuthorizerConfiguration"
        )
        key_auth = mapping(auth.get("KeyAuth"), "Runtime.KeyAuth")
        if (key_auth.get("ApiKeyLocation") or "header").lower() != "header":
            raise ValueError("仅支持 Runtime Header KeyAuth")
        self.key = required_text(key_auth.get("ApiKey"), "Runtime.ApiKey")
        header = required_text(
            key_auth.get("ApiKeyName") or "x-api-key", "Runtime.ApiKeyName"
        )
        import re

        if not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", header):
            raise ValueError("Runtime ApiKeyName 无效")
        self.headers = {
            header: f"Bearer {self.key}"
            if header.lower() == "authorization"
            else self.key
        }

    def call(self, method, path, *, allowed=(), stream=False, **kwargs):
        """发送数据面请求。

        输入：相对路径和请求参数；输出：由调用者关闭的响应。
        边界：仅首个 401 可切换 Bearer 重试；不重试其他写请求及 SSE。
        """
        bearer = {"Authorization": f"Bearer {self.key}"}
        for auth in (self.headers, bearer):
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
            if response.status_code == 401 and auth != bearer:
                response.close()
                continue
            if not (
                200 <= response.status_code < 300 or response.status_code in allowed
            ):
                status = response.status_code
                response.close()
                raise ValueError(f"Runtime {method}: HTTP {status}")
            self.headers = auth
            return response
        raise ValueError("Runtime 鉴权失败")


def session_path(session):
    """生成会话相对路径。

    输入：App、用户、会话 ID；输出：各路径段分别 URL 编码后的路径。
    """
    app, user, ident = (
        quote(session[key], safe="") for key in ("app_name", "user_id", "id")
    )
    return f"/apps/{app}/users/{user}/sessions/{ident}"


def create_session(client, session, agent_id, environment_id, version):
    """创建并验证 Agent 会话。

    输入：固定版本的 Agent 和 Environment；输出：绑定一致的会话。
    边界：同 ID 已存在时回读；绑定不一致时停止，不覆盖已有会话。
    """
    binding = {
        "agentId": agent_id,
        "environmentId": environment_id,
        "agentVersion": version,
    }
    with client.call("GET", "/list-apps") as response:
        apps = response.json()
    if not isinstance(apps, list) or session["app_name"] not in apps:
        raise ValueError("Runtime 未发布指定 App")
    path = session_path(session)
    with client.call("POST", path, json=binding, allowed=(400, 409)) as response:
        duplicate = response.status_code in (400, 409)
        saved = None if duplicate else response.json()
    if duplicate:
        with client.call("GET", path) as response:
            saved = response.json()
    state = saved.get("state") if isinstance(saved, dict) else None
    if not isinstance(state, dict) or any(
        state.get(k) != v for k, v in binding.items()
    ):
        raise ValueError(
            "会话绑定不一致，或会话创建失败；请使用新会话 ID 并检查 Runtime"
        )
    print(f"会话已就绪：{session['id']}", flush=True)


def events(response):
    """按 SSE 空行边界读取 JSON 事件。

    输入：HTTP 流；输出：完整事件；拒绝 error 和残缺帧。
    """
    if (
        response.headers.get("Content-Type", "").split(";")[0].strip()
        != "text/event-stream"
    ):
        raise ValueError("Runtime 响应不是 SSE")
    data, kind = [], ""
    deadline = time.monotonic() + 300
    for line in response.iter_lines(chunk_size=1):
        if time.monotonic() > deadline:
            raise ValueError("本轮超过 300 秒，请检查会话后再决定是否重发")
        if line.startswith(b"data:"):
            data.append(line[5:].lstrip())
        elif line.startswith(b"event:"):
            kind = line[6:].strip().decode()
        elif not line:
            if kind == "error":
                raise ValueError("Runtime 返回 SSE error")
            kind = ""
            if not data:
                continue
            frame = b"\n".join(data)
            data.clear()
            if frame == b"[DONE]":
                return
            event = json.loads(frame)
            if not isinstance(event, dict):
                raise ValueError("SSE data 不是对象")
            yield event
    if data or kind:
        raise ValueError("SSE 在事件结束前中断")


def run_sse(client, session, prompt, secrets=()):
    """调用 Agent 并展示模型及工具事件。

    输入：已绑定会话和用户消息；输出：已隐藏已知凭据的 JSON 事件。
    边界：不传 harness 配置覆盖；必须收到非 partial 的完整模型文本。
    """
    payload = {
        "app_name": session["app_name"],
        "user_id": session["user_id"],
        "session_id": session["id"],
        "new_message": {"role": "user", "parts": [{"text": prompt}]},
        "streaming": True,
    }
    complete = False
    with client.call("POST", "/run_sse", json=payload, stream=True) as response:
        for event in events(response):
            if any(event.get(key) for key in ("error", "errorCode", "error_code")):
                raise ValueError("Agent 执行失败")
            content = event.get("content")
            parts = content.get("parts", []) if isinstance(content, dict) else []
            if isinstance(parts, list) and not event.get("partial"):
                complete |= any(
                    isinstance(p, dict) and p.get("text") and not p.get("thought")
                    for p in parts
                )
            output = json.dumps(event, ensure_ascii=False)
            for secret in sorted({client.key, *secrets} - {""}, key=len, reverse=True):
                output = output.replace(
                    json.dumps(secret, ensure_ascii=False)[1:-1], "<redacted>"
                )
                output = output.replace(secret, "<redacted>")
            print(output, flush=True)
    if not complete:
        raise ValueError("SSE 结束但未收到完整模型文本，请检查会话")
