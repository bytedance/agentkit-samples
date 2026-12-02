"""验证 Agent 控制面响应与 Direct Harness App 绑定之间的协议边界。"""

import contextlib
from dataclasses import replace
import io
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "agent_infra"))
from common import sample, workflow
from common.clients import ControlConfig, TopClient
from common.config import EnvironmentConfig, ExampleConfig


class AgentContractTests(unittest.TestCase):
    def test_legacy_workspace_scope_migrates_but_changed_project_is_rejected(self):
        """兼容同一 Workspace 的旧 scope，禁止跨项目复用旧资源状态。"""
        control = ControlConfig(
            "offline", "offline", "cn-beijing", "agentkit", "example.com",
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
        """从 CreateAgent 返回值建本地状态，再核验 Direct 会话真实发送的绑定。"""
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
        }

        def record_resource(current, kind, value):
            current["resources"].setdefault(kind, {}).update(value)

        with (
            patch.object(workflow, "update_resource", side_effect=record_resource),
            patch.object(workflow, "report_resource"),
            patch.object(workflow, "emit"),
            patch.object(workflow, "wait_progress"),
        ):
            workflow.create_harness(client, state, config)
        self.assertEqual(client.call.call_args.args[0], "CreateAgent")
        self.assertEqual(state["resources"]["harness"]["id"], "agent-test")
        self.assertEqual(state["resources"]["harness"]["version"], 3)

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
