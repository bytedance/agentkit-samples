"""S03 ``--mode destroy``: receipt-scoped Terraform destroy through ``engine.provision.destroy``.

Only addresses with an S03 creation receipt are targeted: the create (or replace)
rows of an applied ``customer-attempt-<plan_sha256>.json``, the matching applied
``<phase>-review.json``, or an applied create in the scope-authorization ledger.
Referenced resources and State addresses without creation identity evidence
are never planned. The owned model root is opt-in. Default: plan and summarize
only; ``--yes`` (or a scope authorization with delete) executes the saved plan
once. Readback uses read-only calls the repository already makes; an address
without one is ``not-readable`` with its reason.
"""

import json
import os
from pathlib import Path
import stat
import sys
import time
import run_evidence

ROOT = Path(__file__).resolve().parents[1]
SCENARIO = "s03"
INBOUND_AUTH_REF_FILE = "cleanup-inbound-auth-references.json"
# Creation receipts for the phases of the main root (delivery.PHASES).
PHASES = ("bootstrap", "backend", "mcp", "agent")
# Separate roots under the run directory; other runs or scenarios may reuse them.
SHARED_ROOTS = ("build-dependencies", "model-dependencies")
MODEL_ROOT = "model-dependencies"
CONSUMER_IDS = {
    "consumer_id": "volcenginecc_agentkit_gateway_consumer.s03",
    "api_key_id": "volcenginecc_agentkit_gateway_consumer_api_key.s03",
    "config_id": "volcenginecc_agentkit_model_gateway_consumer_config.s03",
}
CREATE_ACTIONS = (["create"], ["delete", "create"], ["create", "delete"])
OK = (
    "destroyed",
    "destroyed-unverified",
    "no-changes",
    "awaiting-destroy-confirmation",
)
RESIDUALS = (
    {
        "item": "CustomPrivate MCP Service 派生 Function",
        "note": "由平台随 Service 管理；Service 查无不证明派生 Function 已回收，需按部署回执 function_id 独立核验，不由 CLI 直接删除",
    },
    {
        "item": "CR 镜像标签 s03-<源码指纹>",
        "note": "publish_image 推送，Terraform 不逐个删除；引用仓库下的标签需手工核对",
    },
    {
        "item": "持续交付流水线运行记录与 TOS 构建上下文对象",
        "note": "云构建产生，在共享构建依赖里按运行名核对",
    },
    {
        "item": "平台自动创建的网卡、安全组等网络资源",
        "note": "是否随 Runtime 删除未验证，删除后在控制台核对",
    },
    {
        "item": "运行目录里的 State、计划、输入、回执和日志",
        "note": "私有文件，确认云端清理完成后再删除",
    },
)
NOTES = (
    "只删除带创建回执的 created 地址；引用的 CR 实例、命名空间、Runtime 角色和模型网关只读保留。",
    "build-dependencies 始终保留；--include-dependencies 仅处理本轮创建且有原始 ID 证据的模型根。",
    "State 里没有创建回执的地址（例如失败 Apply 的部分创建）不进入删除计划；核对归属后人工处理。",
    "terraform/ 下的 dedicated、exclusive-reference、subject-isolation、user-policy 是专项验证根，不在本入口范围。",
)
NO_PROBE = "样例没有该资源类型的只读读取"
GET_ONLY = "{} 只能证明存在；读取失败时无法区分已删除与读取异常"


def _read(path):
    try:
        if path.is_file() and not path.is_symlink():
            value = json.loads(path.read_text())
            return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        pass
    return None


def _creates(changes):
    return {
        c["address"]
        for c in changes or []
        if isinstance(c, dict)
        and isinstance(c.get("address"), str)
        and c.get("actions") in CREATE_ACTIONS
    }


def created_by_phase(directory):
    """Addresses this run created, per main-root phase, from creation receipts only."""
    directory = Path(directory)
    created = {phase: set() for phase in PHASES}
    for path in sorted(directory.glob("customer-attempt-*.json")):
        record = _read(path)
        if (
            record
            and record.get("status") == "applied"
            and record.get("phase") in PHASES
        ):
            created[record["phase"]] |= _creates(record.get("changes"))
    for phase in PHASES:
        review = _read(directory / f"{phase}-review.json")
        if not review or review.get("status") != "applied":
            continue
        attempt = _read(
            directory / f"customer-attempt-{review.get('plan_sha256')}.json"
        )
        # Older receipts carry no per-address actions; their review lists only
        # creates unless it counted an update (recovery), which is not a receipt.
        if (
            attempt
            and attempt.get("status") == "applied"
            and attempt.get("phase") == phase
            and "changes" not in attempt
            and review.get("update", 0) == 0
        ):
            created[phase] |= {
                a for a in review.get("changes") or [] if isinstance(a, str)
            }
    for path in sorted(
        (directory / "scope-attempts").glob(f"{SCENARIO}-attempt-*.json")
    ):
        record = _read(path)
        if (
            record
            and record.get("status") == "applied"
            and record.get("phase") in PHASES
        ):
            created[record["phase"]] |= _creates(record.get("changes"))
    return created


def referenced_labels(cfg):
    """Read-only references of this run; listed and read back, never targeted."""
    labels = ["reference.model-route"]
    if not cfg.get("runtime_role_create"):
        labels.append("reference.runtime-role")
    if cfg.get("existing_registry", True):
        labels.append("reference.cr-registry")
    if cfg.get("existing_namespace", True):
        labels.append("reference.cr-namespace")
    return sorted(labels)


