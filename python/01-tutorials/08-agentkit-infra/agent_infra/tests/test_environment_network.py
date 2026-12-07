"""核验 Environment 网络声明到 CreateEnvironment 请求的完整转换。"""

from copy import deepcopy
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import config as config_module, workflow


class EnvironmentNetworkTests(unittest.TestCase):
    def setUp(self):
        """准备公开配置与独立的 Runtime、Environment 网络声明。"""
        self.raw = yaml.safe_load(config_module.EXAMPLE_CONFIG_PATH.read_text())
        self.network = {
            "use_private_network": True,
            "vpc_id": "vpc-test",
            "subnet_id": "subnet-test",
            "security_group_ids": ["sg-test"],
        }

    def configured(self, network, *, environment_type="Cloud"):
        """通过完整配置入口解析网络，避免直接构造模型绕过校验。"""
        raw = deepcopy(self.raw)
        if network is None:
            raw["environment"].pop("network")
        else:
            raw["environment"]["network"] = network
        with patch.object(config_module, "_read_yaml", return_value=raw):
            return config_module.validated_config(
                require_credentials=False,
                require_model_key_name=False,
                environment_type=environment_type,
            )

    def create_request(self, config):
        """调用创建工作流并捕获请求，隔离云资源等待和状态文件写入。"""
        client = Mock()
        environment = {"EnvironmentId": "env-test", "Status": "Active"}
        client.call.return_value = environment
        state = {
            "names": {"environment": "test"},
            "tokens": {"environment_create": "test-token"},
            "resources": {},
        }
        with (
            patch.object(workflow, "wait_progress"),
            patch.object(workflow, "update_resource"),
            patch.object(workflow, "wait_until", return_value=environment),
            patch.object(workflow, "_wait_environment_resource"),
            patch.object(workflow, "report_resource"),
        ):
            workflow.create_environment(client, state, config)
        self.assertEqual(client.call.call_args.args[0], "CreateEnvironment")
        return client.call.call_args.args[1]["Config"]

    def test_private_network_reaches_environment_request(self):
        """私网参数进入 Config.AgentKit.Networking，Runtime 网络保持独立。"""
        config = self.configured(self.network)
        body = self.create_request(config)
        self.assertEqual(
            body["AgentKit"]["Networking"],
            {
                "EnablePublicNetwork": False,
                "EnablePrivateNetwork": True,
                "VpcConfiguration": {
                    "VpcId": "vpc-test",
                    "SubnetIds": ["subnet-test"],
                    "SecurityGroupIds": ["sg-test"],
                },
            },
        )
        self.assertEqual(
            config.runtime_template.network_configuration,
            {"EnablePublicNetwork": True, "EnablePrivateNetwork": False},
        )
        self.assertNotIn("NetworkConfiguration", body)
        self.assertNotIn("Networking", body)

    def test_public_network_omits_unused_vpc_fields(self):
        """缺省和公网模式不发送未启用的 VPC 占位信息。"""
        for network in (
            None,
            {},
            self.raw["environment"]["network"],
            {
                "use_private_network": False,
                "vpc_id": "your-vpc-id",
                "subnet_id": "your-subnet-id",
                "security_group_ids": ["your-security-group-id"],
            },
        ):
            with self.subTest(network=network):
                body = self.create_request(self.configured(network))
                self.assertEqual(
                    body["AgentKit"]["Networking"],
                    {"EnablePublicNetwork": True, "EnablePrivateNetwork": False},
                )

    def test_private_network_can_enable_public_network(self):
        """显式公网开关可在启用 VPC 时开启两种网络。"""
        network = {**self.network, "use_public_network": True}
        body = self.create_request(self.configured(network))
        self.assertTrue(body["AgentKit"]["Networking"]["EnablePublicNetwork"])
        self.assertTrue(body["AgentKit"]["Networking"]["EnablePrivateNetwork"])

    def test_security_groups_are_optional(self):
        """不填写安全组时仍发送有效的 VPC 和子网配置。"""
        network = dict(self.network)
        network.pop("security_group_ids")
        body = self.create_request(self.configured(network))
        vpc = body["AgentKit"]["Networking"]["VpcConfiguration"]
        self.assertEqual(vpc["SecurityGroupIds"], [])
        self.assertEqual(vpc["SubnetIds"], ["subnet-test"])

    def test_invalid_private_network_fails_before_request(self):
        """缺失、占位或无效类型的私网参数必须在创建请求之前报错。"""
        for field, value in (
            ("vpc_id", ""),
            ("vpc_id", "your-vpc-id"),
            ("subnet_id", None),
            ("subnet_id", "your-subnet-id"),
            ("security_group_ids", "sg-test"),
            ("security_group_ids", [""]),
            ("security_group_ids", ["your-security-group-id"]),
            ("use_private_network", "true"),
            ("use_public_network", "false"),
            ("unknown", True),
        ):
            with self.subTest(field=field, value=value):
                with self.assertRaises((RuntimeError, TypeError)) as raised:
                    self.configured({**self.network, field: value})
                self.assertIn("environment.network", str(raised.exception))

    def test_cannot_disable_both_networks(self):
        """公网与私网都关闭时拒绝配置。"""
        with self.assertRaisesRegex(RuntimeError, "environment.network"):
            self.configured({"use_private_network": False, "use_public_network": False})

    def test_selfhost_does_not_send_cloud_network_configuration(self):
        """SelfHosted 登记不发送 Cloud 的网络和资源配置。"""
        config = self.configured(self.network, environment_type="SelfHosted")
        body = self.create_request(config)
        self.assertEqual(body, {"Type": "SelfHosted"})


if __name__ == "__main__":
    unittest.main()
