"""核验 Agent Payload 持久化及对话不注入 MCP。"""

import sys
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import config as config_module
from common import configuration, sample, workflow


class AgentIntegrationTests(unittest.TestCase):
    def setUp(self):
        """加载公开模板，使用合成服务与技能配置构造隔离测试数据。"""
        raw = yaml.safe_load(config_module.EXAMPLE_CONFIG_PATH.read_text())
        raw["agent"]["model"][0]["apiKeyName"] = "test-model-key"
        with patch.object(config_module, "_read_yaml", return_value=raw):
            config = config_module.validated_config(require_credentials=False)
        self.raw = raw
        self.config = replace(
            config,
            harness=replace(
                config.harness,
                mcp_servers=[
                    {
                        "name": "docs",
                        "endpoint": "https://example.com/mcp",
                        "api_key": "${TEST_MCP_KEY}",
                        "api_key_header": "x-auth-key",
                        "api_key_bearer": False,
                    }
                ],
                skills=[
                    {
                        "type": "external_skill_package",
                        "source": "public_url",
                        "url": "https://example.com/skill.zip",
                    }
                ],
            ),
            runtime_template=replace(
                config.runtime_template, envs={"CUSTOM_SETTING": "keep"}
            ),
        )
        self.env_patch = patch.dict(
            "os.environ", {"TEST_MCP_KEY": "synthetic-test-key"}
        )
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

    def test_all_modes_keep_integrations_on_agent(self):
        """所有模式都保存 MCP 和 Skill，不通过 Runtime 环境变量传递。"""
        for mode in ("direct", "queue-selfhost", "queue-cloud"):
            with self.subTest(mode=mode):
                configured = configuration.configure_integrations(self.config, mode)
                payload = workflow.agent_configuration(configured)["Payload"]
                self.assertEqual(payload["mcpServers"][0]["name"], "docs")
                self.assertEqual(
                    payload["mcpServers"][0]["headers"],
                    {"x-auth-key": "synthetic-test-key"},
                )
                self.assertEqual(payload["skills"][0]["type"], "external_skill_package")
                self.assertEqual(
                    configured.runtime_template.envs["CUSTOM_SETTING"], "keep"
                )
                self.assertNotIn("MCP_SERVERS", configured.runtime_template.envs)
                self.assertNotIn("SKILLS", configured.runtime_template.envs)
                self.assertNotIn(
                    "synthetic-test-key", configured.runtime_template.envs.values()
                )

    def test_create_and_update_send_identical_integrations(self):
        """通过真实工作流入口核验创建和更新使用同样的规范字段。"""
        client = Mock()
        client.call.return_value = {
            "AgentID": "a-test",
            "Status": "Active",
            "AgentVersion": 1,
        }
        state = {
            "names": {"harness": "test"},
            "tokens": {"harness_create": "test-token"},
            "resources": {},
        }
        with (
            patch.object(workflow, "update_resource"),
            patch.object(workflow, "report_resource"),
            patch.object(workflow, "wait_progress"),
        ):
            workflow.create_harness(client, state, self.config)
        created = client.call.call_args.args[1]
        client.call.side_effect = [
            {
                "AgentID": "a-test",
                "Status": "Active",
                "AgentVersion": 3,
                "AgentLoop": "adk",
            },
            {"AgentID": "a-test", "Status": "Active", "AgentVersion": 4},
        ]
        state = {
            "resources": {
                "harness": {"id": "a-test", "version": 1, "runtime_id": "r-test"},
                "runtime": {
                    "id": "r-test",
                    "version": 7,
                    "envs": {"CUSTOM_SETTING": "keep"},
                },
            },
            "direct_session": {"id": "session-old", "ready": True},
        }
        before = deepcopy(state)
        with patch("common.state.save_state"):
            workflow.update_agent(client, state, self.config)
        updated = client.call.call_args.args[1]
        for key in ("Payload",):
            self.assertEqual(created[key], updated[key])
        self.assertNotIn("McpServers", created)
        self.assertNotIn("McpServers", updated)
        self.assertEqual(
            updated["Payload"]["skills"][0]["type"], "external_skill_package"
        )
        self.assertEqual(state["resources"]["runtime"], before["resources"]["runtime"])
        self.assertEqual(state["direct_session"], before["direct_session"])
        self.assertEqual(state["resources"]["harness"]["runtime_id"], "r-test")
        self.assertEqual(state["resources"]["harness"]["version"], 4)
        self.assertEqual(
            [call.args[0] for call in client.call.call_args_list],
            ["CreateAgent", "GetAgent", "UpdateAgent"],
        )
        self.assertNotIn("RuntimeId", updated)
        self.assertNotIn("Envs", updated)

    def test_empty_arrays_clear_agent_integrations(self):
        """显式清空 MCP 与 Skill 时，请求携带空数组，Runtime 参数不进入请求。"""
        config = replace(
            self.config, harness=replace(self.config.harness, mcp_servers=[], skills=[])
        )
        body = workflow.agent_configuration(config)
        self.assertEqual(body["Payload"]["mcpServers"], [])
        self.assertEqual(body["Payload"]["skills"], [])
        self.assertNotIn("Runtime", body)
        self.assertNotIn("Envs", body)

    def test_run_sse_uses_agent_snapshot_without_override(self):
        """普通对话不传 MCP；模型、Skill 和 MCP 均从绑定的 Agent 读取。"""
        client, app = Mock(), MagicMock()
        client.call.return_value = {"RuntimeId": "r-test"}
        state = {
            "resources": {"runtime": {"id": "r-test"}},
            "direct_session": {"id": "session-old", "ready": True},
        }
        with patch.object(sample, "HarnessApp", return_value=app):
            sample.direct_session(client, state, "run-sse", "hello", config=self.config)
        self.assertNotIn("harness", app.run_sse.call_args.kwargs)
        self.assertNotIn("mcpServers", app.run_sse.call_args.kwargs)

    def test_run_sse_empty_mcp_does_not_send_override(self):
        """YAML MCP 为空也不注入请求参数。"""
        client, app = Mock(), MagicMock()
        state = {
            "resources": {"runtime": {"id": "r-test"}},
            "direct_session": {"id": "s", "ready": True},
        }
        config = replace(
            self.config, harness=replace(self.config.harness, mcp_servers=[])
        )
        with patch.object(sample, "HarnessApp", return_value=app):
            sample.direct_session(client, state, "run-sse", "hello", config=config)
        self.assertNotIn("harness", app.run_sse.call_args.kwargs)

    def test_create_session_accepts_agent_with_mcp(self):
        """新会话按指定 Agent 版本绑定，不因配置 MCP 而拒绝创建。"""
        client, app = Mock(), MagicMock()
        client.call.return_value = {"RuntimeId": "r-test"}
        response = app.call.return_value.__enter__.return_value
        response.status_code = 200
        response.json.side_effect = [
            ["harness_agent"],
            {
                "state": {
                    "agentId": "a-test",
                    "agentVersion": 1,
                    "environmentId": "e-test",
                }
            },
        ]
        state = self.bound_test_state()
        state.pop("direct_session")
        with (
            patch.object(sample, "HarnessApp", return_value=app),
            patch.object(sample, "save_state"),
        ):
            sample.direct_session(
                client, state, "create-session", "", config=self.config
            )
        self.assertTrue(state["direct_session"]["ready"])
        self.assertEqual(app.call.call_args.kwargs["json"]["agentVersion"], 1)

    def test_queue_preserves_payload_mcp(self):
        """Queue 也通过 Agent Payload 保存 MCP。"""
        configured = configuration.configure_integrations(self.config, "queue-cloud")
        self.assertEqual(
            workflow.agent_configuration(configured)["Payload"]["mcpServers"][0][
                "name"
            ],
            "docs",
        )

    def test_deleted_session_can_be_replaced_with_new_agent_version(self):
        """只删除会话后可直接新建，沿用 Runtime 并绑定更新后的 Agent 版本。"""
        client, app = Mock(), MagicMock()
        client.call.return_value = {"RuntimeId": "r-test"}
        response = app.call.return_value.__enter__.return_value
        response.status_code = 200
        response.json.side_effect = [
            ["harness_agent"],
            {
                "state": {
                    "agentId": "a-test",
                    "environmentId": "e-test",
                    "agentVersion": 2,
                }
            },
        ]
        state = {
            "resources": {
                "runtime": {"id": "r-test", "status": "Ready"},
                "environment": {"id": "e-test", "status": "Active"},
                "harness": {"id": "a-test", "status": "Active", "version": 2},
            },
            "direct_session": {"id": "old", "ready": False, "deleted": True},
        }
        before = deepcopy(state["resources"])
        with (
            patch.object(sample, "HarnessApp", return_value=app),
            patch.object(sample, "save_state"),
        ):
            sample.direct_session(
                client, state, "create-session", "", config=self.config
            )
        self.assertNotEqual(state["direct_session"]["id"], "old")
        self.assertTrue(state["direct_session"]["ready"])
        self.assertEqual(state["resources"], before)
        self.assertEqual(app.call.call_args.kwargs["json"]["agentVersion"], 2)

    def test_update_cli_uses_shared_validation(self):
        """更新命令与创建共用转换入口，不再跳过配置验证。"""
        state = {"sample_mode": "direct", "resources": {}, "cleaned": False}
        with (
            patch.object(
                sample,
                "configure_paths",
                return_value=config_module.EXAMPLE_CONFIG_PATH,
            ),
            patch.object(
                sample, "state_path", return_value=config_module.EXAMPLE_CONFIG_PATH
            ),
            patch.object(sample, "validated_config", return_value=self.config),
            patch.object(
                sample, "configure_integrations", return_value=self.config
            ) as adapt,
            patch.object(sample, "TopClient", return_value=Mock()),
            patch.object(sample, "load_state", return_value=state),
            patch.object(sample, "restore_run_config", return_value=self.config),
            patch.object(sample, "update_agent") as update,
            patch.object(sys, "argv", ["run.py", "update-agent"]),
        ):
            sample.execute("direct")
        adapt.assert_called_once()
        update.assert_called_once()

    def bound_test_state(self):
        return {
            "resources": {
                "runtime": {"id": "r-test", "status": "Ready"},
                "environment": {"id": "e-test", "status": "Active"},
                "harness": {"id": "a-test", "status": "Active", "version": 1},
            },
            "direct_session": {"id": "original", "ready": True},
        }

    def mock_bound_mcp(self, client, app):
        client.call.side_effect = [
            {
                "Payload": {
                    "mcpServers": [{"name": "docs", "url": "https://example.com/mcp"}]
                }
            },
            {"RuntimeId": "r-test"},
        ]
        app.call.return_value.__enter__.return_value.json.return_value = {
            "state": {"agentId": "a-test", "agentVersion": 1, "environmentId": "e-test"}
        }

    def test_mcp_test_uses_bound_session_and_preserves_resources(self):
        """独立测试绑定 Agent 版本，不通过运行请求注入 MCP，清理临时会话。"""
        client, app = Mock(), MagicMock()
        self.mock_bound_mcp(client, app)

        def stream(*args, on_event, **kwargs):
            on_event(
                {"content": {"parts": [{"functionCall": {"name": "mcp_1_verify"}}]}}
            )
            on_event(
                {
                    "content": {
                        "parts": [
                            {
                                "functionResponse": {
                                    "name": "mcp_1_verify",
                                    "response": {"isError": False},
                                }
                            }
                        ]
                    }
                }
            )

        app.run_sse.side_effect = stream
        state = self.bound_test_state()
        before = deepcopy(state)
        with patch.object(sample, "HarnessApp", return_value=app):
            sample.direct_mcp_test(client, state, self.config, "call the tool")
        post = app.call.call_args_list[0]
        self.assertEqual(post.args[0], "POST")
        self.assertEqual(
            post.kwargs["json"],
            {"agentId": "a-test", "agentVersion": 1, "environmentId": "e-test"},
        )
        self.assertNotIn("harness", app.run_sse.call_args.kwargs)
        self.assertEqual(state, before)
        self.assertEqual(
            [call.args[0] for call in client.call.call_args_list],
            ["GetAgent", "GetRuntime"],
        )
        self.assertEqual(app.call.call_args.args[0], "DELETE")

    def test_mcp_test_cleans_up_after_sse_failure(self):
        client, app = Mock(), MagicMock()
        self.mock_bound_mcp(client, app)
        app.run_sse.side_effect = RuntimeError("MCP rejected")
        with (
            patch.object(sample, "HarnessApp", return_value=app),
            self.assertRaisesRegex(RuntimeError, "MCP rejected"),
        ):
            sample.direct_mcp_test(client, self.bound_test_state(), self.config, "call")
        self.assertEqual(app.call.call_args.args[0], "DELETE")

    def test_mcp_test_requires_saved_mcp(self):
        client, app = Mock(), MagicMock()
        client.call.return_value = {"Payload": {"mcpServers": []}}
        with (
            patch.object(sample, "HarnessApp", return_value=app),
            self.assertRaisesRegex(RuntimeError, "至少一个 MCP"),
        ):
            sample.direct_mcp_test(client, self.bound_test_state(), self.config, "call")
        app.call.assert_not_called()

    def test_mcp_test_requires_actual_tool_events(self):
        client, app = Mock(), MagicMock()
        self.mock_bound_mcp(client, app)
        with (
            patch.object(sample, "HarnessApp", return_value=app),
            self.assertRaisesRegex(RuntimeError, "真实调用"),
        ):
            sample.direct_mcp_test(
                client, self.bound_test_state(), self.config, "just answer"
            )
        self.assertEqual(app.call.call_args.args[0], "DELETE")

    def test_mcp_test_rejects_wrong_binding(self):
        client, app = Mock(), MagicMock()
        self.mock_bound_mcp(client, app)
        app.call.return_value.__enter__.return_value.json.return_value = {
            "state": {"agentId": "a-other"}
        }
        with (
            patch.object(sample, "HarnessApp", return_value=app),
            self.assertRaisesRegex(RuntimeError, "未绑定指定"),
        ):
            sample.direct_mcp_test(client, self.bound_test_state(), self.config, "call")
        app.run_sse.assert_not_called()
        self.assertEqual(app.call.call_args.args[0], "DELETE")

    def test_mcp_test_cli_does_not_require_formal_session(self):
        """Direct 测试命令可在正式会话尚未创建时运行，并使用工具测试提示词。"""
        state = {
            "sample_mode": "direct",
            "status": "control_plane_ready",
            "resources": {"runtime": {"id": "r-test", "status": "Ready"}},
        }
        with (
            patch.object(
                sample,
                "configure_paths",
                return_value=config_module.EXAMPLE_CONFIG_PATH,
            ),
            patch.object(
                sample, "state_path", return_value=config_module.EXAMPLE_CONFIG_PATH
            ),
            patch.object(sample, "validated_config", return_value=self.config),
            patch.object(sample, "configure_integrations", return_value=self.config),
            patch.object(sample, "TopClient", return_value=Mock()),
            patch.object(sample, "load_state", return_value=state),
            patch.object(sample, "restore_run_config", return_value=self.config),
            patch.object(sample, "direct_mcp_test") as exercise,
            patch.object(sample, "direct_session") as formal,
            patch.object(sys, "argv", ["run.py", "test-mcp"]),
        ):
            sample.execute("direct")
        exercise.assert_called_once()
        self.assertIn("实际调用", exercise.call_args.args[3])
        formal.assert_not_called()

    def test_platform_mcp_and_versioned_skill_references(self):
        """平台服务 ID 与固定版本 Skill 以 Agent 对象传入，不转成字符串。"""
        servers = configuration._mcp_servers(
            [{"Type": "custom", "MCPServiceId": "m-test"}]
        )
        self.assertEqual(servers, [{"type": "custom", "mcpServiceId": "m-test"}])
        skills = configuration._skills(
            [
                {"type": "custom", "skill_id": "ss-example/s-example", "version": "3"},
                {"Type": "anthropic", "SkillId": "xlsx"},
            ]
        )
        self.assertEqual(
            skills[0],
            {"type": "custom", "skillId": "ss-example/s-example", "version": "3"},
        )
        self.assertEqual(skills[1], {"type": "anthropic", "skillId": "xlsx"})

    def test_old_skill_strings_require_migration(self):
        """旧 Runtime 字符串格式必须显式迁移，避免悄悄跳过用户配置。"""
        for entry in ("hub-skill", "ss-example:s-example"):
            with (
                self.subTest(entry=entry),
                self.assertRaisesRegex(RuntimeError, "Agent Skill"),
            ):
                configuration._skills([entry])

    def test_invalid_qualified_skill_versions_are_rejected(self):
        """完整技能引用不允许缺少版本、latest 或错误的引用格式。"""
        for entry in (
            {"Type": "custom", "SkillId": "ss-example/s-example"},
            {"Type": "custom", "SkillId": "ss-example/s-example", "Version": "latest"},
            {"Type": "custom", "SkillId": "ss-example/s-example/extra", "Version": "3"},
        ):
            with self.subTest(entry=entry), self.assertRaises(RuntimeError):
                configuration._skills([entry])

    def test_invalid_mcp_configuration_is_rejected(self):
        """拒绝重复名称、非法鉴权头、混合平台引用和 URL，以及冲突拼写。"""
        for servers in (
            [{"name": "docs", "endpoint": "https://example.com/mcp"}] * 2,
            [
                {
                    "name": "docs",
                    "endpoint": "https://example.com/mcp",
                    "api_key_header": "bad\nheader",
                }
            ],
            [{"MCPServiceId": "m-test", "endpoint": "https://example.com/mcp"}],
            [{"Name": "docs", "name": "other", "Url": "https://example.com/mcp"}],
        ):
            with self.subTest(servers=servers), self.assertRaises(RuntimeError):
                configuration._mcp_servers(servers)

    def test_conflicting_runtime_integrations_are_rejected(self):
        """旧 Runtime 能力配置显式报错，不能成为 Agent 配置的旁路来源。"""
        for name in ("MCP_SERVERS", "MCP_TOOLSET_ID", "SKILLS"):
            config = replace(
                self.config,
                runtime_template=replace(
                    self.config.runtime_template, envs={name: "old"}
                ),
            )
            with (
                patch.object(config_module, "_read_yaml", return_value=self.raw),
                self.assertRaisesRegex(RuntimeError, "移到 agent"),
            ):
                configuration.configure_integrations(config, "direct")


if __name__ == "__main__":
    unittest.main()
