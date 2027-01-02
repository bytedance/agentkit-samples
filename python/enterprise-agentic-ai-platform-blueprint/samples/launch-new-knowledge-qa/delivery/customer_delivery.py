"""One saved Terraform plan for S04 dependencies, login client and two Runtimes."""

from copy import copy
import json
import os
from pathlib import Path
import shutil
from urllib.parse import urlsplit

import delivery
import customer_foundation as foundation
from engine.source_files import engine_sources

ROOT = delivery.ROOT
DELIVERY = ROOT / "delivery"
TF_ROOT = ROOT / "terraform/customer"


def identity_read(cloud, action, body, *, allow_missing_client=False):
    from engine.provision.cloud import cloud_call, TIMEOUT
    from volcenginesdkcore.rest import ApiException

    delivery.require(
        action in {"GetUserPool", "GetUserPoolClient", "GetUser"}
        and (not allow_missing_client or action == "GetUserPoolClient"),
        "S04_IDENTITY_READ_ACTION",
    )

    def fetch():
        try:
            return cloud.api.call_api(
                f"/{action}/2025-10-30/id/post/application_json/",
                "POST",
                {},
                [],
                {"Accept": "application/json", "Content-Type": "application/json"},
                body=body,
                response_type="object",
                auth_settings=["volcengineSign"],
                _return_http_data_only=False,
                **TIMEOUT,
            )
        except ApiException as exc:
            if allow_missing_client and exc.status == 404:
                try:
                    meta = json.loads(exc.body)["ResponseMetadata"]
                    if meta["Error"]["Code"] == "NotFound":
                        from engine.errors import emit_diagnostic
                        from hosted_verify import RECEIPT

                        rid = meta.get("RequestId")
                        emit_diagnostic(
                            "s04_identity_client_absent",
                            operation=action,
                            http=404,
                            request_id=rid
                            if isinstance(rid, str) and RECEIPT.fullmatch(rid)
                            else None,
                        )
                        return None, 404, {}
                except (KeyError, TypeError, ValueError):
                    pass
            raise

    result, status, _ = cloud_call("S04_IDENTITY_READ", fetch)
    if allow_missing_client and status == 404 and result is None:
        return None
    delivery.require(
        status == 200 and isinstance(result, dict), "S04_IDENTITY_READ_FAILED"
    )
    # SDK call_api returns the result body, as it does for AgentKit.
    return result


def read_identity(cloud, cfg):
    refs = cfg["references"]["identity"]
    uid = refs["pool_uid"]
    pool = identity_read(cloud, "GetUserPool", {"UserPoolUid": uid})
    sign_in = pool.get("SignInAttributes")
    delivery.require(
        pool.get("Uid") == uid
        and pool.get("Enabled") is True
        and pool.get("PasswordSignInEnabled") is True
        and isinstance(sign_in, list)
        and "preferred_username" in sign_in,
        "S04_CUSTOMER_POOL_READBACK",
    )
    issuer = delivery.identity_url(pool.get("IssuerUrl"))
    discovery = delivery.identity_url(pool.get("DiscoveryUrl"), urlsplit(issuer).netloc)
    users, usernames = {}, {}
    for n in ("a", "b"):
        user_uid = refs[f"user_{n}_uid"]
        user = identity_read(
            cloud, "GetUser", {"UserPoolUid": uid, "UserUid": user_uid}
        )
        sub, username = user.get("Sub"), user.get("PreferredUsername")
        delivery.require(
            user.get("Uid") == user_uid
            and user.get("UserState") == "CONFIRMED"
            and isinstance(sub, str)
            and sub
            and isinstance(username, str)
            and username,
            "S04_CUSTOMER_USER_READBACK",
        )
        users[n], usernames[n] = {"id": user_uid, "sub": sub}, username
    delivery.require(
        users["a"]["sub"] != users["b"]["sub"]
        and usernames["a"].casefold() != usernames["b"].casefold(),
        "S04_CUSTOMER_USER_READBACK",
    )
    return {
        "pool_uid": uid,
        "issuer": issuer,
        "discovery": discovery,
        "users": users,
    }, usernames


