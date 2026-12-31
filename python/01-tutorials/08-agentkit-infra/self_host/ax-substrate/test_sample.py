"""Offline checks for MA binding, Substrate deployment and real tool evidence."""

import contextlib
import copy
import io
import json
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import run as sample
from manual_backend import VKEBackend


class SubstrateSampleTests(unittest.TestCase):
    def setUp(self):
        self.config = sample.read_yaml(sample.HERE / "config.yaml.example")
        self.conn = dict(
            zip(
                sample.ENV_NAMES,
                (
                    "e-selfhost-example",
                    "https://ma.example.com/prefix",
                    "private-fixture",
                ),
                strict=True,
            )
        )

    def test_model_url_is_rejected(self):
        for url in (
            "https://ark.cn-beijing.volces.com/api/v3",
            "https://example.com/api/v3",
            "https://user:pass@ma.example.com",
            "https://ma.example.com?key=x",
        ):
            with self.subTest(url=url), self.assertRaises(RuntimeError):
                sample.connection({**self.conn, sample.ENV_NAMES[1]: url})

    def test_apig_path_is_preserved(self):
        result = sample.connection(
            {**self.conn, sample.ENV_NAMES[1]: self.conn[sample.ENV_NAMES[1]] + "/"}
        )
        self.assertEqual(result, self.conn)

    def test_physical_backend_is_vke_ax_without_native_dispatcher(self):
        self.config["substrate"]["vke_cluster_id"] = "cluster-real"
        request = sample.create_request(self.config, "retry-token")
        self.assertEqual(request["Config"]["Type"], "VKE-AX")
        self.assertFalse(request["Config"]["AttachApig"])
        self.assertNotIn("Dispatcher", request["Config"])
        self.assertEqual(request["ClientToken"], "retry-token")

    def test_tos_requires_complete_configuration(self):
        self.config["substrate"].update(
            vke_cluster_id="cluster-real", snapshot_storage_type="TOS"
        )
        with self.assertRaises(RuntimeError):
            sample.create_request(self.config, "token")

    def test_secret_only_appears_in_secret_and_tls_is_verified(self):
        _, secret, deployment = sample.manifest(self.config, self.conn, "revision")
        self.assertEqual(secret["stringData"][sample.ENV_NAMES[2]], "private-fixture")
        secret["metadata"]["resourceVersion"] = "secret-version"
        self.assertNotIn("resourceVersion", deployment["metadata"])
        self.assertNotIn("private-fixture", json.dumps(deployment))
        pod = deployment["spec"]["template"]["spec"]
        envs = {item["name"]: item for item in pod["containers"][0]["env"]}
        for name in (sample.ENV_NAMES[2], "ANTHROPIC_ENVIRONMENT_KEY"):
            self.assertIn("valueFrom", envs[name])
        self.assertEqual(
            envs["ANTHROPIC_BASE_URL"]["value"], self.conn[sample.ENV_NAMES[1]]
        )
        self.assertEqual(envs["SANDBOX_PROVIDER"]["value"], "vke-ax")
        self.assertEqual(
            pod["volumes"][0]["projected"]["sources"][0]["clusterTrustBundle"][
                "signerName"
            ],
            "servicedns.podcert.ate.dev/identity",
        )

    def test_private_file_permissions_and_key_id_binding(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            state = {
                "resources": {
                    "environment": {"id": self.conn[sample.ENV_NAMES[0]]},
                    "endpoint": {"base_url": self.conn[sample.ENV_NAMES[1]]},
                    "api_key": {"id": "key-id"},
                }
            }
            sample.save(root / "resources.json", state)
            sample.save(
                root / "environment-key.json",
                {"id": "key-id", "value": "private-fixture"},
            )
            conn, _ = sample.queue_connection(root)
            self.assertEqual(conn, self.conn)
            self.assertEqual(
                stat.S_IMODE((root / "environment-key.json").stat().st_mode), 0o600
            )
            sample.save(
                root / "environment-key.json", {"id": "other-id", "value": "wrong-key"}
            )
            with self.assertRaises(RuntimeError):
                sample.queue_connection(root)

    def test_model_repetition_is_not_tool_evidence(self):
        with self.assertRaises(RuntimeError):
            sample.verify_round(
                [{"type": "agent.message", "content": [{"text": "marker"}]}], "marker"
            )

    def test_missing_ids_are_not_matching_tool_evidence(self):
        with self.assertRaises(RuntimeError):
            sample.verify_round(
                [
                    {"type": "agent.tool_use"},
                    {
                        "type": "user.tool_result",
                        "is_error": False,
                        "content": "marker",
                    },
                ],
                "marker",
            )

    def test_tool_evidence_requires_matching_id_and_false_error(self):
        events = [
            {"type": "agent.tool_use", "id": "call-1"},
            {
                "type": "user.tool_result",
                "tool_use_id": "call-1",
                "is_error": False,
                "content": [{"text": "marker"}],
            },
        ]
        self.assertEqual(sample.verify_round(events, "marker"), "call-1")
        for change in (
            {"tool_use_id": "other"},
            {"is_error": True},
            {"is_error": None},
            {"content": [{"text": "other"}]},
        ):
            altered = copy.deepcopy(events)
            altered[-1].update(change)
            with self.subTest(change=change), self.assertRaises(RuntimeError):
                sample.verify_round(altered, "marker")

    def test_target_cannot_be_cloud_or_vke_ax(self):
        client = Mock()
        for kind in ("Cloud", "VKE-AX"):
            client.call.return_value = {"Status": "Active", "Config": {"Type": kind}}
            with (
                self.subTest(kind=kind),
                self.assertRaises(RuntimeError),
                patch.object(sample, "DataPlaneClient") as data,
            ):
                sample.validate_target(client, self.conn)
                data.assert_not_called()

    def test_dry_run_never_calls_control_plane_or_kubectl_or_writes(self):
        for command in (
            "create-substrate",
            "deploy",
            "export-ma-env",
            "verify",
            "cleanup-dispatcher",
            "delete-substrate",
        ):
            with (
                self.subTest(command=command),
                patch.object(sys, "argv", ["run.py", command, "--dry-run"]),
                patch.object(sample, "TopClient") as top,
                patch.object(sample, "kube") as kube,
                patch.object(sample, "private_write") as write,
                contextlib.redirect_stdout(io.StringIO()),
            ):
                sample.main()
                top.assert_not_called()
                kube.assert_not_called()
                write.assert_not_called()

    def test_lost_create_response_reuses_persisted_token(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            config = root / "config.yaml"
            config.write_text(
                "substrate: {name: sample, vke_cluster_id: cluster-real}\n"
            )
            ma_config = root / "ma.yaml"
            ma_config.write_text(
                "volcengine: {access_key: test-ak, secret_key: test-sk}\n"
            )
            state_path = root / "state.json"
            client = Mock(scope="same-scope")
            client.call.side_effect = RuntimeError("lost response")
            argv = [
                "run.py",
                "create-substrate",
                "--config",
                str(config),
                "--ma-config",
                str(ma_config),
                "--state",
                str(state_path),
            ]
            with (
                patch.object(sys, "argv", argv),
                patch.object(sample, "TopClient", return_value=client),
            ):
                with self.assertRaises(RuntimeError):
                    sample.main()
                token = sample.read_object(state_path)["create_token"]
                with self.assertRaises(RuntimeError):
                    sample.main()
            self.assertEqual(
                client.call.call_args_list[0].args[1]["ClientToken"], token
            )
            self.assertEqual(
                client.call.call_args_list[1].args[1]["ClientToken"], token
            )
            self.assertNotIn("test-sk", state_path.read_text())

    def test_kubectl_secret_error_does_not_echo_payload(self):
        result = Mock(returncode=1, stderr="rejected private-fixture", stdout="")
        with (
            patch.object(sample.subprocess, "run", return_value=result),
            self.assertRaises(RuntimeError) as error,
        ):
            sample.kube(
                "target", "create", "-f", "-", payload={"secret": "private-fixture"}
            )
        self.assertNotIn("private-fixture", str(error.exception))

    def test_forward_rejects_cluster_change_and_redacts_secret_errors(self):
        backend = VKEBackend.__new__(VKEBackend)
        backend.cluster_id = "target"
        backend.vke = Mock()
        backend.vke.call.return_value = {
            "Code": 403,
            "Body": "rejected private-fixture",
        }
        with self.assertRaises(RuntimeError):
            backend.kubectl("other", "get", "service", "ax-server")
        backend.vke.call.assert_not_called()
        with self.assertRaises(RuntimeError) as error:
            backend.request(
                "POST",
                "/api/v1/namespaces/ax-system/secrets",
                {"key": "private-fixture"},
            )
        self.assertNotIn("private-fixture", str(error.exception))
        self.assertEqual(backend.vke.call.call_args.args[1]["ClusterId"], "target")

    def test_forward_missing_object_and_private_create(self):
        backend = VKEBackend.__new__(VKEBackend)
        backend.cluster_id = "target"
        backend.vke = Mock()
        backend.vke.call.return_value = {"Code": 404, "Body": "{}"}
        self.assertEqual(
            json.loads(
                backend.kubectl(
                    "target",
                    "-n",
                    "ax-system",
                    "get",
                    "secret",
                    "owned",
                    "--ignore-not-found",
                )
            ),
            {},
        )
        backend.vke.call.return_value = {"Code": 201, "Body": "{}"}
        _, secret, _ = sample.manifest(self.config, self.conn, "revision")
        backend.kubectl("target", "create", "-f", "-", payload=secret)
        args = backend.vke.call.call_args.args[1]
        self.assertEqual(args["Method"], "POST")
        self.assertEqual(args["Path"], "/api/v1/namespaces/ax-system/secrets")
        self.assertNotIn("last-applied-configuration", args["Body"])

    def test_manual_install_never_adopts_existing_release(self):
        backend = VKEBackend.__new__(VKEBackend)
        backend.cluster_id = "target"
        backend.market = Mock()
        backend.request = Mock(return_value={"metadata": {"name": "exists"}})
        with self.assertRaisesRegex(RuntimeError, "already exists"):
            backend.install(self.config["substrate"], {}, Mock())
        self.assertEqual(
            [c.args[0] for c in backend.market.call.call_args_list], ["GetRelease"]
        )

    def test_dispatcher_has_ax_network_policy_label(self):
        _, _, deployment = sample.manifest(self.config, self.conn, "revision")
        self.assertEqual(
            deployment["spec"]["template"]["metadata"]["labels"][
                "app.kubernetes.io/name"
            ],
            "ax-client",
        )


if __name__ == "__main__":
    unittest.main()
