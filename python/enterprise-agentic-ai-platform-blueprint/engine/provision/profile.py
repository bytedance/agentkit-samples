"""Schema-2 Runtime profile validation shared by the S01 and S02 deliveries."""

import json
import re

from engine.errors import require


def read_config(path):
    return validate_config(json.loads(path.read_text()))


def validate_launch_profile(obj, case):
    """Shared offline portion of S01/S02 validation. Role policies and migration are checked by the runner."""
    require(
        isinstance(obj, dict) and obj.get("environment") in ("customer", "validation"),
        case.upper() + "_ENVIRONMENT_REQUIRED",
    )
    require(isinstance(obj.get("terraform"), dict), "TERRAFORM_INPUT_FIELDS")
    cfg = dict(obj["terraform"])
    gateway = cfg.pop("runtime_gateway_id", None)
    require(
        gateway is None
        or isinstance(gateway, str)
        and re.fullmatch(r"g-[A-Za-z0-9]+", gateway),
        case.upper() + "_EXCLUSIVE_RUNTIME_GATEWAY_ID_INVALID",
    )
    if case == "s01":
        gateway_create = cfg.pop("runtime_gateway_create", None)
        if gateway_create is not None:
            code = "S01_EXCLUSIVE_RUNTIME_GATEWAY_CREATE_INVALID"
            require(isinstance(gateway_create, dict) and gateway is None, code)
            spec = gateway_create.get("spec_code")
            zones = gateway_create.get("zone_ids")
            require(
                isinstance(spec, str) and re.fullmatch(r"gateway_[a-z0-9_]+", spec),
                code,
            )
            require(
                isinstance(zones, list)
                and all(
                    isinstance(zone, str)
                    and re.fullmatch(r"[a-z]{2}-[a-z0-9]+-[a-z0-9]+", zone)
                    for zone in zones
                )
                and len(set(zones)) >= 2,
                code,
            )
    require(
        type(cfg.pop("runtime_role_create", False)) is bool,
        "RUNTIME_ROLE_CREATE_INVALID" if case == "s01" else "S02_ROLE_CREATE_INVALID",
    )
    cfg.pop("runtime_role_policy_document", None)
    normalized = dict(obj, environment="validation", terraform=cfg)
    if case == "s02":
        normalized.pop("application", None)
        normalized.pop("migration", None)
    validate_config(normalized)
    quota = cfg["model_token_quota"]
    require(
        type(quota.get("time_window")) is int
        and quota["time_window"] == 60
        and type(quota.get("value")) is int
        and quota["value"] > 0,
        "MODEL_TOKEN_QUOTA_INVALID",
    )
    return obj


