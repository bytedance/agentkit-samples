"""Scenario-neutral destroy checks and a thin orchestrator; Terraform stays the sole writer.

Terraform roots, authorization and cloud readback are injected by the caller. This module
reads only address/mode/type/actions from `terraform show -json` plans, never values or
State, and records one-shot receipts so that a saved destroy plan is never replayed.
"""

import json
import os
from pathlib import Path
import re
import stat
import time

from engine.errors import Blocked, digest, require

SCHEMA_VERSION = 1

# Overall statuses.
AWAITING = "awaiting-destroy-confirmation"
BLOCKED = "blocked"
DESTROYED = "destroyed"
# Deleted by Terraform but the cloud readback could not confirm absence: success-equivalent,
# the receipt lists the addresses that need a manual check.
DESTROYED_UNVERIFIED = "destroyed-unverified"
NO_CHANGES = "no-changes"
SUCCESS = (DESTROYED, DESTROYED_UNVERIFIED, NO_CHANGES)

# Retention reasons.
REFERENCED = "referenced"
PROTECTED = "protected"
SHARED_DEPENDENCY = "shared-dependency"
NO_CREATION_RECEIPT = "no-creation-receipt"
NOT_IN_PLAN = "not-in-plan"

# One-shot receipt statuses, aligned with engine.provision.authorization.
EXECUTING = "executing"
APPLIED = "applied"
FAILED = "failed_requires_new_plan"
INTERRUPTED = "interrupted_requires_reconciliation"
UNKNOWN_OUTCOME = {EXECUTING, INTERRUPTED}

STAGE_NAME = re.compile(r"[a-z0-9][a-z0-9_.-]{0,63}")
NEXT_STEP = (
    "read back the affected resources, reconcile, then generate a new destroy plan"
)

# Post-destroy residue conclusion (E28, planned until real receipts exist). Statuses follow
# delivery-report/v1: passed, failed, blocked, unknown. Not-readable never counts as zero.
RESIDUE_EVIDENCE = "E28"
NOT_READABLE = "not-readable"
UNREAD_REASON = "读回没有给出该地址的结果（入口没有对应的只读探针，或读回失败）"
NO_READBACK_REASON = "调用方没有提供读回"
READBACK_ERROR_REASON = "读回调用失败（不记录细节，可能含敏感信息）"
BYPRODUCT_REASON = "仓库没有该类别的只读探针，未清点；按 note 手工核对"


def _addresses(values, code):
    require(not isinstance(values, (str, bytes)), code)
    out = set(values)
    require(all(isinstance(a, str) and a and "*" not in a for a in out), code)
    return out


