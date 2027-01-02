"""S04 automatic dependency contract. Cloud writes belong to Terraform."""

import json
import re

from delivery import Blocked, require

LEGACY_CP_TYPES = {"volcenginecc_cp_workspace", "volcenginecc_cp_pipeline"}
LEGACY_TYPES = {
    "volcenginecc_tos_object",
    "volcenginecc_agentkit_knowledge_base",
    "volcenginecc_viking_knowledge_collection",
    "volcenginecc_viking_knowledge_document",
    "volcenginecc_id_s04_loopback_client",
}
CLIENT = "volcenginecc_id_user_pool_client"
UID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
CALLBACK = "http://localhost:18764/callback"
OPENVIKING_FIELDS = {
    "collection_id": r"ov-[a-z0-9-]{4,63}",
    "space_id": r"[A-Za-z0-9_-]{1,128}",
    "user_id": r"[A-Za-z0-9_-]{1,128}",
    "agent_id": r"[A-Za-z0-9_-]{1,128}",
    "knowledge_uri": r"viking://resources/s04-[a-z0-9-]+(/[A-Za-z0-9_-][A-Za-z0-9_.-]{0,127})*",
    "key_secret_name": r"[A-Za-z0-9/_+=.@-]{2,128}",
    "key_version_id": r"[a-f0-9]{8}(-[a-f0-9]{4}){3}-[a-f0-9]{12}",
}


def check_build_ownership(addresses):
    require(
        not any(address.split(".")[0] in LEGACY_CP_TYPES for address in addresses),
        "S04_LEGACY_CP_STATE_REQUIRES_ORIGINAL_TEMPLATE",
    )
    require(
        not any(
            address.split(".")[0] in LEGACY_TYPES
            or address == "volcenginecc_id_user_pool.demo"
            or address.startswith("volcenginecc_id_user.demo[")
            or address.startswith("volcenginecc_tos_bucket.corpus")
            for address in addresses
        ),
        "S04_LEGACY_CUSTOMER_STATE_REQUIRES_ORIGINAL_TEMPLATE",
    )


SCHEMAS = {
    "volcenginecc_vpc_vpc": {"vpc_name", "cidr_block", "tags"},
    "volcenginecc_vpc_subnet": {
        "vpc_id",
        "subnet_name",
        "zone_id",
        "cidr_block",
        "tags",
    },
    "volcenginecc_agentkit_session_store": {
        "name",
        "provider_type",
        "vpc_config",
        "session_store_id",
    },
    "volcenginecc_iam_role": {"role_name", "trust_policy_document", "policies", "tags"},
    "volcenginecc_iam_policy": {
        "policy_name",
        "policy_type",
        "policy_document",
        "policy_roles",
    },
    "volcenginecc_cr_registry": {"name", "type", "endpoint", "tags"},
    "volcenginecc_cr_name_space": {"registry", "name"},
    "volcenginecc_cr_repository": {"registry", "namespace", "name", "access_level"},
    "volcenginecc_tos_bucket": {"name", "acl_grant", "tags"},
    CLIENT: {
        "user_pool_uid",
        "name",
        "client_uid",
        "client_type",
        "allowed_callback_urls",
        "development_mode_enabled",
    },
}
ADDRESSES = {
    "volcenginecc_tos_bucket.build[0]",
    "volcenginecc_vpc_vpc.network[0]",
    "volcenginecc_vpc_subnet.network[0]",
    "volcenginecc_agentkit_session_store.session[0]",
    "volcenginecc_iam_role.runtime[0]",
    "volcenginecc_iam_policy.runtime_supplement[0]",
    "volcenginecc_cr_registry.image[0]",
    "volcenginecc_cr_name_space.image[0]",
    CLIENT + ".demo",
    "volcenginecc_iam_policy.openviking[0]",
    "volcenginecc_cr_repository.image[0]",
    "terraform_data.publish_image[0]",
    *{'volcenginecc_agentkit_runtime.node["' + n + '"]' for n in ("writer", "reader")},
}


def openviking_references(cfg):
    settings = cfg.get("openviking")
    require(
        isinstance(settings, dict)
        and set(settings) == set(OPENVIKING_FIELDS)
        and all(
            isinstance(settings[k], str) and re.fullmatch(pattern, settings[k])
            for k, pattern in OPENVIKING_FIELDS.items()
        ),
        "S04_OPENVIKING_REFERENCES_REQUIRED",
    )
    return dict(settings)


def identity_references(cfg):
    refs = cfg.get("references", {})
    identity = refs.get("identity") if isinstance(refs, dict) else None
    require(
        isinstance(identity, dict)
        and set(identity) == {"pool_uid", "user_a_uid", "user_b_uid"}
        and all(
            isinstance(uid, str) and re.fullmatch(UID, uid) for uid in identity.values()
        )
        and identity["user_a_uid"] != identity["user_b_uid"],
        "S04_CUSTOMER_IDENTITY_REFERENCES_REQUIRED",
    )
    return identity


