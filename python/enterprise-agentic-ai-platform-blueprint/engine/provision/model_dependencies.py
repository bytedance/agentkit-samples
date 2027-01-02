"""Shared S01/S02/S03/S05 model routing; all resource writes use Terraform."""

import json
import math
import os
from pathlib import Path
import re
import tempfile
import time
from types import SimpleNamespace
import uuid

from engine.provision.cloud import TIMEOUT, cloud_call, trusted_url
from engine.errors import Blocked, CREDENTIALS, emit_diagnostic, require

ROOT = Path(__file__).resolve().parents[2] / "modules/model-dependencies"
GATEWAY_TYPE = "volcenginecc_agentkit_gateway"
GATEWAY_ADDRESS = f"{GATEWAY_TYPE}.model[0]"
ADDRESSES = {
    GATEWAY_ADDRESS,
    "volcenginecc_agentkit_model_gateway.model[0]",
    "volcenginecc_agentkit_model_gateway_provider.model",
}
READ_ACTIONS = {
    "ListModelGateways",
    "GetModelGateway",
    "GetGatewayInstance",
    "ListGatewayInstanceSpecs",
}
# GetGatewayInstance currently returns Public_Standard; keep Public for older responses/fixtures.
PUBLIC_GATEWAY_EGRESS_TYPES = frozenset({"Public_Standard", "Public"})
PREVIEW_SCENARIOS = frozenset({"s01", "s02", "s03", "s05"})
PAIRED_REFERENCE_SCENARIOS = frozenset({"s03", "s05"})


def require_test_cleanup_scope(grant, addresses):
    require(
        all(
            {"create", "delete"}
            <= set(grant.scope["resource_actions"].get(address, []))
            for address in addresses
        ),
        "MODEL_TEST_REQUIRES_CLEANUP_SCOPE",
    )


def require_gateway_capacity(cloud, region, count):
    limit, used = cloud.quota("agentkit", "gateway_instance", region)
    if limit is not None and used is not None:
        emit_diagnostic(
            "model_gateway_instance_quota", limit=limit, used=used, required=count
        )
        require(used + count <= limit, "MODEL_GATEWAY_INSTANCE_QUOTA_EXHAUSTED")


def require_write_only_provider(schema):
    try:
        attributes = schema["provider_schemas"][
            "registry.terraform.io/volcengine/volcenginecc"
        ]["resource_schemas"]["volcenginecc_agentkit_model_gateway_provider"]["block"][
            "attributes"
        ]
        key = attributes.get("upstream_api_key_wo", {})
        safe = (
            key.get("write_only") is True
            and key.get("sensitive") is True
            and "response_json" not in attributes
        )
    except (KeyError, TypeError, AttributeError):
        safe = False
    require(safe, "MODEL_DEPENDENCY_WRITE_ONLY_KEY_REQUIRED")


def model_actions(cfg):
    addresses = {"volcenginecc_agentkit_model_gateway_provider.model"}
    if cfg["model_gateway_id"] is None:
        addresses.add("volcenginecc_agentkit_model_gateway.model[0]")
        if cfg["gateway_instance_id"] is None:
            addresses.add(GATEWAY_ADDRESS)
    return addresses


def require_preview_key_provider(resources):
    try:
        credentials = resources["volcenginecc_agentkit_model_gateway_provider"][
            "block"
        ]["attributes"]["credentials"]
        key = credentials["nested_type"]["attributes"]["api_keys"]["nested_type"][
            "attributes"
        ]["value"]
        supported = key.get("type") == "string"
    except (KeyError, TypeError, AttributeError):
        supported = False
    require(supported, "MODEL_DEPENDENCY_PREVIEW_KEY_SCHEMA_UNSUPPORTED")


