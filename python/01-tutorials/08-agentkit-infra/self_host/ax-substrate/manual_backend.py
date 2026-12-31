"""以用户身份安装 VKE 市场组件，通过签名转发访问私网 Kubernetes API。"""

from __future__ import annotations

import json
import time
from dataclasses import replace

from common.clients import HarnessInfraError, TopClient


class VKEBackend:
    """复用用户凭据；VKE 和市场请求使用各自的服务版本，不使用 MA 安装角色。"""

    def __init__(self, config, cluster_id):
        self.cluster_id = cluster_id
        base = replace(
            config,
            service="vke",
            host=f"vke.{config.region}.volcengineapi.com",
            api_version="2022-05-12",
            project_name="",
            workspace_id="",
        )
        self.vke = TopClient(base)
        self.market = TopClient(replace(base, api_version="2021-03-03"))

    def request(self, method, path, body=None, *, missing_ok=False):
        """转发精确集群的请求；错误不输出响应正文，避免泄露 Secret。"""
        args = {"ClusterId": self.cluster_id, "Method": method, "Path": path}
        if body is not None:
            args["Body"] = json.dumps(body)
        out = self.vke.call("ForwardKubernetesApi", args)
        code = out.get("Code")
        if missing_ok and code == 404:
            return {}
        if not isinstance(code, int) or not 200 <= code < 300:
            raise RuntimeError(
                f"Kubernetes {method} {path} failed: HTTP {code}; inspect events"
            )
        raw = out.get("Body") or "{}"
        return json.loads(raw)

    def install(self, options, state, persist):
        """按固定版本安装；调用前记录意图，重跑回读版本和覆盖值，拒绝接管其他配置。"""
        if (
            options.get("snapshot_storage_type", "RustFS") != "RustFS"
            or options.get("snapshot_tos_config")
            or options.get("artifact_storage")
        ):
            raise RuntimeError(
                "Manual storage must be configured through Substrate Chart values.objectStore"
            )
        self.request("GET", "/apis/certificates.k8s.io/v1beta1")
        releases = options["releases"]
        for name in ("postgres", "rustfs", "substrate", "ax"):
            spec = releases[name]
            namespace = spec["namespace"]
            path = "/api/v1/namespaces/" + namespace
            if not self.request("GET", path, missing_ok=True):
                self.request(
                    "POST",
                    "/api/v1/namespaces",
                    {
                        "apiVersion": "v1",
                        "kind": "Namespace",
                        "metadata": {"name": namespace},
                    },
                )
            args = {
                "From": "market",
                "ClusterId": self.cluster_id,
                "Namespace": namespace,
                "Name": name,
            }
            intent = {
                **args,
                "ChartName": name,
                "ChartVersion": spec["version"],
                "Values": json.dumps(spec.get("values", {}), sort_keys=True),
            }
            recorded = state.setdefault("releases", {}).get(name)
            if recorded and recorded["request"] != intent:
                raise RuntimeError(
                    f"Release {name} configuration changed; retain original state"
                )
            try:
                current = self.market.call("GetRelease", args)
            except HarnessInfraError as exc:
                if "NotFound" not in exc.code:
                    raise
                current = None
            if current is not None:
                if not recorded:
                    raise RuntimeError(
                        f"Release {name} already exists; record and review it before adopting"
                    )
                if (
                    current.get("ChartVersion")
                    and current["ChartVersion"] != spec["version"]
                ):
                    raise RuntimeError(
                        f"Release {name} chart version differs from recorded intent"
                    )
            else:
                state["releases"][name] = {"request": intent, "owned": True}
                persist()
                self.market.call("CreateRelease", intent)
            print(f"Manual release: {name} {spec['version']}", flush=True)

    def wait_ready(self, timeout):
        """验证部署、节点守护进程和初始化 Job；发布状态不代表执行底座就绪。"""
        deadline = time.monotonic() + timeout
        while True:
            pending = []
            for namespace in (
                "postgres-system",
                "storage-system",
                "ate-system",
                "ax-system",
                "agent-identity-system",
            ):
                deployments = self.request(
                    "GET", f"/apis/apps/v1/namespaces/{namespace}/deployments"
                ).get("items", [])
                if not deployments and namespace != "postgres-system":
                    pending.append(namespace + "/missing-deployment")
                for obj in deployments:
                    status = obj.get("status", {})
                    desired = obj["spec"].get("replicas", 1)
                    if (
                        status.get("observedGeneration", 0)
                        < obj["metadata"]["generation"]
                        or status.get("updatedReplicas", 0) != desired
                        or status.get("availableReplicas", 0) < desired
                    ):
                        pending.append(namespace + "/" + obj["metadata"]["name"])
                for obj in self.request(
                    "GET", f"/apis/batch/v1/namespaces/{namespace}/jobs"
                ).get("items", []):
                    if not obj.get("status", {}).get("succeeded"):
                        pending.append(namespace + "/job/" + obj["metadata"]["name"])
                for obj in self.request(
                    "GET", f"/api/v1/namespaces/{namespace}/pods"
                ).get("items", []):
                    if obj["status"]["phase"] != "Succeeded" and not any(
                        c["type"] == "Ready" and c["status"] == "True"
                        for c in obj["status"].get("conditions", [])
                    ):
                        pending.append(namespace + "/pod/" + obj["metadata"]["name"])
            if not pending:
                return
            print("Waiting: " + ", ".join(pending), flush=True)
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    "Manual Substrate not ready; inspect pods, jobs and WorkerPool capacity"
                )
            time.sleep(min(10, max(0, deadline - time.monotonic())))

    def kubectl(self, context, *args, payload=None):
        """适配示例所需的 kubectl 操作；仅支持 Secret、Deployment、Service 和原始查询。"""
        if context != self.cluster_id:
            raise RuntimeError("Forward target must equal configured VKE cluster ID")
        args = list(args)
        namespace = "default"
        if args[:1] == ["-n"]:
            namespace = args[1]
            args = args[2:]
        if args[:2] == ["config", "view"]:
            return json.dumps({"contexts": [{"context": {"cluster": self.cluster_id}}]})
        if args[:2] == ["get", "--raw"]:
            return json.dumps(self.request("GET", args[2]))
        if args[:2] == ["rollout", "status"]:
            name = args[2].split("/", 1)[1]
            timeout = int(args[3].split("=", 1)[1].rstrip("s"))
            deadline = time.monotonic() + timeout
            while True:
                obj = self.request(
                    "GET", self.object_path("deployment", namespace, name)
                )
                status = obj.get("status", {})
                if (
                    status.get("observedGeneration", 0) >= obj["metadata"]["generation"]
                    and status.get("updatedReplicas", 0) == 1
                    and status.get("availableReplicas", 0) == 1
                ):
                    return "Dispatcher ready"
                if time.monotonic() >= deadline:
                    raise RuntimeError(
                        "Dispatcher rollout timed out; inspect pod events"
                    )
                time.sleep(5)
        if args[0] in {"create", "replace"} and payload is not None:
            meta = payload["metadata"]
            path = self.object_path(
                payload["kind"].lower(),
                meta["namespace"],
                meta["name"] if args[0] == "replace" else "",
            )
            return json.dumps(
                self.request("PUT" if args[0] == "replace" else "POST", path, payload)
            )
        if args[0] in {"get", "delete"}:
            path = self.object_path(args[1], namespace, args[2])
            return json.dumps(
                self.request(
                    "GET" if args[0] == "get" else "DELETE",
                    path,
                    missing_ok="--ignore-not-found" in args,
                )
            )
        raise RuntimeError("Unsupported Kubernetes operation")

    @staticmethod
    def object_path(kind, namespace, name):
        """只将明确允许的类型映射为 API 路径。"""
        resources = {
            "deployment": ("/apis/apps/v1", "deployments"),
            "secret": ("/api/v1", "secrets"),
            "service": ("/api/v1", "services"),
        }
        if kind not in resources:
            raise RuntimeError(f"Unsupported Kubernetes kind: {kind}")
        prefix, plural = resources[kind]
        return f"{prefix}/namespaces/{namespace}/{plural}" + (
            "/" + name if name else ""
        )
