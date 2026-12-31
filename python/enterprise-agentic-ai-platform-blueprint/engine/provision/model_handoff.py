"""Verified model identity handoffs and consumer-use receipts, not resource state."""

import json
from pathlib import Path
import re
import time

from engine.verify import fundamentals as f
from engine.errors import Blocked, digest, require
from engine.provision.scope_draft import write_private

FIELDS = {
    "schema_version",
    "source",
    "expected_account_id",
    "region",
    "producer_run_dir",
    "producer_input_sha256",
    "consumer_reference",
    "allowed_route",
    "restricted_route",
    "control_consumer",
    "quota",
    "verification_receipt_file",
    "verification_receipt_sha256",
    "created_receipt_sha256",
    "zero_change_plan_file",
    "zero_change_plan_sha256",
}


def known_decision_id(value):
    if not f.valid_id(value):
        return False
    normalized = re.sub(r"[^a-z0-9]", "", value.casefold())
    return (
        normalized
        not in {
            "",
            "unknown",
            "tbd",
            "todo",
            "none",
            "null",
            "na",
            "placeholder",
            "notavailable",
            "notapplicable",
            "unverified",
            "pending",
            "policyid",
            "decisionid",
            "yourpolicyid",
            "yourdecisionid",
            "replaceme",
            "changeme",
            "fillme",
            "yourid",
        }
        and not set(re.split(r"[_.:-]", value.casefold()))
        & {
            "unknown",
            "tbd",
            "todo",
            "placeholder",
            "pending",
            "null",
            "none",
            "unverified",
            "na",
        }
        and not any(
            marker in normalized for marker in ("replaceme", "changeme", "fillme")
        )
    )


def correlate_decision(records, config, ref, evidence, *, input_config=None):
    matches = [row for row in records if row.get("case") == "B-M1"]
    require(len(matches) == 1, "F03_MATRIX_CASES_INCOMPLETE")
    denied = matches[0]
    if denied["status"] == "failed":
        return
    denied.update(status="blocked", code="F03_POLICY_DECISION_EVIDENCE_REQUIRED")
    for key in (
        "policy_id",
        "decision_id",
        "decision_source",
        "decision_export_sha256",
    ):
        denied.pop(key, None)
    if not denied.get("request_id") or evidence is None:
        return
    require(
        isinstance(evidence, dict)
        and set(evidence) == {"schema_version", "source", "input_sha256", "decisions"}
        and type(evidence["schema_version"]) is int
        and evidence["schema_version"] == 1
        and evidence["source"] == "platform-authorization-export"
        and evidence["input_sha256"]
        == f.fingerprint(config if input_config is None else input_config)
        and isinstance(evidence["decisions"], list),
        "F03_POLICY_DECISION_EXPORT_INVALID",
    )
    matches = [
        row
        for row in evidence["decisions"]
        if isinstance(row, dict) and row.get("request_id") == denied["request_id"]
    ]
    require(len(matches) == 1, "F03_POLICY_DECISION_REQUEST_MISMATCH")
    row = matches[0]
    require(
        set(row)
        == {
            "request_id",
            "consumer_id",
            "gateway_id",
            "model_id",
            "decision",
            "reason",
            "policy_id",
            "decision_id",
            "observed_at",
        }
        and row["consumer_id"] == ref["consumer_id"]
        and row["gateway_id"] == config["restricted_route"]["gateway_id"]
        and row["model_id"] == config["restricted_route"]["model_id"]
        and row["decision"] == "deny"
        and row["reason"] == "authorization"
        and known_decision_id(row["policy_id"])
        and known_decision_id(row["decision_id"])
        and type(row["observed_at"]) is int
        and abs(row["observed_at"] - denied["observed_at"]) <= 60,
        "F03_POLICY_DECISION_BINDING_MISMATCH",
    )
    positive = {row["case"]: row for row in records}
    require({"A-M1", "B-M2"} <= set(positive), "F03_MATRIX_CASES_INCOMPLETE")
    if denied["http"] == 403 and all(
        positive[name]["status"] == "passed" for name in ("A-M1", "B-M2")
    ):
        denied.update(
            status="passed",
            code=None,
            policy_id=row["policy_id"],
            decision_id=row["decision_id"],
            decision_source="platform-authorization-export",
            decision_export_sha256=f.fingerprint(evidence),
        )


