"""Shared S01/S02 Terraform phase for missing cloud-build dependencies."""

import json
import os
from pathlib import Path
import re
import tempfile
import uuid

from engine.build.cloud_build import (
    BuildBlocked,
    compatible_pipeline,
    cp_rows,
    tos_client,
)
from engine.errors import Blocked, CREDENTIALS, digest, require

ROOT = Path(__file__).resolve().parents[2] / "modules/build-dependencies"
ADDRESSES = {
    "volcenginecc_tos_bucket.build[0]",
    "volcenginecc_cp_workspace.build[0]",
    "volcenginecc_cp_pipeline.build[0]",
}


def inventory(
    api,
    region,
    env,
    *,
    bucket=None,
    workspace_id=None,
    pipeline_id=None,
    explicit_only=False,
):
    """Check supplied references; only legacy callers discover unspecified resources."""
    require(not pipeline_id or workspace_id, "CP_REFERENCE_PAIR_REQUIRED")
    chosen = None
    if bucket or not explicit_only:
        client = tos_client(region, env)
        try:
            rows = client.list_buckets().buckets
            require(isinstance(rows, list), "BUILD_TOS_INVENTORY_INVALID")
            names = sorted(
                row.name
                for row in rows
                if row.location == region and (not bucket or row.name == bucket)
            )
            require(not bucket or names, "BUILD_SELECTED_BUCKET_NOT_FOUND")
            chosen = names[0] if names else None
            if chosen:
                client.head_bucket(chosen)
        finally:
            client.close()
    result = dict(tos_bucket=chosen, cp_workspace_id=None, cp_pipeline_id=None)
    if explicit_only and not workspace_id:
        return result
    filters = {"Ids": [workspace_id]} if workspace_id else {}
    found_workspace = False
    for workspace in cp_rows(api, "ListWorkspaces", Filter=filters):
        if workspace_id and workspace["Id"] != workspace_id:
            continue
        found_workspace = True
        wid = workspace["Id"]
        if result["cp_workspace_id"] is None:
            result["cp_workspace_id"] = wid
        if explicit_only and not pipeline_id:
            return result
        args = {"Filter": {"Ids": [pipeline_id]}} if pipeline_id else {"Filter": {}}
        for row in cp_rows(api, "ListPipelines", WorkspaceId=wid, **args):
            if (not pipeline_id or row["Id"] == pipeline_id) and compatible_pipeline(
                row
            ):
                return dict(result, cp_workspace_id=wid, cp_pipeline_id=row["Id"])
    require(not workspace_id or found_workspace, "BUILD_SELECTED_WORKSPACE_NOT_FOUND")
    require(not pipeline_id, "BUILD_SELECTED_PIPELINE_INCOMPATIBLE_OR_MISSING")
    return result


def approvals(values):
    result = {}
    for value in values or []:
        phase, separator, sha = value.partition("=")
        require(
            separator
            and phase in ("build-dependencies", "bootstrap", "image", "runtime")
            and re.fullmatch("[a-f0-9]{64}", sha)
            and phase not in result,
            "DEPLOY_PLAN_APPROVAL_INVALID",
        )
        result[phase] = sha
    return result


