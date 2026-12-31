#!/usr/bin/env python3
"""S01 customer deployment: discover, review saved plans, deploy Demo and hand over."""

import argparse
import json
import os
from pathlib import Path
import re
import sys
import time
import uuid

if __name__ == "__main__":
    os.environ["AGENT_INFRA_SCENARIO"] = "s01"
sys.path.insert(
    1, str(Path(__file__).resolve().parents[3])
)  # repository root: shared `engine` package
from engine.build.cloud_build import BuildBlocked, check_dependencies, install
from engine.provision.customer import (
    CustomerCloud,
    CustomerTerraform,
    probe_deployment_tools,
    implementation_digest as implementation_digest,
    provisioning_receipt,
    save,
)
from engine.provision.discovery import check_provider_schema, private_directory
from engine.errors import Blocked, CREDENTIALS, digest, emit, require
from engine.provision.profile import validate_launch_profile
from engine.provision.terraform import check_consumer_state, check_identity_state
from engine.verify import credential_scan
from engine.bootstrap import readiness
from s01_cloud import verify
from s01_replay import CONSUMER, CR, IMAGE, ROOT, RUNTIME, published_image_reference
import s01_ops

ROLE = "volcenginecc_iam_role.s01[0]"
ROLE_POLICY = "volcenginecc_iam_policy.runtime_supplement[0]"


def require_verified_runtime_image(plan, image_tag):
    changes = [
        row["change"] for row in plan["resource_changes"] if row["address"] == RUNTIME
    ]
    require(len(changes) == 1, "RUNTIME_IMAGE_PLAN_MISMATCH")
    change = changes[0]
    artifact = change.get("after") or {}
    require(
        change["actions"] == ["create"]
        and artifact.get("artifact_type") == "image"
        and artifact.get("artifact_url") == image_tag,
        "RUNTIME_IMAGE_PLAN_MISMATCH",
    )


def reconcile_failed_runtime_outputs(tf, addresses, previous, current):
    # A failed create can materialize outputs without leaving a managed Runtime.
    if RUNTIME in addresses or not isinstance(current, dict):
        return False
    added = current.keys() - previous.keys()
    if (
        not added
        or not added <= {"runtime_image_digest", "runtime_model_envs"}
        or not {"consumer_reference", "runtime_image_tag"} <= previous.keys()
        or any(
            key not in current or current[key] != value
            for key, value in previous.items()
        )
    ):
        return False
    try:
        review_path = tf.run / "runtime-review.json"
        if review_path.is_symlink():
            return False
        review = json.loads(review_path.read_text())
        sha = review.get("plan_sha256")
        inputs = digest(tf.variables.read_bytes())
        if (
            review.get("status") != "failed_requires_new_plan"
            or review.get("changes") != [RUNTIME]
            or review.get("input_sha256") != inputs
            or not isinstance(sha, str)
            or not re.fullmatch("[a-f0-9]{64}", sha)
        ):
            return False
        attempt_path = tf.run / f"customer-attempt-{sha}.json"
        if attempt_path.is_symlink():
            return False
        attempt = json.loads(attempt_path.read_text())
        return all(
            attempt.get(key) == value
            for key, value in {
                "phase": "runtime",
                "status": "failed_requires_new_plan",
                "plan_sha256": sha,
                "input_sha256": inputs,
            }.items()
        )
    except (AttributeError, OSError, ValueError):
        return False


def read_customer_config(path):
    require(not path.is_symlink(), "CONFIG_SYMLINK")
    obj = json.loads(path.read_text())
    return validate_customer_config(obj)


def validate_customer_config(obj):
    from engine.provision.role_permissions import validate_supplement

    validate_launch_profile(obj, "s01")
    validate_supplement(obj["terraform"])
    return obj


