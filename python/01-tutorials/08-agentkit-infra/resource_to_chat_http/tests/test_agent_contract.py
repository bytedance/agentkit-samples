"""验证 Agent 控制面响应与 Direct Harness App 绑定之间的协议边界。"""

import contextlib
from dataclasses import replace
import io
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
import uuid
from unittest.mock import MagicMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "agent_infra"))
from common import sample, workflow
from common.clients import ControlConfig, TopClient
from common.config import EnvironmentConfig, ExampleConfig


class AgentContractTests(unittest.TestCase):
    def test_legacy_workspace_scope_migrates_but_changed_project_is_rejected(self):
        """兼容同一 Workspace 的旧 scope，禁止跨项目复用旧资源状态。"""
        control = ControlConfig(
            "offline",
            "offline",
            "cn-beijing",
            "agentkit",
            "example.com",
            workspace_id="ws-test",
        )
        environment = EnvironmentConfig("Cloud", {}, {}, "", "", "", "")
        config = ExampleConfig(control, None, None, None, None, environment)
        client = TopClient(control)
        state = {
            "workspace_id": "ws-test",
            "control_scope": client.scope + "/workspace/ws-test",
            "resources": {},
        }
        with patch.object(sample, "save_state") as save:
            sample.restore_run_config(config, client, state)
        self.assertEqual(state["control_scope"], client.scope)
        save.assert_called_once_with(state)
        changed = replace(control, project_name="another-project")
        config = replace(config, control=changed)
        with (
            patch.object(sample, "save_state") as save,
            self.assertRaisesRegex(RuntimeError, "控制面地址或项目不一致"),
        ):
            sample.restore_run_config(config, TopClient(changed), state)
        save.assert_not_called()

    def test_agent_response_is_bound_using_harness_app_protocol(self):
        """核验 CreateAgent 的持久绑定及后续 Direct 会话发送的同一组身份。"""
        fixture_value = uuid.uuid4().hex
        state = {
            "names": {"harness": "agent-test"},
            "tokens": {"harness_create": "create-test"},
            "resources": {
                "runtime": {"id": "r-test", "status": "Ready"},
                "environment": {"id": "env-test", "status": "Active"},
            },
        }
        config = SimpleNamespace(
            harness=SimpleNamespace(
                model_id="model-test",
                model_base_url="https://example.com/v3",
                model_api_key_name="test-key-name",
                model_api_key=fixture_value,
                agent_loop="adk",
                system_prompt="test",
                tools=[],
                mcp_servers=[],
                skills=[],
            )
        )
        client = Mock()
        client.call.return_value = {
            "AgentID": "agent-test",
            "AgentVersion": 3,
            "Status": "Active",
            "RuntimeId": "r-test",
            "EnvironmentId": "env-test",
        }

        def record_resource(current, kind, value):
            current["resources"].setdefault(kind, {}).update(value)

        with (
            patch.object(workflow, "update_resource", side_effect=record_resource),
            patch.object(workflow, "report_resource"),
            patch.object(workflow, "emit"),
            patch.object(workflow, "wait_progress"),
            patch.object(sample, "save_state"),
        ):
            sample.create_resource_step(
                client, config, state, "create-harness", direct=True
            )
        self.assertEqual(client.call.call_args.args[0], "CreateAgent")
        request = client.call.call_args.args[1]
        self.assertEqual(request["RuntimeId"], "r-test")
        self.assertEqual(request["EnvironmentId"], "env-test")
        self.assertEqual(
            request["Model"],
            {
                "Id": "model-test",
                "BaseUrl": "https://example.com/v3",
                "ApiKeyName": "test-key-name",
                "ApiKey": fixture_value,
            },
        )
        self.assertEqual(state["resources"]["harness"]["id"], "agent-test")
        self.assertEqual(state["resources"]["harness"]["version"], 3)
        self.assertEqual(state["status"], "control_plane_ready")

        binding = {
            "agentId": "agent-test",
            "environmentId": "env-test",
            "agentVersion": 3,
        }
        app = MagicMock()
        apps_response = MagicMock(status_code=200)
        apps_response.json.return_value = ["harness_agent"]
        session_response = MagicMock(status_code=200)
        session_response.json.return_value = {"state": binding}
        app.call.side_effect = [
            contextlib.nullcontext(apps_response),
            contextlib.nullcontext(session_response),
        ]
        app.session_path.return_value = "/apps/harness_agent/users/test/sessions/test"
        with (
            patch.object(sample, "HarnessApp", return_value=app),
            patch.object(sample, "save_state"),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            sample.direct_session(client, state, "create-session", "")
        self.assertEqual(app.call.call_args.kwargs["json"], binding)
        self.assertNotIn("harnessId", app.call.call_args.kwargs["json"])
        self.assertNotIn("workspaceId", app.call.call_args.kwargs["json"])
        self.assertTrue(state["direct_session"]["ready"])

    def test_direct_runtime_can_be_created_before_agent(self):
        """Runtime 仅依赖就绪 Sandbox 和 SessionStore，创建后仍需完成 Agent。"""
        state = {
            "status": "creating",
            "resources": {
                "environment_resource": {
                    "id": "sandbox-test",
                    "status": "Ready",
                    "tool_id": "tool-test",
                },
                "session_store": {"id": "store-test", "status": "Ready"},
            },
        }
        client, config = Mock(), Mock()
        with (
            patch.object(sample, "create_runtime_template") as create,
            patch.object(sample, "save_state") as save,
        ):
            sample.create_resource_step(
                client, config, state, "create-runtime-template", direct=True
            )
        create.assert_called_once_with(
            client, state, config, "store-test", tool_id="tool-test"
        )
        self.assertEqual(state["status"], "creating")
        save.assert_not_called()

    def test_direct_agent_requires_ready_runtime_and_active_environment(self):
        """缺少或未就绪的绑定资源时，不得提交 CreateAgent。"""
        for runtime_status, environment_status, expected_step in (
            ("", "Active", "create-runtime-template"),
            ("Pending", "Active", "create-runtime-template"),
            ("Ready", "Pending", "create-environment"),
        ):
            with self.subTest(runtime=runtime_status, environment=environment_status):
                state = {
                    "resources": {
                        "runtime": {"id": "r-test", "status": runtime_status},
                        "environment": {"id": "env-test", "status": environment_status},
                    },
                }
                with (
                    patch.object(sample, "create_harness") as create,
                    self.assertRaisesRegex(RuntimeError, expected_step),
                ):
                    sample.create_resource_step(
                        Mock(), Mock(), state, "create-harness", direct=True
                    )
                create.assert_not_called()

    def test_resumed_direct_agent_binding_is_read_back_before_ready(self):
        """续跑必须核验远端绑定；拒绝旧未绑定 Agent 和其他 Runtime 的 Agent。"""
        for runtime_id in ("r-test", None, "r-other"):
            with self.subTest(runtime_id=runtime_id):
                state = {
                    "names": {"harness": "agent-test"},
                    "tokens": {"harness_create": "create-test"},
                    "status": "creating",
                    "resources": {
                        "harness": {"id": "agent-test", "status": "Active"},
                        "runtime": {"id": "r-test", "status": "Ready"},
                        "environment": {"id": "env-test", "status": "Active"},
                    },
                }
                client = Mock()
                client.call.return_value = {
                    "AgentID": "agent-test",
                    "Status": "Active",
                    "AgentVersion": 4,
                    "RuntimeId": runtime_id,
                    "EnvironmentId": "env-test",
                }
                with (
                    patch.object(workflow, "update_resource"),
                    patch.object(workflow, "report_resource"),
                    patch.object(sample, "save_state") as save,
                ):
                    if runtime_id == "r-test":
                        sample.create_resource_step(
                            client, Mock(), state, "create-harness", direct=True
                        )
                        self.assertEqual(state["status"], "control_plane_ready")
                        save.assert_called_once_with(state)
                    else:
                        with self.assertRaisesRegex(
                            RuntimeError, "绑定与本轮资源不一致"
                        ):
                            sample.create_resource_step(
                                client, Mock(), state, "create-harness", direct=True
                            )
                        self.assertEqual(state["status"], "creating")
                        save.assert_not_called()
                client.call.assert_called_once_with(
                    "GetAgent", {"AgentID": "agent-test"}
                )

    def test_queue_agent_creation_keeps_existing_dependencies(self):
        """Queue 的 Agent 创建继续只依赖 Active Environment。"""
        state = {
            "resources": {"environment": {"id": "env-test", "status": "Active"}},
        }
        client, config = Mock(), Mock()
        with patch.object(sample, "create_harness") as create:
            sample.create_resource_step(
                client, config, state, "create-harness", direct=False
            )
        create.assert_called_once_with(client, state, config)