def login_passwords():
    from delivery_login import valid_credential

    passwords = {
        n: os.environ.get(f"S04_LOGIN_{n.upper()}_PASSWORD") for n in ("a", "b")
    }
    delivery.require(all(passwords.values()), "S04_CUSTOMER_LOGIN_PASSWORDS_REQUIRED")
    delivery.require(
        all(valid_credential(value) for value in passwords.values()),
        "S04_LOGIN_CREDENTIALS_VALUE",
    )
    return passwords


def openviking_read(cloud, action, body):
    from engine.provision.cloud import cloud_call, TIMEOUT
    import volcenginesdkcore as core

    config = copy(cloud.api.configuration)
    config.host = "vikingdb.cn-beijing.volcengineapi.com"
    api = core.ApiClient(config)
    delivery.require(
        action in {"GetOpenVikingCollection", "ListOpenVikingUser"},
        "S04_OV_READ_ACTION",
    )
    row, status, _ = cloud_call(
        "S04_OV_CONTROL_PLANE_READ",
        api.call_api,
        f"/{action}/2025-06-09/vikingdb/post/application_json/",
        "POST",
        {},
        [],
        {"Accept": "application/json", "Content-Type": "application/json"},
        body=body,
        response_type="object",
        auth_settings=["volcengineSign"],
        _return_http_data_only=False,
        **TIMEOUT,
    )
    delivery.require(
        status == 200 and isinstance(row, dict), "S04_OV_CONTROL_PLANE_READ"
    )
    return row


def read_collection(cloud, collection_id):
    row = openviking_read(
        cloud, "GetOpenVikingCollection", {"ResourceID": collection_id}
    )
    delivery.require(
        row.get("ResourceID") == collection_id and row.get("Status") == "READY",
        "S04_OV_COLLECTION_NOT_READY",
    )


def read_data_user(cloud, settings):
    for page in range(1, 101):
        result = openviking_read(
            cloud,
            "ListOpenVikingUser",
            {
                "ResourceID": settings["collection_id"],
                "OpenVikingAccountID": settings["space_id"],
                "Page": page,
                "Limit": 20,
            },
        )
        rows = result.get("UserList")
        delivery.require(isinstance(rows, list), "S04_OV_USER_LIST")
        matches = [row for row in rows if row.get("UserID") == settings["user_id"]]
        if matches:
            delivery.require(
                len(matches) == 1 and matches[0].get("Role") == "user",
                "S04_OV_NON_ADMIN_USER_REQUIRED",
            )
            return
        if len(rows) < 20:
            break
    raise delivery.Blocked("S04_OV_USER_NOT_FOUND")


def read_secret_version(cloud, cfg):
    from engine.provision.cloud import cloud_call, TIMEOUT
    import volcenginesdkkms as kms

    settings = cfg["openviking"]
    name, version = settings["key_secret_name"], settings["key_version_id"]
    api = kms.KMSApi(cloud.api)
    secret = cloud_call(
        "S04_OV_KMS_SECRET_READ",
        api.describe_secret,
        kms.DescribeSecretRequest(secret_name=name),
        **TIMEOUT,
    ).secret
    delivery.require(
        secret is not None
        and secret.secret_name == name
        and secret.secret_type == "Generic"
        and secret.secret_state == "Enable"
        and secret.trn == foundation.secret_trn(cfg),
        "S04_OV_KMS_SECRET_REFERENCE",
    )
    for page in range(1, 101):
        result = cloud_call(
            "S04_OV_KMS_VERSION_READ",
            api.describe_secret_versions,
            kms.DescribeSecretVersionsRequest(
                secret_name=name, current_page=page, page_size=20
            ),
            **TIMEOUT,
        )
        if any(row.version_id == version for row in (result.secret_versions or [])):
            return
        if len(result.secret_versions or []) < 20:
            break
    raise delivery.Blocked("S04_OV_KMS_VERSION_NOT_FOUND")


