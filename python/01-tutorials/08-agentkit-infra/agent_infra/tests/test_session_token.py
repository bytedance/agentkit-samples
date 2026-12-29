"""验证共享 YAML 中的 STS 凭证能进入实际控制面请求。"""

import os
import secrets
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from common.clients import TopClient
from common.config import EXAMPLE_CONFIG_PATH, validated_config


class SessionTokenTests(unittest.TestCase):
    def test_control_request_uses_resolved_session_token(self):
        yaml_token, env_token = (secrets.token_urlsafe(18) for _ in range(2))
        cases = (
            ("YAML 优先", {"session_token": yaml_token}, env_token, yaml_token),
            ("空值回退", {"session_token": ""}, env_token, env_token),
            ("旧配置兼容", {}, env_token, env_token),
            ("长期凭证", {}, "", ""),
        )
        for name, fields, env_token, expected in cases:
            with self.subTest(name=name), TemporaryDirectory() as directory:
                path = Path(directory) / "config.yaml"
                raw = yaml.safe_load(EXAMPLE_CONFIG_PATH.read_text(encoding="utf-8"))
                raw["volcengine"] = {
                    "access_key": secrets.token_hex(12),
                    "secret_key": secrets.token_hex(16),
                    **fields,
                }
                path.write_text(yaml.safe_dump(raw), encoding="utf-8")
                env = {
                    "HARNESS_INFRA_CONFIG": str(path),
                    "HARNESS_INFRA_SESSION_TOKEN": env_token,
                }
                with (
                    patch.dict(os.environ, env, clear=True),
                    patch("common.clients.requests.post") as post,
                ):
                    post.return_value = Mock(status_code=200)
                    post.return_value.json.return_value = {
                        "ResponseMetadata": {},
                        "Result": {"Items": []},
                    }
                    config = validated_config(require_model_key_name=False)
                    TopClient(config.control).call("ListAgents", {})

                headers = post.call_args.kwargs["headers"]
                signed_names = headers["Authorization"].split("SignedHeaders=")[1]
                signed_names = signed_names.split(",")[0].split(";")
                if expected:
                    self.assertEqual(headers["X-Security-Token"], expected)
                    self.assertIn("x-security-token", signed_names)
                else:
                    self.assertNotIn("X-Security-Token", headers)
                    self.assertNotIn("x-security-token", signed_names)
