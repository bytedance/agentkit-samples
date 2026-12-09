"""验证模型 Key 的 Runtime 配置归属。"""

import sys
import unittest
import uuid
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common import config as config_module
from common import configuration, workflow


class RuntimeModelKeyTests(unittest.TestCase):
    def test_model_key_stays_on_runtime_in_all_modes(self):
        """Runtime 显式 Key 可通过校验，不被复制为 Agent Model.ApiKey。"""
        raw = yaml.safe_load(config_module.EXAMPLE_CONFIG_PATH.read_text())
        value = uuid.uuid4().hex
        raw["runtime_template"]["envs"]["MODEL_API_KEY"] = value
        self.assertEqual(raw["agent"]["model"][0]["apiKey"], "")
        with patch.object(config_module, "_read_yaml", return_value=raw):
            config = config_module.validated_config(
                require_credentials=False, require_model_key_name=False
            )
        for mode in ("direct", "queue-selfhost", "queue-cloud"):
            with (
                self.subTest(mode=mode),
                patch.object(config_module, "_read_yaml", return_value=raw),
            ):
                configured = configuration.configure_integrations(config, mode)
            self.assertEqual(configured.runtime_template.envs["MODEL_API_KEY"], value)
            self.assertEqual(
                workflow.agent_configuration(configured)["Payload"]["model"][0][
                    "apiKey"
                ],
                "",
            )

    def test_agent_and_runtime_keys_remain_independent(self):
        """保留 Agent 显式 Key，两个配置位置各自传递，不互相覆盖。"""
        raw = yaml.safe_load(config_module.EXAMPLE_CONFIG_PATH.read_text())
        agent_value, runtime_value = uuid.uuid4().hex, uuid.uuid4().hex
        raw["agent"]["model"][0]["apiKey"] = agent_value
        raw["runtime_template"]["envs"]["MODEL_API_KEY"] = runtime_value
        with patch.object(config_module, "_read_yaml", return_value=raw):
            config = config_module.validated_config(
                require_credentials=False, require_model_key_name=False
            )
        for mode in ("direct", "queue-selfhost", "queue-cloud"):
            with (
                self.subTest(mode=mode),
                patch.object(config_module, "_read_yaml", return_value=raw),
            ):
                configured = configuration.configure_integrations(config, mode)
            self.assertEqual(
                workflow.agent_configuration(configured)["Payload"]["model"][0][
                    "apiKey"
                ],
                agent_value,
            )
            self.assertEqual(
                configured.runtime_template.envs["MODEL_API_KEY"], runtime_value
            )

    def test_other_managed_runtime_values_are_still_rejected(self):
        """仅放开模型 Key，MCP 和 Skill 仍不能改写为 Runtime 环境变量。"""
        raw = yaml.safe_load(config_module.EXAMPLE_CONFIG_PATH.read_text())
        with patch.object(config_module, "_read_yaml", return_value=raw):
            config = config_module.validated_config(
                require_credentials=False, require_model_key_name=False
            )
        for name in ("MCP_SERVERS", "SKILLS", "MODEL_API_BASE"):
            changed = replace(
                config,
                runtime_template=replace(config.runtime_template, envs={name: ""}),
            )
            with (
                self.subTest(name=name),
                patch.object(config_module, "_read_yaml", return_value=raw),
                self.assertRaisesRegex(RuntimeError, "移到 agent"),
            ):
                configuration.configure_integrations(changed, "direct")


if __name__ == "__main__":
    unittest.main()