def validate(cfg):
    require(
        isinstance(cfg, dict)
        and set(cfg)
        <= {
            "schema_version",
            "environment",
            "expected_account_id",
            "region",
            "name",
            "references",
            "openviking",
            "document_scope",
        }
        and {"schema_version", "environment", "expected_account_id", "region", "name"}
        <= set(cfg),
        "S04_CUSTOMER_CONFIG_FIELDS",
    )
    require(
        type(cfg["schema_version"]) is int
        and cfg["schema_version"] == 2
        and cfg["environment"] in ("validation", "customer-test")
        and cfg["region"] == "cn-beijing"
        and isinstance(cfg["expected_account_id"], str)
        and re.fullmatch(r"[0-9]{4,32}", cfg["expected_account_id"])
        and isinstance(cfg["name"], str)
        and re.fullmatch(r"s04-[a-z0-9][a-z0-9-]{2,20}[a-z0-9]", cfg["name"]),
        "S04_CUSTOMER_CONFIG_SCOPE",
    )
    refs = cfg.get("references", {})
    require(
        type(cfg.get("document_scope", False)) is bool
        and not cfg.get("document_scope"),
        "S04_DOCUMENT_SCOPE_REQUIRES_LEGACY_TEMPLATE",
    )
    require(isinstance(refs, dict), "S04_CUSTOMER_REFERENCES")
    require(
        not {"knowledge_id", "bucket"} & set(refs),
        "S04_LEGACY_CUSTOMER_CONFIG_REQUIRES_ORIGINAL_TEMPLATE",
    )
    require(
        set(refs)
        <= {
            "network",
            "session_store_id",
            "runtime_role",
            "registry",
            "namespace",
            "identity",
        },
        "S04_CUSTOMER_REFERENCES",
    )
    identity_references(cfg)
    for key, value in refs.items():
        if key == "identity":
            continue
        if key == "network":
            require(
                isinstance(value, dict)
                and set(value) == {"vpc_id", "subnet_id"}
                and all(
                    isinstance(value[k], str)
                    and re.fullmatch(p + r"[A-Za-z0-9-]+", value[k])
                    for k, p in (("vpc_id", "vpc-"), ("subnet_id", "subnet-"))
                ),
                "S04_CUSTOMER_NETWORK_REFERENCE",
            )
        else:
            patterns = {
                "session_store_id": r"ss-[A-Za-z0-9-]+",
                "runtime_role": r"[A-Za-z0-9+=,.@_-]{1,64}",
                "registry": r"[a-z][a-z0-9-]{1,28}[a-z0-9]",
                "namespace": r"[a-z0-9][a-z0-9._-]{1,89}",
            }
            require(
                isinstance(value, str) and re.fullmatch(patterns[key], value),
                "S04_CUSTOMER_REFERENCE_VALUE",
            )
    require(
        "namespace" not in refs or "registry" in refs, "S04_CUSTOMER_CR_REFERENCE_PAIR"
    )
    require(
        "session_store_id" not in refs or "network" in refs,
        "S04_CUSTOMER_SESSION_NETWORK",
    )
    return {**cfg, "references": dict(refs), "openviking": openviking_references(cfg)}


def validate_public_config(cfg, *, region=None, account=None):
    """Reject unsupported input before account discovery or workstation setup."""
    require(
        isinstance(cfg, dict)
        and type(cfg.get("schema_version")) is int
        and cfg["schema_version"] == 2,
        "S04_PUBLIC_V2_CONFIG_REQUIRED",
    )
    require(
        "region" not in cfg or isinstance(cfg["region"], str),
        "S04_CUSTOMER_CONFIG_FIELDS",
    )
    validate(
        {
            **cfg,
            "region": region or cfg.get("region", "cn-beijing"),
            "expected_account_id": cfg.get("expected_account_id", account or "0000"),
        }
    )


def secret_trn(cfg):
    return f"trn:kms:cn-beijing:{cfg['expected_account_id']}:secrets/{cfg['openviking']['key_secret_name']}"


def secret_policy(cfg):
    return {
        "Statement": [
            {
                "Effect": "Allow",
                "Action": ["kms:GetSecretValue"],
                "Resource": [secret_trn(cfg)],
            }
        ]
    }


def check_schema(schemas):
    require(set(SCHEMAS) <= set(schemas), "S04_CUSTOMER_PROVIDER_RESOURCES_MISSING")
    for name, fields in SCHEMAS.items():
        attrs = ((schemas.get(name) or {}).get("block") or {}).get("attributes") or {}
        require(fields <= set(attrs), "S04_CUSTOMER_PROVIDER_SCHEMA")
    require(
        "response_json"
        not in schemas["volcenginecc_agentkit_session_store"]["block"]["attributes"],
        "S04_CUSTOMER_PROVIDER_SECRET_SCHEMA",
    )
    attrs = schemas[CLIENT]["block"]["attributes"]
    require(
        not {"client_secret", "password", "response_json"} & set(attrs),
        "S04_CUSTOMER_PROVIDER_SECRET_SCHEMA",
    )