def references(cfg):
    route = cfg.get("route") or {}
    values = {
        "runtime_role": None
        if cfg.get("runtime_role_create")
        else cfg.get("role_name"),
        "cr_registry": cfg.get("registry")
        if cfg.get("existing_registry", True)
        else None,
        "cr_namespace": cfg.get("namespace")
        if cfg.get("existing_namespace", True)
        else None,
        "model_gateway": route.get("gateway_id"),
        "model_provider": route.get("provider_id"),
    }
    values.update(
        {k: v for k, v in (cfg.get("cloud_build") or {}).items() if isinstance(v, str)}
    )
    return sorted(f"{k}={v}" for k, v in values.items() if v)


class StageTerraform:
    """Targeted saved destroy plan on the shared S03 main root and State."""

    def __init__(
        self, tf, name, account_check, identities, *, clock=time.time, before_plan=None
    ):
        self.tf, self.name, self.account_check = tf, name, account_check
        self.identities, self.before_plan = identities, before_plan
        self._clock = clock
        self.deleted_at = None

    def plan_destroy(self, targets):
        from engine.errors import require
        from engine.provision.destroy import inspect_destroy_plan

        if self.before_plan is not None:
            self.before_plan()
        plan = self.tf.run / f"destroy-{self.name}.tfplan"
        require(not plan.is_symlink(), "PLAN_FILE_SYMLINK")
        plan.unlink(missing_ok=True)
        self.account_check()
        self.tf.call(
            [
                "plan",
                "-destroy",
                "-input=false",
                "-no-color",
                "-lock-timeout=30s",
                f"-state={self.tf.state}",
                f"-var-file={self.tf.variables}",
                f"-out={plan}",
                *[f"-target={address}" for address in targets],
            ]
        )
        self.tf._scan_delivery_artifact(plan)
        parsed = json.loads(self.tf.call(["show", "-json", str(plan)]).stdout)
        deleting = set(
            inspect_destroy_plan(parsed, created=targets, targeted=True)["delete"]
        )
        for row in parsed.get("resource_changes") or []:
            if row["address"] in deleting:
                before = row["change"].get("before")
                original = self.identities.get(row["address"])
                require(
                    run_evidence.valid_id(original)
                    and isinstance(before, dict)
                    and before.get("id") == original,
                    run_evidence.OWNERSHIP_ERROR,
                )
        return plan, parsed

    def apply(self, plan_path):
        self.account_check()
        self.tf._scan_delivery_artifact(plan_path)
        self.tf.call(
            [
                "apply",
                "-input=false",
                "-no-color",
                "-lock-timeout=30s",
                f"-state={self.tf.state}",
                str(plan_path),
            ]
        )
        self.deleted_at = self._clock()


def _na(reason):
    return {"state": "not-readable", "reason": reason}


def _runtime_names(cloud):
    """Complete ListRuntimes inventory (as S01/S04 ownership checks read it)."""
    names, seen, body = set(), set(), {"MaxResults": 100}
    for _ in range(100):
        obj, _, _ = cloud.agent("ListRuntimes", body)
        rows = obj.get("AgentKitRuntimes") if isinstance(obj, dict) else None
        if not isinstance(rows, list):
            raise ValueError("runtime inventory")
        names.update(row.get("Name") for row in rows if isinstance(row, dict))
        token = obj.get("NextToken")
        if not token:
            return names
        if token in seen:
            raise ValueError("runtime pagination")
        seen.add(token)
        body["NextToken"] = token
    raise ValueError("runtime pagination")


def _runtime_absent_by_id(cloud, runtime_id):
    from engine.verify.cleanup_readback import deletion_read

    return deletion_read(
        cloud.api,
        "GetRuntime",
        "2025-10-30",
        "agentkit",
        {"RuntimeId": runtime_id},
        {"InvalidAgentKitRuntime.NotFound"},
        lambda body: body.get("RuntimeId") == runtime_id,
    )


def _cr(cloud, kind, name, registry=None, namespace=None):
    """CR list with an exact name filter (as the S04 collision checks read it)."""
    import volcenginesdkcr as cr
    from engine.provision.cloud import TIMEOUT, cloud_call

    if kind == "registry":
        out = cloud_call(
            "S03_DESTROY_CR_REGISTRY",
            cloud.cr.list_registries,
            cr.ListRegistriesRequest(
                page_number=1,
                page_size=100,
                filter=cr.FilterForListRegistriesInput(names=[name]),
            ),
            **TIMEOUT,
        )
    elif kind == "namespace":
        out = cloud_call(
            "S03_DESTROY_CR_NAMESPACE",
            cloud.cr.list_namespaces,
            cr.ListNamespacesRequest(
                registry=registry,
                page_number=1,
                page_size=100,
                filter=cr.FilterForListNamespacesInput(names=[name]),
            ),
            **TIMEOUT,
        )
    else:
        out = cloud_call(
            "S03_DESTROY_CR_REPOSITORY",
            cloud.cr.list_repositories,
            cr.ListRepositoriesRequest(
                registry=registry,
                page_number=1,
                page_size=100,
                filter=cr.FilterForListRepositoriesInput(
                    names=[name], namespaces=[namespace]
                ),
            ),
            **TIMEOUT,
        )
    items = out.items or []
    total = getattr(out, "total_count", None)
    if type(total) is int and total > len(items):
        return _na(f"CR {kind} 列表不完整，不能确认是否已删除")
    return "present" if any(item.name == name for item in items) else "absent"


def _role(cloud, name):
    import volcenginesdkiam as iam
    from engine.provision.cloud import TIMEOUT, cloud_call

    role = cloud_call(
        "S03_DESTROY_ROLE",
        iam.IAMApi(cloud.api).get_role,
        iam.GetRoleRequest(role_name=name),
        **TIMEOUT,
    ).role
    return (
        "present" if role.role_name == name else _na("GetRole 返回的角色名与预期不符")
    )


