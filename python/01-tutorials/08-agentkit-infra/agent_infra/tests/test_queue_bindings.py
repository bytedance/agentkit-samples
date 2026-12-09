"""核验队列创建前置条件、Agent 能力归属和 SelfHosted 资源回收。"""

import json
import sys
import unittest
import uuid
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import (
    config,
    configuration,
    dispatcher,
    sample,
    selfhost_resource,
    workflow,
)
from common.clients import HarnessInfraError


class QueueBindingTests(unittest.TestCase):
    def test_cleanup_resumes_an_in_progress_session_deletion(self):
        data = Mock()
        pending = HarnessInfraError(
            "delete", "409", "Session deletion is still in progress.", status_code=409
        )
        missing = HarnessInfraError("get", "ResourceNotFound", "", status_code=404)
        data.call.side_effect = [pending, pending, missing]
        with patch.object(workflow, "wait_progress"):
            workflow._delete_session(data, "s-test", json_output=False)
        self.assertEqual(data.call.call_args_list[-1].args[0], "GET")

    def test_cleanup_deletes_when_archive_remains_busy(self):
        data = Mock()
        busy = HarnessInfraError(
            "archive", "409", "The session still has active work.", status_code=409
        )
        missing = HarnessInfraError("get", "ResourceNotFound", "", status_code=404)
        data.call.side_effect = [busy, busy, {}, missing]
        with (
            patch.object(workflow, "wait_progress"),
            patch.object(workflow.time, "monotonic", side_effect=[0, 61, 62, 63]),
        ):
            workflow._delete_session(data, "s-test", json_output=False)
        self.assertEqual(
            data.call.call_args_list[2].args, ("DELETE", "/v1/sessions/s-test")
        )

    def test_cleanup_waits_for_completed_work_to_settle(self):
        data = Mock()
        busy = HarnessInfraError(
            "archive", "409", "The session still has active work.", status_code=409
        )
        missing = HarnessInfraError("get", "ResourceNotFound", "", status_code=404)
        data.call.side_effect = [busy, {}, {}, missing]
        with patch.object(workflow, "wait_progress"):
            workflow._delete_session(data, "s-test", json_output=False)
        self.assertEqual(
            data.call.call_args_list[1].args, ("POST", "/v1/sessions/s-test/archive")
        )
        self.assertFalse(
            any(call.args[1].endswith("/events") for call in data.call.call_args_list)
        )

    def test_cleanup_interrupts_pending_work_before_retrying_archive(self):
        data = Mock()
        busy = HarnessInfraError(
            "archive",
            "400",
            "Send user.interrupt and wait for idle",
            status_code=400,
        )
        missing = HarnessInfraError("get", "ResourceNotFound", "", status_code=404)
        data.call.side_effect = [busy, {}, {}, {}, missing]
        with patch.object(workflow, "wait_progress"):
            workflow._delete_session(data, "s-test", json_output=False)
        calls = data.call.call_args_list
        self.assertEqual(calls[1].args, ("POST", "/v1/sessions/s-test/events"))
        self.assertEqual(
            calls[1].kwargs["body"], {"events": [{"type": "user.interrupt"}]}
        )
        self.assertEqual(calls[2].args, ("POST", "/v1/sessions/s-test/archive"))
        self.assertEqual(calls[3].args[0], "DELETE")

    def test_public_environment_without_workspace_still_checks_key_scope(self):
        client = Mock()
        client.config.workspace_id = "legacy-workspace"
        client.call.return_value = {
            "Status": "Active",
            "Config": {"Type": "SelfHosted"},
        }
        data = Mock()
        data.call.return_value = {"data": [{"environment_id": "env-test"}]}
        conn = {
            "environment_id": "env-test",
            "base_url": "https://example.com",
            "environment_key": self.credential,
        }
        with patch.object(dispatcher, "DataPlaneClient", return_value=data):
            dispatcher.validate_connection(client, conn)
            data.call.return_value = {"data": [{"environment_id": "other"}]}
            with self.assertRaisesRegex(RuntimeError, "does not match"):
                dispatcher.validate_connection(client, conn)

    def setUp(self):
        self.credential = uuid.uuid4().hex
        raw = yaml.safe_load(config.EXAMPLE_CONFIG_PATH.read_text())
        raw["agent"]["model"][0]["apiKeyName"] = "synthetic-key"
        raw["agent"]["skills"] = [
            {
                "type": "custom",
                "skillId": "ss-test.s-test",
                "version": "v1",
            }
        ]
        raw["agent"]["mcpServers"] = [
            {"name": "docs", "url": "https://example.com/mcp"}
        ]
        with patch.object(config, "_read_yaml", return_value=raw):
            self.config = config.validated_config(require_credentials=False)
        self.raw = raw
        self.state = {
            "sample_mode": "queue-selfhost",
            "names": {"harness": "test", "environment": "env-test"},
            "tokens": {"harness_create": "create", "resource_delete": "delete"},
            "resources": {
                "environment": {"id": "env-test", "status": "Active"},
                "runtime": {"id": "r-test", "status": "Ready"},
            },
        }

    def test_queue_agent_requires_both_ready_resources(self):
        for resource, status in (("runtime", "Creating"), ("environment", "Creating")):
            state = deepcopy(self.state)
            state["resources"][resource]["status"] = status
            client = Mock()
            with (
                self.subTest(resource=resource),
                self.assertRaisesRegex(RuntimeError, "请先执行"),
            ):
                sample.create_resource_step(
                    client, self.config, state, "create-harness", direct=False
                )
            client.call.assert_not_called()

    def test_both_queue_modes_send_bindings_and_capabilities_on_create_agent(self):
        for mode in ("queue-selfhost", "queue-cloud"):
            configured = configuration.configure_integrations(self.config, mode)
            state = deepcopy(self.state)
            state["sample_mode"] = mode
            client = Mock()
            client.call.return_value = {
                "AgentID": "a-test",
                "AgentVersion": 1,
                "Status": "Active",
                "RuntimeId": "r-test",
                "EnvironmentId": "env-test",
            }
            with self.subTest(mode=mode), patch("common.state.save_state"):
                sample.create_resource_step(
                    client, configured, state, "create-harness", direct=False
                )
            action, body = client.call.call_args.args
            self.assertEqual(action, "CreateAgent")
            self.assertEqual(
                (body["RuntimeId"], body["EnvironmentId"]), ("r-test", "env-test")
            )
            self.assertNotIn("Payload", body)
            self.assertEqual(body["Model"]["Id"], self.config.model_id)
            self.assertEqual(body["Model"]["BaseUrl"], self.config.model_base_url)
            self.assertEqual(
                body["Skills"],
                [{"Type": "custom", "SkillId": "ss-test.s-test", "Version": "v1"}],
            )
            self.assertEqual(body["McpServers"][0]["Type"], "url")
            self.assertEqual(body["McpServers"][0]["Name"], "docs")
            self.assertTrue(
                any(tool.get("McpServerName") == "docs" for tool in body["Tools"])
            )
            for tool in body["Tools"]:
                if tool.get("Type") == "agent_toolset_20260401":
                    self.assertTrue(
                        all("Name" in item for item in tool.get("Configs", []))
                    )
            self.assertEqual(configured.runtime_template.envs, {})
            self.assertNotIn("Envs", body)

    def test_queue_update_uses_native_fields_and_compares_server_defaults(self):
        for mode in ("queue-selfhost", "queue-cloud"):
            state = deepcopy(self.state)
            state["sample_mode"] = mode
            state["resources"]["harness"] = {"id": "a-test"}
            desired = workflow.agent_configuration(self.config, mode=mode)
            client = Mock()
            current = {
                "AgentID": "a-test",
                "AgentVersion": 1,
                "Status": "Active",
                "AgentLoop": self.config.harness.agent_loop,
                **deepcopy(desired),
            }
            current["Model"]["Effort"] = None
            client.call.return_value = current
            with self.subTest(mode=mode), patch("common.state.save_state"):
                workflow.update_agent(client, state, self.config)
            self.assertEqual(client.call.call_count, 1)
            current["Model"]["Id"] = "old-model"
            client.call.side_effect = [current, {**current, "AgentVersion": 2}]
            with patch("common.state.save_state"):
                workflow.update_agent(client, state, self.config)
            self.assertEqual(client.call.call_args.args[0], "UpdateAgent")
            self.assertNotIn("Payload", client.call.call_args.args[1])
            self.assertEqual(client.call.call_args.args[1]["Model"], desired["Model"])

    def test_queue_rejects_external_packages_before_create_agent(self):
        configured = replace(
            self.config,
            harness=replace(
                self.config.harness,
                skills=[
                    {
                        "type": "external_skill_package",
                        "source": "public_url",
                        "url": "https://example.com/skill.zip",
                    }
                ],
            ),
        )
        client = Mock()
        with self.assertRaisesRegex(RuntimeError, "请先注册"):
            sample.create_resource_step(
                client, configured, self.state, "create-harness", direct=False
            )
        client.call.assert_not_called()
        self.assertIn(
            "Payload", workflow.agent_configuration(configured, mode="direct")
        )

    def test_queue_preserves_headers_schema_and_explicit_mcp_policy(self):
        configured = replace(
            self.config,
            harness=replace(
                self.config.harness,
                mcp_servers=[
                    {
                        "name": "docs",
                        "url": "https://example.com/mcp",
                        "headers": {"x-auth-key": "test"},
                    }
                ],
                tools=[
                    {
                        "type": "custom",
                        "name": "lookup",
                        "description": "lookup",
                        "input_schema": {
                            "type": "object",
                            "properties": {"ticket_id": {"type": "string"}},
                        },
                    },
                    {
                        "type": "mcp_toolset",
                        "mcp_server_name": "docs",
                        "default_config": {"permission_policy": {"type": "always_ask"}},
                    },
                ],
            ),
        )
        desired = workflow.agent_configuration(configured, mode="queue-cloud")
        self.assertEqual(desired["McpServers"][0]["Headers"], {"x-auth-key": "test"})
        self.assertIn("ticket_id", desired["Tools"][0]["InputSchema"]["properties"])
        self.assertEqual(
            sum(t.get("McpServerName") == "docs" for t in desired["Tools"]), 1
        )
        self.assertEqual(
            desired["Tools"][1]["DefaultConfig"]["PermissionPolicy"]["Type"],
            "always_ask",
        )

    def test_resume_rejects_agent_bound_to_other_runtime(self):
        state = deepcopy(self.state)
        state["resources"]["harness"] = {"id": "a-test"}
        client = Mock()
        client.call.return_value = {
            "Status": "Active",
            "RuntimeId": "r-other",
            "EnvironmentId": "env-test",
        }
        with self.assertRaisesRegex(RuntimeError, "绑定与本轮资源不一致"):
            sample.create_resource_step(
                client, self.config, state, "create-harness", direct=False
            )
        self.assertEqual(client.call.call_args.args[0], "GetAgent")

    def test_resume_rejects_legacy_payload_only_queue_agent(self):
        state = deepcopy(self.state)
        state["resources"]["harness"] = {"id": "a-test"}
        client = Mock()
        client.call.return_value = {
            "Status": "Active",
            "RuntimeId": "r-test",
            "EnvironmentId": "env-test",
            "Payload": workflow.agent_configuration(self.config)["Payload"],
            "Model": None,
        }
        with self.assertRaisesRegex(RuntimeError, "update-agent"):
            sample.create_resource_step(
                client, self.config, state, "create-harness", direct=False
            )
        self.assertEqual(client.call.call_count, 1)

    def test_combined_queue_workflow_creates_runtime_before_agent(self):
        state = deepcopy(self.state)
        order = []
        with (
            patch.object(workflow, "_prepare_endpoint"),
            patch.object(workflow, "create_environment", return_value=self.config),
            patch.object(
                workflow,
                "_create_session_store",
                side_effect=lambda *a, **k: order.append("store")
                or {"SessionStoreId": "ss-test"},
            ),
            patch.object(
                workflow,
                "create_runtime_template",
                side_effect=lambda *a, **k: order.append("runtime"),
            ),
            patch.object(
                workflow,
                "create_harness",
                side_effect=lambda *a, **k: order.append(
                    ("agent", k["runtime_id"], k["environment_id"])
                ),
            ),
            patch.object(workflow, "_finish_queue_resources"),
        ):
            workflow.create_resources(Mock(), state, self.config)
        self.assertEqual(order, ["store", "runtime", ("agent", "r-test", "env-test")])

    def test_selfhost_resource_uses_http_contract_and_waits_for_convergence(self):
        state = deepcopy(self.state)
        client = Mock()
        client.call.return_value = {"ResourceId": "er-test", "Status": "Creating"}
        conn = {
            "environment_id": "env-test",
            "base_url": "https://example.com",
            "environment_key": self.credential,
        }
        ready = {
            "Status": "Ready",
            "DesiredGeneration": 2,
            "ObservedGeneration": 2,
            "ToolId": "t-test",
            "RuntimeId": "backend-test",
        }

        def wait(read, succeeded, failed, **kwargs):
            self.assertFalse(succeeded({"Status": "Ready"}))
            self.assertFalse(succeeded({**ready, "ObservedGeneration": 1}))
            self.assertFalse(succeeded({**ready, "ErrorCode": "ProvisionFailed"}))
            self.assertTrue(succeeded(ready))
            return ready

        with (
            patch.object(selfhost_resource, "TopClient", return_value=client),
            patch.object(selfhost_resource, "validate_connection"),
            patch.object(selfhost_resource, "_read_yaml", return_value=self.raw),
            patch.object(
                selfhost_resource,
                "ensure_runtime_role",
                return_value=("test-role", True),
            ),
            patch.object(selfhost_resource, "wait_until", side_effect=wait),
            patch.object(selfhost_resource, "save_state"),
            patch("common.state.save_state"),
        ):
            selfhost_resource.deploy(self.config, state, conn)
            body = client.call.call_args.args[1]
            self.assertEqual(client.call.call_args.args[0], "CreateEnvironmentResource")
            self.assertEqual(
                body["Target"],
                {
                    "Type": "Ark",
                    "EnvironmentId": "env-test",
                    "BaseUrl": "https://example.com",
                    "EnvironmentKey": self.credential,
                },
            )
            self.assertEqual(body["Sandbox"]["Resources"]["MemoryMb"], 4096)
            self.assertNotIn("Envs", body["Runtime"])
            self.assertNotIn(self.credential, json.dumps(state))
            client.reset_mock()
            selfhost_resource.deploy(self.config, state, conn)
            client.call.assert_not_called()  # mock waiter; resume does not submit Create again
        self.assertEqual(
            state["resources"]["environment_resource"]["runtime_id"], "backend-test"
        )

    def test_selfhost_deletes_backend_before_revoking_key(self):
        state = {
            "sample_mode": "queue-selfhost",
            "tokens": {"resource_delete": "delete", "api_key_delete": "delete-key"},
            "resources": {
                "environment_resource": {"id": "er-test", "status": "Ready"},
                "api_key": {"id": "key-test", "status": "active"},
            },
        }
        client = Mock()
        with (
            patch("common.state.save_state"),
            patch.object(workflow, "save_state"),
            patch.object(workflow, "wait_until", return_value={"Status": "Deleted"}),
        ):
            workflow.cleanup_resources(client, state)
        self.assertEqual(
            [call.args[0] for call in client.call.call_args_list],
            ["DeleteEnvironmentResource", "DeleteAPIKey"],
        )

    def test_sample_dispatcher_uses_oma_contract_and_registers_cleanup(self):
        state = deepcopy(self.state)
        state["resources"]["endpoint"] = {"base_url": "https://example.com"}
        self.assertIs(sample.deploy, dispatcher.deploy)
        with patch.object(sample, "deploy", autospec=True) as deploy:
            sample.dispatcher(self.config, state)
        self.assertIs(deploy.call_args.kwargs["resource_state"], state)
        with patch.object(dispatcher, "_read_yaml", return_value=self.raw):
            options = dispatcher.settings()
        body = dispatcher.runtime_request(
            options,
            {
                "base_url": "https://example.com",
                "environment_id": "env-test",
                "environment_key": self.credential,
            },
            "cn-beijing",
            "t-test",
            "token",
            "backend",
        )
        envs = {item["Key"]: item["Value"] for item in body["Envs"]}
        self.assertEqual(envs["MANAGED_AGENT_API_MODE"], "oma")
        self.assertEqual(envs["MANAGED_AGENT_AUTH_HEADER"], "x-api-key")
        self.assertEqual(envs["MA_ENVIRONMENT_ID"], "env-test")
        self.assertEqual(envs["MA_API_KEY"], self.credential)
        self.assertNotIn(self.credential, json.dumps(dispatcher.public_request(body)))

    def test_failed_oma_cleanup_preserves_environment_key(self):
        state = deepcopy(self.state)
        state["resources"]["api_key"] = {"id": "key-test", "status": "active"}
        client = Mock()
        with (
            patch.object(
                dispatcher, "cleanup", side_effect=TimeoutError("backend busy")
            ),
            self.assertRaises(TimeoutError),
        ):
            workflow.cleanup_resources(client, state)
        client.call.assert_not_called()
        self.assertEqual(state["resources"]["api_key"]["status"], "active")

    def test_oma_cleanup_deletes_owned_runtime_and_preserves_reused_tool(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "dispatcher.json"
            backend = {
                "schema_version": 1,
                "scope": {"endpoint": "test-scope"},
                "environment_id": "env-test",
                "resources": {
                    "runtime": {"id": "backend-test", "owned": True, "status": "Ready"},
                    "tool": {"id": "shared-tool", "owned": False, "status": "Ready"},
                },
            }
            path.write_text(json.dumps(backend))
            state = deepcopy(self.state)
            state["selfhost_backend"] = {
                "state_path": str(path),
                "environment_id": "env-test",
            }
            client = Mock()
            client.scope = "test-scope"
            with (
                patch(
                    "common.state.state_path",
                    return_value=Path(folder) / "resources.json",
                ),
                patch.object(workflow, "_delete_top_and_wait_not_found") as delete,
            ):
                dispatcher.cleanup(client, state)
                self.assertEqual(delete.call_count, 1)
                self.assertEqual(
                    delete.call_args.kwargs["delete_action"], "DeleteRuntime"
                )
                self.assertEqual(
                    delete.call_args.kwargs["delete_body"],
                    {"RuntimeId": "backend-test"},
                )
                dispatcher.cleanup(client, state)
                self.assertEqual(delete.call_count, 1)
            saved = json.loads(path.read_text())
            self.assertEqual(saved["resources"]["runtime"]["status"], "deleted")
            self.assertEqual(saved["resources"]["tool"]["status"], "Ready")
            backend["environment_id"] = "another-environment"
            path.write_text(json.dumps(backend))
            with (
                patch(
                    "common.state.state_path",
                    return_value=Path(folder) / "resources.json",
                ),
                self.assertRaisesRegex(RuntimeError, "scope does not match"),
            ):
                dispatcher.cleanup(client, state)
            client.call.assert_not_called()

    def test_failed_backend_cleanup_preserves_environment_key(self):
        state = deepcopy(self.state)
        state["resources"]["api_key"] = {"id": "key-test", "status": "active"}
        client = Mock()
        with (
            patch.object(
                workflow,
                "_delete_environment_resource",
                side_effect=TimeoutError("backend busy"),
            ),
            self.assertRaises(TimeoutError),
        ):
            workflow.cleanup_resources(client, state)
        client.call.assert_not_called()
        self.assertEqual(state["resources"]["api_key"]["status"], "active")


if __name__ == "__main__":
    unittest.main()