def inspect_destroy_plan(plan, *, created, referenced=(), protected=(), targeted=False):
    """Check one saved destroy plan against the receipt-derived ownership sets.

    `targeted` tolerates only Terraform's `complete: false` marker for -target plans;
    errored, deferred, and non-applyable change plans are blocked; empty plans only reach readback.
    """
    created = _addresses(created, "DESTROY_OWNERSHIP_DECLARATION")
    referenced = _addresses(referenced, "DESTROY_OWNERSHIP_DECLARATION")
    protected = _addresses(protected, "DESTROY_OWNERSHIP_DECLARATION")
    require(
        not created & referenced
        and not any(a.startswith("data.") or ".data." in a for a in created),
        "DESTROY_OWNERSHIP_CONFLICT",
    )
    rows = plan.get("resource_changes", []) if isinstance(plan, dict) else []
    valid_rows = rows is None or isinstance(rows, list)
    empty = (
        isinstance(plan, dict)
        and plan.get("applyable") is False
        and valid_rows
        and all(
            isinstance(row, dict)
            and isinstance(row.get("change"), dict)
            and row["change"].get("actions") == ["no-op"]
            for row in rows or []
        )
    )
    require(
        isinstance(plan, dict)
        and not plan.get("errored")
        and (plan.get("applyable") is True or empty)
        and valid_rows
        and not plan.get("deferred_changes")
        and (targeted or plan.get("complete") is not False),
        "DESTROY_PLAN_INCOMPLETE",
    )
    deletions = []
    for row in plan.get("resource_changes") or []:
        try:
            address, mode, kind = row["address"], row.get("mode"), row.get("type")
            actions = list(row["change"]["actions"])
        except (KeyError, TypeError):
            raise Blocked("DESTROY_PLAN_UNREADABLE") from None
        require(
            isinstance(address, str)
            and mode in ("managed", "data")
            and (kind is None or isinstance(kind, str)),
            "DESTROY_PLAN_UNREADABLE",
        )
        if actions == ["no-op"]:
            continue
        if mode == "data":
            require(actions == ["read"], "DESTROY_DATA_SOURCE_WRITE")
            continue
        require(
            not row.get("previous_address") or row["previous_address"] == address,
            "DESTROY_UNEXPECTED_STATE_MOVE",
        )
        require(address not in referenced, "DESTROY_REFERENCED_RESOURCE")
        require(actions == ["delete"], "DESTROY_NON_DELETE_ACTION")
        require(address not in protected, "DESTROY_PROTECTED_RESOURCE")
        require(address in created, "DESTROY_OUTSIDE_OWNERSHIP")
        deletions.append(address)
    require(len(deletions) == len(set(deletions)), "DESTROY_PLAN_UNREADABLE")
    deleting = set(deletions)
    retained = [
        {"address": a, "reason": PROTECTED if a in protected else NOT_IN_PLAN}
        for a in sorted(created - deleting)
    ]
    return {
        "schema_version": SCHEMA_VERSION,
        "delete": sorted(deleting),
        "retained": retained,
        "referenced": sorted(referenced),
        "counts": {
            "delete": len(deleting),
            "retained": len(retained),
            "referenced": len(referenced),
        },
    }


def _stage(value):
    stage = {"name": value} if isinstance(value, str) else value
    require(
        isinstance(stage, dict)
        and isinstance(stage.get("name"), str)
        and STAGE_NAME.fullmatch(stage["name"])
        and type(stage.get("dependency", False)) is bool,
        "DESTROY_STAGE_DECLARATION",
    )
    return stage


def plan_order(stages, *, include_dependencies=False):
    """Reverse the declared deployment order; shared dependency roots stay unless requested."""
    stages = [_stage(s) for s in stages]
    require(
        len({s["name"] for s in stages}) == len(stages), "DESTROY_STAGE_DECLARATION"
    )
    return [
        s
        for s in reversed(stages)
        if include_dependencies or not s.get("dependency", False)
    ]


def _residuals(items):
    out = []
    for item in items:
        if isinstance(item, str):
            item = {"item": item, "note": ""}
        require(
            isinstance(item, dict)
            and isinstance(item.get("item"), str)
            and item["item"]
            and isinstance(item.get("note", ""), str),
            "DESTROY_RESIDUAL_DECLARATION",
        )
        out.append({"item": item["item"], "note": item.get("note", "")})
    return out


def summarize(inspections, *, excluded=(), unreceipted=(), residuals=()):
    """Human-facing summary. `inspections` maps stage name to inspect_destroy_plan results;
    `excluded` names shared-dependency roots kept by default; `unreceipted` maps stage name
    to addresses with no creation receipt; residuals are informational only, never deleted."""
    delete, retain = [], []
    for name, result in inspections.items():
        delete.extend({"stage": name, "address": a} for a in result["delete"])
        retain.extend({"stage": name, **r} for r in result["retained"])
        retain.extend(
            {"stage": name, "address": a, "reason": REFERENCED}
            for a in result["referenced"]
        )
    for name, addresses in dict(unreceipted).items():
        retain.extend(
            {"stage": name, "address": a, "reason": NO_CREATION_RECEIPT}
            for a in sorted(addresses)
        )
    retain.extend(
        {"stage": name, "address": None, "reason": SHARED_DEPENDENCY}
        for name in excluded
    )
    residuals = _residuals(residuals)
    lines = [f"delete  {d['stage']}: {d['address']}" for d in delete]
    lines += [
        f"retain  {r['stage']}: {r['address'] or '(whole root)'}  [{r['reason']}]"
        for r in retain
    ]
    lines += [
        f"residual (not managed by Terraform, not deleted): {r['item']}"
        + (f" - {r['note']}" if r["note"] else "")
        for r in residuals
    ]
    return {
        "schema_version": SCHEMA_VERSION,
        "delete": delete,
        "retain": retain,
        "residuals": residuals,
        "counts": {
            "delete": len(delete),
            "retain": len(retain),
            "residuals": len(residuals),
        },
        "text": "\n".join(lines) or "nothing to destroy",
    }


