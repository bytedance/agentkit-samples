"""Unified delivery report ``delivery-report/v1``: model, validation, serialization.

Self-contained on purpose: standard library only, no imports from other
``engine`` modules. The report records conclusions and evidence *references*;
it never stores Terraform State, customer content or credentials.

Rules enforced here (see docs/blueprint-contract.md sections 5 and 7):

* An assertion is ``passed`` only when every evidence field its contract
  requires is present. ``make_assertion`` downgrades such a result to
  ``blocked``; ``validate_report`` rejects a hand-built one.
* ``blocked`` and ``unknown`` never count as passed, neither in the overall
  status nor in the per-E summary.
* ``blocked`` requires ``blocked_by`` (the missing capability, interface or
  precondition).
* Evidence IDs still registered as planned cannot be graded ``passed``.
* Values that look like AK/SK, tokens, API keys or private keys are refused
  before anything is serialized.
* ``versions.revision`` binds a report to the source that built it (commit,
  tree, dirty, origin). It is collected read-only and never guessed: without a
  git checkout of this repository or a package manifest it is ``unknown``.
  A dirty or unknown revision is recorded, not rejected; release gates decide.
"""

from __future__ import annotations

import copy
import datetime as _dt
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
from pathlib import Path

API_VERSION = "delivery-report/v1"
KIND = "DeliveryReport"

STATUSES = ("passed", "failed", "blocked", "not_applicable", "unknown")
PROVISIONED_BY = ("terraform", "manual", "external")
SUBJECT_KINDS = ("scenario", "fundamental", "operation")

# Gradable and planned evidence IDs follow REPO_PLAN.md section 10.1.
DEFINED_EVIDENCE = tuple(f"E{n:02d}" for n in range(1, 16)) + (
    "E18",
    "E19",
    "E20",
    "E23",
    "E24",
    "E25",
    "E26",
)
PLANNED_EVIDENCE = ("E16", "E17", "E21", "E22", "E27", "E28")
KNOWN_EVIDENCE = DEFINED_EVIDENCE + PLANNED_EVIDENCE

# Evidence reference fields. The names are the ones used by `evidence.require`
# in blueprints/launch/*/acceptance.yaml.
EVIDENCE_FIELDS = (
    "request_id",
    "trace_id",
    "trace_parent_id",
    "audit_id",
    "plan_summary",
    "resource_ids",
    "observed_at",
    "stage_durations",
    "compared_cases",
    "trace_proof",
)
REFERENCE_FIELDS = tuple(f for f in EVIDENCE_FIELDS if f != "observed_at")

UNKNOWN = "UNKNOWN"
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z")
_EVIDENCE_ID = re.compile(r"E\d{2}")
_SUBJECT_ID = re.compile(r"(?:[SF]\d{2}|OPS\d{3})")
_SCALAR = (str, int, float, bool, type(None))

_TOP_FIELDS = {
    "apiVersion",
    "kind",
    "subject",
    "run_id",
    "provisioned_by",
    "environment",
    "versions",
    "status",
    "assertions",
    "stage_durations",
    "resources",
    "cleanup",
    "known_limitations",
    "source",
    "generated_at",
}
# Derived, optional on input (older reports omit them); new_report always adds them.
_DERIVED_FIELDS = {"delivery_status", "platform_evidence"}
_ASSERTION_FIELDS = {
    "assertion_id",
    "evidence_id",
    "status",
    "verifier",
    "required_evidence",
    "evidence",
    "observations",
    "blocked_by",
    "code",
    "note",
    "origin",
}
_ORIGINS = ("contract", "scenario")

# REPO_PLAN.md 6.2 two-layer release conditions (proposal). The "platform evidence" layer
# covers evidence that depends on platform query interfaces: gateway denial audit (E08),
# resource tag readback (E15) and usage/cost attribution (E23). Assertions without an
# E number belong to the "blueprint deliverable" layer.
PLATFORM_EVIDENCE_IDS = frozenset({"E08", "E15", "E23"})

# E10 (no plaintext credentials in plan, State, logs, Trace and report) is split by what
# the check reads. Locally checkable scans (saved plan, State, report, local logs) stay in
# the deliverable layer; an E10 assertion whose verifier queries platform logs or Trace
# belongs to the platform-evidence layer. This explicit verifier set takes precedence over
# the E-number rule above. Only E10 is split this way: Trace itself (E14) stays a
# deliverable-layer exit criterion. S01/S02 attach both checks at scenario level.
E10_PLATFORM_QUERY_VERIFIERS = frozenset({"trace-exists", "platform-credential-scan"})