def _get(
    cloud,
    action,
    body,
    wrapper,
    key,
    expected,
    *,
    return_evidence=False,
    deleted_at=None,
    wait_key_cache_ttl=False,
    clock=time.time,
    sleep=time.sleep,
):
    if not expected:
        return _na(
            f"Terraform 输出和 provisioning.json 都没有该资源 ID，无法调用 {action}"
        )
    absent_codes = {
        "GetMCPToolset": "InvalidResource.NotFound",
        "GetMCPService": "InvalidResource.NotFound",
        "GetGatewayConsumer": "ResourceNotFound.GatewayConsumer",
        "GetGatewayConsumerApiKey": "ResourceNotFound.GatewayConsumerApiKey",
        "GetModelGatewayConsumerConfig": "ResourceNotFound.Consumer",
    }
    elapsed = None
    if action == "GetGatewayConsumerApiKey" and deleted_at is not None:
        from engine.verify.cleanup_readback import wait_for_key_cache_window

        elapsed = wait_for_key_cache_window(
            deleted_at, clock=clock, sleep=sleep, wait=wait_key_cache_ttl
        )
    now_at = int(clock())
    try:
        if getattr(cloud, "api", None) is not None:
            obj, _, headers = cloud.api.call_api(
                f"/{action}/2025-10-30/agentkit/post/application_json/",
                "POST",
                {},
                [],
                {"Accept": "application/json", "Content-Type": "application/json"},
                body=body,
                response_type="object",
                auth_settings=["volcengineSign"],
                _return_http_data_only=False,
                _request_timeout=(5, 20),
            )
        else:
            obj, _, headers = cloud.agent(action, body)
    except Exception as exc:
        try:
            metadata = json.loads(exc.body)["ResponseMetadata"]
            code = metadata["Error"]["Code"]
        except (AttributeError, TypeError, ValueError, KeyError):
            raise exc
        if getattr(exc, "status", None) == 404 and code == absent_codes.get(action):
            from engine.errors import emit

            rid = metadata.get("RequestId")
            emit(
                "destroy_readback",
                action=action,
                status="absent",
                http=404,
                code=code,
                request_id=rid,
            )
            if return_evidence and action == "GetGatewayConsumerApiKey":
                from engine.verify.acceptance import MODEL_GATEWAY_KEY_CACHE_TTL_SECONDS

                window_ok = (
                    elapsed is not None
                    and elapsed >= MODEL_GATEWAY_KEY_CACHE_TTL_SECONDS
                )
                ev = {
                    "consumer_api_key_id": expected,
                    "operation": action,
                    "http": 404,
                    "code": code,
                    "observed_at": now_at,
                    "revoked": window_ok,
                    "data_plane_cache_ttl_seconds": MODEL_GATEWAY_KEY_CACHE_TTL_SECONDS,
                }
                if isinstance(rid, str) and rid:
                    ev["request_id"] = rid
                if elapsed is not None:
                    ev["elapsed_seconds"] = elapsed
                    ev["cache_window_elapsed"] = window_ok
                return {"state": "absent", "evidence": ev}
            return "absent"
        raise
    value = obj.get(wrapper, obj) if isinstance(obj, dict) else None
    if isinstance(value, dict) and value.get(key) == expected:
        if return_evidence and action == "GetGatewayConsumerApiKey":
            from engine.verify.acceptance import MODEL_GATEWAY_KEY_CACHE_TTL_SECONDS
            from engine.verify.cleanup_readback import _response_request_id

            rid = _response_request_id(obj, headers)
            ev = {
                "consumer_api_key_id": expected,
                "operation": action,
                "http": 200,
                "observed_at": now_at,
                "revoked": False,
                "data_plane_cache_ttl_seconds": MODEL_GATEWAY_KEY_CACHE_TTL_SECONDS,
            }
            if isinstance(rid, str) and rid:
                ev["request_id"] = rid
            return {"state": "present", "evidence": ev}
        return "present"
    return _na(f"{action} 返回的 ID 与预期不符")


