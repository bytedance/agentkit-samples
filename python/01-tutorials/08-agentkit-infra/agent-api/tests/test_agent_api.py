"""验证配置归属、幂等创建、真实本机 HTTP/SSE 和失败边界。"""

import contextlib
import copy
import hashlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import configuration
import control
import run
import runtime


def config():
    """生成仅用于本地协议验证的配置。

    输出：完整五类嵌套配置；没有线上资源或真实凭据。
    """
    return {
        "volcengine": {"access_key": "fixture-access", "secret_key": "fixture-secret"},
        "runtime": {"id": "r-example"},
        "environment": {"id": "env_example"},
        "agent": {
            "Name": "示例",
            "Model": {"Id": "example-model", "ApiKey": "fixture-model"},
            "Tools": [
                {
                    "Type": "custom",
                    "Name": "lookup",
                    "Description": "查询",
                    "InputSchema": {
                        "type": "object",
                        "properties": {"TicketId": {"type": "string"}},
                        "required": ["TicketId"],
                    },
                }
            ],
            "McpServers": [{"McpServiceId": "mcp-example"}],
            "Skills": [
                {
                    "Type": "external_skill_package",
                    "Source": "public_url",
                    "Url": "https://skills.example.com/sample.zip",
                }
            ],
            "KnowledgeContexts": [
                {
                    "type": "openviking_context",
                    "usage": "knowledge",
                    "context_id": "ov-example",
                    "credential_ref": {
                        "type": "identity_api_key_provider",
                        "Name": "knowledge-provider",
                        "PoolName": "default",
                    },
                }
            ],
        },
        "session": {
            "app_name": "harness_agent",
            "user_id": "example-user",
            "id": "session-001",
            "prompt": "你好",
        },
    }


