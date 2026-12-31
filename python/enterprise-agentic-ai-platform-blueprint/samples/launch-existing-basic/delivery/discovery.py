"""S02 read-only dependency discovery; cloud writes remain Terraform-only."""

import json
import os
from pathlib import Path
import re
import time
import uuid

from engine.provision.discovery import (
    DEMO_MODEL as DEMO_MODEL,
    DiscoveryCloud,
    check_provider_schema,
    page_items as page_items,
    private_directory,
    runtime_trust as runtime_trust,
    safe_code,
)
from engine.errors import CREDENTIALS, emit, require
from engine.provision.profile import validate_launch_profile


def read_s02_config(path):
    obj = json.loads(path.read_text())
    require(
        isinstance(obj, dict) and obj.get("environment") in ("validation", "customer"),
        "S02_ENVIRONMENT_REQUIRED",
    )
    # Reuse the exact shared field validation without changing S01's environment boundary.
    validate_profile(obj)
    if obj["terraform"].get("runtime_image_build"):
        validate_image(obj["terraform"]["runtime_image_build"])
    else:
        from customer_migration import (
            image_reference,
            validate_application,
            validate_contract,
            baseline_url,
        )

        require(
            obj["terraform"].get("runtime_image_build") is None,
            "S02_CUSTOMER_IMAGE_BUILD_OPTIONS_FORBIDDEN",
        )
        image_reference(obj["terraform"])
        validate_application(obj.get("application"))
        migration = obj.get("migration")
        require(migration is not None, "S02_CUSTOMER_REPLAY_CONTRACT_REQUIRED")
        require(
            isinstance(migration, dict)
            and set(migration) == {"baseline_endpoint", "baseline_version", "contract"}
            and (
                (
                    migration["baseline_endpoint"] is None
                    and migration["baseline_version"] is None
                )
                or isinstance(migration["baseline_version"], str)
                and migration["baseline_version"]
            ),
            "S02_CUSTOMER_MIGRATION_INPUT_INVALID",
        )
        if migration["baseline_endpoint"] is not None:
            baseline_url(migration["baseline_endpoint"])
        validate_contract(migration["contract"])
    return obj


def validate_profile(obj):
    from engine.provision.role_permissions import validate_supplement

    validate_launch_profile(obj, "s02")
    validate_supplement(obj["terraform"])
    return obj


def validate_image(image):
    require(isinstance(image, dict), "S02_IMAGE_REQUIRED")
    require(
        all(
            type(image.get(key)) is bool
            for key in (
                "existing_registry",
                "existing_namespace",
                "existing_repository",
            )
        ),
        "S02_CR_OWNERSHIP_FLAGS_REQUIRED",
    )
    require(
        type(image.get("public_endpoint", False)) is bool
        and (not image["existing_namespace"] or image["existing_registry"])
        and (not image["existing_repository"] or image["existing_namespace"])
        and (not image["existing_registry"] or not image.get("public_endpoint", False)),
        "S02_CR_OWNERSHIP_INVALID",
    )


def choose(values, label):
    require(bool(values), "S02_" + label + "_NOT_FOUND")
    # Deterministic selection is proposed in the saved plan, never permission to Apply.
    return sorted(values, key=lambda value: json.dumps(value, sort_keys=True))[0]


def select_model_route(args, cloud):
    """Discover a route or provision missing model dependencies through Terraform."""
    from engine.provision.model_dependencies import select

    return select(args, cloud, scenario="s02")


