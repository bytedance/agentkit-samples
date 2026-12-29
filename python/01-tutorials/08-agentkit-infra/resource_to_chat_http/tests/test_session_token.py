"""验证共享 YAML 中的 STS 凭证能进入控制面请求签名。"""

import os
import secrets
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from _clients import sign_headers
from _config import _control_config


class SessionTokenTests(unittest.TestCase):
    def control(self, fields, env_token):
        raw = {
            "volcengine": {
                "access_key": secrets.token_hex(12),
                "secret_key": secrets.token_hex(16),
                **fields,
            }
        }
        with patch.dict(os.environ, {"HARNESS_INFRA_SESSION_TOKEN": env_token}):
            for name in (
                "VOLCENGINE_AGENTKIT_SESSION_TOKEN",
                "VOLCENGINE_SESSION_TOKEN",
            ):
                os.environ.pop(name, None)
            return _control_config(raw, require_credentials=True)

    def test_control_signature_uses_resolved_session_token(self):
        yaml_token, env_token = (secrets.token_urlsafe(18) for _ in range(2))
        cases = (
            ("YAML 优先", {"session_token": yaml_token}, env_token, yaml_token),
            ("空值回退", {"session_token": ""}, env_token, env_token),
            ("旧配置兼容", {}, env_token, env_token),
            ("长期凭证", {}, "", ""),
        )
        for name, fields, env_token, expected in cases:
            with self.subTest(name=name):
                config = self.control(fields, env_token)
                headers = sign_headers(
                    "POST",
                    "open.volcengineapi.com",
                    {"Action": "ListAgents", "Version": "2025-10-30"},
                    b"{}",
                    config=config,
                )
                signed_names = headers["Authorization"].split("SignedHeaders=")[1]
                signed_names = signed_names.split(",")[0].split(";")
                if expected:
                    self.assertEqual(headers["X-Security-Token"], expected)
                    self.assertIn("x-security-token", signed_names)
                else:
                    self.assertNotIn("X-Security-Token", headers)
                    self.assertNotIn("x-security-token", signed_names)


if __name__ == "__main__":
    unittest.main()