class _Receipts:
    """One-shot plan receipts in a caller-owned private directory (O_EXCL, 0600)."""

    def __init__(self, directory):
        self.dir = Path(directory)
        require(
            not self.dir.is_symlink() and self.dir.is_dir(), "DESTROY_RECEIPT_DIRECTORY"
        )
        info = self.dir.stat()
        require(
            info.st_uid == os.getuid() and not info.st_mode & 0o077,
            "DESTROY_RECEIPT_DIRECTORY",
        )

    def entries(self):
        out = []
        for path in sorted(self.dir.glob("destroy-*.json")):
            require(
                not path.is_symlink() and stat.S_ISREG(path.lstat().st_mode),
                "DESTROY_RECEIPT_INVALID",
            )
            try:
                value = json.loads(path.read_text())
            except ValueError:
                raise Blocked("DESTROY_RECEIPT_INVALID") from None
            require(
                isinstance(value, dict) and isinstance(value.get("status"), str),
                "DESTROY_RECEIPT_INVALID",
            )
            out.append(value)
        return out

    def path(self, stage, sha):
        return self.dir / f"destroy-{stage}-{sha}.json"

    def start(self, stage, sha, deletions, basis):
        record = {
            "schema_version": SCHEMA_VERSION,
            "status": EXECUTING,
            "stage": stage,
            "plan_sha256": sha,
            "delete": deletions,
            "basis": basis,
            "observed_at": int(time.time()),
        }
        try:
            fd = os.open(
                self.path(stage, sha),
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                0o600,
            )
        except FileExistsError:
            raise Blocked("DESTROY_PLAN_ALREADY_ATTEMPTED") from None
        with os.fdopen(fd, "w") as out:
            json.dump(record, out)
            out.flush()
            os.fsync(out.fileno())
        return record

    def finish(self, record, status):
        record = dict(record, status=status, finished_at=int(time.time()))
        path = self.path(record["stage"], record["plan_sha256"])
        temp = path.with_name(path.name + ".tmp")
        temp.unlink(missing_ok=True)
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as out:
            json.dump(record, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp, path)


def require_unstarted_main(directory):
    """Dependency-only cleanup is eligible only before the main root was bound."""
    markers = (
        "profile.json",
        "terraform.tfstate",
        "terraform.tfstate.backup",
        "input.sha256",
    )
    require(
        not any(
            (directory / name).exists() or (directory / name).is_symlink()
            for name in markers
        )
        and not any(directory.glob("customer-attempt-*.json")),
        "DEPENDENCY_CLEANUP_REQUIRES_MAIN_PROFILE",
    )