def readback_with(
    cloud,
    cfg,
    ids,
    inbound_auth_ids=None,
    *,
    deleted_at_fn=None,
    wait_key_cache_ttl=False,
    clock=time.time,
    sleep=time.sleep,
):
    """Per-address read-only probes; a failing probe yields not-readable with its reason."""
    consumer = (
        ids.get("consumer_reference")
        if isinstance(ids.get("consumer_reference"), dict)
        else {}
    )
    route = cfg.get("route") or {}
    registry, namespace, run_name = (
        cfg.get("registry"),
        cfg.get("namespace"),
        cfg.get("run_name"),
    )
    cache = {}

    def runtime(suffix):
        if "names" not in cache:
            cache["names"] = _runtime_names(cloud)
        if f"{run_name}-{suffix}" in cache["names"]:
            return "present"
        runtime_id = ids.get(f"{suffix}_id") or (
            ids.get("runtime_id") if suffix == "agent" else None
        )
        if not isinstance(runtime_id, str) or not runtime_id:
            return _na(
                "缺少 Runtime ID，无法独立校验 Identity InboundAuthConfig（ApiKey）已回收"
            )
        entry = (inbound_auth_ids or {}).get(runtime_id)
        if isinstance(entry, dict):
            cids = entry.get("ids") or []
            capture_failed = bool(entry.get("capture_failed"))
        else:
            cids = entry
            capture_failed = False
        from engine.verify.cleanup_readback import verify_runtime_inbound_auth_absent

        state, detail = verify_runtime_inbound_auth_absent(
            cloud, runtime_id, cids or None, return_detail=True
        )
        if capture_failed and not cids and state != "present":
            detail["state"] = "not-readable"
            detail["reclaimed"] = False
            detail["inbound_auth_capture_failed"] = True
            return {
                "state": "not-readable",
                "reason": "删前 Identity ListInboundAuthConfigs 捕获 InboundAuthConfigId 失败，删后无法完成精确 GetInboundAuthConfig 404 核对",
                "evidence": detail,
            }
        if isinstance(state, str):
            return {"state": state, "evidence": detail}
        return {**state, "evidence": detail}

    def provider():
        obj, _, _ = cloud.agent(
            "GetModelGatewayProvider", {"ProviderId": route.get("provider_id")}
        )
        value = obj.get("Provider") if isinstance(obj, dict) else None
        ok = (
            isinstance(value, dict)
            and value.get("ProviderId") == route.get("provider_id")
            and value.get("ModelGatewayId") == route.get("gateway_id")
        )
        return (
            "present"
            if ok
            else _na("GetModelGatewayProvider 返回的网关或供应商与引用不符")
        )

    probes = {
        "terraform_data.publish_image[0]": (
            lambda: "absent",
            None,
        ),  # Terraform-local, no cloud object
        "volcenginecc_agentkit_runtime.backend[0]": (
            lambda: runtime("backend"),
            "ListRuntimes 或 Identity InboundAuthConfig 读取失败",
        ),
        "volcenginecc_agentkit_runtime.agent[0]": (
            lambda: runtime("agent"),
            "ListRuntimes 或 Identity InboundAuthConfig 读取失败",
        ),
        "volcenginecc_agentkit_mcp_toolset.s03[0]": (
            lambda: _get(
                cloud,
                "GetMCPToolset",
                {"MCPToolsetId": ids.get("toolset_id")},
                "MCPToolset",
                "MCPToolsetId",
                ids.get("toolset_id"),
            ),
            GET_ONLY.format("GetMCPToolset"),
        ),
        "volcenginecc_agentkit_mcp_service.s03[0]": (
            lambda: _get(
                cloud,
                "GetMCPService",
                {"MCPServiceId": ids.get("service_id")},
                "MCPService",
                "MCPServiceId",
                ids.get("service_id"),
            ),
            GET_ONLY.format("GetMCPService"),
        ),
        "volcenginecc_agentkit_gateway_consumer.s03": (
            lambda: _get(
                cloud,
                "GetGatewayConsumer",
                {"ConsumerId": consumer.get("consumer_id")},
                "Consumer",
                "ConsumerId",
                consumer.get("consumer_id"),
            ),
            GET_ONLY.format("GetGatewayConsumer"),
        ),
        "volcenginecc_agentkit_model_gateway_consumer_config.s03": (
            lambda: _get(
                cloud,
                "GetModelGatewayConsumerConfig",
                {"ConsumerId": consumer.get("config_id")},
                "Consumer",
                "ConsumerId",
                consumer.get("config_id"),
            ),
            GET_ONLY.format("GetModelGatewayConsumerConfig"),
        ),
        "volcenginecc_agentkit_gateway_consumer_api_key.s03": (
            lambda: _get(
                cloud,
                "GetGatewayConsumerApiKey",
                {"ConsumerApiKeyId": consumer.get("api_key_id")},
                "ConsumerApiKey",
                "ConsumerApiKeyId",
                consumer.get("api_key_id"),
                return_evidence=True,
                deleted_at=deleted_at_fn() if callable(deleted_at_fn) else None,
                wait_key_cache_ttl=wait_key_cache_ttl,
                clock=clock,
                sleep=sleep,
            ),
            GET_ONLY.format("GetGatewayConsumerApiKey（不读取或记录 ApiKey 值字段）"),
        ),
        "volcenginecc_cr_repository.s03[0]": (
            lambda: _cr(cloud, "repository", run_name, registry, namespace),
            "CR ListRepositories 读取失败",
        ),
        "volcenginecc_cr_name_space.s03[0]": (
            lambda: _cr(cloud, "namespace", namespace, registry),
            "CR ListNamespaces 读取失败",
        ),
        "volcenginecc_cr_registry.s03[0]": (
            lambda: _cr(cloud, "registry", registry),
            "CR ListRegistries 读取失败",
        ),
        "volcenginecc_iam_role.s03[0]": (
            lambda: _role(cloud, cfg.get("role_name")),
            GET_ONLY.format("GetRole"),
        ),
        "reference.runtime-role": (
            lambda: _role(cloud, cfg.get("role_name")),
            GET_ONLY.format("GetRole"),
        ),
        "reference.cr-registry": (
            lambda: _cr(cloud, "registry", registry),
            "CR ListRegistries 读取失败",
        ),
        "reference.cr-namespace": (
            lambda: _cr(cloud, "namespace", namespace, registry),
            "CR ListNamespaces 读取失败",
        ),
        "reference.model-route": (provider, GET_ONLY.format("GetModelGatewayProvider")),
    }
    probes["volcenginecc_cr_repository.s03"] = probes[
        "volcenginecc_cr_repository.s03[0]"
    ]
    probes["volcenginecc_agentkit_mcp_toolset.replacement[0]"] = (
        lambda: _get(
            cloud,
            "GetMCPToolset",
            {"MCPToolsetId": ids.get("replacement_toolset_id")},
            "MCPToolset",
            "MCPToolsetId",
            ids.get("replacement_toolset_id"),
        ),
        GET_ONLY.format("GetMCPToolset"),
    )

    def readback(deleted, referenced):
        states = {}
        for address in [*deleted, *referenced]:
            probe, failure = probes.get(address, (lambda: _na(NO_PROBE), None))
            try:
                states[address] = probe()
            except (
                Exception
            ):  # SDK errors may carry request bodies; keep only the reason
                states[address] = _na(failure or NO_PROBE)
        return states

    return readback


