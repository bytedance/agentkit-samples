"""Private S03 evidence for creation ownership and first deployment timing."""

import json
import os
import re

from engine.errors import digest, require
from engine.provision.scope_draft import DraftBlocked, write_private

OWNERSHIP_ERROR = "S03_DESTROY_CREATION_ID_UNPROVEN"
CREATE = (["create"], ["delete", "create"], ["create", "delete"])
COLD_START = "cold-start.json"
COLD_RESULT = "cold-deployment.json"
COLD_STAGES = (
    "preflight-and-dependencies",
    "bootstrap",
    "backend",
    "mcp",
    "managed-backend-readback",
    "mcp-check-allow",
    "mcp-check-missing-token",
    "agent",
    "agent-verify",
    "complete",
    "orchestration-overhead",
)


def read(path):
    try:
        if path.is_file() and not path.is_symlink():
            obj = json.loads(path.read_bytes())
            if isinstance(obj, dict):
                return obj
    except (OSError, ValueError):
        pass
    return {}


def binding(directory, account, region):
    return {
        "schema_version": 1,
        "scenario": "s03",
        "run_dir_sha256": digest(os.fsencode(directory.resolve())),
        "account_sha256": digest(account.encode()),
        "region": region,
    }


def valid_id(value):
    return (
        isinstance(value, str)
        and re.fullmatch(r"[A-Za-z0-9_./:|@+=,%#&~-]{1,256}", value) is not None
    )


def changes(attempt):
    return {
        row["address"]
        for row in attempt.get("changes", ())
        if isinstance(row, dict)
        and isinstance(row.get("address"), str)
        and row.get("actions") in CREATE
    }


