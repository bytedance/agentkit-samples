"""S02 framework scope and artifact decisions; default deny when missing, pending or mismatched."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re


REGISTRY = Path(__file__).resolve().parents[2] / "docs" / "s02-framework-support.json"
REGISTRY_RELATIVE = "docs/s02-framework-support.json"
CANDIDATE_FIELDS = ("framework", "version", "source_sha256", "image_digest")
SCOPE_ONLY_FIELDS = {
    "candidate",
    "versions",
    "source",
    "artifact",
    "base_image",
    "base_image_digest",
    "protocol",
    "environment_names",
    "persistent_state",
    "reviewer_role",
    "confirmed_at",
    "confirmation_basis",
    "unsupported",
    "limitations",
}
SCOPE_FIELDS = SCOPE_ONLY_FIELDS | {
    "framework",
    "version",
    "source_sha256",
    "image_digest",
    "status",
    "decision_ref",
    "reviewed_by",
    "unsupported_boundary",
}
HEX64 = re.compile(r"[0-9a-f]{64}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


class InvalidScope(ValueError):
    """The scope decision exists but does not match the reviewed schema."""


class InvalidRegistry(ValueError):
    """The registry file is missing, unreadable or not the reviewed schema."""


def oci_digest(value):
    """Terraform outputs a full image reference; decisions bind its OCI digest."""
    if isinstance(value, str):
        digest = value.rsplit("@", 1)[-1]
        if DIGEST.fullmatch(digest):
            return digest
    return None


def _nonempty_str(value):
    return isinstance(value, str) and bool(value.strip())


def _string_list(value):
    return (
        isinstance(value, list)
        and bool(value)
        and all(_nonempty_str(item) for item in value)
    )


def _load_registry(registry=None):
    path = Path(registry or REGISTRY)
    try:
        raw = path.read_bytes()
    except OSError:
        raise InvalidRegistry("unreadable") from None
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise InvalidRegistry("json") from None
    if (
        not isinstance(doc, dict)
        or set(doc) != {"schema_version", "decisions"}
        or doc["schema_version"] != 1
        or not isinstance(doc["decisions"], list)
        or not all(isinstance(row, dict) for row in doc["decisions"])
    ):
        raise InvalidRegistry("schema")
    return doc, hashlib.sha256(raw).hexdigest()


def _validate_scope(entry):
    if not isinstance(entry, dict) or set(entry) != SCOPE_FIELDS:
        raise InvalidScope("scope fields")
    for key in (
        "candidate",
        "framework",
        "version",
        "source",
        "artifact",
        "base_image",
        "protocol",
        "decision_ref",
        "reviewed_by",
        "reviewer_role",
        "confirmation_basis",
        "unsupported_boundary",
    ):
        if not _nonempty_str(entry[key]):
            raise InvalidScope("scope." + key)
    if entry["framework"] != "VeADK":
        raise InvalidScope("scope.framework")
    if entry["source"] != "repository-source" or entry["artifact"] != "source-build":
        raise InvalidScope("scope source/artifact")
    if not isinstance(entry["source_sha256"], str) or not HEX64.fullmatch(
        entry["source_sha256"]
    ):
        raise InvalidScope("scope.source_sha256")
    if not isinstance(entry["base_image_digest"], str) or not DIGEST.fullmatch(
        entry["base_image_digest"]
    ):
        raise InvalidScope("scope.base_image_digest")
    if entry["image_digest"] is not None and (
        not isinstance(entry["image_digest"], str)
        or not DIGEST.fullmatch(entry["image_digest"])
    ):
        raise InvalidScope("scope.image_digest")
    versions = entry["versions"]
    if (
        not isinstance(versions, dict)
        or not versions
        or not all(
            _nonempty_str(key) and _nonempty_str(value)
            for key, value in versions.items()
        )
    ):
        raise InvalidScope("scope.versions")
    if versions.get(entry["framework"].lower()) != entry["version"]:
        raise InvalidScope("scope.version")
    names = entry["environment_names"]
    if (
        not _string_list(names)
        or len(set(names)) != len(names)
        or names != sorted(names)
    ):
        raise InvalidScope("scope.environment_names")
    if type(entry["persistent_state"]) is not bool:
        raise InvalidScope("scope.persistent_state")
    if entry["status"] not in ("approved", "pending"):
        raise InvalidScope("scope.status")
    confirmed_at = entry["confirmed_at"]
    if entry["status"] == "approved":
        if not isinstance(confirmed_at, str) or not DATE.fullmatch(confirmed_at):
            raise InvalidScope("scope.confirmed_at")
    elif confirmed_at is not None and (
        not isinstance(confirmed_at, str) or not DATE.fullmatch(confirmed_at)
    ):
        raise InvalidScope("scope.confirmed_at")
    for key in ("unsupported", "limitations"):
        if not _string_list(entry[key]):
            raise InvalidScope("scope." + key)


def _blocked(code, **fields):
    return {"status": "blocked", "code": code, **fields}


def framework_evidence(candidate, *, registry=None):
    """Approved artifact decision for the runtime-reported candidate."""
    if (
        not isinstance(candidate, dict)
        or candidate.get("framework") != "VeADK"
        or not isinstance(candidate.get("version"), str)
        or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){2}", candidate["version"])
        or not isinstance(candidate.get("source_sha256"), str)
        or not HEX64.fullmatch(candidate["source_sha256"])
        or not isinstance(candidate.get("image_digest"), str)
        or not DIGEST.fullmatch(candidate["image_digest"])
    ):
        return _blocked("FRAMEWORK_CANDIDATE_INCOMPLETE")
    try:
        doc, _ = _load_registry(registry)
    except InvalidRegistry:
        return _blocked("FRAMEWORK_DECISION_REGISTRY_INVALID")
    matches = [
        row
        for row in doc["decisions"]
        if all(row.get(key) == candidate[key] for key in CANDIDATE_FIELDS)
    ]
    if not matches:
        return _blocked("PRODUCT_CONFIRMATION_PENDING")
    if len(matches) != 1 or not all(
        isinstance(matches[0].get(k), str) and matches[0][k].strip()
        for k in ("decision_ref", "reviewed_by", "unsupported_boundary")
    ):
        return _blocked("FRAMEWORK_DECISION_REGISTRY_INVALID")
    approval = matches[0]
    if approval.get("status") != "approved":
        return _blocked("FRAMEWORK_NOT_APPROVED")
    return {
        "status": "passed",
        **{key: candidate[key] for key in CANDIDATE_FIELDS},
        "decision_ref": approval["decision_ref"],
    }


def evaluate_inventory(inventory, *, registry=None):
    """Compare a preflight inventory with the approved framework scope decision."""
    try:
        doc, digest = _load_registry(registry)
    except InvalidRegistry:
        return _blocked(
            "FRAMEWORK_DECISION_REGISTRY_INVALID", registry_path=REGISTRY_RELATIVE
        )
    audit = {"registry_path": REGISTRY_RELATIVE, "registry_sha256": digest}
    rows = [row for row in doc["decisions"] if SCOPE_ONLY_FIELDS & set(row)]
    if not rows:
        return _blocked("PRODUCT_CONFIRMATION_PENDING", **audit)
    if len(rows) != 1:
        return _blocked("FRAMEWORK_SCOPE_INVALID", **audit)
    entry = rows[0]
    try:
        _validate_scope(entry)
    except InvalidScope:
        return _blocked("FRAMEWORK_SCOPE_INVALID", **audit)
    audit["decision_ref"] = entry["decision_ref"]
    if entry["status"] != "approved":
        return _blocked("PRODUCT_CONFIRMATION_PENDING", **audit)
    if not isinstance(inventory, dict):
        return _blocked("FRAMEWORK_SCOPE_INVENTORY_INVALID", **audit)
    if inventory.get("source") == "customer-image-reference" or "image" in inventory:
        return _blocked(
            "FRAMEWORK_SCOPE_CUSTOMER_IMAGE_UNVERIFIED",
            candidate=entry["candidate"],
            framework=entry["framework"],
            **audit,
        )
    if (
        inventory.get("status") != "passed"
        or not isinstance(inventory.get("framework"), dict)
        or not all(
            _nonempty_str(key) and _nonempty_str(value)
            for key, value in inventory["framework"].items()
        )
        or not isinstance(inventory.get("protocol"), str)
        or not isinstance(inventory.get("environment_names"), list)
        or not all(isinstance(name, str) for name in inventory["environment_names"])
        or type(inventory.get("persistent_state")) is not bool
        or not isinstance(inventory.get("source_sha256"), str)
        or not HEX64.fullmatch(inventory["source_sha256"])
    ):
        return _blocked("FRAMEWORK_SCOPE_INVENTORY_INVALID", **audit)
    mismatches = []
    if inventory["framework"] != entry["versions"]:
        mismatches.append("framework_versions")
    if inventory["protocol"] != entry["protocol"]:
        mismatches.append("protocol")
    if inventory["environment_names"] != entry["environment_names"]:
        mismatches.append("environment_names")
    if inventory["persistent_state"] != entry["persistent_state"]:
        mismatches.append("persistent_state")
    if inventory["source_sha256"] != entry["source_sha256"]:
        mismatches.append("source_sha256")
    if mismatches:
        return _blocked(
            "FRAMEWORK_SCOPE_MISMATCH",
            mismatch_fields=",".join(mismatches),
            mismatches=len(mismatches),
            **audit,
        )
    return {
        "status": "passed",
        "candidate": entry["candidate"],
        "framework": entry["framework"],
        "reviewed_by": entry["reviewed_by"],
        "reviewer_role": entry["reviewer_role"],
        "confirmed_at": entry["confirmed_at"],
        "source_sha256": inventory["source_sha256"],
        "protocol": inventory["protocol"],
        "persistent_state": inventory["persistent_state"],
        **audit,
    }


def read_preflight(path):
    """Read the private preflight inventory without following symlinks."""
    path = Path(path)
    if path.is_symlink():
        return None, _blocked("FRAMEWORK_SCOPE_INVENTORY_INVALID")
    if not path.exists():
        return None, _blocked("FRAMEWORK_SCOPE_INVENTORY_MISSING")
    if not path.is_file():
        return None, _blocked("FRAMEWORK_SCOPE_INVENTORY_INVALID")
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None, _blocked("FRAMEWORK_SCOPE_INVENTORY_INVALID")
    if not isinstance(obj, dict):
        return None, _blocked("FRAMEWORK_SCOPE_INVENTORY_INVALID")
    return obj, None


def evaluate_preflight(preflight_path, *, registry=None):
    inventory, blocked = read_preflight(preflight_path)
    if blocked:
        return blocked
    return evaluate_inventory(inventory, registry=registry)


def evaluate_candidate(preflight_path, candidate, *, registry=None):
    """Both the preflight scope and the runtime artifact must be approved."""
    scope = evaluate_preflight(preflight_path, registry=registry)
    if scope["status"] != "passed":
        return scope
    approval = framework_evidence(candidate, registry=registry)
    if approval["status"] != "passed":
        return approval
    return {**scope, **approval}