def model_request(route, key):
    from engine.provision.cloud import trusted_url
    from engine.verify.data_plane import exchange

    status, rid, raw = exchange(
        trusted_url(route["api_base_url"]) + "/chat/completions",
        key=key,
        data={
            "model": route["model_name"],
            "messages": [{"role": "user", "content": "Reply with OK."}],
            "max_tokens": 32,
            "stream": False,
        },
    )
    if status != 200:
        return status, rid, False
    obj = json.loads(raw)
    tokens = obj.get("usage", {}).get("total_tokens")
    return (
        status,
        rid,
        obj.get("model") == route["model_name"]
        and bool(obj.get("choices"))
        and type(tokens) is int
        and tokens > 0,
    )


def control_key(cloud, handoff):
    """A keeps its original authorization; only newly created B uses minimum scope checks."""
    ref = handoff["control_consumer"]
    original = f.private_json(
        Path(handoff["producer_run_dir"]) / "original-baseline.json"
    )
    require(
        original.get("input_sha256") == handoff["producer_input_sha256"],
        "MODEL_CONTROL_BASELINE_MISMATCH",
    )
    identity, _, _ = cloud.agent(
        "GetGatewayConsumer", {"ConsumerId": ref["consumer_id"]}
    )
    policy, _, _ = cloud.agent(
        "GetModelGatewayConsumerConfig", {"ConsumerId": ref["config_id"]}
    )
    secret, _, _ = cloud.agent(
        "GetGatewayConsumerApiKey", {"ConsumerApiKeyId": ref["api_key_id"]}
    )
    identity, policy, secret = (
        identity["Consumer"],
        policy["Consumer"],
        secret["ConsumerApiKey"],
    )
    require(
        identity.get("ConsumerId") == ref["consumer_id"]
        and identity.get("Enable") is True
        and policy.get("ConsumerId") == ref["config_id"]
        and policy.get("ModelGatewayId") == handoff["restricted_route"]["gateway_id"]
        and policy.get("ConsumerSource")
        == {"Type": "GatewayConsumer", "ResourceId": ref["consumer_id"]}
        and secret.get("ConsumerId") == ref["consumer_id"]
        and secret.get("ConsumerApiKeyId") == ref["api_key_id"],
        "MODEL_CONTROL_REFERENCE_MISMATCH",
    )
    require(
        f.fingerprint(
            {key: policy.get(key) for key in ("AuthzConfig", "RateLimitConfig")}
        )
        == original.get("policy_sha256"),
        "MODEL_CONTROL_AUTHORIZATION_CHANGED",
    )
    key = secret.get("ApiKey")
    require(
        isinstance(key, str)
        and 0 < len(key) <= 256
        and not any(char.isspace() for char in key),
        "MODEL_CONTROL_KEY_INVALID",
    )
    return key