def run_destroy(
    stages,
    *,
    receipts_dir,
    readback=None,
    authorize=None,
    finish_attempt=None,
    confirmed=False,
    include_dependencies=False,
    residuals=(),
):
    """Plan, inspect, authorize, apply and read back each root in reverse deployment order.

    Each stage is a dict:
      name         stable root name (deployment order is the list order)
      terraform    object with plan_destroy(targets) -> (plan_path, show_json) and apply(plan_path)
      created      addresses from creation receipts (ledger applied creates)
      referenced   read-only addresses/labels that must still exist afterwards
      protected    addresses that must never be deleted (prevent_destroy, explicit keep)
      declared     optional: addresses the root may manage; those without receipts are retained
      dependency   True for shared build/model dependency roots (excluded by default)
    authorize(stage_name, show_json, plan_sha256) -> attempt | None, raising Blocked to refuse
    (e.g. wraps ScopeAuthorization.consume); finish_attempt(attempt, status) closes it.
    readback(expected_absent, referenced) -> {address: state}; optional. `expected_absent`
      holds the addresses deleted by this run plus receipt-created addresses that the destroy
      plan no longer contains (an empty Terraform State is not proof that nothing remains).
      A state is "absent", "present", "unknown", or {"state": "absent" | "present" |
      "not-readable", "reason": str}. Missing readback, missing keys, other values or a
      non-Blocked exception count as not readable. An expected-absent address read back
      "present" or a referenced one read back "absent" blocks. Unreadable referenced
      addresses are only noted in the receipt; unreadable expected-absent addresses yield
      status `destroyed-unverified` (success-equivalent) with `manual_check` listing them.
      The readback may raise `Blocked` to stop with its code (the receipt then requires
      reconciliation).
    The receipt's `residue` (see `_residue`) is the independent post-destroy conclusion.
    `confirmed=True` is the one-shot explicit confirmation (CLI `--yes`) and takes precedence.
    """
    declared_stages = [_stage(s) for s in stages]
    order = plan_order(declared_stages, include_dependencies=include_dependencies)
    excluded = [
        s["name"]
        for s in declared_stages
        if s.get("dependency") and not include_dependencies
    ]
    basis = (
        "explicit-confirmation"
        if confirmed is True
        else ("scope-authorization" if authorize else None)
    )
    receipt = {
        "schema_version": SCHEMA_VERSION,
        "status": None,
        "basis": basis,
        "order": [s["name"] for s in order],
        "excluded_dependencies": excluded,
        "stages": [],
        "deleted": [],
        "retained": [],
        "residuals": _residuals(residuals),
        "readback": None,
        "requires_reconciliation": False,
    }

    def stop(code, stage=None, reconcile=False):
        receipt.update(status=BLOCKED, code=code, requires_reconciliation=reconcile)
        if stage:
            receipt["blocked_stage"] = stage
        if reconcile:
            receipt["next_step"] = NEXT_STEP
        return _finish(receipt, inspections, excluded, unreceipted, checks)

    inspections, unreceipted, checks = {}, {}, None
    try:
        ledger = _Receipts(receipts_dir)
        require(
            not any(r["status"] in UNKNOWN_OUTCOME for r in ledger.entries()),
            "DESTROY_OUTCOME_UNKNOWN",
        )
    except Blocked as exc:
        return stop(str(exc), reconcile=str(exc) == "DESTROY_OUTCOME_UNKNOWN")

    deleted_all, referenced_all, applied_any = receipt["deleted"], set(), False
    for stage in order:
        name = stage["name"]
        try:
            created = _addresses(
                stage.get("created", ()), "DESTROY_OWNERSHIP_DECLARATION"
            )
            referenced = _addresses(
                stage.get("referenced", ()), "DESTROY_OWNERSHIP_DECLARATION"
            )
            protected = _addresses(
                stage.get("protected", ()), "DESTROY_OWNERSHIP_DECLARATION"
            )
            declared = _addresses(
                stage.get("declared", ()), "DESTROY_OWNERSHIP_DECLARATION"
            )
            require(not created & referenced, "DESTROY_OWNERSHIP_CONFLICT")
        except Blocked as exc:
            return stop(str(exc), name)
        unreceipted[name] = sorted(declared - created - referenced)
        referenced_all |= referenced
        entry = {
            "name": name,
            "status": None,
            "plan_sha256": None,
            "delete": [],
            "retained": [],
        }
        receipt["stages"].append(entry)
        targets = sorted(created - protected - referenced)
        if not targets:
            entry["status"] = "nothing-owned"
            inspections[name] = inspect_destroy_plan(
                {"applyable": True, "resource_changes": []},
                created=created,
                referenced=referenced,
                protected=protected,
            )
            entry["retained"] = inspections[name]["retained"]
            continue
        try:
            plan_path, parsed = stage["terraform"].plan_destroy(targets)
            plan_path = Path(plan_path)
            sha = digest(plan_path.read_bytes())
            entry["plan_sha256"] = sha
            result = inspect_destroy_plan(
                parsed,
                created=created,
                referenced=referenced,
                protected=protected,
                targeted=True,
            )
        except Blocked as exc:
            entry["status"] = BLOCKED
            return stop(str(exc), name)
        except (
            Exception
        ):  # Terraform/tooling failure: no details, which may hold secrets.
            entry["status"] = BLOCKED
            return stop("DESTROY_PLAN_FAILED", name)
        inspections[name] = result
        entry.update(delete=result["delete"], retained=result["retained"])
        if not result["delete"]:
            entry["status"] = NO_CHANGES
            continue
        if basis is None:
            entry["status"] = "planned"
            continue
        # Authorize and claim the one-shot receipt immediately before Apply.
        attempt = None
        try:
            require(digest(plan_path.read_bytes()) == sha, "DESTROY_PLAN_CHANGED")
            if basis == "scope-authorization":
                attempt = authorize(name, parsed, sha)
            record = ledger.start(name, sha, result["delete"], basis)
        except Blocked as exc:
            entry["status"] = BLOCKED
            if attempt is not None and finish_attempt:
                finish_attempt(attempt, FAILED)
            return stop(str(exc), name)
        try:
            stage["terraform"].apply(plan_path)
        except Exception:
            ledger.finish(record, FAILED)
            if attempt is not None and finish_attempt:
                finish_attempt(attempt, FAILED)
            entry["status"] = FAILED
            return stop("DESTROY_APPLY_FAILED", name, reconcile=True)
        except BaseException:
            ledger.finish(record, INTERRUPTED)
            if attempt is not None and finish_attempt:
                finish_attempt(attempt, INTERRUPTED)
            raise
        ledger.finish(record, APPLIED)
        if attempt is not None and finish_attempt:
            finish_attempt(attempt, APPLIED)
        entry["status"] = APPLIED
        entry["finished_at"] = int(time.time())
        applied_any = True
        deleted_all.extend(result["delete"])

    if basis is None:
        planned = any(e["status"] == "planned" for e in receipt["stages"])
        receipt["status"] = AWAITING if planned else NO_CHANGES
        if planned:
            receipt["code"] = "DESTROY_CONFIRMATION_REQUIRED"
        return _finish(receipt, inspections, excluded, unreceipted)

    deleted_all.sort()
    expected_absent = sorted(
        {
            *deleted_all,
            *(
                r["address"]
                for result in inspections.values()
                for r in result["retained"]
                if r["reason"] == NOT_IN_PLAN
            ),
        }
    )
    observed, failure = {}, None if callable(readback) else NO_READBACK_REASON
    if callable(readback):
        try:
            observed = readback(expected_absent, sorted(referenced_all))
        except Blocked as exc:
            receipt["readback"] = {"status": BLOCKED, "code": str(exc)}
            return stop(str(exc), reconcile=True)
        except Exception:  # no details, which may hold secrets
            observed, failure = {}, READBACK_ERROR_REASON
        if not isinstance(observed, dict):
            observed, failure = {}, READBACK_ERROR_REASON
    checks = {
        a: _observation(observed.get(a), failure or UNREAD_REASON)
        for a in [*expected_absent, *referenced_all]
    }
    states = {
        a: "unknown" if state == NOT_READABLE else state
        for a, (state, _) in checks.items()
    }
    still = [a for a in expected_absent if states[a] == "present"]
    missing = sorted(a for a in referenced_all if states[a] == "absent")
    unverified = [a for a in expected_absent if states[a] == "unknown"]
    ref_unknown = sorted(a for a in referenced_all if states[a] == "unknown")
    receipt["readback"] = {
        "status": BLOCKED
        if still or missing
        else ("unverified" if unverified else "passed"),
        "absent": [a for a in expected_absent if states[a] == "absent"],
        "present": sorted(a for a in referenced_all if states[a] == "present"),
        "unverified_deleted": unverified,
        "unverified_referenced": ref_unknown,
    }
    evidence = {
        a: ev
        for a in [*expected_absent, *referenced_all]
        if (ev := _readback_evidence(observed.get(a)))
    }
    if evidence:
        receipt["readback"]["evidence"] = evidence
    if not callable(readback):
        receipt["readback"]["note"] = "no readback provided by the caller"
    if ref_unknown:
        receipt.setdefault("notes", []).append(
            "referenced resources could not be read back; check manually that they still exist"
        )
    if still:
        receipt["readback"]["code"] = "DESTROY_RESOURCE_STILL_PRESENT"
        return stop("DESTROY_RESOURCE_STILL_PRESENT", reconcile=True)
    if missing:
        receipt["readback"]["code"] = "DESTROY_REFERENCED_RESOURCE_MISSING"
        return stop("DESTROY_REFERENCED_RESOURCE_MISSING", reconcile=True)
    if unverified:
        receipt["manual_check"] = unverified
    receipt["status"] = (
        (DESTROYED_UNVERIFIED if unverified else DESTROYED)
        if applied_any
        else NO_CHANGES
    )
    return _finish(receipt, inspections, excluded, unreceipted, checks)


