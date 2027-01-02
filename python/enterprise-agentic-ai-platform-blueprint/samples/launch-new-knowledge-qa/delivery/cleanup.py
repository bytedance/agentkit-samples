"""S04 ``--mode destroy``: receipt-scoped Terraform destroy through ``engine.provision.destroy``.

The customer root is ``terraform/customer`` (v2 config). Only addresses with an S04 creation receipt
are targeted: the create (or replace) rows of a saved plan whose Apply this
entry completed, proven by a per-run ``delivery-report*.json`` that records the
plan and an ``apply`` stage plus the matching ``attempt-<binding>.json``, or an
applied create in the scope-authorization ledger. References, State addresses
without a receipt and (by default) the build dependencies are never planned.
The v2 root is destroyed in stages, reverse deployment order. Default: plan
and summarize only; ``--yes --plan-approval`` binds the preview, or a scope
authorization with delete applies within its scope. Readback uses calls this sample already
makes; an address without one is ``not-readable`` with its reason.
"""

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
SCENARIO = "s04"
ROOTS = {2: ROOT / "terraform/customer"}
V2_IMAGE_ADDRESSES = {
    "terraform_data.publish_image",
    "volcenginecc_cr_repository.image",
}
CREATE_ACTIONS = (["create"], ["delete", "create"], ["create", "delete"])
OK = (
    "destroyed",
    "destroyed-unverified",
    "no-changes",
    "awaiting-destroy-confirmation",
)
# Deployment order of the v2 root, by address prefix; destroy runs in reverse.
V2_STAGES = (
    (
        "build-dependencies",
        True,
        (
            "volcenginecc_tos_bucket.build",
            "volcenginecc_cp_workspace.build",
            "volcenginecc_cp_pipeline.build",
        ),
    ),
    # Platform-managed NICs and security groups can hold the subnet/VPC; keep them last.
    ("network", False, ("volcenginecc_vpc_vpc.", "volcenginecc_vpc_subnet.")),
    (
        "foundation",
        False,
        (
            "volcenginecc_agentkit_session_store.",
            "volcenginecc_iam_",
            "volcenginecc_cr_registry.",
            "volcenginecc_cr_name_space.",
        ),
    ),
    (
        "runtime",
        False,
        (
            "volcenginecc_cr_repository.",
            "terraform_data.publish_image",
            "volcenginecc_agentkit_runtime.",
            # Terraform includes the Client's dependent Runtimes in a delete plan.
            "volcenginecc_id_user_pool_client.demo",
        ),
    ),
)
V1_STAGES = (
    (
        "runtime",
        False,
        (
            "volcenginecc_cr_repository.image[0]",
            "terraform_data.publish_image[0]",
            'volcenginecc_agentkit_runtime.node["',
        ),
    ),
)
V1_ADDRESSES = {
    "volcenginecc_cr_repository.image[0]",
    "terraform_data.publish_image[0]",
    *{f'volcenginecc_agentkit_runtime.node["{n}"]' for n in ("writer", "reader")},
}
RESIDUALS = (
    {
        "item": "CR 镜像标签 s04-<源码指纹>",
        "note": "由构建推送，不在 Terraform 资源里；引用仓库下的标签需手工核对",
    },
    {"item": "CodePipeline 流水线运行记录", "note": "平台保留的构建历史"},
    {
        "item": "托管 VCI 网卡（ServiceManaged）",
        "note": "Runtime 删除后由平台释放；释放前删除子网会报 InvalidSubnet.InUse，"
        "等独立查询为 0 项后再重跑销毁，不要接管或直接删除",
    },
    {
        "item": "平台自动安全组（如 agentkit-privatelink-sg、Default）",
        "note": "会占住 VPC 导致删除失败；不在授权地址内，"
        "不要接管或直接删除，交平台确认释放机制",
    },
    {"item": "APMPlus Trace 与运行日志", "note": "按平台保留期自然过期"},
    {
        "item": "运行目录里的 State、计划、输入、Demo 密码和日志",
        "note": "私有文件，确认云端清理完成后再删除",
    },
)
NOTES = (
    "只删除带创建回执的 created 地址；配置里的引用资源只读保留。",
    "CodePipeline 工作区和流水线只读保留；本轮创建的构建桶默认保留，确认无人使用后才加 --include-dependencies。",
    "State 里没有创建回执的地址（例如失败 Apply 的部分创建）不进入删除计划；核对归属后人工处理。",
    "network 阶段可能因平台网卡或自动安全组未释放而失败；失败计划不重放，等独立查询确认释放后重跑生成新计划。",
    "terraform/ 下的 main.tf、identity、oidc、corpus、hosted 是专项或历史根，不在本入口范围。",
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


def created_addresses(directory):
    """Addresses this run created, from completed-Apply receipts and the scope ledger only."""
    directory = Path(directory)
    created = set()
    for path in [
        directory / "delivery-report.json",
        *sorted(directory.glob("delivery-report-*.json")),
    ]:
        report = _read(path) or {}
        plan = report.get("plan") if isinstance(report.get("plan"), dict) else {}
        binding = plan.get("approval_binding")
        if not (isinstance(binding, str) and re.fullmatch("[a-f0-9]{64}", binding)):
            continue
        applied = any(
            isinstance(s, dict) and s.get("name") == "apply"
            for s in report.get("stage_durations") or []
        )
        attempt = _read(directory / f"attempt-{binding}.json") or {}
        if applied and attempt.get("approval_binding") == binding:
            created |= _creates(plan.get("changes"))
    for path in sorted(
        (directory / "scope-attempts").glob(f"{SCENARIO}-attempt-*.json")
    ):
        record = _read(path) or {}
        if record.get("status") == "applied" and record.get("phase") == "delivery":
            created |= _creates(record.get("changes"))
    return created


def stage_of(address, version):
    for name, _, prefixes in V2_STAGES if version == 2 else V1_STAGES:
        if address.startswith(prefixes):
            return name
    return None


def _image(cfg):
    """(registry, namespace, repository) of this run's image repository."""
    if cfg.get("schema_version") == 2:
        refs = cfg.get("references") or {}
        return (
            refs.get("registry", cfg["name"]),
            refs.get("namespace", cfg["name"]),
            cfg["name"],
        )
    host, namespace, repository = cfg["foundation"]["image_repository"].split("/")
    return host.removesuffix("-cn-beijing.cr.volces.com"), namespace, repository


def referenced(cfg, created):
    """Read-only references as {label: value}; never targeted, read back as still present."""
    if cfg.get("schema_version") == 2:
        refs = dict(cfg.get("references") or {})
        network = refs.pop("network", None) or {}
        identity = refs.pop("identity", None) or {}
        out = {f"reference.{k}": v for k, v in refs.items()}
        out.update({f"reference.network.{k}": v for k, v in network.items()})
        out.update({f"reference.identity.{k}": v for k, v in identity.items()})
        settings = cfg.get("openviking") or {}
        for key in ("collection_id", "key_version_id"):
            if settings.get(key):
                out[f"reference.openviking.{key}"] = settings[key]
        return out
    f = cfg.get("foundation") or {}
    out = {
        f"reference.{k}": f[k]
        for k in ("knowledge_id", "session_store_id", "runtime_role")
        if f.get(k)
    }
    out.update(
        {f"reference.network.{k}": f[k] for k in ("vpc_id", "subnet_id") if f.get(k)}
    )
    if "volcenginecc_cr_repository.image[0]" not in created and f.get(
        "image_repository"
    ):
        out["reference.image_repository"] = f["image_repository"]
    return out


def review_digest(value):
    return sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def plan_delete_identities(plan):
    """Bind deletion targets without retaining Terraform before-values."""
    from engine.errors import require

    identities = {}
    for row in plan.get("resource_changes") or []:
        require(
            not row.get("previous_address")
            or row["previous_address"] == row["address"],
            "S04_DESTROY_STATE_MOVE",
        )
        if row.get("mode") != "managed" or row.get("change", {}).get("actions") != [
            "delete"
        ]:
            continue
        address = row["address"]
        before = row["change"].get("before") or {}
        identity = before.get("id")
        require(
            isinstance(identity, str) and bool(identity.strip()),
            "S04_DESTROY_RESOURCE_ID_REQUIRED",
        )
        require(address not in identities, "S04_DESTROY_PREVIEW_CHANGED")
        identities[address] = review_digest(
            {
                key: before[key]
                for key in (
                    "id",
                    "runtime_id",
                    "session_store_id",
                    "client_uid",
                    "role_id",
                    "vpc_id",
                    "subnet_id",
                    "create_time",
                    "created_time",
                    "creation_date",
                )
                if key in before
            }
        )
    return identities


class StageTerraform:
    """Targeted saved destroy plan on the run's single S04 root and State."""

    def __init__(self, tf, directory, name, account_check, review=None):
        self.tf, self.directory, self.name, self.account_check = (
            tf,
            Path(directory),
            name,
            account_check,
        )
        self.review = review
        self.checked_plans = {}

    def plan_destroy(self, targets):
        from delivery import require

        plan = self.directory / f"destroy-{self.name}-{uuid4().hex}.tfplan"
        require(not plan.exists() and not plan.is_symlink(), "S04_PLAN_FILE_EXISTS")
        self.account_check()
        image_data = (
            ["-target=data.external.published_image"]
            if set(targets) & V2_IMAGE_ADDRESSES
            else []
        )
        self.tf.run(
            [
                "plan",
                "-destroy",
                "-input=false",
                "-state=" + str(self.directory / "terraform.tfstate"),
                "-var-file=" + str(self.directory / "inputs.tfvars.json"),
                "-out=" + str(plan),
                *["-target=" + target for target in targets],
                *image_data,
            ]
        )
        from delivery import digest
        from engine.errors import require as require_plan

        require_plan(
            plan.is_file() and not plan.is_symlink(), "S04_DESTROY_PLAN_MISSING"
        )
        seal = digest(plan)
        reviewed = json.loads(self.tf.run(["show", "-json", str(plan)]).stdout)
        require_plan(digest(plan) == seal, "S04_DESTROY_PLAN_CHANGED")
        if self.review is not None:
            self.review(self.name, reviewed)
        self.checked_plans[plan] = seal
        return plan, reviewed

    def apply(self, plan_path):
        from delivery import digest
        from engine.errors import require

        self.account_check()
        require(
            not plan_path.is_symlink()
            and self.checked_plans.pop(plan_path, None) == digest(plan_path),
            "S04_DESTROY_PLAN_CHANGED",
        )
        self.tf.run(
            [
                "apply",
                "-input=false",
                "-state=" + str(self.directory / "terraform.tfstate"),
                str(plan_path),
            ]
        )


def _na(reason):
    return {"state": "not-readable", "reason": reason}


def _runtime_names(cloud):
    """Complete ListRuntimes inventory, paged as delivery.ownership reads it."""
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


def _cr(cloud, kind, name, registry=None, namespace=None):
    """CR list with an exact name filter, as the S04 collision checks read it."""
    import volcenginesdkcr as cr
    from engine.provision.cloud import TIMEOUT, cloud_call

    if kind == "registry":
        out = cloud_call(
            "S04_DESTROY_CR_REGISTRY",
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
            "S04_DESTROY_CR_NAMESPACE",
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
            "S04_DESTROY_CR_REPOSITORY",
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


def _network(cloud, kind, resource_id):
    """DescribeVpcs/DescribeSubnets by exact ID, as delivery.preflight reads them; zero rows is absent."""
    import volcenginesdkvpc as vpc
    from engine.provision.cloud import TIMEOUT, cloud_call

    if not resource_id:
        return _na("Terraform 输出和 resolved-config.json 都没有该网络 ID")
    api = vpc.VPCApi(cloud.api)
    if kind == "vpc":
        rows = (
            cloud_call(
                "S04_DESTROY_VPC",
                api.describe_vpcs,
                vpc.DescribeVpcsRequest(vpc_ids=[resource_id]),
                **TIMEOUT,
            ).vpcs
            or []
        )
        found = [r for r in rows if r.vpc_id == resource_id]
    else:
        rows = (
            cloud_call(
                "S04_DESTROY_SUBNET",
                api.describe_subnets,
                vpc.DescribeSubnetsRequest(subnet_ids=[resource_id]),
                **TIMEOUT,
            ).subnets
            or []
        )
        found = [r for r in rows if r.subnet_id == resource_id]
    if len(rows) != len(found):
        return _na(f"Describe{kind.title()}s 返回了其他 ID，不能确认")
    return "present" if found else "absent"


def _role(cloud, name):
    import volcenginesdkiam as iam
    from engine.provision.cloud import TIMEOUT, cloud_call

    if not name:
        return _na("没有 Runtime 角色名")
    role = cloud_call(
        "S04_DESTROY_ROLE",
        iam.IAMApi(cloud.api).get_role,
        iam.GetRoleRequest(role_name=name),
        **TIMEOUT,
    ).role
    return (
        "present" if role.role_name == name else _na("GetRole 返回的角色名与预期不符")
    )


def _agent_get(cloud, action, key, wrapper, expected):
    if not expected:
        return _na(
            f"Terraform 输出和 resolved-config.json 都没有该资源 ID，无法调用 {action}"
        )
    obj, status, _ = cloud.agent(action, {key: expected})
    value = obj.get(wrapper, obj) if isinstance(obj, dict) else None
    if status == 200 and isinstance(value, dict) and value.get(key) == expected:
        return "present"
    return _na(f"{action} 返回的 ID 与预期不符")


def _identity_get(cloud, action, body, check, *, allow_missing_client=False):
    from customer_delivery import identity_read

    if not all(body.values()):
        return _na(f"Terraform 输出里没有调用 {action} 所需的 ID")
    row = identity_read(cloud, action, body, allow_missing_client=allow_missing_client)
    if row is None and allow_missing_client:
        return "absent"
    return "present" if check(row) else _na(f"{action} 返回内容与预期不符")


def _tos(client, bucket, key=None):
    """TOS HEAD; 404 with the codes customer_delivery.check_objects accepts is absent."""
    import tos

    try:
        client.head_bucket(bucket) if key is None else client.head_object(bucket, key)
    except tos.exceptions.TosServerError as exc:
        absent = ("", "NoSuchBucket") if key is None else ("", "NoSuchKey")
        if exc.status_code == 404 and exc.code in absent:
            return "absent"
        return _na("TOS HEAD 返回非 404 错误")
    return "present"


def readback_with(cloud, cfg, ids, tos_client=None):
    """Per-address read-only probes; a failing probe yields not-readable with its reason."""
    import customer_delivery

    v2 = cfg.get("schema_version") == 2
    name = cfg["name"] if v2 else cfg["foundation"]["name"]
    registry, namespace, repository = _image(cfg)
    delivery_config = (
        ids.get("delivery_config")
        if isinstance(ids.get("delivery_config"), dict)
        else {}
    )
    found = {
        **(ids.get("foundation") or {}),
        **(delivery_config.get("foundation") or {}),
    }
    identity = {
        **(ids.get("identity") or {}),
        **(delivery_config.get("identity") or {}),
    }
    refs = referenced(cfg, set())
    pool = refs.get("reference.identity.pool_uid")
    cache = {}

    def runtime(node):
        if "names" not in cache:
            cache["names"] = _runtime_names(cloud)
        return "present" if f"{name}-{node}" in cache["names"] else "absent"

    def client():
        if tos_client is None:
            raise ValueError("no TOS client")
        return tos_client

    def collection():
        customer_delivery.read_collection(cloud, cfg["openviking"]["collection_id"])
        return "present"

    def key_version():
        customer_delivery.read_secret_version(cloud, cfg)
        return "present"

    def user(n):
        uid = refs.get(f"reference.identity.user_{n}_uid")
        return _identity_get(
            cloud,
            "GetUser",
            {"UserPoolUid": pool, "UserUid": uid},
            lambda u: u.get("Uid") == uid,
        )

    probes = {
        "terraform_data.publish_image[0]": (
            lambda: "absent",
            None,
        ),  # Terraform-local, no cloud object
        "volcenginecc_cr_repository.image[0]": (
            lambda: _cr(cloud, "repository", repository, registry, namespace),
            "CR ListRepositories 读取失败",
        ),
        "volcenginecc_cr_registry.image[0]": (
            lambda: _cr(cloud, "registry", registry),
            "CR ListRegistries 读取失败",
        ),
        "volcenginecc_cr_name_space.image[0]": (
            lambda: _cr(cloud, "namespace", namespace, registry),
            "CR ListNamespaces 读取失败",
        ),
        "reference.identity.pool_uid": (
            lambda: _identity_get(
                cloud,
                "GetUserPool",
                {"UserPoolUid": pool},
                lambda row: row.get("Uid") == pool,
            ),
            GET_ONLY.format("GetUserPool"),
        ),
        "volcenginecc_id_user_pool_client.demo": (
            lambda: _identity_get(
                cloud,
                "GetUserPoolClient",
                {"UserPoolUid": pool, "ClientUid": identity.get("client_id")},
                lambda c: c.get("Uid") == identity.get("client_id"),
                allow_missing_client=True,
            ),
            GET_ONLY.format("GetUserPoolClient"),
        ),
        "volcenginecc_agentkit_session_store.session[0]": (
            lambda: _agent_get(
                cloud,
                "GetSessionStore",
                "SessionStoreId",
                "SessionStore",
                found.get("session_store_id"),
            ),
            GET_ONLY.format("GetSessionStore"),
        ),
        "volcenginecc_iam_role.runtime[0]": (
            lambda: _role(cloud, found.get("runtime_role")),
            GET_ONLY.format("GetRole"),
        ),
        "volcenginecc_vpc_vpc.network[0]": (
            lambda: _network(cloud, "vpc", found.get("vpc_id")),
            "DescribeVpcs 读取失败",
        ),
        "volcenginecc_vpc_subnet.network[0]": (
            lambda: _network(cloud, "subnet", found.get("subnet_id")),
            "DescribeSubnets 读取失败",
        ),
        "volcenginecc_tos_bucket.build[0]": (
            lambda: _tos(client(), "agentkit-build-" + name),
            "TOS HeadBucket 读取失败",
        ),
        "reference.network.vpc_id": (
            lambda: _network(cloud, "vpc", refs.get("reference.network.vpc_id")),
            "DescribeVpcs 读取失败",
        ),
        "reference.network.subnet_id": (
            lambda: _network(cloud, "subnet", refs.get("reference.network.subnet_id")),
            "DescribeSubnets 读取失败",
        ),
        "reference.session_store_id": (
            lambda: _agent_get(
                cloud,
                "GetSessionStore",
                "SessionStoreId",
                "SessionStore",
                refs.get("reference.session_store_id"),
            ),
            GET_ONLY.format("GetSessionStore"),
        ),
        "reference.knowledge_id": (
            lambda: _agent_get(
                cloud,
                "GetKnowledgeBase",
                "KnowledgeId",
                "KnowledgeBase",
                refs.get("reference.knowledge_id"),
            ),
            GET_ONLY.format("GetKnowledgeBase"),
        ),
        "reference.runtime_role": (
            lambda: _role(cloud, refs.get("reference.runtime_role")),
            GET_ONLY.format("GetRole"),
        ),
        "reference.registry": (
            lambda: _cr(cloud, "registry", registry),
            "CR ListRegistries 读取失败",
        ),
        "reference.namespace": (
            lambda: _cr(cloud, "namespace", namespace, registry),
            "CR ListNamespaces 读取失败",
        ),
        "reference.image_repository": (
            lambda: _cr(cloud, "repository", repository, registry, namespace),
            "CR ListRepositories 读取失败",
        ),
        "reference.openviking.collection_id": (
            collection,
            GET_ONLY.format("GetOpenVikingCollection"),
        ),
        "reference.openviking.key_version_id": (
            key_version,
            GET_ONLY.format("DescribeSecretVersions"),
        ),
    }
    for node in ("writer", "reader"):
        probes[f'volcenginecc_agentkit_runtime.node["{node}"]'] = (
            lambda n=node: runtime(n),
            "ListRuntimes 读取失败",
        )
    for n in ("a", "b"):
        probes[f"reference.identity.user_{n}_uid"] = (
            lambda n=n: user(n),
            GET_ONLY.format("GetUser"),
        )
    if v2:
        for address in V2_IMAGE_ADDRESSES:
            probes[address] = probes[address + "[0]"]

    def readback(deleted, referenced_labels):
        states = {}
        for address in [*deleted, *referenced_labels]:
            probe, failure = probes.get(address, (lambda: _na(NO_PROBE), None))
            try:
                states[address] = probe()
            except (
                Exception
            ):  # SDK errors may carry request bodies; keep only the reason
                states[address] = _na(failure or NO_PROBE)
        return states

    return readback


def manual_cleanup(receipt):
    """What the automatic destroy does not cover; listed only, never deleted."""
    lines = []
    for row in receipt.get("retained") or []:
        if row["reason"] == "no-creation-receipt":
            lines.append(
                f"{row['stage']}: {row['address']} 没有创建回执，未纳入删除；核对归属后人工处理"
            )
        elif row["reason"] == "shared-dependency":
            lines.append(f"{row['stage']}: 构建依赖默认保留")
    lines += [
        f"{address}: 已执行删除但读回无法确认，人工核对"
        for address in receipt.get("manual_check") or []
    ]
    lines += [f"{row['item']}: {row['note']}" for row in receipt.get("residuals") or []]
    return {"items": lines, "notes": list(NOTES)}


def run(args, directory, cfg, tf, cloud, *, tos_client=None, grant=None):
    """Orchestrate one destroy on an initialized S04 Terraform wrapper and a read-only Cloud.

    ``grant`` is the scope authorization already loaded by the caller (None without one).
    """
    from customer_foundation import ADDRESSES, check_build_ownership
    from delivery import read_private, require
    from engine.provision.destroy import AWAITING, run_destroy
    from engine.errors import require as require_plan

    directory = Path(directory)
    version = cfg.get("schema_version")
    require(version in ROOTS, "S04_DESTROY_CONFIG_UNSUPPORTED")
    cloud.account()
    state = directory / "terraform.tfstate"
    addresses = (
        tf.run(["state", "list", "-state=" + str(state)]).stdout.decode().splitlines()
        if state.exists()
        else []
    )
    if version == 2:
        check_build_ownership(addresses)
    known = ADDRESSES | V2_IMAGE_ADDRESSES if version == 2 else V1_ADDRESSES
    require(
        all(a.startswith("data.") or a in known for a in addresses),
        "S04_STATE_OWNERSHIP",
    )
    ids = {**(_read(directory / "resolved-config.json") or {})}
    if state.exists():
        outputs = json.loads(tf.run(["output", "-json", "-state=" + str(state)]).stdout)
        ids.update(
            {k: v.get("value") for k, v in outputs.items() if isinstance(v, dict)}
        )
    authorize = finish = None
    if grant is not None and any(
        "delete" in verbs for verbs in grant.scope["resource_actions"].values()
    ):
        from engine.provision.authorization import finish_attempt

        def authorize(name, plan, sha):
            return grant.consume(plan, sha, "destroy-" + name)

        finish = finish_attempt
    created = created_addresses(directory)
    managed = {a for a in addresses if not a.startswith("data.")}
    refs = referenced(cfg, created)
    identity_context = review_digest(
        {
            "run_dir": str(directory.resolve()),
            "config": cfg,
            "provider": args.provider_sha256,
            "include_dependencies": bool(args.include_dependencies),
            "created": sorted(created),
            "managed": sorted(managed),
            "references": refs,
        }
    )
    planned = {}
    approved_stages = None
    if args.yes:
        receipt_path = directory / "destroy-preview.json"
        require(receipt_path.is_file(), "S04_DESTROY_PREVIEW_REQUIRED")
        previous = read_private(receipt_path)
        review = previous.get("destroy_review") if isinstance(previous, dict) else None
        require(
            isinstance(review, dict) and previous.get("status") == AWAITING,
            "S04_DESTROY_PREVIEW_REQUIRED",
        )
        require(
            review_digest(review) == args.plan_approval, "S04_DESTROY_APPROVAL_MISMATCH"
        )
        require(
            review.get("version") == 1
            and review.get("context") == identity_context
            and isinstance(review.get("stages"), dict),
            "S04_DESTROY_PREVIEW_CHANGED",
        )
        approved_stages = review["stages"]

    def review_stage(name, plan):
        identities = plan_delete_identities(plan)
        if approved_stages is not None:
            require_plan(
                approved_stages.get(name) == identities, "S04_DESTROY_PREVIEW_CHANGED"
            )
        else:
            planned[name] = identities

    declared = []
    for name, dependency, _ in V2_STAGES if version == 2 else V1_STAGES:
        stage = {
            "name": name,
            "terraform": StageTerraform(
                tf,
                directory,
                name,
                cloud.account,
                review=review_stage if authorize is None or args.yes else None,
            ),
            "created": sorted(a for a in created if stage_of(a, version) == name),
            "declared": sorted(a for a in managed if stage_of(a, version) == name),
        }
        if dependency:
            stage["dependency"] = True
        declared.append(stage)
    declared[-1]["referenced"] = sorted(refs)
    receipts = directory / "destroy-receipts"
    require(not receipts.is_symlink(), "S04_DESTROY_RECEIPT_DIRECTORY")
    receipts.mkdir(mode=0o700, exist_ok=True)
    if args.yes:
        # Catch stale later-stage identities before executing any stage. The
        # actual plans still have to be regenerated and checked after each Apply.
        precheck = run_destroy(
            declared,
            receipts_dir=receipts,
            include_dependencies=bool(args.include_dependencies),
        )
        require(
            precheck.get("status") == AWAITING,
            precheck.get("code") or "S04_DESTROY_PREVIEW_CHANGED",
        )
    receipt = run_destroy(
        declared,
        receipts_dir=receipts,
        readback=readback_with(cloud, cfg, ids, tos_client),
        authorize=authorize,
        finish_attempt=finish,
        confirmed=bool(args.yes),
        include_dependencies=bool(args.include_dependencies),
        residuals=RESIDUALS,
    )
    receipt.update(
        scenario=SCENARIO,
        delivery_run=cfg.get("name") or (cfg.get("foundation") or {}).get("name"),
        root=str(ROOTS[version].relative_to(ROOT)),
        references=sorted(
            f"{k.removeprefix('reference.')}={v}" for k, v in refs.items()
        ),
        manual_cleanup=manual_cleanup(receipt),
        observed_at=int(time.time()),
    )
    print(receipt["summary"], file=sys.stderr, flush=True)
    if receipt["status"] == AWAITING:
        review = {"version": 1, "context": identity_context, "stages": planned}
        approval = review_digest(review)
        receipt.update(destroy_review=review, approval_binding=approval)
        write_receipt(directory, receipt, filename="destroy-preview.json")
        print(
            "确认上述删除清单后执行：python3 deploy.py s04 --mode destroy --run-dir <运行目录> "
            f"--yes --plan-approval {approval}"
            + (" --include-dependencies" if args.include_dependencies else ""),
            file=sys.stderr,
            flush=True,
        )
    return receipt


def write_receipt(directory, receipt, *, filename="destroy-receipt.json"):
    path = Path(directory) / filename
    if path.is_symlink():
        raise OSError("destroy receipt is a symlink")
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


def main(args):
    """``delivery.py --mode destroy``: Terraform, plan inputs and read-only cloud setup, then ``run``."""
    import delivery
    from engine.provision.cloud import Cloud
    from engine.errors import Blocked as EngineBlocked

    receipt = {"schema_version": 1, "scenario": SCENARIO, "status": "blocked"}
    directory = delivery.private_directory(args.run_dir)
    tf = None
    try:
        cfg = delivery.read_private(args.config)
        version = cfg.get("schema_version") if isinstance(cfg, dict) else None
        delivery.require(version in ROOTS, "S04_DESTROY_CONFIG_UNSUPPORTED")
        provider = args.provider_bin.resolve()
        delivery.require(
            delivery.digest(provider) == args.provider_sha256,
            "S04_PROVIDER_DIGEST_MISMATCH",
        )
        account = cfg["expected_account_id"]
        cloud = Cloud({"region": cfg["region"]}, account, os.environ)
        tf = delivery.Terraform(
            args.terraform, directory, provider, root=ROOTS[version]
        )
        tf.run(["init", "-backend=false", "-input=false", "-lockfile=readonly"])
        grant_cfg, tos_client = cfg, None
        if version == 2:
            import customer_foundation

            inputs = (
                delivery.read_private(directory / "inputs.tfvars.json")
                if (directory / "inputs.tfvars.json").is_file()
                else {}
            )
            # The deployment bound its scope to the validated config plus the role supplement.
            grant_cfg = {
                **customer_foundation.validate(cfg),
                "runtime_role_policy_document": inputs.get(
                    "runtime_role_policy_document"
                ),
            }
            from engine.build.cloud_build import tos_client as build_tos_client

            tos_client = build_tos_client(cfg["region"], os.environ)
            tf.env.update(S04_EXPECTED_ACCOUNT_ID=account)
        grant = None if args.yes else delivery.scope_grant(args, grant_cfg, directory)
        receipt = run(
            args, directory, cfg, tf, cloud, tos_client=tos_client, grant=grant
        )
    except (
        Exception
    ) as exc:  # SDK or Terraform text may hold credentials: keep only a stable code
        code = str(exc) if isinstance(exc, (RuntimeError, EngineBlocked)) else ""
        receipt.update(
            code=code
            if re.fullmatch(r"[A-Z][A-Z0-9_]{2,80}", code)
            else "S04_DESTROY_FAILED"
        )
    finally:
        if tf is not None:
            tf.env.pop("S04_EXPECTED_ACCOUNT_ID", None)
    path = write_receipt(directory, receipt)
    print(
        json.dumps(
            {
                "schema_version": 1,
                "scenario": SCENARIO,
                "status": receipt["status"],
                "code": receipt.get("code"),
                "approval_binding": receipt.get("approval_binding"),
                "report": str(path),
            }
        ),
        flush=True,
    )
    return 0 if receipt["status"] in OK else 2