def check_secret_value_format(cloud, cfg):
    from engine.provision.cloud import cloud_call, request_id, TIMEOUT
    from engine.errors import emit
    from openviking_client import valid_direct_key
    import volcenginesdkkms as kms

    settings = cfg["openviking"]
    version = settings["key_version_id"]
    row, status, headers = cloud_call(
        "S04_OV_KMS_VALUE_READ",
        kms.KMSApi(cloud.api).get_secret_value_with_http_info,
        kms.GetSecretValueRequest(
            secret_name=settings["key_secret_name"], version_id=version
        ),
        **TIMEOUT,
    )
    delivery.require(
        status == 200 and row is not None and row.version_id == version,
        "S04_OV_KMS_FIXED_VERSION_MISMATCH",
    )
    valid = valid_direct_key(row.secret_value)
    emit(
        "s04_kms_key_format_checked",
        operation="GetSecretValue",
        http=status,
        request_id=request_id(headers or {}),
        status="passed" if valid else "blocked",
    )
    delivery.require(valid, "S04_OV_KMS_KEY_FORMAT")


def check_openviking(cloud, cfg):
    read_collection(cloud, cfg["openviking"]["collection_id"])
    read_data_user(cloud, cfg["openviking"])
    read_secret_version(cloud, cfg)
    check_secret_value_format(cloud, cfg)
    if role_name := cfg["references"].get("runtime_role"):
        from engine.provision.role_permissions import runtime_gap

        delivery.require(
            runtime_gap(
                cloud.api, role_name, required_document=foundation.secret_policy(cfg)
            )
            is None,
            "S04_OV_RUNTIME_ROLE_SECRET_PERMISSION",
        )