_EVIDENCE_SCALAR_KEYS = (
    "resource_id",
    "runtime_id",
    "consumer_api_key_id",
    "inbound_auth_config_id",
    "auth_type",
    "operation",
    "readback_operation",
    "http",
    "readback_http",
    "code",
    "readback_code",
    "request_id",
    "runtime_request_id",
    "audit_id",
    "observed_at",
    "state",
    "revoked",
    "reclaimed",
    "data_plane_cache_ttl_seconds",
    "elapsed_seconds",
    "cache_window_elapsed",
    "list_http",
    "list_total_count",
    "list_items_empty",
    "list_request_id",
    "get_http",
    "get_code",
    "get_request_id",
    "verified_config_count",
    "inbound_auth_capture_failed",
    "cloudtrail_create_event_id",
    "cloudtrail_delete_event_id",
    "cloudtrail_create_config_id",
    "cloudtrail_delete_config_id",
    "cloudtrail_same_account",
    "cloudtrail_delete_error_code",
)


def _readback_evidence(value):
    """Keep only whitelisted non-secret scalar fields from an optional readback evidence dict."""
    raw = value.get("evidence") if isinstance(value, dict) else None
    if not isinstance(raw, dict):
        return None
    out = {
        k: raw[k]
        for k in _EVIDENCE_SCALAR_KEYS
        if k in raw and isinstance(raw[k], (str, int, float, bool))
    }
    return out or None


