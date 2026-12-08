"""直连 Harness App 与通过 APIG 访问会话服务的两类数据面客户端。"""

import json
import re
import time
import uuid
from urllib.parse import parse_qsl, quote, urlsplit

import requests

from .clients import DataPlaneClient
from .request_log import log_run_sse_request, log_run_sse_response
from .state import redact


def error_details(value, *secrets):
    """格式化服务端错误，保留原因和请求标识并隐藏已知凭据。

    输入：HTTP 正文或 SSE 错误对象，以及当前请求的 Runtime、模型和 MCP Key。
    输出：最多 6000 字符的错误摘要；不输出请求正文或请求头。
    """
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            pass
    text = (
        json.dumps(redact(value), ensure_ascii=False)
        if not isinstance(value, str)
        else redact(value)
    )
    for secret in sorted(
        (s for s in secrets if isinstance(s, str) and s), key=len, reverse=True
    ):
        text = text.replace(secret, "<redacted>")
        text = text.replace(json.dumps(secret, ensure_ascii=False)[1:-1], "<redacted>")
    text = re.sub(r"(?i)(Bearer\s+)[^\s\"'<>]+", r"\1<redacted>", text)
    text = re.sub(
        r"(?i)([?&](?:key|api_key|token|access_token)=)[^&\s\"']+",
        r"\1<redacted>",
        text,
    )
    return text[:6000]