def prepare(cloud, cfg):
    """Read-only account, scope, network and collision checks before planning/applying."""
    from engine.provision.cloud import cloud_call, TIMEOUT
    import volcenginesdkvpc as vpc
    import volcenginesdkcr as cr
    import volcenginesdkiam as iam

    cloud.account()
    check_openviking(cloud, cfg)
    refs = cfg["references"]
    network = vpc.VPCApi(cloud.api)
    # The original S04 session module has been verified in this Beijing zone.
    # New account support must still be confirmed by its available-zone response.
    zone = "cn-beijing-a"
    if "network" in refs:
        out = cloud_call(
            "S04_SUBNET_REFERENCE",
            network.describe_subnets,
            vpc.DescribeSubnetsRequest(subnet_ids=[refs["network"]["subnet_id"]]),
            **TIMEOUT,
        )
        delivery.require(
            len(out.subnets or []) == 1
            and out.subnets[0].status == "Available"
            and out.subnets[0].vpc_id == refs["network"]["vpc_id"],
            "S04_CUSTOMER_SUBNET_REFERENCE",
        )
        zone = out.subnets[0].zone_id
    else:
        # DescribeZones belongs to ECS (SDK v1.2.67, GET, 2020-04-01).
        out, status, _ = cloud_call(
            "S04_AVAILABLE_ZONES",
            cloud.api.call_api,
            "/DescribeZones/2020-04-01/ecs/get/application_json/",
            "GET",
            {},
            [],
            {"Accept": "application/json"},
            response_type="object",
            auth_settings=["volcengineSign"],
            _return_http_data_only=False,
            **TIMEOUT,
        )
        delivery.require(
            status == 200 and isinstance(out, dict), "S04_CUSTOMER_AVAILABLE_ZONE"
        )
        candidates = sorted(
            z["ZoneId"]
            for z in out.get("Zones") or []
            if isinstance(z, dict)
            and isinstance(z.get("ZoneId"), str)
            and z["ZoneId"].startswith("cn-beijing-")
        )
        delivery.require(bool(candidates), "S04_CUSTOMER_AVAILABLE_ZONE")
        zone = candidates[0]
    if "session_store_id" in refs:
        obj, status, _ = cloud.agent(
            "GetSessionStore", {"SessionStoreId": refs["session_store_id"]}
        )
        value = obj.get("SessionStore", obj)
        delivery.require(
            status == 200
            and value.get("SessionStoreId") == refs["session_store_id"]
            and value.get("Status") == "Ready",
            "S04_CUSTOMER_REFERENCE_READY",
        )
        delivery.require(
            value.get("VpcId") == refs["network"]["vpc_id"], "S04_CUSTOMER_SESSION_VPC"
        )
    if "runtime_role" in refs:
        from engine.provision.discovery import runtime_trust

        role = cloud_call(
            "S04_ROLE_REFERENCE",
            iam.IAMApi(cloud.api).get_role,
            iam.GetRoleRequest(role_name=refs["runtime_role"]),
            **TIMEOUT,
        ).role
        delivery.require(
            role.role_name == refs["runtime_role"]
            and runtime_trust(role.trust_policy_document),
            "S04_CUSTOMER_ROLE_TRUST",
        )
    registry = refs.get("registry", cfg["name"])
    out = cloud_call(
        "S04_CR_REGISTRY",
        cloud.cr.list_registries,
        cr.ListRegistriesRequest(
            page_number=1,
            page_size=100,
            filter=cr.FilterForListRegistriesInput(names=[registry]),
        ),
        **TIMEOUT,
    )
    rows = [r for r in out.items or [] if r.name == registry]
    delivery.require(
        len(rows) == (1 if "registry" in refs else 0), "S04_CUSTOMER_REGISTRY_COLLISION"
    )
    if "registry" in refs:
        namespace = refs.get("namespace", cfg["name"])
        out = cloud_call(
            "S04_CR_NAMESPACE",
            cloud.cr.list_namespaces,
            cr.ListNamespacesRequest(
                registry=registry,
                page_number=1,
                page_size=100,
                filter=cr.FilterForListNamespacesInput(names=[namespace]),
            ),
            **TIMEOUT,
        )
        rows = [r for r in out.items or [] if r.name == namespace]
        delivery.require(
            len(rows) == (1 if "namespace" in refs else 0),
            "S04_CUSTOMER_NAMESPACE_COLLISION",
        )
        out = cloud_call(
            "S04_CR_REPOSITORY",
            cloud.cr.list_repositories,
            cr.ListRepositoriesRequest(
                registry=registry,
                page_number=1,
                page_size=100,
                filter=cr.FilterForListRepositoriesInput(
                    names=[cfg["name"]], namespaces=[namespace]
                ),
            ),
            **TIMEOUT,
        )
        delivery.require(not out.items, "S04_CUSTOMER_REPOSITORY_COLLISION")
    identity, _ = read_identity(cloud, cfg)
    runtime_rows = [
        {
            "type": "volcenginecc_agentkit_runtime",
            "change": {"after": {"name": cfg["name"] + "-" + n}, "before": None},
        }
        for n in ("writer", "reader")
    ]
    delivery.ownership(cloud, runtime_rows)
    return zone, identity