def verified_route(cloud, raw, model_name):
    fields = {"gateway_id", "provider_id", "model_id", "model_name", "api_base_url"}
    require(
        isinstance(raw, dict)
        and set(raw) == fields
        and raw["model_name"] == model_name
        and all(isinstance(raw[k], str) and raw[k] for k in fields - {"model_id"}),
        "MODEL_DEPENDENCIES_NOT_CREATED",
    )
    trusted_url(raw["api_base_url"])
    # Registry v0.0.84 can omit provider_model_id on a successful Create/Read.
    # The exact provider/gateway pair and every other field must still match.
    selected = cloud.model_routes(
        SimpleNamespace(
            gateway_id=raw["gateway_id"],
            model_provider_id=raw["provider_id"],
            model_name=model_name,
        )
    )
    matches = [
        route
        for route in selected
        if set(route) == fields
        and isinstance(route["model_id"], str)
        and route["model_id"]
        and {k: route[k] for k in fields - {"model_id"}}
        == {k: raw[k] for k in fields - {"model_id"}}
        and raw["model_id"] in (None, route["model_id"])
    ]
    require(len(matches) == 1, "MODEL_DEPENDENCY_INDEPENDENT_READBACK_MISMATCH")
    if raw["model_id"] is None:
        emit_diagnostic(
            "model_id_from_native_readback",
            provider_id=raw["provider_id"],
            gateway_id=raw["gateway_id"],
        )
    return matches[0]


