"""项目选择、按 ID 定位及真实签名传输边界的离线回归。"""

import sys
import json
import secrets
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _clients import ControlConfig, TopClient, project_body, PROJECT_ACTIONS


class ProjectTests(unittest.TestCase):
    def test_selector_conflicts_fail_before_transport(self):
        client = TopClient(
            ControlConfig(
                secrets.token_hex(16),
                secrets.token_hex(16),
                "cn-beijing",
                "agentkit",
                "example.com",
                project_name="p-1",
            )
        )
        with mock.patch("_clients.requests.post") as post:
            for body in [
                {"ProjectName": "p-2"},
                {"ProjectName": None},
                {"ProjectName": "p-1", "project_name": ""},
            ]:
                with self.assertRaises((ValueError, TypeError)):
                    client.call("CreateAgent", body)
            post.assert_not_called()

    def test_only_supported_actions_are_scoped_and_body_is_not_mutated(self):
        self.assertTrue(
            {"CreateAgent", "ListAgents", "CreateDeployment", "ListDeploymentRuns"}
            <= PROJECT_ACTIONS
        )
        self.assertFalse(any("HarnessSkill" in action for action in PROJECT_ACTIONS))
        for action in PROJECT_ACTIONS:
            self.assertEqual(project_body(action, {}, "p-1"), {"ProjectName": "p-1"})
        for action in [
            "CreateRoute",
            "CreateAPIKey",
            "CreateSessionStore",
            "UpdateHarness",
            "DeleteRuntime",
            "GetAgent",
            "GetEnvironmentResource",
            "GetDeploymentRun",
            "UpdateDeployment",
            "RunDeployment",
            "ListHarnessVersions",
            "ListAgentVersions",
        ]:
            self.assertEqual(project_body(action, {}, "p-1"), {})
        body = {"project_name": " p-1 ", "WorkspaceId": "ignored"}
        self.assertEqual(
            project_body("ListAgents", body, "p-1"), {"ProjectName": "p-1"}
        )
        self.assertEqual(body, {"project_name": " p-1 ", "WorkspaceId": "ignored"})

    def test_scope_and_signed_payload_include_project(self):
        cfg = ControlConfig(
            secrets.token_hex(16),
            secrets.token_hex(16),
            "cn-beijing",
            "agentkit",
            "example.com",
            project_name="p-1",
        )
        client = TopClient(cfg)
        self.assertTrue(client.scope.endswith("/project/p-1"))
        response = mock.Mock(status_code=200)
        response.json.return_value = {"Result": {"Items": [], "NextToken": None}}
        next_token = secrets.token_hex(16)
        with mock.patch("_clients.requests.post", return_value=response) as post:
            client.call("ListHarnesses", {"NextToken": next_token})
        payload = json.loads(post.call_args.kwargs["data"])
        self.assertEqual(len(payload), 2)
        self.assertIn("NextToken", payload)
        self.assertIn("ProjectName", payload)
        self.assertEqual(payload["NextToken"], next_token)
        self.assertEqual(payload["ProjectName"], "p-1")

    def test_id_operations_strip_legacy_and_project_selectors(self):
        body = {"AgentId": "a-test", "WorkspaceId": "ws-old", "project_name": "p-2"}
        self.assertEqual(project_body("GetAgent", body, "p-1"), {"AgentId": "a-test"})
        self.assertEqual(
            project_body("DeleteAgent", body, "p-1"), {"AgentId": "a-test"}
        )
        self.assertEqual(project_body("GetDevbox", body, "p-1"), body)

    def test_omitted_list_project_preserves_account_scope(self):
        self.assertEqual(project_body("ListAgents", {}), {})
        self.assertEqual(
            project_body("ListAgents", {"ProjectName": ""}), {"ProjectName": ""}
        )