def execute(args, report):
    from engine.provision.cloud import Cloud
    import image_build

    cfg = foundation.validate(delivery.read_private(args.config))
    directory = delivery.private_directory(args.run_dir)
    delivery.require(
        args.login == "browser-auto", "S04_CUSTOMER_AUTOMATIC_LOGIN_REQUIRED"
    )
    provider = args.provider_bin.resolve()
    delivery.require(
        delivery.digest(provider) == args.provider_sha256,
        "S04_PROVIDER_DIGEST_MISMATCH",
    )
    cloud = Cloud({"region": cfg["region"]}, cfg["expected_account_id"], os.environ)
    tf = delivery.Terraform(args.terraform, directory, provider, root=TF_ROOT)
    version = json.loads(tf.run(["version", "-json"]).stdout)["terraform_version"]
    delivery.require(
        __import__("re").fullmatch(r"1\.11\.[0-9]+", version), "S04_TERRAFORM_VERSION"
    )
    tf.run(["init", "-backend=false", "-input=false", "-lockfile=readonly"])
    from engine.bootstrap.provider_package import RELEASE

    if RELEASE["distribution"] == "terraform-registry":
        from engine.bootstrap.official_provider import require_supported_root

        schema = json.loads(tf.run(["providers", "schema", "-json"]).stdout)
        require_supported_root(TF_ROOT, schema=schema)
    schema = json.loads(tf.run(["providers", "schema", "-json"]).stdout)
    resources = schema["provider_schemas"][
        "registry.terraform.io/volcengine/volcenginecc"
    ]["resource_schemas"]
    report["provider_missing_resources"] = sorted(
        set(foundation.SCHEMAS) - set(resources)
    )
    foundation.check_schema(resources)
    tf.run(["validate", "-json"])
    report.update(provider_schema="verified", terraform_validate="passed")
    state = directory / "terraform.tfstate"
    if state.exists():
        foundation.check_build_ownership(
            tf.run(["state", "list", "-state=" + str(state)])
            .stdout.decode()
            .splitlines()
        )
    if args.mode == "verify":
        verify_existing(tf, cloud, cfg, directory, report)
        return
    zone, identity = prepare(cloud, cfg)
    from engine.provision.role_permissions import runtime_gap, check_before_bootstrap

    role_name = cfg["references"].get("runtime_role")
    supplement = None
    inputs_path = directory / "inputs.tfvars.json"
    if role_name:
        gap = runtime_gap(cloud.api, role_name)
        # Keep the delivery-owned policy in the declaration after it fills the gap.
        if inputs_path.exists():
            previous = delivery.read_private(inputs_path)
            delivery.require(
                previous.get("account_id") == cfg["expected_account_id"]
                and previous.get("references", {}).get("runtime_role") == role_name,
                "S04_CUSTOMER_ROLE_INPUT_CHANGED",
            )
            supplement = previous.get("runtime_role_policy_document")
        else:
            supplement = gap
        check_before_bootstrap(
            cloud,
            {
                "runtime_deployment": {"role_name": role_name},
                "runtime_role_policy_document": supplement,
            },
        )
    cfg["runtime_role_policy_document"] = supplement
    cloud_image, cli_binary = image_build.prepare(cloud, cfg, directory, tf.env)
    report.update(
        scope="S04 automatic dependencies and referenced test users; one saved plan",
        preflight={
            "account": "matched",
            "references": "read-only",
            "collision_checks": "passed",
        },
        provider_sha256=args.provider_sha256,
        terraform_version=version,
    )
    delivery.stage_done(report, "preflight")
    if args.mode == "preflight":
        report["status"] = "preflight-passed"
        return
    grant = delivery.scope_grant(args, cfg, directory)
    inputs = {
        "name": cfg["name"],
        "account_id": cfg["expected_account_id"],
        "zone_id": zone,
        "references": {k: v for k, v in cfg["references"].items() if k != "identity"},
        "identity_reference": identity,
        "cloud_image": cloud_image,
        "runtime_role_policy_document": supplement,
        "openviking": cfg["openviking"],
    }
    if args.plan_approval:
        delivery.require(
            delivery.read_private(inputs_path) == inputs, "S04_CUSTOMER_INPUT_CHANGED"
        )
    else:
        delivery.write_json(inputs_path, inputs)
    tf.env["S04_EXPECTED_ACCOUNT_ID"] = cfg["expected_account_id"]
    saved = directory / "delivery.tfplan"
    if not args.plan_approval:
        tf.plan(saved)
    delivery.require(saved.is_file(), "S04_SAVED_PLAN_REQUIRED")
    obj = json.loads(tf.run(["show", "-json", str(saved)]).stdout)
    rows = foundation.check_actions(obj, cfg, cloud_image)
    planned_inputs = {k: obj["variables"][k]["value"] for k in inputs}
    planned_inputs["references"] = {
        k: v for k, v in planned_inputs["references"].items() if v is not None
    }
    delivery.require(planned_inputs == inputs, "S04_CUSTOMER_PLAN_INPUTS")
    paths = [
        args.config.resolve(),
        provider,
        Path(args.terraform).resolve()
        if Path(args.terraform).is_file()
        else Path(shutil.which(args.terraform)),
        inputs_path,
        saved,
        ROOT / "deploy.py",
        DELIVERY / "delivery.py",
        DELIVERY / "customer_delivery.py",
        DELIVERY / "customer_foundation.py",
        DELIVERY / "delivery_login.py",
        DELIVERY / "hosted_verify.py",
        DELIVERY / "openviking_verify.py",
        DELIVERY / "provider_package.py",
        *engine_sources(ROOT.parents[1]),
        ROOT.parents[1] / "engine/requirements.txt",
        DELIVERY / "requirements-delivery.txt",
        *[delivery.RUNTIME / p for p in delivery.FILES],
        ROOT.parents[1] / "engine/verify/oidc.py",
        *sorted(TF_ROOT.glob("*.tf")),
        TF_ROOT / "publish_image.py",
        TF_ROOT / ".terraform.lock.hcl",
        ROOT / "terraform/hosted-runtime/publish_image.py",
        *image_build.binding_paths(cli_binary),
    ]
    paths.append(directory / "build-selection.json")
    bound = delivery.binding(paths)
    if args.plan_approval:
        receipt = delivery.read_private(directory / "plan-review.json")
        delivery.require(
            receipt["approval_binding"] == bound, "S04_APPROVAL_BINDING_CHANGED"
        )
    else:
        delivery.write_json(
            directory / "plan-review.json",
            {
                "schema_version": 1,
                "approval_binding": bound,
                "plan_sha256": delivery.digest(saved),
                "provider_sha256": args.provider_sha256,
                "changes": [
                    {"address": r["address"], "actions": r["change"]["actions"]}
                    for r in rows
                ],
                "scope": "Demo, two Shared 2CPU4GB max1 Runtimes; default new dependencies may incur charges",
            },
        )
    report["plan"] = delivery.read_private(directory / "plan-review.json")
    print(
        json.dumps(
            {
                "schema_version": 1,
                "event": "plan_ready",
                "approval_binding": bound,
                "review": str(directory / "plan-review.json"),
            }
        ),
        flush=True,
    )
    if grant is None and not args.plan_approval:
        # One saved plan already covers every S04 v2 resource, so no later-stage addresses are needed.
        delivery.scope_draft(directory, obj, saved, cfg, "customer")
    delivery.stage_done(report, "plan")
    supplied = delivery.plan_authorization(args, grant, bound)
    if supplied is None:
        report.update(status="awaiting-plan-approval")
        return
    # All newly created names must still be absent; every reference must still match.
    passwords = login_passwords()
    delivery.require(
        prepare(cloud, cfg) == (zone, identity), "S04_CUSTOMER_PLAN_REFERENCES_CHANGED"
    )
    if role_name:
        check_before_bootstrap(
            cloud,
            {
                "runtime_deployment": {"role_name": role_name},
                "runtime_role_policy_document": supplement,
            },
        )
    delivery.require(
        image_build.prepare(cloud, cfg, directory, tf.env)[0] == cloud_image,
        "S04_CLOUD_BUILD_REFERENCE_CHANGED",
    )
    delivery.approve(bound, paths, supplied, directory)
    attempt = (
        delivery.consume_scope(grant, obj, saved, "delivery")
        if grant and any(row["change"]["actions"] != ["no-op"] for row in rows)
        else None
    )
    try:
        tf.run(
            [
                "apply",
                "-input=false",
                "-state=" + str(directory / "terraform.tfstate"),
                str(saved),
            ]
        )
    except BaseException as exc:
        if attempt:
            from engine.provision.authorization import finish_attempt

            finish_attempt(
                attempt,
                "interrupted_requires_reconciliation"
                if isinstance(exc, (KeyboardInterrupt, SystemExit))
                else "failed_requires_new_plan",
            )
        raise
    else:
        if attempt:
            from engine.provision.authorization import finish_attempt

            finish_attempt(attempt, "applied")
    delivery.stage_done(report, "apply")
    finish(tf, cloud, cfg, directory, report, passwords, identity)


