"""验证共享 Agent 模型配置及 Runtime 环境变量之间的边界。"""

from dataclasses import replace
from pathlib import Path
import sys
import unittest
import uuid
from unittest.mock import Mock, patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "agent_infra"))
from common import config as config_module, configuration, sample, workflow


class ModelConfigurationTests(unittest.TestCase):
    def setUp(self):
        """加载无真实凭据的共享模板，准备可核对的模型字段。"""
        self.raw = yaml.safe_load(
            config_module.EXAMPLE_CONFIG_PATH.read_text(encoding="utf-8")
        )
        self.fixture_value = uuid.uuid4().hex
        environment_reference = "${TEST_AGENT_MODEL_KEY}"
        self.raw["agent"]["model"].update(
            api_key=environment_reference, api_key_name="test-key-name"
        )
        with (
            patch.object(config_module, "_read_yaml", return_value=self.raw),
            patch.dict("os.environ", {"TEST_AGENT_MODEL_KEY": self.fixture_value}),
        ):
            self.config = config_module.validated_config(require_credentials=False)

    def test_credentials_only_enter_agent_model_in_all_modes(self):
        """三模式均发送 Agent 凭据，Runtime 默认与 Direct 覆盖路径均不注入。"""
        forbidden = {
            "MODEL_API_BASE",
            "MODEL_API_KEY",
            "MODEL_AGENT_API_BASE",
            "MODEL_AGENT_API_KEY",
            "MODEL_AGENT_API_KEY_NAME",
        }
        for mode in ("direct", "queue-selfhost", "queue-cloud"):
            with (
                self.subTest(mode=mode),
                patch.object(configuration, "_read_yaml", return_value=self.raw),
            ):
                config = configuration.configure_integrations(
                    self.config, mode, require_model_key=True
                )
                self.assertFalse(forbidden.intersection(config.runtime_template.envs))
                state = {
                    "names": {"harness": "test-agent", "runtime": "test-runtime"},
                    "tokens": {
                        "harness_create": "agent-token",
                        "runtime_create": "runtime-token",
                    },
                    "resources": {},
                }
                client = Mock()
                client.call.return_value = {
                    "AgentID": "test-agent",
                    "Status": "Active",
                }
                with (
                    patch.object(workflow, "update_resource"),
                    patch.object(workflow, "report_resource"),
                    patch.object(workflow, "wait_progress"),
                ):
                    workflow.create_harness(client, state, config)
                model = client.call.call_args.args[1]["Model"]
                self.assertEqual(model["BaseUrl"], config.model_base_url)
                self.assertEqual(model["ApiKeyName"], "test-key-name")
                self.assertEqual(model["ApiKey"], self.fixture_value)
                client.call.return_value = {"RuntimeId": "test-runtime"}
                with (
                    patch.object(
                        workflow,
                        "ensure_runtime_role",
                        return_value=("test-role", True),
                    ),
                    patch.object(workflow, "update_resource"),
                    patch.object(workflow, "emit"),
                    patch.object(workflow, "wait_progress"),
                ):
                    workflow._submit_runtime_template(
                        client,
                        state,
                        config,
                        "test-store",
                        tool_id="test-tool" if mode == "direct" else "",
                        json_output=False,
                    )
                envs = client.call.call_args.args[1].get("Envs", {})
                self.assertFalse(forbidden.intersection(envs))
                self.assertNotIn(self.fixture_value, envs.values())

    def test_direct_mcp_and_skills_keep_runtime_configuration(self):
        """保留 Direct 的 MCP、Skill 和其他 Runtime 设置。"""
        config = replace(
            self.config,
            harness=replace(
                self.config.harness,
                mcp_servers=[{"name": "docs", "endpoint": "https://example.com/mcp"}],
                skills=["sample-skill"],
            ),
            runtime_template=replace(
                self.config.runtime_template, envs={"CUSTOM_SETTING": "keep"}
            ),
        )
        with patch.object(configuration, "_read_yaml", return_value=self.raw):
            configured = configuration.configure_integrations(config, "direct")
        envs = configured.runtime_template.envs
        self.assertIn("https://example.com/mcp", envs["MCP_SERVERS"])
        self.assertEqual(envs["SKILLS"], "sample-skill")
        self.assertEqual(envs["CUSTOM_SETTING"], "keep")

    def test_runtime_model_credentials_cannot_override_agent(self):
        """Runtime 中重复设置地址或凭据时，在创建资源前拒绝。"""
        for name in (
            "MODEL_API_BASE",
            "MODEL_API_KEY",
            "MODEL_AGENT_API_BASE",
            "MODEL_AGENT_API_KEY",
            "MODEL_AGENT_API_KEY_NAME",
        ):
            config = replace(
                self.config,
                runtime_template=replace(
                    self.config.runtime_template, envs={name: "test"}
                ),
            )
            with (
                self.subTest(name=name),
                patch.object(configuration, "_read_yaml", return_value=self.raw),
                self.assertRaisesRegex(RuntimeError, "移到 agent"),
            ):
                configuration.configure_integrations(config, "direct")

    def test_empty_credentials_are_omitted_and_key_repr_is_hidden(self):
        """可选凭据为空时不发送，配置对象的 repr 不输出明文 Key。"""
        self.assertNotIn(self.fixture_value, repr(self.config))
        config = replace(
            self.config,
            harness=replace(
                self.config.harness, model_api_key="", model_api_key_name=""
            ),
        )
        client = Mock()
        client.call.return_value = {"AgentID": "test-agent", "Status": "Active"}
        state = {
            "names": {"harness": "test-agent"},
            "tokens": {"harness_create": "test-token"},
            "resources": {},
        }
        with (
            patch.object(workflow, "update_resource"),
            patch.object(workflow, "report_resource"),
            patch.object(workflow, "wait_progress"),
        ):
            workflow.create_harness(client, state, config)
        self.assertEqual(
            client.call.call_args.args[1]["Model"],
            {"Id": config.model_id, "BaseUrl": config.model_base_url},
        )

    def test_legacy_yaml_section_is_rejected(self):
        """配置必须使用 agent，避免旧 harness 配置被静默忽略。"""
        self.raw["harness"] = self.raw.pop("agent")
        with (
            patch.object(config_module, "_read_yaml", return_value=self.raw),
            self.assertRaisesRegex(TypeError, "agent must be a YAML mapping"),
        ):
            config_module.validated_config(require_credentials=False)

    def test_update_agent_uses_yaml_fields_and_current_remote_version(self):
        """使用远端版本更新所有可写字段，保存新版本并保留会话和资源绑定。"""
        session_fixture = {"id": uuid.uuid4().hex, "ready": True}
        config = replace(
            self.config,
            harness=replace(
                self.config.harness,
                system_prompt="updated prompt",
                tools=[],
                skills=["sample-skill"],
                mcp_servers=[{"name": "docs", "endpoint": "https://example.com/mcp"}],
            ),
        )
        state = {
            "resources": {
                "harness": {
                    "id": "test-agent",
                    "version": 1,
                    "runtime_id": "test-runtime",
                },
            },
            "direct_session": dict(session_fixture),
        }
        client = Mock()
        client.call.side_effect = [
            {
                "AgentID": "test-agent",
                "Status": "Active",
                "AgentVersion": 4,
                "AgentLoop": "adk",
            },
            {"AgentID": "test-agent", "Status": "Active", "AgentVersion": 5},
        ]
        with patch("common.state.save_state"):
            workflow.update_agent(client, state, config)
        action, body = client.call.call_args.args
        self.assertEqual(action, "UpdateAgent")
        self.assertEqual(body["AgentVersion"], 4)
        self.assertEqual(body["System"], "updated prompt")
        self.assertEqual(body["Tools"], [])
        self.assertEqual(body["Skills"], ["sample-skill"])
        self.assertEqual(body["McpServers"], config.harness.mcp_servers)
        self.assertEqual(body["Model"]["ApiKey"], self.fixture_value)
        self.assertEqual(
            set(body),
            {
                "AgentID",
                "AgentVersion",
                "ClientToken",
                "Model",
                "System",
                "Tools",
                "Skills",
                "McpServers",
            },
        )
        self.assertEqual(state["resources"]["harness"]["version"], 5)
        self.assertEqual(state["resources"]["harness"]["runtime_id"], "test-runtime")
        self.assertEqual(state["direct_session"], session_fixture)

    def test_update_agent_rejects_immutable_loop_change_and_missing_resource(self):
        """无 Agent 或修改创建时字段时，不提交更新。"""
        for resource in ({}, {"id": "test-agent"}):
            client = Mock()
            client.call.return_value = {
                "AgentID": "test-agent",
                "Status": "Active",
                "AgentVersion": 4,
                "AgentLoop": "codex",
            }
            with self.subTest(resource=resource), self.assertRaises(RuntimeError):
                workflow.update_agent(
                    client, {"resources": {"harness": resource}}, self.config
                )
            self.assertNotIn(
                "UpdateAgent", [call.args[0] for call in client.call.call_args_list]
            )

    def test_update_conflict_does_not_advance_local_version(self):
        """并发修改导致更新失败时，保留本地版本并向用户报告错误。"""
        state = {"resources": {"harness": {"id": "test-agent", "version": 2}}}
        client = Mock()
        client.call.side_effect = [
            {
                "AgentID": "test-agent",
                "Status": "Active",
                "AgentVersion": 4,
                "AgentLoop": "adk",
            },
            RuntimeError("RevisionConflict"),
        ]
        with (
            patch.object(workflow, "update_resource") as update,
            self.assertRaisesRegex(RuntimeError, "RevisionConflict"),
        ):
            workflow.update_agent(client, state, self.config)
        update.assert_not_called()
        self.assertEqual(state["resources"]["harness"]["version"], 2)

    def test_update_cli_preserves_yaml_mcp_and_skills(self):
        """更新命令直接使用 YAML Agent 配置，不经过清空 MCP/Skill 的部署适配。"""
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
            patch.object(sample, "configure_integrations") as adapt,
            patch.object(sample, "TopClient", return_value=Mock()),
            patch.object(sample, "load_state", return_value=state),
            patch.object(sample, "restore_run_config", return_value=self.config),
            patch.object(sample, "update_agent") as update,
            patch.object(sys, "argv", ["run.py", "update-agent"]),
        ):
            sample.execute("direct")
        adapt.assert_not_called()
        self.assertIs(update.call_args.args[2], self.config)
