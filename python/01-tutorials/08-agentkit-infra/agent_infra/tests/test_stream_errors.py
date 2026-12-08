"""验证服务端具体错误可见，同时 Runtime、模型和 MCP 凭据不进入输出。"""

import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import stream
from common import request_log


class StreamErrorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.log_path = Path(temporary.name) / "direct/requests.jsonl"
        patcher = patch.object(request_log, "REQUEST_LOG_PATH", self.log_path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_request_log_preserves_full_body_before_auth_retry(self):
        """重试逐次记录，长文本和凭据完整保存，权限收紧到 0600。"""
        self.log_path.parent.mkdir()
        self.log_path.touch(mode=0o644)
        payload = {
            "app_name": "app",
            "user_id": "user",
            "session_id": "session",
            "new_message": {"role": "user", "parts": [{"text": "中文\n" * 4000}]},
            "streaming": True,
            "harness": {"mcp_servers": [{"api_key": "credential-test"}]},
        }
        app = stream.HarnessApp(
            {
                "Status": "Ready",
                "Endpoint": "https://example.com/prefix",
                "AuthorizerConfiguration": {"KeyAuth": {"ApiKey": "runtime-test"}},
            }
        )
        responses = iter([MagicMock(status_code=401), MagicMock(status_code=200)])

        def send(*args, **kwargs):
            records = [
                json.loads(line) for line in self.log_path.read_text().splitlines()
            ]
            self.assertEqual(records[-1]["body"], kwargs["json"])
            return next(responses)

        with patch.object(stream.requests, "request", side_effect=send) as transport:
            with app.call("POST", "/run_sse", json=payload, stream=True):
                pass
        records = [json.loads(line) for line in self.log_path.read_text().splitlines()]
        self.assertEqual(len(records), 2)
        self.assertEqual(transport.call_count, 2)
        self.assertEqual(records[0]["body"], payload)
        self.assertEqual(records[1]["body"], payload)
        self.assertEqual(records[0]["url"], "https://example.com/prefix/run_sse")
        self.assertNotIn("runtime-test", self.log_path.read_text())
        self.assertEqual(self.log_path.stat().st_mode & 0o777, 0o600)

    def test_network_failure_is_logged_and_log_failure_prevents_send(self):
        """网络失败保留请求，记录失败则不调用网络。"""
        with patch.object(
            stream.requests, "request", side_effect=stream.requests.ConnectionError()
        ):
            with self.assertRaises(RuntimeError):
                stream.request("POST", "https://example.com", "/run_sse", {}, json={})
        self.assertEqual(json.loads(self.log_path.read_text())["body"], {})
        with (
            patch.object(stream, "log_run_sse_request", side_effect=OSError("disk full")),
            patch.object(stream.requests, "request") as send,
        ):
            with self.assertRaises(OSError):
                stream.request("POST", "https://example.com", "/run_sse", {}, json={})
            send.assert_not_called()

    def test_standalone_client_logs_each_auth_attempt(self):
        """独立入口与主入口都逐次保存完整请求体。"""
        folder = Path(__file__).resolve().parents[1] / "01_direct_mode/run-sse"
        with patch.object(sys, "path", [str(folder), *sys.path]):
            spec = importlib.util.spec_from_file_location(
                "standalone_run_sse", folder / "run.py"
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        client = module.RuntimeClient(
            {
                "endpoint": "https://example.com",
                "api_key": "runtime-test",
                "api_key_header": "x-api-key",
            }
        )
        payload = {"harness": {"mcp_servers": [{"api_key": "credential-test"}]}}
        with (
            patch.object(module, "REQUEST_LOG_PATH", self.log_path),
            patch.object(
                module.requests,
                "request",
                side_effect=[MagicMock(status_code=401), MagicMock(status_code=200)],
            ),
        ):
            with client.call("POST", "/run_sse", json=payload, stream=True):
                pass
        records = [json.loads(line) for line in self.log_path.read_text().splitlines()]
        self.assertEqual([record["body"] for record in records], [payload, payload])
        self.assertEqual(self.log_path.stat().st_mode & 0o777, 0o600)

    def test_http_failure_preserves_reason_and_redacts_key(self):
        """HTTP 错误保留鉴权原因和请求 ID，隐藏请求凭据。"""
        response = MagicMock(status_code=403)
        response.json.return_value = {
            "detail": "MCP denied credential-test",
            "request_id": "req-test",
        }
        response.headers = {}
        original_close = response.close
        with (
            patch.object(stream.requests, "request", return_value=response),
            self.assertRaises(RuntimeError) as caught,
        ):
            stream.request(
                "POST",
                "https://example.com",
                "/run_sse",
                {"x-api-key": "runtime-test"},
                json={"harness": {"mcp_servers": [{"api_key": "credential-test"}]}},
            )
        self.assertIn("MCP denied", str(caught.exception))
        self.assertIn("req-test", str(caught.exception))
        self.assertNotIn("credential-test", str(caught.exception))
        original_close.assert_called_once()

    def test_sse_error_reads_data_before_raising(self):
        """event:error 后的 data 才包含原因，不能提前丢弃正文。"""
        response = MagicMock()
        response.headers = {"Content-Type": "text/event-stream"}
        response.iter_lines.return_value = iter(
            [
                b"event: error",
                b'data: {"message":"connection lost credential-test"}',
                b"",
            ]
        )
        with self.assertRaises(RuntimeError) as caught:
            list(stream.events(response, secrets=("credential-test",)))
        self.assertIn("connection lost", str(caught.exception))
        self.assertNotIn("credential-test", str(caught.exception))

    def test_adk_error_preserves_code_and_message(self):
        """ADK 错误输出原错误码、原因和请求 ID，不输出 Runtime Key。"""
        app = stream.HarnessApp(
            {
                "Status": "Ready",
                "Endpoint": "https://example.com",
                "AuthorizerConfiguration": {"KeyAuth": {"ApiKey": "runtime-test"}},
            }
        )
        response = MagicMock()
        response.headers = {"Content-Type": "text/event-stream"}
        event = {
            "errorCode": "MCP_AUTH_FAILED",
            "errorMessage": "bad key credential-test; runtime-test",
            "requestId": "req-test",
        }
        response.iter_lines.return_value = iter(
            [b"data: " + json.dumps(event).encode(), b""]
        )
        with patch.object(app, "call") as call:
            call.return_value.__enter__.return_value = response
            with self.assertRaises(RuntimeError) as caught:
                app.run_sse(
                    {"app_name": "app", "user_id": "user", "id": "session"},
                    "test",
                    harness={
                        "mcp_servers": [
                            {
                                "endpoint": "https://example.com/mcp",
                                "api_key": "credential-test",
                            }
                        ]
                    },
                )
        self.assertIn("MCP_AUTH_FAILED", str(caught.exception))
        self.assertIn("req-test", str(caught.exception))
        self.assertNotIn("credential-test", str(caught.exception))
        self.assertNotIn("runtime-test", str(caught.exception))

    def test_named_error_without_trailing_blank_line(self):
        """服务端断流前未发送空行时仍保留 error 帧原因。"""
        response = MagicMock()
        response.headers = {"Content-Type": "text/event-stream"}
        response.iter_lines.return_value = iter(
            [b"event: error", b"data: upstream timeout"]
        )
        with self.assertRaisesRegex(RuntimeError, "upstream timeout"):
            list(stream.events(response))

    def test_error_payload_hides_structured_credential_fields(self):
        """SSE error 正文是 JSON 字符串时也按字段隐藏服务端凭据。"""
        details = stream.error_details(
            '{"detail":"MCP unavailable","api_key":"private-test-value"}'
        )
        self.assertIn("MCP unavailable", details)
        self.assertNotIn("private-test-value", details)


if __name__ == "__main__":
    unittest.main()
