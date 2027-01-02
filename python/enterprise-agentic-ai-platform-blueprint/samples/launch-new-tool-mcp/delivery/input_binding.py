"""Recover S03 input evidence from an applied plan; never modify State or grants."""

import itertools
import json
import os
from pathlib import Path
import re
import sys

sys.path.insert(1, str(Path(__file__).resolve().parents[3]))  # repository root
from engine.provision.authorization import ScopeAuthorization
from engine.errors import digest, require

BUILD_CONTEXT = Path(__file__).resolve().parents[1] / "runtime"
DEFAULTS = {
    "existing_registry": True,
    "existing_namespace": True,
    "public_endpoint": False,
    "runtime_role_create": False,
    "runtime_role_policy_document": None,
}


def encoded(config):
    return (json.dumps(config, indent=2) + "\n").encode()


def semantic(config):
    result = {**DEFAULTS, **config}
    result.pop("build_context", None)
    return result


def scope_digest(config):
    return digest(json.dumps(config, sort_keys=True).encode())


def same_scope(left, right):
    return scope_digest(semantic(left)) == scope_digest(semantic(right))


def matches_variables(previous, plan):
    variables = plan.get("variables", {})

    def same(left, right):
        return json.dumps(left, sort_keys=True) == json.dumps(right, sort_keys=True)

    return all(
        key in variables and same(variables[key].get("value"), value)
        for key, value in previous.items()
    ) and all(
        key not in variables or same(variables[key].get("value"), value)
        for key, value in DEFAULTS.items()
        if key not in previous
    )


def recover(current, receipt, plan, scope_sha=None):
    """Only checkout relocation and the five exact historical defaults may differ."""
    variables = plan.get("variables", {})
    context = variables.get("build_context", {}).get("value")
    require(
        isinstance(context, str)
        and context.endswith(
            ("/samples/launch-new-tool-mcp", "/samples/launch-new-tool-mcp/runtime")
        ),
        "S03_INPUT_MIGRATION_SOURCE_REQUIRED",
    )
    optional = [
        key
        for key, default in DEFAULTS.items()
        if key in current
        and type(current[key]) is type(default)
        and current[key] == default
    ]
    for count in range(len(optional) + 1):
        for omitted in itertools.combinations(optional, count):
            previous = {
                key: value for key, value in current.items() if key not in omitted
            }
            previous["build_context"] = context
            if (
                digest(encoded(previous)) == receipt.get("input_sha256")
                and (scope_sha is None or scope_digest(previous) == scope_sha)
                and matches_variables(previous, plan)
            ):
                require(
                    same_scope(previous, current), "S03_INPUT_MIGRATION_SCOPE_CHANGED"
                )
                return previous
    require(False, "S03_INPUT_MIGRATION_EVIDENCE_MISMATCH")


def retained(path, raw):
    """Create immutable private evidence, or verify identical existing bytes."""
    require(not path.is_symlink(), "S03_INPUT_MIGRATION_SYMLINK")
    if path.exists():
        require(path.read_bytes() == raw, "S03_INPUT_MIGRATION_EVIDENCE_CHANGED")
        return
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def preserve(run):
    path = run / "inputs.tfvars.json"
    if path.exists():
        raw = ScopeAuthorization.read(path)
        retained(run / ("input-source-" + digest(raw) + ".json"), raw)


def select_provider(run, binary, checksum):
    """Do not switch an existing run from an extended Provider to the Registry Provider."""
    from engine.bootstrap.official_provider import (
        require_fresh_run,
        require_designated_binary,
    )

    require_designated_binary(binary, checksum)
    require_fresh_run(run)