def load_handoff(path, account, region):
    value = f.private_json(Path(path))
    require(
        set(value) == FIELDS
        and type(value["schema_version"]) is int
        and value["schema_version"] == 1
        and value["source"] == "f03-dedicated-identity"
        and value["expected_account_id"] == account
        and value["region"] == region,
        "MODEL_HANDOFF_TARGET_MISMATCH",
    )
    from engine.provision.cloud import trusted_url

    require(
        type(value["quota"]) is int and 0 < value["quota"] <= 1000000,
        "MODEL_HANDOFF_QUOTA_INVALID",
    )
    for reference in (value["consumer_reference"], value["control_consumer"]):
        require(
            isinstance(reference, dict)
            and set(reference)
            in (
                {"consumer_id", "api_key_id", "config_id"},
                {"consumer_id", "api_key_id", "config_id", "quota"},
            )
            and all(
                f.valid_id(reference.get(key), prefix + r"[A-Za-z0-9-]+")
                for key, prefix in (
                    ("consumer_id", "gc-"),
                    ("api_key_id", "gck-"),
                    ("config_id", "c-"),
                )
            ),
            "MODEL_HANDOFF_REFERENCE_INVALID",
        )
    require(
        type(value["control_consumer"].get("quota")) is int
        and value["control_consumer"]["quota"] > 0,
        "MODEL_HANDOFF_REFERENCE_INVALID",
    )
    require(
        all(
            value["consumer_reference"].get(key) != value["control_consumer"][key]
            for key in ("consumer_id", "api_key_id", "config_id")
        ),
        "MODEL_HANDOFF_IDENTITIES_MUST_DIFFER",
    )
    for route in (value["allowed_route"], value["restricted_route"]):
        require(
            isinstance(route, dict)
            and set(route)
            == {"gateway_id", "provider_id", "model_id", "model_name", "api_base_url"}
            and all(
                f.valid_id(route[key])
                for key in ("gateway_id", "provider_id", "model_id", "model_name")
            ),
            "MODEL_HANDOFF_ROUTE_INVALID",
        )
        trusted_url(route["api_base_url"])
    require(
        value["allowed_route"]["gateway_id"] == value["restricted_route"]["gateway_id"]
        and value["allowed_route"]["api_base_url"]
        == value["restricted_route"]["api_base_url"]
        and value["allowed_route"]["model_name"]
        != value["restricted_route"]["model_name"],
        "MODEL_HANDOFF_ROUTE_INVALID",
    )
    directory = Path(value["producer_run_dir"])
    require(
        directory.is_absolute()
        and not directory.is_symlink()
        and directory.is_dir()
        and not directory.stat().st_mode & 0o077
        and not directory.resolve().is_relative_to(f.ROOT),
        "MODEL_HANDOFF_PRODUCER_DIRECTORY_INVALID",
    )
    for name in (
        "producer_input_sha256",
        "verification_receipt_sha256",
        "created_receipt_sha256",
        "zero_change_plan_sha256",
    ):
        require(
            f.valid_id(value[name], r"[a-f0-9]{64}"), "MODEL_HANDOFF_DIGEST_INVALID"
        )
    verification = Path(value["verification_receipt_file"])
    zero = Path(value["zero_change_plan_file"])
    require(
        verification.parent == directory
        and zero.parent == directory
        and not zero.is_symlink()
        and zero.is_file()
        and zero.suffix == ".tfplan",
        "MODEL_HANDOFF_EVIDENCE_PATH_INVALID",
    )
    receipt = f.private_json(verification)
    created = f.private_json(directory / "created.json")
    require(
        digest(verification.read_bytes()) == value["verification_receipt_sha256"]
        and digest((directory / "created.json").read_bytes())
        == value["created_receipt_sha256"]
        and digest(zero.read_bytes()) == value["zero_change_plan_sha256"]
        and receipt.get("input_sha256")
        == created.get("input_sha256")
        == value["producer_input_sha256"]
        and receipt.get("status") == "passed"
        and receipt.get("scope") == "f03-dedicated-identity"
        and receipt.get("consumer_reference")
        == created.get("consumer_reference")
        == value["consumer_reference"],
        "MODEL_HANDOFF_EVIDENCE_MISMATCH",
    )
    rows = {row["case"]: row for row in receipt.get("cases", [])}
    require(
        len(receipt.get("cases", [])) == 5
        and set(rows) == {"A-M1", "A-M2", "B-M1", "B-M2", "original-application"}
        and all(
            row.get("status") == "passed" and row.get("request_id")
            for row in rows.values()
        )
        and known_decision_id(rows["B-M1"].get("policy_id"))
        and known_decision_id(rows["B-M1"].get("decision_id")),
        "MODEL_HANDOFF_VERIFICATION_REQUIRED",
    )
    attempt_path = Path(created.get("apply_receipt", ""))
    require(
        attempt_path.parent == directory / "scope-attempts",
        "MODEL_HANDOFF_CREATION_REQUIRED",
    )
    attempt = f.private_json(attempt_path)
    require(
        attempt.get("status") == "applied"
        and attempt.get("scenario") == "f03"
        and attempt.get("plan_sha256") == created.get("plan_sha256"),
        "MODEL_HANDOFF_CREATION_REQUIRED",
    )
    expected = {
        "volcenginecc_agentkit_" + kind + ".f03"
        for kind in (
            "gateway_consumer",
            "gateway_consumer_api_key",
            "model_gateway_consumer_config",
        )
    }
    require(
        {
            row["address"]
            for row in attempt.get("changes", [])
            if row.get("actions") == ["create"]
        }
        == expected,
        "MODEL_HANDOFF_CREATION_REQUIRED",
    )
    binding = f.private_json(directory / "f03-input.json")
    require(
        binding.get("input_sha256") == value["producer_input_sha256"],
        "MODEL_HANDOFF_INPUT_CHANGED",
    )
    original = f.private_json(directory / "f03-config.json")
    require(
        f.fingerprint(original) == value["producer_input_sha256"],
        "MODEL_HANDOFF_INPUT_CHANGED",
    )
    require(
        all(
            original.get(key) == value[key]
            for key in (
                "expected_account_id",
                "region",
                "allowed_route",
                "restricted_route",
                "control_consumer",
                "quota",
            )
        ),
        "MODEL_HANDOFF_FIELDS_MISMATCH",
    )
    require(
        receipt.get("zero_change_plan")
        == {
            "file": str(zero),
            "sha256": value["zero_change_plan_sha256"],
            "status": "no_changes",
        },
        "MODEL_HANDOFF_ZERO_PLAN_MISMATCH",
    )
    for case, consumer, route in (
        ("A-M1", value["control_consumer"], value["restricted_route"]),
        ("A-M2", value["control_consumer"], value["allowed_route"]),
        ("B-M1", value["consumer_reference"], value["restricted_route"]),
        ("B-M2", value["consumer_reference"], value["allowed_route"]),
    ):
        require(
            rows[case].get("consumer_id") == consumer["consumer_id"]
            and rows[case].get("model_id") == route["model_id"],
            "MODEL_HANDOFF_MATRIX_TARGET_MISMATCH",
        )
    return value