def stages(tf, created, state, account_check, identities):
    from delivery import PHASES as GROUPS

    declared = [
        {"name": name, "dependency": True}
        for name in SHARED_ROOTS
        if (Path(tf.run) / name / "terraform.tfstate").exists()
    ]
    supported = set().union(
        *(group for _, group in GROUPS), {"volcenginecc_cr_repository.s03"}
    )
    owned = set().union(*(created[name] for name, _ in GROUPS)) & supported
    # These phases share a root. Let Terraform order dependent deletes in one plan
    # and authorize only the union of receipt-created addresses in that exact plan.
    declared.append(
        {
            "name": "s03-owned",
            "terraform": StageTerraform(tf, "s03-owned", account_check, identities),
            "created": sorted(owned),
            "declared": sorted(state & supported),
        }
    )
    return declared


def managed_addresses(tf):
    if not tf.state.exists():
        return set()
    output = tf.call(["state", "list", f"-state={tf.state}"]).stdout.decode()
    return {
        address for address in output.splitlines() if not address.startswith("data.")
    }


def model_stage(args, directory, cloud, selected=None):
    """Bind the default S03 model root to the same run and its applied-create IDs."""
    from engine.errors import digest, require
    from engine.provision.customer import CustomerTerraform
    from engine.provision.model_dependencies import (
        ADDRESSES,
        ROOT as MODEL_TERRAFORM_ROOT,
        model_actions,
    )
    from engine.verify.cleanup_readback import model_delete_observation

    root = directory / MODEL_ROOT
    require(not root.is_symlink(), run_evidence.OWNERSHIP_ERROR)
    paths = [
        root / name
        for name in (
            "terraform.tfstate",
            "terraform.tfstate.backup",
            "provisioning.json",
        )
    ]
    require(not any(path.is_symlink() for path in paths), run_evidence.OWNERSHIP_ERROR)
    if not any(path.exists() for path in paths) and not any(
        root.glob("customer-attempt-*.json")
    ):
        return None
    require(
        root.is_dir()
        and root.stat().st_uid == os.getuid()
        and not root.stat().st_mode & 0o077,
        run_evidence.OWNERSHIP_ERROR,
    )
    cfg = _read(root / "config.json") or {}
    receipt = _read(root / "provisioning.json") or {}
    ids, plans = run_evidence.creation_ids(
        root, args.account_id, args.region, {MODEL_ROOT}
    )
    require(
        cfg.get("scenario") == SCENARIO
        and cfg.get("account_id") == args.account_id
        and cfg.get("region") == args.region
        and "model_gateway_id" in cfg
        and "gateway_instance_id" in cfg
        and paths[0].is_file()
        and len(plans) == 1
        and ids.keys() == model_actions(cfg) == ADDRESSES,
        run_evidence.OWNERSHIP_ERROR,
    )
    sha = next(iter(plans))
    input_sha = digest((json.dumps(cfg, indent=2) + "\n").encode())
    attempt = _read(root / f"customer-attempt-{sha}.json") or {}
    require(
        attempt.get("input_sha256") == input_sha
        and all(row.get("actions") == ["create"] for row in attempt["changes"])
        and receipt.get("phase") == MODEL_ROOT
        and receipt.get("plan_sha256") == sha
        and receipt.get("input_sha256") == input_sha
        and all(
            receipt.get(k) == v
            for k, v in run_evidence.binding(root, args.account_id, args.region).items()
            if k not in ("scenario", "region")
        ),
        run_evidence.OWNERSHIP_ERROR,
    )
    route = (receipt.get("outputs") or {}).get("model_route") or {}
    require(
        all(
            route.get(field) == ids[address]
            and (selected is None or selected.get(field) == ids[address])
            for field, address in (
                ("gateway_id", "volcenginecc_agentkit_model_gateway.model[0]"),
                ("provider_id", "volcenginecc_agentkit_model_gateway_provider.model"),
            )
        ),
        run_evidence.OWNERSHIP_ERROR,
    )
    tf = CustomerTerraform(
        root,
        args.provider_bin.resolve(),
        args.provider_sha256,
        cfg,
        args.terraform,
        root=MODEL_TERRAFORM_ROOT,
    )
    tf.expected_account_id = args.account_id
    tf.init()
    require(managed_addresses(tf) <= ids.keys(), run_evidence.OWNERSHIP_ERROR)
    stage = {
        "name": MODEL_ROOT,
        "terraform": StageTerraform(tf, MODEL_ROOT, cloud.account, ids),
        "created": sorted(ids),
        "dependency": True,
    }
    return stage, lambda address: model_delete_observation(cloud, address, ids[address])


def original_outputs(directory, identities):
    """Probe only the resources proven by this run, never IDs from the current State."""
    outputs = dict((_read(directory / "provisioning.json") or {}).get("outputs") or {})
    for key, address in (
        ("backend_id", "volcenginecc_agentkit_runtime.backend[0]"),
        ("agent_id", "volcenginecc_agentkit_runtime.agent[0]"),
        ("runtime_id", "volcenginecc_agentkit_runtime.agent[0]"),
        ("service_id", "volcenginecc_agentkit_mcp_service.s03[0]"),
        ("toolset_id", "volcenginecc_agentkit_mcp_toolset.s03[0]"),
        ("replacement_toolset_id", "volcenginecc_agentkit_mcp_toolset.replacement[0]"),
    ):
        outputs[key] = identities.get(address)
    outputs["consumer_reference"] = {
        key: identities.get(address) for key, address in CONSUMER_IDS.items()
    }
    return outputs


