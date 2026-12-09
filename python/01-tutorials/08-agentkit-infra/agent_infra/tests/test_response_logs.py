"""用真实 requests.Response 验证响应记录与流式消费互不丢失正文。"""

import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from common import request_log, response_log, stream  # noqa: E402

spec = importlib.util.spec_from_file_location(
    "standalone_response_log", ROOT / "01_direct_mode/run-sse/response_log.py"
)
standalone = importlib.util.module_from_spec(spec)
spec.loader.exec_module(standalone)


def response_for(body, status=200):
    response = requests.Response()
    response.status_code = status
    response.headers = {
        "Content-Type": "text/event-stream",
        "x-request-id": "server-id",
    }
    response.raw = io.BytesIO(body)
    response.encoding = "utf-8"
    return response


class ResponseLogTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        patcher = patch.object(
            request_log, "REQUEST_LOG_PATH", self.folder / "requests.jsonl"
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def index(self):
        return [
            json.loads(line)
            for line in (self.folder / "run-sse-responses.jsonl")
            .read_text()
            .splitlines()
        ]

    def test_raw_sse_keeps_utf8_crlf_comments_and_done(self):
        raw = ':心跳\r\nevent: message\r\ndata: {"text":"你好"}\r\n\r\ndata: [DONE]\r\n\r\n'.encode()
        for name, module in (("common", response_log), ("standalone", standalone)):
            with self.subTest(client=name):
                response = module.capture_response(
                    response_for(raw),
                    name,
                    request_log.REQUEST_LOG_PATH,
                    request_log.append_record,
                )
                with response:
                    received = b"".join(response.iter_content(chunk_size=1))
                self.assertEqual(received, raw)
                body = self.folder / f"run-sse-response-{name}.body"
                self.assertEqual(body.read_bytes(), raw)
                self.assertEqual(body.stat().st_mode & 0o777, 0o600)
                end = self.index()[-1]
                self.assertTrue(end["complete"])
                self.assertEqual(end["bytes"], len(raw))
                self.assertEqual(end["headers"]["x-request-id"], "server-id")

    def test_sse_error_still_records_remaining_body(self):
        raw = b'event: error\ndata: {"message":"credential-test"}\n\n:trailer\n\n'
        for name, module in (("common", response_log), ("standalone", standalone)):
            with self.subTest(client=name):
                response = module.capture_response(
                    response_for(raw),
                    name,
                    request_log.REQUEST_LOG_PATH,
                    request_log.append_record,
                )
                with self.assertRaises(RuntimeError) as caught, response:
                    list(stream.events(response, secrets=("credential-test",)))
                self.assertNotIn("credential-test", str(caught.exception))
                self.assertEqual(
                    (self.folder / f"run-sse-response-{name}.body").read_bytes(), raw
                )
                self.assertTrue(self.index()[-1]["complete"])

    def test_buffered_http_error_is_saved_without_consuming_it_again(self):
        response = response_for(b"", 400)
        response._content = b'{"detail":"private-test"}'
        response._content_consumed = True
        with (
            patch.object(stream.requests, "request", return_value=response),
            self.assertRaisesRegex(RuntimeError, "HTTP 400"),
        ):
            stream.request("POST", "https://example.com", "/run_sse", {}, json={})
        end = self.index()[-1]
        self.assertEqual(
            (self.folder / end["body_file"]).read_bytes(), response.content
        )
        request = json.loads(request_log.REQUEST_LOG_PATH.read_text())
        self.assertEqual(end["request_id"], request["request_id"])
        self.assertTrue(end["complete"])

    def test_streamed_json_can_be_read_again_without_duplicate_logging(self):
        raw = '{"detail":"中文错误"}'.encode()
        for name, module in (("common", response_log), ("standalone", standalone)):
            with self.subTest(client=name):
                response = module.capture_response(
                    response_for(raw, 400),
                    name,
                    request_log.REQUEST_LOG_PATH,
                    request_log.append_record,
                )
                with response:
                    self.assertEqual(response.json(), {"detail": "中文错误"})
                    self.assertEqual(response.json(), {"detail": "中文错误"})
                    self.assertEqual(b"".join(response.iter_content()), raw)
                self.assertEqual(
                    (self.folder / f"run-sse-response-{name}.body").read_bytes(), raw
                )

    def test_disconnect_keeps_partial_data_and_marks_incomplete(self):
        class BrokenBody(io.BytesIO):
            def read(self, size=-1):
                if self.tell() == len(self.getvalue()):
                    raise requests.ConnectionError("upstream disconnected")
                return super().read(size)

        for name, module in (("common", response_log), ("standalone", standalone)):
            with self.subTest(client=name):
                response = response_for(b"")
                response.raw = BrokenBody(b"data: partial\n")
                response = module.capture_response(
                    response,
                    name,
                    request_log.REQUEST_LOG_PATH,
                    request_log.append_record,
                )
                with self.assertRaises(requests.ConnectionError), response:
                    list(response.iter_content(chunk_size=2))
                end = self.index()[-1]
                self.assertFalse(end["complete"])
                self.assertIn("ConnectionError", end["error"])
                self.assertEqual(
                    (self.folder / end["body_file"]).read_bytes(), b"data: partial\n"
                )

    def test_auth_retry_records_both_error_and_success(self):
        app = stream.HarnessApp(
            {
                "Status": "Ready",
                "Endpoint": "https://example.com",
                "AuthorizerConfiguration": {"KeyAuth": {"ApiKey": "runtime-test"}},
            }
        )
        with (
            patch.object(
                stream.requests,
                "request",
                side_effect=[
                    response_for(b'{"detail":"unauthorized"}', 401),
                    response_for(b"data: [DONE]\n\n"),
                ],
            ),
            app.call("POST", "/run_sse", json={}, stream=True) as response,
        ):
            list(stream.events(response))
        ends = [record for record in self.index() if record["phase"] == "end"]
        self.assertEqual([record["status_code"] for record in ends], [401, 200])
        self.assertTrue(all(record["complete"] for record in ends))
        self.assertNotEqual(ends[0]["request_id"], ends[1]["request_id"])


if __name__ == "__main__":
    unittest.main()