def write_handoff(path, directory, config, verification, zero):
    require(
        Path(path).is_absolute() and not Path(path).resolve().is_relative_to(f.ROOT),
        "MODEL_HANDOFF_PRIVATE_OUTPUT_REQUIRED",
    )
    value = {
        "schema_version": 1,
        "source": "f03-dedicated-identity",
        "expected_account_id": config["expected_account_id"],
        "region": config["region"],
        "producer_run_dir": str(directory),
        "producer_input_sha256": f.fingerprint(config),
        "consumer_reference": f.receipt(directory, "created", config)[
            "consumer_reference"
        ],
        **{
            key: config[key]
            for key in (
                "allowed_route",
                "restricted_route",
                "control_consumer",
                "quota",
            )
        },
        "verification_receipt_file": str(verification),
        "verification_receipt_sha256": digest(verification.read_bytes()),
        "created_receipt_sha256": digest((directory / "created.json").read_bytes()),
        "zero_change_plan_file": str(zero),
        "zero_change_plan_sha256": digest(zero.read_bytes()),
    }
    f.report.assert_no_secrets(value)
    # Validate the assembled handoff through the same reader before publishing it.
    temporary = directory / ("handoff-check-" + str(time.time_ns()) + ".json")
    write_private(temporary, json.dumps(value).encode())
    try:
        load_handoff(temporary, config["expected_account_id"], config["region"])
        write_private(Path(path), json.dumps(value, sort_keys=True).encode())
    finally:
        temporary.unlink()
    return value