def discover(args, cloud_factory=CustomerCloud):
    require(
        isinstance(args.account_id, str)
        and re.fullmatch(r"[0-9]{5,20}", args.account_id),
        "ACCOUNT_ID_FORMAT",
    )
    require(
        isinstance(args.region, str)
        and re.fullmatch(r"[a-z]{2}-[a-z0-9]+(-[a-z0-9]+)*", args.region),
        "REGION_FORMAT",
    )
    directory = private_directory(args.run_dir)
    path = directory / "profile.json"
    require(not path.is_symlink(), "CONFIG_SYMLINK")
    if path.exists():
        obj = read_customer_config(path)
        cfg = obj["terraform"]
        require(
            obj["expected_account_id"] == args.account_id
            and cfg["region"] == args.region,
            "RUN_INPUT_CHANGED",
        )
        image = cfg.get("runtime_image_build") or {}
        checks = (
            (args.delivery_run, cfg["delivery_run"]),
            (args.model_name, cfg["model_route"]["model_name"]),
            (args.gateway_id, cfg["model_route"]["gateway_id"]),
            (args.model_provider_id, cfg["model_route"]["provider_id"]),
            (args.role_name, cfg["runtime_deployment"]["role_name"]),
            (args.registry, image.get("registry")),
            (args.namespace, image.get("namespace")),
            (getattr(args, "tos_bucket", None), image.get("tos_bucket")),
            (getattr(args, "cp_workspace_id", None), image.get("cp_workspace_id")),
            (getattr(args, "cp_pipeline_id", None), image.get("cp_pipeline_id")),
            (args.token_quota, cfg["model_token_quota"]["value"]),
        )
        require(
            all(value is None or value == saved for value, saved in checks),
            "RUN_INPUT_CHANGED",
        )
        args.config = path
        return
    require(not (directory / "terraform.tfstate").exists(), "UNBOUND_EXISTING_STATE")
    run = args.delivery_run or "demo-" + uuid.uuid4().hex[:12]
    require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", run), "DELIVERY_RUN_FORMAT")
    cloud = cloud_factory(
        {"region": args.region, "delivery_run": run},
        args.account_id,
        {name: os.environ.get(name) for name in CREDENTIALS},
    )
    cloud.account()
    target = cloud.image_targets(args, explicit_only=True)
    roles = cloud.runtime_roles(args, require_model_key=True) if args.role_name else []
    require(not args.role_name or roles, "S01_SELECTED_ROLE_NOT_FOUND")
    mode = getattr(args, "mode", None)
    if mode in ("deploy", "preflight", "check"):
        cloud.runtime_ownership(None)
        probe_deployment_tools(
            args,
            CustomerTerraform,
            root=ROOT,
            check=lambda tf: check_provider_schema(
                json.loads(tf.call(["providers", "schema", "-json"]).stdout),
                role_create=not roles,
                credential_via_role=True,
            ),
        )
        if mode != "check":
            install(directory / "tools")
    build = cloud.build_dependencies(args, preflight_only=True)
    from engine.provision.model_dependencies import select

    route = select(args, cloud, scenario="s01")
    if mode == "preflight":
        from engine.provision.scope_draft import launch_preflight_draft

        launch_preflight_draft(
            args,
            scenario="s01",
            image=target,
            route=route,
            build=build,
            create_role=not roles,
            supplement=None,
        )
        if route is None or build is None:
            return True
    if mode == "check" and (route is None or build is None):
        emit(
            "check",
            status="dependencies-pending",
            next_mode="preflight",
            deferred_checks=(["model-route-readback"] if route is None else [])
            + (["build-dependencies-readback"] if build is None else []),
        )
        return True
    target.update(build if build is not None else cloud.build_dependencies(args))
    obj = {
        "schema_version": 2,
        "environment": "customer",
        "expected_account_id": args.account_id,
        "terraform": {
            "region": args.region,
            "delivery_run": run,
            "model_route": route,
            "model_token_quota": {"time_window": 60, "value": args.token_quota or 1000},
            "runtime_image_build": dict(
                target, repository="s01-" + run, existing_repository=False
            ),
            "runtime_deployment": {
                "role_name": roles[0] if roles else "S01_Runtime_" + run,
                "inbound_key_name": "x-api-key",
            },
            "runtime_role_create": not bool(roles),
        },
    }
    validate_customer_config(obj)
    with os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
    ) as stream:
        json.dump(obj, stream, indent=2)
        stream.write("\n")
    args.config = path


def _review_status(path):
    try:
        return json.loads(path.read_text()).get("status")
    except (OSError, ValueError, AttributeError):
        return None


