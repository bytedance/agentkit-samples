"""Draft a customer scope authorization from `terraform show -json <planfile>` output.

A draft is NOT an authorization. Repository rules say tool output never grants
remote write permission, so a draft is structurally rejected by the existing
`ScopeAuthorization` validator (extra draft marker fields, `expires_at: 0` and
null limits). Only `confirm()`, given a named human confirmer, produces a file
in the exact existing scope schema, and it can only keep or narrow the drafted
scope.

One confirmation covers the whole scenario: a draft merges the saved plan(s)
available now with caller-supplied exact addresses expected in later stages
(whose plans only exist after an earlier Apply). Confirmation needs only the
confirmer; limits default to the draft's suggestions, else to the conservative
`DEFAULT_LIMITS`. Risks are shown, not acknowledged item by item. Delete and
replace are never in the default scope; they are selected at confirmation
time, per item (`select`) or all at once (`include_destructive=True`).

This module reads only structural plan fields (address, type, mode, actions and
a few address-shape fields). It never copies `values`, `before`, `after`,
`variables` or any other attribute content into drafts, summaries, logs or
exception messages. It does not run Terraform and has no cloud access.
Standard library only.
"""

import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import time


DRAFT_KIND = "scope-authorization-draft"
DRAFT_VERSION = (
    2  # v2: one confirmation, defaults adopted, later-stage addresses merged
)
DRAFT_STATUS = "UNCONFIRMED"
CONFIRMATION_KIND = "scope-authorization-confirmation"
NOTICE = (
    "草稿，不是授权：不能用于 Apply。由确认人核对本摘要（账号、地域、全部阶段的资源与动作、"
    "将采用的限额）后，经 confirm 一次生成覆盖整个场景的正式授权文件。"
)
# Label for addresses the caller expects in later stages; cannot collide with
# a plan label (PLAN_LABEL forbids parentheses).
EXPECTED_LABEL = "(expected-later)"
SOURCE_PLAN, SOURCE_EXPECTED = "plan", "expected-later"
# Conservative limits used when neither the confirmer nor the draft gives a value.
# Mirrors the repository's documented scope example (docs/development-test-authorization.md)
# and S05's one-hour approval window.
DEFAULT_LIMITS = {
    "validity_seconds": 3600,
    "budget_cny": 2,
    "max_model_tokens": 1000,
    "max_apply_attempts": 8,
}
# Exact resource address: optional module path, then `type.name`, optional index.
# A data source (`data.t.n` or `module.m.data.t.n`) does not match.
EXACT_ADDRESS = re.compile(
    r"^(module\.[A-Za-z0-9_-]+(\[[^\]]+\])?\.)*[A-Za-z][A-Za-z0-9_-]*\.[A-Za-z0-9_-]+(\[[^\]]+\])?$"
)

SCENARIOS = ("s01", "s02", "s03", "s04", "s05", "s06", "f02", "f03")
# Exact field set of the existing scope schema (see ScopeAuthorization).
AUTHORIZATION_FIELDS = (
    "schema_version",
    "environment",
    "expected_account_id",
    "region",
    "expires_at",
    "budget_cny",
    "max_model_tokens",
    "max_apply_attempts",
    "scopes",
)
REFERENCE_POLICY = "discovered-read-only"
ENVIRONMENT = "non-production"
DEFAULT_VERBS = ("create", "update")
EXPLICIT_VERBS = ("delete", "replace")
LIMIT_FIELDS = ("budget_cny", "max_model_tokens", "max_apply_attempts")
PLAN_LABEL = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
MAX_CONFIRMER = 200

GROUP_TITLES = (
    ("create", "将创建"),
    ("update", "将修改"),
    (
        "delete_or_replace",
        "将删除或替换（默认不授权，确认时逐项选入或 include_destructive=True 全选）",
    ),
    ("referenced", "只读引用（不授予任何写动作）"),
)


class DraftBlocked(Exception):
    """Stable error code; `field` names a fixed input field, never a plan value."""

    def __init__(self, code, field=None):
        self.code, self.field = code, field
        super().__init__(code if field is None else f"{code}: {field}")


def _require(condition, code, field=None):
    if not condition:
        raise DraftBlocked(code, field)