def discover_config(args, cloud_factory=DiscoveryCloud):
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
    require(
        args.token_quota is None
        or type(args.token_quota) is int
        and args.token_quota > 0,
        "MODEL_TOKEN_QUOTA_INVALID",
    )
    directory = private_directory(args.run_dir)
    path = directory / "profile.json"
    require(not path.is_symlink(), "CONFIG_SYMLINK")
    if path.exists():
        obj = read_s02_config(path)
        require(
            obj["expected_account_id"] == args.account_id
            and obj["terraform"]["region"] == args.region,
            "RUN_INPUT_CHANGED",
        )
        cfg = obj["terraform"]
        image_cfg = cfg.get("runtime_image_build") or {}
        checks = (
            (args.delivery_run, cfg["delivery_run"]),
            (args.model_name, cfg["model_route"]["model_name"]),
            (args.gateway_id, cfg["model_route"]["gateway_id"]),
            (getattr(args, "runtime_gateway_id", None), cfg.get("runtime_gateway_id")),
            (args.model_provider_id, cfg["model_route"]["provider_id"]),
            (args.registry, image_cfg.get("registry")),
            (args.namespace, image_cfg.get("namespace")),
            (getattr(args, "image", None), cfg["runtime_deployment"].get("image")),
            (
                getattr(args, "expected_image_digest", None),
                cfg["runtime_deployment"].get("expected_image_digest"),
            ),
            (getattr(args, "tos_bucket", None), image_cfg.get("tos_bucket")),
            (getattr(args, "cp_workspace_id", None), image_cfg.get("cp_workspace_id")),
            (getattr(args, "cp_pipeline_id", None), image_cfg.get("cp_pipeline_id")),
            (args.role_name, cfg["runtime_deployment"]["role_name"]),
            (args.token_quota, cfg["model_token_quota"]["value"]),
        )
        require(
            all(value is None or value == saved for value, saved in checks),
            "RUN_INPUT_CHANGED",
        )
        args.config = path
        return
    require(not (directory / "terraform.tfstate").exists(), "UNBOUND_EXISTING_STATE")
    require(
        not (
            getattr(args, "image", None) or getattr(args, "expected_image_digest", None)
        ),
        "S02_CUSTOMER_IMAGE_REQUIRES_CONFIG",
    )
    run = args.delivery_run or "demo-" + uuid.uuid4().hex[:12]
    require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", run), "DELIVERY_RUN_FORMAT")
    cloud = cloud_factory(
        {"region": args.region, "delivery_run": run},
        args.account_id,
        {name: os.environ.get(name) for name in CREDENTIALS},
    )
    cloud.account()
    if getattr(args, "runtime_gateway_id", None):
        from engine.verify.gateway_audit import read_runtime_gateway

        read_runtime_gateway(
            cloud, args.region, args.runtime_gateway_id, scenario="S02"
        )
    roles = cloud.runtime_roles(args, require_model_key=True) if args.role_name else []
    require(roles or not args.role_name, "S02_RUNTIME_ROLE_NOT_FOUND")
    role_create = not roles
    role = choose(roles, "RUNTIME_ROLE") if roles else "S02_Runtime_" + run
    require(
        not args.namespace or args.registry, "S02_NAMESPACE_REQUIRES_REGISTRY_REFERENCE"
    )
    suffix = uuid.uuid4().hex[:12]
    parents = cloud.image_parents(args, require_running=True) if args.registry else []
    parent = (
        choose(parents, "CR_PARENT")
        if args.registry
        else {"registry": "s02-" + suffix, "namespace": ""}
    )
    image = dict(
        parent,
        namespace=args.namespace or "s02-" + suffix,
        repository="s02-" + run,
        existing_registry=bool(parents),
        existing_namespace=bool(args.namespace),
        existing_repository=False,
    )
    if not parents:
        image["public_endpoint"] = True
    mode = getattr(args, "action", None)
    if mode in ("deploy", "preflight", "check"):
        from engine.build.cloud_build import install
        from engine.provision.customer import CustomerTerraform, probe_deployment_tools
        from engine.verify.framework_support import evaluate_inventory
        from migration import dependency_inventory, source_digest

        cloud.runtime_ownership(None, scenario="s02")
        probe_deployment_tools(
            args,
            CustomerTerraform,
            root=Path(__file__).resolve().parents[1] / "terraform",
            check=lambda tf: check_provider_schema(
                json.loads(tf.call(["providers", "schema", "-json"]).stdout),
                role_create=role_create,
                credential_via_role=True,
            ),
        )
        inventory = dependency_inventory(
            {
                "source_sha256": source_digest(),
                "environment": {
                    name: None
                    for name in (
                        "MODEL_AGENT_PROVIDER",
                        "MODEL_AGENT_NAME",
                        "MODEL_AGENT_API_BASE",
                    )
                },
            },
            defer_egress=True,
        )
        framework = evaluate_inventory(inventory)
        require(
            framework["status"] == "passed",
            framework.get("code", "FRAMEWORK_SCOPE_INVALID"),
        )
        if mode != "check":
            install(directory / "tools")
    build = cloud.build_dependencies(args, preflight_only=True)
    route = select_model_route(args, cloud)
    if mode == "preflight":
        from engine.provision.scope_draft import launch_preflight_draft

        launch_preflight_draft(
            args,
            scenario="s02",
            image=image,
            route=route,
            build=build,
            create_role=role_create,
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
    image.update(build if build is not None else cloud.build_dependencies(args))
    obj = {
        "schema_version": 2,
        "environment": "customer",
        "expected_account_id": args.account_id,
        "terraform": {
            "region": args.region,
            "delivery_run": run,
            "model_route": route,
            "model_token_quota": {"time_window": 60, "value": args.token_quota or 1000},
            "runtime_image_build": image,
            "runtime_deployment": {"role_name": role, "inbound_key_name": "x-api-key"},
        },
    }
    if role_create:
        obj["terraform"]["runtime_role_create"] = True
    if getattr(args, "runtime_gateway_id", None):
        obj["terraform"]["runtime_gateway_id"] = args.runtime_gateway_id
    validate_profile(obj)
    require(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", run), "DELIVERY_RUN_FORMAT")
    with path.open("x") as stream:
        json.dump(obj, stream, indent=2)
        stream.write("\n")
    path.chmod(0o600)
    args.config = path


def prepare_dependencies(args, cloud_factory=DiscoveryCloud):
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
    cloud = cloud_factory(
        {"region": args.region},
        args.account_id,
        {name: os.environ.get(name) for name in CREDENTIALS},
    )
    cloud.account()  # Do not inspect another account after failed identity verification.
    rows = []

    def inspect(name, operation):
        try:
            result = operation()
        except Exception as exc:
            result = {
                "status": "blocked",
                "action": "resolve",
                "code": safe_code(exc, "S02_DEPENDENCY_READ_FAILED"),
            }
        rows.append(dict(result, dependency=name))

    def model():
        require(
            not args.model_provider_id or args.gateway_id,
            "MODEL_REFERENCE_PAIR_REQUIRED",
        )
        if not args.model_provider_id:
            if args.gateway_id:
                from engine.provision.model_dependencies import read_agent

                item = read_agent(
                    cloud, "GetModelGateway", {"ModelGatewayId": args.gateway_id}
                ).get("ModelGateway")
                require(
                    isinstance(item, dict)
                    and item.get("ModelGatewayId") == args.gateway_id
                    and item.get("Status") == "Running",
                    "MODEL_SELECTED_GATEWAY_NOT_RUNNING",
                )
            return {"status": "planned", "action": "create"}
        routes = cloud.model_routes(args)
        require(routes, "MODEL_SELECTED_REFERENCE_NOT_FOUND")
        return {"status": "referenced", "action": "reuse"}

    def role():
        roles = (
            cloud.runtime_roles(args, require_model_key=True) if args.role_name else []
        )
        require(roles or not args.role_name, "S02_RUNTIME_ROLE_NOT_FOUND")
        return {
            "status": "referenced" if roles else "planned",
            "action": "reuse" if roles else "create",
        }

    def parents():
        require(
            not args.namespace or args.registry,
            "S02_NAMESPACE_REQUIRES_REGISTRY_REFERENCE",
        )
        if args.registry:
            choose(cloud.image_parents(args, require_running=True), "CR_PARENT")
        return {
            "status": "referenced" if args.registry and args.namespace else "planned",
            "action": "reuse" if args.registry and args.namespace else "create",
        }

    inspect("model-route", model)
    inspect("runtime-role", role)
    inspect("cr-parents", parents)
    try:
        build = cloud.inspect_build_dependencies(args, explicit_only=True)
    except Exception as exc:
        build = {
            name: {"status": "blocked", "code": safe_code(exc, "S02_BUILD_READ_FAILED")}
            for name in ("tos", "pipeline")
        }
    for name in ("tos", "pipeline"):
        result = build.get(name, {})
        status = result.get("status")
        require(
            status in ("referenced", "blocked", "planned"),
            "S02_DEPENDENCY_REPORT_INVALID",
        )
        row = {
            "dependency": name,
            "status": status,
            "action": {
                "referenced": "reuse",
                "planned": "create",
                "blocked": "resolve",
            }[status],
        }
        if status == "blocked":
            code = result.get("code", "")
            row["code"] = (
                code
                if isinstance(code, str)
                and re.fullmatch(r"[A-Z][A-Z0-9_]{1,100}", code)
                else "S02_BUILD_READ_FAILED"
            )
        rows.append(row)
    unresolved = any(
        row["status"] == "planned"
        and row["dependency"] in {"model-route", "tos", "pipeline"}
        for row in rows
    )
    status = (
        "blocked"
        if any(row["status"] == "blocked" for row in rows)
        else "needs-dependency-creation"
        if unresolved
        else "ready_for_plan"
    )
    report = {
        "schema_version": 1,
        "status": status,
        "dependencies": rows,
        "observed_at": int(time.time()),
        "source": "read-only-api-inventory",
        "account_suffix": args.account_id[-4:],
        "region": args.region,
    }
    if status == "needs-dependency-creation":
        report["next_step"] = (
            "以原参数重跑，只将 --mode prepare-dependencies 改为 --mode preflight。"
        )
    if report["status"] == "ready_for_plan":
        # Save the same immutable profile used by deploy; never treat an inventory-only
        # receipt as prepared inputs. Revalidate selections before freezing them.
        try:
            discover_config(args, cloud_factory)
            cfg = read_s02_config(args.config)["terraform"]
            report["selected_references"] = {
                "model_route": cfg["model_route"],
                "runtime_role": cfg["runtime_deployment"]["role_name"],
                "image_build": cfg["runtime_image_build"],
            }
            report["profile"] = str(args.config)
        except Exception as exc:
            report["status"] = "blocked"
            report["code"] = safe_code(exc, "S02_DEPENDENCY_BIND_FAILED")
    path = directory / "dependencies.json"
    require(not path.is_symlink(), "DEPENDENCY_REPORT_SYMLINK")
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump(report, stream, indent=2)
        stream.write("\n")
    return report