def reconcile_partial(tf, cloud, evidence_path=None):
    """Recover only a failed bootstrap whose sole successful write is its private CR repository."""
    from engine.provision.cloud import TIMEOUT, cloud_call
    import volcenginesdkcr as cr

    marker = tf.run / "bootstrap-partial-reconciliation.json"
    if marker.exists():
        proof = ScopeAuthorization.record(marker)
        review, evidence = proof["review"], proof["evidence"]
        source = tf.run / (
            "bootstrap-partial-source-" + review["plan_sha256"] + ".tfplan"
        )
    else:
        require(evidence_path is not None, "S03_PARTIAL_APPLY_EVIDENCE_REQUIRED")
        evidence = ScopeAuthorization.record(evidence_path)
        review = ScopeAuthorization.record(tf.run / "bootstrap-review.json")
        source = tf.run / "bootstrap.tfplan"
    sha = review.get("plan_sha256", "")
    require(
        re.fullmatch("[a-f0-9]{64}", sha)
        and source.is_file()
        and not source.is_symlink()
        and digest(source.read_bytes()) == sha,
        "S03_PARTIAL_APPLY_PLAN_MISMATCH",
    )
    attempt = ScopeAuthorization.record(tf.run / ("customer-attempt-" + sha + ".json"))
    require(
        review.get("status") == "failed_requires_new_plan"
        and attempt.get("status") == "failed_requires_new_plan"
        and attempt.get("phase") == "bootstrap"
        and attempt.get("plan_sha256") == sha
        and review.get("account_sha256") == digest(str(tf.expected_account_id).encode())
        and review.get("provider_sha256") == tf.checksum
        and review.get("input_sha256") == digest(tf.variables.read_bytes())
        and review.get("selected_references") == tf.config
        and evidence.get("planSha256") == sha
        and type(evidence.get("exit")) is int
        and evidence["exit"] > 0,
        "S03_PARTIAL_APPLY_BINDING_MISMATCH",
    )
    plan = json.loads(tf.call(["show", "-json", str(source)]).stdout)
    from engine.provision.terraform import inspect_plan
    from delivery import BOOTSTRAP

    require(
        plan.get("applyable") is True
        and inspect_plan(plan, BOOTSTRAP, targeted=True) == review.get("changes")
        and matches_variables(tf.config, plan),
        "S03_PARTIAL_APPLY_PLAN_MISMATCH",
    )
    events = evidence.get("resources")
    require(
        isinstance(events, list)
        and bool(events)
        and all(
            isinstance(row, dict)
            and row.get("address") in review["changes"]
            and row.get("action") == "create"
            and row.get("event") in ("apply_start", "apply_complete", "apply_errored")
            for row in events
        )
        and any(row["event"] == "apply_errored" for row in events),
        "S03_PARTIAL_APPLY_EVIDENCE_INVALID",
    )
    created = {row["address"] for row in events if row["event"] == "apply_complete"}
    require(
        created == {"volcenginecc_cr_repository.s03[0]"},
        "S03_PARTIAL_APPLY_CREATED_SET_UNSUPPORTED",
    )
    addresses = (
        tf.call(["state", "list", f"-state={tf.state}"]).stdout.decode().splitlines()
    )
    require(
        {address for address in addresses if not address.startswith("data.")}
        == created,
        "S03_PARTIAL_APPLY_OWNERSHIP_MISMATCH",
    )
    cloud.account()
    out = cloud_call(
        "S03_PARTIAL_CR_READBACK",
        cloud.cr.list_repositories,
        cr.ListRepositoriesRequest(
            registry=tf.config["registry"],
            page_number=1,
            page_size=50,
            filter=cr.FilterForListRepositoriesInput(
                names=[tf.config["run_name"]], namespaces=[tf.config["namespace"]]
            ),
        ),
        **TIMEOUT,
    )
    rows = [
        row
        for row in out.items or []
        if row.name == tf.config["run_name"] and row.namespace == tf.config["namespace"]
    ]
    require(
        len(rows) == 1 and rows[0].access_level == "Private",
        "S03_PARTIAL_APPLY_CR_READBACK_FAILED",
    )
    retained(
        tf.run / ("bootstrap-partial-source-" + sha + ".tfplan"), source.read_bytes()
    )
    retained(
        marker,
        encoded(
            {
                "schema_version": 1,
                "status": "reconciled",
                "review": review,
                "evidence": evidence,
                "created": sorted(created),
            }
        ),
    )
    return True