def register_cleanup_keys(cloud, tf, cfg, ids, owned_state):
    from delivery import register_credential, runtime, toolset
    from engine.errors import require

    if "volcenginecc_agentkit_gateway_consumer_api_key.s03" in owned_state:
        ref = ids.get("consumer_reference")
        require(
            isinstance(ref, dict) and all(ref.get(field) for field in CONSUMER_IDS),
            "S03_DESTROY_CONSUMER_REFERENCE_REQUIRED",
        )
        register_credential(tf, "model-consumer-key", cloud.consumer(**ref))
    for address, field, suffix in (
        ("volcenginecc_agentkit_mcp_toolset.s03[0]", "toolset_id", "-toolset"),
        (
            "volcenginecc_agentkit_mcp_toolset.replacement[0]",
            "replacement_toolset_id",
            "-toolset-r2",
        ),
    ):
        if address in owned_state:
            require(ids.get(field), "S03_DESTROY_TOOLSET_REFERENCE_REQUIRED")
            obj, key, _ = toolset(cloud, ids[field])
            require(
                obj.get("Name") == cfg["run_name"] + suffix,
                "S03_DESTROY_TOOLSET_OWNERSHIP",
            )
            register_credential(tf, "mcp-toolset-key", key)
    if "volcenginecc_agentkit_runtime.agent[0]" in owned_state:
        require(ids.get("agent_id"), "S03_DESTROY_RUNTIME_REFERENCE_REQUIRED")
        obj, key, _ = runtime(cloud, ids["agent_id"])
        require(
            obj.get("Name") == cfg["run_name"] + "-agent",
            "S03_DESTROY_RUNTIME_OWNERSHIP",
        )
        register_credential(tf, "agent-inbound-key", key)


def terraform_inputs(cfg, addresses):
    """Already-cleaned historical runs need no new cloud-build dependencies."""
    import delivery
    from engine.errors import require

    legacy = "cloud_build" not in cfg
    if legacy:
        require(
            not any(
                a.startswith(
                    (
                        "volcenginecc_agentkit_runtime.",
                        "terraform_data.publish_image",
                        "volcenginecc_agentkit_mcp_",
                    )
                )
                for a in addresses
            ),
            "S03_DESTROY_BUILD_REFERENCES_REQUIRED",
        )
    values = delivery.inputs(dict(cfg, cloud_build=cfg.get("cloud_build")))
    values["backend_type"] = cfg.get("backend_type", "Domain")
    if legacy:
        values.update(enable_backend=False, enable_mcp=False, enable_agent=False)
    return values


def manual_cleanup(receipt):
    """What the automatic destroy does not cover; listed only, never deleted."""
    lines = []
    for row in receipt.get("retained") or []:
        if row["reason"] == "no-creation-receipt":
            lines.append(
                f"{row['stage']}: {row['address']} 没有创建回执，未纳入删除；核对归属后人工处理"
            )
        elif row["reason"] == "shared-dependency":
            lines.append(f"{row['stage']}: 共享依赖根，默认保留")
    lines += [
        f"{address}: 已执行删除但读回无法确认，人工核对"
        for address in receipt.get("manual_check") or []
    ]
    lines += [f"{row['item']}: {row['note']}" for row in receipt.get("residuals") or []]
    return {"items": lines, "notes": list(NOTES)}


def _load_inbound_auth_refs(directory):
    from engine.errors import Blocked, require

    path = Path(directory) / INBOUND_AUTH_REF_FILE
    if path.is_symlink():
        raise Blocked("S03_INBOUND_AUTH_REFERENCE_INVALID")
    if not path.exists():
        return {}
    try:
        info = path.stat()
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and not info.st_mode & 0o077,
            "S03_INBOUND_AUTH_REFERENCE_INVALID",
        )
        saved = json.loads(path.read_text())
    except (OSError, ValueError):
        raise Blocked("S03_INBOUND_AUTH_REFERENCE_INVALID") from None
    require(
        isinstance(saved, dict)
        and saved.get("schema_version") == 1
        and isinstance(saved.get("runtimes"), dict),
        "S03_INBOUND_AUTH_REFERENCE_INVALID",
    )
    return saved["runtimes"]


def _save_inbound_auth_refs(directory, runtimes):
    from engine.errors import Blocked

    path = Path(directory) / INBOUND_AUTH_REF_FILE
    if path.is_symlink():
        raise Blocked("S03_INBOUND_AUTH_REFERENCE_INVALID")
    fd = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    with os.fdopen(fd, "w") as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump(
            {"schema_version": 1, "runtimes": runtimes},
            stream,
            indent=2,
            ensure_ascii=False,
        )
        stream.write("\n")


