"""核验 03_direct_mpa_mode 的 dry-run、CreateRuntimeTemplate、CreateAgent、PG/Tag 与清理语义。"""

from __future__ import annotations

import io
import json
import os
import stat
import sys
import unittest
import uuid
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import ANY, MagicMock, Mock, call, patch
from urllib.parse import parse_qs, urlsplit

import yaml

AGENT_INFRA_DIR = Path(__file__).resolve().parents[1]
MPA_DIR = AGENT_INFRA_DIR / "03_direct_mpa_mode"
sys.path.insert(0, str(AGENT_INFRA_DIR))
sys.path.insert(0, str(MPA_DIR))

import create_gateway  # noqa: E402
import mpa  # noqa: E402
import mpa_client  # noqa: E402

from common import config as config_module  # noqa: E402
from common.clients import ControlConfig, HarnessInfraError  # noqa: E402


def _rand_val(prefix: str = "sample") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def _fake_config(
    *,
    explicit_model_val: str = "",
    runtime_model_val: str = "",
    model_base_url: str = "",
    runtime_network: dict | None = None,
) -> config_module.ExampleConfig:
    raw = yaml.safe_load(config_module.EXAMPLE_CONFIG_PATH.read_text(encoding="utf-8"))
    raw["volcengine"]["access_key"] = _rand_val("ak")
    raw["volcengine"]["secret_key"] = _rand_val("sk")
    if explicit_model_val:
        raw["agent"]["model"][0]["apiKey"] = explicit_model_val
    if model_base_url:
        raw["agent"]["model"][0]["modelBaseUrl"] = model_base_url
    if runtime_model_val:
        raw["runtime_template"]["envs"]["MODEL_API_KEY"] = runtime_model_val
    if runtime_network is not None:
        raw["runtime_template"]["network"] = runtime_network
    with patch.object(config_module, "_read_yaml", return_value=raw):
        return config_module.validated_config(
            require_model_key_name=False, require_credentials=True
        )


def _gateway_row(gateway_id: str = "g-test-1", project: str = "gw-proj") -> dict:
    return {
        "GatewayInstanceId": gateway_id,
        "Type": "Exclusive",
        "Status": "Running",
        "Region": "cn-beijing",
        "GatewayInstanceTypes": ["RuntimeGateway"],
        "EnablePublicNetwork": True,
        "EnablePrivateNetwork": True,
        "VpcId": "vpc-gw-1",
        "Subnets": [{"SubnetId": "subnet-b"}, {"SubnetId": "subnet-a"}],
        "ApigGatewayId": "apig-gw-1",
        "ProjectName": project,
    }


class SharedMpaRoleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.account_id = "210001"
        self.role_name = mpa_client.SHARED_MPA_ROLE_NAME
        self.policy_name = mpa_client.MPA_RUNTIME_POLICY_NAME
        self.policy_doc = json.loads(
            (MPA_DIR / "runtime-policy.exclusive.json").read_text(encoding="utf-8")
        )
        self.client = Mock()
        self.role = {
            "Role": {
                "RoleName": self.role_name,
                "Trn": f"trn:iam::{self.account_id}:role/{self.role_name}",
                "TrustPolicyDocument": mpa_client.MPA_TRUST_POLICY,
            }
        }
        self.expected_binding = {"PolicyName": self.policy_name, "PolicyType": "Custom"}
        self.export_binding = {
            "PolicyName": "APMPlusServerDataExportRolePolicy",
            "PolicyType": "System",
        }
        self.attach_export = call(
            "iam",
            "AttachRolePolicy",
            {"RoleName": self.role_name, **self.export_binding},
        )
        self.legacy_binding = {
            "PolicyName": "VikingdbFullAccess",
            "PolicyType": "System",
            "PolicyScope": [{"PolicyScopeType": "Project"}],
        }
        self.get_role = call("iam", "GetRole", {"RoleName": self.role_name})
        self.get_bindings = call(
            "iam", "ListAttachedRolePolicies", {"RoleName": self.role_name}
        )
        self.get_policy = call("iam", "GetPolicy", self.expected_binding)

    def test_runtime_apm_grants_are_separate_from_deployment_permissions(self):
        self.assertEqual(self.policy_name, "VeADKMPARuntimeExclusiveAccessV1")
        actions = [
            action
            for statement in self.policy_doc["Statement"]
            for action in statement["Action"]
        ]
        self.assertEqual(len(set(actions)), 19)
        self.assertIn("apmplus_server:GetAppKey", actions)
        self.assertNotIn(self.export_binding["PolicyName"], actions)
        deploy = json.loads((MPA_DIR / "deploy-policy.exclusive.json").read_text())
        self.assertNotIn("apmplus_server:GetAppKey", str(deploy))

    def test_optional_read_permissions_are_separate_from_base_policy(self):
        optional = json.loads(
            (MPA_DIR / "runtime-policy.optional.json").read_text(encoding="utf-8")
        )
        grants = [
            (statement["Effect"], action, statement["Resource"])
            for statement in optional["Statement"]
            for action in statement["Action"]
        ]
        expected = [
            ("Allow", f"agentkit:{action}", ["*"])
            for action in (
                "GetMCPService",
                "ListMCPServices",
                "GetSkillSpace",
                "ListSkillsBySkillSpace",
                "GetSkillVersion",
            )
        ]
        expected.append(("Allow", "tos:GetObject", ["trn:tos:::agentkit-platform-*/*"]))
        self.assertCountEqual(grants, expected)
        base = {a for st in self.policy_doc["Statement"] for a in st["Action"]}
        self.assertTrue(base.isdisjoint(action for _, action, _ in grants))
        self.assertIn("agentkit:ListSkillsBySpaceId", base)

    def test_existing_default_role_only_reads_role(self) -> None:
        self.client.call.return_value = self.role
        self.assertEqual(
            mpa_client.ensure_mpa_runtime_role(self.client, self.account_id),
            (self.role_name, True),
        )
        self.assertEqual(self.client.call.call_args_list, [self.get_role])

    def test_existing_default_role_still_checks_trust(self) -> None:
        self.role["Role"]["TrustPolicyDocument"] = {"Statement": []}
        self.client.call.return_value = self.role
        with self.assertRaisesRegex(RuntimeError, "信任策略"):
            mpa_client.ensure_mpa_runtime_role(self.client, self.account_id)
        self.assertEqual(self.client.call.call_args_list, [self.get_role])

    def test_concurrent_role_creation_is_read_only_after_conflict(self) -> None:
        self.client.call.side_effect = [
            HarnessInfraError("GetRole", "RoleNotFound", "", status_code=404),
            HarnessInfraError("CreateRole", "AlreadyExists", "", status_code=409),
            self.role,
        ]
        self.assertEqual(
            mpa_client.ensure_mpa_runtime_role(self.client, self.account_id),
            (self.role_name, True),
        )
        self.assertEqual(
            self.client.call.call_args_list,
            [self.get_role, call("iam", "CreateRole", ANY), self.get_role],
        )

    def test_create_role_denied_is_not_reuse(self) -> None:
        self.client.call.side_effect = [
            HarnessInfraError("GetRole", "RoleNotFound", "", status_code=404),
            HarnessInfraError("CreateRole", "AccessDenied", "", status_code=403),
        ]
        with self.assertRaises(HarnessInfraError):
            mpa_client.ensure_mpa_runtime_role(self.client, self.account_id)

    def test_create_shared_role_attaches_only_required_policies(self) -> None:
        for concurrent in (False, True):
            with self.subTest(concurrent=concurrent):
                self.client.reset_mock()
                self.client.call.side_effect = [
                    HarnessInfraError("GetRole", "RoleNotFound", "", status_code=404),
                    {},
                    self.role,
                    {"AttachedPolicyMetadata": []},
                    HarnessInfraError(
                        "GetPolicy", "PolicyNotFound", "", status_code=404
                    ),
                    HarnessInfraError(
                        "CreatePolicy", "AlreadyExists", "", status_code=409
                    )
                    if concurrent
                    else {},
                    {"Policy": {"PolicyDocument": json.dumps(self.policy_doc)}},
                    HarnessInfraError(
                        "AttachRolePolicy", "PolicyAttachConflict", "", status_code=409
                    )
                    if concurrent
                    else {},
                    {},
                    {
                        "AttachedPolicyMetadata": [
                            self.expected_binding,
                            self.export_binding,
                        ]
                    },
                ]
                self.assertEqual(
                    mpa_client.ensure_mpa_runtime_role(self.client, self.account_id),
                    (self.role_name, False),
                )
                calls = self.client.call.call_args_list
                self.assertEqual(
                    calls,
                    [
                        self.get_role,
                        call("iam", "CreateRole", ANY),
                        self.get_role,
                        self.get_bindings,
                        self.get_policy,
                        call("iam", "CreatePolicy", ANY),
                        self.get_policy,
                        call(
                            "iam",
                            "AttachRolePolicy",
                            {"RoleName": self.role_name, **self.expected_binding},
                        ),
                        self.attach_export,
                        self.get_bindings,
                    ],
                )
                self.assertEqual(calls[1].args[2]["RoleName"], self.role_name)
                self.assertEqual(calls[5].args[2]["PolicyName"], self.policy_name)
                self.assertEqual(
                    json.loads(calls[5].args[2]["PolicyDocument"]), self.policy_doc
                )

    @patch.object(mpa_client.time, "sleep")
    def test_new_role_waits_for_both_bindings(self, sleep):
        partial = {"AttachedPolicyMetadata": [self.expected_binding]}
        self.client.call.side_effect = [
            HarnessInfraError("GetRole", "RoleNotFound", "", status_code=404),
            {},
            self.role,
            partial,
            {"PolicyDocument": self.policy_doc},
            {},
            partial,
            {"AttachedPolicyMetadata": [self.expected_binding, self.export_binding]},
        ]
        mpa_client.ensure_mpa_runtime_role(self.client, self.account_id)
        self.assertEqual(
            self.client.call.call_args_list[5:],
            [self.attach_export, self.get_bindings, self.get_bindings],
        )
        sleep.assert_called_once_with(2)

    def test_export_policy_denied_is_not_ignored(self):
        self.client.call.side_effect = [
            HarnessInfraError("GetRole", "RoleNotFound", "", status_code=404),
            {},
            self.role,
            {"AttachedPolicyMetadata": [self.expected_binding]},
            {"PolicyDocument": self.policy_doc},
            HarnessInfraError("AttachRolePolicy", "AccessDenied", "", status_code=403),
        ]
        with self.assertRaises(HarnessInfraError):
            mpa_client.ensure_mpa_runtime_role(self.client, self.account_id)
        self.assertEqual(self.client.call.call_args_list[-1], self.attach_export)

    def test_new_shared_role_rejects_unexpected_policy(self) -> None:
        self.client.call.side_effect = [
            HarnessInfraError("GetRole", "RoleNotFound", "", status_code=404),
            {},
            self.role,
            {"AttachedPolicyMetadata": [self.legacy_binding]},
        ]
        with self.assertRaisesRegex(RuntimeError, "新建共享角色 .*VikingdbFullAccess"):
            mpa_client.ensure_mpa_runtime_role(self.client, self.account_id)
        self.assertEqual(
            [args.args[1] for args in self.client.call.call_args_list],
            ["GetRole", "CreateRole", "GetRole", "ListAttachedRolePolicies"],
        )

    def test_rejects_preexisting_same_name_policy_with_different_permissions(
        self,
    ) -> None:
        self.client.call.side_effect = [
            HarnessInfraError("GetRole", "RoleNotFound", "", status_code=404),
            {},
            self.role,
            {"AttachedPolicyMetadata": []},
            {
                "PolicyDocument": {
                    "Statement": [
                        {"Effect": "Allow", "Action": ["*"], "Resource": ["*"]}
                    ]
                }
            },
        ]
        with self.assertRaisesRegex(RuntimeError, "策略 .* 内容与预期冲突"):
            mpa_client.ensure_mpa_runtime_role(self.client, self.account_id)
        self.assertEqual(
            self.client.call.call_args_list,
            [
                self.get_role,
                call("iam", "CreateRole", ANY),
                self.get_role,
                self.get_bindings,
                self.get_policy,
            ],
        )


class DirectMpaModeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.tmp_root = Path(self.tmpdir.name)
        self.state_dir = self.tmp_root / ".local" / "direct-mpa"
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.state_file = self.state_dir / "resources.json"
        self.config_file = self.tmp_root / "config.yaml"
        self.raw_yaml = yaml.safe_load(
            config_module.EXAMPLE_CONFIG_PATH.read_text(encoding="utf-8")
        )
        self.raw_yaml["volcengine"]["access_key"] = _rand_val("ak")
        self.raw_yaml["volcengine"]["secret_key"] = _rand_val("sk")
        self.config_file.write_text(yaml.safe_dump(self.raw_yaml), encoding="utf-8")

        self.env_patch = patch.dict(
            os.environ,
            {
                "HARNESS_INFRA_STATE": str(self.state_file),
                "HARNESS_INFRA_CONFIG": str(self.config_file),
                "HARNESS_INFRA_POLL_INTERVAL_SECONDS": "1",
            },
        )
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(patch.object(mpa, "STATE_DIR", self.state_dir))
        self.stack.enter_context(
            patch.object(mpa, "configure_paths", return_value=self.config_file)
        )
        self.stack.enter_context(patch("common.state.time.sleep"))
        self.stack.enter_context(patch("mpa_client.time.sleep"))
        self.stack.enter_context(patch("mpa.time.sleep"))

    def _new_state(self, client: mpa_client.VolcServiceClient) -> dict:
        self.state_file.unlink(missing_ok=True)
        mpa.secrets_store().remove()
        config = _fake_config()
        return mpa.init_or_load_state(
            client,
            config,
            {
                "exclusive_gateway_id": "g-test-1",
                "name": "mpa-demo",
                "main_image": "registry.example/mpa:v1",
                "worker_image": "registry.example/worker:v1",
                "model": "doubao-seed-evolving",
            },
            create_if_missing=True,
        )

    def test_dry_run_all_commands(self) -> None:
        """所有命令在缺失 config.yaml 且无网络时均可 --dry-run 预览并无副作用。"""
        missing_cfg = self.tmp_root / "does-not-exist.yaml"
        commands = [
            "create-mpa",
            "preflight",
            "create-route",
            "create-database",
            "create-environment",
            "bootstrap-runtime",
            "create-agent",
            "update-agent",
            "create-openviking",
            "create-runtime-template",
            "bind-feishu",
            "verify-worker",
            "create-session",
            "run-sse",
            "status",
            "cleanup",
        ]
        with patch.object(mpa, "configure_paths", return_value=missing_cfg):
            for cmd in commands:
                with self.subTest(cmd=cmd):
                    buf = io.StringIO()
                    with patch("sys.stdout", buf):
                        mpa.execute([cmd, "--dry-run"])
                    self.assertIn(f"direct-mpa ({cmd})", buf.getvalue())
                    self.assertFalse(missing_cfg.exists())

    def test_exclusive_gateway_auto_discovery_and_ambiguity(self) -> None:
        """单可用网关自动发现；0 个或多个可用网关明确报错并列出候选。"""
        client = Mock()
        client.control = ControlConfig(
            _rand_val("ak"),
            _rand_val("sk"),
            "cn-beijing",
            "agentkit",
            "open.volcengineapi.com",
        )

        # 1 个就绪网关自动发现
        def side_effect_one(action, body=None, **_kwargs):
            if action == "ListGatewayInstances":
                return {
                    "Total": 1,
                    "GatewayInstances": [_gateway_row("g-only", "proj-a")],
                }
            raise AssertionError(action)

        client.call_agentkit.side_effect = side_effect_one
        gw = mpa.select_exclusive_gateway(client, "")
        self.assertEqual(gw["id"], "g-only")
        self.assertEqual(gw["subnet_ids"], ["subnet-a", "subnet-b"])
        self.assertEqual(gw["gateway_project"], "proj-a")

        # 2 个就绪网关报错并列出 ID
        def side_effect_two(action, body=None, **_kwargs):
            if action == "ListGatewayInstances":
                return {
                    "Total": 2,
                    "GatewayInstances": [_gateway_row("g-one"), _gateway_row("g-two")],
                }
            raise AssertionError(action)

        client.call_agentkit.side_effect = side_effect_two
        with self.assertRaisesRegex(RuntimeError, "g-one.*g-two"):
            mpa.select_exclusive_gateway(client, "")

        # 0 个可用网关报错
        client.call_agentkit.side_effect = lambda action, body=None, **kw: {
            "Total": 0,
            "GatewayInstances": [],
        }
        with self.assertRaisesRegex(RuntimeError, "未发现就绪的独享"):
            mpa.select_exclusive_gateway(client, "")

        invalid = {**_gateway_row("g-no-private"), "EnablePrivateNetwork": False}
        client.call_agentkit.side_effect = None
        client.call_agentkit.return_value = {
            "Total": 1,
            "GatewayInstances": [invalid],
        }
        with self.assertRaisesRegex(RuntimeError, "不满足公私网或 VPC/子网"):
            mpa.select_exclusive_gateway(client, "")

    def test_gateway_creation_and_im_use_the_requested_ingress(self):
        for private_only in (False, True):
            with self.subTest(private_only=private_only):
                client = Mock()
                client.control = _fake_config().control
                plan = {
                    "vpc_id": "vpc-gw-1",
                    "subnets": [
                        {"zone": "a", "id": "subnet-a"},
                        {"zone": "b", "id": "subnet-b"},
                    ],
                }
                checkpoint = self.tmp_root / "gateway.json"
                row = _gateway_row(project=client.control.project_name or "default")
                row["EnablePublicNetwork"] = not private_only

                def call_gateway(action, body, **kwargs):
                    if action == "ListGatewayInstances":
                        return {"Total": 0, "GatewayInstances": []}
                    if action == "CreateGatewayInstance":
                        self.assertIs(body["EnablePublicNetwork"], not private_only)
                        self.assertIs(body["EnablePrivateNetwork"], True)
                        row["GatewayInstanceName"] = body["GatewayInstanceName"]
                        return {"GatewayInstanceId": row["GatewayInstanceId"]}
                    if action == "GetGatewayInstance":
                        return {"GatewayInstance": row}
                    if action == "CreateIMChannelGateway":
                        self.assertEqual(
                            body["GatewayInstanceId"], row["GatewayInstanceId"]
                        )
                        return {"IMGatewayId": "im-test"}
                    raise AssertionError(action)

                client.call_agentkit.side_effect = call_gateway
                with (
                    patch.object(create_gateway, "choose_network", return_value=plan),
                    patch.object(create_gateway, "wait_network"),
                    patch.object(
                        create_gateway,
                        "im_status",
                        side_effect=[
                            {"Status": "ABSENT"},
                            {"Status": "RUNNING", "IMGatewayId": "im-test"},
                        ],
                    ),
                ):
                    result = create_gateway.prepare(
                        client, "", None, checkpoint, private_only=private_only
                    )
                self.assertIn(
                    "CreateIMChannelGateway",
                    [c.args[0] for c in client.call_agentkit.call_args_list],
                )
                self.assertEqual(result["IMGatewayId"], "im-test")
                self.assertFalse(checkpoint.exists())

    def test_private_gateway_selection_and_resume(self):
        client = mpa_client.VolcServiceClient(_fake_config().control)
        dual = _gateway_row()
        private = {**_gateway_row("g-private"), "EnablePublicNetwork": False}
        with patch.object(
            client,
            "call_agentkit",
            return_value={"Total": 2, "GatewayInstances": [dual, private]},
        ) as api:
            self.assertEqual(
                mpa.select_exclusive_gateway(client)["id"], dual["GatewayInstanceId"]
            )
            selected = mpa.select_exclusive_gateway(client, private_only=True)
            self.assertEqual(selected["id"], "g-private")
            self.assertTrue(selected["private_only"])
            api.return_value = {"Total": 1, "GatewayInstances": [dual]}
            with self.assertRaisesRegex(RuntimeError, "仅开启私网"):
                mpa.select_exclusive_gateway(
                    client, dual["GatewayInstanceId"], private_only=True
                )
            checkpoint = self.tmp_root / "gateway.json"
            with self.assertRaisesRegex(RuntimeError, "仅私网"):
                create_gateway.prepare(
                    client,
                    dual["GatewayInstanceId"],
                    None,
                    checkpoint,
                    private_only=True,
                )
            checkpoint.write_text(json.dumps({"name": "old-plan"}))
            api.reset_mock()
            with self.assertRaisesRegex(RuntimeError, "创建计划"):
                create_gateway.prepare(client, "", None, checkpoint, private_only=True)
            api.assert_not_called()

    def test_private_only_settings_and_no_public_fallback(self):
        config = _fake_config()
        self.assertFalse(
            mpa.load_mpa_settings(SimpleNamespace(), config)["private_only"]
        )
        with patch.object(mpa, "step_preflight") as check:
            mpa.execute(["preflight", "--private-only"])
            self.assertTrue(check.call_args.args[1]["private_only"])
        with patch.object(
            mpa, "_read_yaml", return_value={"mpa": {"private_only": True}}
        ):
            self.assertTrue(
                mpa.load_mpa_settings(SimpleNamespace(), config)["private_only"]
            )
        with self.assertRaisesRegex(ValueError, "mpa.private_only"):
            mpa_client.private_only_enabled({"private_only": "false"}, False)
        rt = {
            "Endpoint": "https://public.example",
            "NetworkConfigurations": [{"NetworkType": "private"}],
        }
        self.assertEqual(mpa_client.runtime_endpoint(rt), rt["Endpoint"])
        with self.assertRaisesRegex(RuntimeError, "私网 Endpoint"):
            mpa_client.MpaRuntimeClient(rt, private_only=True)

    def test_private_session_uses_saved_mode_and_rejects_public_ingress(self):
        client = Mock()
        runtime = {
            "Status": "Ready",
            "Endpoint": "https://public.example",
            "NetworkConfigurations": [
                {"NetworkType": "private", "Endpoint": "https://main-inner.example"}
            ],
            "AuthorizerConfiguration": {
                "KeyAuth": {
                    "ApiKey": _rand_val(),
                    "ApiKeyName": "Authorization",
                    "ApiKeyLocation": "Header",
                }
            },
        }
        client.call_agentkit.return_value = runtime
        state = {
            "resources": {
                "exclusive_gateway": {"id": "g-private", "private_only": True},
                "runtime": {"id": "r-test", "status": "Ready"},
            }
        }
        with patch("mpa_client.requests.request") as http:
            http.return_value.status_code = 200
            http.return_value.json.return_value = {"sessionId": "session-test"}
            mpa.step_create_session(client, state)
            self.assertEqual(
                http.call_args.args[1], "https://main-inner.example/api/v1/sessions"
            )
            runtime["NetworkConfigurations"].append(
                {"NetworkType": "public", "Endpoint": runtime["Endpoint"]}
            )
            with self.assertRaisesRegex(RuntimeError, "仍有公网入口"):
                mpa.step_run_sse(client, state, "test")
            http.assert_called_once()

    def test_create_route_reuses_or_creates_with_409_reconcile(self) -> None:
        """create-route 使用独享网关 ApigGatewayId 调 CreateRoute，并在 409 时回读对账。"""
        config = _fake_config()
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)

        list_calls = 0

        def fake_agentkit(action, body=None, **_kwargs):
            nonlocal list_calls
            if action == "ListGatewayInstances":
                return {"Total": 1, "GatewayInstances": [_gateway_row("g-test-1")]}
            if action == "ListEndpoints":
                list_calls += 1
                if list_calls == 1:
                    return {"Items": []}
                return {
                    "Items": [
                        {
                            "EndpointId": "ep-409",
                            "Name": "ep-name",
                            "Status": "ready",
                            "BaseUrl": "https://apig.example/",
                        }
                    ]
                }
            if action == "CreateRoute":
                self.assertEqual(body, {"ApigGatewayId": "apig-gw-1"})
                raise HarnessInfraError(
                    "CreateRoute", "Conflict", "exists", status_code=409
                )
            raise AssertionError(action)

        with (
            patch.object(client, "call", return_value={"AccountId": "123456"}),
            patch.object(client, "call_agentkit", side_effect=fake_agentkit),
            patch(
                "mpa._list_all",
                side_effect=lambda _c, a, b=None: fake_agentkit(a, b)["Items"],
            ),
        ):
            mpa.step_create_route(
                client,
                state,
                config,
                {"exclusive_gateway_id": "g-test-1", "name": "mpa-demo"},
            )
        self.assertEqual(state["resources"]["endpoint"]["id"], "ep-409")
        self.assertEqual(
            state["resources"]["endpoint"]["base_url"], "https://apig.example"
        )
        self.assertFalse(state["resources"]["endpoint"]["owned"])

    def test_feishu_binding_checks_runtime_gateway_before_requesting_qr(self) -> None:
        client = mpa_client.VolcServiceClient(_fake_config().control)
        state = self._new_state(client)
        state["resources"]["runtime"] = {"id": "rt-1"}
        runtime = {
            "RuntimeId": "rt-1",
            "Status": "Ready",
            "GatewayInstanceId": "g-test",
        }
        config = {
            "RuntimeId": "rt-1",
            "IMChannels": [
                {
                    "ChannelType": "Feishu",
                    "ChannelConfig": {"Feishu": {"AppId": "cli-example"}},
                    "BindingId": "binding-1",
                    "IMChannelResourceId": "im-channel-1",
                }
            ],
        }
        with (
            patch.object(mpa, "STATE_DIR", self.state_dir),
            patch.object(
                client,
                "call_agentkit",
                side_effect=[
                    runtime,
                    {"Status": "RUNNING", "IMGatewayId": "im-1"},
                    config,
                ],
            ) as agentkit,
            patch.object(mpa, "MpaRuntimeClient") as http,
        ):
            http.return_value.request.side_effect = [
                {"id": "binding-1"},
                {"status": "BOUND", "appId": "cli-example"},
                {
                    "appId": "cli-example",
                    "gatewayConfigured": True,
                    "routeConfigured": True,
                    "missingConfiguration": [],
                },
            ]
            mpa.step_bind_feishu(client, state)
        self.assertEqual(
            http.return_value.request.call_args_list[0],
            call(
                "POST",
                "/api/v1/channels/feishu/bindings",
                {"domain": "feishu", "bindingType": "shared"},
            ),
        )
        self.assertEqual(
            agentkit.call_args_list,
            [
                call("GetRuntime", {"RuntimeId": "rt-1"}),
                call("GetIMChannelGatewayStatus", {"GatewayInstanceId": "g-test"}),
                call("GetRuntimeIMChannelConfig", {"RuntimeId": "rt-1"}),
            ],
        )
        self.assertEqual(state["resources"]["feishu_binding"]["status"], "BOUND")

    def test_feishu_add_bot_resumes_pending_and_lists_each_app_once(self) -> None:
        client = mpa_client.VolcServiceClient(_fake_config().control)
        state = self._new_state(client)
        state["resources"].update(
            runtime={"id": "rt-1", "status": "Ready"},
            feishu_binding={"id": "qr-1", "app_id": "app-1", "status": "BOUND"},
        )
        runtime = {"RuntimeId": "rt-1", "Status": "Ready", "GatewayInstanceId": "g-1"}
        im = {"Status": "RUNNING", "IMGatewayId": "im-1"}
        native = {
            "RuntimeId": "rt-1",
            "IMChannels": [
                {
                    "ChannelType": "Feishu",
                    "ChannelConfig": {"Feishu": {"AppId": app_id}},
                    "BindingId": "binding-" + app_id,
                    "IMChannelResourceId": "im-" + app_id,
                }
                for app_id in ("app-1", "app-2")
            ],
        }
        bound = {"status": "BOUND", "appId": "app-2", "bindingType": "private"}
        diag = {
            "appId": "app-2",
            "gatewayConfigured": True,
            "routeConfigured": True,
            "missingConfiguration": [],
        }
        with (
            patch.object(
                client,
                "call_agentkit",
                side_effect=[runtime, im] + [runtime, im, native] * 4,
            ),
            patch.object(mpa, "MpaRuntimeClient") as http,
            patch.object(mpa.webbrowser, "open") as opened,
            patch.object(mpa, "emit") as emit,
        ):
            request = http.return_value.request
            request.side_effect = [
                {"id": "qr-2"},
                TimeoutError("连接中断"),
                {"status": "PENDING", "qrCodeImage": "data:image/png;base64,AA=="},
                bound,
                diag,
                bound,
                diag,
                {"id": "qr-3"},
                bound,
                diag,
                {"id": "qr-4"},
                {"status": "BOUND", "appId": "app-3", "bindingType": "shared"},
                {**diag, "appId": "app-3"},
            ]
            with self.assertRaises(TimeoutError):
                mpa.step_bind_feishu(client, state, new=True, binding_type="private")
            saved = mpa.load_state()
            self.assertNotIn("app_id", saved["resources"]["feishu_binding"])
            self.assertEqual(
                saved["resources"]["feishu_binding"]["binding_type"], "private"
            )
            mpa.step_bind_feishu(client, saved, new=True)
            qr_path = mpa.STATE_DIR / "feishu-bind.html"
            opened.assert_called_once_with(qr_path.as_uri())
            self.assertFalse(qr_path.exists())
            mpa.step_bind_feishu(client, mpa.load_state())
            self.assertEqual(
                request.call_args_list.count(
                    call("GET", "/api/v1/channels/feishu/bindings/qr-2")
                ),
                4,
            )
            mpa.step_bind_feishu(
                client, mpa.load_state(), new=True, binding_type="private"
            )
            saved = mpa.load_state()
            self.assertEqual(
                saved["resources"]["feishu_binding"]["account_resource"], "im-app-2"
            )
            mpa.step_bind_feishu(client, saved, new=True)
            self.assertEqual(
                [
                    c.args[2]["bindingType"]
                    for c in request.call_args_list
                    if c.args[0] == "POST"
                ],
                ["private", "private", "shared"],
            )
            mpa.step_status(mpa.load_state(), json_output=True)
            bots = [
                row
                for row in emit.call_args.kwargs["resources"]
                if row["resource"] == "feishu_binding"
            ]
            self.assertEqual(
                [(row["name"], row["id"], row["binding_type"]) for row in bots],
                [
                    ("app-1", "qr-1", "shared"),
                    ("app-2", "qr-3", "private"),
                    ("app-3", "qr-4", "shared"),
                ],
            )

    def test_feishu_new_preserves_previous_bot_on_failure_and_expiration(self) -> None:
        client = mpa_client.VolcServiceClient(_fake_config().control)
        state = self._new_state(client)
        state["resources"]["runtime"] = {"id": "rt-1"}
        first = {"id": "qr-1", "status": "BOUND"}
        state["resources"]["feishu_binding"] = first
        with (
            patch.object(
                mpa, "_get_ready_runtime", return_value={"GatewayInstanceId": "g-1"}
            ),
            patch.object(
                client,
                "call_agentkit",
                return_value={"Status": "RUNNING", "IMGatewayId": "im-1"},
            ),
            patch.object(mpa, "MpaRuntimeClient") as http,
        ):
            request = http.return_value.request
            with self.assertRaisesRegex(RuntimeError, "缺少 app_id"):
                mpa.step_bind_feishu(client, state, new=True)
            request.assert_not_called()
            first["app_id"] = "app-1"
            with self.assertRaisesRegex(RuntimeError, "--new"):
                mpa.step_bind_feishu(client, state, binding_type="private")
            request.side_effect = [
                {"id": "qr-2"},
                {"status": "FAILED"},
                {"id": "qr-3"},
                {"status": "EXPIRED"},
                {"id": "qr-4"},
                TimeoutError("连接中断"),
            ]
            with self.assertRaisesRegex(RuntimeError, "FAILED"):
                mpa.step_bind_feishu(client, state, new=True)
            with self.assertRaises(TimeoutError):
                mpa.step_bind_feishu(client, mpa.load_state())
            resources = mpa.load_state()["resources"]
            self.assertEqual(resources["previous_feishu_bindings"], {"app-1": first})
            self.assertEqual(resources["feishu_binding"]["id"], "qr-4")
            with self.assertRaisesRegex(RuntimeError, "请先完成当前 shared"):
                mpa.step_bind_feishu(
                    client, mpa.load_state(), new=True, binding_type="private"
                )

    def test_feishu_binding_uses_main_when_native_record_is_unavailable(self) -> None:
        client = Mock()
        runtime = {
            "RuntimeId": "rt-1",
            "Status": "Ready",
            "GatewayInstanceId": "g-test",
        }
        native_empty = {"RuntimeId": "rt-1", "IMChannels": []}
        matching_row = {
            "ChannelType": "Feishu",
            "ChannelConfig": {"Feishu": {"AppId": "cli-example"}},
            "BindingId": "binding-1",
        }
        main_ready = {
            "appId": "cli-example",
            "gatewayConfigured": True,
            "routeConfigured": True,
            "missingConfiguration": [],
        }
        cases = (
            ("empty", native_empty, main_ready, ""),
            (
                "access denied",
                HarnessInfraError(
                    "GetRuntimeIMChannelConfig", "AccessDenied", "", status_code=403
                ),
                main_ready,
                "",
            ),
            (
                "no matching App",
                {
                    **native_empty,
                    "IMChannels": [
                        {
                            **matching_row,
                            "ChannelConfig": {"Feishu": {"AppId": "cli-other"}},
                        },
                    ],
                },
                main_ready,
                "",
            ),
            (
                "missing Main route",
                native_empty,
                {**main_ready, "routeConfigured": False},
                "Main 飞书渠道诊断未通过",
            ),
            (
                "wrong App",
                native_empty,
                {**main_ready, "appId": "cli-other"},
                "Main 飞书渠道诊断未通过",
            ),
            (
                "wrong Runtime",
                {**native_empty, "RuntimeId": "rt-other"},
                main_ready,
                "其他 Runtime",
            ),
            (
                "incomplete matching record",
                {**native_empty, "IMChannels": [matching_row]},
                main_ready,
                "不完整或重复",
            ),
        )
        for label, native, diag, error in cases:
            with (
                self.subTest(label),
                patch.object(mpa, "STATE_DIR", self.state_dir),
                patch.object(mpa, "MpaRuntimeClient") as http,
                patch.object(mpa, "emit") as emit,
            ):
                state = {
                    "resources": {
                        "runtime": {"id": "rt-1"},
                        "feishu_binding": {"id": "qr-1", "status": "BOUND"},
                    },
                }
                client.call_agentkit.side_effect = [
                    runtime,
                    {"Status": "RUNNING", "IMGatewayId": "im-1"},
                    native,
                ]
                http.return_value.request.side_effect = [
                    {"status": "BOUND", "appId": "cli-example"},
                    diag,
                ]
                if error:
                    with self.assertRaisesRegex(RuntimeError, error):
                        mpa.step_bind_feishu(client, state, json_output=True)
                else:
                    mpa.step_bind_feishu(client, state, json_output=True)
                    self.assertEqual(
                        [invocation.args[0] for invocation in emit.call_args_list],
                        ["step", "warning", "completed"],
                    )
                    self.assertEqual(
                        http.return_value.request.call_args_list,
                        [
                            call("GET", "/api/v1/channels/feishu/bindings/qr-1"),
                            call(
                                "GET",
                                "/api/v1/channels/feishu/diagnostics?appId=cli-example",
                            ),
                        ],
                    )

    def test_feishu_binding_stops_before_qr_if_im_is_not_ready(self) -> None:
        client = Mock()
        state = {"resources": {"runtime": {"id": "rt-1"}}}
        ready_runtime = {"RuntimeId": "rt-1", "Status": "Ready"}
        for responses, message in (
            ([ready_runtime], "缺少独享网关 ID"),
            (
                [
                    {**ready_runtime, "GatewayInstanceId": "g-test"},
                    {"Status": "CREATING"},
                ],
                "IM 通道未就绪",
            ),
            (
                [
                    {**ready_runtime, "GatewayInstanceId": "g-test"},
                    {"Status": "RUNNING"},
                ],
                "IM 通道未就绪",
            ),
        ):
            with (
                self.subTest(responses=responses),
                patch.object(mpa, "MpaRuntimeClient") as http,
            ):
                client.call_agentkit.side_effect = responses
                with self.assertRaisesRegex(RuntimeError, message):
                    mpa.step_bind_feishu(client, state)
                http.assert_not_called()
                self.assertNotIn("feishu_binding", state["resources"])

    def test_create_agent_reuses_explicit_model_key_and_uses_create_agent_api(
        self,
    ) -> None:
        """显式配置模型 Key 时跳过 ark:CreateApiKey，并使用 CreateAgent 与 SkillSpace。"""
        explicit_agent_val = _rand_val("agent")
        explicit_env_val = _rand_val("env")
        for label, cfg_kwargs, extra_env, expected_val in (
            (
                "agent.model[0].apiKey",
                {"explicit_model_val": explicit_agent_val},
                {},
                explicit_agent_val,
            ),
            (
                "runtime_template.envs.MODEL_API_KEY",
                {"runtime_model_val": "${TEST_MPA_ARK_KEY}"},
                {"TEST_MPA_ARK_KEY": explicit_env_val},
                explicit_env_val,
            ),
        ):
            with self.subTest(source=label), patch.dict(os.environ, extra_env):
                config = _fake_config(**cfg_kwargs)
                client = mpa_client.VolcServiceClient(config.control)
                state = self._new_state(client)
                state["resources"]["environment"] = {"id": "env-1", "status": "Active"}
                state["resources"]["exclusive_gateway"] = {
                    "gateway_project": "gw-project"
                }
                state["resources"]["runtime"] = {"id": "r-main"}

                calls: list[tuple[str, str, dict]] = []

                def fake_call(svc, action, params=None, *, recorded=calls, **_kw):
                    recorded.append((svc, action, params or {}))
                    if svc == "sts" and action == "GetCallerIdentity":
                        return {"AccountId": "210001"}
                    raise AssertionError(f"unexpected {svc}:{action}")

                def fake_agentkit(action, body=None, *, recorded=calls, **_kw):
                    recorded.append(("agentkit", action, body or {}))
                    if action == "CreateAgent":
                        return {
                            "AgentID": "ag-1",
                            "Name": "mpa-demo-agent",
                            "AgentVersion": 1,
                            "Status": "Active",
                        }
                    if action == "ListSkillSpaces":
                        return {"Items": [], "TotalCount": 0}
                    if action == "CreateSkillSpace":
                        self.assertEqual(body["ProjectName"], "gw-project")
                        return {"Id": "ss-1"}
                    raise AssertionError(action)

                probe_resp = Mock(status_code=200)
                probe_resp.json.return_value = {
                    "choices": [{"message": {"content": "OK"}}]
                }
                with (
                    patch.object(client, "call", side_effect=fake_call),
                    patch.object(client, "call_agentkit", side_effect=fake_agentkit),
                    patch("mpa.requests.post", return_value=probe_resp) as post_mock,
                ):
                    mpa.step_create_agent(
                        client,
                        state,
                        config,
                        {
                            "model": "doubao-seed-evolving",
                            "agent_name": "咖啡品鉴大师",
                            "agent_description": "精品咖啡品鉴与冲煮顾问",
                        },
                    )

                self.assertFalse(any(a == "CreateApiKey" for _, a, _ in calls))
                self.assertFalse(any(a == "CreateHarness" for _, a, _ in calls))
                create_agent_call = next(b for _, a, b in calls if a == "CreateAgent")
                self.assertEqual(create_agent_call["Name"], "咖啡品鉴大师")
                self.assertEqual(
                    create_agent_call["Description"], "精品咖啡品鉴与冲煮顾问"
                )
                self.assertEqual(create_agent_call["EnvironmentId"], "env-1")
                self.assertEqual(create_agent_call["RuntimeId"], "r-main")
                for legacy_field in (
                    "Model",
                    "System",
                    "Tools",
                    "McpServers",
                    "Skills",
                ):
                    self.assertNotIn(legacy_field, create_agent_call)
                payload = create_agent_call["Payload"]
                self.assertEqual(payload["tools"], config.harness.tools)
                self.assertEqual(payload["model"][0]["model"], "doubao-seed-evolving")
                self.assertEqual(
                    payload["model"][0]["apiKey"],
                    explicit_agent_val if label == "agent.model[0].apiKey" else "",
                )
                self.assertEqual(state["resources"]["agent"]["id"], "ag-1")
                self.assertEqual(state["resources"]["model_key"]["owned"], False)
                self.assertTrue(post_mock.called)
                self.assertEqual(
                    mpa.secrets_store().load()["model_api_key"], expected_val
                )
                self.assertNotIn(
                    expected_val, self.state_file.read_text(encoding="utf-8")
                )

    def test_create_agent_auto_creates_ark_key_when_omitted(self) -> None:
        """未显式提供模型 Key 时，自动调用 ark:CreateApiKey + GetRawApiKey 并探活。"""
        config = _fake_config()
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)
        state["resources"]["environment"] = {"id": "env-1", "status": "Active"}
        state["resources"]["runtime"] = {"id": "r-main"}
        ark_val = _rand_val("ark")

        def fake_call(svc, action, params=None, **_kw):
            if svc == "sts" and action == "GetCallerIdentity":
                return {"AccountId": "210001"}
            if svc == "ark" and action == "CreateApiKey":
                return {"Id": 9988}
            if svc == "ark" and action == "GetRawApiKey":
                self.assertEqual(params["Id"], 9988)
                return {"ApiKey": ark_val}
            raise AssertionError((svc, action))

        def fake_agentkit(action, body=None, **_kw):
            if action == "CreateAgent":
                self.assertEqual(body["Payload"]["model"][0]["apiKey"], ark_val)
                self.assertEqual(body["Payload"]["model"][0]["apiKeyName"], "")
                return {"AgentID": "ag-2", "AgentVersion": 1, "Status": "Active"}
            if action == "ListSkillSpaces":
                return {
                    "Items": [{"Id": "ss-reused", "Name": body["Filter"]["Name"]}],
                    "TotalCount": 1,
                }
            raise AssertionError(action)

        probe_resp = Mock(status_code=200)
        probe_resp.json.return_value = {"choices": [{"text": "OK"}]}
        with (
            patch.object(client, "call", side_effect=fake_call),
            patch.object(client, "call_agentkit", side_effect=fake_agentkit),
            patch("mpa.requests.post", return_value=probe_resp),
        ):
            mpa.step_create_agent(
                client, state, config, {"model": "doubao-seed-evolving"}
            )

        self.assertEqual(state["resources"]["model_key"]["id"], "9988")
        self.assertTrue(state["resources"]["model_key"]["owned"])
        self.assertEqual(mpa.secrets_store().load()["model_api_key"], ark_val)
        self.assertNotIn(ark_val, self.state_file.read_text(encoding="utf-8"))
        self.assertFalse(state["resources"]["skill_space"]["owned"])

    def test_automatic_ark_key_refuses_custom_model_origin(self) -> None:
        config = _fake_config(
            model_base_url="https://ark.cn-beijing.volces.com.example.org/api/v3"
        )
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)
        state["resources"]["runtime"] = {"id": "r-main"}
        with (
            patch.object(client, "call", return_value={"AccountId": "210001"}) as cp,
            patch("mpa.requests.post") as post,
            self.assertRaisesRegex(RuntimeError, "自定义 modelBaseUrl"),
        ):
            mpa.step_create_agent(client, state, config, {"model": config.model_id})
        cp.assert_called_once_with("sts", "GetCallerIdentity")
        post.assert_not_called()
        self.assertNotIn("model_key", state["resources"])

    def test_create_agent_requires_bootstrapped_runtime(self) -> None:
        config = _fake_config()
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)
        with (
            patch.object(client, "call", return_value={"AccountId": "210001"}),
            patch.object(client, "call_agentkit") as agentkit,
            patch.object(mpa, "_resolve_model_key") as resolve_model_key,
            self.assertRaisesRegex(RuntimeError, "bootstrap-runtime"),
        ):
            mpa.step_create_agent(client, state, config, {"model": config.model_id})
        agentkit.assert_not_called()
        resolve_model_key.assert_not_called()

    def test_only_runtime_commands_require_complete_private_network(self):
        self.raw_yaml["runtime_template"]["network"] = {"subnet_id": "subnet-c"}
        self.config_file.write_text(yaml.safe_dump(self.raw_yaml), encoding="utf-8")
        with (
            patch.object(mpa, "init_or_load_state", return_value={}),
            patch.object(mpa, "step_create_database") as create_database,
        ):
            mpa.execute(["create-database"])
        create_database.assert_called_once()
        for command in (
            "create-mpa",
            "bootstrap-runtime",
            "create-runtime-template",
            "preflight",
        ):
            with (
                self.subTest(command=command),
                self.assertRaisesRegex(RuntimeError, "必须同时填写"),
            ):
                mpa.execute([command])
        self.raw_yaml["runtime_template"]["network"] = {"vpc_id": "vpc-out"}
        self.config_file.write_text(yaml.safe_dump(self.raw_yaml), encoding="utf-8")
        with self.assertRaisesRegex(RuntimeError, "必须同时填写"):
            mpa.execute(["create-mpa"])

    def test_runtime_egress_from_yaml(self):
        network = self.raw_yaml["runtime_template"]["network"]
        for options, expected in (
            ({}, None),
            ({"use_private_network": False, "vpc_id": "", "subnet_id": ""}, None),
            (
                {
                    "use_private_network": False,
                    "vpc_id": "vpc-out",
                    "subnet_id": "subnet-c",
                    "security_group_ids": [],
                },
                ["subnet-c"],
            ),
            (
                {
                    "vpc_id": "vpc-out",
                    "subnet_id": "subnet-c",
                },
                ["subnet-c"],
            ),
            (
                {
                    "vpc_id": "vpc-out",
                    "subnet_ids": ["subnet-c", "subnet-d"],
                },
                ["subnet-c", "subnet-d"],
            ),
        ):
            network.clear()
            network.update(options)
            self.config_file.write_text(yaml.safe_dump(self.raw_yaml), encoding="utf-8")
            with (
                self.subTest(options=options),
                patch.object(mpa, "init_or_load_state", return_value={}),
                patch.object(mpa, "step_create_runtime_template") as create,
            ):
                mpa.execute(["bootstrap-runtime"])
                settings = create.call_args.args[3]
                self.assertEqual(
                    settings["runtime_egress_vpc"],
                    {
                        "VpcId": "vpc-out",
                        "SubnetIds": expected,
                        "EnableSharedInternetAccess": False,
                    }
                    if expected
                    else None,
                )

    def test_invalid_runtime_security_group_fails_before_cloud_calls(self):
        for value in ("sg-a", None, [""], ["sg-a,sg-b"], ["sg-a", "sg-b"], ["vpc-a"]):
            self.raw_yaml["runtime_template"]["network"] = {"security_group_ids": value}
            self.config_file.write_text(yaml.safe_dump(self.raw_yaml), encoding="utf-8")
            with (
                self.subTest(value=value),
                patch.object(mpa, "VolcServiceClient") as client,
                self.assertRaisesRegex((RuntimeError, TypeError), "security_group_ids"),
            ):
                mpa.execute(["preflight"])
            client.assert_not_called()

    def test_runtime_security_group_inherits_gateway_network(self):
        self._check_runtime_template(private_only=False, inherit=True)

    def test_create_runtime_template_payload_and_reserved_env_filtering(self) -> None:
        """验证 CreateRuntimeTemplate 字段适配、保留 env 过滤、二阶段发布与去除 O11Y 变量。"""
        self._check_runtime_template(private_only=False)

    def test_private_runtime_uses_private_callback_and_health_on_resume(self):
        self._check_runtime_template(private_only=True)

    def _check_runtime_template(self, *, private_only, inherit=False):
        base_url = (
            "https://main-inner.example" if private_only else "https://main.example"
        )
        role_name = "DirectMpaMainRuntime"
        model_val = _rand_val("model")
        env_val = _rand_val("env")
        mcp_val = _rand_val("mcp")
        rt_val = _rand_val("rt")
        config = _fake_config(explicit_model_val=model_val)
        network = self.raw_yaml["runtime_template"]["network"]
        network["security_group_ids"] = ["sg-mpa-a"]
        if not inherit:
            network.update(vpc_id="vpc-configured", subnet_ids=["subnet-c", "subnet-d"])
        expected_vpc = "vpc-gw-1" if inherit else "vpc-configured"
        expected_subnets = (
            ["subnet-a", "subnet-b"] if inherit else ["subnet-c", "subnet-d"]
        )
        self.config_file.write_text(yaml.safe_dump(self.raw_yaml), encoding="utf-8")
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)
        state["resources"].update(
            exclusive_gateway={
                "id": "g-test-1",
                "private_only": private_only,
                "vpc_id": "vpc-gw-1",
                "subnet_ids": ["subnet-a", "subnet-b"],
                "apig_gateway_id": "apig-gw-1",
                "gateway_project": "gw-project",
            },
            endpoint={
                "id": "ep-1",
                "base_url": "https://apig.example",
                "status": "ready",
            },
            session_store={
                "id": "ss-pg",
                "status": "Ready",
                "project_name": "gw-project",
            },
            environment={"id": "env-1", "status": "Active"},
            tool={"id": "tool-1", "status": "Ready"},
            api_key={"id": "key-1", "status": "active"},
        )
        mpa.secrets_store().save(
            {
                "environment_key": env_val,
                "mcp_secret": mcp_val,
            }
        )

        captured: dict = {}
        runtime_image = "registry.example/mpa:v1"
        runtime_network = {
            "VpcId": "vpc-gw-1",
            "SubnetIds": ["subnet-a", "subnet-b"],
        }
        egress = {
            "EnablePrivateNetwork": True,
            "VpcConfiguration": {
                "VpcId": expected_vpc,
                "SubnetIds": expected_subnets[::-1],
                "SecurityGroupIds": ["sg-mpa-a"],
            },
        }

        def fake_agentkit(action, body=None, *, project_name="", **_kw):
            if action == "CreateRuntimeTemplate":
                captured["create_project"] = project_name
                captured["create_body"] = deepcopy(body)
                return {"RuntimeId": "rt-1", "Status": "Creating"}
            if action == "GetRuntime":
                updated = "update_body" in captured
                base_rt = {
                    "EgressNetworkConfiguration": egress,
                    "RuntimeId": "rt-1",
                    "SessionStoreId": "ss-pg",
                    "Name": "mpa-demo-main",
                    "Status": "Ready" if updated else "UnReleased",
                    "ArtifactUrl": runtime_image,
                    "RoleName": role_name,
                    "GatewayMode": "Exclusive",
                    "GatewayInstanceId": "g-test-1",
                    "ApmplusEnable": True,
                    "MaxConcurrency": 100,
                    "AuthorizerConfiguration": {
                        "KeyAuth": {
                            "ApiKey": rt_val,
                            "ApiKeyName": "Authorization",
                            "ApiKeyLocation": "Header",
                        }
                    },
                    "NetworkConfigurations": [
                        {"NetworkType": "public", "Endpoint": "https://main.example"},
                        {
                            "NetworkType": "private",
                            "Endpoint": "https://main-inner.example/",
                            "VpcConfiguration": runtime_network,
                        },
                    ],
                }
                if private_only:
                    base_rt["NetworkConfigurations"].pop(0)
                if not updated:
                    base_rt["Envs"] = [
                        {"Key": k, "Value": v}
                        for k, v in captured["create_body"]["Envs"].items()
                    ]
                else:
                    base_rt["Envs"] = captured["update_body"]["Envs"]
                    base_rt["Tags"] = captured["update_body"]["Tags"]
                base_rt["Envs"] = [
                    *base_rt["Envs"],
                    {
                        "Key": "DATABASE_POSTGRESQL_HOST",
                        "Value": "injected.example.com",
                    },
                ]
                return base_rt
            if action == "CreateAgent":
                self.assertEqual(body["RuntimeId"], "rt-1")
                self.assertEqual(body["EnvironmentId"], "env-1")
                return {"AgentID": "ag-1", "AgentVersion": 1, "Status": "Active"}
            if action == "ListSkillSpaces":
                return {"Items": [], "TotalCount": 0}
            if action == "CreateSkillSpace":
                return {"Id": "ss-1"}
            if action == "UpdateRuntime":
                captured["update_body"] = deepcopy(body)
                return {"RuntimeId": "rt-1"}
            raise AssertionError(action)

        tag_calls: list[dict] = []

        def fake_call(svc, action, params=None, **_kw):
            if svc == "sts" and action == "GetCallerIdentity":
                return {"AccountId": "210001"}
            if svc == "iam" and action == "GetRole":
                self.assertEqual(params, {"RoleName": role_name})
                return {
                    "Role": {
                        "RoleName": role_name,
                        "Trn": f"trn:iam::210001:role/{role_name}",
                        "TrustPolicyDocument": mpa_client.MPA_TRUST_POLICY,
                    },
                }
            if svc == "tag" and action == "TagResources":
                tag_calls.append(params or {})
                return {}
            raise AssertionError((svc, action))

        health_resp = Mock(status_code=200, content=b'{"status":"healthy"}')
        health_resp.json.return_value = {"status": "healthy"}
        settings = {
            **mpa.load_mpa_settings(
                SimpleNamespace(command="create-mpa", disable_openviking=True), config
            ),
            "main_image": "registry.example/mpa:v1",
            "worker_image": "registry.example/worker:v1",
            "model": "doubao-seed-evolving",
            "runtime_role_name": role_name,
        }

        with (
            patch.object(client, "call", side_effect=fake_call),
            patch.object(
                client, "call_agentkit", side_effect=fake_agentkit
            ) as agentkit,
            patch("mpa_client.requests.request", return_value=health_resp) as http,
        ):
            with (
                patch.object(mpa, "secrets_store", return_value=Mock(load=lambda: {})),
                self.assertRaisesRegex(
                    RuntimeError, "缺少 PG、Worker Key 或 MCP Secret"
                ),
            ):
                mpa.step_create_runtime_template(
                    client, state, config, settings, bootstrap_only=True
                )
            agentkit.assert_not_called()
            mpa.step_create_runtime_template(
                client,
                state,
                config,
                {**settings, "openviking_enabled": True},
                bootstrap_only=True,
            )
            self.assertEqual(state["resources"]["runtime"]["status"], "Bootstrapped")
            self.assertEqual(state["resources"]["runtime"]["id"], "rt-1")
            self.assertNotIn("agent", state["resources"])
            self.assertNotIn("model_api_key", mpa.secrets_store().load())
            http.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, "尚未发布"):
                mpa._get_ready_runtime(client, state)
            state = mpa.load_state()
            mpa.step_create_runtime_template(
                client, state, config, settings, bootstrap_only=True
            )
            mpa.step_create_agent(
                client, state, config, settings, skip_model_probe=True
            )
            incomplete_secrets = mpa.secrets_store().load()
            incomplete_secrets.pop("model_api_key")
            with (
                patch.object(
                    mpa,
                    "secrets_store",
                    return_value=Mock(load=lambda: incomplete_secrets),
                ),
                self.assertRaisesRegex(RuntimeError, "缺少 Model Key"),
            ):
                mpa.step_create_runtime_template(client, state, config, settings)
            mpa.step_create_runtime_template(
                client, state, config, settings, skip_verify=True
            )
            self.assertEqual(http.called, not private_only)
            self.assertEqual(state["resources"]["runtime"]["endpoint"], base_url)
            self.assertEqual(
                [
                    call.args[0]
                    for call in agentkit.call_args_list
                    if call.args[0] != "GetRuntime"
                ],
                [
                    "CreateRuntimeTemplate",
                    "CreateAgent",
                    "ListSkillSpaces",
                    "CreateSkillSpace",
                    "UpdateRuntime",
                ],
            )
            runtime_image = "registry.example/mpa:v2"
            settings.pop("runtime_egress_vpc")
            agentkit.reset_mock()
            with patch.object(mpa, "pin_images") as pin_images:
                resumed = mpa.step_create_runtime_template(
                    client, state, _fake_config(explicit_model_val=model_val), settings
                )
            pin_images.assert_not_called()
            self.assertEqual(http.call_args.args[:2], ("GET", base_url + "/health"))
            self.assertEqual(resumed["ArtifactUrl"], runtime_image)
            self.assertEqual(
                [invocation.args[0] for invocation in agentkit.call_args_list],
                ["GetRuntime", "GetRuntime"],
            )
            # 旧部署未指定安全组，允许平台返回托管组。
            recorded = state["resources"]["runtime"]["egress_vpc_configuration"]
            self.assertEqual(recorded["SecurityGroupIds"], ["sg-mpa-a"])
            with patch.dict(recorded):
                recorded.pop("SecurityGroupIds")
                mpa.step_create_runtime_template(
                    client, state, config, settings, bootstrap_only=True
                )
            for groups in (None, ["sg-other"]):
                with patch.dict(egress["VpcConfiguration"]) as actual:
                    if groups is None:
                        actual.pop("SecurityGroupIds")
                    else:
                        actual["SecurityGroupIds"] = groups
                    with self.assertRaisesRegex(
                        RuntimeError, "SecurityGroupIds.*sg-mpa-a"
                    ):
                        mpa.step_create_runtime_template(
                            client, state, config, settings, bootstrap_only=True
                        )
            for wrong in (
                {},
                {
                    "EnablePrivateNetwork": True,
                    "VpcConfiguration": {"VpcId": "vpc-other"},
                },
                {
                    "EnablePrivateNetwork": True,
                    "VpcConfiguration": {
                        "VpcId": expected_vpc,
                        "SubnetIds": expected_subnets[:1],
                    },
                },
            ):
                with (
                    patch.dict(egress, wrong, clear=True),
                    self.assertRaisesRegex(
                        RuntimeError, f"Runtime 出口.*{expected_vpc}"
                    ),
                ):
                    mpa.step_create_runtime_template(
                        client,
                        state,
                        _fake_config(explicit_model_val=model_val),
                        settings,
                        bootstrap_only=True,
                    )
            runtime_network.update(VpcId="vpc-other")
            agentkit.reset_mock()
            with self.assertRaisesRegex(
                RuntimeError, r"预期 VpcId=vpc-gw-1.*实际 VpcId=vpc-other"
            ):
                mpa.step_create_runtime_template(
                    client, state, config, settings, bootstrap_only=True
                )
            agentkit.assert_called_once_with("GetRuntime", {"RuntimeId": "rt-1"})

        self.assertEqual(captured["create_project"], "gw-project")
        create_body = captured["create_body"]
        self.assertIs(create_body["ApmplusEnable"], True)
        self.assertEqual(create_body["RoleName"], role_name)
        self.assertEqual(state["config"]["role_name"], role_name)
        self.assertFalse(state["resources"]["runtime_role"]["shared"])
        self.assertFalse(state["resources"]["runtime_role"]["owned"])
        self.assertEqual(create_body["ImageUrl"], "registry.example/mpa:v1")
        self.assertNotIn("ArtifactUrl", create_body)
        self.assertEqual(
            create_body["Resources"],
            {"CpuMilli": 2000, "MemoryMiB": 4096, "MinReplicas": 1, "MaxReplicas": 1},
        )
        self.assertEqual(create_body["GatewayMode"], "Exclusive")
        self.assertEqual(create_body["GatewayInstanceId"], "g-test-1")
        self.assertEqual(
            create_body["EgressNetworkConfiguration"],
            {
                "EnablePrivateNetwork": True,
                "VpcConfiguration": {
                    "VpcId": expected_vpc,
                    "SubnetIds": expected_subnets,
                    "SecurityGroupIds": ["sg-mpa-a"],
                    "EnableSharedInternetAccess": False,
                },
            },
        )
        self.assertNotIn("EgressNetworkConfiguration", captured["update_body"])
        self.assertEqual(create_body["Command"], "bash /app/run-runtime.sh")
        self.assertIs(
            create_body["NetworkConfiguration"]["EnablePublicNetwork"], not private_only
        )
        self.assertIs(create_body["NetworkConfiguration"]["EnablePrivateNetwork"], True)
        vpc = create_body["NetworkConfiguration"]["VpcConfiguration"]
        self.assertEqual(vpc["VpcId"], "vpc-gw-1")
        self.assertEqual(vpc["SubnetIds"], ["subnet-a", "subnet-b"])
        self.assertNotIn("SecurityGroupIds", vpc)
        self.assertIs(vpc["EnableSharedInternetAccess"], False)
        self.assertIsInstance(create_body["Envs"], dict)
        self.assertEqual(create_body["SessionStoreId"], "ss-pg")
        self.assertTrue(set(create_body["Envs"]).isdisjoint(mpa_client.PG_ALL_KEYS))
        self.assertNotIn("DATABASE_POSTGRESQL_HOST", create_body["Envs"])
        for key in (
            "MPA_HARNESS_ID",
            "MPA_AKX_DEFAULT_AGENT_ID",
            "SKILL_SPACE_ID",
            "MODEL_AGENT_API_KEY",
        ):
            self.assertNotIn(key, create_body["Envs"])
        self.assertEqual(create_body["Envs"]["CLAW_SPACE_ID"], "csi-210001")
        self.assertNotIn("O11YAGENT_ATTR_CLAW_SPACE_ID", create_body["Envs"])
        for key in create_body["Envs"]:
            self.assertFalse(key.upper().startswith(mpa.RESERVED_ENV_PREFIXES), key)
            self.assertNotIn(key.upper(), mpa.RESERVED_ENV_KEYS)

        update_body = captured["update_body"]
        self.assertIs(update_body["ApmplusEnable"], True)
        self.assertTrue(update_body["ReleaseEnable"])
        self.assertEqual(update_body["SessionStoreId"], "ss-pg")
        self.assertIsInstance(update_body["Envs"], list)
        update_env_map = {item["Key"]: item["Value"] for item in update_body["Envs"]}
        for key in (
            "AGENTNATIVE_MANAGED_AUTH",
            "AGENTNATIVE_SERVER_URL",
            "MPA_WORKLOAD_POOL_NAME",
            "MPA_WORKLOAD_IDENTITY_NAME",
        ):
            self.assertNotIn(key, create_body["Envs"])
            self.assertNotIn(key, update_env_map)
        self.assertTrue(set(update_env_map).isdisjoint(mpa_client.PG_ALL_KEYS))
        self.assertFalse(
            any(k.startswith("DATABASE_POSTGRESQL_") for k in update_env_map)
        )
        self.assertEqual(update_env_map["AGENTKIT_RUNTIME_ID"], "rt-1")
        self.assertEqual(update_env_map["ANTHROPIC_BASE_URL"], "https://apig.example")
        self.assertEqual(update_env_map["ANTHROPIC_ENVIRONMENT_KEY"], env_val)
        self.assertEqual(update_env_map["MA_SANDBOX_ENVIRONMENT_KEY"], env_val)
        self.assertEqual(
            update_env_map["CODEX_WORKER_MCP_PUBLIC_URL"], base_url + "/mcp/"
        )
        self.assertEqual(update_env_map["A2A_PUBLIC_URL"], base_url)
        self.assertEqual(
            update_env_map["MPA_CODEX_WORKER_ENDPOINT_PREFERENCE"],
            "private" if private_only else "public",
        )
        for key in (
            "MPA_CODEX_WORKER_ALLOW_PUBLIC_FALLBACK",
            "MPA_FEISHU_EXCLUSIVE_PUBLIC_IM_ENDPOINT",
        ):
            self.assertEqual(update_env_map[key], "false" if private_only else "true")
        self.assertEqual(update_env_map["CODEX_MCP_RUNTIME_API_KEY"], rt_val)
        self.assertEqual(update_env_map["MPA_HARNESS_ID"], "ag-1")
        self.assertEqual(update_env_map["MPA_AKX_DEFAULT_AGENT_ID"], "ag-1")
        self.assertEqual(update_env_map["SKILL_SPACE_ID"], "ss-1")
        self.assertEqual(update_env_map["MODEL_AGENT_API_KEY"], model_val)
        self.assertEqual(update_env_map["MPA_META_STARTUP_ENABLED"], "true")
        self.assertNotIn("O11YAGENT_ATTR_CLAW_SPACE_ID", update_env_map)
        self.assertEqual(len(tag_calls), 2)
        self.assertEqual(
            tag_calls[0]["ResourceTrnList"],
            ["trn:agentkit:cn-beijing:210001:runtime/rt-1"],
        )

    def test_reconcile_runtime_by_name_accepts_existing_image_and_checks_identity(
        self,
    ) -> None:
        client = Mock()
        secret = _rand_val("mcp")
        runtime = {
            "RuntimeId": "rt-1",
            "RoleName": "DirectMpaMainRuntime",
            "ArtifactUrl": "registry.example/mpa:v2",
            "GatewayMode": "Exclusive",
            "GatewayInstanceId": "g-test-1",
            "NetworkConfigurations": [
                {
                    "NetworkType": "private",
                    "VpcConfiguration": {
                        "VpcId": "vpc-gw-1",
                        "SubnetIds": ["subnet-a"],
                    },
                }
            ],
            "Envs": {
                "MCP_TOKEN_SECRET": secret,
                "MPA_FEISHU_EXCLUSIVE_GATEWAY_ID": "g-test-1",
                "MPA_FEISHU_EXCLUSIVE_PUBLIC_IM_ENDPOINT": "true",
                "IM_GATEWAY_STARTUP_ENABLED": "false",
            },
        }
        lookup = {"AgentKitRuntimes": [{"Name": "mpa-demo-main", "RuntimeId": "rt-1"}]}
        expected = {
            "runtime_name": "mpa-demo-main",
            "runtime_project": "gw-project",
            "role_name": "DirectMpaMainRuntime",
            "gateway_id": "g-test-1",
            "vpc_id": "vpc-gw-1",
            "subnet_ids": ["subnet-a"],
        }
        client.call_agentkit.side_effect = [lookup, runtime, lookup, runtime]
        recovered = mpa._reconcile_runtime_by_name(
            client, mcp_secret=secret, **expected
        )
        self.assertEqual(recovered["RuntimeId"], "rt-1")
        self.assertEqual(recovered["ArtifactUrl"], "registry.example/mpa:v2")
        with self.assertRaisesRegex(RuntimeError, "云端同名 Runtime 与本轮部署身份"):
            mpa._reconcile_runtime_by_name(
                client, mcp_secret=_rand_val("mcp"), **expected
            )

    def test_resume_custom_role_without_flag_does_not_prepare_shared_role(self) -> None:
        client = Mock()
        role_name = "DirectMpaMainRuntime"
        state = self._new_state(mpa_client.VolcServiceClient(_fake_config().control))
        state["config"]["role_name"] = role_name
        state["resources"].update(
            runtime_role={"id": role_name, "shared": False},
            **{
                key: {"id": f"{key}-1"}
                for key in (
                    "exclusive_gateway",
                    "endpoint",
                    "postgres",
                    "environment",
                    "tool",
                    mpa.WORKER_CRED_RESOURCE,
                    "agent",
                    "skill_space",
                )
            },
        )
        mpa.secrets_store().save(
            {
                "pg": {"PGHOST": "pg.example"},
                "environment_key": _rand_val("worker"),
                "model_api_key": _rand_val("model"),
                "mcp_secret": _rand_val("mcp"),
            }
        )
        with (
            patch.object(mpa, "ensure_account_id", return_value="210001"),
            patch.object(
                mpa,
                "verify_existing_mpa_runtime_role",
                side_effect=RuntimeError("iam read failed"),
            ) as verify,
            patch.object(mpa, "ensure_mpa_runtime_role") as shared,
        ):
            with self.assertRaisesRegex(RuntimeError, "iam read failed"):
                mpa.step_create_runtime_template(client, state, _fake_config(), {})
            verify.assert_called_once_with(client, "210001", role_name)
            shared.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, "与本轮已记录角色不一致"):
                mpa.step_create_runtime_template(
                    client, state, None, {"runtime_role_name": "OtherRole"}
                )
            verify.assert_called_once()

    def test_preflight_uses_configured_runtime_role_and_cli_override(self) -> None:
        config = _fake_config()
        client = Mock()
        client.control = config.control
        args = SimpleNamespace(runtime_role_name=None)
        with patch.object(
            mpa, "_read_yaml", return_value={"mpa": {"runtime_role_name": "YamlRole"}}
        ):
            self.assertEqual(
                mpa.load_mpa_settings(args, config)["runtime_role_name"], "YamlRole"
            )
            args.runtime_role_name = " "
            self.assertEqual(
                mpa.load_mpa_settings(args, config)["runtime_role_name"], "YamlRole"
            )
            args.runtime_role_name = "CliRole"
            settings = mpa.load_mpa_settings(args, config)
        self.assertEqual(settings["runtime_role_name"], "CliRole")
        with (
            patch.object(mpa, "ensure_account_id", return_value="210001"),
            patch.object(
                mpa, "select_exclusive_gateway", return_value={"id": "g-example"}
            ),
            patch.object(mpa, "verify_existing_mpa_runtime_role") as verify,
        ):
            mpa.step_preflight(client, settings)
        verify.assert_called_once_with(client, "210001", "CliRole")
        client.call.assert_called_once_with(
            "agentkit", "ListEndpoints", {"MaxResults": 1}
        )

    def test_preflight_without_explicit_role_skips_iam(self) -> None:
        client = Mock(control=_fake_config().control)
        with (
            patch.object(mpa, "ensure_account_id", return_value="210001"),
            patch.object(mpa, "select_exclusive_gateway", return_value={}),
        ):
            mpa.step_preflight(client, {"exclusive_gateway_id": "g-example"})
        client.call.assert_called_once_with(
            "agentkit", "ListEndpoints", {"MaxResults": 1}
        )

    def test_explicit_default_role_is_never_created(self):
        name = mpa.SHARED_MPA_ROLE_NAME
        client = mpa_client.VolcServiceClient(_fake_config().control)
        for via_cli in (True, False):
            with self.subTest(via_cli=via_cli):
                self.raw_yaml["mpa"]["runtime_role_name"] = "" if via_cli else name
                self.config_file.write_text(
                    yaml.safe_dump(self.raw_yaml), encoding="utf-8"
                )
                argv = ["preflight"] + (
                    ["--runtime-role-name", name] if via_cli else []
                )
                missing = HarnessInfraError(
                    "GetRole", "RoleNotFound", "", status_code=404
                )
                with (
                    patch.object(mpa, "VolcServiceClient", return_value=client),
                    patch.object(mpa, "ensure_account_id", return_value="210001"),
                    patch.object(mpa, "select_exclusive_gateway", return_value={}),
                    patch.object(client, "call", side_effect=missing) as read,
                    self.assertRaises(HarnessInfraError),
                ):
                    mpa.execute(argv)
                read.assert_called_once_with("iam", "GetRole", {"RoleName": name})

    def test_explicit_default_and_resume_use_read_only_role_path(self):
        client = mpa_client.VolcServiceClient(_fake_config().control)
        name = mpa.SHARED_MPA_ROLE_NAME
        state = self._new_state(client)
        with (
            patch.object(mpa, "verify_existing_mpa_runtime_role") as verify,
            patch.object(mpa, "ensure_mpa_runtime_role") as create,
        ):
            for settings in ({"runtime_role_name": name}, {}):
                role = mpa._runtime_role_name(state, settings)
                mpa._prepare_runtime_role(
                    client, state, "210001", role, json_output=True
                )
            self.assertEqual(verify.call_args_list, [call(client, "210001", name)] * 2)
            create.assert_not_called()

    def test_existing_runtime_role_requires_matching_account_and_trust(self) -> None:
        name = "DirectMpaMainRuntime"
        trn = f"trn:iam::210001:role/{name}"
        client = Mock()
        for override, error, pattern in (
            ({"RoleName": "Other"}, RuntimeError, "RoleName 不匹配"),
            ({"Trn": f"trn:iam::210002:role/{name}"}, RuntimeError, "角色归属异常"),
            ({"TrustPolicyDocument": {}}, TypeError, "信任策略格式无效"),
            (
                {"TrustPolicyDocument": {"Statement": [{"Effect": "Deny"}]}},
                RuntimeError,
                "信任策略存在拒绝项",
            ),
            (
                {"TrustPolicyDocument": {"Statement": []}},
                RuntimeError,
                "缺少 vefaas 或 apig",
            ),
        ):
            with self.subTest(pattern=pattern):
                client.call.return_value = {
                    "Role": {
                        "RoleName": name,
                        "Trn": trn,
                        "TrustPolicyDocument": mpa_client.MPA_TRUST_POLICY,
                        **override,
                    }
                }
                with self.assertRaisesRegex(error, pattern):
                    mpa_client.verify_existing_mpa_runtime_role(client, "210001", name)

    def test_create_mpa_keeps_worker_and_runtime_vpcs_independent(self):
        self.raw_yaml["environment"]["network"] = {
            "vpc_id": "vpc-worker",
            "subnet_ids": ["subnet-c", "subnet-d"],
        }
        self.raw_yaml["runtime_template"]["network"] = {
            "vpc_id": "vpc-main",
            "subnet_id": "subnet-main",
            "security_group_ids": ["sg-main"],
        }
        self.config_file.write_text(yaml.safe_dump(self.raw_yaml), encoding="utf-8")
        settings = mpa.load_mpa_settings(
            SimpleNamespace(command="create-mpa"), _fake_config()
        )
        self.assertEqual(settings["worker_vpc"]["VpcId"], "vpc-worker")
        self.assertEqual(settings["runtime_egress_vpc"]["VpcId"], "vpc-main")
        self.assertEqual(
            settings["runtime_egress_vpc"]["SecurityGroupIds"], ["sg-main"]
        )
        self.assertNotIn("SecurityGroupIds", settings["worker_vpc"])

    def test_main_and_worker_keep_separate_security_groups(self):
        for section, group in (
            ("environment", "sg-worker"),
            ("runtime_template", "sg-main"),
        ):
            self.raw_yaml[section]["network"] = {"security_group_ids": [group]}
        self.config_file.write_text(yaml.safe_dump(self.raw_yaml), encoding="utf-8")
        settings = mpa.load_mpa_settings(
            SimpleNamespace(command="create-mpa"), _fake_config()
        )
        self.assertEqual(settings["worker_vpc"]["SecurityGroupIds"], ["sg-worker"])
        self.assertEqual(
            settings["runtime_egress_vpc"]["SecurityGroupIds"], ["sg-main"]
        )

    def test_worker_network_validation_is_scoped_to_worker_commands(self):
        for network in (
            {"security_group_ids": "sg-worker"},
            {"security_group_ids": ["sg-a", "sg-b"]},
            {"security_group_ids": [123]},
            {"security_group_ids": ["invalid"]},
            {"vpc_id": "vpc-worker"},
            {"subnet_id": "subnet-c"},
            {
                "vpc_id": "vpc-worker",
                "subnet_id": "subnet-c",
                "subnet_ids": ["subnet-d"],
            },
            {"vpc_id": "vpc-worker", "subnet_ids": "subnet-c"},
            {"vpc_id": "vpc-worker", "subnet_ids": [""]},
        ):
            self.raw_yaml["environment"]["network"] = network
            self.config_file.write_text(yaml.safe_dump(self.raw_yaml), encoding="utf-8")
            for command in ("create-mpa", "create-environment", "preflight"):
                with (
                    self.subTest(command=command, network=network),
                    patch.object(mpa, "VolcServiceClient") as client,
                    self.assertRaisesRegex(
                        (RuntimeError, TypeError), "environment.network"
                    ),
                ):
                    mpa.execute([command])
                client.assert_not_called()
        with (
            patch.object(mpa, "init_or_load_state", return_value={}),
            patch.object(mpa, "step_create_runtime_template") as bootstrap,
        ):
            mpa.execute(["bootstrap-runtime"])
        bootstrap.assert_called_once()

    def test_create_worker_in_gateway_vpc_and_update_tool(self) -> None:
        self._check_worker_creation({}, "vpc-gw-1", ["subnet-a", "subnet-b"])

    def test_create_private_worker_in_gateway_vpc(self):
        self._check_worker_creation(
            {}, "vpc-gw-1", ["subnet-a", "subnet-b"], private_only=True
        )

    def test_private_worker_rejects_public_ingress_after_tool_update(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "Worker Tool 仍有公网入口"):
            self._check_worker_creation(
                {},
                "vpc-gw-1",
                ["subnet-a", "subnet-b"],
                private_only=True,
                public_after_update=True,
            )
        resources = mpa.load_state()["resources"]
        self.assertNotEqual(resources["tool"]["status"], "Ready")
        self.assertNotIn("api_key", resources)

    def test_create_worker_in_configured_vpc(self) -> None:
        self._check_worker_creation(
            {
                "use_private_network": False,
                "vpc_id": "vpc-worker",
                "subnet_id": "subnet-c",
            },
            "vpc-worker",
            ["subnet-c"],
        )
        self._check_worker_creation(
            {"vpc_id": "vpc-worker", "subnet_ids": ["subnet-c", "subnet-d"]},
            "vpc-worker",
            ["subnet-c", "subnet-d"],
        )

    def test_create_worker_with_independent_security_group(self):
        self._check_worker_creation(
            {"security_group_ids": ["sg-worker"]},
            "vpc-gw-1",
            ["subnet-a", "subnet-b"],
            expected_group="sg-worker",
        )
        self._check_worker_creation(
            {
                "vpc_id": "vpc-worker",
                "subnet_id": "subnet-c",
                "security_group_ids": ["sg-private"],
            },
            "vpc-worker",
            ["subnet-c"],
            private_only=True,
            expected_group="sg-private",
        )
        self._check_worker_creation(
            {"security_group_ids": []}, "vpc-gw-1", ["subnet-a", "subnet-b"]
        )

    def _check_worker_creation(
        self,
        network,
        vpc_id,
        subnet_ids,
        *,
        private_only=False,
        public_after_update=False,
        expected_group=None,
    ):
        """从 CLI 核对 Worker 创建、状态记录、回读及 Tool 配置。"""
        self.raw_yaml["runtime_template"]["network"] = {
            "vpc_id": "vpc-main",
            "subnet_id": "subnet-main",
            "security_group_ids": ["sg-main"],
        }
        self.raw_yaml["environment"]["network"] = network
        self.raw_yaml["mpa"].update(
            main_image="registry.example/mpa:v1",
            worker_image="registry.example/worker:v1",
            runtime_role_name="DirectMpaMainRuntime",
        )
        self.config_file.write_text(yaml.safe_dump(self.raw_yaml), encoding="utf-8")
        config = _fake_config()
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)
        state["resources"]["endpoint"] = {
            "id": "ep-1",
            "base_url": "https://apig.example",
            "status": "ready",
        }
        state["resources"]["exclusive_gateway"] = mpa._validate_gateway_row(
            client,
            {**_gateway_row(), "EnablePublicNetwork": not private_only},
            private_only=private_only,
        )
        role_name = "DirectMpaMainRuntime"
        expected_agentkit = {
            "ApmplusEnable": False,
            "Networking": {
                "EnablePublicNetwork": not private_only,
                "EnablePrivateNetwork": True,
                "VpcConfiguration": {
                    "VpcId": vpc_id,
                    "SubnetIds": subnet_ids,
                    "EnableSharedInternetAccess": False,
                },
            },
        }
        if expected_group:
            expected_agentkit["Networking"]["VpcConfiguration"]["SecurityGroupIds"] = [
                expected_group
            ]
        returned = deepcopy(expected_agentkit)
        returned["Networking"]["VpcConfiguration"]["SubnetIds"].reverse()
        created_cfg: dict = {}
        updated_tool: dict = {}
        key_id = _rand_val("ak")
        plain_env_val = _rand_val("env")

        def fake_agentkit(action, body=None, **_kw):
            if action == "CreateEnvironment":
                saved = mpa.load_state()["resources"]
                self.assertEqual(saved["runtime_role"]["id"], role_name)
                self.assertEqual(saved["environment"]["runtime_role_name"], role_name)
                self.assertTrue(saved["environment"]["intent"])
                self.assertEqual(
                    saved["environment"]["vpc_configuration"],
                    expected_agentkit["Networking"]["VpcConfiguration"],
                )
                created_cfg.update(body["Config"])
                return {"EnvironmentId": "env-1"}
            if action == "GetEnvironment":
                return {
                    "EnvironmentId": "env-1",
                    "Name": "mpa-demo-worker",
                    "Status": "Active",
                    "ToolId": "tool-1",
                    "Config": {
                        "Type": "Cloud",
                        "ImageUrl": "registry.example/worker:v1",
                        "AgentKit": {**returned, "Tool": {"Port": 8000}},
                        "Resources": {
                            "CpuMilli": 2000,
                            "MemoryMb": 4096,
                            "DiskSize": "10Gi",  # 云端默认补充字段
                        },
                    },
                }
            if action == "GetTool":
                networks = [{"NetworkType": "private"}]
                if not private_only or (updated_tool and public_after_update):
                    networks.append({"NetworkType": "public"})
                return {
                    "ToolId": "tool-1",
                    "Status": "Ready",
                    "RoleName": role_name,
                    "NetworkConfigurations": networks,
                    "ApmplusEnable": True,
                    "Port": updated_tool.get("Port", 8080),
                    "Envs": updated_tool.get("Envs", []),
                }
            if action == "UpdateTool":
                updated_tool["Port"] = body["Port"]
                updated_tool["Envs"] = body["Envs"]
                return {}
            if action == "CreateAPIKey":
                return {"ApiKeyId": key_id, "Key": plain_env_val}
            raise AssertionError(action)

        with (
            patch.object(client, "call", return_value={"AccountId": "210001"}),
            patch.object(client, "call_agentkit", side_effect=fake_agentkit),
            patch.object(mpa, "verify_existing_mpa_runtime_role") as verify_role,
            patch.object(mpa, "VolcServiceClient", return_value=client),
            patch.object(mpa, "init_or_load_state", return_value=state),
        ):
            mpa.execute(["create-environment"])

        verify_role.assert_called_once_with(client, "210001", role_name)
        self.assertEqual(mpa._runtime_role_name(state, {}), role_name)
        self.assertEqual(created_cfg["AgentKit"], expected_agentkit)
        self.assertEqual(
            created_cfg["Iam"], {"RoleArn": f"arn:iam::210001:role/{role_name}"}
        )
        self.assertEqual(updated_tool["Port"], 8000)
        tool_env_map = {item["Key"]: item["Value"] for item in updated_tool["Envs"]}
        self.assertEqual(tool_env_map["CLAW_SPACE_ID"], "csi-210001")
        self.assertTrue(tool_env_map["MPA_AGENT_ID"].startswith("mi-"))
        self.assertNotIn("O11YAGENT_ATTR_CLAW_SPACE_ID", tool_env_map)

    def test_resume_worker_checks_original_role(self) -> None:
        role_name = mpa.SHARED_MPA_ROLE_NAME
        custom = {
            "VpcId": "vpc-worker",
            "SubnetIds": ["subnet-c"],
            "EnableSharedInternetAccess": False,
        }
        gateway_vpc = {
            "VpcId": "vpc-gw-1",
            "SubnetIds": ["subnet-a", "subnet-b"],
            "EnableSharedInternetAccess": False,
        }
        cases = (
            ("legacy known", False, False, {}, None),
            ("legacy recovered", True, False, {}, None),
            (
                "custom known",
                False,
                True,
                {"RoleName": role_name, "ApmplusEnable": True},
                None,
            ),
            ("new known wrong role", False, True, {"ApmplusEnable": True}, "执行角色"),
            ("new recovered no APM", True, True, {"RoleName": role_name}, None),
            (
                "new recovered ready",
                True,
                True,
                {"RoleName": role_name, "ApmplusEnable": True},
                None,
            ),
        )

        for label, in_flight, managed, tool_fields, error in cases:
            with self.subTest(label=label):
                config = _fake_config()
                client = mpa_client.VolcServiceClient(config.control)
                state = self._new_state(client)
                env_record = {"intent": True} if in_flight else {"id": "env-1"}
                if managed:
                    env_record["runtime_role_name"] = role_name
                    env_record["vpc_configuration"] = custom
                state["resources"].update(
                    endpoint={"id": "ep-1"},
                    exclusive_gateway=mpa._validate_gateway_row(client, _gateway_row()),
                    environment=env_record,
                )
                claw_space_id, mpa_agent_id = mpa.compute_internal_identity(
                    "210001", "mpa-demo"
                )
                env = {
                    "EnvironmentId": "env-1",
                    "Name": "mpa-demo-worker",
                    "Status": "Active",
                    "ToolId": "tool-1",
                    "Config": {
                        "Type": "Cloud",
                        "ImageUrl": "registry.example/worker:v1",
                        "Resources": {"CpuMilli": 2000, "MemoryMb": 4096},
                        "AgentKit": {
                            "Networking": {
                                "EnablePublicNetwork": True,
                                "EnablePrivateNetwork": True,
                                "VpcConfiguration": custom if managed else gateway_vpc,
                            }
                        },
                    },
                }
                lookup = {**env, "Metadata": {"deployment": "mpa-demo"}}
                tool = {
                    "ToolId": "tool-1",
                    "Status": "Ready",
                    "Port": 8000,
                    "Envs": mpa.env_list(
                        {"CLAW_SPACE_ID": claw_space_id, "MPA_AGENT_ID": mpa_agent_id}
                    ),
                    **tool_fields,
                }
                responses = {
                    "GetEnvironment": env,
                    "GetTool": tool,
                    "CreateAPIKey": {
                        "ApiKeyId": _rand_val("ak"),
                        "Key": _rand_val("env"),
                    },
                }
                with (
                    patch.object(client, "call", return_value={"AccountId": "210001"}),
                    patch.object(mpa, "_list_all", return_value=[lookup]) as list_envs,
                    patch.object(
                        client,
                        "call_agentkit",
                        side_effect=lambda action, body: responses[action],
                    ) as agentkit,
                    patch.object(mpa, "_prepare_runtime_role") as prepare_role,
                    ExitStack() as expectations,
                ):
                    if error:
                        expectations.enter_context(
                            self.assertRaisesRegex(RuntimeError, error)
                        )
                    mpa.step_create_environment(
                        client,
                        state,
                        config,
                        {
                            "main_image": "registry.example/mpa:v1",
                            "worker_image": "registry.example/worker:v1",
                            "worker_vpc": gateway_vpc if managed else custom,
                        },
                        json_output=True,
                    )
                self.assertEqual(list_envs.call_count, int(in_flight))
                prepare_role.assert_not_called()
                actions = [call.args[0] for call in agentkit.call_args_list]
                self.assertEqual(
                    actions,
                    ["GetEnvironment", "GetTool"] + ([] if error else ["CreateAPIKey"]),
                )
                self.assertEqual(state["resources"]["environment"]["id"], "env-1")

    def test_resume_rejects_worker_network_drift(self) -> None:
        config = _fake_config()
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)
        state["resources"].update(
            endpoint={"id": "ep-1"},
            exclusive_gateway=mpa._validate_gateway_row(client, _gateway_row()),
            environment={"id": "env-1", "status": "Active"},
        )
        original = {
            "VpcId": "vpc-worker",
            "SecurityGroupIds": ["sg-original"],
            "SubnetIds": ["subnet-c"],
            "EnableSharedInternetAccess": False,
        }
        state["resources"]["environment"]["vpc_configuration"] = original
        worker = {
            "EnvironmentId": "env-1",
            "Name": "mpa-demo-worker",
            "Status": "Active",
            "ToolId": "tool-1",
            "Config": {
                "Type": "Cloud",
                "ImageUrl": "registry.example/worker:v1",
                "Resources": {"CpuMilli": 2000, "MemoryMb": 4096},
                "AgentKit": {"Networking": {"EnablePublicNetwork": True}},
            },
        }
        for change in (
            None,
            {"VpcId": "vpc-other"},
            {"SubnetIds": ["subnet-d"]},
            {"EnableSharedInternetAccess": True},
            {"SecurityGroupIds": ["sg-new"]},
            {"SecurityGroupIds": []},
            {"SecurityGroupIds": None},
        ):
            if change:
                worker["Config"]["AgentKit"]["Networking"] = {
                    "EnablePublicNetwork": True,
                    "EnablePrivateNetwork": True,
                    "VpcConfiguration": {**original, **change},
                }
                if change.get("SecurityGroupIds", True) is None:
                    del worker["Config"]["AgentKit"]["Networking"]["VpcConfiguration"][
                        "SecurityGroupIds"
                    ]
            error = (
                "SecurityGroupIds.*sg-original"
                if change and "SecurityGroupIds" in change
                else "预期 VpcId=vpc-worker.*subnet-c.*实际"
            )
            with (
                self.subTest(change=change),
                patch.object(client, "call", return_value={"AccountId": "210001"}),
                patch.object(client, "call_agentkit", return_value=worker) as agentkit,
                self.assertRaisesRegex(RuntimeError, error),
            ):
                mpa.step_create_environment(
                    client,
                    state,
                    config,
                    {
                        "main_image": "registry.example/mpa:v1",
                        "worker_image": "registry.example/worker:v1",
                        "worker_vpc": {**original, "SecurityGroupIds": ["sg-new"]},
                    },
                )
            agentkit.assert_called_once_with(
                "GetEnvironment", {"EnvironmentId": "env-1"}
            )

    def test_create_mpa_default_skips_feishu_and_opt_in_runs_it(self) -> None:
        """create-mpa 默认开启 OpenViking 且不执行飞书绑定；支持 --disable-openviking 与 --bind-feishu。"""
        with (
            patch.object(mpa, "step_create_route"),
            patch.object(mpa, "step_create_database"),
            patch.object(mpa, "step_create_environment"),
            patch.object(mpa, "step_create_agent") as agent_mock,
            patch.object(mpa, "step_create_openviking") as ov_mock,
            patch.object(mpa, "step_create_runtime_template") as runtime_mock,
            patch.object(mpa, "step_bind_feishu") as bind_mock,
            patch.object(mpa, "step_verify_worker") as verify_mock,
            patch.object(mpa, "init_or_load_state") as state_mock,
        ):
            phases = Mock()
            phases.attach_mock(runtime_mock, "runtime")
            phases.attach_mock(agent_mock, "agent")
            phases.attach_mock(ov_mock, "openviking")
            state_mock.return_value = {
                "deployment_name": "mpa-demo",
                "resources": {
                    "runtime": {"id": "rt-1", "endpoint": "https://main.example"},
                    "exclusive_gateway": {"id": "g-1"},
                    "agent": {"id": "ag-1"},
                    "openviking": {"id": "ov-1"},
                },
            }
            mpa.execute(["create-mpa"])
            self.assertEqual(
                [
                    (phase[0], phase.kwargs.get("bootstrap_only", False))
                    for phase in phases.mock_calls
                ],
                [
                    ("runtime", True),
                    ("agent", False),
                    ("openviking", False),
                    ("runtime", False),
                ],
            )
            ov_mock.assert_called_once()
            self.assertTrue(ov_mock.call_args.args[3]["openviking_enabled"])
            bind_mock.assert_not_called()
            verify_mock.assert_called_once()

            ov_mock.reset_mock()
            bind_mock.reset_mock()
            verify_mock.reset_mock()
            mpa.execute(
                [
                    "create-mpa",
                    "--disable-openviking",
                    "--bind-feishu",
                    "--binding-type",
                    "private",
                    "--allow-main-diagnostics-fallback",
                    "--skip-verify",
                ]
            )
            ov_mock.assert_called_once()
            self.assertFalse(ov_mock.call_args.args[3]["openviking_enabled"])
            bind_mock.assert_called_once_with(
                ANY, state_mock.return_value, binding_type="private", json_output=False
            )
            verify_mock.assert_not_called()

            bind_mock.reset_mock()
            mpa.execute(["bind-feishu"])
            bind_mock.assert_called_once_with(
                ANY,
                state_mock.return_value,
                new=False,
                binding_type=None,
                json_output=False,
            )
            bind_mock.reset_mock()
            mpa.execute(["bind-feishu", "--new", "--binding-type", "private"])
            bind_mock.assert_called_once_with(
                ANY,
                state_mock.return_value,
                new=True,
                binding_type="private",
                json_output=False,
            )
            with patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
                mpa.execute(["cleanup", "--new"])
            with patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
                mpa.execute(["create-mpa", "--binding-type", "private"])
            with patch("sys.stderr", io.StringIO()), self.assertRaises(SystemExit):
                mpa.execute(["bind-feishu", "--binding-type", "invalid"])

    def test_session_store_create_and_resume_without_connection_secrets(self):
        config = _fake_config()
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)
        state["resources"]["exclusive_gateway"] = {
            "id": "g-test",
            "gateway_project": "gw-project",
            "vpc_id": "vpc-main",
            "subnet_ids": ["subnet-a", "subnet-b"],
        }
        calls = []

        def cloud(url, *, data, **_kwargs):
            action = parse_qs(urlsplit(url).query)["Action"][0]
            body = json.loads(data)
            calls.append(action)
            response = Mock(status_code=200, headers={})
            if action == "CreateSessionStore":
                self.assertEqual(body["ProjectName"], "gw-project")
                self.assertEqual(
                    body["VpcConfig"], {"VpcId": "vpc-main", "SubnetIds": ["subnet-a"]}
                )
                self.assertEqual(body["ProviderType"], "SERVERLESS_PG")
                self.assertTrue(state["resources"]["session_store"]["intent"])
                result = {"SessionStoreId": "ss-pg"}
            else:
                self.assertEqual(body, {"SessionStoreId": "ss-pg"})
                result = {
                    "SessionStoreId": "ss-pg",
                    "Name": state["resources"]["session_store"]["name"],
                    "ProviderType": "SERVERLESS_PG",
                    "ProjectName": "gw-project",
                    "Managed": True,
                    "Status": "Ready",
                }
            response.json.return_value = {"Result": result}
            return response

        before = mpa.secrets_store().load()
        with (
            patch.object(client, "call", return_value={"AccountId": "210001"}),
            patch("common.clients.requests.post", side_effect=cloud),
        ):
            mpa.step_create_database(client, state)
            mpa.step_create_database(client, state)
        self.assertEqual(
            calls, ["CreateSessionStore", "GetSessionStore", "GetSessionStore"]
        )
        self.assertEqual(state["resources"]["session_store"]["status"], "Ready")
        self.assertNotIn("postgres", state["resources"])
        self.assertEqual(mpa.secrets_store().load(), before)

    def test_session_store_recovers_paginated_create_without_reissuing_it(self):
        client = mpa_client.VolcServiceClient(_fake_config().control)
        responses = [
            {"SessionStores": [], "TotalCount": 101},
            {
                "SessionStores": [{"Name": "wanted", "SessionStoreId": "ss-pg"}],
                "TotalCount": 101,
            },
        ]
        with patch(
            "common.clients.requests.post",
            side_effect=[
                Mock(
                    status_code=200,
                    headers={},
                    json=Mock(return_value={"Result": result}),
                )
                for result in responses
            ],
        ) as post:
            self.assertEqual(
                mpa._recover_session_store_id(client, "wanted", "gw"), "ss-pg"
            )
        self.assertEqual(
            [
                (
                    parse_qs(urlsplit(request.args[0]).query)["Action"][0],
                    json.loads(request.kwargs["data"]),
                )
                for request in post.call_args_list
            ],
            [
                (
                    "ListSessionStores",
                    {"PageNumber": 1, "PageSize": 100, "ProjectName": "gw"},
                ),
                (
                    "ListSessionStores",
                    {"PageNumber": 2, "PageSize": 100, "ProjectName": "gw"},
                ),
            ],
        )
        with patch.object(client, "call_agentkit") as cloud:
            cloud.return_value = {"SessionStores": [], "TotalCount": 0}
            with self.assertRaisesRegex(RuntimeError, "结果未知"):
                mpa._recover_session_store_id(client, "wanted", "gw")
            cloud.return_value = {"SessionStores": [], "TotalCount": 10001}
            with self.assertRaisesRegex(RuntimeError, "分页超出"):
                mpa._recover_session_store_id(client, "wanted", "gw")

    def test_session_store_validates_creation_identity_and_resumes_pending(self):
        config = _fake_config()
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)
        state["resources"]["exclusive_gateway"] = {
            "id": "g-test",
            "gateway_project": "gw",
            "vpc_id": "vpc-main",
            "subnet_ids": ["subnet-a", "subnet-b"],
        }
        with (
            patch.object(client, "call", return_value={"AccountId": "210001"}),
            patch.object(client, "call_agentkit", return_value={}) as cloud,
        ):
            with self.assertRaisesRegex(RuntimeError, "缺少 SessionStoreId"):
                mpa.step_create_database(client, state)
            recorded = state["resources"]["session_store"]
            self.assertTrue(recorded["intent"])
            recorded["project_name"] = "other"
            with self.assertRaisesRegex(RuntimeError, "项目与本轮"):
                mpa.step_create_database(client, state)
            recorded["project_name"] = "gw"
            cloud.side_effect = [
                {
                    "SessionStores": [
                        {"Name": recorded["name"], "SessionStoreId": "ss-pg"}
                    ],
                    "TotalCount": 1,
                },
                {
                    "SessionStoreId": "ss-pg",
                    "Name": recorded["name"],
                    "ProjectName": "wrong",
                    "ProviderType": None,
                    "Status": "Ready",
                    "Description": "debug details",
                    "ApiKey": "test-only-response-secret",
                    "DatabaseConfiguration": {
                        "ConnectionString": "test-only-connection-secret"
                    },
                },
            ]
            with self.assertRaisesRegex(RuntimeError, "身份或存储类型") as failure:
                mpa.step_create_database(client, state)
            message = str(failure.exception)
            _, differences, response = message.splitlines()
            self.assertEqual(
                json.loads(differences.removeprefix("字段差异：")),
                {
                    "ProjectName": {"expected": "gw", "actual": "wrong"},
                    "ProviderType": {"expected": "SERVERLESS_PG", "actual": None},
                    "Managed": {"expected": True, "actual": "<missing>"},
                },
            )
            self.assertEqual(
                json.loads(response.removeprefix("GetSessionStore resp (Result)：")),
                {
                    "SessionStoreId": "ss-pg",
                    "Name": recorded["name"],
                    "ProjectName": "wrong",
                    "ProviderType": None,
                    "Status": "Ready",
                    "Description": "debug details",
                    "ApiKey": "<redacted>",
                    "DatabaseConfiguration": "<redacted>",
                },
            )
            self.assertEqual(state["resources"]["session_store"]["status"], "Creating")
            self.assertEqual(
                sum(x.args[0] == "CreateSessionStore" for x in cloud.call_args_list), 1
            )

    def test_runtime_rejects_unready_or_cross_project_session_store(self):
        config = _fake_config()
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)
        state["resources"].update(
            exclusive_gateway={"id": "g-test", "gateway_project": "gw"},
            endpoint={"id": "ep-test"},
            session_store={
                "id": "ss-pg",
                "project_name": "other",
                "status": "Creating",
            },
        )
        with patch.object(client, "call", return_value={"AccountId": "210001"}):
            with self.assertRaisesRegex(RuntimeError, "尚未就绪"):
                mpa.step_create_runtime_template(client, state, config, {})
            state["resources"]["session_store"]["status"] = "Ready"
            with self.assertRaisesRegex(RuntimeError, "同一项目"):
                mpa.step_create_runtime_template(client, state, config, {})

    def test_existing_aidap_state_keeps_its_database(self):
        config = _fake_config()
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)
        state["resources"]["postgres"] = {"id": "legacy", "status": "Ready"}
        with (
            patch.object(client, "call", return_value={"AccountId": "210001"}),
            patch.object(mpa, "_resume_legacy_postgres") as legacy,
            patch.object(client, "call_agentkit") as cloud,
        ):
            mpa.step_create_database(client, state)
            legacy.assert_called_once_with(client, state, json_output=False)
            cloud.assert_not_called()

    def test_session_store_rejects_wrong_binding_or_explicit_pg(self):
        self.assertFalse(
            mpa.runtime_storage_matches({"SessionStoreId": "other"}, "ss-pg")
        )
        self.assertFalse(
            mpa.runtime_storage_matches(
                {"SessionStoreId": "ss-pg", "Envs": {"pghost": "explicit"}}, "ss-pg"
            )
        )

    def test_cleanup_deletes_owned_session_store(self):
        config = _fake_config()
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)
        state["resources"]["session_store"] = {
            "name": "wanted",
            "project_name": "gw",
            "intent": True,
        }
        body = {"SessionStoreId": "ss-pg"}
        listed = {
            "SessionStores": [{"Name": "wanted", "SessionStoreId": "ss-pg"}],
            "TotalCount": 1,
        }
        with patch.object(
            client, "call_agentkit", side_effect=[listed, {}, {"Status": "Deleted"}]
        ) as cloud:
            mpa.step_cleanup(client, state)
        self.assertEqual(
            cloud.call_args_list,
            [
                call(
                    "ListSessionStores",
                    {"PageNumber": 1, "PageSize": 100, "ProjectName": "gw"},
                ),
                call("DeleteSessionStore", body),
                call("GetSessionStore", body),
            ],
        )
        self.assertTrue(state["cleaned"])

    def test_cleanup_retries_session_store_after_runtime_and_store_failures(self):
        client = mpa_client.VolcServiceClient(_fake_config().control)
        state = self._new_state(client)
        state["resources"].update(
            runtime={"id": "rt-1", "status": "Ready"},
            session_store={"id": "ss-pg", "status": "Ready", "owned": True},
            skill_space={"id": "skill-1", "status": "Ready", "owned": True},
        )
        with patch.object(
            client,
            "call_agentkit",
            side_effect=[
                TimeoutError("Runtime still deleting"),
                {},
                {"Status": "Deleted"},
            ],
        ) as cloud:
            mpa.step_cleanup(client, state)
        self.assertEqual(
            [x.args[0] for x in cloud.call_args_list],
            ["DeleteRuntime", "DeleteSkillSpace", "GetSkillSpace"],
        )
        self.assertEqual(state["status"], "cleanup_incomplete")
        self.assertEqual(state["resources"]["session_store"]["status"], "Ready")

        with patch.object(
            client,
            "call_agentkit",
            side_effect=[
                {},
                {"Status": "Deleted"},
                TimeoutError("Session Store still deleting"),
            ],
        ) as cloud:
            mpa.step_cleanup(client, state)
        self.assertEqual(
            [x.args[0] for x in cloud.call_args_list],
            ["DeleteRuntime", "GetRuntime", "DeleteSessionStore"],
        )
        self.assertEqual(state["status"], "cleanup_incomplete")
        self.assertEqual(state["resources"]["runtime"]["status"], "deleted")

        with patch.object(
            client,
            "call_agentkit",
            side_effect=[{}, {"Status": "Deleted"}],
        ) as cloud:
            mpa.step_cleanup(client, state)
        self.assertEqual(
            [x.args[0] for x in cloud.call_args_list],
            ["DeleteSessionStore", "GetSessionStore"],
        )
        self.assertTrue(state["cleaned"])

    def test_aidap_postgres_discovery_and_tls_probe(self) -> None:
        """AIDAP 连接参数解析与 stdlib SSLRequest 探活正确，且凭据仅以 0600 落盘。"""
        pg_val = _rand_val("pg")
        client = Mock()
        ready_branch_and_compute = [
            {
                "Branches": [
                    {"BranchId": "br-1", "BranchName": "main", "BranchStatus": "Ready"}
                ]
            },
            {
                "Computes": [
                    {
                        "ComputeId": "cp-1",
                        "ComputeRole": "primary",
                        "ComputeStatus": "Ready",
                    }
                ]
            },
        ]
        client.call.side_effect = [
            *ready_branch_and_compute,
            HarnessInfraError(
                "aidap:DescribeWorkspaceEndpoint",
                "OperationDenied_WorkspaceStatusNotRunning",
                "Workspace状态不是运行中",
                status_code=400,
            ),
            *ready_branch_and_compute,
            {
                "Endpoints": [
                    {"Addresses": [{"AddressId": "addr-1", "AddressType": "public"}]}
                ]
            },
            {"Accounts": [{"AccountName": "user_admin"}]},
            {"Databases": [{"DatabaseName": "aidb"}]},
            {
                "ConnectionExamples": [
                    {
                        "ConnectionType": "parameters",
                        "ConnectionExample": (
                            "PGHOST=pg-host.volces.com\n"
                            "PGPORT=5432\n"
                            "PGUSER=user_admin\n"
                            f"{mpa_client.PG_PASS_KEY}='{pg_val}'\n"
                            "PGDATABASE=aidb\n"
                            "PGSSLMODE=require\n"
                        ),
                    }
                ]
            },
        ]
        with patch("mpa_client.time.sleep") as sleep:
            conn = mpa_client.AidapClient(client).wait_connection("ws-1")
        sleep.assert_called_once_with(5)
        get_endpoint = call(
            "aidap",
            "DescribeWorkspaceEndpoint",
            {"WorkspaceId": "ws-1", "BranchId": "br-1", "ComputeId": "cp-1"},
        )
        self.assertEqual(client.call.call_args_list.count(get_endpoint), 2)
        self.assertEqual(conn["PGHOST"], "pg-host.volces.com")
        self.assertEqual(conn[mpa_client.PG_PASS_KEY], pg_val)
        self.assertEqual(conn["PGDATABASE"], "aidb")

        # 核验 SSLRequest 报文与 SecretsStore 0600 权限
        raw_sock = MagicMock()
        raw_sock.__enter__.return_value = raw_sock
        raw_sock.recv.return_value = b"S"
        tls_sock = MagicMock()
        tls_ctx = MagicMock()
        tls_ctx.wrap_socket.return_value.__enter__.return_value = tls_sock
        with (
            patch("mpa_client.socket.create_connection", return_value=raw_sock),
            patch("mpa_client.ssl.create_default_context", return_value=tls_ctx),
        ):
            mpa_client.probe_postgres_tls(conn)
        raw_sock.sendall.assert_called_once_with(b"\x00\x00\x00\x08\x04\xd2\x16\x2f")
        tls_ctx.wrap_socket.assert_called_once_with(
            raw_sock, server_hostname="pg-host.volces.com"
        )

        store = mpa_client.SecretsStore(self.state_dir / "secrets.json")
        store.save({"pg": conn})
        mode = stat.S_IMODE(store.path.stat().st_mode)
        self.assertEqual(mode, 0o600)

    def test_aidap_workspace_not_running_respects_wait_timeout(self) -> None:
        aidap = mpa_client.AidapClient(Mock())
        not_running = HarnessInfraError(
            "aidap:DescribeWorkspaceEndpoint",
            "OperationDenied_WorkspaceStatusNotRunning",
            "",
            status_code=400,
        )
        with (
            patch.object(aidap, "try_connection", side_effect=not_running),
            patch("mpa_client.time.monotonic", side_effect=[0, 0, 5]),
            patch("mpa_client.time.sleep") as sleep,
            self.assertRaisesRegex(TimeoutError, "ws-1 就绪超时"),
        ):
            aidap.wait_connection("ws-1", timeout_seconds=5)
        sleep.assert_called_once_with(5)

    def test_aidap_wait_propagates_other_endpoint_errors(self) -> None:
        aidap = mpa_client.AidapClient(Mock())
        denied = HarnessInfraError(
            "aidap:DescribeWorkspaceEndpoint",
            "AccountPermissionDenied",
            "",
            status_code=400,
        )
        with (
            patch.object(aidap, "try_connection", side_effect=denied),
            patch("mpa_client.time.sleep") as sleep,
            self.assertRaises(HarnessInfraError) as caught,
        ):
            aidap.wait_connection("ws-1")
        self.assertIs(caught.exception, denied)
        sleep.assert_not_called()

    def test_tag_resources_form_signing(self) -> None:
        """tag:TagResources 必须使用 application/x-www-form-urlencoded 签名并发送表单字段。"""
        cfg = ControlConfig(
            _rand_val("ak"),
            _rand_val("sk"),
            "cn-beijing",
            "agentkit",
            "open.volcengineapi.com",
        )
        client = mpa_client.VolcServiceClient(cfg)
        resp = Mock(status_code=200)
        resp.headers = {}
        resp.json.return_value = {
            "ResponseMetadata": {"RequestId": "req-1"},
            "Result": {},
        }
        with patch("mpa_client.requests.post", return_value=resp) as post_mock:
            client.call(
                "tag",
                "TagResources",
                {
                    "ResourceTrnList": ["trn:agentkit:cn-beijing:123:runtime/rt-1"],
                    "Tags": mpa.MPA_RUNTIME_TAGS,
                },
            )
        kwargs = post_mock.call_args.kwargs
        self.assertEqual(
            kwargs["headers"]["Content-Type"], "application/x-www-form-urlencoded"
        )
        self.assertIn(
            "SignedHeaders=content-type;host;x-content-sha256;x-date",
            kwargs["headers"]["Authorization"],
        )
        body_text = kwargs["data"].decode("utf-8")
        self.assertIn("ResourceTrnList.1=", body_text)
        self.assertIn("Tags.1.Key=veadk%3Aagent-type", body_text)

    def test_cleanup_order_and_preserves_shared_resources(self) -> None:
        """cleanup 按逆依赖回收自有资源，并保留独享网关、Endpoint、共享 Role 与复用资源。"""
        config = _fake_config()
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)
        state["resources"].update(
            exclusive_gateway={
                "id": "g-1",
                "status": "Running",
                "owned": False,
                "shared": True,
            },
            endpoint={
                "id": "ep-1",
                "base_url": "https://apig.example",
                "status": "ready",
                "owned": True,
            },
            runtime_role={
                "id": mpa.SHARED_MPA_ROLE_NAME,
                "status": "reused",
                "owned": False,
                "shared": True,
            },
            runtime={"id": "rt-1", "status": "Ready", "owned": True},
            environment={"id": "env-1", "status": "Active", "owned": True},
            tool={"id": "tool-1", "status": "Ready", "owned": True},
            agent={"id": "ag-1", "status": "Active", "owned": True},
            skill_space={"id": "ss-reused", "status": "reused", "owned": False},
            postgres={"id": "ws-1", "status": "Ready", "owned": True},
        )
        state["resources"][mpa.WORKER_CRED_RESOURCE] = {
            "id": "ak-1",
            "status": "active",
            "owned": True,
        }
        mpa.secrets_store().save({"environment_key": _rand_val("env")})

        actions: list[str] = []
        session_list_requests: list[dict] = []
        session_delete_requests: list[dict] = []
        next_page = _rand_val("sessions-page")

        def fake_agentkit(action, body=None, **_kw):
            actions.append(action)
            if action == "GetRuntime":
                if "DeleteRuntime" in actions:
                    raise HarnessInfraError(
                        "GetRuntime",
                        "InvalidAgentKitRuntime.NotFound",
                        "gone",
                        status_code=400,
                    )
                return {"RuntimeId": "rt-1", "Status": "Ready"}
            if action == "ListSessions":
                session_list_requests.append(dict(body))
                if body.get("NextToken") == next_page:
                    return {"SessionInfos": [{"SessionId": "ws-sess-2"}]}
                return {
                    "SessionInfos": [{"SessionId": "ws-sess-1"}],
                    "NextToken": next_page,
                }
            if action == "DeleteSession":
                session_delete_requests.append(dict(body))
            if action == "GetAgent":
                return {"AgentID": "ag-1", "Status": "Archived"}
            if action == "GetEnvironment":
                raise HarnessInfraError(
                    "GetEnvironment",
                    "InvalidEnvironment.NotFound",
                    "gone",
                    status_code=404,
                )
            if action == "GetTool":
                raise HarnessInfraError(
                    "GetTool", "InvalidTool.NotFound", "gone", status_code=404
                )
            return {}

        def fake_call(svc, action, params=None, **_kw):
            actions.append(f"{svc}:{action}")
            if svc == "aidap" and action == "DescribeWorkspaceDetail":
                if "aidap:DeleteWorkspace" in actions:
                    raise HarnessInfraError(
                        "DescribeWorkspaceDetail",
                        "ResourceNotFound",
                        "gone",
                        status_code=404,
                    )
                return {
                    "Workspace": {
                        "WorkspaceId": "ws-1",
                        "WorkspaceStatus": "Running",
                        "DeletionProtectionStatus": "Enabled",
                    }
                }
            return {}

        with (
            patch.object(client, "call_agentkit", side_effect=fake_agentkit),
            patch.object(client, "call", side_effect=fake_call),
            patch.object(client.agentkit, "call", side_effect=fake_agentkit),
        ):
            mpa.step_cleanup(client, state)

        self.assertTrue(state["cleaned"])
        self.assertFalse(mpa.secrets_store().path.exists())
        self.assertNotIn("DeleteSkillSpace", actions)  # 非 owned 跳过
        self.assertNotIn("DeleteEndpoint", actions)
        self.assertNotIn("DeleteRole", actions)
        self.assertIn("DeleteRuntime", actions)
        self.assertIn("DeleteAPIKey", actions)
        self.assertEqual(
            session_list_requests,
            [
                {"ToolId": "tool-1", "MaxResults": 100},
                {"ToolId": "tool-1", "MaxResults": 100, "NextToken": next_page},
            ],
        )
        self.assertEqual(
            session_delete_requests,
            [
                {"ToolId": "tool-1", "SessionId": "ws-sess-1"},
                {"ToolId": "tool-1", "SessionId": "ws-sess-2"},
            ],
        )
        self.assertIn("ArchiveAgent", actions)
        self.assertIn("DeleteEnvironment", actions)
        self.assertIn("DeleteTool", actions)
        self.assertIn("aidap:ModifyWorkspaceDeletionProtectionPolicy", actions)
        self.assertIn("aidap:DeleteWorkspace", actions)
        self.assertLess(
            actions.index("DeleteSession", actions.index("DeleteSession") + 1),
            actions.index("ArchiveAgent"),
        )
        self.assertLess(
            actions.index("ArchiveAgent"), actions.index("DeleteEnvironment")
        )

    def test_cleanup_preserves_worker_if_session_list_is_incomplete(self) -> None:
        client = mpa_client.VolcServiceClient(_fake_config().control)
        state = self._new_state(client)
        state["resources"].update(
            tool={"id": "tool-1", "status": "Ready", "owned": True},
            environment={"id": "env-1", "status": "Active", "owned": True},
            postgres={"id": "ws-1", "status": "Ready", "owned": True},
        )
        next_page = _rand_val("sessions-page")
        with (
            patch.object(
                client.agentkit,
                "call",
                side_effect=[
                    {
                        "SessionInfos": [{"SessionId": "ws-sess-1"}],
                        "NextToken": next_page,
                    },
                    {},
                ],
            ),
            patch.object(client, "call_agentkit") as mutations,
            patch.object(mpa.AidapClient, "delete_workspace") as delete_pg,
            patch.object(mpa, "emit") as events,
        ):
            mpa.step_cleanup(client, state, json_output=True)

        mutations.assert_not_called()
        delete_pg.assert_called_once_with("ws-1")
        events.assert_any_call(
            "warning",
            "警告：ListSessions 失败：ListSessions response is missing SessionInfos[]",
            json_output=True,
            operation="ListSessions",
        )
        saved = mpa.load_state()
        self.assertTrue(saved["cleanup_started"])
        self.assertFalse(saved["cleaned"])
        self.assertEqual(saved["status"], "cleanup_incomplete")
        self.assertEqual(saved["resources"]["environment"]["status"], "Active")
        self.assertEqual(saved["resources"]["tool"]["status"], "Ready")
        self.assertEqual(saved["resources"]["postgres"]["status"], "deleted")

    def test_cleanup_reports_failures_and_retries_only_remaining_resources(
        self,
    ) -> None:
        client = mpa_client.VolcServiceClient(_fake_config().control)
        state = self._new_state(client)
        state["resources"].update(
            runtime={"id": "rt-1", "status": "Ready", "owned": True},
            tool={"id": "tool-1", "status": "Ready", "owned": True},
            environment={"id": "env-1", "status": "Active", "owned": True},
            agent={"id": "ag-1", "status": "Active", "owned": True},
            skill_space={"id": "ss-1", "status": "Ready", "owned": True},
            postgres={"id": "ws-1", "status": "Ready", "owned": True},
        )
        state["resources"][mpa.WORKER_CRED_RESOURCE] = {
            "id": "ak-1",
            "status": "active",
            "owned": True,
        }
        mpa.secrets_store().save({"environment_key": _rand_val("env")})
        first_session = _rand_val("worker")
        second_session = _rand_val("worker")
        retrying = False
        actions: list[tuple[str, str | None]] = []

        def fake_agentkit(action, body=None):
            session_id = (body or {}).get("SessionId")
            actions.append((action, session_id))
            if action in {"GetRuntime", "GetSkillSpace", "GetEnvironment", "GetTool"}:
                raise HarnessInfraError(
                    action, "ResourceNotFound", "gone", status_code=404
                )
            if action == "GetAgent":
                return {"Status": "Archived"}
            if not retrying:
                if action == "DeleteRuntime":
                    raise TimeoutError("等待 Main Runtime 删除超时")
                if action == "DeleteAPIKey" or session_id == first_session:
                    raise HarnessInfraError(
                        action, "ResourceInUse", "busy", status_code=409
                    )
                if session_id == second_session:
                    raise HarnessInfraError(
                        action, "ResourceNotFound", "gone", status_code=404
                    )
            return {}

        with (
            patch.object(client, "call_agentkit", side_effect=fake_agentkit),
            patch.object(client.agentkit, "call") as list_sessions,
            patch.object(mpa.AidapClient, "delete_workspace") as delete_pg,
            patch.object(mpa, "emit") as events,
        ):
            list_sessions.return_value = {
                "SessionInfos": [
                    {"SessionId": first_session},
                    {"SessionId": second_session},
                ],
            }
            mpa.step_cleanup(client, state, json_output=True)

            failures = [
                "DeleteRuntime",
                "DeleteAPIKey",
                f"DeleteSession({first_session})",
            ]
            self.assertEqual(
                [
                    event.kwargs["operation"]
                    for event in events.call_args_list
                    if "operation" in event.kwargs
                ],
                failures,
            )
            self.assertEqual(events.call_args.kwargs["failed_steps"], failures)
            self.assertIn(("DeleteSession", second_session), actions)
            self.assertIn(("ArchiveAgent", None), actions)
            self.assertIn(("DeleteSkillSpace", None), actions)
            delete_pg.assert_called_once_with("ws-1")
            self.assertNotIn(("DeleteEnvironment", None), actions)
            self.assertNotIn(("DeleteTool", None), actions)
            self.assertTrue(mpa.secrets_store().path.exists())
            saved = mpa.load_state()
            self.assertFalse(saved["cleaned"])
            self.assertEqual(saved["resources"]["runtime"]["status"], "Ready")
            self.assertEqual(
                saved["resources"][mpa.WORKER_CRED_RESOURCE]["status"], "active"
            )

            retrying = True
            actions.clear()
            list_sessions.return_value = {
                "SessionInfos": [{"SessionId": first_session}]
            }
            mpa.step_cleanup(client, saved, json_output=True)

        self.assertIn(("DeleteRuntime", None), actions)
        self.assertIn(("DeleteAPIKey", None), actions)
        self.assertIn(("DeleteSession", first_session), actions)
        self.assertIn(("DeleteEnvironment", None), actions)
        self.assertIn(("DeleteTool", None), actions)
        self.assertNotIn(("ArchiveAgent", None), actions)
        self.assertNotIn(("DeleteSkillSpace", None), actions)
        delete_pg.assert_called_once_with("ws-1")
        self.assertTrue(mpa.load_state()["cleaned"])
        self.assertFalse(mpa.secrets_store().path.exists())

    def test_cleanup_unbinds_each_owned_feishu_bot_before_runtime_deletion(
        self,
    ) -> None:
        client = mpa_client.VolcServiceClient(_fake_config().control)
        state = self._new_state(client)
        private = {"status": "BOUND", "owned": True, "binding_type": "private"}
        state["resources"].update(
            runtime={"id": "rt-1", "status": "Ready"},
            previous_feishu_bindings={
                "one": {**private, "app_id": "one", "account_resource": "im-1"},
                "external": {**private, "app_id": "external", "owned": False},
                "gone": {**private, "app_id": "gone"},
            },
            feishu_binding={**private, "app_id": "two"},
        )
        with (
            patch.object(client, "call_agentkit", return_value={"Status": "Deleted"}),
            patch.object(mpa, "MpaRuntimeClient") as http,
            patch.object(mpa, "emit") as events,
        ):
            request = http.return_value.request
            request.side_effect = [
                RuntimeError("解绑超时"),
                {"channels": []},
                {
                    "channels": [
                        {"channel": "feishu", "appId": "one", "imGatewayUuid": "im-1"},
                        {"channel": "feishu", "appId": "two", "imGatewayUuid": "im-2"},
                    ]
                },
                {},
            ]
            mpa.step_cleanup(client, state)
            self.assertEqual(
                request.call_args_list,
                [
                    call(
                        "DELETE",
                        "/api/v1/channels?channel=feishu&appId=one&accountResource=im-1",
                        allowed=(404,),
                    ),
                    call("GET", "/api/v1/channels"),
                    call("GET", "/api/v1/channels"),
                    call(
                        "DELETE",
                        "/api/v1/channels?channel=feishu&appId=two&accountResource=im-2",
                        allowed=(404,),
                    ),
                ],
            )
            self.assertEqual(
                sum(c.args[0] == "warning" for c in events.call_args_list), 2
            )
        resources = mpa.load_state()["resources"]
        self.assertEqual(resources["feishu_binding"]["status"], "deleted")
        self.assertEqual(resources["runtime"]["status"], "deleted")

    def test_cleanup_continues_after_feishu_unbind_warning(self) -> None:
        for error in (None, RuntimeError("解绑请求超时")):
            with self.subTest(error=error):
                client = mpa_client.VolcServiceClient(_fake_config().control)
                state = self._new_state(client)
                state["resources"].update(
                    runtime={"id": "rt-1", "status": "Ready", "owned": True},
                    feishu_binding={"app_id": "app-1", "status": "BOUND"},
                )
                with (
                    patch.object(
                        client, "call_agentkit", return_value={"Status": "Deleted"}
                    ) as control,
                    patch.object(mpa, "MpaRuntimeClient") as runtime_client,
                    patch.object(mpa, "emit") as events,
                ):
                    runtime_client.return_value.request.side_effect = error
                    mpa.step_cleanup(client, state, json_output=True)
                self.assertTrue(state["cleaned"])
                self.assertIn(
                    "DeleteRuntime", [item.args[0] for item in control.call_args_list]
                )
                runtime_client.return_value.request.assert_called_once()
                if error:
                    self.assertTrue(
                        any(
                            "解绑请求超时" in event.args[1]
                            for event in events.call_args_list
                        )
                    )
                else:
                    self.assertEqual(
                        state["resources"]["feishu_binding"]["status"], "deleted"
                    )

    def test_resume_reconciliation_on_unknown_intent(self) -> None:
        """CreateRuntimeTemplate intent 未知时通过 ListRuntimes 对账复用，CreateSkillSpace intent 阻断盲目重试。"""
        model_val = _rand_val("model")
        pg_val = _rand_val("pg")
        env_val = _rand_val("env")
        mcp_val = _rand_val("mcp")
        rt_val = _rand_val("rt")
        config = _fake_config(explicit_model_val=model_val)
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)
        state["resources"].update(
            exclusive_gateway={
                "id": "g-test-1",
                "vpc_id": "vpc-gw-1",
                "subnet_ids": ["subnet-a", "subnet-b"],
                "apig_gateway_id": "apig-gw-1",
                "gateway_project": "gw-project",
            },
            endpoint={
                "id": "ep-1",
                "base_url": "https://apig.example",
                "status": "ready",
            },
            postgres={"id": "ws-1", "status": "Ready"},
            environment={"id": "env-1", "status": "Active"},
            tool={"id": "tool-1", "status": "Ready"},
            api_key={"id": "key-1", "status": "active"},
            model_key={"id": "config", "status": "reused", "owned": False},
            agent={"id": "ag-1", "version": 1, "status": "Active"},
            skill_space={"id": "ss-1", "status": "Ready", "owned": True},
            runtime={"name": "mpa-demo-main", "intent": True},
        )
        mpa.secrets_store().save(
            {
                "pg": {
                    "PGHOST": "pg.example.com",
                    "PGPORT": "5432",
                    "PGUSER": "user_admin",
                    mpa_client.PG_PASS_KEY: pg_val,
                    "PGDATABASE": "aidb",
                    "PGSSLMODE": "require",
                },
                "environment_key": env_val,
                "model_api_key": model_val,
                "mcp_secret": mcp_val,
            }
        )

        rt_body = {
            "RuntimeId": "rt-reconciled",
            "Name": "mpa-demo-main",
            "Status": "Ready",
            "ArtifactUrl": "registry.example/mpa:v1",
            "RoleName": mpa.SHARED_MPA_ROLE_NAME,
            "GatewayMode": "Exclusive",
            "GatewayInstanceId": "g-test-1",
            "ApmplusEnable": True,
            "MaxConcurrency": 100,
            "AuthorizerConfiguration": {
                "KeyAuth": {
                    "ApiKey": rt_val,
                    "ApiKeyName": "Authorization",
                    "ApiKeyLocation": "Header",
                }
            },
            "NetworkConfigurations": [
                {"NetworkType": "public", "Endpoint": "https://main.example"},
                {
                    "NetworkType": "private",
                    "VpcConfiguration": {
                        "VpcId": "vpc-gw-1",
                        "SubnetIds": ["subnet-a", "subnet-b"],
                    },
                },
            ],
            "Envs": mpa_client.env_list(
                {
                    "MCP_TOKEN_SECRET": mcp_val,
                    "MPA_FEISHU_EXCLUSIVE_GATEWAY_ID": "g-test-1",
                    "MPA_FEISHU_EXCLUSIVE_PUBLIC_IM_ENDPOINT": "true",
                    "IM_GATEWAY_STARTUP_ENABLED": "false",
                }
            ),
        }
        updated_envs: list[dict] = []

        def fake_agentkit(action, body=None, **_kw):
            if action == "CreateRuntimeTemplate":
                raise AssertionError("intent 存在时不应盲目再次 CreateRuntimeTemplate")
            if action == "ListRuntimes":
                return {
                    "AgentKitRuntimes": [
                        {"RuntimeId": "rt-reconciled", "Name": "mpa-demo-main"}
                    ],
                    "NextToken": None,
                }
            if action == "GetRuntime":
                return {**rt_body, **({"Envs": updated_envs} if updated_envs else {})}
            if action == "UpdateRuntime":
                updated_envs.extend(body["Envs"])
                return {"RuntimeId": "rt-reconciled"}
            raise AssertionError(action)

        health_resp = Mock(status_code=200, content=b'{"status":"healthy"}')
        health_resp.json.return_value = {"status": "healthy"}
        with (
            patch.object(
                client,
                "call",
                side_effect=lambda s, a, p=None, **kw: {"AccountId": "210001"}
                if s == "sts"
                else {},
            ),
            patch.object(client, "call_agentkit", side_effect=fake_agentkit),
            patch.object(
                mpa,
                "ensure_mpa_runtime_role",
                return_value=(mpa.SHARED_MPA_ROLE_NAME, True),
            ),
            patch("mpa_client.requests.request", return_value=health_resp),
        ):
            mpa.step_create_runtime_template(
                client,
                state,
                config,
                {
                    "main_image": "registry.example/mpa:v1",
                    "worker_image": "registry.example/worker:v1",
                    "model": "doubao-seed-evolving",
                },
            )
        self.assertEqual(state["resources"]["runtime"]["id"], "rt-reconciled")

        # CreateSkillSpace 存在未知 intent 且无同名资源时阻断盲目重发
        state["resources"]["skill_space"] = {"name": "ss-x", "intent": True}
        with (
            patch.object(
                client,
                "call_agentkit",
                return_value={"Items": [], "TotalCount": 0},
            ) as ak_mock,
            self.assertRaisesRegex(RuntimeError, "CreateSkillSpace 上次结果未知"),
        ):
            mpa._ensure_skill_space(client, state, "210001", "mi-123")
        ak_mock.assert_called_once()

    def _verify_http(self):
        client = MagicMock()
        client.call_agentkit.return_value = {"Status": "Ready"}
        state = {"resources": {"runtime": {"id": "rt-1", "status": "Ready"}}}
        http = MagicMock()
        http.create_session.side_effect = [{"sessionId": "s1"}, {"sessionId": "s2"}]
        http.run_turn.side_effect = [{"invocationId": "i1"}, {"invocationId": "i2"}]
        self.stack.enter_context(
            patch.object(mpa, "MpaRuntimeClient", return_value=http)
        )
        return http, lambda: mpa.step_verify_worker(client, state, json_output=True)

    @staticmethod
    def _worker_success(invocation):
        return [
            {
                "invocationId": invocation,
                "turnComplete": True,
                "content": {
                    "parts": [
                        {
                            "functionResponse": {
                                "name": "exec_command",
                                "response": {
                                    "commandId": "cmd",
                                    "status": "completed",
                                    "exitCode": 0,
                                },
                            }
                        },
                        {"text": "9193 Linux"},
                    ]
                },
            }
        ]

    def test_verify_worker_retries_cancellation_with_new_session(self):
        http, verify = self._verify_http()
        http.get_events.side_effect = [
            [{"invocationId": "i1", "errorCode": "main_runtime_cancelled"}],
            [
                {"invocationId": "i1", "errorCode": "main_runtime_cancelled"},
                *self._worker_success("i2"),
            ],
        ]
        self.assertTrue(verify()["completed"])
        self.assertEqual(
            http.request.call_args_list,
            [
                call("DELETE", "/api/v1/sessions/s1", allowed=(404,)),
                call("DELETE", "/api/v1/sessions/s2", allowed=(404,)),
            ],
        )
        first, second = http.run_turn.call_args_list
        self.assertEqual([first.args[0], second.args[0]], ["s1", "s2"])
        self.assertNotEqual(first.args[2], second.args[2])
        mpa.time.sleep.assert_called_once_with(5)

    def test_verify_worker_detects_private_image_timeout_while_main_is_waiting(self):
        http, verify = self._verify_http()
        http.get_events.side_effect = [[], self._worker_success("i2")]
        http.request.side_effect = [
            {
                "sessionId": "s1",
                "invocationId": "i1",
                "stages": [
                    {
                        "key": "sandbox.retry",
                        "details": {
                            "errorReason": 'Failed to CreateSession: {"Error":{"Code":"RequestTimeout.CreatePrivateImageSession"}}'
                        },
                    },
                ],
            },
            RuntimeError("cleanup failed"),
            {},
        ]
        self.assertTrue(verify()["containsLinux"])
        self.assertEqual(
            http.request.call_args_list[0],
            call(
                "GET",
                "/api/v1/runtime-console/sessions/s1/lifecycle?invocationId=i1",
                timeout=(3, 5),
            ),
        )
        self.assertEqual(http.get_events.call_args_list, [call("s1"), call("s2")])

    def test_verify_worker_retry_budget_is_shared(self):
        http, verify = self._verify_http()
        http.get_events.side_effect = [
            [
                {
                    "invocationId": "i1",
                    "errorCode": "RequestTimeout.CreatePrivateImageSession",
                }
            ],
            [{"invocationId": "i2", "errorCode": "main_runtime_cancelled"}],
        ]
        with self.assertRaisesRegex(RuntimeError, "main_runtime_cancelled"):
            verify()
        self.assertEqual(http.create_session.call_count, 2)
        mpa.time.sleep.assert_called_once_with(5)

    def test_verify_worker_lifecycle_is_optional_and_scoped(self):
        http, verify = self._verify_http()
        reason = "RequestTimeout.CreatePrivateImageSession"
        retry = {"key": "sandbox.retry", "details": {"errorReason": reason}}
        http.request.side_effect = [
            RuntimeError("404"),
            {"sessionId": "other", "invocationId": "i1", "stages": [retry]},
            {"sessionId": "s1", "invocationId": "old", "stages": [retry]},
            {
                "sessionId": "s1",
                "invocationId": "i1",
                "stages": [
                    {**retry, "key": "other"},
                    {
                        "key": "sandbox.retry",
                        "details": {"errorReason": reason + "Other"},
                    },
                ],
            },
            {},
        ]
        http.get_events.side_effect = [[], [], [], [], self._worker_success("i1")]
        self.assertTrue(verify()["completed"])
        http.create_session.assert_called_once()

    def test_verify_worker_does_not_retry_other_failures(self):
        http, verify = self._verify_http()
        http.get_events.return_value = [
            {"invocationId": "i1", "errorCode": "access_denied"}
        ]
        with self.assertRaisesRegex(RuntimeError, "access_denied"):
            verify()
        http.create_session.assert_called_once()
        mpa.time.sleep.assert_not_called()

    def test_verify_worker_accepts_exec_command_and_legacy_command_execution(
        self,
    ) -> None:
        """verify-worker 同时兼容线上 exec_command (toolType=commandExecution) 与旧版回执，并拒绝非零退出码。"""
        model_val = _rand_val("model")
        rt_val = _rand_val("rt")
        config = _fake_config(explicit_model_val=model_val)
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)
        state["resources"]["runtime"] = {"id": "rt-1", "status": "Ready"}
        runtime_payload = {
            "RuntimeId": "rt-1",
            "Status": "Ready",
            "AuthorizerConfiguration": {"KeyAuth": {"ApiKey": rt_val}},
            "NetworkConfigurations": [
                {"NetworkType": "public", "Endpoint": "https://main.example"}
            ],
        }

        for label, resp_name, exit_code, should_pass in (
            ("exec_command_ok", "exec_command", 0, True),
            ("legacy_commandExecution_ok", "commandExecution", 0, True),
            ("exec_command_nonzero", "exec_command", 1, False),
        ):
            with self.subTest(case=label):
                fake_http = MagicMock()
                fake_http.create_session.return_value = {"sessionId": "sess-v1"}
                fake_http.run_turn.return_value = {"invocationId": "inv-v1"}
                fake_http.get_events.return_value = [
                    {
                        "invocationId": "inv-v1",
                        "content": {
                            "parts": [
                                {
                                    "functionResponse": {
                                        "id": "call-1",
                                        "name": resp_name,
                                        "response": {
                                            "commandId": "call-1",
                                            "toolType": "commandExecution",
                                            "status": "completed",
                                            "exitCode": exit_code,
                                        },
                                    }
                                }
                            ]
                        },
                    },
                    {
                        "invocationId": "inv-v1",
                        "turnComplete": True,
                        "content": {"parts": [{"text": "317*29=9193, uname -s=Linux"}]},
                    },
                ]
                with (
                    patch.object(client, "call_agentkit", return_value=runtime_payload),
                    patch("mpa.MpaRuntimeClient", return_value=fake_http),
                ):
                    if should_pass:
                        res = mpa.step_verify_worker(client, state)
                        self.assertTrue(res["contains9193"])
                        self.assertTrue(res["containsLinux"])
                        self.assertEqual(res["commands"][0]["exitCode"], 0)
                        fake_http.request.assert_called_once_with(
                            "DELETE", "/api/v1/sessions/sess-v1", allowed=(404,)
                        )
                    else:
                        with self.assertRaisesRegex(RuntimeError, "commandExecution"):
                            mpa.step_verify_worker(client, state)

    def test_load_mpa_settings_openviking_toggle(self) -> None:
        """OpenViking 开关默认开启，支持 YAML 与 CLI 覆盖并拒绝冲突参数。"""
        config = _fake_config()
        args = SimpleNamespace(
            exclusive_gateway_id=None,
            name=None,
            main_image=None,
            worker_image=None,
            model=None,
            enable_openviking=False,
            disable_openviking=False,
        )
        settings = mpa.load_mpa_settings(args, config)
        self.assertTrue(settings["openviking_enabled"])

        raw_disabled = deepcopy(self.raw_yaml)
        raw_disabled["mpa"]["openviking"] = {"enabled": False}
        self.config_file.write_text(yaml.safe_dump(raw_disabled), encoding="utf-8")
        self.assertFalse(mpa.load_mpa_settings(args, config)["openviking_enabled"])

        args.enable_openviking = True
        self.assertTrue(mpa.load_mpa_settings(args, config)["openviking_enabled"])

        args.enable_openviking = False
        args.disable_openviking = True
        raw_enabled = deepcopy(self.raw_yaml)
        raw_enabled["mpa"]["openviking"] = {"enabled": True}
        self.config_file.write_text(yaml.safe_dump(raw_enabled), encoding="utf-8")
        self.assertFalse(mpa.load_mpa_settings(args, config)["openviking_enabled"])

        args.enable_openviking = True
        with self.assertRaisesRegex(RuntimeError, "不能同时指定"):
            mpa.load_mpa_settings(args, config)

    def test_create_openviking_lifecycle_and_secret_isolation(self) -> None:
        """OpenViking 建库仅在传输体注入模型 Key，轮询 READY 并仅将 API Key 存入 secrets.json。"""
        model_val = _rand_val("model")
        ov_val = _rand_val("ov")
        config = _fake_config(explicit_model_val=model_val)
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)
        state["resources"]["agent"] = {"id": "ag-1", "status": "Active"}
        mpa.secrets_store().save({"model_api_key": model_val})

        calls: list[tuple[str, str, dict]] = []
        get_count = 0

        def fake_call(svc, action, params=None, **_kw):
            nonlocal get_count
            body = deepcopy(params or {})
            calls.append((svc, action, body))
            if svc == "sts" and action == "GetCallerIdentity":
                return {"AccountId": "210001"}
            if svc == "vikingdb" and action == "CreateOpenVikingCollection":
                return {"Success": True, "ResourceID": "ov-test-1"}
            if svc == "vikingdb" and action == "GetOpenVikingCollection":
                get_count += 1
                _, mpa_agent_id = mpa.compute_internal_identity(
                    "210001", state["deployment_name"]
                )
                expected = mpa._openviking_request_body(
                    "210001", "cn-beijing", mpa_agent_id, "default"
                )
                row = deepcopy(expected)
                row["VLM"]["ModelName"] = "doubao-seed-2-0-lite"
                row["ResourceID"] = "ov-test-1"
                row["Status"] = "INIT" if get_count == 1 else "READY"
                return row
            if svc == "vikingdb" and action == "AccessOpenVikingApiKey":
                return {
                    "ResourceID": "ov-test-1",
                    "UserID": "default",
                    "ApiKey": ov_val,
                }
            raise AssertionError((svc, action))

        with patch.object(client, "call", side_effect=fake_call):
            mpa.step_create_openviking(
                client, state, config, {"openviking_enabled": True}
            )

        create_req = [
            body
            for svc, act, body in calls
            if svc == "vikingdb" and act == "CreateOpenVikingCollection"
        ][0]
        self.assertEqual(create_req["VLM"]["Credentials"][0]["ApiKey"], model_val)
        self.assertEqual(create_req["Embedding"]["Credentials"][0]["ApiKey"], model_val)
        self.assertEqual(get_count, 2)
        saved_ov = state["resources"]["openviking"]
        self.assertEqual(saved_ov["id"], "ov-test-1")
        self.assertEqual(saved_ov["status"], "READY")
        self.assertEqual(saved_ov["url"], mpa.OPENVIKING_DATA_URL)
        self.assertNotIn(model_val, self.state_file.read_text(encoding="utf-8"))
        self.assertNotIn(ov_val, self.state_file.read_text(encoding="utf-8"))
        self.assertEqual(mpa.secrets_store().load()["openviking_api_key"], ov_val)

    def test_create_openviking_rejection_resets_intent_and_unknown_blocks_retry(
        self,
    ) -> None:
        """明确拒绝重置 intent 可重试；未知异常保留 intent 阻断重复建库，非 cn-beijing 明确拒绝。"""
        model_val = _rand_val("model")
        config = _fake_config(explicit_model_val=model_val)
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)
        state["resources"]["agent"] = {"id": "ag-1", "status": "Active"}
        mpa.secrets_store().save({"model_api_key": model_val})

        with patch.object(
            client,
            "call",
            side_effect=[
                {"AccountId": "210001"},
                HarnessInfraError(
                    "vikingdb:CreateOpenVikingCollection",
                    "QuotaExceeded",
                    "quota exceeded",
                    status_code=400,
                ),
            ],
        ):
            with self.assertRaises(HarnessInfraError):
                mpa.step_create_openviking(
                    client, state, config, {"openviking_enabled": True}
                )
        self.assertFalse(state["resources"]["openviking"]["intent"])

        with patch.object(
            client,
            "call",
            side_effect=[
                {"AccountId": "210001"},
                HarnessInfraError(
                    "vikingdb:CreateOpenVikingCollection",
                    "InternalError",
                    "gateway timeout",
                    status_code=504,
                ),
            ],
        ):
            with self.assertRaisesRegex(RuntimeError, "结果未知"):
                mpa.step_create_openviking(
                    client, state, config, {"openviking_enabled": True}
                )
        self.assertTrue(state["resources"]["openviking"]["intent"])

        with patch.object(client, "call", return_value={"AccountId": "210001"}):
            with self.assertRaisesRegex(RuntimeError, "上次结果未知"):
                mpa.step_create_openviking(
                    client, state, config, {"openviking_enabled": True}
                )

        shanghai_cfg = ControlConfig(
            _rand_val("ak"),
            _rand_val("sk"),
            "cn-shanghai",
            "agentkit",
            "open.volcengineapi.com",
        )
        shanghai_client = mpa_client.VolcServiceClient(shanghai_cfg)
        with self.assertRaisesRegex(RuntimeError, "cn-beijing"):
            mpa.step_create_openviking(
                shanghai_client, state, config, {"openviking_enabled": True}
            )

    def test_create_openviking_disabled_skips_cloud_calls(self) -> None:
        """关闭 OpenViking 时不发起任何云端请求。"""
        config = _fake_config()
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)
        with patch.object(client, "call") as call_mock:
            mpa.step_create_openviking(
                client, state, config, {"openviking_enabled": False}
            )
        call_mock.assert_not_called()
        self.assertNotIn("openviking", state["resources"])

    def test_runtime_template_injects_openviking_envs_when_enabled_and_omits_when_disabled(
        self,
    ) -> None:
        """开启 OpenViking 时向 Main 注入 5 项环境变量；关闭时仅保留 OPENVIKING_ENABLED=false。"""
        pg_val = _rand_val("pg")
        env_val = _rand_val("env")
        model_val = _rand_val("model")
        mcp_val = _rand_val("mcp")
        rt_val = _rand_val("rt")
        ov_val = _rand_val("ov")
        config = _fake_config(
            explicit_model_val=model_val,
            runtime_network={
                "vpc_id": "vpc-gw-1",
                "subnet_ids": ["subnet-a", "subnet-b"],
            },
        )
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)
        state["resources"].update(
            exclusive_gateway={
                "id": "g-test-1",
                "vpc_id": "vpc-gw-1",
                "subnet_ids": ["subnet-a", "subnet-b"],
                "gateway_project": "gw-project",
            },
            endpoint={
                "id": "ep-1",
                "base_url": "https://apig.example",
                "status": "ready",
            },
            postgres={"id": "ws-1", "status": "Ready"},
            environment={"id": "env-1", "status": "Active"},
            tool={"id": "tool-1", "status": "Ready"},
            agent={"id": "ag-1", "status": "Active"},
            skill_space={"id": "ss-1", "status": "Ready"},
            openviking={
                "id": "ov-test-1",
                "url": mpa.OPENVIKING_DATA_URL,
                "status": "READY",
            },
        )
        state["resources"][mpa.WORKER_CRED_RESOURCE] = {
            "id": "ak-1",
            "status": "active",
        }
        mpa.secrets_store().save(
            {
                "pg": {
                    "PGHOST": "pg.example.com",
                    "PGPORT": "5432",
                    "PGUSER": "user_admin",
                    mpa_client.PG_PASS_KEY: pg_val,
                    "PGDATABASE": "aidb",
                    "PGSSLMODE": "require",
                },
                "environment_key": env_val,
                "model_api_key": model_val,
                "mcp_secret": mcp_val,
                "openviking_api_key": ov_val,
            }
        )

        captured: dict = {}

        def fake_agentkit(action, body=None, project_name=""):
            if action == "CreateRuntimeTemplate":
                captured["create_envs"] = body["Envs"]
                self.assertNotIn("EgressNetworkConfiguration", body)
                self.assertEqual(
                    body["NetworkConfiguration"]["VpcConfiguration"]["SubnetIds"],
                    ["subnet-a", "subnet-b"],
                )
                self.assertNotIn(
                    "SecurityGroupIds", body["NetworkConfiguration"]["VpcConfiguration"]
                )
                return {"RuntimeId": "rt-1"}
            if action == "GetRuntime":
                current_envs = captured.get("update_envs")
                return {
                    "RuntimeId": "rt-1",
                    "Name": f"{state['deployment_name']}-main",
                    "Status": "Ready" if current_envs else "UnReleased",
                    "ArtifactUrl": "registry.example/mpa:v1",
                    "RoleName": mpa.SHARED_MPA_ROLE_NAME,
                    "GatewayMode": "Exclusive",
                    "GatewayInstanceId": "g-test-1",
                    "ApmplusEnable": True,
                    "MaxConcurrency": 100,
                    "Tags": mpa.MPA_RUNTIME_TAGS,
                    "AuthorizerConfiguration": {
                        "KeyAuth": {
                            "ApiKey": rt_val,
                            "ApiKeyName": "Authorization",
                            "ApiKeyLocation": "Header",
                        }
                    },
                    "NetworkConfigurations": [
                        {"NetworkType": "public", "Endpoint": "https://main.example"},
                        {
                            "NetworkType": "private",
                            "VpcConfiguration": {
                                "VpcId": "vpc-gw-1",
                                "SubnetIds": ["subnet-a", "subnet-b"],
                            },
                        },
                    ],
                    "Envs": current_envs
                    or mpa_client.env_list(
                        {**captured["create_envs"], "MCP_TOKEN_SECRET": mcp_val}
                    ),
                }
            if action == "UpdateRuntime":
                captured["update_envs"] = body["Envs"]
                return {"RuntimeId": "rt-1"}
            raise AssertionError(action)

        health_resp = Mock(status_code=200, content=b'{"status":"healthy"}')
        health_resp.json.return_value = {"status": "healthy"}

        with (
            patch.object(
                client,
                "call",
                side_effect=lambda svc, act, *_a, **_k: {"AccountId": "210001"}
                if svc == "sts"
                else {},
            ),
            patch.object(client, "call_agentkit", side_effect=fake_agentkit),
            patch.object(
                mpa,
                "ensure_mpa_runtime_role",
                return_value=(mpa.SHARED_MPA_ROLE_NAME, True),
            ),
            patch("mpa_client.requests.request", return_value=health_resp),
        ):
            mpa.step_create_runtime_template(
                client,
                state,
                config,
                {
                    "main_image": "registry.example/mpa:v1",
                    "worker_image": "registry.example/worker:v1",
                    "model": "doubao-seed-evolving",
                    "openviking_enabled": True,
                },
            )

        self.assertEqual(captured["create_envs"]["OPENVIKING_ENABLED"], "true")
        self.assertEqual(captured["create_envs"]["OPENVIKING_RESOURCE_ID"], "ov-test-1")
        update_map = {item["Key"]: item["Value"] for item in captured["update_envs"]}
        self.assertEqual(update_map["OPENVIKING_ENABLED"], "true")
        self.assertEqual(update_map["OPENVIKING_URL"], mpa.OPENVIKING_DATA_URL)
        self.assertEqual(update_map["OPENVIKING_RESOURCE_ID"], "ov-test-1")
        self.assertEqual(update_map["OPENVIKING_API_KEY"], ov_val)
        self.assertEqual(update_map["OPENVIKING_USER"], "default")

        disabled_envs = mpa._build_mpa_runtime_envs(
            account_id="210001",
            region="cn-beijing",
            deployment_name="mpa-demo",
            gateway_id="g-test-1",
            tool_id="tool-1",
            agent_id="ag-1",
            skill_space_id="ss-1",
            model_id="doubao-seed-evolving",
            model_base_url="https://ark.cn-beijing.volces.com/api/v3",
            pg={"PGHOST": "pg.example.com"},
            model_api_key=model_val,
            mcp_secret=mcp_val,
        )
        self.assertEqual(disabled_envs["OPENVIKING_ENABLED"], "false")
        self.assertNotIn("OPENVIKING_RESOURCE_ID", disabled_envs)
        self.assertNotIn("OPENVIKING_API_KEY", disabled_envs)

    def test_cleanup_preserves_openviking_resource(self) -> None:
        """cleanup 保留 OpenViking 知识库，不调用任何 vikingdb 删除接口。"""
        config = _fake_config()
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)
        state["resources"].update(
            openviking={
                "id": "ov-keep-1",
                "url": mpa.OPENVIKING_DATA_URL,
                "status": "READY",
                "owned": True,
            }
        )
        called_services: list[str] = []

        with patch.object(
            client,
            "call",
            side_effect=lambda svc, *_a, **_k: called_services.append(svc) or {},
        ):
            mpa.step_cleanup(client, state)

        self.assertTrue(state["cleaned"])
        self.assertEqual(called_services, [])

    def test_load_mpa_settings_agent_and_skill_space_id(self) -> None:
        """agent_id / skill_space_id 支持 YAML 环境变量展开、CLI 覆盖及格式校验。"""
        config = _fake_config()
        args = SimpleNamespace(
            exclusive_gateway_id=None,
            name=None,
            main_image=None,
            worker_image=None,
            model=None,
            agent_id=None,
            skill_space_id=None,
            enable_openviking=False,
            disable_openviking=False,
        )
        defaults = mpa.load_mpa_settings(args, config)
        self.assertEqual(defaults["agent_id"], "")
        self.assertEqual(defaults["skill_space_id"], "")

        raw_with_ids = deepcopy(self.raw_yaml)
        raw_with_ids["mpa"]["agent_id"] = "${TEST_MPA_AGENT_ID}"
        raw_with_ids["mpa"]["skill_space_id"] = "${TEST_MPA_SKILL_SPACE_ID}"
        self.config_file.write_text(yaml.safe_dump(raw_with_ids), encoding="utf-8")
        with patch.dict(
            os.environ,
            {
                "TEST_MPA_AGENT_ID": "a-yaml-123",
                "TEST_MPA_SKILL_SPACE_ID": "s-yaml-456",
            },
        ):
            from_yaml = mpa.load_mpa_settings(args, config)
        self.assertEqual(from_yaml["agent_id"], "a-yaml-123")
        self.assertEqual(from_yaml["skill_space_id"], "s-yaml-456")

        args.agent_id = "a-cli-789"
        args.skill_space_id = "s-cli-012"
        with patch.dict(
            os.environ,
            {
                "TEST_MPA_AGENT_ID": "a-yaml-123",
                "TEST_MPA_SKILL_SPACE_ID": "s-yaml-456",
            },
        ):
            from_cli = mpa.load_mpa_settings(args, config)
        self.assertEqual(from_cli["agent_id"], "a-cli-789")
        self.assertEqual(from_cli["skill_space_id"], "s-cli-012")

        args.agent_id = "bad/agent"
        with self.assertRaisesRegex(RuntimeError, "AgentID 格式无效"):
            mpa.load_mpa_settings(args, config)
        args.agent_id = None
        args.skill_space_id = "bad space"
        with self.assertRaisesRegex(RuntimeError, "SkillSpace ID 格式无效"):
            mpa.load_mpa_settings(args, config)

    def test_create_agent_reuses_existing_agent_and_skill_space_without_mutating(
        self,
    ) -> None:
        """传入 agent_id / skill_space_id 时只读校验并复用，不创建、不修改，续跑亦不覆盖。"""
        model_val = _rand_val("model")
        config = _fake_config(explicit_model_val=model_val)
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)

        calls: list[tuple[str, str, dict]] = []

        def fake_call(svc, action, params=None, **_kw):
            calls.append((svc, action, dict(params or {})))
            if svc == "sts" and action == "GetCallerIdentity":
                return {"AccountId": "210001"}
            raise AssertionError((svc, action))

        def fake_agentkit(action, body=None, **_kw):
            calls.append(("agentkit", action, dict(body or {})))
            if action == "GetAgent":
                return {
                    "AgentID": "ag-user-1",
                    "Name": "user-coffee-agent",
                    "AgentVersion": 3,
                    "Status": "Active",
                    "Tools": [],
                }
            if action == "GetSkillSpace":
                return {
                    "Id": "ss-user-1",
                    "Name": "user-skills",
                    "Status": "Ready",
                }
            raise AssertionError(action)

        with (
            patch.object(client, "call", side_effect=fake_call),
            patch.object(client, "call_agentkit", side_effect=fake_agentkit),
        ):
            mpa.step_create_agent(
                client,
                state,
                config,
                {
                    "model": "doubao-seed-evolving",
                    "agent_id": "ag-user-1",
                    "skill_space_id": "ss-user-1",
                },
                skip_model_probe=True,
            )

        self.assertEqual(state["resources"]["agent"]["id"], "ag-user-1")
        self.assertFalse(state["resources"]["agent"]["owned"])
        self.assertEqual(state["resources"]["skill_space"]["id"], "ss-user-1")
        self.assertFalse(state["resources"]["skill_space"]["owned"])
        actions = [act for _, act, _ in calls]
        self.assertNotIn("CreateAgent", actions)
        self.assertNotIn("UpdateAgent", actions)
        self.assertNotIn("ListSkillSpaces", actions)
        self.assertNotIn("CreateSkillSpace", actions)

        # 不再显式传参续跑 create-agent 时，也保持 owned=False 且不触发 UpdateAgent
        calls.clear()
        with (
            patch.object(client, "call", side_effect=fake_call),
            patch.object(client, "call_agentkit", side_effect=fake_agentkit),
            patch("sys.stdout", io.StringIO()),
        ):
            mpa.step_create_agent(
                client,
                state,
                config,
                {"model": "doubao-seed-evolving"},
                skip_model_probe=True,
            )
        resume_actions = [act for _, act, _ in calls]
        self.assertNotIn("CreateAgent", resume_actions)
        self.assertNotIn("UpdateAgent", resume_actions)
        self.assertNotIn("CreateSkillSpace", resume_actions)

        # 替换成不同 ID 必须拒绝
        with self.assertRaisesRegex(RuntimeError, "不一致"):
            mpa._bind_existing_agent(client, state, "ag-other")
        with self.assertRaisesRegex(RuntimeError, "不一致"):
            mpa._bind_existing_skill_space(client, state, "ss-other")

        # 状态异常必须拒绝
        fresh_state = self._new_state(client)
        with patch.object(
            client,
            "call_agentkit",
            return_value={"AgentID": "ag-dead", "Status": "Archived"},
        ):
            with self.assertRaisesRegex(RuntimeError, "状态异常"):
                mpa._bind_existing_agent(client, fresh_state, "ag-dead")
        with patch.object(
            client,
            "call_agentkit",
            return_value={"Id": "ss-dead", "Status": "Deleted"},
        ):
            with self.assertRaisesRegex(RuntimeError, "状态异常"):
                mpa._bind_existing_skill_space(client, fresh_state, "ss-dead")

    def test_skip_create_agent_with_direct_ids_in_openviking_and_runtime_template(
        self,
    ) -> None:
        """跳过 create-agent 直接传 --agent-id / --skill-space-id 给后续步骤，自动补齐 model_api_key 并注入 Runtime。"""
        pg_val = _rand_val("pg")
        env_val = _rand_val("env")
        model_val = _rand_val("model")
        mcp_val = _rand_val("mcp")
        rt_val = _rand_val("rt")
        ov_val = _rand_val("ov")
        config = _fake_config(
            explicit_model_val=model_val,
            runtime_network={
                "vpc_id": "vpc-gw-1",
                "subnet_ids": ["subnet-a", "subnet-b"],
            },
        )
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)
        state["resources"].update(
            exclusive_gateway={
                "id": "g-test-1",
                "vpc_id": "vpc-gw-1",
                "subnet_ids": ["subnet-a", "subnet-b"],
                "gateway_project": "gw-project",
            },
            endpoint={
                "id": "ep-1",
                "base_url": "https://apig.example",
                "status": "ready",
            },
            postgres={"id": "ws-1", "status": "Ready"},
            environment={"id": "env-1", "status": "Active"},
            tool={"id": "tool-1", "status": "Ready"},
        )
        state["resources"][mpa.WORKER_CRED_RESOURCE] = {
            "id": "ak-1",
            "status": "active",
        }
        mpa.secrets_store().save(
            {
                "pg": {
                    "PGHOST": "pg.example.com",
                    "PGPORT": "5432",
                    "PGUSER": "user_admin",
                    mpa_client.PG_PASS_KEY: pg_val,
                    "PGDATABASE": "aidb",
                    "PGSSLMODE": "require",
                },
                "environment_key": env_val,
                "mcp_secret": mcp_val,
            }
        )

        captured: dict = {}

        def fake_call(svc, action, params=None, **_kw):
            if svc == "sts" and action == "GetCallerIdentity":
                return {"AccountId": "210001"}
            if svc == "tag" and action == "TagResources":
                return {}
            if svc == "vikingdb" and action == "CreateOpenVikingCollection":
                return {"Success": True, "ResourceID": "ov-direct-1"}
            if svc == "vikingdb" and action == "GetOpenVikingCollection":
                _, mpa_agent_id = mpa.compute_internal_identity(
                    "210001", state["deployment_name"]
                )
                row = deepcopy(
                    mpa._openviking_request_body(
                        "210001", "cn-beijing", mpa_agent_id, "default"
                    )
                )
                row["ResourceID"] = "ov-direct-1"
                row["Status"] = "READY"
                return row
            if svc == "vikingdb" and action == "AccessOpenVikingApiKey":
                return {
                    "ResourceID": "ov-direct-1",
                    "UserID": "default",
                    "ApiKey": ov_val,
                }
            raise AssertionError((svc, action))

        def fake_agentkit(action, body=None, project_name="", **_kw):
            if action == "GetAgent":
                return {
                    "AgentID": "ag-direct-1",
                    "Name": "direct-agent",
                    "AgentVersion": 2,
                    "Status": "Active",
                    "Payload": {"version": "v1", "tools": []},
                }
            if action == "GetSkillSpace":
                return {
                    "Id": "ss-direct-1",
                    "Name": "direct-skills",
                    "Status": "Ready",
                }
            if action == "CreateRuntimeTemplate":
                captured["create_envs"] = body["Envs"]
                return {"RuntimeId": "rt-direct-1"}
            if action == "GetRuntime":
                current_envs = captured.get("update_envs")
                return {
                    "RuntimeId": "rt-direct-1",
                    "Name": f"{state['deployment_name']}-main",
                    "Status": "Ready" if current_envs else "UnReleased",
                    "ArtifactUrl": "registry.example/mpa:v1",
                    "RoleName": mpa.SHARED_MPA_ROLE_NAME,
                    "GatewayMode": "Exclusive",
                    "GatewayInstanceId": "g-test-1",
                    "ApmplusEnable": True,
                    "MaxConcurrency": 100,
                    "Tags": mpa.MPA_RUNTIME_TAGS,
                    "AuthorizerConfiguration": {
                        "KeyAuth": {
                            "ApiKey": rt_val,
                            "ApiKeyName": "Authorization",
                            "ApiKeyLocation": "Header",
                        }
                    },
                    "NetworkConfigurations": [
                        {"NetworkType": "public", "Endpoint": "https://main.example"},
                        {
                            "NetworkType": "private",
                            "VpcConfiguration": {
                                "VpcId": "vpc-gw-1",
                                "SubnetIds": ["subnet-a", "subnet-b"],
                            },
                        },
                    ],
                    "Envs": current_envs
                    or mpa_client.env_list(
                        {**captured["create_envs"], "MCP_TOKEN_SECRET": mcp_val}
                    ),
                }
            if action == "UpdateRuntime":
                captured["update_envs"] = body["Envs"]
                return {"RuntimeId": "rt-direct-1"}
            raise AssertionError(action)

        health_resp = Mock(status_code=200, content=b'{"status":"healthy"}')
        health_resp.json.return_value = {"status": "healthy"}

        with (
            patch.object(client, "call", side_effect=fake_call),
            patch.object(client, "call_agentkit", side_effect=fake_agentkit),
            patch.object(
                mpa,
                "ensure_mpa_runtime_role",
                return_value=(mpa.SHARED_MPA_ROLE_NAME, True),
            ),
            patch("mpa_client.requests.request", return_value=health_resp),
        ):
            mpa.step_create_openviking(
                client,
                state,
                config,
                {
                    "model": "doubao-seed-evolving",
                    "agent_id": "ag-direct-1",
                    "openviking_enabled": True,
                },
                skip_model_probe=True,
            )
            self.assertEqual(mpa.secrets_store().load()["model_api_key"], model_val)

            mpa.step_create_runtime_template(
                client,
                state,
                config,
                {
                    "main_image": "registry.example/mpa:v1",
                    "worker_image": "registry.example/worker:v1",
                    "model": "doubao-seed-evolving",
                    "agent_id": "ag-direct-1",
                    "skill_space_id": "ss-direct-1",
                    "openviking_enabled": True,
                },
                skip_model_probe=True,
            )

        update_map = {item["Key"]: item["Value"] for item in captured["update_envs"]}
        self.assertEqual(update_map["MPA_HARNESS_ID"], "ag-direct-1")
        self.assertEqual(update_map["MPA_AKX_DEFAULT_AGENT_ID"], "ag-direct-1")
        self.assertEqual(update_map["SKILL_SPACE_ID"], "ss-direct-1")
        self.assertFalse(state["resources"]["agent"]["owned"])
        self.assertFalse(state["resources"]["skill_space"]["owned"])

        # 同时验证跳过 create-agent 与 create-openviking 直接进入 create-runtime-template 时也能自动补齐 model_api_key
        state_no_ov = self._new_state(client)
        state_no_ov["resources"].update(
            exclusive_gateway={
                "id": "g-test-1",
                "vpc_id": "vpc-gw-1",
                "subnet_ids": ["subnet-a", "subnet-b"],
                "gateway_project": "gw-project",
            },
            endpoint={
                "id": "ep-1",
                "base_url": "https://apig.example",
                "status": "ready",
            },
            postgres={"id": "ws-1", "status": "Ready"},
            environment={"id": "env-1", "status": "Active"},
            tool={"id": "tool-1", "status": "Ready"},
        )
        state_no_ov["resources"][mpa.WORKER_CRED_RESOURCE] = {
            "id": "ak-1",
            "status": "active",
        }
        mpa.secrets_store().save(
            {
                "pg": {
                    "PGHOST": "pg.example.com",
                    "PGPORT": "5432",
                    "PGUSER": "user_admin",
                    mpa_client.PG_PASS_KEY: pg_val,
                    "PGDATABASE": "aidb",
                    "PGSSLMODE": "require",
                },
                "environment_key": env_val,
                "mcp_secret": mcp_val,
            }
        )
        captured.clear()
        with (
            patch.object(client, "call", side_effect=fake_call),
            patch.object(client, "call_agentkit", side_effect=fake_agentkit),
            patch.object(
                mpa,
                "ensure_mpa_runtime_role",
                return_value=(mpa.SHARED_MPA_ROLE_NAME, True),
            ),
            patch("mpa_client.requests.request", return_value=health_resp),
        ):
            mpa.step_create_runtime_template(
                client,
                state_no_ov,
                config,
                {
                    "main_image": "registry.example/mpa:v1",
                    "worker_image": "registry.example/worker:v1",
                    "model": "doubao-seed-evolving",
                    "agent_id": "ag-direct-1",
                    "skill_space_id": "ss-direct-1",
                    "openviking_enabled": False,
                },
                skip_model_probe=True,
            )
        update_no_ov = {item["Key"]: item["Value"] for item in captured["update_envs"]}
        self.assertEqual(update_no_ov["MPA_HARNESS_ID"], "ag-direct-1")
        self.assertEqual(update_no_ov["SKILL_SPACE_ID"], "ss-direct-1")
        self.assertEqual(mpa.secrets_store().load()["model_api_key"], model_val)

    def test_cleanup_preserves_reused_agent_and_skill_space(self) -> None:
        """cleanup 保留外部复用的 Agent 与 SkillSpace，不调用 ArchiveAgent 或 DeleteSkillSpace。"""
        config = _fake_config()
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)
        state["resources"].update(
            runtime={"id": "rt-1", "status": "Ready", "owned": True},
            environment={"id": "env-1", "status": "Active", "owned": True},
            tool={"id": "tool-1", "status": "Ready", "owned": True},
            agent={"id": "ag-user-1", "status": "Active", "owned": False},
            skill_space={"id": "ss-user-1", "status": "reused", "owned": False},
            postgres={"id": "ws-1", "status": "Ready", "owned": True},
        )
        actions: list[str] = []

        def fake_agentkit(action, body=None, **_kw):
            actions.append(action)
            if action == "GetRuntime":
                if "DeleteRuntime" in actions:
                    raise HarnessInfraError(
                        "GetRuntime",
                        "InvalidAgentKitRuntime.NotFound",
                        "gone",
                        status_code=400,
                    )
                return {"RuntimeId": "rt-1", "Status": "Ready"}
            if action == "ListSessions":
                return {"SessionInfos": []}
            if action == "GetEnvironment":
                raise HarnessInfraError(
                    "GetEnvironment",
                    "InvalidEnvironment.NotFound",
                    "gone",
                    status_code=404,
                )
            if action == "GetTool":
                raise HarnessInfraError(
                    "GetTool", "InvalidTool.NotFound", "gone", status_code=404
                )
            return {}

        def fake_call(svc, action, params=None, **_kw):
            actions.append(f"{svc}:{action}")
            if svc == "aidap" and action == "DescribeWorkspaceDetail":
                if "aidap:DeleteWorkspace" in actions:
                    raise HarnessInfraError(
                        "DescribeWorkspaceDetail",
                        "ResourceNotFound",
                        "gone",
                        status_code=404,
                    )
                return {
                    "Workspace": {
                        "WorkspaceId": "ws-1",
                        "WorkspaceStatus": "Running",
                        "DeletionProtectionStatus": "Disabled",
                    }
                }
            return {}

        with (
            patch.object(client, "call_agentkit", side_effect=fake_agentkit),
            patch.object(client, "call", side_effect=fake_call),
            patch.object(client.agentkit, "call", side_effect=fake_agentkit),
        ):
            mpa.step_cleanup(client, state)

        self.assertTrue(state["cleaned"])
        self.assertIn("DeleteRuntime", actions)
        self.assertIn("DeleteEnvironment", actions)
        self.assertIn("DeleteTool", actions)
        self.assertIn("aidap:DeleteWorkspace", actions)
        self.assertNotIn("ArchiveAgent", actions)
        self.assertNotIn("DeleteSkillSpace", actions)

    def test_create_agent_reuses_full_config_yaml_payload(self) -> None:
        """CreateAgent 完整透传 config.yaml 的 agent Payload（model/skills/mcpServers/tools/soul/webSearch）且凭据不落盘。"""
        model_val = _rand_val("model")
        mcp_hdr_val = _rand_val("mcp")
        model_env_name = "TEST_MPA_MODEL_ENV"
        mcp_env_name = "TEST_MPA_MCP_ENV"
        model_env_ref = f"${{{model_env_name}}}"
        mcp_auth_ref = f"Bearer ${{{mcp_env_name}}}"
        raw = yaml.safe_load(
            config_module.EXAMPLE_CONFIG_PATH.read_text(encoding="utf-8")
        )
        raw["volcengine"]["access_key"] = _rand_val("ak")
        raw["volcengine"]["secret_key"] = _rand_val("sk")
        custom_tools = [
            {
                "Type": "agent_toolset_20260401",
                "DefaultConfig": {
                    "Enabled": True,
                    "PermissionPolicy": {"Type": "always_allow"},
                },
            }
        ]
        raw["agent"].update(
            {
                "version": "v1",
                "systemPrompt": "你是一个咖啡知识专家智能体。请分析用户目标，按步骤完成任务并清晰说明结果。",
                "soul": "严谨、克制",
                "model": [
                    {
                        "model": "doubao-seed-2-1-turbo-260628",
                        "modelBaseUrl": "https://ark.cn-beijing.volces.com/api/v3",
                        "apiKey": model_env_ref,
                        "apiKeyName": "",
                    },
                    {
                        "model": "doubao-seed-2-0-pro-260215",
                        "modelBaseUrl": "https://example.org/api/v3",
                        "apiKey": "",
                        "apiKeyName": "",
                    },
                ],
                "skills": [
                    {
                        "type": "external_skill_package",
                        "source": "public_url",
                        "url": "https://api.skillhub.cn/api/v1/download?slug=%40ake%2Fdev-god",
                        "version": "v1",
                    }
                ],
                "mcpServers": [
                    {
                        "name": "deepwiki",
                        "url": "https://mcp.deepwiki.com/mcp",
                        "protocol": "streamable_http",
                    },
                    {
                        "name": "thinking",
                        "url": "https://example.com/mcp",
                        "headers": {
                            "Authorization": mcp_auth_ref,
                            "x-extra": "coffee",
                        },
                    },
                ],
                "tools": custom_tools,
                "knowledge": [{"id": "kb-coffee-1"}],
                "webSearch": True,
            }
        )
        with (
            patch.dict(
                os.environ,
                {
                    model_env_name: model_val,
                    mcp_env_name: mcp_hdr_val,
                },
            ),
            patch.object(config_module, "_read_yaml", return_value=raw),
        ):
            config = config_module.validated_config(
                require_model_key_name=False, require_credentials=True
            )
            client = mpa_client.VolcServiceClient(config.control)
            state = self._new_state(client)
            state["resources"]["environment"] = {"id": "env-1", "status": "Active"}
            state["resources"]["runtime"] = {"id": "r-main"}

            captured_create: list[dict] = []

            def fake_call(svc, action, params=None, **_kw):
                if svc == "sts" and action == "GetCallerIdentity":
                    return {"AccountId": "210001"}
                raise AssertionError((svc, action))

            def fake_agentkit(action, body=None, **_kw):
                if action == "CreateAgent":
                    captured_create.append(deepcopy(body or {}))
                    return {
                        "AgentID": "ag-payload-1",
                        "Name": "mpa-demo-agent",
                        "AgentVersion": 1,
                        "Status": "Active",
                    }
                if action == "ListSkillSpaces":
                    return {
                        "Items": [{"Id": "ss-1", "Name": body["Filter"]["Name"]}],
                        "TotalCount": 1,
                    }
                raise AssertionError(action)

            with (
                patch.object(client, "call", side_effect=fake_call),
                patch.object(client, "call_agentkit", side_effect=fake_agentkit),
            ):
                mpa.step_create_agent(
                    client,
                    state,
                    config,
                    {"model": "doubao-seed-override"},
                    skip_model_probe=True,
                )

        req = captured_create[0]
        for legacy_field in ("Model", "System", "Tools", "McpServers", "Skills"):
            self.assertNotIn(legacy_field, req)
        payload = req["Payload"]
        self.assertEqual(payload["version"], "v1")
        self.assertEqual(
            payload["systemPrompt"],
            "你是一个咖啡知识专家智能体。请分析用户目标，按步骤完成任务并清晰说明结果。",
        )
        self.assertEqual(payload["soul"], "严谨、克制")
        self.assertEqual(
            payload["model"],
            [
                {
                    "model": "doubao-seed-override",
                    "modelBaseUrl": "https://ark.cn-beijing.volces.com/api/v3",
                    "apiKey": model_val,
                    "apiKeyName": "",
                },
                {
                    "model": "doubao-seed-2-0-pro-260215",
                    "modelBaseUrl": "https://example.org/api/v3",
                    "apiKey": "",
                    "apiKeyName": "",
                },
            ],
        )
        self.assertEqual(payload["skills"], raw["agent"]["skills"])
        self.assertEqual(
            payload["mcpServers"],
            [
                {
                    "name": "deepwiki",
                    "url": "https://mcp.deepwiki.com/mcp",
                    "protocol": "streamable_http",
                },
                {
                    "name": "thinking",
                    "url": "https://example.com/mcp",
                    "protocol": "streamable_http",
                    "headers": {
                        "Authorization": f"Bearer {mcp_hdr_val}",
                        "x-extra": "coffee",
                    },
                },
            ],
        )
        self.assertEqual(payload["tools"], custom_tools)
        self.assertEqual(payload["knowledge"], [{"id": "kb-coffee-1"}])
        self.assertTrue(payload["webSearch"])
        # original config dataclass must remain unmutated by model override
        self.assertEqual(
            config.harness.models[0]["model"], "doubao-seed-2-1-turbo-260628"
        )
        state_text = self.state_file.read_text(encoding="utf-8")
        self.assertNotIn(model_val, state_text)
        self.assertNotIn(mcp_hdr_val, state_text)

    def test_update_agent_syncs_payload_and_guards_reused_agent(self) -> None:
        """update-agent 对比 Payload 按需更新自建 Agent，拒绝 agent_loop 变更与外部复用 Agent。"""
        model_val = _rand_val("model")
        config = _fake_config(explicit_model_val=model_val)
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)
        state["resources"]["agent"] = {"id": "ag-owned-1", "version": 1, "owned": True}
        settings = {"model": config.model_id, "agent_id": ""}
        desired = mpa._mpa_agent_configuration(config, settings, state)

        # 1. Payload 一致（忽略服务端补充的 effort 字段）时不触发 UpdateAgent
        server_payload = deepcopy(desired["Payload"])
        server_payload["model"][0]["effort"] = ""
        agentkit_calls: list[tuple[str, dict]] = []

        def fake_call(svc, action, *_a, **_k):
            if svc == "sts" and action == "GetCallerIdentity":
                return {"AccountId": "210001"}
            raise AssertionError((svc, action))

        def fake_agentkit_noop(action, body=None, **_kw):
            agentkit_calls.append((action, deepcopy(body or {})))
            if action == "GetAgent":
                return {
                    "AgentID": "ag-owned-1",
                    "AgentVersion": 1,
                    "AgentLoop": "adk",
                    "Status": "Active",
                    "Payload": server_payload,
                }
            raise AssertionError(action)

        with (
            patch.object(client, "call", side_effect=fake_call),
            patch.object(client, "call_agentkit", side_effect=fake_agentkit_noop),
        ):
            mpa.step_update_agent(client, state, config, settings)
        self.assertEqual([a for a, _ in agentkit_calls], ["GetAgent"])
        self.assertEqual(state["resources"]["agent"]["version"], 1)

        # 2. mcpServers / tools / systemPrompt 变化时调用 UpdateAgent 传完整 Payload 并递增版本
        agentkit_calls.clear()
        old_payload = deepcopy(desired["Payload"])
        old_payload["mcpServers"] = []
        old_payload["systemPrompt"] = "old prompt"

        def fake_agentkit_update(action, body=None, **_kw):
            agentkit_calls.append((action, deepcopy(body or {})))
            if action == "GetAgent":
                return {
                    "AgentID": "ag-owned-1",
                    "AgentVersion": 1,
                    "AgentLoop": "adk",
                    "Status": "Active",
                    "Payload": old_payload,
                }
            if action == "UpdateAgent":
                return {
                    "AgentID": "ag-owned-1",
                    "AgentVersion": 2,
                    "Status": "Active",
                }
            raise AssertionError(action)

        with (
            patch.object(client, "call", side_effect=fake_call),
            patch.object(client, "call_agentkit", side_effect=fake_agentkit_update),
        ):
            mpa.step_update_agent(client, state, config, settings)
        update_req = next(b for a, b in agentkit_calls if a == "UpdateAgent")
        self.assertEqual(update_req["AgentID"], "ag-owned-1")
        self.assertEqual(update_req["AgentVersion"], 1)
        self.assertEqual(update_req["Payload"], desired["Payload"])
        self.assertEqual(state["resources"]["agent"]["version"], 2)

        # 3. agent_loop 不匹配拒绝更新
        with (
            patch.object(client, "call", side_effect=fake_call),
            patch.object(
                client,
                "call_agentkit",
                return_value={
                    "AgentID": "ag-owned-1",
                    "AgentVersion": 2,
                    "AgentLoop": "codex",
                    "Status": "Active",
                    "Payload": old_payload,
                },
            ),
        ):
            with self.assertRaisesRegex(RuntimeError, "agent_loop"):
                mpa.step_update_agent(client, state, config, settings)

        # 4. 外部复用 Agent (owned=False) 拒绝通过 update-agent 修改
        state_reused = self._new_state(client)
        state_reused["resources"]["agent"] = {
            "id": "ag-external-1",
            "version": 3,
            "owned": False,
        }
        with patch.object(client, "call", side_effect=fake_call):
            with self.assertRaisesRegex(RuntimeError, "不会修改外部 Agent"):
                mpa.step_update_agent(
                    client, state_reused, config, {"model": config.model_id}
                )

        # 5. step_create_agent 续跑自建 Agent 时发现 Payload 漂移并处理 409 回读确认
        agentkit_calls.clear()
        get_count = 0

        def fake_agentkit_resume_409(action, body=None, **_kw):
            nonlocal get_count
            agentkit_calls.append((action, deepcopy(body or {})))
            if action == "GetAgent":
                get_count += 1
                return {
                    "AgentID": "ag-owned-1",
                    "AgentVersion": 2 if get_count == 1 else 3,
                    "AgentLoop": "adk",
                    "Status": "Active",
                    "Payload": old_payload if get_count == 1 else desired["Payload"],
                }
            if action == "UpdateAgent":
                raise HarnessInfraError(
                    "UpdateAgent", "Conflict", "version mismatch", status_code=409
                )
            if action == "ListSkillSpaces":
                return {
                    "Items": [{"Id": "ss-1", "Name": body["Filter"]["Name"]}],
                    "TotalCount": 1,
                }
            raise AssertionError(action)

        with (
            patch.object(client, "call", side_effect=fake_call),
            patch.object(client, "call_agentkit", side_effect=fake_agentkit_resume_409),
        ):
            mpa.step_create_agent(
                client, state, config, settings, skip_model_probe=True
            )
        self.assertEqual(state["resources"]["agent"]["version"], 3)
        self.assertEqual(
            [a for a, _ in agentkit_calls],
            ["GetAgent", "UpdateAgent", "GetAgent", "ListSkillSpaces"],
        )

    def test_update_agent_reuses_automatically_signed_key(self) -> None:
        config = _fake_config()
        client = mpa_client.VolcServiceClient(config.control)
        state = self._new_state(client)
        state["resources"]["agent"] = {"id": "ag-owned-1", "version": 1, "owned": True}
        current = {
            "AgentID": "ag-owned-1",
            "Status": "Active",
            "AgentVersion": 1,
            **deepcopy(mpa.agent_configuration(config)),
        }
        state["resources"]["model_key"] = {"id": "9988", "source": "ark", "owned": True}
        ark_val = _rand_val("ark")
        settings = {"model": config.model_id}
        mpa.secrets_store().update(model_api_key=ark_val)

        def fake_agentkit(action, body):
            if action == "UpdateAgent":
                current.update(Payload=deepcopy(body["Payload"]), AgentVersion=2)
            return deepcopy(current)

        with (
            patch.object(client, "call", return_value={"AccountId": "210001"}),
            patch.object(client, "call_agentkit", side_effect=fake_agentkit) as api,
        ):
            mpa.step_update_agent(client, state, config, settings)
            mpa.step_update_agent(client, state, config, settings)

        self.assertEqual(
            [entry.args[0] for entry in api.call_args_list],
            ["GetAgent", "UpdateAgent", "GetAgent"],
        )
        self.assertEqual(current["Payload"]["model"][0]["apiKey"], ark_val)
        self.assertEqual(config.harness.models[0]["apiKey"], "")
        self.assertEqual(state["resources"]["agent"]["version"], 2)
        self.assertNotIn(ark_val, self.state_file.read_text(encoding="utf-8"))

    def test_named_model_key_takes_precedence_and_missing_auto_key_fails(self) -> None:
        config = _fake_config()
        state = {"resources": {"model_key": {"source": "ark", "owned": True}}}
        config.harness.models[0]["apiKeyName"] = "named-model-key"
        settings = {"model": config.model_id}
        desired = mpa._mpa_agent_configuration(config, settings, state)
        self.assertEqual(desired["Payload"]["model"][0]["apiKey"], "")
        self.assertEqual(
            desired["Payload"]["model"][0]["apiKeyName"], "named-model-key"
        )

        config.harness.models[0]["apiKeyName"] = ""
        with self.assertRaisesRegex(RuntimeError, "缺少本轮自动签发的 Ark Key"):
            mpa._mpa_agent_configuration(config, settings, state)


if __name__ == "__main__":
    unittest.main()
