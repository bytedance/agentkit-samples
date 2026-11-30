"""Deployment 的 Agent 字段和项目签名边界离线回归。"""

from __future__ import annotations

import json
import secrets
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from clients import TopClient, PROJECT_ACTIONS
from run import Sample


class ContractTests(unittest.TestCase):
    """覆盖真实案例方法生成的请求，避免旧字段被模拟服务误接受。"""

    def test_cloud_deployment_uses_agent_contract_and_pins_version(self):
        sample = object.__new__(Sample)
        sample.cfg = {
            "deployment": {"name_prefix": "test", "user_prompt": "echo {marker}"},
            "model": {"ark_api_key_name": "model-key"},
        }
        sample.state = {
            "suffix": "test",
            "resources": {
                "harness": {"id": "agent-test", "version": 7},
                "environment": {"id": "env-test"},
                "runtime": {"id": "r-test"},
            },
        }
        sample.create = Mock()
        sample.persist = Mock()
        sample.create_deployment()
        body = sample.create.call_args.args[2]
        self.assertEqual(body["AgentID"], "agent-test")
        self.assertEqual(body["AgentVersion"], 7)
        self.assertNotIn("HarnessId", body)
        self.assertNotIn("HarnessVersion", body)
        self.assertEqual(body["RuntimeId"], "r-test")
        self.assertIn(
            "DEPLOYMENT_CLOUD_OK_test", body["InitialEvents"][0]["content"][0]["text"]
        )

    def test_only_create_and_list_receive_project_before_signing(self):
        cfg = {
            "access_key": secrets.token_hex(16),
            "secret_key": secrets.token_hex(16),
            "region": "cn-beijing",
            "host": "example.com",
            "project_name": "project-test",
        }
        client = TopClient(cfg)
        response = Mock(status_code=200)
        response.json.return_value = {"Result": {"DeploymentId": "dep-test"}}
        with patch("clients.requests.post") as post:
            post.return_value.__enter__.return_value = response
            for action in (
                "CreateDeployment",
                "ListDeployments",
                "ListDeploymentRuns",
                "GetDeployment",
                "GetDeploymentRun",
                "UpdateDeployment",
                "ArchiveDeployment",
                "PauseDeployment",
                "UnpauseDeployment",
                "RunDeployment",
            ):
                client.call(action, {"ClientToken": secrets.token_hex(16)})
                body = json.loads(post.call_args.kwargs["data"])
                if action in PROJECT_ACTIONS:
                    self.assertEqual(body["ProjectName"], "project-test")
                else:
                    self.assertNotIn("ProjectName", body)
                self.assertNotIn("WorkspaceId", body)
                self.assertIn("Authorization", post.call_args.kwargs["headers"])

    def test_project_conflicts_fail_before_transport(self):
        client = TopClient({"project_name": "project-test"})
        with patch("clients.requests.post") as post:
            for body in ({"ProjectName": "project-other"}, {"ProjectName": None}):
                with self.assertRaises((ValueError, TypeError)):
                    client.call("CreateDeployment", body)
            post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