def verify_existing(tf, cloud, cfg, directory, report):
    """Retry acceptance on a converged customer run without collision checks or resource writes."""
    inputs_path = directory / "inputs.tfvars.json"
    delivery.require(inputs_path.is_file(), "S04_CUSTOMER_VERIFY_RUN_INCOMPLETE")
    passwords = login_passwords()
    inputs = delivery.read_private(inputs_path)
    cloud.account()
    identity, _ = read_identity(cloud, cfg)
    delivery.require(
        inputs.get("name") == cfg["name"]
        and inputs.get("account_id") == cfg["expected_account_id"]
        and inputs.get("references")
        == {k: v for k, v in cfg["references"].items() if k != "identity"}
        and inputs.get("identity_reference") == identity
        and inputs.get("openviking") == cfg["openviking"],
        "S04_CUSTOMER_VERIFY_INPUT_CHANGED",
    )
    check_openviking(cloud, cfg)
    tf.env["S04_EXPECTED_ACCOUNT_ID"] = cfg["expected_account_id"]
    report.update(
        scope="S04 existing customer delivery read-only acceptance retry",
        preflight={"account": "matched", "references": "read-only"},
    )
    delivery.stage_done(report, "preflight")
    try:
        finish(
            tf,
            cloud,
            cfg,
            directory,
            report,
            passwords,
            identity,
            variables=inputs_path,
        )
    finally:
        tf.env.pop("S04_EXPECTED_ACCOUNT_ID", None)
        passwords.clear()