def run(args):
    from engine.provision.role_permissions import (
        check_before_bootstrap,
        runtime_model_key_gap,
    )

    last_stage = time.monotonic_ns()
    stages = []
    setup_ms = os.environ.get("AGENT_INFRA_S01_SETUP_MS", "")
    if re.fullmatch(r"[0-9]{1,12}", setup_ms):
        stages.append({"name": "local-setup", "duration_ms": int(setup_ms)})

    def finish_stage(name):
        nonlocal last_stage
        now = time.monotonic_ns()
        stages.append({"name": name, "duration_ms": (now - last_stage) // 1_000_000})
        last_stage = now

    require(
        args.token_quota is None or args.token_quota > 0, "MODEL_TOKEN_QUOTA_INVALID"
    )
    require(
        args.budget_cny is None or 0 < args.budget_cny < float("inf"), "BUDGET_INVALID"
    )
    if args.mode == "deploy":
        from engine.provision.authorization import check_launch_scope_selection

        check_launch_scope_selection(args, "s01")
    directory = private_directory(args.run_dir)
    # Snapshot prior activity before discovery can plan or apply dependencies in this invocation.
    reviews = [directory / f"{phase}-review.json" for phase in s01_ops.MAIN_PHASES]
    reviews += [
        directory / name / f"{name}-review.json" for name in s01_ops.DEPENDENCIES
    ]
    # A plan saved only for review (e.g. the scope draft run) never applied anything and keeps
    # the next deploy a fresh deploy; any other or unreadable review counts as prior activity.
    prior_plans = args.mode == "deploy" and any(
        path.exists() and _review_status(path) != "awaiting_specific_plan_approval"
        for path in reviews
    )
    if not args.config and args.mode == "destroy":
        # Destroy never discovers or creates; it works only on a recorded run.
        profile = directory / "profile.json"
        if not profile.is_file() and args.include_dependencies:
            from engine.provision.destroy import require_unstarted_main

            require_unstarted_main(directory)
            require(
                isinstance(args.account_id, str)
                and re.fullmatch(r"[0-9]{5,20}", args.account_id)
                and isinstance(args.region, str)
                and re.fullmatch(r"[a-z]{2}-[a-z0-9]+(-[a-z0-9]+)*", args.region),
                "DEPENDENCY_CLEANUP_TARGET_REQUIRED",
            )
            cloud = CustomerCloud(
                {"region": args.region},
                args.account_id,
                {name: os.environ.get(name) for name in CREDENTIALS},
            )
            cloud.account()
            return s01_ops.destroy(
                None, cloud, directory, args, args.account_id, CustomerTerraform
            )
        require(profile.is_file(), "S01_RUN_PROFILE_REQUIRED")
        args.config = profile
    if not args.config:
        if discover(args):
            return
    obj = read_customer_config(args.config)
    cfg = obj["terraform"]
    if args.mode != "destroy":
        from engine.provision.model_dependencies import require_preview_route

        require_preview_route(directory, cfg["model_route"])
    require(
        args.token_quota in (None, cfg["model_token_quota"]["value"]),
        "RUN_INPUT_CHANGED",
    )
    require(
        args.account_id in (None, obj["expected_account_id"])
        and args.region in (None, cfg["region"]),
        "CONFIG_TARGET_MISMATCH",
    )
    require(
        obj["environment"] != "customer" or not args.authorization,
        "CUSTOMER_REQUIRES_SPECIFIC_PLAN_APPROVAL",
    )
    marker = directory / "input.sha256"
    fingerprint = digest(json.dumps(obj, sort_keys=True).encode())
    require(not marker.is_symlink(), "INPUT_MARKER_SYMLINK")
    if not marker.exists():
        require(
            not (directory / "terraform.tfstate").exists(), "UNBOUND_EXISTING_STATE"
        )
        marker.write_text(fingerprint)
    require(marker.read_text() == fingerprint, "RUN_INPUT_CHANGED")
    tf = CustomerTerraform(
        directory,
        args.provider_bin.resolve(),
        args.provider_sha256,
        cfg,
        args.terraform,
        root=ROOT,
        case=ROOT.parent,
    )
    tf.expected_account_id = obj["expected_account_id"]
    tf.budget_cny = args.budget_cny
    from engine.provision.authorization import scope_authorization

    tf.authorization = (
        scope_authorization(tf, obj["expected_account_id"], "s01")
        if args.mode == "deploy"
        else None
    )
    if tf.authorization and args.budget_cny is None:
        args.budget_cny = tf.budget_cny = tf.authorization.policy["budget_cny"]
    tf.approvals = {}
    for value in args.plan_approval:
        name, separator, sha = value.partition("=")
        require(
            separator
            and name in ("build-dependencies", "bootstrap", "image", "runtime")
            and len(sha) == 64
            and all(c in "0123456789abcdef" for c in sha)
            and name not in tf.approvals,
            "DEPLOY_PLAN_APPROVAL_INVALID",
        )
        tf.approvals[name] = sha
    if args.authorization:
        require(tf.authorization is None, "AUTHORIZATION_MODES_CONFLICT")
        from engine.provision.authorization import StandingAuthorization

        tf.authorization = StandingAuthorization(
            args.authorization, tf, obj["expected_account_id"], "s01"
        )
    tf.init()
    check_provider_schema(
        json.loads(tf.call(["providers", "schema", "-json"]).stdout),
        role_create=cfg.get("runtime_role_create", False),
        role_policy_create=bool(cfg.get("runtime_role_policy_document")),
        credential_via_role=True,
    )
    addresses = (
        tf.call(["state", "list", f"-state={tf.state}"]).stdout.decode().splitlines()
        if tf.state.exists()
        else []
    )
    check_identity_state(addresses)
    check_consumer_state(addresses)
    require(
        all(a.startswith("data.") or a in s01_ops.MAIN_DECLARED for a in addresses),
        "S01_UNEXPECTED_MANAGED_RESOURCE",
    )
    if args.mode == "check":
        return
    image = cfg.get("runtime_image_build")
    receipts = directory / "image-receipts"
    require(not receipts.is_symlink(), "IMAGE_RECEIPT_DIRECTORY_SYMLINK")
    receipts.mkdir(exist_ok=True, mode=0o700)
    require(receipts.stat().st_mode & 0o077 == 0, "IMAGE_RECEIPT_DIRECTORY_PERMISSIONS")
    tf.env.update(
        S01_AGENTKIT_TOOLS=str(directory / "tools"),
        S01_EXPECTED_ACCOUNT_ID=obj["expected_account_id"],
    )
    tf.variables.write_text(
        json.dumps(dict(cfg, image_receipt_directory=str(receipts)))
    )
    if args.mode in ("deploy", "verify"):
        provisioning_receipt(
            tf,
            output_match=lambda previous, current: reconcile_failed_runtime_outputs(
                tf, addresses, previous, current
            ),
        )
    cloud = CustomerCloud(cfg, obj["expected_account_id"], tf.env)
    cloud.account()
    if args.mode == "destroy":
        return s01_ops.destroy(
            tf, cloud, directory, args, obj["expected_account_id"], CustomerTerraform
        )
    if image and args.mode in ("deploy", "preflight"):
        require(
            all(
                image.get(k)
                for k in ("tos_bucket", "cp_workspace_id", "cp_pipeline_id")
            ),
            "S01_CLOUD_BUILD_REFERENCES_REQUIRED",
        )
        try:
            check_dependencies(cloud.api, cfg["region"], tf.env, image)
            install(directory / "tools")
        except BuildBlocked as exc:
            raise Blocked(str(exc)) from None
        except Exception:
            raise Blocked("S01_CLOUD_BUILD_PREFLIGHT_FAILED") from None
    cloud.preflight(
        skip_role=cfg.get("runtime_role_create", False) and ROLE not in addresses
    )

    def check_referenced_role():
        check_before_bootstrap(cloud, cfg)
        require(
            runtime_model_key_gap(cloud.api, cfg["runtime_deployment"]["role_name"])
            is None,
            "S01_RUNTIME_KEY_READ_PERMISSION_NOT_VERIFIED",
        )

    if not cfg.get("runtime_role_create", False):
        check_referenced_role()
    cloud.runtime_ownership(
        tf.outputs().get("runtime_id") if RUNTIME in addresses else None
    )
    if args.mode == "preflight":
        result = readiness.summary(
            "s01",
            config=cfg,
            budget=args.budget_cny is not None
            or bool(os.environ.get("AGENT_INFRA_DEPLOYMENT_AUTHORIZATION")),
        )
        save(
            directory / "preflight.json",
            {
                "schema_version": 1,
                "status": "passed",
                "scope": "s01_preflight",
                "region": cfg["region"],
                "delivery_run": cfg["delivery_run"],
                "readiness": result,
            },
            tf.secrets,
        )
        emit(
            "preflight_pass",
            region=cfg["region"],
            delivery_run=cfg["delivery_run"],
            readiness=result,
        )
        return
    require(
        args.budget_cny is not None or obj["environment"] == "validation",
        "CUSTOMER_BUDGET_REQUIRED",
    )
    (directory / "deployment.json").unlink(missing_ok=True)
    fresh_start = (
        args.mode == "deploy"
        and not prior_plans
        and all(a.startswith("data.") for a in addresses)
    )
    timing_scope = "verify" if args.mode == "verify" else "deploy-rerun"
    finish_stage("preflight")
    bootstrap = (CONSUMER if not cfg.get("consumer_reference") else set()) | (
        CR if image else set()
    )
    if cfg.get("runtime_role_create"):
        bootstrap.update({ROLE, s01_ops.MODEL_KEY_POLICY})
    if cfg.get("runtime_role_policy_document"):
        bootstrap.add(ROLE_POLICY)
    if args.mode == "deploy" and bootstrap:

        def role_account_check():
            cloud.account()
            if not cfg.get("runtime_role_create", False):
                check_referenced_role()

        tf.phase("bootstrap", bootstrap, role_account_check, targets=sorted(bootstrap))
        s01_ops.record_creation(directory, "bootstrap")
    cloud.preflight()
    role_args = argparse.Namespace(role_name=cfg["runtime_deployment"]["role_name"])
    require(
        cloud.runtime_roles(role_args, require_model_key=True),
        "S01_RUNTIME_ROLE_POLICY_NOT_VERIFIED",
    )
    consumer = cfg.get("consumer_reference") or tf.outputs()["consumer_reference"]
    key = cloud.consumer(**consumer)
    tf.secrets.append(
        key
    )  # For artifact scanning only; Terraform never receives this value.
    finish_stage("runtime-dependencies")
    if args.mode == "deploy":
        if image:
            tf.phase(
                "image",
                {IMAGE},
                cloud.account,
                targets=(IMAGE, "data.external.published_image[0]"),
            )
            s01_ops.record_creation(directory, "image")
            values = tf.outputs()
            resolved_image = published_image_reference(tf, values)
            verified_tag = values["runtime_image_tag"]
            cloud.image(verified_tag, resolved_image)
            finish_stage("image-build")
        runtime_allowed = {RUNTIME}
        if cfg.get("runtime_gateway_create"):
            runtime_allowed |= {s01_ops.RUNTIME_GATEWAY, s01_ops.GATEWAY_LOG_TLS}
        if image:
            tf.before_customer_apply = lambda plan: require_verified_runtime_image(
                json.loads(tf.call(["show", "-json", str(plan)]).stdout), verified_tag
            )
        runtime_review = tf.phase("runtime", runtime_allowed, cloud.account)
        tf.before_customer_apply = None
        s01_ops.record_creation(directory, "runtime")
        if (
            fresh_start
            and runtime_review["status"] == "applied"
            and RUNTIME in runtime_review["changes"]
        ):
            timing_scope = "fresh-deploy"
        finish_stage("runtime-release")
    values = tf.outputs()
    # Surface a Terraform-created dedicated gateway ID so E08 denial-audit readback can locate it.
    if not cfg.get("runtime_gateway_id") and values.get("runtime_gateway_id"):
        cfg["runtime_gateway_id"] = values["runtime_gateway_id"]
    if image:
        cloud.image(values["runtime_image_tag"], values["runtime_image_digest"])
    evidence, inbound_key = verify(
        cloud,
        values,
        key,
        require_trace=args.require_trace,
        readiness_attempts=11,
        evidence_directory=directory,
    )
    tf.secrets.append(inbound_key)
    finish_stage("business-verification")
    drift_review = tf.phase(
        "drift", set(), cloud.account, apply=False, require_no_changes=True
    )
    finish_stage("convergence")
    from engine.verify.report import collect_revision

    report = dict(
        schema_version=1,
        status="passed",
        scope="s01_demo_deployment",
        revision=collect_revision(),
        provisioned_by="terraform",
        region=cfg["region"],
        delivery_run=cfg["delivery_run"],
        provider_sha256=tf.checksum,
        image_digest=values["runtime_image_digest"],
        no_drift=True,
        zero_change_plan={
            "plan_sha256": drift_review["plan_sha256"],
            "scope": drift_review.get("scope", "unknown"),
            "changes": len(drift_review["changes"]),
            "observed_at": drift_review["observed_at"],
        },
        timing_scope=timing_scope,
        stage_durations=stages,
        budget_cny=args.budget_cny,
        environment_retained=True,
        cleanup="customer_responsibility",
        credential_reference={
            "operation": "GetRuntime",
            "runtime_id": evidence["runtime_id"],
            "field": "AuthorizerConfiguration.KeyAuth.ApiKey",
        },
        unverified=[
            "full-S01-acceptance",
            "customer-application-migration",
            "isolated-identities",
            "durable-denial-audit",
        ],
        **evidence,
    )
    credential_scan.record(directory, report, tf.secrets, "S01")
    save(directory / "deployment.json", report, tf.secrets)
    emit(
        "accepted",
        status="passed",
        scope=report["scope"],
        endpoint=evidence["endpoint"],
        receipt=str(directory / "deployment.json"),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--mode",
        choices=("deploy", "check", "preflight", "verify", "destroy"),
        default="deploy",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="destroy: execute the reviewed saved destroy plans",
    )
    parser.add_argument(
        "--include-dependencies",
        action="store_true",
        help="destroy: also remove created shared build/model dependencies",
    )
    parser.add_argument("--config", type=Path)
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--account-id")
    parser.add_argument("--region")
    parser.add_argument("--provider-bin", required=True, type=Path)
    parser.add_argument("--provider-sha256", required=True)
    parser.add_argument("--terraform", default="terraform")
    parser.add_argument(
        "--budget-cny",
        type=float,
        help="customer review budget; not a cloud billing hard limit",
    )
    parser.add_argument(
        "--plan-approval", action="append", default=[], metavar="PHASE=SHA256"
    )
    parser.add_argument("--authorization", type=Path, help="validation profiles only")
    parser.add_argument("--require-trace", action="store_true")
    for name in (
        "delivery-run",
        "model-name",
        "gateway-id",
        "model-provider-id",
        "registry",
        "namespace",
        "role-name",
    ):
        parser.add_argument("--" + name)
    parser.add_argument("--token-quota", type=int)
    parser.add_argument("--tos-bucket", help="optional existing cloud build bucket")
    parser.add_argument(
        "--cp-workspace-id",
        help="optional existing build workspace; pair with pipeline",
    )
    parser.add_argument(
        "--cp-pipeline-id", help="optional existing reviewed build pipeline"
    )
    args = parser.parse_args()
    os.umask(0o077)
    details = {}
    try:
        result = run(args)
        s01_ops.write_unified_report(args.run_dir, args.mode)
        return 2 if result == "blocked" else 0
    except Blocked as exc:
        code = str(exc)
        event = getattr(exc, "security_event", None)
        if event:
            details.update(
                runtime_id=event["target"]["resource_id"],
                runtime_version=event["target"].get("version"),
                no_credential_http=event.get("http"),
                security_event_id=event["event_id"],
                accepted_at_unix=event["observed_at"],
            )
    except Exception as exc:
        code = "UNEXPECTED_ERROR"
        details["error_type"] = type(exc).__name__
    if args.mode == "preflight":
        details["readiness"] = readiness.failure("s01", code)
    emit("blocked", status="blocked", code=code, **details)
    # Preflight/check/destroy failures must not replace an earlier deployment result.
    name, scope = {
        "check": ("preflight.json", "s01_preflight"),
        "preflight": ("preflight.json", "s01_preflight"),
        "destroy": ("destroy-receipt.json", "s01_destroy"),
    }.get(args.mode, ("deployment.json", "s01_demo_deployment"))
    try:
        save(
            private_directory(args.run_dir) / name,
            {
                "schema_version": 1,
                "status": "blocked",
                "scope": scope,
                "code": code,
                "acceptance_completed": False,
                **details,
            },
            [],
        )
    except (Blocked, OSError):
        pass
    if code == "SCOPE_AUTHORIZATION_REQUIRED" and args.mode == "deploy":
        s01_ops.write_scope_draft(args.run_dir, args)
    s01_ops.write_unified_report(args.run_dir, args.mode)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