def claim_use(handoff, consumer_run, config, *, create_plan_sha256=None):
    require(
        f.valid_id(create_plan_sha256, r"[a-f0-9]{64}"),
        "MODEL_USE_CREATION_PLAN_REQUIRED",
    )
    claim = {
        "schema_version": 2,
        "source": "f02-runtime-consumption",
        "producer_input_sha256": handoff["producer_input_sha256"],
        "consumer_reference": handoff["consumer_reference"],
        "consumer_run_dir": str(consumer_run),
        "consumer_input_sha256": f.fingerprint(config),
        "create_plan_sha256": create_plan_sha256,
    }
    path = Path(handoff["producer_run_dir"]) / (
        "model-use-" + f.fingerprint(claim)[:24] + ".json"
    )
    if path.exists():
        require(f.private_json(path) == claim, "MODEL_USE_CLAIM_CHANGED")
    else:
        write_private(path, json.dumps(claim).encode())
    return path


RUNTIME_ADDRESS = "volcenginecc_agentkit_runtime.f02"


def runtime_attempts(run, records=None):
    """Pair each F02 create with its latest delete attempt, retaining failed outcomes."""
    if records is None:
        from engine.provision.authorization import (
            ScopeAuthorization,
            scope_attempt_paths,
        )

        records = (
            ScopeAuthorization.record(path)
            for path in scope_attempt_paths(run / "scope-attempts")
        )
    attempts = {}
    active = None
    for row in records:
        if row.get("scenario") != "f02":
            continue
        require(
            row.get("status") in ("applied", "failed_requires_new_plan"),
            "F02_APPLY_OUTCOME_UNKNOWN",
        )
        changes = row.get("changes", [])
        require(
            isinstance(changes, list)
            and len(changes) == 1
            and isinstance(changes[0], dict)
            and changes[0].get("address") == RUNTIME_ADDRESS
            and changes[0].get("actions") in (["create"], ["delete"]),
            "F02_RECOVERY_OUTSIDE_SCOPE",
        )
        sha = row.get("plan_sha256")
        require(f.valid_id(sha, r"[a-f0-9]{64}"), "F02_CREATION_PLAN_REQUIRED")
        if changes[0]["actions"] == ["create"]:
            require(
                sha not in attempts
                and (active is None or attempts[active] is not None),
                "F02_PREVIOUS_CREATE_REQUIRES_CLEANUP",
            )
            active = sha
            attempts[active] = None
        else:
            require(active is not None, "F02_RELEASE_DELETE_RECEIPT_REQUIRED")
            if row["status"] != "applied":
                require(
                    row.get("phase") == "destroy"
                    and f.valid_id(row.get("authorization_sha256"), r"[a-f0-9]{64}"),
                    "F02_RELEASE_DELETE_RECEIPT_REQUIRED",
                )
            attempts[active] = row
            if row["status"] == "applied":
                active = None
    return attempts


def runtime_proof(run, input_sha, sha):
    created = run / ("created-" + sha + ".json")
    ids = set()
    if created.exists() or created.is_symlink():
        proof = f.private_json(created)
        require(
            proof.get("schema_version") == 1
            and proof.get("input_sha256") == input_sha
            and proof.get("plan_sha256") == sha,
            "F02_CREATION_PLAN_MISMATCH",
        )
        ids.add(proof.get("outputs", {}).get("runtime_id"))
    for path in run.glob("reconciled-*.json"):
        proof = f.private_json(path)
        if proof.get("plan_sha256") == sha:
            require(
                proof.get("schema_version") == 1
                and proof.get("input_sha256") == input_sha,
                "F02_RECOVERY_PLAN_MISMATCH",
            )
            ids.add(proof.get("runtime_id"))
    require(
        len(ids) == 1 and f.valid_id(next(iter(ids)), r"r-[A-Za-z0-9-]+"),
        "MODEL_RELEASE_RUNTIME_MISMATCH",
    )
    return ids.pop()


