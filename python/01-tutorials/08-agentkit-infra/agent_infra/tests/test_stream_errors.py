"""验证服务端具体错误可见，同时 Runtime、模型和 MCP 凭据不进入输出。"""

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import stream


class StreamErrorTests(unittest.TestCase):
    def test_http_failure_preserves_reason_and_redacts_key(self):
        """HTTP 错误保留鉴权原因和请求 ID，隐藏请求凭据。"""
        response = MagicMock(status_code=403)
        response.json.return_value = {
            "detail": "MCP denied credential-test",
            "request_id": "req-test",
        }
        response.headers = {}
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
        response.close.assert_called_once()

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