def run(
    args,
    directory,
    cfg,
    tf,
    cloud,
    *,
    environ=None,
    wait_key_cache_ttl=True,
    clock=time.time,
    sleep=time.sleep,
):
    """Orchestrate one destroy on an initialized S03 Terraform wrapper and a read-only Cloud."""
    from delivery import OWNED
    from engine.provision.destroy import AWAITING, run_destroy
    from engine.errors import require

    include = getattr(args, "include_dependencies", False)
    cloud.account()
    addresses = managed_addresses(tf)
    require(addresses <= OWNED, "S03_STATE_OWNERSHIP")
    created = created_by_phase(directory)
    identities, _ = run_evidence.creation_ids(
        directory, args.account_id, args.region, PHASES
    )
    require(
        set().union(*created.values()) == identities.keys(),
        run_evidence.OWNERSHIP_ERROR,
    )
    ids = original_outputs(directory, identities)
    authorize = finish = None
    if not args.yes:
        from engine.provision.authorization import finish_attempt, scope_authorization

        scope = scope_authorization(tf, args.account_id, SCENARIO)
        if scope is not None and any(
            "delete" in verbs for verbs in scope.scope["resource_actions"].values()
        ):

            def authorize(name, plan, sha):
                return scope.consume(plan, sha, "destroy-" + name)

            finish = finish_attempt
    declared = stages(tf, created, addresses, cloud.account, identities)
    shared = next(s for s in declared if s["name"] == "s03-owned")
    shared["referenced"] = referenced_labels(cfg)
    shared["terraform"]._clock = clock
    model = (
        model_stage(args, Path(directory), cloud, selected=cfg["route"])
        if include
        else None
    )
    if model:
        stage, _ = model
        shared["referenced"].remove("reference.model-route")
        declared = [entry for entry in declared if entry["name"] != MODEL_ROOT]
        declared.insert(0, stage)
        require(
            addresses <= identities.keys()
            and not any(
                (_read(path) or {}).get("status") == "failed_requires_new_plan"
                for path in Path(directory).glob("customer-attempt-*.json")
            ),
            "S03_MODEL_DEPENDENCY_CONSUMERS_UNVERIFIED",
        )
    if cfg.get("backend_type") == "CustomPrivate":
        register_cleanup_keys(
            cloud, tf, cfg, ids, set(shared["created"]) & set(addresses)
        )
    receipts = Path(directory) / "destroy-receipts"
    require(not receipts.is_symlink(), "DESTROY_RECEIPT_DIRECTORY")
    receipts.mkdir(mode=0o700, exist_ok=True)
    inbound_auth_ids = _load_inbound_auth_refs(directory)
    if (args.yes or authorize is not None) and getattr(cloud, "api", None) is not None:
        from engine.verify.cleanup_readback import discover_runtime_inbound_auth_ids

        changed = False
        for key in ("backend_id", "agent_id", "runtime_id"):
            rid = ids.get(key)
            if not isinstance(rid, str) or not rid:
                continue
            prev = inbound_auth_ids.get(rid)
            if isinstance(prev, dict) and prev.get("ids"):
                continue
            found = discover_runtime_inbound_auth_ids(cloud, rid)
            inbound_auth_ids[rid] = {
                "ids": list(found) if isinstance(found, list) else [],
                "capture_failed": found is None,
            }
            changed = True
        if changed:
            _save_inbound_auth_refs(directory, inbound_auth_ids)
    read_main = readback_with(
        cloud,
        cfg,
        ids,
        inbound_auth_ids=inbound_auth_ids,
        deleted_at_fn=lambda: shared["terraform"].deleted_at,
        wait_key_cache_ttl=wait_key_cache_ttl,
        clock=clock,
        sleep=sleep,
    )
    consumer_readback = {}

    def readback(expected_absent, referenced):
        model_addresses = set(model[0]["created"]) if model else set()
        result = read_main(
            [
                a
                for a in expected_absent
                if a not in model_addresses and a not in consumer_readback
            ],
            referenced,
        )
        result.update(
            {a: consumer_readback[a] for a in expected_absent if a in consumer_readback}
        )
        if model:
            result.update(
                {
                    address: model[1](address)
                    for address in expected_absent
                    if address in model_addresses
                }
            )
        return result

    if model and (args.yes or authorize is not None):
        consumers = set(CONSUMER_IDS.values()) | {
            "volcenginecc_agentkit_runtime.agent[0]",
            "volcenginecc_agentkit_runtime.backend[0]",
        }

        def check_consumers():
            require(
                not managed_addresses(tf), "S03_MODEL_DEPENDENCY_CONSUMERS_UNVERIFIED"
            )
            expected = consumers & identities.keys()
            observed = read_main(sorted(expected), [])
            require(
                observed.keys() == expected
                and all(
                    _observation_state(value) == "absent" for value in observed.values()
                ),
                "S03_MODEL_DEPENDENCY_CONSUMERS_UNVERIFIED",
            )
            for address in expected - set(CONSUMER_IDS.values()):
                require(
                    _observation_state(
                        _runtime_absent_by_id(cloud, identities[address])
                    )
                    == "absent",
                    "S03_MODEL_DEPENDENCY_CONSUMERS_UNVERIFIED",
                )
            consumer_readback.update(observed)

        model[0]["terraform"].before_plan = check_consumers

    receipt = run_destroy(
        declared,
        receipts_dir=receipts,
        readback=readback,
        authorize=authorize,
        finish_attempt=finish,
        confirmed=bool(args.yes),
        include_dependencies=bool(model),
        residuals=RESIDUALS,
    )
    if model:
        require_model_readback(receipt, model[0])
    retained_references = references(cfg if not model else {**cfg, "route": {}})
    receipt.update(
        scenario=SCENARIO,
        delivery_run=cfg.get("run_name"),
        references=retained_references,
        manual_cleanup=manual_cleanup(receipt),
        observed_at=int(clock()),
    )
    print(receipt["summary"], file=sys.stderr, flush=True)
    if receipt["status"] == AWAITING:
        print(
            "确认上述删除清单后执行：python3 deploy.py s03 --mode destroy --yes",
            file=sys.stderr,
            flush=True,
        )
    return receipt


def _observation_state(value):
    return value.get("state") if isinstance(value, dict) else value


