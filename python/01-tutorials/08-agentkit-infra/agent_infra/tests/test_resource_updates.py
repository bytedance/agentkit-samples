"""验证配置一致时不写入，以及不可变属性变化时不产生部分更新。"""

import sys
import unittest
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import config as configuration
from common import updates, workflow


class ResourceUpdateTests(unittest.TestCase):
    def setUp(self):
        """使用公开模板构造配置，不读取用户本地凭据。"""
        raw = yaml.safe_load(configuration.EXAMPLE_CONFIG_PATH.read_text())
        raw["agent"]["model"][0]["apiKeyName"] = "test-model-key"
        with patch.object(configuration, "_read_yaml", return_value=raw):
            self.config = configuration.validated_config(require_credentials=False)
        self.state = {
            "resources": {
                "runtime": {"id": "r-test", "parameters": {"Runtime": {}}},
                "session_store": {"id": "ss-test"},
                "environment": {"id": "e-test"},
                "environment_resource": {"id": "er-test"},
                "harness": {"id": "a-test"},
            }
        }
        self.current = {
            "Status": "Ready",
            "ArtifactUrl": self.config.runtime_template.image_url,
            "Endpoint": "https://example.com",
            "RoleName": self.config.runtime_template.role_name,
            "SessionStoreId": "ss-test",
            "CpuMilli": 1000,
            "MemoryMb": 2048,
            "MinInstance": 1,
            "MaxInstance": 1,
            "Envs": {
                **self.config.runtime_template.envs,
                "AUTOMATIC_VALUE": "keep",
            },
        }
        self.save = patch.object(updates, "update_resource")
        self.save.start()
        self.addCleanup(self.save.stop)

    def test_runtime_same_config_skips_update(self):
        """回读实际规格一致时只调用 GetRuntime。"""
        client = Mock()
        client.call.return_value = self.current
        updates.update_runtime_template(client, self.state, self.config)
        client.call.assert_called_once_with("GetRuntime", {"RuntimeId": "r-test"})

    def test_runtime_network_change_rejects_before_image_update(self):
        """网络不能原地更新，即使镜像也变化仍不产生部分写入。"""
        desired = replace(
            self.config.runtime_template,
            image_url="example.com/image:new",
            network_configuration={
                "EnablePublicNetwork": False,
                "EnablePrivateNetwork": True,
                "VpcConfiguration": {
                    "VpcId": "vpc-test",
                    "SubnetIds": ["subnet-test"],
                    "SecurityGroupIds": [],
                },
            },
        )
        client = Mock()
        client.call.return_value = self.current
        with self.assertRaisesRegex(RuntimeError, "runtime_template.network"):
            updates.update_runtime_template(
                client, self.state, replace(self.config, runtime_template=desired)
            )
        self.assertEqual(client.call.call_count, 1)

    def test_runtime_image_update_preserves_automatic_envs(self):
        """镜像与自定义环境变量更新不清除自动注入项，且发布后回读。"""
        desired = replace(
            self.config.runtime_template,
            image_url="example.com/image:new",
            envs={"CUSTOM_VALUE": "new"},
        )
        client = Mock()
        client.call.side_effect = [self.current, {"RuntimeId": "r-test"}]
        ready = {
            **self.current,
            "ArtifactUrl": desired.image_url,
            "Envs": {**self.current["Envs"], **desired.envs},
        }
        with patch.object(updates, "_ready_runtime", return_value=ready):
            updates.update_runtime_template(
                client, self.state, replace(self.config, runtime_template=desired)
            )
        body = client.call.call_args.args[1]
        self.assertTrue(body["ReleaseEnable"])
        self.assertEqual(body["Envs"], [{"Key": "CUSTOM_VALUE", "Value": "new"}])
        self.assertNotIn("NetworkConfiguration", body)

    def test_session_store_vpc_change_does_not_create_or_delete(self):
        """VPC 差异只报具体不可变字段，不隐式重建资源。"""
        client = Mock()
        client.call.return_value = {
            "Status": "Ready",
            "VpcConfig": {"VpcId": "vpc-other", "SubnetIds": ["subnet-other"]},
        }
        before = deepcopy(self.state)
        with self.assertRaisesRegex(RuntimeError, "session_store.network.vpc_id"):
            updates.update_session_store(client, self.state, self.config)
        self.assertEqual(client.call.call_count, 1)
        self.assertEqual(self.state, before)

    def test_environment_same_config_skips_update(self):
        """环境与实际 Sandbox 规格一致时不更新元数据或资源。"""
        env = self.config.environment
        spec = {
            "Type": env.type,
            "Resources": env.resources,
            "EnvVars": env.env_vars,
            "AgentKit": {"Networking": env.networking},
        }
        client = Mock()
        client.call.side_effect = [
            {"Config": spec, "Metadata": env.metadata},
            {"Config": spec, "Revision": 2},
        ]
        updates.update_environment(client, self.state, self.config)
        self.assertEqual(client.call.call_count, 2)

    def test_environment_resource_update_uses_revision(self):
        """Cloud 规格更新使用实际 Revision，并等待新代次回读。"""
        env = self.config.environment
        spec = {
            "Type": env.type,
            "Resources": {"CpuMilli": 1},
            "AgentKit": {"Networking": env.networking},
        }
        client = Mock()
        client.call.side_effect = [
            {"Config": spec, "Metadata": env.metadata},
            {"Config": spec, "Revision": 7},
            {},
        ]
        ready = {"Config": {**spec, "Resources": env.resources}}
        with patch.object(updates, "_wait_environment_resource", return_value=ready):
            updates.update_environment(client, self.state, self.config)
        action, body = client.call.call_args.args
        self.assertEqual(action, "UpdateEnvironmentResource")
        self.assertEqual(body["ExpectedRevision"], 7)
        self.assertEqual(body["UpdateMask"], ["Sandbox.Resources"])

    def test_agent_same_config_does_not_create_version(self):
        """Agent 内容一致时保留服务端版本并跳过 UpdateAgent。"""
        client = Mock()
        client.call.return_value = {
            **workflow.agent_configuration(self.config),
            "AgentID": "a-test",
            "AgentVersion": 3,
            "Status": "Active",
            "AgentLoop": self.config.harness.agent_loop,
        }
        client.call.return_value["Payload"]["model"][0].update(
            {"Effort": "", "Speed": "", "InferenceGeo": ""}
        )
        with patch.object(workflow, "update_resource"):
            workflow.update_agent(client, self.state, self.config)
        client.call.assert_called_once_with("GetAgent", {"AgentID": "a-test"})

    def test_old_ready_does_not_confirm_new_image(self):
        """更新提交前后的旧 Ready 不能算新镜像已经发布。"""
        self.assertFalse(
            updates._runtime_changes_applied(
                self.current, {"ArtifactUrl": "example.com/image:new"}
            )
        )

    def test_session_store_uses_top_level_vpc_and_creation_subnets(self):
        """SessionStore 的 VPC 使用真实回读，子网使用已保存的创建记录。"""
        desired = replace(
            self.config.session_store, vpc_id="vpc-test", subnet_ids=["subnet-test"]
        )
        self.state["resources"]["session_store"]["parameters"] = {
            "SubnetIds": ["subnet-test"]
        }
        client = Mock()
        client.call.return_value = {
            "Status": "Ready",
            "VpcId": "vpc-test",
            "ProjectName": desired.project_name,
        }
        updates.update_session_store(
            client, self.state, replace(self.config, session_store=desired)
        )
        client.call.assert_called_once_with(
            "GetSessionStore", {"SessionStoreId": "ss-test"}
        )

    def test_route_switch_rejects_existing_downstream_bindings(self):
        """已有环境绑定时禁止仅切换本地 Endpoint 记录。"""
        self.state["resources"]["endpoint"] = {"id": "ep-test"}
        client = Mock()
        client.call.return_value = {"Status": "ready"}
        config = replace(
            self.config, route=replace(self.config.route, endpoint_id="ep-other")
        )
        with self.assertRaisesRegex(RuntimeError, "下游资源"):
            updates.update_route(client, self.state, config)
        client.call.assert_called_once()


if __name__ == "__main__":
    unittest.main()