def ensure(args, cloud, *, scenario=None, preflight_only=False):
    """Check build parents and optionally create missing ones within the customer scope."""
    from engine.provision.customer import CustomerTerraform, provisioning_receipt, save
    from engine.provision.discovery import private_directory

    directory = private_directory(args.run_dir) / "build-dependencies"
    explicit_only = scenario in ("s01", "s02")
    require(not directory.is_symlink(), "BUILD_DEPENDENCY_DIRECTORY_SYMLINK")
    config_path = directory / "config.json"
    require(not config_path.is_symlink(), "BUILD_DEPENDENCY_CONFIG_SYMLINK")

    def read_references(inputs):
        try:
            return inventory(
                cloud.api,
                args.region,
                cloud.env if hasattr(cloud, "env") else os.environ,
                bucket=inputs["tos_bucket"],
                workspace_id=inputs["cp_workspace_id"],
                pipeline_id=inputs["cp_pipeline_id"],
                explicit_only=explicit_only,
            )
        except BuildBlocked as exc:
            raise Blocked(str(exc)) from None

    reference_keys = ("tos_bucket", "cp_workspace_id", "cp_pipeline_id")
    provenance = directory / "provisioning.json"
    require(not provenance.is_symlink(), "PROVISIONING_RECEIPT_SYMLINK")
    if config_path.exists():
        cfg = json.loads(config_path.read_text())
        require(
            cfg["account_id"] == args.account_id and cfg["region"] == args.region,
            "BUILD_DEPENDENCY_TARGET_CHANGED",
        )
        if getattr(args, "build_create_only", False):
            require(
                cfg["delivery_run"] == getattr(args, "build_run_name", None)
                and not any(cfg[name] for name in reference_keys),
                "BUILD_CREATE_ONLY_SAVED_REFERENCE_CONFLICT",
            )
        for name in reference_keys:
            supplied = getattr(args, name, None)
            require(
                supplied == cfg[name] or (not explicit_only and supplied is None),
                "BUILD_DEPENDENCY_INPUT_CHANGED",
            )
        if (
            not explicit_only
            and cfg["cp_pipeline_id"] is None
            and cfg["cp_workspace_id"] is not None
            and (directory / "terraform.tfstate").exists()
            and not provenance.exists()
            and not getattr(args, "cp_workspace_id", None)
        ):
            # A discovery repair may reveal a previously omitted compatible
            # reference. Never rewrite the frozen Terraform inputs or receipts.
            refs = read_references({**cfg, "cp_workspace_id": None})
            if all(refs.values()):
                from engine.provision.authorization import ScopeAuthorization

                attempts = [
                    ScopeAuthorization.record(p)
                    for p in directory.glob("customer-attempt-*.json")
                ]
                require(
                    attempts
                    and all(
                        p.get("status") == "failed_requires_new_plan" for p in attempts
                    ),
                    "BUILD_REFERENCE_RECOVERY_ATTEMPT_UNKNOWN",
                )
                tf = CustomerTerraform(
                    directory,
                    args.provider_bin.resolve(),
                    args.provider_sha256,
                    cfg,
                    args.terraform,
                    root=ROOT,
                )
                managed = (
                    tf.call(["state", "list", f"-state={tf.state}"])
                    .stdout.decode()
                    .splitlines()
                    if tf.state.exists()
                    else []
                )
                require(not managed, "BUILD_REFERENCE_RECOVERY_HAS_MANAGED_RESOURCES")
                suffix = (
                    cfg["delivery_run"]
                    if len(cfg["delivery_run"]) <= 26
                    else (
                        cfg["delivery_run"][:15]
                        + "-"
                        + digest(cfg["delivery_run"].encode())[:10]
                    )
                )
                absent = list(
                    cp_rows(
                        cloud.api,
                        "ListPipelines",
                        WorkspaceId=cfg["cp_workspace_id"],
                        Filter={"Name": "agentkit-cli-build-" + suffix},
                    )
                )
                require(not absent, "BUILD_REFERENCE_RECOVERY_CREATE_OUTCOME_UNKNOWN")
                save(
                    directory / "reference-recovery.json",
                    {
                        "schema_version": 1,
                        "source": "complete-independent-inventory",
                        "original_config_sha256": digest(config_path.read_bytes()),
                        "managed_resources": [],
                        "original_pipeline_absent": True,
                        "references": refs,
                    },
                    [os.environ.get(key) for key in CREDENTIALS],
                )
                return refs
        if preflight_only:
            read_references(cfg)
    else:
        refs = read_references(
            {name: getattr(args, name, None) for name in reference_keys}
        )
        create_only = getattr(args, "build_create_only", False)
        if create_only:
            require(
                not any(getattr(args, name, None) for name in reference_keys),
                "BUILD_CREATE_ONLY_REFERENCE_CONFLICT",
            )
            require(
                re.fullmatch(
                    r"s06-new-[a-z0-9-]{4,22}", getattr(args, "build_run_name", "")
                ),
                "BUILD_CREATE_ONLY_RUN_NAME_INVALID",
            )
            refs = dict.fromkeys(reference_keys)
        if all(refs.values()):
            return refs
        # Caller identity is read independently; never assume the supplied AK is root.
        import volcenginesdksts as sts
        from engine.provision.cloud import TIMEOUT, cloud_call

        identity = cloud_call(
            "STS_ACCOUNT",
            sts.STSApi(cloud.api).get_caller_identity,
            sts.GetCallerIdentityRequest(),
            **TIMEOUT,
        )
        require(str(identity.account_id) == args.account_id, "STS_ACCOUNT_MISMATCH")
        identity_type = getattr(identity, "identity_type", None)
        user_id = (
            "0"
            if identity_type == "Account" or refs["cp_workspace_id"] is not None
            else getattr(identity, "identity_id", None)
        )
        require(
            (
                refs["cp_workspace_id"] is not None
                or identity_type in ("Account", "User")
            )
            and user_id is not None
            and re.fullmatch(r"(0|[1-9][0-9]{0,17})", str(user_id)),
            "BUILD_EXECUTION_USER_ID_REQUIRED",
        )
        cfg = dict(
            refs,
            region=args.region,
            account_id=args.account_id,
            user_id=str(user_id),
            delivery_run=args.build_run_name
            if getattr(args, "build_run_name", "").startswith("s06-new-")
            else "build-" + uuid.uuid4().hex[:20],
        )
        directory = private_directory(directory)
        save(config_path, cfg, [os.environ.get(key) for key in CREDENTIALS])
    directory = private_directory(directory)
    require(
        getattr(args, "provider_bin", None) and getattr(args, "provider_sha256", None),
        "PROVIDER_OVERRIDE_PAIR_REQUIRED",
    )
    # count=0 does not hide unsupported resource types from Terraform validate.
    # Keep the original creation root only when a CP parent really is missing.
    root = (
        ROOT / "references"
        if cfg["cp_workspace_id"] is not None and cfg["cp_pipeline_id"] is not None
        else ROOT
    )
    # Reject an old package before binding the durable run to its binary path.
    # The customer can then supply a compatible candidate in the same run directory.
    with tempfile.TemporaryDirectory(prefix=".provider-probe-", dir=directory) as probe:
        candidate = CustomerTerraform(
            Path(probe),
            args.provider_bin.resolve(),
            args.provider_sha256,
            cfg,
            args.terraform,
            root=root,
        )
        candidate.call(["init", "-backend=false", "-input=false", "-lockfile=readonly"])
        schema = json.loads(candidate.call(["providers", "schema", "-json"]).stdout)
        resources = schema["provider_schemas"][
            "registry.terraform.io/volcengine/volcenginecc"
        ]["resource_schemas"]
        # Existing Code Pipeline parents are never written. A missing parent
        # still needs a Provider resource, even when TOS alone is supported.
        required = {
            name
            for name, key in (
                ("volcenginecc_tos_bucket", "tos_bucket"),
                ("volcenginecc_cp_workspace", "cp_workspace_id"),
                ("volcenginecc_cp_pipeline", "cp_pipeline_id"),
            )
            if cfg[key] is None
        }
        require(
            required <= set(resources), "BUILD_DEPENDENCY_PROVIDER_EXTENSION_REQUIRED"
        )
    if preflight_only:
        return None
    tf = CustomerTerraform(
        directory,
        args.provider_bin.resolve(),
        args.provider_sha256,
        cfg,
        args.terraform,
        root=root,
    )
    tf.expected_account_id = args.account_id
    tf.budget_cny = getattr(args, "budget_cny", None)
    mode = getattr(args, "mode", getattr(args, "action", "deploy"))
    apply = mode == "deploy"
    from engine.provision.authorization import scope_authorization

    tf.authorization = (
        scope_authorization(tf, args.account_id, scenario) if apply else None
    )
    if tf.authorization and tf.budget_cny is None:
        tf.budget_cny = tf.authorization.policy["budget_cny"]
    tf.approvals = approvals(getattr(args, "plan_approval", []))
    tf.init()
    existing = tf.state.exists()
    if existing:
        provisioning_receipt(tf)
    if apply:
        from engine.provision.authorization import valid_budget

        require(valid_budget(tf.budget_cny), "CUSTOMER_BUDGET_REQUIRED")
    allowed = {
        address
        for address, key in (
            ("volcenginecc_tos_bucket.build[0]", "tos_bucket"),
            ("volcenginecc_cp_workspace.build[0]", "cp_workspace_id"),
            ("volcenginecc_cp_pipeline.build[0]", "cp_pipeline_id"),
        )
        if cfg[key] is None
    }

    def account_check():
        cloud.account()
        if cfg["cp_workspace_id"] is None:
            import volcenginesdksts as sts
            from engine.provision.cloud import TIMEOUT, cloud_call

            identity = cloud_call(
                "STS_ACCOUNT",
                sts.STSApi(cloud.api).get_caller_identity,
                sts.GetCallerIdentityRequest(),
                **TIMEOUT,
            )
            user = "0" if identity.identity_type == "Account" else identity.identity_id
            require(
                str(identity.account_id) == cfg["account_id"]
                and identity.identity_type in ("Account", "User")
                and str(user) == cfg["user_id"],
                "BUILD_EXECUTION_USER_CHANGED",
            )

    if not existing or scenario not in ("s01", "s02"):
        tf.phase("build-dependencies", allowed, account_check, apply=apply)
        provisioning_receipt(tf, record_phase="build-dependencies")
    values = tf.outputs()
    refs = {
        key: values.get(key)
        for key in ("tos_bucket", "cp_workspace_id", "cp_pipeline_id")
    }
    require(
        all(isinstance(value, str) and value for value in refs.values()),
        "BUILD_DEPENDENCIES_NOT_CREATED",
    )
    from engine.build.cloud_build import check_dependencies

    try:
        check_dependencies(
            cloud.api,
            args.region,
            tf.env,
            refs,
            owned_bucket_account=cfg["account_id"]
            if cfg["tos_bucket"] is None
            else None,
        )
    except BuildBlocked as exc:
        raise Blocked(str(exc)) from None
    tf.phase(
        "build-dependencies-drift",
        set(),
        account_check,
        apply=False,
        require_no_changes=True,
    )
    save(
        directory / "references.json",
        dict(
            schema_version=1,
            **refs,
            created=values["created"],
            convergence="no-changes",
        ),
        tf.secrets,
    )
    return refs
