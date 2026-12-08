"""离线核验用户指定的 Payload 格式及两个 run_sse 入口。"""

import importlib.util
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import MagicMock, patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import config, configuration, stream, workflow


class AgentPayloadTests(unittest.TestCase):
    def test_complete_payload_retains_all_models_headers_and_versions(self):
        raw = yaml.safe_load(config.EXAMPLE_CONFIG_PATH.read_text())
        raw["agent"].update(
            {
                "version": "v1",
                "systemPrompt": "synthetic prompt",
                "soul": "synthetic soul",
                "model": [
                    {
                        "model": "model-one",
                        "modelBaseUrl": "https://example.com/v3",
                        "apiKey": "${TEST_MODEL_KEY}",
                        "apiKeyName": "test-key",
                    },
                    {
                        "model": "model-two",
                        "modelBaseUrl": "https://example.org/v3",
                        "apiKey": "",
                        "apiKeyName": "",
                    },
                ],
                "skills": [
                    {
                        "type": "external_skill_package",
                        "source": "public_url",
                        "url": "https://example.com/download?slug=test",
                        "version": "v1",
                    }
                ],
                "mcpServers": [
                    {
                        "name": "thinking",
                        "url": "https://example.com/mcp",
                        "headers": {
                            "Authorization": "Bearer ${TEST_MCP_KEY}",
                            "x-extra": "extra",
                        },
                        "protocol": "streamable_http",
                    },
                    {"name": "deepwiki", "url": "https://mcp.deepwiki.com/mcp"},
                ],
                "knowledge": [{"id": "synthetic-knowledge"}],
                "tools": [],
                "webSearch": False,
            }
        )
        with (
            patch.object(config, "_read_yaml", return_value=raw),
            patch.dict(
                "os.environ",
                {"TEST_MODEL_KEY": "model-secret", "TEST_MCP_KEY": "mcp-secret"},
            ),
        ):
            loaded = config.validated_config(require_credentials=False)
            adapted = configuration.configure_integrations(loaded, "direct")
            body = workflow.agent_configuration(adapted)
        self.assertEqual(set(body), {"Payload"})
        payload = body["Payload"]
        expected = deepcopy(raw["agent"])
        expected.pop("agent_loop")
        expected.pop("model_project_name")
        expected["model"][0]["apiKey"] = "model-secret"
        expected["mcpServers"][0]["headers"]["Authorization"] = "Bearer mcp-secret"
        expected["mcpServers"][1]["protocol"] = "streamable_http"
        self.assertEqual(payload, expected)
        current = deepcopy(body)
        current["Payload"]["model"][0]["effort"] = ""
        self.assertTrue(workflow.agent_configuration_matches(current, body))
        current["Payload"]["mcpServers"][0]["url"] = "https://example.org/mcp"
        self.assertFalse(workflow.agent_configuration_matches(current, body))

    def test_invalid_model_array_and_web_search_are_rejected(self):
        for changed in ({"model": []}, {"model": {}}, {"webSearch": "false"}):
            raw = yaml.safe_load(config.EXAMPLE_CONFIG_PATH.read_text())
            raw["agent"].update(changed)
            with (
                self.subTest(changed=changed),
                patch.object(config, "_read_yaml", return_value=raw),
                self.assertRaises((TypeError, RuntimeError)),
            ):
                config.validated_config(
                    require_credentials=False, require_model_key_name=False
                )

    def assert_message_payload(self, body):
        self.assertEqual(
            set(body), {"app_name", "user_id", "session_id", "new_message", "streaming"}
        )
        self.assertEqual(
            body["new_message"], {"role": "user", "parts": [{"text": "hello"}]}
        )

    def test_shared_run_sse_sends_only_message_and_session(self):
        app = stream.HarnessApp(
            {
                "Status": "Ready",
                "Endpoint": "https://example.com",
                "AuthorizerConfiguration": {"KeyAuth": {"ApiKey": "test-runtime"}},
            }
        )
        response = MagicMock()
        response.headers = {"Content-Type": "text/event-stream"}
        response.iter_lines.return_value = iter(
            [b'data: {"content":{"parts":[{"text":"ok"}]}}', b""]
        )
        with patch.object(app, "call") as call, patch.object(stream, "show"):
            call.return_value.__enter__.return_value = response
            app.run_sse({"app_name": "app", "user_id": "user", "id": "s"}, "hello")
        self.assert_message_payload(call.call_args.kwargs["json"])

    def test_standalone_run_sse_ignores_local_capabilities(self):
        folder = Path(__file__).resolve().parents[1] / "01_direct_mode/run-sse"
        with patch.object(sys, "path", [str(folder), *sys.path]):
            spec = importlib.util.spec_from_file_location(
                "standalone_payload", folder / "run.py"
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        client = MagicMock(key="runtime-secret")
        response = client.call.return_value.__enter__.return_value
        response.headers = {"Content-Type": "text/event-stream"}
        response.iter_lines.return_value = iter(
            [b'data: {"content":{"parts":[{"text":"ok"}]}}', b""]
        )
        raw = {
            "agent": {
                "mcpServers": [{"url": "https://example.com/mcp"}],
                "mcp_servers": [{"endpoint": "https://example.org/mcp"}],
            }
        }
        with patch("builtins.print"):
            module.run_sse(
                client, {"app_name": "app", "user_id": "user", "id": "s"}, raw, "hello"
            )
        self.assert_message_payload(client.call.call_args.kwargs["json"])