def require_model_readback(receipt, stage):
    if receipt.get("basis") and receipt.get("status") in OK:
        absent = (receipt.get("readback") or {}).get("absent", [])
        if not set(stage["created"]) <= set(absent):
            receipt.update(
                status="blocked",
                code="S03_MODEL_DEPENDENCY_READBACK_UNVERIFIED",
                requires_reconciliation=True,
            )


def run_model_only(args, directory, cloud):
    from engine.errors import require
    from engine.provision.authorization import finish_attempt, scope_authorization
    from engine.provision.destroy import require_unstarted_main, run_destroy
    from engine.provision.discovery import private_directory

    require(getattr(args, "include_dependencies", False), "S03_DESTROY_RUN_NOT_FOUND")
    require_unstarted_main(directory)
    cloud.account()
    model = model_stage(args, directory, cloud)
    require(model is not None, "S03_DESTROY_RUN_NOT_FOUND")
    stage, probe = model
    scope = (
        None
        if args.yes
        else scope_authorization(stage["terraform"].tf, args.account_id, SCENARIO)
    )
    authorize = None
    if scope and any(
        "delete" in verbs for verbs in scope.scope["resource_actions"].values()
    ):

        def authorize(name, parsed, sha):
            return scope.consume(parsed, sha, "destroy-" + name)

    receipt = run_destroy(
        [stage],
        receipts_dir=private_directory(directory / "destroy-receipts"),
        readback=lambda expected, _: {a: probe(a) for a in expected},
        authorize=authorize,
        finish_attempt=finish_attempt,
        confirmed=bool(args.yes),
        include_dependencies=True,
    )
    require_model_readback(receipt, stage)
    receipt.update(
        scenario=SCENARIO,
        observed_at=int(time.time()),
        manual_cleanup=manual_cleanup(receipt),
    )
    print(receipt["summary"], file=sys.stderr, flush=True)
    return receipt


def profile(args, directory):
    """The bound run profile; destroy never discovers or creates one."""
    from engine.errors import digest, require

    path, marker = Path(directory) / "profile.json", Path(directory) / "input.sha256"
    require(not path.is_symlink() and not marker.is_symlink(), "S03_PROFILE_SYMLINK")
    require(path.is_file(), "S03_DESTROY_RUN_NOT_FOUND")
    cfg = json.loads(path.read_text())
    require(
        isinstance(cfg, dict)
        and marker.is_file()
        and marker.read_text() == digest(path.read_bytes()),
        "S03_PROFILE_BINDING_INVALID",
    )
    require(
        cfg.get("account_id") == args.account_id and cfg.get("region") == args.region,
        "S03_RUN_INPUT_CHANGED",
    )
    return cfg


def write_receipt(directory, receipt):
    path = Path(directory) / "destroy-receipt.json"
    if path.is_symlink():
        raise OSError("destroy-receipt.json is a symlink")
    fd = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0),
        0o600,
    )
    with os.fdopen(fd, "w") as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump(receipt, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    return path


def main(args, directory):
    """``delivery.py --mode destroy``: Terraform and read-only cloud setup, then ``run``."""
    import delivery
    from engine.provision.cloud import Cloud
    from engine.provision.discovery import private_directory
    from engine.errors import Blocked, require

    receipt = {"schema_version": 1, "scenario": SCENARIO, "status": "blocked"}
    try:
        require(args.region == "cn-beijing", "S03_TARGET_INVALID")
        path = Path(directory) / "profile.json"
        if (
            not path.exists()
            and not path.is_symlink()
            and getattr(args, "include_dependencies", False)
        ):
            receipt = run_model_only(
                args,
                directory,
                Cloud({"region": args.region}, args.account_id, os.environ),
            )
        else:
            cfg = profile(args, directory)
            cloud = Cloud(
                {
                    "region": cfg["region"],
                    "model_route": cfg.get("route"),
                    "model_token_quota": {
                        "time_window": 60,
                        "value": cfg.get("token_quota"),
                    },
                },
                args.account_id,
                os.environ,
            )
            image_receipts = private_directory(Path(directory) / "image-receipts")
            tf = delivery.Terraform(
                directory,
                args.provider_bin.resolve(),
                args.provider_sha256,
                terraform_inputs(cfg, ())
                | {"image_receipt_directory": str(image_receipts)},
                args.terraform,
                root=ROOT / "terraform",
            )
            tf.env.update(
                S03_AGENTKIT_TOOLS=str(Path(directory) / "tools"),
                S03_EXPECTED_ACCOUNT_ID=args.account_id,
                AGENT_INFRA_CR_EXPECTED_ACCOUNT_ID=args.account_id,
            )
            tf.expected_account_id = args.account_id
            tf.init()
            if "cloud_build" not in cfg:
                terraform_inputs(cfg, managed_addresses(tf))
            receipt = run(args, directory, cfg, tf, cloud)
    except Exception as exc:  # no exception details: they may carry credentials
        receipt.update(
            code=str(exc) if isinstance(exc, Blocked) else "S03_DESTROY_FAILED"
        )
    path = write_receipt(directory, receipt)
    try:
        import unified_report

        unified_report.write_after_destroy(directory, receipt)
    except Exception as exc:  # noqa: BLE001 - destroy receipt and exit code stay authoritative
        print(
            f"delivery-report.after-destroy.v1.json not written: {getattr(exc, 'code', type(exc).__name__)}",
            file=sys.stderr,
        )
    print(
        json.dumps(
            {
                "schema_version": 1,
                "scenario": SCENARIO,
                "status": receipt["status"],
                "code": receipt.get("code"),
                "report": str(path),
            }
        )
    )
    return 0 if receipt["status"] in OK else 2