# Source revision of the code that built the report (``versions.revision``).
REPO_ROOT = Path(__file__).resolve().parents[2]
REVISION_ORIGINS = ("git", "package", "unknown")
# Written by scripts/package-delivery.py; ``sourceRevision`` records the packaging commit.
PACKAGE_MANIFEST = "tools/delivery/manifest.json"
OBJECT_ID = re.compile(
    r"[0-9a-f]{40}(?:[0-9a-f]{24})?"
)  # SHA-1 or SHA-256 object names
_REVISION_KEYS = {"commit", "tree", "dirty", "origin"}
_VERSION_KEYS = {"blueprint", "provider", "provider_sha256", "contract"}
# Variables that would point git at another repository, index or object store.
_GIT_LOCATION_ENV = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_NAMESPACE",
)


class ReportError(ValueError):
    """Validation failure with a stable machine-readable code."""

    def __init__(self, code, detail=""):
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


# --------------------------------------------------------------------------
# Secret detection
# --------------------------------------------------------------------------

_SECRET_PATTERNS = (
    ("private-key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("volcengine-access-key", re.compile(r"\bAKLT[A-Za-z0-9+/=_-]{16,}")),
    ("aws-access-key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("bearer-token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{8,}")),
    (
        "jwt",
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
    ),
    ("api-key", re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}")),
    ("url-userinfo", re.compile(r"[a-z][a-z0-9+.-]*://[^/\s:@]+:[^/\s@]+@")),
    (
        "assignment",
        re.compile(
            r"(?i)\b(?:secret[_-]?(?:access[_-]?)?key|access[_-]?key[_-]?secret|session[_-]?token|"
            r"api[_-]?key|password|client[_-]?secret)\s*[=:]\s*[\"']?[^\s\"',;}{]{8,}"
        ),
    ),
)

# Keys whose string value is itself a secret. Reference-style values are allowed.
_SECRET_KEY_NAMES = re.compile(
    r"(?i)^(?:[a-z0-9]+[_-])*(?:secret|secret[_-]?key|secret[_-]?access[_-]?key|access[_-]?key|"
    r"access[_-]?key[_-]?id|password|passwd|api[_-]?key|apikey|token|session[_-]?token|"
    r"access[_-]?token|refresh[_-]?token|id[_-]?token|private[_-]?key|client[_-]?secret|"
    r"authorization|credential|credentials)$"
)
_SAFE_SECRET_VALUE = re.compile(
    r"(?:(?:env|kms|secret|vault|file|ref|sm|ssm|arn):\S+|UNKNOWN|REDACTED|\*+|<redacted>|"
    r"not[-_ ]?(?:set|stored|printed)|none|null)",
    re.I,
)


def _walk(obj, path="$"):
    if isinstance(obj, dict):
        for key, value in obj.items():
            yield from _walk_item(key, value, path)
    elif isinstance(obj, (list, tuple)):
        for index, value in enumerate(obj):
            yield from _walk(value, f"{path}[{index}]")
    else:
        yield path, None, obj


def _walk_item(key, value, path):
    child = f"{path}.{key}"
    yield child, key, key  # key names are scanned as text too
    if isinstance(value, (dict, list, tuple)):
        yield from _walk(value, child)
    else:
        yield child, key, value


def find_secrets(obj, known_secrets=()):
    """Return ``[(json_path, rule)]`` for values that look like credentials.

    Values themselves are never returned so the findings can be logged.
    ``known_secrets`` lists exact secret values held by the caller (the same
    approach as the scenarios' ``scan``); empty values are ignored.
    """
    needles = [s for s in known_secrets if isinstance(s, str) and s]
    findings = []
    for path, key, value in _walk(obj):
        if not isinstance(value, str) or not value:
            continue
        for needle in needles:
            if needle in value:
                findings.append((path, "known-secret"))
                break
        for rule, pattern in _SECRET_PATTERNS:
            if pattern.search(value):
                findings.append((path, rule))
        if (
            key is not None
            and value is not key
            and isinstance(key, str)
            and _SECRET_KEY_NAMES.match(key)
            and not _SAFE_SECRET_VALUE.fullmatch(value.strip())
        ):
            findings.append((path, "secret-field"))
    return sorted(set(findings))


def assert_no_secrets(obj, known_secrets=()):
    findings = find_secrets(obj, known_secrets)
    if findings:
        # A dynamic JSON key (and therefore its path) can itself contain the secret.
        raise ReportError(
            "REPORT_SECRET_DETECTED", ", ".join(sorted({rule for _, rule in findings}))
        )


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------


def iso_time(value):
    """Normalize unix seconds (int/float) or an ISO string to ``YYYY-MM-DDTHH:MM:SSZ``."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ReportError("REPORT_TIME_INVALID", repr(value))
    if isinstance(value, (int, float)):
        moment = _dt.datetime.fromtimestamp(value, tz=_dt.timezone.utc)
        return moment.strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(value, str) and _ISO.fullmatch(value):
        return value
    if isinstance(value, str):
        try:
            moment = _dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            raise ReportError("REPORT_TIME_INVALID", value) from None
        if moment.tzinfo is None:
            raise ReportError("REPORT_TIME_INVALID", "timezone required")
        return moment.astimezone(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    raise ReportError("REPORT_TIME_INVALID", type(value).__name__)


def evidence_present(field, value):
    """Whether an evidence field carries a usable reference."""
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, str):
        return bool(value.strip()) and value.strip().upper() != UNKNOWN
    if field == "compared_cases":
        return isinstance(value, int) and value > 0
    if isinstance(value, (list, tuple, dict)):
        return len(value) > 0
    if isinstance(value, (int, float)):
        return True
    return False


def missing_evidence(required, evidence):
    evidence = evidence or {}
    return [f for f in required or () if not evidence_present(f, evidence.get(f))]


def worst_status(statuses):
    """Overall status. ``blocked``/``unknown`` never fold into ``passed``."""
    statuses = list(statuses)
    for candidate in ("failed", "blocked", "unknown"):
        if candidate in statuses:
            return candidate
    if "passed" in statuses:
        return "passed"
    return "unknown"  # empty, or everything not_applicable


def evidence_layer(item):
    """``"platform"`` or ``"delivery"`` for one assertion (REPO_PLAN.md 6.2)."""
    if item.get("evidence_id") == "E10":
        return (
            "platform"
            if item.get("verifier") in E10_PLATFORM_QUERY_VERIFIERS
            else "delivery"
        )
    return (
        "platform" if item.get("evidence_id") in PLATFORM_EVIDENCE_IDS else "delivery"
    )


def delivery_status(assertions):
    """Delivery conclusion: worst status of the blueprint-deliverable layer only."""
    return worst_status(
        a["status"] for a in assertions if evidence_layer(a) == "delivery"
    )


def platform_evidence(assertions):
    """Platform-evidence layer: passed/pending counts; pending is anything applicable but not passed."""
    rows = [
        a
        for a in assertions
        if evidence_layer(a) == "platform" and a["status"] != "not_applicable"
    ]
    pending = [a["assertion_id"] for a in rows if a["status"] != "passed"]
    return {
        "passed": len(rows) - len(pending),
        "pending": len(pending),
        "pending_ids": pending,
    }


def headline(report):
    """One human-readable line: ``交付：通过；平台证据待补 N 条``."""
    assertions = report["assertions"]
    verdict = "通过" if delivery_status(assertions) == "passed" else "未通过"
    return (
        f"交付：{verdict}；平台证据待补 {platform_evidence(assertions)['pending']} 条"
    )


# --------------------------------------------------------------------------
# Source revision
# --------------------------------------------------------------------------


def unknown_revision():
    return {"commit": None, "tree": None, "dirty": None, "origin": "unknown"}


def report_revision(report):
    """``versions.revision`` of a validated report; reports written before the field are unknown."""
    return dict(report["versions"].get("revision") or unknown_revision())


def _git(root, *args):
    env = {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_ENV}
    env["GIT_OPTIONAL_LOCKS"] = "0"  # `git status` must not refresh or lock the index
    try:
        done = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            env=env,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.decode("utf-8", "replace") if done.returncode == 0 else None


def _git_revision(root):
    lines = (
        _git(root, "rev-parse", "--show-toplevel", "HEAD^{commit}", "HEAD^{tree}") or ""
    ).splitlines()
    if len(lines) != 3 or Path(lines[0]).resolve() != root:
        return None  # no checkout, no commit yet, or a package unpacked inside another repository
    commit, tree = lines[1].strip(), lines[2].strip()
    status = _git(root, "status", "--porcelain", "--untracked-files=normal")
    if status is None or not (
        OBJECT_ID.fullmatch(commit) and OBJECT_ID.fullmatch(tree)
    ):
        return None
    return {
        "commit": commit,
        "tree": tree,
        "dirty": bool(status.strip()),
        "origin": "git",
    }


def _package_file_changed(root, name, expected):
    path = Path(name)
    if path.is_absolute() or ".." in path.parts or (root / path).is_symlink():
        return True
    try:
        return hashlib.sha256((root / path).read_bytes()).hexdigest() != expected
    except OSError:
        return True


def _package_revision(root):
    manifest = root / PACKAGE_MANIFEST
    try:
        if manifest.is_symlink() or not manifest.is_file():
            return None
        obj = json.loads(manifest.read_bytes())
        recorded = obj.get("sourceRevision")
        if not (
            isinstance(recorded, dict)
            and isinstance(recorded.get("commit"), str)
            and OBJECT_ID.fullmatch(recorded["commit"])
            and isinstance(recorded.get("tree"), str)
            and OBJECT_ID.fullmatch(recorded["tree"])
            and isinstance(recorded.get("dirty"), bool)
        ):
            return None  # packaged without a git checkout, or before the field existed
        # A packaged file edited after packaging is an uncommitted change, as in git.
        changed = any(
            _package_file_changed(root, name, expected)
            for name, expected in obj["source_sha256"].items()
        )
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None
    return {
        "commit": recorded["commit"],
        "tree": recorded["tree"],
        "dirty": recorded["dirty"] or changed,
        "origin": "package",
    }


def collect_revision(root=None):
    """Read-only source revision: git checkout of ``root``, else package manifest, else unknown.

    Uses only ``git rev-parse`` and ``git status`` (optional locks off) or the package's
    ``tools/delivery/manifest.json``. Never raises and never guesses a value.
    """
    root = Path(root or REPO_ROOT).resolve()
    return _git_revision(root) or _package_revision(root) or unknown_revision()


# --------------------------------------------------------------------------
# Construction
# --------------------------------------------------------------------------


def make_assertion(
    assertion_id,
    status,
    *,
    evidence_id=None,
    verifier=None,
    required_evidence=(),
    evidence=None,
    observations=None,
    blocked_by=None,
    code=None,
    note=None,
    origin="contract",
):
    """Build an assertion result, downgrading an under-evidenced ``passed``.

    A ``passed`` result missing any required evidence field becomes
    ``blocked`` with ``code=VERIFY_EVIDENCE_MISSING`` and ``blocked_by`` naming
    the missing fields.
    """
    evidence = {k: v for k, v in dict(evidence or {}).items() if v is not None}
    if "observed_at" in evidence:
        evidence["observed_at"] = iso_time(evidence["observed_at"])
    result = {
        "assertion_id": assertion_id,
        "evidence_id": evidence_id,
        "status": status,
        "verifier": verifier,
        "required_evidence": list(required_evidence or ()),
        "evidence": evidence,
        "observations": dict(observations or {}),
        "blocked_by": blocked_by,
        "code": code,
        "note": note,
        "origin": origin,
    }
    missing = missing_evidence(result["required_evidence"], evidence)
    if status == "passed" and missing:
        result["status"] = "blocked"
        result["code"] = "VERIFY_EVIDENCE_MISSING"
        result["blocked_by"] = "缺少契约要求的证据字段: " + ", ".join(missing)
    return result


def new_report(
    *,
    subject_id,
    run_id,
    provisioned_by,
    assertions,
    environment=None,
    blueprint_version=UNKNOWN,
    provider_version=UNKNOWN,
    provider_sha256=None,
    contract=None,
    stage_durations=(),
    resources=(),
    cleanup=None,
    known_limitations=(),
    source=None,
    generated_at=None,
    revision=None,
):
    """Assemble and validate a ``delivery-report/v1`` dictionary.

    ``revision`` defaults to :func:`collect_revision` of this checkout or package;
    tests inject a fixed value.
    """
    subject_kind = (
        "operation"
        if str(subject_id).startswith("OPS")
        else "fundamental"
        if str(subject_id).startswith("F")
        else "scenario"
    )
    report = {
        "apiVersion": API_VERSION,
        "kind": KIND,
        "subject": {"id": subject_id, "kind": subject_kind},
        "run_id": run_id,
        "provisioned_by": provisioned_by,
        "environment": environment,
        "versions": {
            "blueprint": blueprint_version or UNKNOWN,
            "provider": provider_version or UNKNOWN,
            "provider_sha256": provider_sha256,
            "contract": contract,
            "revision": dict(revision) if revision is not None else collect_revision(),
        },
        "status": worst_status(a["status"] for a in assertions),
        "delivery_status": delivery_status(assertions),
        "platform_evidence": platform_evidence(assertions),
        "assertions": [copy.deepcopy(a) for a in assertions],
        "stage_durations": [dict(s) for s in stage_durations],
        "resources": [dict(r) for r in resources],
        "cleanup": dict(
            cleanup or {"responsibility": UNKNOWN, "retained": None, "command": None}
        ),
        "known_limitations": list(known_limitations),
        "source": dict(source or {}),
        "generated_at": iso_time(generated_at)
        if generated_at is not None
        else _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
    validate_report(report)
    return report


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------


def _require(condition, code, detail=""):
    if not condition:
        raise ReportError(code, detail)


def _validate_evidence(where, evidence):
    _require(isinstance(evidence, dict), "REPORT_FIELD_INVALID", where + ".evidence")
    for key, value in evidence.items():
        _require(
            key in EVIDENCE_FIELDS,
            "REPORT_EVIDENCE_FIELD_UNKNOWN",
            f"{where}.evidence.{key}",
        )
        if key in ("request_id", "trace_id", "trace_parent_id", "audit_id"):
            _require(
                isinstance(value, str),
                "REPORT_FIELD_INVALID",
                f"{where}.evidence.{key}",
            )
        elif key == "observed_at":
            _require(
                isinstance(value, str) and _ISO.fullmatch(value),
                "REPORT_TIME_INVALID",
                f"{where}.evidence.observed_at",
            )
        elif key == "resource_ids":
            _require(
                isinstance(value, list) and all(isinstance(v, str) for v in value),
                "REPORT_FIELD_INVALID",
                f"{where}.evidence.resource_ids",
            )
        elif key == "plan_summary":
            _require(
                isinstance(value, (str, dict)),
                "REPORT_FIELD_INVALID",
                f"{where}.evidence.plan_summary",
            )
        elif key == "trace_proof":
            _require(
                isinstance(value, dict),
                "REPORT_FIELD_INVALID",
                f"{where}.evidence.trace_proof",
            )
        elif key == "compared_cases":
            _require(
                isinstance(value, int) and not isinstance(value, bool),
                "REPORT_FIELD_INVALID",
                f"{where}.evidence.compared_cases",
            )
        elif key == "stage_durations":
            _validate_stages(f"{where}.evidence.stage_durations", value)


def _validate_stages(where, stages):
    _require(isinstance(stages, list), "REPORT_FIELD_INVALID", where)
    for index, stage in enumerate(stages):
        _require(
            isinstance(stage, dict)
            and isinstance(stage.get("name"), str)
            and stage["name"]
            and isinstance(stage.get("duration_ms"), (int, float))
            and not isinstance(stage.get("duration_ms"), bool)
            and stage["duration_ms"] >= 0
            and set(stage) <= {"name", "duration_ms", "status", "started_at"},
            "REPORT_STAGE_INVALID",
            f"{where}[{index}]",
        )


def _validate_assertion(index, item, seen):
    where = f"assertions[{index}]"
    _require(isinstance(item, dict), "REPORT_FIELD_INVALID", where)
    unknown = set(item) - _ASSERTION_FIELDS
    _require(not unknown, "REPORT_FIELD_UNKNOWN", f"{where}: {sorted(unknown)}")
    aid = item.get("assertion_id")
    _require(
        isinstance(aid, str) and aid, "REPORT_FIELD_INVALID", where + ".assertion_id"
    )
    _require(aid not in seen, "REPORT_ASSERTION_DUPLICATE", aid)
    seen.add(aid)
    status = item.get("status")
    _require(status in STATUSES, "REPORT_STATUS_INVALID", f"{aid}: {status!r}")
    eid = item.get("evidence_id")
    _require(
        eid is None
        or (
            isinstance(eid, str)
            and _EVIDENCE_ID.fullmatch(eid)
            and eid in KNOWN_EVIDENCE
        ),
        "REPORT_EVIDENCE_ID_UNKNOWN",
        f"{aid}: {eid!r}",
    )
    _require(
        not (eid in PLANNED_EVIDENCE and status == "passed"),
        "REPORT_PLANNED_EVIDENCE_NOT_GRADABLE",
        f"{aid}: {eid} is planned (REPO_PLAN.md 10.1)",
    )
    _require(
        item.get("origin", "contract") in _ORIGINS,
        "REPORT_FIELD_INVALID",
        f"{aid}.origin",
    )
    required = item.get("required_evidence", [])
    _require(
        isinstance(required, list) and all(r in EVIDENCE_FIELDS for r in required),
        "REPORT_EVIDENCE_FIELD_UNKNOWN",
        f"{aid}.required_evidence",
    )
    evidence = item.get("evidence", {})
    _validate_evidence(aid, evidence)
    observations = item.get("observations", {})
    _require(
        isinstance(observations, dict)
        and all(isinstance(v, _SCALAR) for v in observations.values()),
        "REPORT_FIELD_INVALID",
        f"{aid}.observations must be a flat dict of scalars",
    )
    if status == "passed":
        missing = missing_evidence(required, evidence)
        _require(
            not missing, "REPORT_PASSED_WITHOUT_EVIDENCE", f"{aid}: missing {missing}"
        )
    if status == "blocked":
        _require(
            isinstance(item.get("blocked_by"), str) and item["blocked_by"].strip(),
            "REPORT_BLOCKED_WITHOUT_DEPENDENCY",
            aid,
        )
    for name in ("blocked_by", "code", "note", "verifier"):
        _require(
            item.get(name) is None or isinstance(item[name], str),
            "REPORT_FIELD_INVALID",
            f"{aid}.{name}",
        )


def _validate_revision(revision):
    _require(
        isinstance(revision, dict)
        and set(revision) == _REVISION_KEYS
        and revision.get("origin") in REVISION_ORIGINS,
        "REPORT_REVISION_INVALID",
        repr(revision),
    )
    if revision["origin"] == "unknown":
        _require(
            revision["commit"] is None
            and revision["tree"] is None
            and revision["dirty"] is None,
            "REPORT_REVISION_INVALID",
            "origin unknown carries no commit, tree or dirty",
        )
    else:
        _require(
            isinstance(revision["commit"], str)
            and OBJECT_ID.fullmatch(revision["commit"])
            and isinstance(revision["tree"], str)
            and OBJECT_ID.fullmatch(revision["tree"])
            and isinstance(revision["dirty"], bool),
            "REPORT_REVISION_INVALID",
            repr(revision),
        )


def _validate_rotation(report, item):
    """E20 is gradable only for the bound F04 two-phase proof."""
    source = report["source"]
    evidence = item.get("evidence", {})
    rows = {row["assertion_id"]: row for row in report["assertions"]}
    needs = (
        "credential.managed-lookup",
        "credential.business-call",
        "credential.other-workload-denied",
        "credential.anonymous-denied",
        "credential.receipts-clean",
    )
    ids = [
        source.get(k)
        for k in (
            "baseline_call_id",
            "baseline_lookup_id",
            "baseline_denial_id",
            "baseline_anonymous_id",
            "old_key_request_id",
        )
    ]
    ids += [rows.get(k, {}).get("evidence", {}).get("request_id") for k in needs[:-1]]
    _require(
        report["subject"]["id"] == "F04"
        and item["assertion_id"] == "credential.rotation"
        and source.get("phase") == "rotated"
        and source.get("old_key_http") == 401
        and all(rows.get(k, {}).get("status") == "passed" for k in needs)
        and all(
            rows[k].get("observations", {}).get("observed") is True
            for k in (*needs[:3], needs[-1])
        )
        and rows[needs[-1]].get("evidence_id") == "E10"
        and rows[needs[-1]].get("evidence", {}).get("resource_ids")
        == [source.get("runtime_id")]
        and rows[needs[3]].get("observations", {}).get("http_status") == 401
        and all(
            isinstance(i, str)
            and re.fullmatch(r"[a-zA-Z0-9_.-]{6,128}", i)
            and i != UNKNOWN
            for i in ids
        )
        and len(set(ids)) == len(ids)
        and evidence.get("request_id") == source["old_key_request_id"]
        and evidence.get("compared_cases") == 2
        and evidence.get("resource_ids") == [source.get("runtime_id")]
        and item.get("observations", {}).get("observed") is True
        and type(source.get("baseline_observed_at")) in (float, int)
        and 0 < source["baseline_observed_at"] < 253402300800
        and isinstance(evidence.get("observed_at"), str)
        and iso_time(source["baseline_observed_at"]) <= evidence["observed_at"],
        "REPORT_ROTATION_EVIDENCE_INVALID",
    )


def validate_report(report, known_secrets=()):
    """Raise ``ReportError`` unless ``report`` is a valid ``delivery-report/v1``."""
    _require(
        isinstance(report, dict), "REPORT_FIELD_INVALID", "report must be an object"
    )
    _require(
        report.get("apiVersion") == API_VERSION and report.get("kind") == KIND,
        "REPORT_VERSION_UNSUPPORTED",
        f"{report.get('apiVersion')!r}/{report.get('kind')!r}",
    )
    unknown = set(report) - _TOP_FIELDS - _DERIVED_FIELDS
    _require(not unknown, "REPORT_FIELD_UNKNOWN", str(sorted(unknown)))
    missing = _TOP_FIELDS - set(report)
    _require(not missing, "REPORT_FIELD_MISSING", str(sorted(missing)))
    subject = report["subject"]
    _require(
        isinstance(subject, dict)
        and isinstance(subject.get("id"), str)
        and _SUBJECT_ID.fullmatch(subject["id"])
        and subject.get("kind") in SUBJECT_KINDS
        and (subject["kind"] == "fundamental") == subject["id"].startswith("F")
        and (subject["kind"] == "operation") == subject["id"].startswith("OPS"),
        "REPORT_SUBJECT_INVALID",
        repr(subject),
    )
    _require(
        isinstance(report["run_id"], str) and report["run_id"],
        "REPORT_FIELD_INVALID",
        "run_id",
    )
    _require(
        report["provisioned_by"] in PROVISIONED_BY,
        "REPORT_PROVISIONED_BY_INVALID",
        repr(report["provisioned_by"]),
    )
    versions = report["versions"]
    # ``revision`` is optional on input (older reports omit it); new_report always adds it.
    _require(
        isinstance(versions, dict)
        and set(versions) - {"revision"} == _VERSION_KEYS
        and isinstance(versions["blueprint"], str)
        and isinstance(versions["provider"], str)
        and all(
            versions[k] is None or isinstance(versions[k], str)
            for k in ("provider_sha256", "contract")
        ),
        "REPORT_FIELD_INVALID",
        "versions",
    )
    if "revision" in versions:
        _validate_revision(versions["revision"])
    assertions = report["assertions"]
    _require(isinstance(assertions, list), "REPORT_FIELD_INVALID", "assertions")
    seen = set()
    for index, item in enumerate(assertions):
        _validate_assertion(index, item, seen)
    expected = worst_status(a["status"] for a in assertions)
    _require(
        report["status"] == expected,
        "REPORT_STATUS_INCONSISTENT",
        f"declared {report['status']!r}, assertions imply {expected!r}",
    )
    if "delivery_status" in report:
        _require(
            report["delivery_status"] == delivery_status(assertions),
            "REPORT_STATUS_INCONSISTENT",
            "delivery_status",
        )
    if "platform_evidence" in report:
        _require(
            report["platform_evidence"] == platform_evidence(assertions),
            "REPORT_STATUS_INCONSISTENT",
            "platform_evidence",
        )
    _validate_stages("stage_durations", report["stage_durations"])
    resources = report["resources"]
    _require(
        isinstance(resources, list)
        and all(
            isinstance(r, dict)
            and isinstance(r.get("id"), str)
            and r["id"]
            and r.get("ownership") in ("created", "referenced", "unknown")
            and set(r) <= {"id", "kind", "ownership"}
            for r in resources
        ),
        "REPORT_RESOURCE_INVALID",
        "resources",
    )
    cleanup = report["cleanup"]
    _require(
        isinstance(cleanup, dict)
        and isinstance(cleanup.get("responsibility"), str)
        and cleanup["responsibility"]
        and set(cleanup) <= {"responsibility", "retained", "command"}
        and cleanup.get("retained") in (True, False, None)
        and (cleanup.get("command") is None or isinstance(cleanup["command"], str)),
        "REPORT_CLEANUP_INVALID",
        repr(cleanup),
    )
    _require(
        isinstance(report["known_limitations"], list)
        and all(isinstance(x, str) for x in report["known_limitations"]),
        "REPORT_FIELD_INVALID",
        "known_limitations",
    )
    _require(
        isinstance(report["source"], dict)
        and all(isinstance(v, _SCALAR) for v in report["source"].values()),
        "REPORT_FIELD_INVALID",
        "source must be a flat dict of scalars",
    )
    _require(
        report["environment"] is None or isinstance(report["environment"], str),
        "REPORT_FIELD_INVALID",
        "environment",
    )
    _require(
        isinstance(report["generated_at"], str)
        and _ISO.fullmatch(report["generated_at"]),
        "REPORT_TIME_INVALID",
        "generated_at",
    )
    for item in assertions:
        if item.get("evidence_id") == "E20" and item["status"] == "passed":
            _validate_rotation(report, item)
    assert_no_secrets(report, known_secrets)
    return report


# --------------------------------------------------------------------------
# Serialization
# --------------------------------------------------------------------------


def dumps_report(report, known_secrets=()):
    validate_report(report, known_secrets)
    try:
        return json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    except ValueError:
        raise ReportError("REPORT_JSON_INVALID") from None


def strict_json(text):
    """Evidence must have one interpretation across readers."""

    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("duplicate JSON key")
        return obj

    def finite(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError("non-finite number")
        return number

    return json.loads(
        text, object_pairs_hook=unique, parse_constant=finite, parse_float=finite
    )


def loads_report(text, known_secrets=()):
    try:
        report = strict_json(text)
    except (ValueError, RecursionError):
        raise ReportError("REPORT_JSON_INVALID") from None
    return validate_report(report, known_secrets)


def write_report(path, report, known_secrets=()):
    """Validate, scan and write with mode 0600; refuse symlinks."""
    path = Path(path)
    from engine.verify.security_probe import apply_to_report

    updated = apply_to_report(report, path.parent)
    if updated is not report:
        report.clear()
        report.update(updated)
    raw = dumps_report(report, known_secrets).encode()
    _require(not path.is_symlink(), "REPORT_PATH_SYMLINK", str(path))
    preserve = (
        report["subject"]["id"] in ("S01", "S02")
        or (path.parent / "security-events").exists()
    )
    if preserve and path.exists():
        import stat

        with os.fdopen(
            os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)),
            "rb",
        ) as handle:
            info = os.fstat(handle.fileno())
            _require(
                stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid(),
                "REPORT_HISTORY_INVALID",
            )
            previous = handle.read(1048577)
            if len(previous) > 1048576:
                checksum, size = hashlib.sha256(previous), len(previous)
                for chunk in iter(lambda: handle.read(65536), b""):
                    checksum.update(chunk)
                    size += len(chunk)
                previous = json.dumps(
                    {
                        "previous_report_sha256": checksum.hexdigest(),
                        "previous_report_bytes": size,
                    }
                ).encode()
            else:
                try:
                    loads_report(previous.decode(), known_secrets)
                except (ReportError, UnicodeError):
                    previous = json.dumps(
                        {
                            "previous_report_sha256": hashlib.sha256(
                                previous
                            ).hexdigest(),
                            "previous_report_bytes": len(previous),
                        }
                    ).encode()
        folder = path.parent / "report-history"
        _require(not folder.is_symlink(), "REPORT_PATH_SYMLINK")
        folder.mkdir(mode=0o700, exist_ok=True)
        _require(
            folder.stat().st_uid == os.getuid() and not folder.stat().st_mode & 0o077,
            "REPORT_HISTORY_INVALID",
        )
        from engine.verify.security_probe import _write_new

        try:
            _write_new(
                folder / (hashlib.sha256(previous).hexdigest() + ".json"),
                json.loads(previous),
            )
        except FileExistsError:
            pass
    # Never truncate the last complete report during a failed merge.
    fd, temporary = tempfile.mkstemp(prefix=".report-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    return path


# --------------------------------------------------------------------------
# Aggregation
# --------------------------------------------------------------------------


def _traceable(item):
    """Concluded with all required evidence and at least one reference field."""
    evidence = item.get("evidence") or {}
    if missing_evidence(item.get("required_evidence"), evidence):
        return False
    return any(evidence_present(f, evidence.get(f)) for f in REFERENCE_FIELDS)


def summarize_by_evidence(report):
    """Per-E counts for one report plus the evidence traceability rate.

    ``traceability`` counts applicable assertions (status other than
    ``not_applicable``) whose required evidence is complete and that carry
    at least one reference (request/trace/audit id, plan summary, resource
    ids, stage durations or compared cases). Assertions without an E number
    are grouped under ``"unmapped"``.
    """
    validate_report(report)
    groups = {}
    for item in report["assertions"]:
        key = item.get("evidence_id") or "unmapped"
        row = groups.setdefault(
            key, {s: 0 for s in STATUSES} | {"total": 0, "assertions": []}
        )
        row[item["status"]] += 1
        row["total"] += 1
        row["assertions"].append(item["assertion_id"])
    for key, row in groups.items():
        row["planned"] = key in PLANNED_EVIDENCE
        row["status"] = worst_status(s for s in STATUSES if row[s])
    applicable = [a for a in report["assertions"] if a["status"] != "not_applicable"]
    traceable = sum(1 for a in applicable if _traceable(a))
    return {
        "subject": report["subject"]["id"],
        "run_id": report["run_id"],
        "provisioned_by": report["provisioned_by"],
        "status": report["status"],
        "delivery_status": delivery_status(report["assertions"]),
        "platform_evidence": platform_evidence(report["assertions"]),
        "headline": headline(report),
        "evidence": dict(
            sorted(groups.items(), key=lambda kv: (kv[0] == "unmapped", kv[0]))
        ),
        "totals": {
            s: sum(1 for a in report["assertions"] if a["status"] == s)
            for s in STATUSES
        },
        "traceability": {
            "traceable": traceable,
            "applicable": len(applicable),
            "rate": round(traceable / len(applicable), 4) if applicable else None,
        },
    }