def finish(
    tf,
    cloud,
    cfg,
    directory,
    report,
    passwords,
    expected_identity,
    *,
    variables=None,
    image_receipt=None,
):
    """Verify the applied delivery using its exact inputs and cloud-build receipt."""
    import image_build
    import volcenginesdkcr as cr
    from engine.provision.cloud import cloud_call, TIMEOUT

    output = json.loads(
        tf.run(
            [
                "output",
                "-json",
                "-state=" + str(directory / "terraform.tfstate"),
                "delivery_config",
            ]
        ).stdout
    )
    resolved = {
        **cfg,
        "foundation": output["foundation"],
        "identity": output["identity"],
    }
    identity = resolved["identity"]
    issuer = delivery.identity_url(identity["issuer"])
    delivery.identity_url(identity["discovery"], urlsplit(issuer).netloc)
    current, usernames = read_identity(cloud, cfg)
    delivery.require(
        current == expected_identity
        and output["user_pool_uid"] == current["pool_uid"]
        and output["users"] == current["users"]
        and identity["issuer"] == current["issuer"]
        and identity["discovery"] == current["discovery"]
        and identity["allowed_subject"] == current["users"]["a"]["sub"],
        "S04_CUSTOMER_USER_READBACK",
    )
    delivery.write_json(directory / "resolved-config.json", resolved)
    targets = json.loads(
        tf.run(
            [
                "output",
                "-json",
                "-state=" + str(directory / "terraform.tfstate"),
                "runtimes",
            ]
        ).stdout
    )
    delivery.write_json(directory / "runtimes.json", targets)
    if variables is None:
        convergence = tf.plan(directory / "convergence.tfplan")
    else:
        convergence = tf.run(
            [
                "plan",
                "-detailed-exitcode",
                "-input=false",
                "-state=" + str(directory / "terraform.tfstate"),
                "-var-file=" + str(variables),
                "-out=" + str(directory / "convergence.tfplan"),
            ],
            allowed=(0, 2),
        )
    delivery.require(convergence.returncode == 0, "S04_PLAN_NOT_CONVERGED")
    report["convergence_plan"] = delivery.convergence_summary(
        directory / "convergence.tfplan"
    )
    build_output = json.loads(
        tf.run(
            [
                "output",
                "-json",
                "-state=" + str(directory / "terraform.tfstate"),
                "build_dependencies",
            ]
        ).stdout
    )
    from engine.build.cloud_build import check_dependencies

    check_dependencies(cloud.api, cfg["region"], tf.env, build_output)
    report["build_dependencies"] = build_output
    f, identity = resolved["foundation"], resolved["identity"]
    host, namespace, repository = f["image_repository"].split("/")
    image = {
        "registry": host.removesuffix("-cn-beijing.cr.volces.com"),
        "namespace": namespace,
        "repository": repository,
    }
    cloud.config["runtime_image_build"] = image
    report["dependencyReadback"] = delivery.preflight(cloud, resolved)
    from engine.provision.role_permissions import runtime_gap

    delivery.require(
        runtime_gap(cloud.api, f["runtime_role"]) is None
        and runtime_gap(
            cloud.api,
            f["runtime_role"],
            required_document=foundation.secret_policy(cfg),
        )
        is None,
        "S04_RUNTIME_ROLE_PERMISSION_NOT_VERIFIED",
    )
    detail = identity_read(
        cloud,
        "GetUserPoolClient",
        {"UserPoolUid": output["user_pool_uid"], "ClientUid": identity["client_id"]},
    )
    delivery.require(
        detail.get("Uid") == identity["client_id"]
        and detail.get("Name") == cfg["name"] + "-login"
        and detail.get("ClientType") == "WEB_APPLICATION"
        and detail.get("AllowedCallbackUrls") == [foundation.CALLBACK]
        and isinstance(detail.get("ClientSecret"), str)
        and detail["ClientSecret"],
        "S04_CUSTOMER_CLIENT_READBACK",
    )
    fingerprint, tag, image_digest = image_build.image(
        f["image_repository"], directory, image_receipt
    )
    tags = cloud_call(
        "S04_IMAGE_READ",
        cloud.cr.list_tags,
        cr.ListTagsRequest(
            registry=image["registry"],
            namespace=namespace,
            repository=repository,
            page_number=1,
            page_size=10,
            filter=cr.FilterForListTagsInput(names=[tag.rsplit(":", 1)[1]]),
        ),
        **TIMEOUT,
    )
    found = [t for t in tags.items or [] if t.name == tag.rsplit(":", 1)[1]]
    delivery.require(
        len(found) == 1 and found[0].digest == image_digest, "S04_IMAGE_DIGEST_MISSING"
    )
    cloud.image(tag, f["image_repository"] + "@" + found[0].digest)
    report.update(
        provisionedBy="terraform",
        convergence="zero-changes",
        image={
            "digest": found[0].digest,
            "platform": "linux/amd64",
            "source_sha256": fingerprint,
            "source": "agentkit-release-build",
            "cli_version": image_build.publisher.shared.VERSION,
        },
    )
    keys = {
        "S04_LOGIN_CLIENT_SECRET": detail["ClientSecret"],
        **{"S04_LOGIN_" + n.upper() + "_USERNAME": usernames[n] for n in ("a", "b")},
        **{"S04_LOGIN_" + n.upper() + "_PASSWORD": passwords[n] for n in ("a", "b")},
    }
    old = {k: v for k, v in os.environ.items() if k.startswith("S04_LOGIN_")}
    tokens = {}
    try:
        for k in old:
            os.environ.pop(k)
        os.environ.update(keys)
        tokens = delivery.fresh_tokens(
            identity, "browser-auto", denied_subject=output["users"]["b"]["sub"]
        )
        from openviking_verify import verify

        expected = {
            "name": f["name"],
            "image_tag": tag,
            "openviking": cfg["openviking"],
            "session_store_id": f["session_store_id"],
            "role_name": f["runtime_role"],
            "identity": identity,
            "runtimes": targets,
        }
        report["acceptance"] = verify(
            cloud,
            expected,
            tokens["a"],
            lambda value: delivery.write_json(directory / "acceptance.json", value),
            denied_token=tokens["b"],
            verify_memory=False,
            evidence_directory=directory,
        )
        delivery.stage_done(report, "acceptance")
        report["status"] = "passed"
    finally:
        for k in keys:
            os.environ.pop(k, None)
        os.environ.update(old)
        keys.clear()
        detail.clear()
        tokens.clear()
        passwords.clear()