def read_agent(cloud, action, body):
    require(action in READ_ACTIONS, "MODEL_DISCOVERY_WRITE_FORBIDDEN")
    obj, status, _ = cloud_call(
        action,
        cloud.api.call_api,
        f"/{action}/2025-10-30/agentkit/post/application_json/",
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
    require(status == 200 and isinstance(obj, dict), "MODEL_DISCOVERY_RESPONSE_INVALID")
    return obj


def valid_zone_id(zone, region):
    return (
        isinstance(zone, str)
        and re.fullmatch(re.escape(region) + r"-[a-z0-9]+", zone) is not None
    )


def gateway_zones(cloud, region):
    """Choose two distinct zones for a new dedicated enterprise gateway."""
    obj, status, _ = cloud_call(
        "MODEL_AVAILABLE_ZONES",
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
    require(
        status == 200 and isinstance(obj, dict) and isinstance(obj.get("Zones"), list),
        "MODEL_AVAILABLE_ZONE_REQUIRED",
    )
    rows = obj["Zones"]
    require(
        all(
            isinstance(row, dict) and valid_zone_id(row.get("ZoneId"), region)
            for row in rows
        ),
        "MODEL_AVAILABLE_ZONE_INVALID",
    )
    zones = sorted({row["ZoneId"] for row in rows})
    require(len(zones) >= 2, "MODEL_AVAILABLE_ZONES_REQUIRED")
    return zones[:2]


def gateway_public_egress(cloud, model_gateway):
    instance_id = model_gateway.get("GatewayInstanceId")
    require(
        isinstance(instance_id, str) and instance_id, "MODEL_GATEWAY_INSTANCE_REQUIRED"
    )
    gateway = read_agent(
        cloud, "GetGatewayInstance", {"GatewayInstanceId": instance_id}
    ).get("GatewayInstance")
    require(
        isinstance(gateway, dict)
        and gateway.get("GatewayInstanceId") == instance_id
        and gateway.get("Status") == "Running",
        "MODEL_GATEWAY_INSTANCE_READBACK_MISMATCH",
    )
    enabled = gateway.get("EgressServiceEnabled")
    require(
        enabled is None or type(enabled) is bool, "MODEL_GATEWAY_EGRESS_STATE_INVALID"
    )
    if not enabled:
        return None
    bindings = gateway.get("NetworkEgressBindings")
    require(
        isinstance(bindings, list) and all(isinstance(row, dict) for row in bindings),
        "MODEL_GATEWAY_PUBLIC_EGRESS_REQUIRED",
    )
    public = [
        row.get("EgressId")
        for row in bindings
        if row.get("EgressType") in PUBLIC_GATEWAY_EGRESS_TYPES
    ]
    require(
        len(public) == 1
        and isinstance(public[0], str)
        and re.fullmatch(r"eg-[A-Za-z0-9-]{1,128}", public[0]),
        "MODEL_GATEWAY_PUBLIC_EGRESS_REQUIRED",
    )
    return public[0]


def inventory(cloud, args, scenario):
    from engine.provision.discovery import DEMO_MODEL, page_items

    reusable = {}
    if scenario in PREVIEW_SCENARIOS:
        gateways = [{"ModelGatewayId": args.gateway_id}] if args.gateway_id else []
    else:
        gateways = page_items(
            lambda page, size: read_agent(
                cloud, "ListModelGateways", {"PageNumber": page, "PageSize": size}
            ),
            "ModelGateways",
            "Total",
        )
    for row in gateways:
        gid = row.get("ModelGatewayId")
        require(isinstance(gid, str) and gid, "MODEL_GATEWAY_ID_REQUIRED")
        obj = read_agent(cloud, "GetModelGateway", {"ModelGatewayId": gid}).get(
            "ModelGateway"
        )
        require(
            isinstance(obj, dict) and obj.get("ModelGatewayId") == gid,
            "MODEL_GATEWAY_READBACK_MISMATCH",
        )
        if obj.get("Status") == "Running":
            reusable[gid] = obj
    if scenario in PREVIEW_SCENARIOS and args.gateway_id:
        require(args.gateway_id in reusable, "MODEL_SELECTED_GATEWAY_NOT_RUNNING")
    selected = sorted(reusable)[0] if reusable else None
    cfg = {
        "region": args.region,
        "account_id": args.account_id,
        "scenario": scenario,
        "delivery_run": "model-" + uuid.uuid4().hex[:20],
        "model_name": args.model_name or DEMO_MODEL,
        "model_gateway_id": selected,
        "gateway_egress_id": gateway_public_egress(cloud, reusable[selected])
        if selected
        else None,
        "gateway_instance_id": None,
        "instance_spec_code": None,
        "zone_ids": [],
        "upstream_base_url": f"https://ark.{args.region}.volces.com/api/v3",
        "upstream_api_key_version": 1,
    }
    if not reusable:
        obj = read_agent(cloud, "ListGatewayInstanceSpecs", {})
        specs = obj.get("Specs")
        require(
            isinstance(specs, list)
            and specs
            and all(isinstance(s, dict) for s in specs),
            "MODEL_GATEWAY_SPEC_REQUIRED",
        )
        require(
            all(
                isinstance(s.get("InstanceSpecCode"), str) and s["InstanceSpecCode"]
                for s in specs
            ),
            "MODEL_GATEWAY_SPEC_SCHEMA_UNKNOWN",
        )
        # Some tiers omit capacity. Order by known QPSK without inferring a capacity or price.
        candidates, skipped = [], []
        for spec in specs:
            code, qpsk = spec["InstanceSpecCode"], spec.get("QPSK")
            if type(qpsk) in (int, float) and 0 < qpsk < math.inf:
                candidates.append((qpsk, code))
            else:
                skipped.append(code)
        if skipped:
            emit_diagnostic("model_gateway_specs_skipped", spec_codes=sorted(skipped))
        require(candidates, "MODEL_GATEWAY_SPEC_SCHEMA_UNKNOWN")
        cfg["instance_spec_code"] = min(candidates)[1]
        cfg["zone_ids"] = gateway_zones(cloud, args.region)
    return cfg


def refresh_gateway_egress(cloud, cfg):
    if cfg.get("model_gateway_id") is None:
        return
    gateway = read_agent(
        cloud, "GetModelGateway", {"ModelGatewayId": cfg["model_gateway_id"]}
    ).get("ModelGateway")
    require(
        isinstance(gateway, dict)
        and gateway.get("ModelGatewayId") == cfg["model_gateway_id"]
        and gateway.get("Status") == "Running",
        "MODEL_GATEWAY_READBACK_MISMATCH",
    )
    actual = gateway_public_egress(cloud, gateway)
    require(
        cfg.get("gateway_egress_id") in (None, actual), "MODEL_GATEWAY_EGRESS_CHANGED"
    )
    cfg["gateway_egress_id"] = actual


def upstream_key(cloud, cfg):
    """Use a supplied runtime Key or obtain an Ark model-scoped temporary Key."""
    key = None if cfg.get("temporary_only") else os.environ.get("ARK_API_KEY")
    if key:
        require(
            key == key.strip() and not any(ord(c) < 32 for c in key),
            "MODEL_UPSTREAM_KEY_INVALID",
        )
        return key, {"source": "environment", "expires_at": "UNKNOWN"}
    # GetApiKey is Ark's signed credential API, not an AgentKit resource write.
    out, status, _ = cloud_call(
        "MODEL_ARK_TEMPORARY_KEY",
        cloud.api.call_api,
        "/GetApiKey/2024-01-01/ark/post/application_json/",
        "POST",
        {},
        [],
        {"Accept": "application/json", "Content-Type": "application/json"},
        body={
            "DurationSeconds": cfg.get("credential_duration_seconds", 2592000),
            "ProjectName": "default",
            "ResourceType": "presetendpoint",
            "ResourceIds": [cfg["model_name"]],
        },
        response_type="object",
        auth_settings=["volcengineSign"],
        _return_http_data_only=False,
        **TIMEOUT,
    )
    require(
        status == 200 and isinstance(out, dict),
        "MODEL_UPSTREAM_TEMPORARY_KEY_RESPONSE_INVALID",
    )
    key, expiry = out.get("ApiKey"), out.get("ExpiredTime")
    require(
        isinstance(key, str) and key and type(expiry) is int and expiry > 0,
        "MODEL_UPSTREAM_TEMPORARY_KEY_RESPONSE_INVALID",
    )
    return key, {"source": "Ark/GetApiKey", "expires_at": expiry}


def ensure(args, cloud, *, scenario, after_creation=None):
    from engine.provision.customer import CustomerTerraform, provisioning_receipt, save
    from engine.provision.discovery import private_directory
    from engine.provision.authorization import scope_authorization

    directory = private_directory(args.run_dir) / "model-dependencies"
    directory = private_directory(directory)
    config_path = directory / "config.json"
    preview = scenario in PREVIEW_SCENARIOS
    mode = getattr(args, "mode", getattr(args, "action", "deploy"))
    require(mode != "verify", "MODEL_DEPENDENCIES_NOT_CREATED")
    if scenario in PAIRED_REFERENCE_SCENARIOS:
        require(mode in ("preflight", "deploy"), "MODEL_NEW_ROUTE_REQUIRES_DEPLOY")
        require_gateway_capacity(
            cloud,
            args.region,
            1
            + int(
                scenario == "s05"
                and bool(getattr(args, "create_runtime_gateway", False))
            ),
        )
    require(not config_path.is_symlink(), "MODEL_DEPENDENCY_CONFIG_SYMLINK")
    if config_path.exists():
        cfg = json.loads(config_path.read_text())
        require(
            cfg["account_id"] == args.account_id
            and cfg["region"] == args.region
            and cfg["scenario"] == scenario
            and (args.model_name is None or args.model_name == cfg["model_name"]),
            "MODEL_DEPENDENCY_TARGET_CHANGED",
        )
        if preview:
            require(
                cfg.get("model_gateway_id") == args.gateway_id
                and cfg.get("gateway_instance_id") is None,
                "MODEL_DEPENDENCY_TARGET_CHANGED",
            )
        if (
            cfg.get("model_gateway_id") is None
            and cfg.get("gateway_instance_id") is None
        ):
            zones = cfg.get("zone_ids")
            require(
                isinstance(zones, list)
                and len(zones) == 2
                and all(valid_zone_id(zone, args.region) for zone in zones)
                and len(set(zones)) == 2,
                "MODEL_DEPENDENCY_SAVED_ZONES_INVALID",
            )
        refresh_gateway_egress(cloud, cfg)
        save(
            config_path, cfg, [os.environ.get(k) for k in (*CREDENTIALS, "ARK_API_KEY")]
        )
    else:
        require(
            not (directory / "terraform.tfstate").exists(), "UNBOUND_EXISTING_STATE"
        )
        cfg = inventory(cloud, args, scenario)
        save(
            config_path, cfg, [os.environ.get(k) for k in (*CREDENTIALS, "ARK_API_KEY")]
        )
    # A rejected Provider must not bind the persistent run to its binary path.
    with tempfile.TemporaryDirectory(prefix="model-provider-probe-") as probe:
        candidate = CustomerTerraform(
            Path(probe),
            args.provider_bin.resolve(),
            args.provider_sha256,
            cfg,
            args.terraform,
            root=ROOT,
        )
        candidate.call(["init", "-backend=false", "-input=false", "-lockfile=readonly"])
        schema = json.loads(candidate.call(["providers", "schema", "-json"]).stdout)
        resources = schema["provider_schemas"][
            "registry.terraform.io/volcengine/volcenginecc"
        ]["resource_schemas"]
        require(
            {
                "volcenginecc_agentkit_model_gateway",
                "volcenginecc_agentkit_model_gateway_provider",
            }
            <= resources.keys(),
            "MODEL_DEPENDENCY_PROVIDER_EXTENSION_REQUIRED",
        )
        require(
            GATEWAY_TYPE in resources, "MODEL_DEPENDENCY_PROVIDER_EXTENSION_REQUIRED"
        )
        if preview:
            require_preview_key_provider(resources)
        else:
            require_write_only_provider(schema)
    if preview and mode in ("preflight", "check"):
        return (
            None  # Discovery proposes resources; no upstream Key or route output yet.
        )
    tf = CustomerTerraform(
        directory,
        args.provider_bin.resolve(),
        args.provider_sha256,
        cfg,
        args.terraform,
        root=ROOT,
    )
    tf.expected_account_id = args.account_id
    tf.budget_cny = getattr(args, "budget_cny", None)
    apply = mode == "deploy"
    tf.authorization = (
        scope_authorization(tf, args.account_id, scenario) if apply else None
    )
    if tf.authorization and tf.budget_cny is None:
        tf.budget_cny = tf.authorization.policy["budget_cny"]
    tf.init()
    if tf.state.exists():
        require(not preview, "MODEL_PREVIEW_RECONCILIATION_REQUIRED")
        provisioning_receipt(tf)
    metadata = None
    # ensure is entered only after independent inventory finds no usable route.
    # Saved output may refer to a provider deleted remotely; supply the ephemeral
    # Key for any create discovered by the refreshed plan.
    if apply:
        key_cfg = cfg
        if preview:
            require(tf.authorization is not None, "SCOPE_AUTHORIZATION_REQUIRED")
            tf.authorization.remaining_attempts()
            cloud.account()
            if scenario in PAIRED_REFERENCE_SCENARIOS:
                require_test_cleanup_scope(tf.authorization, model_actions(cfg))
            require(
                all(
                    "create"
                    in tf.authorization.scope["resource_actions"].get(address, [])
                    for address in model_actions(cfg)
                ),
                "SCOPE_AUTHORIZATION_PLAN_OUTSIDE_SCOPE",
            )
            expiry = tf.authorization.policy["expires_at"]
            # Leave at most two hours of temporary access; shorter finite
            # approvals bound it further. Never inherit a caller's Ark Key.
            duration = (
                min(7200, int(expiry - time.time()))
                if isinstance(expiry, int)
                else 7200
            )
            require(duration >= 60, "MODEL_UPSTREAM_TEMPORARY_KEY_WINDOW_TOO_SHORT")
            key_cfg = {
                **cfg,
                "credential_duration_seconds": duration,
                "temporary_only": True,
            }
        key, metadata = upstream_key(cloud, key_cfg)
        tf.secrets.append(key)
        if preview:
            require(
                key not in [tf.env.get(name) for name in CREDENTIALS]
                and type(metadata.get("expires_at")) is int
                and time.time() < metadata["expires_at"] <= time.time() + duration + 5,
                "MODEL_UPSTREAM_TEMPORARY_KEY_RESPONSE_INVALID",
            )
            tf.private_terraform_key = key
            tf.before_customer_apply = lambda _: require(
                time.time() < metadata["expires_at"], "MODEL_PREVIEW_CREDENTIAL_EXPIRED"
            )
        tf.env["TF_VAR_upstream_api_key"] = key
    allowed = model_actions(cfg)
    review = tf.phase(
        "model-dependencies",
        allowed,
        cloud.account,
        apply=apply,
        **({"fresh_plan": True} if preview and apply else {}),
    )
    if after_creation is not None:
        after_creation(tf, "model-dependencies", review)
    provisioning_receipt(tf, record_phase="model-dependencies")
    route = verified_route(cloud, tf.outputs().get("model_route"), cfg["model_name"])
    tf.phase(
        "model-dependencies-drift",
        set(),
        cloud.account,
        apply=False,
        require_no_changes=True,
    )
    receipt = directory / "references.json"
    if metadata is not None:
        metadata = (
            {**metadata, "storage": "private-terraform-artifacts"}
            if preview
            else metadata
        )
        save(
            receipt,
            {
                "schema_version": 1,
                "model_route": route,
                "created": tf.outputs()["created"],
                "upstream_credential": metadata,
            },
            tf.secrets,
        )
    for path in (tf.state, *directory.glob("*.tfplan")):
        from engine.provision.terraform import scan

        if path.is_file() and not preview:
            scan(path, tf.secrets)
    return route


def _require_no_pending_model_creation(directory):
    config = directory / "config.json"
    require(
        not any(directory.glob("customer-attempt-*.json")),
        "MODEL_PREVIEW_RECONCILIATION_REQUIRED",
    )
    require(
        not config.is_symlink() and not config.exists(),
        "MODEL_DEPENDENCY_TARGET_CHANGED",
    )


def require_preview_route(run, selected=None):
    """An owned preview route cannot become a borrowed route on retry."""
    directory = Path(run) / "model-dependencies"
    state, receipt = directory / "terraform.tfstate", directory / "references.json"
    require(
        not any(path.is_symlink() for path in (directory, state, receipt)),
        "MODEL_PREVIEW_RECONCILIATION_REQUIRED",
    )
    if not state.exists():
        require(
            not receipt.exists() and not (directory / "provisioning.json").exists(),
            "MODEL_PREVIEW_RECONCILIATION_REQUIRED",
        )
        if selected is not None:
            _require_no_pending_model_creation(directory)
        return None
    try:
        record = json.loads(receipt.read_text())
        route, key = record["model_route"], record["upstream_credential"]
        expiry = key["expires_at"]
        require(
            record.get("schema_version") == 1
            and record["created"]["model_provider"] is True
            and isinstance(route, dict)
            and (selected is None or selected == route)
            and key["storage"] == "private-terraform-artifacts"
            and type(expiry) is int,
            "MODEL_PREVIEW_RECONCILIATION_REQUIRED",
        )
    except (OSError, ValueError, TypeError, KeyError):
        raise Blocked("MODEL_PREVIEW_RECONCILIATION_REQUIRED") from None
    require(time.time() < expiry, "MODEL_PREVIEW_CREDENTIAL_EXPIRED")
    return route


def select(args, cloud, *, scenario, before_create=None, after_creation=None):
    """Resolve an exact reference, or use Terraform to create missing dependencies."""
    preview = scenario in PREVIEW_SCENARIOS
    require(
        not args.model_provider_id or args.gateway_id, "MODEL_REFERENCE_PAIR_REQUIRED"
    )
    if not preview or scenario in PAIRED_REFERENCE_SCENARIOS:
        require(
            bool(args.gateway_id) == bool(args.model_provider_id),
            "MODEL_REFERENCE_PAIR_REQUIRED",
        )
    if preview and getattr(args, "run_dir", None) is not None:
        owned = require_preview_route(args.run_dir)
        if owned is not None:
            require(
                (not args.gateway_id or args.gateway_id == owned.get("gateway_id"))
                and (
                    not args.model_provider_id
                    or args.model_provider_id == owned.get("provider_id")
                )
                and (not args.model_name or args.model_name == owned.get("model_name")),
                "MODEL_DEPENDENCY_TARGET_CHANGED",
            )
            return verified_route(cloud, owned, owned.get("model_name"))
        if args.model_provider_id:
            _require_no_pending_model_creation(
                Path(args.run_dir) / "model-dependencies"
            )
    if not preview or args.model_provider_id:
        routes = cloud.model_routes(args)
        if routes:
            return routes[0]
        require(not args.gateway_id, "MODEL_SELECTED_REFERENCE_NOT_FOUND")
    if (
        scenario in PAIRED_REFERENCE_SCENARIOS
        and getattr(args, "mode", "deploy") == "plan"
    ):
        raise Blocked("MODEL_NEW_ROUTE_REQUIRES_DEPLOY")
    if before_create is not None:
        before_create()
    options = {"after_creation": after_creation} if after_creation is not None else {}
    return ensure(args, cloud, scenario=scenario, **options)