def save_once(path, obj, secrets=()):
    raw = (
        json.dumps(obj, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    ).encode()
    require(
        not any(secret and secret.encode() in raw for secret in secrets),
        "SECRET_IN_RECEIPT",
    )
    write_private(path, raw)


def record_creation(tf, phase, review):
    """Capture only IDs, immediately after Apply from Terraform's machine output."""
    if review.get("status") != "applied":
        return
    sha = review["plan_sha256"]
    attempt = read(tf.run / f"customer-attempt-{sha}.json")
    created = changes(attempt)
    if not created:
        return
    require(
        attempt.get("status") == "applied"
        and attempt.get("phase") == phase
        and attempt.get("plan_sha256") == sha,
        OWNERSHIP_ERROR,
    )
    snapshot = json.loads(tf.call(["show", "-json", str(tf.state)]).stdout)
    rows = (snapshot.get("values") or {}).get("root_module", {}).get("resources", [])
    identities = {
        row["address"]: row["values"].get("id")
        for row in rows
        if row.get("mode") == "managed" and row.get("address") in created
    }
    require(
        identities.keys() == created and all(valid_id(v) for v in identities.values()),
        OWNERSHIP_ERROR,
    )
    obj = binding(tf.run, tf.expected_account_id, tf.config["region"]) | {
        "phase": phase,
        "plan_sha256": sha,
        "input_sha256": attempt["input_sha256"],
        "identities": identities,
    }
    save_once(tf.run / f"creation-ids-{sha}.json", obj, tf.secrets)


def creation_ids(directory, account, region, phases):
    """Accept only matching successful attempts and immutable creation evidence."""
    expected = binding(directory, account, region)
    identities, plans = {}, {}
    for path in sorted(directory.glob("customer-attempt-*.json")):
        attempt = read(path)
        phase = attempt.get("phase")
        require(
            attempt and attempt.get("status") != "executing",
            "PREVIOUS_APPLY_REQUIRES_RECONCILIATION",
        )
        if (
            phase not in phases
            or attempt.get("status") != "applied"
            or not changes(attempt)
        ):
            continue
        sha = attempt.get("plan_sha256")
        require(
            isinstance(sha, str)
            and re.fullmatch(r"[a-f0-9]{64}", sha)
            and path.name == f"customer-attempt-{sha}.json",
            OWNERSHIP_ERROR,
        )
        receipt = read(directory / f"creation-ids-{sha}.json")
        ids = receipt.get("identities")
        require(
            all(receipt.get(k) == v for k, v in expected.items())
            and receipt.get("phase") == phase
            and receipt.get("plan_sha256") == sha
            and attempt.get("input_sha256")
            and receipt.get("input_sha256") == attempt["input_sha256"]
            and isinstance(ids, dict)
            and ids.keys() == changes(attempt)
            and all(
                valid_id(value) and identities.get(address, value) == value
                for address, value in ids.items()
            ),
            OWNERSHIP_ERROR,
        )
        identities.update(ids)
        plans[sha] = phase
    return identities, plans


def start_cold(directory, args, candidate):
    """Claim the first deploy invocation; preflight and verify never claim it."""
    if (
        args.mode != "deploy"
        or any(
            (directory / name).exists() or (directory / name).is_symlink()
            for name in (
                COLD_START,
                "terraform.tfstate",
                "model-dependencies/terraform.tfstate",
                "build-dependencies/terraform.tfstate",
                "deployment.json",
            )
        )
        or any(directory.glob("customer-attempt-*.json"))
    ):
        return None
    marker = binding(directory, args.account_id, args.region) | {
        "candidate_sha256": candidate
    }
    try:
        save_once(directory / COLD_START, marker)
    except DraftBlocked as exc:
        if exc.code == "SCOPE_DRAFT_OUTPUT_EXISTS":
            return None
        raise
    return marker


def seal_cold(tf, cfg, obj, marker):
    """Seal timing only when fresh creates, a real build and live probes agree."""
    directory = tf.run
    phases = {
        "bootstrap": {
            "volcenginecc_agentkit_gateway_consumer.s03",
            "volcenginecc_agentkit_gateway_consumer_api_key.s03",
            "volcenginecc_agentkit_model_gateway_consumer_config.s03",
        },
        "backend": {"terraform_data.publish_image[0]"},
        "mcp": {
            "volcenginecc_agentkit_mcp_service.s03[0]",
            "volcenginecc_agentkit_mcp_toolset.s03[0]",
        },
        "agent": {"volcenginecc_agentkit_runtime.agent[0]"},
    }
    _, plans = creation_ids(directory, tf.expected_account_id, cfg["region"], phases)
    files = []
    for phase, required in phases.items():
        matches = [sha for sha, name in plans.items() if name == phase]
        if len(matches) != 1:
            return
        path = directory / f"customer-attempt-{matches[0]}.json"
        rows = {
            r["address"] for r in read(path)["changes"] if r["actions"] == ["create"]
        }
        if not required <= rows:
            return
        files.extend([path, directory / f"creation-ids-{matches[0]}.json"])
    if cfg.get("upstream_key_storage") == "private-terraform-artifacts":
        model = directory / "model-dependencies"
        ids, model_plans = creation_ids(
            model, tf.expected_account_id, cfg["region"], {"model-dependencies"}
        )
        from engine.provision.model_dependencies import ADDRESSES

        if (
            ids.keys() != ADDRESSES
            or len(model_plans) != 1
            or not read(model / "references.json")
        ):
            return
        sha = next(iter(model_plans))
        files += [model / f"creation-ids-{sha}.json", model / "references.json"]
    outputs = obj.get("outputs") or {}
    if not (
        outputs.get("agent_id")
        and outputs.get("image_digest")
        and obj.get("runtime_read_request_id")
        and (obj.get("managed_backend") or {}).get("request_id")
        and any(
            row.get("case") == "model-order-lookup"
            and row.get("http") == 200
            and row.get("request_id")
            for row in obj.get("requests", ())
        )
    ):
        return
    image_receipts = [
        path
        for path in (directory / "image-receipts").glob("*.json")
        if (value := read(path)).get("status") == "passed"
        and value.get("delivery_run") == cfg["run_name"]
        and value.get("image") == outputs["image_digest"]
    ]
    mcp, complete = (
        directory / "mcp-business-checks.json",
        directory / "complete-review.json",
    )
    checks, review = read(mcp).get("checks"), read(complete)
    if (
        len(image_receipts) != 1
        or not checks
        or checks != obj.get("mcp_checks")
        or any(row.get("status") != "pass" for row in checks)
        or review.get("scope") != "full"
        or review.get("status") != "no_changes"
        or review.get("changes") != []
    ):
        return
    files += [*image_receipts, mcp, complete]
    proof = {
        key: obj[key]
        for key in (
            "delivery_run",
            "provider_sha256",
            "outputs",
            "observed_at",
            "stage_durations",
        )
    }
    proof.update(
        start=marker,
        receipts={str(p.relative_to(directory)): digest(p.read_bytes()) for p in files},
    )
    save_once(directory / COLD_RESULT, proof, tf.secrets)


def cold_fact(directory, obj, mode):
    """Use only the sealed first invocation and its matching successful receipts."""
    missing = {"blocked_by": "E13 缺少同一候选、首次部署及完整阶段的独立回执"}
    if mode not in ("deploy", "destroy") or obj.get("provisionedBy") != "terraform":
        return missing
    proof, marker = read(directory / COLD_RESULT), read(directory / COLD_START)
    if (
        not marker
        or marker.get("run_dir_sha256") != digest(os.fsencode(directory.resolve()))
        or not re.fullmatch(r"[a-f0-9]{64}", str(marker.get("candidate_sha256")))
        or proof.get("start") != marker
        or proof.get("delivery_run") != obj.get("delivery_run")
        or proof.get("provider_sha256") != obj.get("provider_sha256")
        or proof.get("outputs") != obj.get("outputs")
        or proof.get("observed_at") != obj.get("observed_at")
        or proof.get("stage_durations") != obj.get("stage_durations")
    ):
        return missing
    receipts = proof.get("receipts")
    if not isinstance(receipts, dict) or len(receipts) < 11:
        return missing
    for filename, sha in receipts.items():
        path = directory / filename
        if (
            not path.is_relative_to(directory)
            or path.resolve() != path
            or not path.is_file()
            or digest(path.read_bytes()) != sha
        ):
            return missing
    stages = proof.get("stage_durations")
    if (
        not isinstance(stages, list)
        or any(
            not isinstance(row, dict)
            or type(row.get("duration_ms")) is not int
            or row["duration_ms"] < 0
            for row in stages
        )
        or tuple(row.get("name") for row in stages) != COLD_STAGES
    ):
        return missing
    return {
        "observation": {"stage_durations": stages},
        "evidence": {"stage_durations": stages},
        "note": f"{COLD_RESULT}；候选源码摘要 {marker['candidate_sha256']}",
    }
