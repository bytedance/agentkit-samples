"""以用户身份安装 Substrate/AX，将 Dispatcher 接入 MA SelfHosted 工具队列。"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import yaml

HERE = Path(__file__).resolve().parent
INFRA = HERE.parents[1]
sys.path.insert(0, str(INFRA / "agent_infra"))
from common.clients import DataPlaneClient, HarnessInfraError, TopClient  # noqa: E402
from common.config import _control_config  # noqa: E402
from common.stream import run_queue_sse  # noqa: E402

ENV_NAMES = (
    "AGENTKIT_ENVIRONMENT_ID",
    "AGENTKIT_ENVIRONMENT_BASE_URL",
    "AGENTKIT_ENVIRONMENT_KEY",
)
NAMESPACE = "ax-system"
FORWARD_BACKEND = None


def read_object(path):
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise TypeError(f"Expected JSON object: {path}")
    return value


def read_yaml(path):
    value = yaml.safe_load(path.read_text())
    if not isinstance(value, dict):
        raise TypeError(f"Expected YAML mapping: {path}")
    return value


def private_write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as f:
        temporary = Path(f.name)
        try:
            os.chmod(temporary, 0o600)
            f.write(value)
            f.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def save(path, state):
    private_write(path, json.dumps(state, ensure_ascii=False, indent=2) + "\n")


def required(value, name):
    if not isinstance(value, str) or not value.strip() or "<" in value:
        raise RuntimeError(f"Set {name} to a real value")
    return value.strip()


def connection(values):
    env_id, base, key = (required(values.get(n), n) for n in ENV_NAMES)
    if not re.fullmatch(r"e-[a-z0-9][a-z0-9-]*[a-z0-9]", env_id):
        raise RuntimeError("AGENTKIT_ENVIRONMENT_ID must be an AKX Environment ID")
    parsed = urlsplit(base)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path.rstrip("/").endswith("/api/v3")
        or parsed.hostname.startswith("ark.")
    ):
        raise RuntimeError("Use the MA APIG Endpoint URL, not the Ark model URL")
    return dict(zip(ENV_NAMES, (env_id, base.rstrip("/"), key), strict=True))


def queue_connection(queue_dir):
    state = read_object(queue_dir / "resources.json")
    resources = state.get("resources", {})
    key = read_object(queue_dir / "environment-key.json")
    if not key.get("id") or key["id"] != resources.get("api_key", {}).get("id"):
        raise RuntimeError("Environment Key ID does not match this Queue run")
    return connection(
        dict(
            zip(
                ENV_NAMES,
                (
                    resources.get("environment", {}).get("id"),
                    resources.get("endpoint", {}).get("base_url"),
                    key.get("value"),
                ),
                strict=True,
            )
        )
    ), state


def create_request(config, token, dry_run=False):
    options = config.get("substrate", {})
    cluster = options.get("vke_cluster_id", "")
    cluster = cluster or ("<VKE_CLUSTER_ID>" if dry_run else "")
    if not dry_run:
        required(cluster, "substrate.vke_cluster_id")
    storage = options.get("snapshot_storage_type", "RustFS")
    if storage not in {"RustFS", "TOS"}:
        raise RuntimeError("snapshot_storage_type must be RustFS or TOS")
    body = {
        "Name": required(options.get("name"), "substrate.name"),
        "Config": {
            "Type": "VKE-AX",
            "VkeClusterId": cluster,
            "SnapshotStorageType": storage,
            "AttachApig": False,
        },
        "ClientToken": token,
    }
    if storage == "TOS":
        tos = options.get("snapshot_tos_config", {})
        for name in ("Bucket", "Region", "Endpoint", "RoleName"):
            required(tos.get(name), f"substrate.snapshot_tos_config.{name}")
        body["Config"]["SnapshotTosConfig"] = tos
    elif options.get("snapshot_tos_config"):
        raise RuntimeError("snapshot_tos_config is only valid with TOS")
    if options.get("artifact_storage"):
        body["Config"]["ArtifactStorage"] = options["artifact_storage"]
    # Do not enable the native Dispatcher: it would poll the VKE-AX env,
    # whereas this sample intentionally binds a separate MA SelfHosted env.
    return body


def wait_environment(client, env_id, timeout):
    deadline = time.monotonic() + timeout
    while True:
        result = client.call("GetEnvironment", {"EnvironmentId": env_id})
        cfg = result.get("Config") or {}
        print(
            json.dumps(
                {
                    "EnvironmentId": env_id,
                    "Status": result.get("Status"),
                    "AxProgress": cfg.get("AxProgress"),
                    "RiderFlowId": cfg.get("RiderFlowId"),
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        if result.get("Status") == "Active":
            return result
        if result.get("Status") in {"Failed", "Archived", "Deleting"}:
            raise RuntimeError(
                "Substrate did not become Active; inspect its Rider Flow"
            )
        if time.monotonic() >= deadline:
            raise RuntimeError(
                "Substrate wait timed out; keep state and rerun create-substrate"
            )
        time.sleep(min(15, max(0, deadline - time.monotonic())))


def manifest(config, conn, revision):
    options = config.get("dispatcher", {})
    name = "dispatcher-" + conn[ENV_NAMES[0]]
    if len(name) > 63:
        raise RuntimeError("Dispatcher name exceeds Kubernetes limit")
    labels = {
        "app.kubernetes.io/name": "ax-client",
        "app.kubernetes.io/component": "ax-dispatcher",
        "app.kubernetes.io/instance": name,
    }
    meta = {"name": name, "namespace": NAMESPACE, "labels": labels}
    secret_ref = {"secretKeyRef": {"name": name, "key": ENV_NAMES[2]}}
    env = [
        {"name": ENV_NAMES[0], "value": conn[ENV_NAMES[0]]},
        {"name": ENV_NAMES[1], "value": conn[ENV_NAMES[1]]},
        {"name": ENV_NAMES[2], "valueFrom": secret_ref},
        # AKX master ax_dispatcher.go uses these ANTHROPIC aliases.
        {"name": "ANTHROPIC_ENVIRONMENT_ID", "value": conn[ENV_NAMES[0]]},
        {"name": "ANTHROPIC_BASE_URL", "value": conn[ENV_NAMES[1]]},
        {"name": "ANTHROPIC_ENVIRONMENT_KEY", "valueFrom": secret_ref},
    ]
    fixed = {
        "SANDBOX_PROVIDER": "vke-ax",
        "MANAGED_AGENT_API_MODE": "oma",
        "MANAGED_AGENT_AUTH_HEADER": "x-api-key",
        "AX_ATESPACE": options.get("atespace", "default"),
        "AX_WORKSPACE": options.get("workspace", "harness-infra"),
        "AX_SERVER": options.get("ax_server"),
        "AX_GUEST_PROXY": options.get("ax_guest_proxy"),
        "AX_GUEST_CA_FILE": "/var/run/ate-trust/ca.crt",
        "AX_AUTH_VALUE": "",
        "AX_IMAGE": required(options.get("worker_image"), "dispatcher.worker_image"),
    }
    env.extend({"name": k, "value": v} for k, v in fixed.items())
    secret = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": copy.deepcopy(meta),
        "type": "Opaque",
        "stringData": {ENV_NAMES[2]: conn[ENV_NAMES[2]]},
    }
    deployment = {
        "apiVersion": "apps/v1",
        "kind": "Deployment",
        "metadata": meta,
        "spec": {
            "replicas": 1,
            "strategy": {"type": "Recreate"},
            "selector": {"matchLabels": labels},
            "template": {
                "metadata": {
                    "labels": labels,
                    "annotations": {
                        "agentkit.volcengine.com/dispatcher-revision": revision,
                    },
                },
                "spec": {
                    "automountServiceAccountToken": False,
                    "containers": [
                        {
                            "name": "dispatcher",
                            "image": required(options.get("image"), "dispatcher.image"),
                            "env": env,
                            "volumeMounts": [
                                {
                                    "name": "ate-trust",
                                    "mountPath": "/var/run/ate-trust",
                                    "readOnly": True,
                                }
                            ],
                        }
                    ],
                    "volumes": [
                        {
                            "name": "ate-trust",
                            "projected": {
                                "sources": [
                                    {
                                        "clusterTrustBundle": {
                                            "signerName": "servicedns.podcert.ate.dev/identity",
                                            "labelSelector": {
                                                "matchLabels": {
                                                    "podcert.ate.dev/canarying": "live"
                                                }
                                            },
                                            "path": "ca.crt",
                                        },
                                    }
                                ]
                            },
                        }
                    ],
                },
            },
        },
    }
    return name, secret, deployment


def kube(context, *args, payload=None):
    if FORWARD_BACKEND is not None:
        return FORWARD_BACKEND.kubectl(context, *args, payload=payload)
    command = ["kubectl", "--context", context, *args]
    result = subprocess.run(
        command,
        input=json.dumps(payload) if payload is not None else None,
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        # Do not echo kubectl stderr: rejected Secret bodies can contain the Key.
        raise RuntimeError(
            f"kubectl {' '.join(args[:2])} failed (exit {result.returncode}); inspect cluster events"
        )
    return result.stdout


def validate_target(client, conn):
    result = client.call("GetEnvironment", {"EnvironmentId": conn[ENV_NAMES[0]]})
    if (
        result.get("Status") != "Active"
        or (result.get("Config") or {}).get("Type") != "SelfHosted"
    ):
        raise RuntimeError("MA target must be an Active SelfHosted Environment")
    sessions = (
        DataPlaneClient(conn[ENV_NAMES[1]], conn[ENV_NAMES[2]])
        .call(
            "GET",
            "/v1/sessions",
            params={"environment_id": conn[ENV_NAMES[0]], "limit": 1},
        )
        .get("data")
    )
    if not isinstance(sessions, list) or any(
        s.get("environment_id") != conn[ENV_NAMES[0]] for s in sessions
    ):
        raise RuntimeError("Environment Key / Endpoint validation failed")


def verify_round(events, marker):
    calls = {
        e["id"]
        for e in events
        if e.get("type") == "agent.tool_use"
        and isinstance(e.get("id"), str)
        and e["id"]
    }
    for event in events:
        if (
            event.get("type") == "user.tool_result"
            and event.get("tool_use_id") in calls
            and event.get("is_error") is False
            and marker in json.dumps(event.get("content"), ensure_ascii=False)
        ):
            return event["tool_use_id"]
    raise RuntimeError(
        "No matching successful user.tool_result with the real execution marker"
    )


def main():
    global FORWARD_BACKEND
    FORWARD_BACKEND = None
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=(
            "create-substrate",
            "status-substrate",
            "export-ma-env",
            "deploy",
            "verify",
            "cleanup-dispatcher",
            "delete-substrate",
        ),
    )
    parser.add_argument("--config", type=Path, default=HERE / "config.yaml")
    parser.add_argument(
        "--ma-config", type=Path, default=INFRA / "agent_infra/config.yaml"
    )
    parser.add_argument(
        "--queue-state-dir",
        type=Path,
        default=INFRA / "agent_infra/.local/queue-selfhost",
    )
    parser.add_argument("--state", type=Path, default=HERE / ".local/substrate.json")
    parser.add_argument("--timeout", type=int, default=2400)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    if args.command == "export-ma-env":
        if args.dry_run:
            print(
                "Write .local/ma.env (0600) from Queue resources.json and environment-key.json; no Key printed"
            )
            return
        conn, _ = queue_connection(args.queue_state_dir)
        target = HERE / ".local/ma.env"
        private_write(
            target,
            "\n".join(f"export {k}={shlex.quote(v)}" for k, v in conn.items()) + "\n",
        )
        print(f"Connection saved privately: source {target}")
        return
    config = read_yaml(
        args.config if args.config.exists() else HERE / "config.yaml.example"
    )
    if args.dry_run:
        if args.command == "create-substrate":
            if config.get("substrate", {}).get("mode", "managed") == "manual":
                print(yaml.safe_dump(config["substrate"], sort_keys=False))
            else:
                print(
                    json.dumps(
                        create_request(config, "<persisted-on-execution>", True),
                        indent=2,
                    )
                )
        elif args.command == "deploy":
            conn = dict(
                zip(
                    ENV_NAMES,
                    ("e-dry-run", "https://ma-apig.example.com", "<redacted>"),
                    strict=True,
                )
            )
            _, secret, deployment = manifest(config, conn, "<new-revision>")
            print(yaml.safe_dump_all([secret, deployment], sort_keys=False))
        else:
            print(f"Plan: {args.command}; no API calls, kubectl calls or state writes")
        return
    client = TopClient(
        _control_config(read_yaml(args.ma_config), require_credentials=True)
    )
    state = read_object(args.state) if args.state.exists() else {}
    if state and state.get("control_scope") != client.scope:
        raise RuntimeError(
            "State belongs to a different control plane/account project configuration"
        )
    mode = config.get("substrate", {}).get("mode", "managed")
    if mode not in {"manual", "managed"}:
        raise RuntimeError("substrate.mode must be manual or managed")
    backend = None
    if mode == "manual":
        from manual_backend import VKEBackend

        cluster_id = required(
            config["substrate"].get("vke_cluster_id"), "substrate.vke_cluster_id"
        )
        if state and (
            state.get("mode") != "manual" or state.get("cluster_id") != cluster_id
        ):
            raise RuntimeError(
                "Manual cluster differs from recorded state; use a new --state"
            )
        backend = VKEBackend(client.config, cluster_id)
        if config.get("dispatcher", {}).get("transport", "forward") == "forward":
            FORWARD_BACKEND = backend
        if args.command == "delete-substrate":
            raise RuntimeError(
                "Manual charts are retained; uninstall only reviewed releases explicitly"
            )
        if args.command in {"create-substrate", "status-substrate"}:
            state.update(
                control_scope=client.scope, mode="manual", cluster_id=cluster_id
            )
            save(args.state, state)
            if args.command == "create-substrate":
                backend.install(
                    config["substrate"], state, lambda: save(args.state, state)
                )
            backend.wait_ready(args.timeout)
            print("Manual Substrate/AX ready; no VKE-AX Environment created")
            return
    if args.command == "create-substrate":
        if state.get("deleted"):
            raise RuntimeError("This Substrate was deleted; use a new --state")
        token = state.get("create_token") or uuid.uuid4().hex
        body = create_request(config, token)
        if state.get("create_request") and state["create_request"] != body:
            raise RuntimeError(
                "Substrate config changed; keep the old state and use a new --state"
            )
        state.update(
            control_scope=client.scope, create_token=token, create_request=body
        )
        save(args.state, state)  # Persist intent before calling CreateEnvironment.
        if not state.get("substrate_environment_id"):
            result = client.call("CreateEnvironment", body)
            state["substrate_environment_id"] = required(
                result.get("EnvironmentId"), "Result.EnvironmentId"
            )
            save(args.state, state)
        wait_environment(client, state["substrate_environment_id"], args.timeout)
        return
    if args.command in {"status-substrate", "delete-substrate"}:
        env_id = required(
            state.get("substrate_environment_id"), "create-substrate state"
        )
        if args.command == "status-substrate":
            wait_environment(client, env_id, args.timeout)
        else:
            if state.get("dispatcher"):
                raise RuntimeError("Run cleanup-dispatcher before delete-substrate")
            state.setdefault("delete_token", uuid.uuid4().hex)
            save(args.state, state)
            try:
                client.call(
                    "DeleteEnvironment",
                    {"EnvironmentId": env_id, "ClientToken": state["delete_token"]},
                )
            except HarnessInfraError as exc:
                if exc.code != "InvalidEnvironment.NotFound":
                    raise
            deadline = time.monotonic() + args.timeout
            while True:
                try:
                    client.call("GetEnvironment", {"EnvironmentId": env_id})
                except HarnessInfraError as exc:
                    if exc.code != "InvalidEnvironment.NotFound":
                        raise
                    state["deleted"] = True
                    save(args.state, state)
                    print(
                        "Substrate Environment deleted; VKE cluster and installed charts retained"
                    )
                    return
                if time.monotonic() >= deadline:
                    raise RuntimeError("Deletion timed out; keep state and retry")
                time.sleep(5)
        return
    options = config.get("dispatcher", {})
    context = (
        backend.cluster_id
        if FORWARD_BACKEND is not None
        else required(options.get("context"), "dispatcher.context")
    )
    if args.command == "cleanup-dispatcher":
        record = state.get("dispatcher")
        if not record:
            print("No recorded Dispatcher")
            return
        if record["context"] != context:
            raise RuntimeError("Dispatcher context changed")
        name = record["name"]
        for kind in ("deployment", "secret"):
            existing = json.loads(
                kube(
                    context,
                    "-n",
                    NAMESPACE,
                    "get",
                    kind,
                    name,
                    "--ignore-not-found",
                    "-o",
                    "json",
                )
                or "{}"
            )
            if (
                existing
                and existing.get("metadata", {})
                .get("labels", {})
                .get("app.kubernetes.io/instance")
                != name
            ):
                raise RuntimeError(
                    "Refusing to delete an object with different ownership labels"
                )
        kube(
            context,
            "-n",
            NAMESPACE,
            "delete",
            "deployment",
            name,
            "--ignore-not-found",
            "--wait=true",
        )
        kube(context, "-n", NAMESPACE, "delete", "secret", name, "--ignore-not-found")
        state.pop("dispatcher")
        save(args.state, state)
        print("Dispatcher and its Secret deleted; MA resources retained")
        return
    conn = connection(os.environ)
    validate_target(client, conn)
    if backend is not None:
        backend.wait_ready(args.timeout)
        substrate = {
            "Status": "Active",
            "Config": {"Type": "VKE-AX", "VkeClusterId": backend.cluster_id},
        }
    else:
        substrate = client.call(
            "GetEnvironment",
            {
                "EnvironmentId": required(
                    state.get("substrate_environment_id"), "create-substrate state"
                )
            },
        )
    if (
        substrate.get("Status") != "Active"
        or (substrate.get("Config") or {}).get("Type") != "VKE-AX"
    ):
        raise RuntimeError("Substrate must be an Active VKE-AX Environment")
    if args.command == "deploy":
        view = json.loads(kube(context, "config", "view", "--minify", "-o", "json"))
        contexts = view.get("contexts") or []
        cluster_id = (substrate.get("Config") or {}).get("VkeClusterId")
        if (
            len(contexts) != 1
            or contexts[0].get("context", {}).get("cluster") != cluster_id
        ):
            raise RuntimeError(
                "kubectl context cluster name must equal the Substrate VkeClusterId; import its VKE kubeconfig"
            )
        # These checks also ensure this context has AX and certificate capabilities.
        kube(context, "get", "--raw", "/apis/certificates.k8s.io/v1beta1")
        kube(context, "-n", NAMESPACE, "get", "service", "ax-server")
        kube(context, "-n", "ate-system", "get", "service", "atenet-guest-proxy")
        name, secret, deployment = manifest(config, conn, uuid.uuid4().hex)
        record = {
            "name": name,
            "context": context,
            "environment_id": conn[ENV_NAMES[0]],
        }
        if state.get("dispatcher") and state["dispatcher"] != record:
            raise RuntimeError(
                "Dispatcher target changed; clean up the recorded target first"
            )
        # Persist before applying so partial deployment can be cleaned up or retried.
        state["dispatcher"] = record
        save(args.state, state)
        # create/replace avoids storing plaintext Key in last-applied annotations.
        for obj in (secret, deployment):
            existing = json.loads(
                kube(
                    context,
                    "-n",
                    NAMESPACE,
                    "get",
                    obj["kind"].lower(),
                    name,
                    "--ignore-not-found",
                    "-o",
                    "json",
                )
                or "{}"
            )
            if existing:
                if any(
                    existing.get("metadata", {}).get("labels", {}).get(k) != v
                    for k, v in obj["metadata"]["labels"].items()
                ):
                    raise RuntimeError(
                        "Existing object labels do not match this sample"
                    )
                obj["metadata"]["resourceVersion"] = existing["metadata"][
                    "resourceVersion"
                ]
            kube(context, "replace" if existing else "create", "-f", "-", payload=obj)
        kube(
            context,
            "-n",
            NAMESPACE,
            "rollout",
            "status",
            "deployment/" + name,
            f"--timeout={args.timeout}s",
        )
        print("Dispatcher rollout ready; run verify to check real tool execution")
    elif args.command == "verify":
        queue_conn, queue_state = queue_connection(args.queue_state_dir)
        if queue_conn != conn:
            raise RuntimeError("Exported MA connection does not match this Queue run")
        session = required(
            queue_state.get("resources", {}).get("session", {}).get("id"),
            "Queue create-session",
        )
        marker = "SUBSTRATE_OK_" + uuid.uuid4().hex
        path = "/workspace/" + marker + ".txt"
        prompts = (
            f"用 bash 执行 mkdir -p /workspace && printf '%s' '{marker}' > {path} && cat {path}。只回复真实命令输出。",
            f"用 bash 执行 cat {path}，不要重写文件。只回复真实命令输出。",
        )
        for index, prompt in enumerate(prompts, 1):
            events = []
            run_queue_sse(
                conn[ENV_NAMES[1]],
                conn[ENV_NAMES[2]],
                session,
                prompt,
                on_event=events.append,
            )
            use_id = verify_round(events, marker)
            print(f"Round {index} PASS: matching tool_use_id={use_id}, marker={marker}")
        print("PASS: real Substrate tool execution and same-session file reuse")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, ValueError, TypeError, yaml.YAMLError) as exc:
        message = str(exc)
        for name in (ENV_NAMES[2], "HARNESS_INFRA_SECRET_KEY", "VOLCENGINE_SECRET_KEY"):
            secret = os.getenv(name)
            if secret:
                message = message.replace(secret, "<redacted>")
        print(f"ERROR: {message}", file=sys.stderr)
        sys.exit(1)