class FixtureHandler(BaseHTTPRequestHandler):
    """本机 Runtime HTTP 夹具，验证路径、绑定、鉴权和 SSE。"""

    binding = None
    requests_seen: ClassVar[list] = []

    def log_message(self, *args):
        """关闭默认访问日志，避免凭据进入输出。"""

    def respond(self, status, payload):
        """发送 JSON 夹具响应。

        输入：状态与对象；输出：HTTP 响应。
        """
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def authenticated(self):
        """检查测试用 Bearer 头。

        输出：是否可继续；x-api-key 首次请求返回 401，覆盖兼容逻辑。
        """
        if self.headers.get("Authorization") != "Bearer fixture-runtime":
            self.respond(401, {})
            return False
        return True

    def do_GET(self):
        """返回 App 或会话状态，保留原 HTTP 路径。"""
        if not self.authenticated():
            return
        self.requests_seen.append(("GET", self.path, None))
        if self.path == "/list-apps":
            self.respond(200, ["harness_agent"])
        else:
            self.respond(200 if self.binding else 404, {"state": self.binding})

    def do_POST(self):
        """创建会话或返回包含工具事件和模型文本的 SSE。"""
        if not self.authenticated():
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.requests_seen.append(("POST", self.path, body))
        if self.path != "/run_sse":
            if self.binding:
                self.respond(409, {})
            else:
                type(self).binding = body
                self.respond(200, {"state": body})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        frames = [
            {"content": {"parts": [{"functionCall": {"name": "lookup", "args": {}}}]}},
            {
                "content": {
                    "parts": [
                        {
                            "functionResponse": {
                                "name": "lookup",
                                "response": {"ok": True},
                            }
                        }
                    ]
                }
            },
            {
                "partial": False,
                "content": {"parts": [{"text": "完成 fixture-model fixture-runtime"}]},
            },
        ]
        for frame in frames:
            self.wfile.write(b"data: " + json.dumps(frame).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")


class AgentApiTests(unittest.TestCase):
    """验证实际使用链路，而非仅检查函数存在。"""

    def test_payload_preserves_all_nested_structures(self):
        """全部结构归属 Agent，业务 JSON Schema 属性不改名。"""
        raw = config()
        result = configuration.agent_payload(raw)
        for key in ("Model", "Tools", "McpServers", "Skills", "KnowledgeContexts"):
            self.assertEqual(result[key], raw["agent"][key])
        self.assertIn("TicketId", result["Tools"][0]["InputSchema"]["properties"])
        self.assertEqual(result["RuntimeId"], "r-example")
        self.assertNotIn("RuntimeId", raw["agent"])

    def test_missing_environment_reference_is_rejected(self):
        """显式环境变量缺失时不静默发送空 Key。"""
        raw = config()
        raw["agent"]["Model"]["ApiKey"] = "${MISSING_SAMPLE_KEY}"
        with patch.dict(os.environ, {}, clear=True), self.assertRaises(ValueError):
            configuration.agent_payload(raw)

    def test_invalid_arrays_are_not_silently_cleared(self):
        """false 和空对象不能伪装成空数组。"""
        for value in (False, {}, "invalid", 3):
            raw = config()
            raw["agent"]["Skills"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                configuration.agent_payload(raw)

    def test_unknown_top_level_is_rejected(self):
        """避免把控制台扩展参数误写到公开契约。"""
        raw = config()
        raw["agent"]["WorkspaceId"] = "ws-example"
        with self.assertRaises(ValueError):
            configuration.agent_payload(raw)

    def test_invalid_model_options(self):
        """布尔压缩阈值、非法 effort 和 speed 在请求前失败。"""
        for key, value in (
            ("CompactThreshold", True),
            ("CompactThreshold", None),
            ("Effort", {"Type": "high", "Other": 1}),
            ("Speed", "invalid"),
        ):
            raw = config()
            raw["agent"]["Model"][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                configuration.agent_payload(raw)

    def test_knowledge_forbids_plaintext_provider_key(self):
        """Knowledge 的 provider 引用不能含真实 Key 字段。"""
        raw = config()
        raw["agent"]["KnowledgeContexts"][0]["credential_ref"]["ApiKey"] = "fixture"
        with self.assertRaises(ValueError):
            configuration.agent_payload(raw)

    def test_signing_covers_actual_body_and_sts(self):
        """控制面发送字节与签名摘要一致，STS 头参与签名。"""
        body = '{"Name":"中文"}'.encode()
        headers = control.sign_headers(
            body,
            "Action=CreateAgent&Version=2025-10-30",
            "fixture-access",
            "fixture-secret",
            "cn-beijing",
            "fixture-sts",
        )
        self.assertEqual(headers["x-content-sha256"], hashlib.sha256(body).hexdigest())
        self.assertEqual(headers["x-security-token"], "fixture-sts")
        self.assertIn(
            "x-security-token", headers["Authorization"].split("SignedHeaders=")[1]
        )
        self.assertNotIn("fixture-secret", headers["Authorization"])

    def test_create_failure_retains_idempotency_token(self):
        """结果不确定时保留相同令牌，不存配置或凭据。"""
        raw = config()
        client = control.ControlClient(raw["volcengine"])
        tokens = []

        def call(action, payload):
            """模拟读资源成功、创建结果不确定。"""
            if action == "GetRuntime":
                return self.runtime_result("https://runtime.example.com")
            if action == "GetEnvironment":
                return {
                    "Status": "Active",
                    "Config": {"Type": "Cloud"},
                    "ToolId": "t-example",
                }
            tokens.append(payload["ClientToken"])
            raise ValueError("创建结果不确定")

        with tempfile.TemporaryDirectory() as directory:
            state_path = Path(directory) / ".agent-state.json"
            with patch.object(client, "call", side_effect=call):
                for _ in range(2):
                    with self.assertRaises(ValueError):
                        run.create_agent(client, raw, state_path)
            self.assertEqual(tokens[0], tokens[1])
            saved = state_path.read_text()
            self.assertNotIn("fixture-model", saved)
            self.assertNotIn("Model", saved)

    def runtime_result(self, endpoint):
        """生成 Header KeyAuth 的 Runtime 回读对象。"""
        return {
            "Status": "Ready",
            "Endpoint": endpoint,
            "AuthorizerConfiguration": {
                "KeyAuth": {"ApiKey": "fixture-runtime", "ApiKeyName": "x-api-key"},
            },
        }

    def test_http_sse_lifecycle_and_reuse(self):
        """真实本机 HTTP/SSE 验证创建、复用、工具事件和凭据脱敏。"""
        FixtureHandler.binding = None
        FixtureHandler.requests_seen = []
        server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        actions, created = [], []
        raw = config()
        endpoint = f"http://127.0.0.1:{server.server_port}"

        def call(client, action, payload):
            """控制面夹具保存创建参数并回读同一 Agent。"""
            actions.append(action)
            if action == "GetRuntime":
                return self.runtime_result(endpoint)
            if action == "GetEnvironment":
                return {
                    "Status": "Active",
                    "Config": {"Type": "Cloud"},
                    "ToolId": "t-example",
                }
            if action == "CreateAgent":
                created.append(copy.deepcopy(payload))
            return {
                **raw["agent"],
                "AgentID": "agent_example",
                "AgentVersion": 1,
                "Status": "Active",
                "RuntimeId": "r-example",
                "EnvironmentId": "env_example",
            }

        try:
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "config.yaml"
                path.write_text(yaml.safe_dump(raw), encoding="utf-8")
                output = io.StringIO()
                with (
                    patch.object(control.ControlClient, "call", call),
                    contextlib.redirect_stdout(output),
                ):
                    for _ in range(2):
                        with patch.object(
                            sys, "argv", ["run.py", "run", "--config", str(path)]
                        ):
                            self.assertEqual(run.main(), 0)
                self.assertEqual(actions.count("CreateAgent"), 1)
                self.assertEqual(
                    created[0]["KnowledgeContexts"], raw["agent"]["KnowledgeContexts"]
                )
                for method, route, body in FixtureHandler.requests_seen:
                    if method == "POST" and route == "/run_sse":
                        self.assertNotIn("harness", body)
                        self.assertEqual(body["session_id"], "session-001")
                self.assertIn("functionResponse", output.getvalue())
                self.assertIn("<redacted>", output.getvalue())
                self.assertNotIn("fixture-runtime", output.getvalue())
                self.assertNotIn("fixture-model", output.getvalue())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_sse_rejects_truncated_frame(self):
        """未结束的 data 帧必须失败。"""
        response = unittest.mock.Mock()
        response.headers = {"Content-Type": "text/event-stream"}
        response.iter_lines.return_value = iter([b'data: {"content":{}}'])
        with self.assertRaises(ValueError):
            list(runtime.events(response))

    def test_state_scope_mismatch_is_rejected(self):
        """不能把另一 Runtime 的状态用于当前操作。"""
        with self.assertRaises(ValueError):
            run.check_scope(
                {"runtime_id": "r-other"}, "r-example", "env_example", "cn-beijing"
            )

    def test_binding_mismatch_stops_before_model_call(self):
        """已有会话不允许被覆盖成另一 Agent。"""
        client = unittest.mock.Mock()
        responses = []
        for status, value in (
            (200, ["harness_agent"]),
            (409, {}),
            (200, {"state": {"agentId": "agent_other"}}),
        ):
            response = unittest.mock.MagicMock()
            response.status_code = status
            response.json.return_value = value
            response.__enter__.return_value = response
            responses.append(response)
        client.call.side_effect = responses
        with self.assertRaises(ValueError):
            runtime.create_session(
                client, config()["session"], "agent_example", "env_example", 1
            )


if __name__ == "__main__":
    unittest.main()