def request_secrets(value):
    """递归收集请求中的凭据值，仅用于错误消息脱敏，不持久化。"""
    found = []
    if isinstance(value, dict):
        for name, item in value.items():
            if re.search(
                r"key|secret|token|authorization|password", str(name), re.IGNORECASE
            ) and isinstance(item, str):
                found.append(item)
            else:
                found.extend(request_secrets(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(request_secrets(item))
    return found


def request(method, base, path, headers, *, allowed=(), **kwargs):
    """保留网关路径前缀，HTTP 失败时返回脱敏正文和请求 ID。"""
    secrets = [*headers.values(), *request_secrets(kwargs.get("json"))]
    logged_request_id = None
    if method.upper() == "POST" and path == "/run_sse":
        logged_request_id = log_run_sse_request(
            method, base.rstrip("/") + path, kwargs.get("json")
        )
    try:
        response = requests.request(
            method,
            base.rstrip("/") + path,
            headers=headers,
            timeout=(10, 90),
            allow_redirects=False,
            **kwargs,
        )
    except requests.RequestException as exc:
        raise RuntimeError(
            f"{method} {path}: 网络请求失败：{error_details(str(exc), *secrets)}"
        ) from None
    if logged_request_id is not None:
        log_run_sse_response(response, logged_request_id)
    if not (200 <= response.status_code < 300 or response.status_code in allowed):
        status = response.status_code
        try:
            body = response.json()
        except ValueError:
            body = response.text
        details = error_details(body, *secrets)
        request_id = response.headers.get("x-request-id") or response.headers.get(
            "x-tt-logid"
        )
        response.close()
        raise RuntimeError(
            f"{method} {path}: HTTP {status}: {details}"
            + (f"; RequestId={request_id}" if request_id else "")
        )
    return response


def events(response, *, secrets=()):
    """按 SSE 帧读取正文；error 帧先读取 data，再返回具体脱敏错误。"""
    if response.headers.get("Content-Type", "").split(";")[0] != "text/event-stream":
        raise RuntimeError("响应不是 SSE")
    lines = []
    kind = ""
    deadline = time.monotonic() + 300
    try:
        for line in response.iter_lines(chunk_size=1):
            if time.monotonic() > deadline:
                raise TimeoutError("等待本轮结束超时；不要直接重发消息")
            if line.startswith(b"data:"):
                lines.append(line[5:].lstrip())
            elif line.startswith(b"event:"):
                kind = line[6:].strip().decode("utf-8", errors="replace")
            elif not line and (lines or kind):
                payload = b"\n".join(lines)
                lines.clear()
                if kind == "error":
                    raise RuntimeError(
                        "服务端返回 SSE error: "
                        + error_details(
                            payload.decode("utf-8", errors="replace"), *secrets
                        )
                    )
                kind = ""
                if not payload:
                    continue
                if payload == b"[DONE]":
                    return
                event = json.loads(payload)
                if not isinstance(event, dict):
                    raise RuntimeError("SSE data 不是 JSON 对象")
                yield event
        if kind == "error":
            raise RuntimeError(
                "服务端返回 SSE error: "
                + error_details(
                    b"\n".join(lines).decode("utf-8", errors="replace"), *secrets
                )
            )
    except requests.RequestException:
        raise RuntimeError("SSE 连接中断；不要直接重发消息") from None


def show(event, *secrets):
    """保留工具调用与结果供读者核对，隐藏已知凭据。"""
    text = json.dumps(redact(event), ensure_ascii=False)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "<redacted>")
            text = text.replace(
                json.dumps(secret, ensure_ascii=False)[1:-1], "<redacted>"
            )
    print(text, flush=True)


class HarnessApp:
    """从 GetRuntime 读取 Runtime Key；仅访问 Runtime 自己的会话接口。"""

    def __init__(self, runtime):
        endpoint = runtime.get("Endpoint") or ""
        url = urlsplit(endpoint)
        if (
            runtime.get("Status") != "Ready"
            or url.scheme != "https"
            or not url.hostname
            or url.username is not None
            or url.query
            or url.fragment
        ):
            raise RuntimeError("GetRuntime 未返回 Ready 的 HTTPS Endpoint")
        key_auth = (runtime.get("AuthorizerConfiguration") or {}).get("KeyAuth") or {}
        self.key = key_auth.get("ApiKey")
        if not self.key or key_auth.get("ApiKeyLocation", "header").lower() != "header":
            raise RuntimeError("本示例要求 Runtime 的 Header KeyAuth")
        self.base = endpoint
        name = key_auth.get("ApiKeyName") or "x-api-key"
        self.headers = (
            {"Authorization": f"Bearer {self.key}"}
            if name.lower() == "authorization"
            else {name: self.key}
        )

    def call(self, method, path, *, allowed=(), **kwargs):
        """仅在 401 时按 Runtime 网关的 Bearer 约定重试。"""
        bearer = {"Authorization": f"Bearer {self.key}"}
        headers = {
            **self.headers,
            "Accept": "text/event-stream"
            if kwargs.get("stream")
            else "application/json",
        }
        response = request(
            method, self.base, path, headers, allowed=(*allowed, 401), **kwargs
        )
        if response.status_code != 401:
            return response
        response.close()
        if self.headers == bearer:
            raise RuntimeError(f"{method} {path}: HTTP 401")
        self.headers = bearer
        headers = {**bearer, "Accept": headers["Accept"]}
        return request(method, self.base, path, headers, allowed=allowed, **kwargs)

    @staticmethod
    def session_path(session):
        """按 Runtime 的 app/user/session 组合定位会话。"""
        app, user, session_id = (
            quote(session[key], safe="") for key in ("app_name", "user_id", "id")
        )
        return f"/apps/{app}/users/{user}/sessions/{session_id}"

    def create_session(self, session):
        """创建指定 ID 的会话；400/409 仅在确认会话存在后可继续。"""
        with self.call("GET", "/list-apps") as response:
            apps = response.json()
        if not isinstance(apps, list) or session["app_name"] not in apps:
            raise RuntimeError("Runtime 未发布 harness_agent；检查部署镜像")
        path = self.session_path(session)
        with self.call("POST", path, json={}, allowed=(400, 409)) as response:
            duplicate = response.status_code in {400, 409}
        if duplicate:
            with self.call("GET", path):
                pass

    def run_sse(self, session, prompt, secrets=(), *, harness=None, on_event=None):
        """发送一轮用户消息和可选能力覆盖；事件输出隐藏 Runtime 与 MCP 密钥。"""
        payload = {
            "app_name": session["app_name"],
            "user_id": session["user_id"],
            "session_id": session["id"],
            "new_message": {"role": "user", "parts": [{"text": prompt}]},
            "streaming": True,
        }
        if harness is not None:
            payload["harness"] = harness
            secrets = (
                *secrets,
                *(
                    server["api_key"]
                    for server in harness.get("mcp_servers", [])
                    if server.get("api_key")
                ),
                *(
                    value
                    for server in harness.get("mcp_servers", [])
                    for name, value in parse_qsl(urlsplit(server["endpoint"]).query)
                    if name.lower() in {"key", "api_key", "token", "access_token"}
                    and value
                ),
            )
        final_text = False
        with self.call("POST", "/run_sse", json=payload, stream=True) as response:
            for event in events(response, secrets=(self.key, *secrets)):
                if on_event is not None:
                    on_event(event)
                if (
                    event.get("error")
                    or event.get("errorCode")
                    or event.get("error_code")
                    or event.get("errorMessage")
                    or event.get("error_message")
                ):
                    raise RuntimeError(
                        "Harness App 执行失败: "
                        + error_details(event, self.key, *secrets)
                    )
                parts = (event.get("content") or {}).get("parts") or []
                if not event.get("partial") and any(
                    part.get("text") and not part.get("thought") for part in parts
                ):
                    final_text = True
                show(event, self.key, *secrets)
        if not final_text:
            raise RuntimeError("SSE 已关闭，但没有收到完整的模型文本事件")


def run_queue_sse(base, key, session_id, prompt, *, on_event=None):
    """提交消息后按回执序号订阅；收到回复与 end_turn 才算成功。"""
    data = DataPlaneClient(base, key)
    path = f"/v1/sessions/{quote(session_id, safe='')}/events"
    event_id = f"event-send-{uuid.uuid4().hex}"
    sent = data.call(
        "POST",
        path,
        body={
            "events": [
                {
                    "id": event_id,
                    "type": "user.message",
                    "content": [{"type": "text", "text": prompt}],
                }
            ]
        },
    )
    accepted = next(
        (evt for evt in (sent.get("data") or []) if evt.get("id") == event_id),
        {},
    )
    cursor = accepted.get("sequence")
    if not isinstance(cursor, int) or cursor <= 0:
        raise RuntimeError("消息回执缺少 sequence；请检查会话事件，勿直接重发")
    saw_answer = False
    with request(
        "GET",
        data.base_url,
        path + "/stream",
        {"x-api-key": key, "Accept": "text/event-stream"},
        params={"after_sequence": cursor},
        stream=True,
    ) as response:
        for event in events(response):
            show(event, key)
            if on_event is not None and on_event(event):
                return
            kind = event.get("type")
            if kind in {"agent.error", "session.error", "session.status_terminated"}:
                raise RuntimeError(f"会话执行结束：{kind}")
            if kind == "agent.message":
                content = event.get("content") or []
                saw_answer |= isinstance(content, list) and any(
                    isinstance(part, dict) and part.get("text") for part in content
                )
            if kind == "session.status_idle":
                reason = (event.get("stop_reason") or {}).get("type")
                if reason == "requires_action":
                    raise RuntimeError("会话需要客户端额外处理")
                if reason == "end_turn":
                    if saw_answer:
                        return
                    break
    raise RuntimeError("未收到完整回复和 end_turn；请检查会话事件")