def _canonical(obj):
    return json.dumps(
        obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode()


def _sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def _positive_int(value):
    return type(value) is int and value > 0


def _positive_number(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


_LIMIT_CHECKS = (
    ("validity_seconds", _positive_int),
    ("budget_cny", _positive_number),
    ("max_model_tokens", _positive_int),
    ("max_apply_attempts", _positive_int),
)


def adopted_limits(suggested):
    """`{name: (value, source)}` used when the confirmer gives no value."""
    suggested = suggested if isinstance(suggested, dict) else {}
    result = {}
    for name, check in _LIMIT_CHECKS:
        value = suggested.get(name)
        if value is None:
            result[name] = (DEFAULT_LIMITS[name], "default")
        else:
            _require(check(value), "SCOPE_DRAFT_TAMPERED", "suggested")
            result[name] = (value, "suggested")
    return result


# ---------------------------------------------------------------------------
# Plan reading: structural fields only.
# ---------------------------------------------------------------------------


def classify(actions):
    """Map Terraform `change.actions` to one verb; None for no-op/read.

    Unknown combinations (e.g. `forget`) block: the existing validator cannot
    express them, so they must not silently pass as something else.
    """
    _require(
        isinstance(actions, list)
        and actions
        and all(isinstance(a, str) for a in actions),
        "SCOPE_DRAFT_PLAN_MALFORMED",
        "actions",
    )
    if actions in (["no-op"], ["read"]):
        return None
    if actions in (["delete", "create"], ["create", "delete"]):
        return "replace"
    if actions in (["create"], ["update"], ["delete"]):
        return actions[0]
    raise DraftBlocked("SCOPE_DRAFT_PLAN_UNSUPPORTED_ACTION", "actions")


def _check_address(row, mode):
    address, rtype = row.get("address"), row.get("type")
    _require(
        isinstance(address, str) and address and isinstance(rtype, str) and rtype,
        "SCOPE_DRAFT_PLAN_MALFORMED",
        "address",
    )
    module = row.get("module_address")
    if module is None:
        rest = address
        _require(
            not address.startswith("module."),
            "SCOPE_DRAFT_PLAN_MALFORMED",
            "module_address",
        )
    else:
        _require(
            isinstance(module, str)
            and module.startswith("module.")
            and address.startswith(module + "."),
            "SCOPE_DRAFT_PLAN_MALFORMED",
            "module_address",
        )
        rest = address[len(module) + 1 :]
    # Classify by `mode`, never by address prefix alone: a nested data source
    # (`module.x.data.t.n`) does not start with "data.".
    prefix = ("data." + rtype + ".") if mode == "data" else (rtype + ".")
    _require(
        rest.startswith(prefix) and len(rest) > len(prefix),
        "SCOPE_DRAFT_PLAN_MALFORMED",
        "address",
    )
    return address


def _walk_state_resources(module):
    if not isinstance(module, dict):
        return
    for resource in module.get("resources") or []:
        if isinstance(resource, dict):
            yield resource
    for child in module.get("child_modules") or []:
        yield from _walk_state_resources(child)


def _read_plan(label, plan):
    _require(isinstance(plan, dict), "SCOPE_DRAFT_PLAN_MALFORMED", "plan")
    version = plan.get("format_version")
    _require(
        isinstance(version, str) and version.split(".")[0] == "1",
        "SCOPE_DRAFT_PLAN_FORMAT",
        "format_version",
    )
    _require(
        plan.get("errored") is not True and not plan.get("deferred_changes"),
        "SCOPE_DRAFT_PLAN_NOT_APPLYABLE",
        "errored",
    )
    rows = plan.get("resource_changes") or []
    _require(isinstance(rows, list), "SCOPE_DRAFT_PLAN_MALFORMED", "resource_changes")
    changes, referenced, moved, unchanged, seen = [], {}, [], 0, set()
    for row in rows:
        _require(
            isinstance(row, dict) and isinstance(row.get("change"), dict),
            "SCOPE_DRAFT_PLAN_MALFORMED",
            "resource_changes",
        )
        mode = row.get("mode")
        _require(mode in ("managed", "data"), "SCOPE_DRAFT_PLAN_MALFORMED", "mode")
        address = _check_address(row, mode)
        change = row["change"]
        # Import is adoption, which phase one does not support (AGENTS.md #11).
        _require(
            change.get("importing") is None,
            "SCOPE_DRAFT_IMPORT_NOT_SUPPORTED",
            "importing",
        )
        actions = change.get("actions")
        verb = classify(actions)
        deposed = row.get("deposed") is not None
        key = (address, deposed)
        _require(key not in seen, "SCOPE_DRAFT_PLAN_DUPLICATE_ADDRESS", "address")
        seen.add(key)
        previous = row.get("previous_address")
        if previous is not None:
            _require(
                isinstance(previous, str) and previous,
                "SCOPE_DRAFT_PLAN_MALFORMED",
                "previous_address",
            )
        if mode == "data":
            # A data source may only be read; any write verb is malformed.
            _require(verb is None, "SCOPE_DRAFT_DATA_SOURCE_WRITE", "actions")
            referenced[address] = {
                "address": address,
                "type": row["type"],
                "mode": "data",
                "plan": label,
            }
            continue
        _require(actions != ["read"], "SCOPE_DRAFT_PLAN_UNSUPPORTED_ACTION", "actions")
        if previous is not None and previous != address:
            moved.append(
                {
                    "address": address,
                    "previous_address": previous,
                    "plan": label,
                    "actions": list(actions),
                }
            )
        if verb is None:
            unchanged += 1
            continue
        # The validator forbids wildcards; an address it cannot accept cannot be drafted.
        _require("*" not in address, "SCOPE_DRAFT_ADDRESS_UNSUPPORTED", "address")
        changes.append(
            {
                "address": address,
                "type": row["type"],
                "verb": verb,
                "actions": list(actions),
                "deposed": deposed,
                "plan": label,
            }
        )
    _require(
        not changes or plan.get("applyable") is True,
        "SCOPE_DRAFT_PLAN_NOT_APPLYABLE",
        "applyable",
    )
    prior = plan.get("prior_state")
    values = prior.get("values") if isinstance(prior, dict) else None
    root = values.get("root_module") if isinstance(values, dict) else None
    for resource in _walk_state_resources(root):
        if resource.get("mode") != "data":
            continue
        address, rtype = resource.get("address"), resource.get("type")
        _require(
            isinstance(address, str) and address and isinstance(rtype, str) and rtype,
            "SCOPE_DRAFT_PLAN_MALFORMED",
            "prior_state",
        )
        referenced.setdefault(
            address, {"address": address, "type": rtype, "mode": "data", "plan": label}
        )
    return changes, list(referenced.values()), moved, unchanged


def _normalize_plans(plans, allow_empty=False):
    if isinstance(plans, dict) and "format_version" in plans:
        plans = {"root": plans}
    if allow_empty and plans in (None, {}, [], ()):
        return {}
    _require(isinstance(plans, dict) and plans, "SCOPE_DRAFT_INPUT_INVALID", "plans")
    for label in plans:
        _require(
            isinstance(label, str) and PLAN_LABEL.match(label),
            "SCOPE_DRAFT_INPUT_INVALID",
            "plans",
        )
    return plans


def _read_expected(expected):
    """Validate caller-supplied `{exact address: [verbs]}` for later stages."""
    if expected is None:
        return []
    field = "expected_later_actions"
    _require(isinstance(expected, dict), "SCOPE_DRAFT_INPUT_INVALID", field)
    items = []
    for address in sorted(expected):
        verbs = expected[address]
        # Exact addresses only: no wildcards and no data sources (read-only by definition).
        _require(
            isinstance(address, str)
            and "*" not in address
            and EXACT_ADDRESS.match(address)
            and isinstance(verbs, (list, tuple))
            and verbs
            and all(isinstance(v, str) for v in verbs)
            and len(verbs) == len(set(verbs))
            and set(verbs) <= set(DEFAULT_VERBS + EXPLICIT_VERBS),
            "SCOPE_DRAFT_INPUT_INVALID",
            field,
        )
        for verb in sorted(verbs):
            items.append(
                {
                    "address": address,
                    "verb": verb,
                    "actions": None,
                    "deposed": False,
                    "plan": EXPECTED_LABEL,
                    "source": SOURCE_EXPECTED,
                }
            )
    return items


# ---------------------------------------------------------------------------
# Draft
# ---------------------------------------------------------------------------


def build_draft(
    plans,
    *,
    scenario,
    run_dir,
    account_id,
    region,
    created_addresses=None,
    plan_sha256=None,
    expected_later_actions=None,
    suggested_budget_cny=None,
    suggested_max_model_tokens=None,
    suggested_validity_seconds=None,
    suggested_max_apply_attempts=None,
    launch_selection_sha256=None,
    now=None,
):
    """Return `(draft, summary)`; neither grants anything.

    plans: one `terraform show -json` object, or `{label: object}` for several
        saved plans under the same scenario run directory (e.g. root and
        build-dependencies). May be empty only when `expected_later_actions`
        is given; the summary then says every write is expected, no real plan yet.
    created_addresses: addresses with a successful creation receipt in this
        run, or None when the caller cannot tell (then every update, delete,
        replace and move is flagged `unknown`).
    plan_sha256: optional `{label: sha256-of-saved-plan-file}` recorded as-is.
    expected_later_actions: optional `{exact address: [verbs]}` for stages
        whose plan cannot exist yet (S01/S02 later phases, S03 later stages,
        S05 runtime), taken from the scenario's own fixed address set. S04 and
        S06 do not pass it. Merged into the same
        draft and marked `expected-later`; create/update join the default
        scope, delete/replace still need explicit selection. Never wildcards.
    """
    _require(scenario in SCENARIOS, "SCOPE_DRAFT_INPUT_INVALID", "scenario")
    _require(
        isinstance(run_dir, str) and Path(run_dir).is_absolute(),
        "SCOPE_DRAFT_INPUT_INVALID",
        "run_dir",
    )
    _require(
        isinstance(account_id, str) and account_id.strip() and account_id != "UNKNOWN",
        "SCOPE_DRAFT_INPUT_INVALID",
        "account_id",
    )
    _require(
        isinstance(region, str) and region.strip() and region != "UNKNOWN",
        "SCOPE_DRAFT_INPUT_INVALID",
        "region",
    )
    if created_addresses is not None:
        created_addresses = set(created_addresses)
        _require(
            all(isinstance(a, str) for a in created_addresses),
            "SCOPE_DRAFT_INPUT_INVALID",
            "created_addresses",
        )
    plans = _normalize_plans(plans, allow_empty=bool(expected_later_actions))
    shas = {}
    if plan_sha256 is not None:
        _require(
            isinstance(plan_sha256, dict)
            and set(plan_sha256) <= set(plans)
            and all(
                isinstance(v, str) and HEX64.match(v) for v in plan_sha256.values()
            ),
            "SCOPE_DRAFT_INPUT_INVALID",
            "plan_sha256",
        )
        shas = dict(plan_sha256)
    suggested = {}
    for name, value, check in (
        ("budget_cny", suggested_budget_cny, _positive_number),
        ("max_model_tokens", suggested_max_model_tokens, _positive_int),
        ("validity_seconds", suggested_validity_seconds, _positive_int),
        ("max_apply_attempts", suggested_max_apply_attempts, _positive_int),
    ):
        _require(
            value is None or check(value),
            "SCOPE_DRAFT_INPUT_INVALID",
            "suggested_" + name,
        )
        suggested[name] = value

    expected = _read_expected(expected_later_actions)

    changes, referenced, moved, unchanged = [], {}, [], 0
    for label in sorted(plans):
        c, r, m, u = _read_plan(label, plans[label])
        changes += [dict(item, source=SOURCE_PLAN) for item in c]
        moved += m
        unchanged += u
        for item in r:
            referenced.setdefault(item["address"], item)
    _require(
        not {i["address"] for i in expected} & set(referenced),
        "SCOPE_DRAFT_INPUT_INVALID",
        "expected_later_actions",
    )
    # The real plan wins for an (address, verb) it already contains.
    planned = {(c["address"], c["verb"]) for c in changes}
    expected = [i for i in expected if (i["address"], i["verb"]) not in planned]
    expected_map = {}
    for item in expected:
        expected_map.setdefault(item["address"], []).append(item["verb"])
    changes += expected

    default_actions, explicit_actions = {}, {}
    for item in changes:
        target = default_actions if item["verb"] in DEFAULT_VERBS else explicit_actions
        verbs = target.setdefault(item["address"], [])
        if item["verb"] not in verbs:
            verbs.append(item["verb"])
    managed = set(default_actions) | set(explicit_actions)
    # A managed address must never also be a read-only reference.
    _require(not managed & set(referenced), "SCOPE_DRAFT_PLAN_MALFORMED", "address")

    def receipt(address):
        if created_addresses is None:
            return "unknown"
        return "present" if address in created_addresses else "missing"

    risks = []
    for item in changes:
        if item["verb"] == "create":
            continue
        state = receipt(item["address"])
        if state != "present":
            risks.append(
                {
                    "address": item["address"],
                    "verb": item["verb"],
                    "plan": item["plan"],
                    "creation_receipt": state,
                    "reason": "SCOPE_DRAFT_RISK_NO_CREATION_RECEIPT",
                }
            )
        if item["deposed"]:
            risks.append(
                {
                    "address": item["address"],
                    "verb": item["verb"],
                    "plan": item["plan"],
                    "creation_receipt": state,
                    "reason": "SCOPE_DRAFT_RISK_DEPOSED_OBJECT",
                }
            )
    for item in moved:
        risks.append(
            {
                "address": item["address"],
                "verb": classify(item["actions"]) or "no-op",
                "previous_address": item["previous_address"],
                "plan": item["plan"],
                "creation_receipt": receipt(item["previous_address"]),
                "reason": "SCOPE_DRAFT_RISK_MOVED_ADDRESS",
            }
        )
    risks.sort(key=lambda r: (r["address"], r["reason"]))

    draft = {
        "draft_kind": DRAFT_KIND,
        "draft_version": DRAFT_VERSION,
        "draft_status": DRAFT_STATUS,
        "notice": NOTICE,
        "generated_at": int(time.time() if now is None else now),
        "plan_sha256": {label: shas.get(label, "UNKNOWN") for label in sorted(plans)},
        # Fields below mirror the scope schema but are deliberately unusable.
        "schema_version": 1,
        "environment": ENVIRONMENT,
        "expected_account_id": account_id,
        "region": region,
        "expires_at": 0,
        "budget_cny": None,
        "max_model_tokens": None,
        "max_apply_attempts": None,
        "scopes": {
            scenario: {
                "run_dir": run_dir,
                "reference_policy": REFERENCE_POLICY,
                "resource_actions": {
                    a: sorted(v) for a, v in sorted(default_actions.items())
                },
            }
        },
        "requires_explicit_selection": {
            a: sorted(v) for a, v in sorted(explicit_actions.items())
        },
        # Subset of the two maps above that comes from the caller's later-stage
        # list rather than a real saved plan.
        "expected_later": {a: sorted(v) for a, v in sorted(expected_map.items())},
        "referenced": sorted(referenced.values(), key=lambda r: r["address"]),
        "risks": risks,
        "unchanged_count": unchanged,
        "suggested": suggested,
        "confirmation_required": ["confirmed_by"],
    }
    if launch_selection_sha256 is not None:
        from engine.provision.authorization import (
            LAUNCH_SELECTION_FIELD,
            valid_scope_keys,
        )

        scope = draft["scopes"][scenario]
        scope[LAUNCH_SELECTION_FIELD] = launch_selection_sha256
        _require(
            valid_scope_keys(scope, scenario),
            "SCOPE_DRAFT_INPUT_INVALID",
            LAUNCH_SELECTION_FIELD,
        )
    draft["draft_sha256"] = _draft_digest(draft)
    return draft, summarize(draft, changes)


def _draft_digest(draft):
    return _sha256(_canonical({k: v for k, v in draft.items() if k != "draft_sha256"}))


def summarize(draft, changes=None):
    """Structured human summary; groups and counts only, no attribute values."""
    scenario = next(iter(draft["scopes"]))
    scope = draft["scopes"][scenario]
    flagged = {r["address"] for r in draft["risks"]}
    expected = draft.get("expected_later") or {}

    def item(address, verb, plan=None):
        later = verb in expected.get(address, ())
        entry = {
            "address": address,
            "verb": verb,
            "risk": address in flagged,
            "source": SOURCE_EXPECTED if later else SOURCE_PLAN,
        }
        plan = EXPECTED_LABEL if later else plan
        if plan is not None:
            entry["plan"] = plan
        return entry

    plans = {}
    for c in changes or []:
        plans.setdefault((c["address"], c["verb"]), c["plan"])
    groups = {"create": [], "update": [], "delete_or_replace": [], "referenced": []}
    for address, verbs in scope["resource_actions"].items():
        for verb in verbs:
            groups[verb].append(item(address, verb, plans.get((address, verb))))
    for address, verbs in draft["requires_explicit_selection"].items():
        for verb in verbs:
            groups["delete_or_replace"].append(
                item(address, verb, plans.get((address, verb)))
            )
    for ref in draft["referenced"]:
        groups["referenced"].append(
            {
                "address": ref["address"],
                "verb": "read-only",
                "risk": False,
                "source": SOURCE_PLAN,
                "plan": ref["plan"],
            }
        )
    writes = [
        e for key in ("create", "update", "delete_or_replace") for e in groups[key]
    ]
    adopted = adopted_limits(draft["suggested"])
    return {
        "draft_status": draft["draft_status"],
        "notice": draft["notice"],
        "scenario": scenario,
        "expected_account_id": draft["expected_account_id"],
        "region": draft["region"],
        "run_dir": scope["run_dir"],
        "plan_sha256": draft["plan_sha256"],
        "counts": {
            **{k: len(v) for k, v in groups.items()},
            "unchanged": draft["unchanged_count"],
            "risks": len(draft["risks"]),
            "from_plan": sum(e["source"] == SOURCE_PLAN for e in writes),
            "expected_later": sum(e["source"] == SOURCE_EXPECTED for e in writes),
        },
        "groups": groups,
        # True when no real saved plan was read: every write is expected-later.
        "expected_only": not draft["plan_sha256"],
        "risks": draft["risks"],
        "suggested": draft["suggested"],
        # Values confirm() adopts when the confirmer gives none.
        "will_adopt": {
            name: {"value": v, "source": s} for name, (v, s) in adopted.items()
        },
        "confirmation_required": draft["confirmation_required"],
        "draft_sha256": draft["draft_sha256"],
    }


def render_summary(summary):
    """Plain text for people. Uses only addresses, verbs and counts."""
    marks = {
        "create": "+",
        "update": "~",
        "delete": "-",
        "replace": "-/+",
        "read-only": "<=",
    }
    c = summary["counts"]
    lines = [
        f"范围授权草稿【{summary['draft_status']}】 {summary['notice']}",
        f"场景 {summary['scenario']} | 账号 {summary['expected_account_id']} | 地域 {summary['region']}",
        f"运行目录 {summary['run_dir']}",
        "Runtime 保底估算：python3 -m engine.provision.plan_pricing --runtime-plan <计划JSON> --hours 1；已有实例及其他资源见 docs/agentkit-plan-pricing.md。",
        (
            "计划 "
            + ", ".join(f"{k} sha256={v}" for k, v in summary["plan_sha256"].items())
            if summary["plan_sha256"]
            else "计划：全部为预期，尚无真实计划"
        ),
        (
            f"合计：将创建 {c['create']}，将修改 {c['update']}，将删除或替换 {c['delete_or_replace']}，"
            f"只读引用 {c['referenced']}，无变更 {c['unchanged']}，风险项 {c['risks']}"
        ),
        f"写动作来源：真实计划 {c['from_plan']}，后续阶段预期 {c['expected_later']}（标 [后续阶段]）",
    ]
    for key, title in GROUP_TITLES:
        lines.append(f"{title}（{len(summary['groups'][key])}）")
        for entry in summary["groups"][key]:
            suffix = "  [风险]" if entry["risk"] else ""
            later = "  [后续阶段]" if entry["source"] == SOURCE_EXPECTED else ""
            plan = f"  ({entry['plan']})" if entry.get("plan") and not later else ""
            lines.append(
                f"  {marks[entry['verb']]:>3} {entry['address']}  {entry['verb']}"
                f"{plan}{later}{suffix}"
            )
    lines.append(f"风险项（{len(summary['risks'])}，仅提示，不要求逐条确认）")
    for risk in summary["risks"]:
        extra = f" <- {risk['previous_address']}" if "previous_address" in risk else ""
        lines.append(
            f"  ! {risk['address']}{extra}  {risk['verb']}  "
            f"创建回执={risk['creation_receipt']}  {risk['reason']}"
        )
    names = {
        "validity_seconds": "有效期（秒）",
        "budget_cny": "预算（元）",
        "max_model_tokens": "Token 上限",
        "max_apply_attempts": "Apply 尝试次数",
    }
    sources = {"suggested": "草稿建议", "default": "保守默认"}
    lines.append(
        "确认时未另行提供则采用："
        + "，".join(
            f"{names[k]} {v['value']}（{sources[v['source']]}）"
            for k, v in summary["will_adopt"].items()
        )
    )
    lines.append(
        "确认只需提供："
        + "、".join(summary["confirmation_required"])
        + "；删除／替换默认不授权，可用 select 逐项选入或 include_destructive=True 全选。"
    )
    lines.append(f"draft_sha256={summary['draft_sha256']}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# Confirmation
# ---------------------------------------------------------------------------


def _verb_map(value, field):
    _require(
        isinstance(value, dict)
        and all(
            isinstance(a, str)
            and a
            and isinstance(v, (list, tuple))
            and v
            and all(isinstance(x, str) for x in v)
            and len(v) == len(set(v))
            for a, v in value.items()
        ),
        "SCOPE_DRAFT_CONFIRMATION_INVALID",
        field,
    )
    return {a: list(v) for a, v in value.items()}


def _within(requested, allowed):
    return all(a in allowed and set(v) <= set(allowed[a]) for a, v in requested.items())


def confirm(
    draft,
    *,
    confirmed_by,
    expires_at=None,
    budget_cny=None,
    max_model_tokens=None,
    max_apply_attempts=None,
    keep=None,
    select=None,
    include_destructive=False,
    now=None,
):
    """One-step confirmation: `(authorization, confirmation)` for the whole scenario.

    confirmed_by: the only mandatory input (who confirmed the summary).
    expires_at / budget_cny / max_model_tokens / max_apply_attempts: optional;
        when omitted, the draft's suggestion is adopted, else `DEFAULT_LIMITS`
        (expiry = now + validity_seconds). `summary["will_adopt"]` shows them.
    keep: optional `{address: [verbs]}` narrowing the drafted create/update
        scope; omitted means keep it unchanged. It can never add anything.
    select: optional `{address: [verbs]}` choosing delete/replace items from
        `requires_explicit_selection`; omitted means none are authorized.
    include_destructive: True selects every delete/replace item in the draft
        at once; cannot be combined with `select`.

    Risks are shown in the summary only; they are recorded, not acknowledged.
    `authorization` retains any cold-preflight selection digest. The confirmer
    and destructive selections are returned in `confirmation`.
    """
    from engine.provision.authorization import LAUNCH_SELECTION_FIELD, valid_scope_keys

    _require(
        isinstance(draft, dict)
        and draft.get("draft_kind") == DRAFT_KIND
        and draft.get("draft_version") == DRAFT_VERSION
        and draft.get("draft_status") == DRAFT_STATUS,
        "SCOPE_DRAFT_NOT_A_DRAFT",
    )
    _require(draft.get("draft_sha256") == _draft_digest(draft), "SCOPE_DRAFT_TAMPERED")
    scopes = draft.get("scopes")
    _require(
        isinstance(scopes, dict) and len(scopes) == 1, "SCOPE_DRAFT_TAMPERED", "scopes"
    )
    scenario, scope = next(iter(scopes.items()))
    _require(
        scenario in SCENARIOS
        and valid_scope_keys(scope, scenario)
        and scope["reference_policy"] == REFERENCE_POLICY
        and isinstance(scope["run_dir"], str)
        and Path(scope["run_dir"]).is_absolute(),
        "SCOPE_DRAFT_TAMPERED",
        "scopes",
    )
    _require(
        all(
            isinstance(draft.get(k), str) and draft[k].strip() and draft[k] != "UNKNOWN"
            for k in ("expected_account_id", "region")
        )
        and draft.get("schema_version") == 1
        and draft.get("environment") == ENVIRONMENT,
        "SCOPE_DRAFT_TAMPERED",
        "target",
    )
    drafted = (
        _verb_map(scope["resource_actions"], "resource_actions")
        if scope["resource_actions"]
        else {}
    )
    explicit = (
        _verb_map(draft["requires_explicit_selection"], "requires_explicit_selection")
        if draft.get("requires_explicit_selection")
        else {}
    )
    _require(
        all(set(v) <= set(DEFAULT_VERBS) for v in drafted.values())
        and all(set(v) <= set(EXPLICIT_VERBS) for v in explicit.values()),
        "SCOPE_DRAFT_TAMPERED",
        "resource_actions",
    )
    later = (
        _verb_map(draft["expected_later"], "expected_later")
        if draft.get("expected_later")
        else {}
    )
    union = {
        a: drafted.get(a, []) + explicit.get(a, [])
        for a in set(drafted) | set(explicit)
    }
    _require(_within(later, union), "SCOPE_DRAFT_TAMPERED", "expected_later")

    # Only the confirmer is mandatory; omitted limits adopt suggestion/default.
    _require(
        isinstance(confirmed_by, str)
        and confirmed_by.strip()
        and len(confirmed_by) <= MAX_CONFIRMER
        and confirmed_by.isprintable(),
        "SCOPE_DRAFT_CONFIRMATION_REQUIRED",
        "confirmed_by",
    )
    current = int(time.time() if now is None else now)
    adopted = adopted_limits(draft.get("suggested"))
    sources = {}
    if expires_at is None:
        expires_at = current + adopted["validity_seconds"][0]
        sources["expires_at"] = adopted["validity_seconds"][1]
    else:
        sources["expires_at"] = "confirmed"
    _require(
        _positive_int(expires_at) and expires_at > current,
        "SCOPE_DRAFT_CONFIRMATION_INVALID",
        "expires_at",
    )
    limits = {}
    for name, value, check in (
        ("budget_cny", budget_cny, _positive_number),
        ("max_model_tokens", max_model_tokens, _positive_int),
        ("max_apply_attempts", max_apply_attempts, _positive_int),
    ):
        if value is None:
            value, sources[name] = adopted[name]
        else:
            sources[name] = "confirmed"
        _require(check(value), "SCOPE_DRAFT_CONFIRMATION_INVALID", name)
        limits[name] = value

    _require(
        type(include_destructive) is bool,
        "SCOPE_DRAFT_CONFIRMATION_INVALID",
        "include_destructive",
    )
    _require(
        not (include_destructive and select is not None),
        "SCOPE_DRAFT_CONFIRMATION_INVALID",
        "include_destructive",
    )
    kept = drafted if keep is None else _verb_map(keep, "keep")
    _require(_within(kept, drafted), "SCOPE_DRAFT_CONFIRM_EXPANDS_SCOPE", "keep")
    if include_destructive:
        chosen = {a: list(v) for a, v in explicit.items()}
    else:
        chosen = {} if select is None else _verb_map(select, "select")
    _require(_within(chosen, explicit), "SCOPE_DRAFT_CONFIRM_EXPANDS_SCOPE", "select")

    final = {}
    for source in (kept, chosen):
        for address, verbs in source.items():
            final.setdefault(address, set()).update(verbs)
    _require(final, "SCOPE_DRAFT_NOTHING_TO_AUTHORIZE")
    _require(
        all("*" not in a and not a.startswith("data.") for a in final),
        "SCOPE_DRAFT_TAMPERED",
        "resource_actions",
    )
    referenced = {
        r.get("address") for r in draft.get("referenced") or [] if isinstance(r, dict)
    }
    _require(not referenced & set(final), "SCOPE_DRAFT_TAMPERED", "referenced")

    # Risks are shown, not acknowledged; record which ones remain in scope.
    risky = {r.get("address") for r in draft.get("risks") or [] if isinstance(r, dict)}

    authorization = {
        "schema_version": 1,
        "environment": ENVIRONMENT,
        "expected_account_id": draft["expected_account_id"],
        "region": draft["region"],
        "expires_at": expires_at,
        **limits,
        "scopes": {
            scenario: {
                "run_dir": scope["run_dir"],
                "reference_policy": REFERENCE_POLICY,
                "resource_actions": {a: sorted(v) for a, v in sorted(final.items())},
            }
        },
    }
    if LAUNCH_SELECTION_FIELD in scope:
        authorization["scopes"][scenario][LAUNCH_SELECTION_FIELD] = scope[
            LAUNCH_SELECTION_FIELD
        ]
    confirmation = {
        "kind": CONFIRMATION_KIND,
        "version": 1,
        "confirmed_by": confirmed_by.strip(),
        "confirmed_at": current,
        "scenario": scenario,
        "draft_sha256": draft["draft_sha256"],
        "plan_sha256": draft.get("plan_sha256"),
        "authorization_sha256": _sha256(dumps_authorization(authorization)),
        "selected_destructive": {a: sorted(v) for a, v in sorted(chosen.items())},
        "include_destructive": include_destructive,
        "narrowed_out": {
            a: sorted(set(v) - set(kept.get(a, ())))
            for a, v in sorted(drafted.items())
            if set(v) - set(kept.get(a, ()))
        },
        "expected_later_authorized": {
            a: sorted(set(v) & final[a])
            for a, v in sorted(later.items())
            if a in final and set(v) & final[a]
        },
        "limit_sources": sources,
        "risks_in_scope": sorted(risky & set(final)),
    }
    return authorization, confirmation


def launch_preflight_draft(
    args, *, scenario, image, route, build, create_role, supplement
):
    """Propose future exact Terraform addresses without claiming a saved Plan exists."""
    from engine.errors import emit
    from engine.provision.authorization import launch_selection_digest
    from engine.provision.customer import save
    from engine.provision.discovery import private_directory
    from engine.provision.model_dependencies import model_actions

    directory = private_directory(args.run_dir)
    if scenario not in ("s01", "s02"):
        raise DraftBlocked("SCOPE_DRAFT_INPUT_INVALID", "scenario")
    addresses = {
        f"volcenginecc_agentkit_{kind}.{scenario}[0]"
        for kind in (
            "gateway_consumer",
            "gateway_consumer_api_key",
            "model_gateway_consumer_config",
        )
    }
    addresses.update(
        {
            "terraform_data.publish_image[0]",
            f"volcenginecc_agentkit_runtime.{scenario}"
            + ("[0]" if scenario == "s01" else ""),
        }
    )
    addresses.update(
        f"volcenginecc_cr_{kind}.{scenario}[0]"
        for kind, key in (
            ("registry", "existing_registry"),
            ("name_space", "existing_namespace"),
            ("repository", "existing_repository"),
        )
        if not image.get(key)
    )
    if create_role:
        addresses.update(
            {
                f"volcenginecc_iam_role.{scenario}[0]",
                "volcenginecc_iam_policy.runtime_model_key[0]",
            }
        )
    if supplement:
        addresses.add("volcenginecc_iam_policy.runtime_supplement[0]")
    if route is None:
        addresses.update(
            model_actions(
                json.loads((directory / "model-dependencies/config.json").read_text())
            )
        )
    if build is None:
        cfg = json.loads((directory / "build-dependencies/config.json").read_text())
        addresses.update(
            address
            for address, key in (
                ("volcenginecc_tos_bucket.build[0]", "tos_bucket"),
                ("volcenginecc_cp_workspace.build[0]", "cp_workspace_id"),
                ("volcenginecc_cp_pipeline.build[0]", "cp_pipeline_id"),
            )
            if cfg[key] is None
        )
    draft, summary = build_draft(
        {},
        scenario=scenario,
        run_dir=str(directory),
        account_id=args.account_id,
        region=args.region,
        expected_later_actions={address: ["create"] for address in sorted(addresses)},
        launch_selection_sha256=launch_selection_digest(args),
        suggested_budget_cny=getattr(args, "budget_cny", None),
        suggested_max_model_tokens=getattr(args, "token_quota", None) or 1000,
    )
    path = directory / f"scope-draft-preflight-{_draft_digest(draft)[:12]}.json"
    write_private(path, dumps_authorization(draft), reuse_existing=True)
    save(
        directory / "preflight.json",
        {
            "schema_version": 1,
            "scope": f"{scenario}_preflight",
            "status": "needs-authorization",
            "cloud_writes": 0,
            "scope_draft": str(path),
            "expected_create_addresses": sorted(addresses),
            "referenced_model": route is not None,
            "referenced_build": build is not None,
            "deferred_checks": (
                ["created-model-route-readback"] if route is None else []
            )
            + (["created-build-dependencies-readback"] if build is None else []),
        },
        [],
    )
    emit(
        "scope_draft",
        status="draft_not_authorization",
        draft=str(path),
        expected_create_addresses=sorted(addresses),
        cloud_writes=0,
    )
    print(render_summary(summary))


def dumps_authorization(authorization):
    """Canonical bytes; sha256 of these equals ScopeAuthorization.sha when written verbatim."""
    return json.dumps(authorization, indent=2, sort_keys=True).encode() + b"\n"


def write_private(path, data, *, reuse_existing=False):
    """Create a new 0600 file inside a private (0700, own) directory; never overwrite.

    With `reuse_existing=True` an existing regular file with identical bytes is
    accepted as-is (idempotent rerun); different content is still refused.
    """
    path = Path(path)
    _require(isinstance(data, (bytes, bytearray)), "SCOPE_DRAFT_OUTPUT_INVALID", "data")
    parent = path.parent
    _require(
        not parent.is_symlink() and parent.is_dir(), "SCOPE_DRAFT_OUTPUT_DIRECTORY"
    )
    info = parent.stat()
    _require(
        info.st_uid == os.getuid() and not info.st_mode & 0o077,
        "SCOPE_DRAFT_OUTPUT_DIRECTORY",
    )
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        if (
            reuse_existing
            and not path.is_symlink()
            and path.is_file()
            and path.read_bytes() == bytes(data)
        ):
            return path
        raise DraftBlocked("SCOPE_DRAFT_OUTPUT_EXISTS") from None
    except OSError:
        raise DraftBlocked("SCOPE_DRAFT_OUTPUT_DIRECTORY") from None
    with os.fdopen(fd, "wb") as stream:
        os.fchmod(stream.fileno(), 0o600)  # independent of the caller's umask
        _require(
            stat.S_IMODE(os.fstat(stream.fileno()).st_mode) == 0o600,
            "SCOPE_DRAFT_OUTPUT_PERMISSIONS",
        )
        stream.write(bytes(data))
        stream.flush()
        os.fsync(stream.fileno())
    return path