def confirmed_release(run, input_sha, sha, deletion):
    release = f.private_json(run / ("model-release-" + sha + ".json"))
    runtime_id = runtime_proof(run, input_sha, sha)
    require(release.get("runtime_id") == runtime_id, "MODEL_RELEASE_RUNTIME_MISMATCH")
    require(deletion is not None, "F02_RELEASE_DELETE_RECEIPT_REQUIRED")
    absence = release.get("absence", {})
    # Older releases had only the create digest. Their ordered delete attempt
    # and the original, resource-specific absence evidence are still required.
    require(
        release.get("schema_version") == 1
        and release.get("status") == "passed"
        and release.get("input_sha256") == input_sha
        and release.get("create_plan_sha256") == sha
        and release.get("delete_plan_sha256", deletion["plan_sha256"])
        == deletion["plan_sha256"]
        and release.get("delete_attempt_status", deletion["status"])
        == deletion["status"]
        and absence.get("status") == "absent"
        and absence.get("http") == 404
        and absence.get("code") == "InvalidAgentKitRuntime.NotFound"
        and absence.get("runtime_id") == runtime_id
        and f.valid_id(absence.get("request_id"), r"[A-Za-z0-9_.-]{6,128}"),
        "F02_PREVIOUS_RELEASE_MISMATCH",
    )
    return release


def require_released(run, attempts, input_sha, handoff=None):
    for sha, deletion in attempts.items():
        require(deletion is not None, "F02_PREVIOUS_CREATE_REQUIRES_CLEANUP")
        path = run / ("model-release-" + sha + ".json")
        require(
            path.exists() and not path.is_symlink(), "F02_PREVIOUS_RELEASE_REQUIRED"
        )
        release = confirmed_release(run, input_sha, sha, deletion)
        if handoff is not None:
            require(
                release.get("producer_input_sha256") == handoff["producer_input_sha256"]
                and release.get("consumer_reference") == handoff["consumer_reference"],
                "F02_RELEASE_RECEIPT_MISMATCH",
            )


def active_creation(run, attempts, input_sha):
    """A failed delete alone never releases ownership. Keep its original receipt intact."""
    if not attempts:
        return None
    sha = next(reversed(attempts))
    deletion = attempts[sha]
    if deletion is None:
        return sha
    if deletion["status"] != "applied":
        if not (run / ("model-release-" + sha + ".json")).exists():
            return sha
        confirmed_release(run, input_sha, sha, deletion)
    return None


def check_released_consumers(directory, config, reference, cloud):
    from engine.provision.runtime_delivery import runtime_absence

    for path in sorted(directory.glob("model-use-*.json")):
        claim = f.private_json(path)
        require(
            claim.get("schema_version") == 2
            and claim.get("source") == "f02-runtime-consumption"
            and f.valid_id(claim.get("create_plan_sha256"), r"[a-f0-9]{64}")
            and claim.get("producer_input_sha256") == f.fingerprint(config)
            and claim.get("consumer_reference") == reference,
            "MODEL_USE_CLAIM_MISMATCH",
        )
        run = Path(claim["consumer_run_dir"])
        require(
            run.is_absolute()
            and not run.is_symlink()
            and not run.resolve().is_relative_to(f.ROOT),
            "MODEL_USE_DIRECTORY_INVALID",
        )
        sha = claim["create_plan_sha256"]
        try:
            release = confirmed_release(
                run, claim["consumer_input_sha256"], sha, runtime_attempts(run).get(sha)
            )
        except FileNotFoundError:
            raise Blocked("MODEL_CONSUMER_RELEASE_REQUIRED") from None
        require(
            release.get("producer_input_sha256") == claim["producer_input_sha256"]
            and release.get("consumer_reference") == reference,
            "MODEL_CONSUMER_NOT_RELEASED",
        )
        inbound = release.get("absence", {}).get("inbound_auth")
        if isinstance(inbound, dict):
            cid = inbound.get("inbound_auth_config_id")
            runtime_absence(
                cloud,
                release["runtime_id"],
                inbound_auth_config_ids=[cid] if isinstance(cid, str) and cid else None,
                check_inbound_auth=True,
            )
        else:
            runtime_absence(cloud, release["runtime_id"])