def expected_addresses(cfg, cloud_image=None):
    refs = cfg["references"]
    excluded = set()
    if not cfg.get("runtime_role_policy_document"):
        excluded.add("volcenginecc_iam_policy.runtime_supplement[0]")
    for key, addresses in {
        "network": {
            "volcenginecc_vpc_vpc.network[0]",
            "volcenginecc_vpc_subnet.network[0]",
        },
        "session_store_id": {"volcenginecc_agentkit_session_store.session[0]"},
        "runtime_role": {
            "volcenginecc_iam_role.runtime[0]",
            "volcenginecc_iam_policy.openviking[0]",
        },
        "registry": {"volcenginecc_cr_registry.image[0]"},
        "namespace": {"volcenginecc_cr_name_space.image[0]"},
    }.items():
        if key in refs:
            excluded.update(addresses)
    if cloud_image is None or cloud_image.get("tos_bucket") is not None:
        excluded.add("volcenginecc_tos_bucket.build[0]")
    return ADDRESSES - excluded


def check_actions(obj, cfg=None, cloud_image=None):
    rows = obj.get("resource_changes")
    require(
        isinstance(rows, list) and all(isinstance(r, dict) for r in rows),
        "S04_CUSTOMER_PLAN_RESOURCES",
    )
    require(
        all(
            r.get("mode", "managed") == "managed"
            or (
                r.get("address") == "data.external.published_image[0]"
                and r.get("type") == "external"
                and r.get("change", {}).get("actions") in (["read"], ["no-op"])
            )
            for r in rows
        ),
        "S04_CUSTOMER_PLAN_DATA_SCOPE",
    )
    managed = [r for r in rows if r.get("mode", "managed") == "managed"]
    addresses = [r.get("address") for r in managed]
    require(
        len(addresses) == len(set(addresses)) and set(addresses) <= ADDRESSES,
        "S04_CUSTOMER_PLAN_SCOPE",
    )
    if cfg is not None:
        require(
            set(addresses) == expected_addresses(cfg, cloud_image),
            "S04_CUSTOMER_PLAN_SCOPE",
        )
    for row in managed:
        require(
            row.get("type")
            == row["address"].removeprefix("module.runtime.").split(".")[0]
            and (row.get("change") or {}).get("actions") in (["create"], ["no-op"]),
            "S04_CUSTOMER_PLAN_ACTION",
        )
        after = (row.get("change") or {}).get("after") or {}
        if cfg is not None and row["address"] == "volcenginecc_tos_bucket.build[0]":
            require(
                after.get("name") == "agentkit-build-" + cfg["name"]
                and (after.get("acl_grant") or {}).get("acl") == "private",
                "S04_BUILD_BUCKET_SCOPE",
            )
        if cfg is not None and row["type"] == "volcenginecc_agentkit_runtime":
            node = row["address"].split('["')[1].removesuffix('"]')
            require(
                (
                    row["change"]["actions"] != ["create"]
                    or after.get("release_enable") is None
                )
                and all(
                    after.get(k) == v
                    for k, v in {
                        "name": cfg["name"] + "-" + node,
                        "gateway_mode": "Shared",
                        "apmplus_enable": True,
                        "min_instance": 0,
                        "max_instance": 1,
                        "cpu_milli": 2000,
                        "memory_mb": 4096,
                        "max_concurrency": 10,
                        "artifact_type": "image",
                    }.items()
                ),
                "S04_CUSTOMER_RUNTIME_LIMITS",
            )
            expected_env = {
                "S04_KNOWLEDGE_BACKEND": "openviking",
                **{
                    "S04_OPENVIKING_" + k.upper(): v
                    for k, v in cfg["openviking"].items()
                },
            }
            rows = after.get("envs") or []
            env = {row.get("key"): row.get("value") for row in rows}
            require(
                after.get("knowledge_id") is None
                and len(rows) == len(env)
                and {
                    k: v
                    for k, v in env.items()
                    if k in expected_env or (k or "").startswith("S04_OPENVIKING_")
                }
                == expected_env
                and "S04_KNOWLEDGE_ACCESS_POLICY" not in env,
                "S04_OV_CUSTOMER_RUNTIME_PLAN",
            )
        if (
            cfg is not None
            and row["address"] == "volcenginecc_iam_policy.openviking[0]"
        ):
            try:
                policy = json.loads(after.get("policy_document") or "{}")
            except (ValueError, TypeError):
                raise Blocked("S04_OV_KMS_POLICY_PLAN") from None
            require(
                after.get("policy_name") == cfg["name"] + "-openviking-secret"
                and policy == secret_policy(cfg)
                and [r.get("name") for r in after.get("policy_roles") or []]
                == [cfg["name"] + "-runtime"],
                "S04_OV_KMS_POLICY_PLAN",
            )
        if cfg is not None and row["type"] == CLIENT:
            require(
                after.get("name") == cfg["name"] + "-login"
                and after.get("user_pool_uid")
                == cfg["references"]["identity"]["pool_uid"]
                and after.get("client_type") == "WEB_APPLICATION"
                and after.get("allowed_callback_urls") == [CALLBACK]
                and after.get("development_mode_enabled") is True,
                "S04_CUSTOMER_CLIENT_PLAN",
            )
    return managed
