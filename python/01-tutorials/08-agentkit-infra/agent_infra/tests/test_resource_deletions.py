"""验证单独删除的依赖约束、终态确认和失败恢复。"""

import sys
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import deletions
from common.clients import HarnessInfraError


class ResourceDeletionTests(unittest.TestCase):
    def setUp(self):
        """仅使用测试资源 ID，并拦截状态文件写入。"""
        self.client = Mock()
        self.state = {
            "resources": {},
            "tokens": {
                name: f"test-{name}"
                for name in (
                    "harness_archive",
                    "runtime_delete",
                    "resource_delete",
                    "environment_delete",
                )
            },
        }
        self.writer = patch("common.state.save_state")
        self.writer.start()
        self.addCleanup(self.writer.stop)
        self.save = patch.object(deletions, "save_state")
        self.save.start()
        self.addCleanup(self.save.stop)

    def resource(self, key, status="Ready"):
        """登记一个由本轮创建的资源。"""
        self.state["resources"][key] = {
            "id": f"test-{key}",
            "status": status,
            "owned": True,
        }

    def missing(self, operation="GetRuntime"):
        """构造真实客户端可识别的不存在错误。"""
        return HarnessInfraError(
            operation, "ResourceNotFound", "not found", status_code=404
        )

    def test_agent_requires_session_deletion(self):
        self.resource("harness", "Active")
        self.state["direct_session"] = {"id": "test-session", "ready": True}
        with self.assertRaisesRegex(RuntimeError, "delete-session"):
            deletions.delete_resource(self.client, self.state, "delete-agent")
        self.client.call.assert_not_called()

    def test_runtime_requires_agent_deletion(self):
        self.resource("runtime")
        self.resource("harness", "Active")
        with self.assertRaisesRegex(RuntimeError, "delete-agent"):
            deletions.delete_resource(
                self.client, self.state, "delete-runtime-template"
            )
        self.client.call.assert_not_called()

    def test_store_requires_runtime_deletion(self):
        self.resource("session_store")
        self.resource("runtime")
        with self.assertRaisesRegex(RuntimeError, "delete-runtime-template"):
            deletions.delete_resource(self.client, self.state, "delete-session-store")
        self.client.call.assert_not_called()

    def test_environment_checks_dependencies_before_sandbox_delete(self):
        self.resource("environment", "Active")
        self.resource("environment_resource")
        self.resource("runtime")
        with self.assertRaisesRegex(RuntimeError, "delete-runtime-template"):
            deletions.delete_resource(self.client, self.state, "delete-environment")
        self.client.call.assert_not_called()

    def test_runtime_delete_waits_for_not_found_and_keeps_id(self):
        self.resource("runtime")
        self.client.call.side_effect = [{}, {"Status": "Deleting"}, self.missing()]
        with patch("common.workflow.time.sleep"):
            deletions.delete_resource(
                self.client, self.state, "delete-runtime-template"
            )
        self.assertEqual(self.client.call.call_count, 3)
        self.assertEqual(self.state["resources"]["runtime"]["status"], "deleted")
        self.assertEqual(self.state["resources"]["runtime"]["id"], "test-runtime")
        self.assertEqual(self.state["status"], "resource_deleted")

    def test_missing_resource_is_idempotent(self):
        self.resource("session_store")
        self.client.call.side_effect = [self.missing(), self.missing()]
        deletions.delete_resource(self.client, self.state, "delete-session-store")
        self.client.reset_mock()
        deletions.delete_resource(self.client, self.state, "delete-session-store")
        self.client.call.assert_not_called()

    def test_failure_keeps_state_and_concrete_error(self):
        self.resource("runtime")
        before = deepcopy(self.state)
        self.client.call.side_effect = HarnessInfraError(
            "DeleteRuntime",
            "AccessDenied",
            "role denied",
            status_code=403,
            request_id="test-request",
        )
        with self.assertRaisesRegex(HarnessInfraError, "role denied.*test-request"):
            deletions.delete_resource(
                self.client, self.state, "delete-runtime-template"
            )
        self.assertEqual(self.state, before)

    def test_agent_archive_is_confirmed(self):
        self.resource("harness", "Active")
        self.client.call.side_effect = [{}, {"Status": "Archived"}]
        deletions.delete_resource(self.client, self.state, "delete-agent")
        self.assertEqual(self.state["resources"]["harness"]["status"], "Archived")
        self.assertEqual(self.client.call.call_args.args[0], "GetAgent")

    def test_environment_retry_preserves_sandbox_progress(self):
        self.resource("environment", "Active")
        self.resource("environment_resource")
        self.client.call.side_effect = [
            {},
            {"Status": "Deleted"},
            HarnessInfraError(
                "DeleteEnvironment", "Conflict", "still in use", status_code=409
            ),
        ]
        with self.assertRaisesRegex(HarnessInfraError, "still in use"):
            deletions.delete_resource(self.client, self.state, "delete-environment")
        self.assertEqual(
            self.state["resources"]["environment_resource"]["status"], "Deleted"
        )
        self.assertEqual(self.state["resources"]["environment"]["status"], "Active")
        self.client.reset_mock()
        self.client.call.side_effect = [{}, self.missing()]
        deletions.delete_resource(self.client, self.state, "delete-environment")
        self.assertEqual(
            self.client.call.call_args_list[0].args[0], "DeleteEnvironment"
        )

    def test_reused_resource_cannot_be_deleted(self):
        self.resource("runtime")
        self.state["resources"]["runtime"]["owned"] = False
        with self.assertRaisesRegex(RuntimeError, "复用资源"):
            deletions.delete_resource(
                self.client, self.state, "delete-runtime-template"
            )
        self.client.call.assert_not_called()

    def test_absent_resource_does_not_call_api(self):
        deletions.delete_resource(self.client, self.state, "delete-agent")
        self.client.call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