def validate_config(obj):
    allowed = {
        "region",
        "delivery_run",
        "model_route",
        "model_token_quota",
        "runtime_image_build",
        "runtime_deployment",
        "consumer_reference",
        "tags",
        "runtime_model_key_version",
    }
    require(
        isinstance(obj, dict)
        and set(obj)
        == {"schema_version", "environment", "expected_account_id", "terraform"},
        "CONFIG_FIELDS",
    )
    require(
        obj["schema_version"] == 2 and obj["environment"] == "validation",
        "VALIDATION_ENVIRONMENT_REQUIRED",
    )
    require(
        isinstance(obj["expected_account_id"], str)
        and re.fullmatch(r"[0-9]{5,20}", obj["expected_account_id"]),
        "ACCOUNT_ID_FORMAT",
    )
    config = obj["terraform"]
    require(
        isinstance(config, dict) and "existing_consumer_id" not in config,
        "LEGACY_CONSUMER_CONFIG",
    )
    require("runtime_model_key" not in config, "MODEL_KEY_MUST_NOT_BE_IN_CONFIG")
    require(
        not {
            "model_key_reference",
            "identity_create",
            "s01_model_api_key",
            "s02_model_api_key",
        }
        & set(config),
        "LEGACY_IDENTITY_CONFIG_REQUIRES_REVIEW",
    )
    require(
        isinstance(config, dict)
        and {
            "region",
            "delivery_run",
            "model_route",
            "model_token_quota",
            "runtime_deployment",
        }
        <= set(config)
        <= allowed,
        "TERRAFORM_INPUT_FIELDS",
    )
    require(
        re.fullmatch(r"[a-z]{2}-[a-z0-9]+(-[a-z0-9]+)*", config["region"]),
        "REGION_FORMAT",
    )
    require(
        re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", config["delivery_run"]),
        "DELIVERY_RUN_FORMAT",
    )
    require(
        type(config.get("runtime_model_key_version", 1)) is int
        and config.get("runtime_model_key_version", 1) >= 1,
        "MODEL_KEY_VERSION_INVALID",
    )
    if "tags" in config:
        tags = config["tags"]
        require(
            isinstance(tags, dict)
            and all(
                isinstance(key, str)
                and key.strip()
                and key == key.strip()
                and key not in {"blueprint", "blueprint-version", "delivery-run"}
                and isinstance(value, str)
                and value.strip()
                for key, value in tags.items()
            ),
            "RESOURCE_TAGS_INVALID",
        )
    reference = config.get("consumer_reference")
    if "consumer_reference" in config and reference is not None:
        require(
            isinstance(reference, dict)
            and set(reference) == {"consumer_id", "api_key_id", "config_id"},
            "CONSUMER_REFERENCE_FIELDS",
        )
        require(
            all(
                isinstance(reference[name], str)
                and re.fullmatch(prefix + r"[A-Za-z0-9-]+", reference[name])
                for name, prefix in (
                    ("consumer_id", "gc-"),
                    ("api_key_id", "gck-"),
                    ("config_id", "c-"),
                )
            ),
            "CONSUMER_REFERENCE_IDS",
        )
    for name, keys in {
        "model_route": {
            "gateway_id",
            "provider_id",
            "model_id",
            "model_name",
            "api_base_url",
        },
        "model_token_quota": {"time_window", "value"},
        "runtime_deployment": {
            "image",
            "expected_image_digest",
            "role_name",
            "inbound_key_name",
        },
        "runtime_image_build": {
            "registry",
            "namespace",
            "repository",
            "existing_registry",
            "existing_namespace",
            "existing_repository",
            "public_endpoint",
            "tos_bucket",
            "cp_workspace_id",
            "cp_pipeline_id",
        },
    }.items():
        if name in config:
            require(
                isinstance(config[name], dict) and set(config[name]) <= keys,
                "INPUT_OBJECT_FIELDS",
            )
    require(
        set(config["model_route"])
        == {"gateway_id", "provider_id", "model_id", "model_name", "api_base_url"}
        and {"role_name", "inbound_key_name"} <= set(config["runtime_deployment"]),
        "INPUT_OBJECT_REQUIRED_FIELDS",
    )
    require(
        bool(config.get("runtime_image_build"))
        != bool(config["runtime_deployment"].get("image")),
        "CHOOSE_ONE_IMAGE_SOURCE",
    )
    if config.get("runtime_image_build"):
        require(
            {"registry", "namespace", "repository"}
            <= set(config["runtime_image_build"]),
            "CR_TARGET_REQUIRED",
        )
        for field in ("tos_bucket", "cp_workspace_id", "cp_pipeline_id"):
            value = config["runtime_image_build"].get(field)
            require(
                value is None
                or isinstance(value, str)
                and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{1,127}", value),
                "CLOUD_BUILD_REFERENCE_FORMAT",
            )
    else:
        require(
            re.fullmatch(
                r"sha256:[0-9a-f]{64}",
                config["runtime_deployment"].get("expected_image_digest", ""),
            ),
            "EXPECTED_DIGEST_REQUIRED",
        )
    return obj