def prepare(tf):
    if not tf.state.exists():
        return
    require(
        Path(tf.config["build_context"]).resolve() == BUILD_CONTEXT,
        "S03_INPUT_MIGRATION_SOURCE_CHANGED",
    )
    proof_path = tf.run / "input-binding-migration.json"
    marker = tf.run / ("scope-input-" + digest(b"s03:.") + ".json")
    frozen = None
    if marker.exists():
        record = ScopeAuthorization.record(marker)
        require(
            set(record) == {"schema_version", "input_sha256"}
            and record.get("schema_version") == 1
            and re.fullmatch("[a-f0-9]{64}", record.get("input_sha256", "")),
            "S03_INPUT_MIGRATION_EVIDENCE_MISMATCH",
        )
        frozen = record["input_sha256"]
    receipt = ScopeAuthorization.record(tf.run / "provisioning.json")
    if receipt.get("input_sha256") == digest(tf.variables.read_bytes()) and (
        frozen is None or frozen == scope_digest(tf.config)
    ):
        return
    if proof_path.exists():
        proof = ScopeAuthorization.record(proof_path)
        require(
            set(proof) == {"schema_version", "inputs", "provisioning", "attempt"}
            and proof.get("schema_version") == 1
            and all(
                isinstance(proof.get(key), dict)
                for key in ("inputs", "provisioning", "attempt")
            ),
            "S03_INPUT_MIGRATION_EVIDENCE_MISMATCH",
        )
        previous, original = proof["inputs"], proof["provisioning"]
        require(
            re.fullmatch("[a-f0-9]{64}", original.get("plan_sha256", "")),
            "S03_INPUT_MIGRATION_EVIDENCE_MISMATCH",
        )
        source = tf.run / ("input-plan-source-" + original["plan_sha256"] + ".tfplan")
        require(
            not source.is_symlink()
            and source.is_file()
            and digest(source.read_bytes()) == original.get("plan_sha256"),
            "S03_INPUT_MIGRATION_PLAN_CHANGED",
        )
        plan = json.loads(tf.call(["show", "-json", str(source)]).stdout)
    else:
        original = receipt
        phase = original.get("phase")
        require(
            phase in ("bootstrap", "backend", "mcp", "agent"),
            "S03_INPUT_MIGRATION_SOURCE_REQUIRED",
        )
        source = tf.run / (phase + ".tfplan")
        require(
            not source.is_symlink()
            and source.is_file()
            and digest(source.read_bytes()) == original.get("plan_sha256"),
            "S03_INPUT_MIGRATION_PLAN_CHANGED",
        )
        plan = json.loads(tf.call(["show", "-json", str(source)]).stdout)
        require(plan.get("errored") is not True, "S03_INPUT_MIGRATION_PLAN_CHANGED")
        previous = recover(tf.config, original, plan, frozen)
        proof = {
            "schema_version": 1,
            "inputs": previous,
            "provisioning": original,
            "attempt": ScopeAuthorization.record(
                tf.run / ("customer-attempt-" + original["plan_sha256"] + ".json")
            ),
        }
    attempt = proof["attempt"]
    live_attempt = ScopeAuthorization.record(
        tf.run / ("customer-attempt-" + original["plan_sha256"] + ".json")
    )
    require(
        original.get("schema_version") == 1
        and original.get("account_sha256")
        == digest(str(tf.expected_account_id).encode())
        and digest(encoded(previous)) == original.get("input_sha256")
        and (frozen is None or scope_digest(previous) == frozen)
        and same_scope(previous, tf.config)
        and attempt.get("status") == "applied"
        and attempt.get("phase") == original.get("phase")
        and attempt.get("plan_sha256") == original.get("plan_sha256")
        and attempt == live_attempt
        and plan.get("errored") is not True
        and matches_variables(previous, plan)
        and not source.is_symlink()
        and source.is_file()
        and digest(source.read_bytes()) == original.get("plan_sha256"),
        "S03_INPUT_MIGRATION_EVIDENCE_MISMATCH",
    )
    # The current provisioning chain still independently checks current outputs.
    require(
        receipt.get("outputs") == tf.outputs(), "EXISTING_STATE_PROVENANCE_MISMATCH"
    )
    retained(
        tf.run / ("input-plan-source-" + original["plan_sha256"] + ".tfplan"),
        source.read_bytes(),
    )
    retained(proof_path, encoded(proof))
    tf.legacy_input_binding = proof


def scope_config(tf):
    proof = getattr(tf, "legacy_input_binding", None)
    if not proof:
        return tf.config
    require(
        same_scope(tf.config, proof["inputs"])
        and Path(tf.config["build_context"]).resolve() == BUILD_CONTEXT,
        "SCOPE_AUTHORIZATION_INPUT_CHANGED",
    )
    return proof["inputs"]


def provenance_digest(tf):
    current = digest(tf.variables.read_bytes())
    proof = getattr(tf, "legacy_input_binding", None)
    if proof:
        receipt = ScopeAuthorization.record(tf.run / "provisioning.json")
        previous = proof["provisioning"]["input_sha256"]
        require(
            same_scope(tf.config, proof["inputs"]), "S03_INPUT_MIGRATION_SCOPE_CHANGED"
        )
        if receipt.get("input_sha256") == previous:
            return previous
    return current
