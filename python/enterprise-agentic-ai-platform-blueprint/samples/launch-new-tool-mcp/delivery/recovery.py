"""S03 recovery requires exact live grants and prior successful create receipts."""

import os

from engine.provision.authorization import ScopeAuthorization, scope_attempt_paths
from engine.errors import require


def authorize(tf, address, actions):
    grant = getattr(tf, "authorization", None)
    require(
        isinstance(grant, ScopeAuthorization)
        and grant.scenario == "s03"
        and grant.tf is tf
        and grant.run == tf.run.resolve(),
        "S03_RECOVERY_SCOPE_REQUIRED",
    )
    grant.check()
    verb = "replace" if actions == ["delete", "create"] else "update"
    require(
        verb in grant.scope["resource_actions"].get(address, []),
        "SCOPE_AUTHORIZATION_PLAN_OUTSIDE_SCOPE",
    )
    created = set()
    require(
        not grant.ledger.is_symlink()
        and grant.ledger.stat().st_uid == os.getuid()
        and not grant.ledger.stat().st_mode & 0o077,
        "SCOPE_AUTHORIZATION_RECEIPT",
    )
    records = [grant.record(path) for path in scope_attempt_paths(grant.ledger)]
    require(
        all(
            row.get("status")
            in (
                "executing",
                "started",
                "interrupted_requires_reconciliation",
                "applied",
                "failed_requires_new_plan",
            )
            and isinstance(row.get("changes"), list)
            and row.get("scenario") in grant.policy["scopes"]
            for row in records
        ),
        "SCOPE_AUTHORIZATION_RECEIPT",
    )
    require(
        not any(
            row.get("status")
            in ("executing", "started", "interrupted_requires_reconciliation")
            for row in records
        ),
        "PREVIOUS_APPLY_REQUIRES_RECONCILIATION",
    )
    for row in records:
        if row.get("scenario") != "s03" or row.get("status") != "applied":
            continue
        require(isinstance(row.get("changes"), list), "SCOPE_AUTHORIZATION_RECEIPT")
        for change in row["changes"]:
            require(
                isinstance(change, dict)
                and isinstance(change.get("address"), str)
                and isinstance(change.get("actions"), list),
                "SCOPE_AUTHORIZATION_RECEIPT",
            )
            if change["actions"] == ["create"]:
                created.add(change["address"])
            elif change["actions"] == ["delete"]:
                created.discard(change["address"])
    require(address in created, "SCOPE_AUTHORIZATION_NOT_OWNED")