def _observation(value, default_reason):
    """Normalize one readback value to (state, reason); a reason is kept only when not readable."""
    state, reason = (
        (value.get("state"), value.get("reason"))
        if isinstance(value, dict)
        else (value, None)
    )
    if state in ("absent", "present"):
        return state, None
    return NOT_READABLE, reason if isinstance(
        reason, str
    ) and reason.strip() else default_reason


def _not_read(receipt):
    if receipt["status"] == AWAITING:
        return "销毁计划尚未执行（需要 --yes 或含 delete 的范围授权），未读回"
    if receipt["status"] == BLOCKED:
        where = (
            f"于 {receipt['blocked_stage']} " if receipt.get("blocked_stage") else ""
        )
        return f"销毁{where}阻断（{receipt.get('code')}），未完成读回"
    return "没有确认或授权，未执行销毁和读回"


def _residue(receipt, inspections, checks):
    """Post-destroy residue conclusion (E28) from creation receipts and the caller's readback.

    created     receipt-created addresses of the destroyed roots, read back absent, present
                (residue) or not-readable (n/a with a reason; never counted as zero)
    referenced  read back still present: the real-environment counterpart of E07
    retained    protected, shared-dependency and no-creation-receipt entries; not read back
    byproducts  declared residuals outside Terraform; UNKNOWN without a read-only probe
    Status: failed on any residue or missing reference; blocked when anything is not
    readable, nothing has a creation receipt or the readback was not reached; unknown when
    only byproducts are UNKNOWN; passed otherwise.
    """
    out = {"schema_version": SCHEMA_VERSION, "evidence_id": RESIDUE_EVIDENCE}
    if checks is None:
        return {
            **out,
            "status": BLOCKED,
            "blocked_by": _not_read(receipt),
            "created": None,
            "referenced": None,
            "retained": None,
            "byproducts": None,
            "counts": None,
        }

    def item(address, **extra):
        state, reason = checks[address]
        return {
            **extra,
            "address": address,
            "result": state,
            **({"reason": reason} if reason else {}),
        }

    def count(rows, result):
        return sum(1 for row in rows if row["result"] == result)

    created = [
        item(address, stage=name, source=source)
        for name, result in inspections.items()
        for address, source in [
            *((a, "deleted") for a in result["delete"]),
            *(
                (r["address"], NOT_IN_PLAN)
                for r in result["retained"]
                if r["reason"] == NOT_IN_PLAN
            ),
        ]
    ]
    referenced = [
        item(a)
        for a in sorted(
            {a for result in inspections.values() for a in result["referenced"]}
        )
    ]
    retained = [
        r
        for r in receipt["retained"]
        if r["reason"] in (PROTECTED, SHARED_DEPENDENCY, NO_CREATION_RECEIPT)
    ]
    byproducts = [
        {
            "item": r["item"],
            "note": r["note"],
            "result": "UNKNOWN",
            "reason": BYPRODUCT_REASON,
        }
        for r in receipt["residuals"]
    ]
    counts = {
        "created": len(created),
        "absent": count(created, "absent"),
        "present": count(created, "present"),
        "not_readable": count(created, NOT_READABLE),
        "referenced": len(referenced),
        "referenced_present": count(referenced, "present"),
        "referenced_absent": count(referenced, "absent"),
        "referenced_not_readable": count(referenced, NOT_READABLE),
        "retained": len(retained),
        "byproducts_unknown": len(byproducts),
    }
    unreadable = counts["not_readable"] + counts["referenced_not_readable"]
    note = None
    if counts["present"] or counts["referenced_absent"]:
        status, why = "failed", None
    elif not created:
        status, why = BLOCKED, "没有带创建回执的 created 资源，残留结论无依据"
    elif unreadable:
        status, why = (
            BLOCKED,
            f"{unreadable} 个资源无法只读读回（见各项 reason），不计为已删除或仍存在",
        )
    else:
        status, why = ("unknown" if byproducts else "passed"), None
        if byproducts:
            note = (
                f"{len(byproducts)} 类 Terraform 之外的副产物没有只读探针，记为 UNKNOWN"
            )
    return {
        **out,
        "status": status,
        "blocked_by": why,
        **({"note": note} if note else {}),
        "created": created,
        "referenced": referenced,
        "retained": retained,
        "byproducts": byproducts,
        "counts": counts,
    }


def _finish(receipt, inspections, excluded, unreceipted, checks=None):
    summary = summarize(
        inspections,
        excluded=excluded,
        unreceipted=unreceipted,
        residuals=receipt["residuals"],
    )
    receipt["retained"] = summary["retain"]
    receipt["residue"] = residue = _residue(receipt, inspections, checks)
    counts = residue["counts"]
    receipt["summary"] = (
        summary["text"]
        + f"\nresidue {residue['status']}: "
        + (
            residue["blocked_by"]
            if counts is None
            else f"created absent {counts['absent']}/{counts['created']}, present {counts['present']}, "
            f"n/a {counts['not_readable']}; referenced present {counts['referenced_present']}"
            f"/{counts['referenced']}; byproducts UNKNOWN {counts['byproducts_unknown']}"
        )
    )
    return receipt
