"""Bounded development/test grants; receipts record attempts, never resource state."""

import json
import math
import os
from pathlib import Path
import stat
import time

from engine.errors import Blocked, digest, require


SCOPE_ENV = "AGENT_INFRA_DEPLOYMENT_AUTHORIZATION"
SCENARIO_ENV = "AGENT_INFRA_SCENARIO"
SCOPE_SCENARIOS = frozenset(
    {"s01", "s02", "s03", "s04", "s05", "s06", "s07", "f02", "f03", "f09", "f15"}
)
LAUNCH_SELECTION_FIELD = "launch_selection_sha256"
LAUNCH_REFERENCE_ARGS = (
    "delivery_run",
    "gateway_id",
    "model_provider_id",
    "model_name",
    "role_name",
    "registry",
    "namespace",
    "tos_bucket",
    "cp_workspace_id",
    "cp_pipeline_id",
    "runtime_gateway_id",
)


def launch_selection_digest(args, scenario=None):
    keys = LAUNCH_REFERENCE_ARGS + (
        ("run_name", "token_quota") if scenario == "s03" else ()
    )
    return digest(
        json.dumps(
            {key: getattr(args, key, None) for key in keys},
            sort_keys=True,
        ).encode()
    )


def valid_scope_keys(scope, scenario):
    required = {"run_dir", "reference_policy", "resource_actions"}
    if not isinstance(scope, dict):
        return False
    if set(scope) == required:
        return True
    selected = scope.get(LAUNCH_SELECTION_FIELD)
    return (
        scenario in ("s01", "s02", "s03")
        and set(scope) == required | {LAUNCH_SELECTION_FIELD}
        and isinstance(selected, str)
        and len(selected) == 64
        and all(char in "0123456789abcdef" for char in selected)
    )


def check_launch_scope_selection(args, scenario):
    """Bind cold-preflight intent before any dependency can be applied."""
    path = os.environ.get(SCOPE_ENV)
    if not path:
        return
    policy = ScopeAuthorization.record(Path(path))
    scopes = policy.get("scopes")
    require(
        isinstance(scopes, dict) and scenario in scopes, "SCOPE_AUTHORIZATION_SCENARIO"
    )
    scope = scopes[scenario]
    require(valid_scope_keys(scope, scenario), "SCOPE_AUTHORIZATION_FIELDS")
    if LAUNCH_SELECTION_FIELD in scope:
        require(
            not getattr(args, "config", None)
            and scope[LAUNCH_SELECTION_FIELD]
            == launch_selection_digest(args, scenario),
            "SCOPE_AUTHORIZATION_LAUNCH_SELECTION_CHANGED",
        )


def valid_budget(value):
    """An unlimited budget must be explicit; missing/null is not authorization."""
    return value == "unlimited" or (
        type(value) in (int, float) and math.isfinite(value) and value > 0
    )


def budget_within(value, limit):
    return valid_budget(value) and (
        limit == "unlimited" or type(value) in (int, float) and value <= limit
    )


def valid_expiry(value):
    """Only explicit unlimited grants omit expiration; missing values still fail."""
    return value == "unlimited" or (type(value) is int and value > 0)


def scope_attempt_paths(ledger):
    """Read attempts in the order their sequence numbers were reserved."""

    def attempt_order(path):
        scenario, _, sequence = path.stem.rpartition("-attempt-")
        require(
            scenario and sequence.isascii() and sequence.isdecimal(),
            "SCOPE_AUTHORIZATION_RECEIPT",
        )
        return scenario, int(sequence)

    return sorted(ledger.glob("*.json"), key=attempt_order)


def planned_token_limits(limits, maximum, quota=None):
    """Accept only a known enabled per-minute Token limit from typed plan JSON."""
    if not isinstance(limits, dict) or limits.get("enable") is not True:
        return False
    rules = limits.get("rules")
    if not isinstance(rules, list) or len(rules) != 1:
        return False
    rule = rules[0]
    if not isinstance(rule, dict) or rule.get("type") != "Token":
        return False
    value, period = rule.get("value"), rule.get("period")
    return (
        type(value) is int
        and 0 < value <= maximum
        and (quota is None or value == quota)
        and isinstance(period, dict)
        and period.get("period_type") == "Minute"
        # Terraform may omit an optional null field. Non-null custom windows
        # change the quota's time boundary and must be reviewed separately.
        and period.get("custom_period") is None
        and set(period) <= {"period_type", "custom_period"}
        and set(rule) == {"type", "value", "period"}
        and set(limits) == {"enable", "rules"}
    )


class ScopeAuthorization:
    """One non-production scope, reusable across new plans and source fixes."""

    def __init__(self, path, tf, account, scenario, *, now=None):
        self.path, self.tf = Path(path), tf
        require(
            not self.path.resolve().is_relative_to(Path(__file__).resolve().parents[2]),
            "SCOPE_AUTHORIZATION_PRIVATE_FILE_REQUIRED",
        )
        self.raw = self.read(self.path)
        self.sha = digest(self.raw)
        try:
            p = json.loads(self.raw)
        except ValueError:
            raise Blocked("SCOPE_AUTHORIZATION_FIELDS") from None
        fields = {
            "schema_version",
            "environment",
            "expected_account_id",
            "region",
            "expires_at",
            "budget_cny",
            "max_model_tokens",
            "max_apply_attempts",
            "scopes",
        }
        require(
            isinstance(p, dict)
            and set(p) == fields
            and type(p["schema_version"]) is int
            and p["schema_version"] == 1
            and p["environment"] == "non-production",
            "SCOPE_AUTHORIZATION_FIELDS",
        )
        require(
            isinstance(p["scopes"], dict)
            and scenario in p["scopes"]
            and set(p["scopes"]) <= SCOPE_SCENARIOS,
            "SCOPE_AUTHORIZATION_SCENARIO",
        )
        self.policy, self.scenario = p, scenario
        self.scope = p["scopes"][scenario]
        require(
            valid_scope_keys(self.scope, scenario)
            and self.scope["reference_policy"] == "discovered-read-only"
            and isinstance(self.scope["run_dir"], str)
            and Path(self.scope["run_dir"]).is_absolute(),
            "SCOPE_AUTHORIZATION_FIELDS",
        )
        self.root = Path(self.scope["run_dir"]).resolve()
        self.run = Path(tf.run).resolve()
        allowed_runs = (
            (self.root,)
            if scenario in {"f02", "f03"}
            else (self.root, self.root / "build-dependencies")
        )
        if scenario in {"s01", "s02", "s03", "s05"}:
            allowed_runs += (self.root / "model-dependencies",)
        if scenario in {"s01", "s02"}:
            allowed_runs += (self.root / "image",)
        if scenario == "s04":
            allowed_runs += tuple(
                self.root / name
                for name in (
                    "openviking-foundation",
                    "openviking-secret-access",
                    "openviking-runtime",
                    "openviking-key",
                    "openviking-secret",
                )
            )
        if scenario == "s06":
            allowed_runs += tuple(
                self.root / name
                for name in (
                    "image",
                    "foundation",
                    "bot-runtime",
                    "tool-runtime",
                    "employee-access",
                    "database",
                    "tool-secret",
                    "sales-gateway",
                    "bot-secret",
                    "sales-toolset-continuation",
                    "configuration-keys",
                    "identity-foundation",
                    "gateway-foundation",
                    "enroll-secret",
                    "tool-permissions",
                    "external-users",
                )
            )
        if scenario == "s07":
            allowed_runs += tuple(
                self.root / name
                for name in (
                    "image",
                    "foundation",
                    "database",
                    "configuration",
                    "runtime",
                    "runtime-replacement",
                    "revocation",
                    "object-cleanup",
                    "permissions",
                    "infrastructure",
                    "quiesce",
                    "tool",
                    "identity-validation",
                    "employee-access",
                    "oauth-configuration",
                    "oauth-renewal",
                    "test-access",
                    "test-revocation",
                    "test-deactivation",
                    "employee-access-replacement",
                    "oauth-configuration-replacement",
                    "revocation-recovery",
                    "restore-grant",
                    "restore-grant-recovery",
                    "employee-admission",
                    "employee-configuration",
                    "employee-deactivation",
                    "employee-reactivation",
                )
            )
            allowed_runs += tuple(
                self.root / name for name in ("identity-foundation", "external-users")
            )
        if scenario == "f09":
            allowed_runs += tuple(
                self.root / name
                for name in ("image", "identity", "filespaces", "runtime")
            )
        require(self.run in allowed_runs, "SCOPE_AUTHORIZATION_DIRECTORY")
        require(
            not Path(tf.run).is_symlink()
            and self.root.is_dir()
            and self.root.stat().st_uid == os.getuid()
            and not self.root.stat().st_mode & 0o077,
            "SCOPE_AUTHORIZATION_DIRECTORY",
        )
        require(
            isinstance(account, str)
            and p["expected_account_id"] == account
            and p["region"] == tf.config["region"],
            "SCOPE_AUTHORIZATION_TARGET",
        )
        for name in ("max_model_tokens", "max_apply_attempts"):
            minimum = 0 if scenario == "f09" and name == "max_model_tokens" else 1
            require(
                type(p[name]) is int and p[name] >= minimum,
                "SCOPE_AUTHORIZATION_LIMITS",
            )
        require(valid_expiry(p["expires_at"]), "SCOPE_AUTHORIZATION_LIMITS")
        require(valid_budget(p["budget_cny"]), "SCOPE_AUTHORIZATION_LIMITS")
        budget = getattr(tf, "budget_cny", None)
        require(
            budget is None or budget_within(budget, p["budget_cny"]),
            "SCOPE_AUTHORIZATION_BUDGET_EXCEEDED",
        )
        actions = self.scope["resource_actions"]
        require(
            isinstance(actions, dict)
            and actions
            and all(
                isinstance(address, str)
                and address
                and not address.startswith("data.")
                and "*" not in address
                and isinstance(verbs, list)
                and verbs
                and all(isinstance(verb, str) for verb in verbs)
                and len(verbs) == len(set(verbs))
                and set(verbs) <= {"create", "update", "delete", "replace"}
                for address, verbs in actions.items()
            ),
            "SCOPE_AUTHORIZATION_FIELDS",
        )
        token = tf.config.get("model_token_quota") or {}
        model = tf.config.get("model") or {}
        route = tf.config.get("model_route") or {}
        require(
            isinstance(token, dict)
            and isinstance(model, dict)
            and isinstance(route, dict),
            "SCOPE_AUTHORIZATION_FIELDS",
        )
        quota = token.get(
            "value",
            model.get(
                "token_quota", route.get("token_quota", tf.config.get("quota", 0))
            ),
        )
        require(
            type(quota) is int and 0 <= quota <= p["max_model_tokens"],
            "SCOPE_AUTHORIZATION_QUOTA_EXCEEDED",
        )
        self.quota = quota
        self.check(now)
        # Freeze selected references/inputs, not implementation or Provider hashes.
        # A source fix may generate a new plan; it cannot silently change resources.
        self.ledger = self.root / "scope-attempts"
        require(not self.ledger.is_symlink(), "SCOPE_AUTHORIZATION_RECEIPT")
        self.ledger.mkdir(mode=0o700, exist_ok=True)
        require(
            self.ledger.stat().st_uid == os.getuid()
            and not self.ledger.stat().st_mode & 0o077,
            "SCOPE_AUTHORIZATION_RECEIPT",
        )
        config = (
            tf.scope_input_config() if hasattr(tf, "scope_input_config") else tf.config
        )
        context = self.input_sha = digest(json.dumps(config, sort_keys=True).encode())
        revision = getattr(tf, "scope_input_revision", None)
        require(
            revision is None
            or (
                scenario == "s05"
                and isinstance(revision, str)
                and len(revision) == 64
                and all(c in "0123456789abcdef" for c in revision)
            ),
            "SCOPE_AUTHORIZATION_INPUT_REVISION",
        )
        identity = f"{scenario}:{self.run.relative_to(self.root)}"
        if revision is not None:
            identity += ":reconciliation:" + revision
        key = digest(identity.encode())
        marker = self.root / f"scope-input-{key}.json"
        expected = {"schema_version": 1, "input_sha256": context}
        if marker.exists():
            require(
                self.record(marker) == expected, "SCOPE_AUTHORIZATION_INPUT_CHANGED"
            )
        else:
            self.write(marker, expected)

    @staticmethod
    def record(path):
        try:
            value = json.loads(ScopeAuthorization.read(path))
        except ValueError:
            raise Blocked("SCOPE_AUTHORIZATION_RECEIPT") from None
        require(isinstance(value, dict), "SCOPE_AUTHORIZATION_RECEIPT")
        return value

    @staticmethod
    def read(path):
        require(not path.is_symlink(), "SCOPE_AUTHORIZATION_FILE")
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                require(
                    stat.S_ISREG(info.st_mode)
                    and info.st_uid == os.getuid()
                    and not info.st_mode & 0o077
                    and info.st_size <= 1024 * 1024,
                    "SCOPE_AUTHORIZATION_FILE",
                )
                return stream.read(1024 * 1024 + 1)
        except OSError:
            raise Blocked("SCOPE_AUTHORIZATION_FILE") from None

    @staticmethod
    def write(path, obj):
        try:
            fd = os.open(
                path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600
            )
            with os.fdopen(fd, "w") as stream:
                json.dump(obj, stream)
                stream.flush()
                os.fsync(stream.fileno())
        except FileExistsError:
            raise Blocked("PLAN_ALREADY_ATTEMPTED") from None

    def check(self, now=None):
        require(self.read(self.path) == self.raw, "SCOPE_AUTHORIZATION_CHANGED")
        require(
            self.policy["expires_at"] == "unlimited"
            or (time.time() if now is None else now) < self.policy["expires_at"],
            "SCOPE_AUTHORIZATION_EXPIRED",
        )
        if hasattr(self, "input_sha"):
            config = (
                self.tf.scope_input_config()
                if hasattr(self.tf, "scope_input_config")
                else self.tf.config
            )
            require(
                digest(json.dumps(config, sort_keys=True).encode()) == self.input_sha,
                "SCOPE_AUTHORIZATION_INPUT_CHANGED",
            )

    def remaining_attempts(self, *, now=None):
        self.check(now)
        require(
            not self.ledger.is_symlink()
            and self.ledger.stat().st_uid == os.getuid()
            and not self.ledger.stat().st_mode & 0o077,
            "SCOPE_AUTHORIZATION_RECEIPT",
        )
        receipts = [self.record(path) for path in scope_attempt_paths(self.ledger)]
        require(
            all(
                p.get("status")
                in {
                    "executing",
                    "started",
                    "interrupted_requires_reconciliation",
                    "applied",
                    "failed_requires_new_plan",
                }
                and isinstance(p.get("changes"), list)
                and p.get("scenario") in self.policy["scopes"]
                and all(
                    isinstance(c, dict)
                    and isinstance(c.get("address"), str)
                    and isinstance(c.get("actions"), list)
                    for c in p["changes"]
                )
                for p in receipts
            ),
            "SCOPE_AUTHORIZATION_RECEIPT",
        )
        require(
            not any(
                p["status"]
                in ("executing", "started", "interrupted_requires_reconciliation")
                for p in receipts
            ),
            "PREVIOUS_APPLY_REQUIRES_RECONCILIATION",
        )
        scoped = [p for p in receipts if p["scenario"] == self.scenario]
        require(
            len(scoped) < self.policy["max_apply_attempts"],
            "SCOPE_AUTHORIZATION_ATTEMPTS_EXHAUSTED",
        )
        return scoped

    def consume(self, plan, sha, phase, *, now=None):
        require(
            isinstance(sha, str)
            and len(sha) == 64
            and all(c in "0123456789abcdef" for c in sha),
            "PLAN_SHA256_INVALID",
        )
        require(
            plan.get("applyable") is True
            and not plan.get("errored")
            and not plan.get("deferred_changes"),
            "PLAN_NOT_APPLYABLE",
        )
        scoped = self.remaining_attempts(now=now)
        require(
            not any(p.get("plan_sha256") == sha for p in scoped),
            "PLAN_ALREADY_ATTEMPTED",
        )
        ownership = scoped
        if self.scenario == "f02":
            from engine.verify.fundamentals import fingerprint
            from engine.provision.model_handoff import (
                active_creation,
                require_released,
                runtime_attempts,
            )

            attempts = runtime_attempts(self.run, scoped)
            config = (
                self.tf.scope_input_config()
                if hasattr(self.tf, "scope_input_config")
                else self.tf.config
            )
            if any(
                row["change"]["actions"] == ["create"]
                for row in plan.get("resource_changes", [])
            ):
                require_released(self.run, attempts, fingerprint(config))
            active = active_creation(self.run, attempts, fingerprint(config))
            # Keep the complete ledger for attempt limits and replay protection.
            ownership = [row for row in scoped if row.get("plan_sha256") == active]
        active_creates = {}
        for receipt in ownership:
            for change in receipt["changes"]:
                if change["actions"] == ["create"]:
                    active_creates[change["address"]] = receipt
                elif change["actions"] == ["delete"] and receipt["status"] == "applied":
                    active_creates.pop(change["address"], None)
        created = set()
        for receipt in ownership:
            if (
                self.scenario == "s04"
                and receipt["status"] == "failed_requires_new_plan"
                and callable(getattr(self.tf, "reconciled_ownership", None))
            ):
                bucket = "volcenginecc_tos_bucket.corpus[0]"
                reconciled = set(self.tf.reconciled_ownership(receipt))
                require(
                    reconciled
                    <= (
                        {bucket}
                        if {"address": bucket, "actions": ["create"]}
                        in receipt["changes"]
                        else set()
                    ),
                    "SCOPE_AUTHORIZATION_NOT_OWNED",
                )
                created.update(reconciled)
            if (
                self.scenario
                in {"s01", "s02", "s05", "s06", "s07", "f02", "f03", "f09", "f15"}
                and receipt["status"] == "failed_requires_new_plan"
                and (
                    self.scenario not in {"f02", "f03"}
                    or any(
                        change["actions"] == ["create"]
                        and active_creates.get(change["address"]) is receipt
                        for change in receipt["changes"]
                    )
                )
                and callable(getattr(self.tf, "reconciled_ownership", None))
            ):
                reconciled = set(self.tf.reconciled_ownership(receipt))
                if self.scenario in {"f09", "s05"}:
                    # Reconciliation may only claim addresses the failed plan
                    # actually intended to create; an out-of-plan address can
                    # never establish ownership, even from a malicious proof.
                    attempted = {
                        c["address"]
                        for c in receipt["changes"]
                        if c["actions"] == ["create"]
                    }
                    require(reconciled <= attempted, "SCOPE_AUTHORIZATION_NOT_OWNED")
                created.update(reconciled)
            if receipt["status"] == "applied":
                for change in receipt["changes"]:
                    if change["actions"] == ["create"]:
                        created.add(change["address"])
                    elif change["actions"] == ["delete"]:
                        created.discard(change["address"])
                    elif (
                        change["actions"] == ["no-op"]
                        and change.get("previous_address") in created
                    ):
                        created.remove(change["previous_address"])
                        created.add(change["address"])
        changes = []
        for row in plan.get("resource_changes", []):
            actions = row["change"]["actions"]
            if (
                self.scenario == "s06"
                and actions == ["no-op"]
                and row.get("previous_address")
            ):
                previous, address = row["previous_address"], row["address"]
                require(
                    row.get("mode") == "managed"
                    and previous
                    in {
                        "volcenginecc_iam_role.backend",
                        "module.foundation.volcenginecc_iam_role.backend",
                        "volcenginecc_iam_role.tool",
                    }
                    and address == previous + "[0]"
                    and previous in created
                    and (
                        "create" in self.scope["resource_actions"].get(address, [])
                        or "create" in self.scope["resource_actions"].get(previous, [])
                    ),
                    "SCOPE_AUTHORIZATION_ROLE_MOVE_NOT_OWNED",
                )
                changes.append(
                    {
                        "address": address,
                        "previous_address": previous,
                        "actions": actions,
                    }
                )
                continue
            if (
                actions == ["no-op"]
                or actions == ["read"]
                and row.get("mode") == "data"
            ):
                continue
            address = row["address"]
            verbs = self.scope["resource_actions"].get(address, [])
            required = (
                "replace"
                if actions in (["delete", "create"], ["create", "delete"])
                else (actions[0] if len(actions) == 1 else None)
            )
            # A local image build trigger has no independent cloud lifecycle.
            # Recreating it needs both explicitly granted verbs and confirmed
            # ownership; this does not grant replacement of a cloud resource.
            local_rebuild = (
                self.scenario == "f09"
                and address == "terraform_data.publish_image"
                and required == "replace"
                and {"create", "delete"} <= set(verbs)
            )
            require(
                row.get("mode") == "managed" and (required in verbs or local_rebuild),
                "SCOPE_AUTHORIZATION_PLAN_OUTSIDE_SCOPE",
            )
            require(
                required == "create" or address in created,
                "SCOPE_AUTHORIZATION_NOT_OWNED",
            )
            if (
                row.get("type") == "volcenginecc_agentkit_model_gateway_consumer_config"
                or address.startswith(
                    "volcenginecc_agentkit_model_gateway_consumer_config."
                )
            ) and required != "delete":
                try:
                    limits = row["change"]["after"]["rate_limit_config"]
                    require(
                        planned_token_limits(limits, self.policy["max_model_tokens"]),
                        "SCOPE_AUTHORIZATION_QUOTA_EXCEEDED",
                    )
                except (ValueError, TypeError, KeyError):
                    raise Blocked("SCOPE_AUTHORIZATION_PLANNED_QUOTA_UNKNOWN") from None
            changes.append({"address": address, "actions": actions})
        require(changes, "PLAN_NOT_APPLYABLE")
        # Concurrent plans competing for the same next attempt must share one
        # O_EXCL receipt path; distinct plan hashes cannot bypass the limit.
        receipt = self.ledger / f"{self.scenario}-attempt-{len(scoped) + 1:08d}.json"
        self.write(
            receipt,
            {
                "schema_version": 1,
                "status": "executing",
                "scenario": self.scenario,
                "phase": phase,
                "authorization_sha256": self.sha,
                "plan_sha256": sha,
                "provider_sha256": self.tf.checksum,
                "changes": changes,
                "observed_at": int(time.time() if now is None else now),
                "budget_cny": self.policy["budget_cny"],
                "actual_cost_cny": "UNKNOWN",
            },
        )
        return receipt


def scope_authorization(tf, account, scenario=None):
    """Load an explicitly supplied scope; never infer approval from repository files."""
    env = getattr(tf, "env", os.environ)
    path = env.get(SCOPE_ENV)
    if not path:
        return None
    scenario = scenario or env.get(SCENARIO_ENV)
    require(scenario is not None, "SCOPE_AUTHORIZATION_SCENARIO")
    return ScopeAuthorization(path, tf, account, scenario)


class StandingAuthorization:
    def __init__(self, path, tf, account, scenario):
        self.path, self.tf = Path(path).resolve(), tf
        require(
            self.path.is_file() and self.path.stat().st_mode & 0o077 == 0,
            "AUTHORIZATION_FILE_PERMISSIONS",
        )
        raw = self.path.read_bytes()
        self.sha = digest(raw)
        try:
            self.policy = json.loads(raw)
        except ValueError:
            raise Blocked("AUTHORIZATION_FIELDS") from None
        self.account, self.scenario = account, scenario

    def consume(self, plan, sha, phase, *, now=None):
        """Validate anew immediately before Apply, then durably consume an attempt."""
        require(self.path.stat().st_mode & 0o077 == 0, "AUTHORIZATION_FILE_PERMISSIONS")
        require(digest(self.path.read_bytes()) == self.sha, "AUTHORIZATION_CHANGED")
        p, tf = self.policy, self.tf
        fields = {
            "schema_version",
            "environment",
            "expected_account_id",
            "region",
            "scenario",
            "delivery_run",
            "run_dir",
            "terraform_sha256",
            "expires_at",
            "max_apply_attempts",
            "max_resources",
            "max_model_tokens",
            "allow_destroy",
            "resource_addresses",
        }
        require(
            isinstance(p, dict)
            and set(p) == fields
            and type(p["schema_version"]) is int
            and p["schema_version"] == 1,
            "AUTHORIZATION_FIELDS",
        )
        require(
            p["environment"] == "development-test",
            "DEVELOPMENT_TEST_AUTHORIZATION_REQUIRED",
        )
        require(
            p["expected_account_id"] == self.account
            and p["scenario"] == self.scenario
            and p["region"] == tf.config["region"]
            and p["delivery_run"] == tf.config["delivery_run"]
            and p["run_dir"] == str(tf.run.resolve())
            and p["terraform_sha256"]
            == digest(json.dumps(tf.config, sort_keys=True).encode()),
            "AUTHORIZATION_SCOPE_MISMATCH",
        )
        for field in (
            "expires_at",
            "max_apply_attempts",
            "max_resources",
            "max_model_tokens",
        ):
            require(
                type(p[field]) is int and p[field] > 0, "AUTHORIZATION_LIMIT_INVALID"
            )
        require(
            (time.time() if now is None else now) < p["expires_at"],
            "AUTHORIZATION_EXPIRED",
        )
        addresses = p["resource_addresses"]
        require(
            isinstance(addresses, list)
            and addresses
            and all(
                isinstance(a, str) and a and not a.startswith("data.")
                for a in addresses
            )
            and len(addresses) == len(set(addresses))
            and type(p["allow_destroy"]) is bool,
            "AUTHORIZATION_FIELDS",
        )
        quota = tf.config["model_token_quota"]["value"]
        require(
            type(quota) is int
            and 0 < quota <= p["max_model_tokens"]
            and len(addresses) <= p["max_resources"],
            "AUTHORIZATION_BUDGET_EXCEEDED",
        )
        require(
            plan.get("applyable") is True
            and not plan.get("errored")
            and not plan.get("deferred_changes"),
            "PLAN_NOT_APPLYABLE",
        )
        changes = []
        for row in plan.get("resource_changes", []):
            actions = row["change"]["actions"]
            if actions == ["no-op"] or (
                actions == ["read"] and row.get("mode") == "data"
            ):
                continue
            require(
                row.get("mode") == "managed"
                and row["address"] in addresses
                and (
                    actions == ["create"]
                    and phase != "destroy"
                    or actions == ["delete"]
                    and phase == "destroy"
                    and p["allow_destroy"]
                ),
                "AUTHORIZATION_PLAN_OUTSIDE_SCOPE",
            )
            if actions == ["create"] and row["address"].startswith(
                "volcenginecc_agentkit_model_gateway_consumer_config."
            ):
                try:
                    limits = row["change"]["after"]["rate_limit_config"]
                except (ValueError, KeyError, TypeError):
                    raise Blocked("AUTHORIZATION_PLANNED_QUOTA_UNKNOWN") from None
                require(
                    planned_token_limits(limits, p["max_model_tokens"], quota),
                    "AUTHORIZATION_PLANNED_QUOTA_MISMATCH",
                )
            changes.append(row["address"])
        require(changes, "PLAN_NOT_APPLYABLE")
        require(
            isinstance(sha, str)
            and len(sha) == 64
            and all(c in "0123456789abcdef" for c in sha),
            "PLAN_SHA256_INVALID",
        )
        # Exclusive creation prevents the same saved plan being replayed, even on process death.
        receipt = tf.run / ("apply-attempt-" + sha + ".json")
        require(not receipt.exists(), "PLAN_ALREADY_ATTEMPTED")
        attempts = list(tf.run.glob("apply-attempt-*.json"))
        require(
            len(attempts) < p["max_apply_attempts"], "AUTHORIZATION_ATTEMPTS_EXHAUSTED"
        )
        # The executors serialize writes with Terraform's existing lock, not a second State lock.
        require(
            not any(
                json.loads(a.read_text()).get("status") == "executing" for a in attempts
            ),
            "PREVIOUS_APPLY_REQUIRES_RECONCILIATION",
        )
        try:
            with receipt.open("x") as out:
                json.dump(
                    {
                        "schema_version": 1,
                        "status": "executing",
                        "authorization_sha256": self.sha,
                        "plan_sha256": sha,
                        "provider_sha256": tf.checksum,
                        "terraform_sha256": p["terraform_sha256"],
                        "observed_at": int(time.time() if now is None else now),
                        "phase": phase,
                        "changes": changes,
                        "attempt": len(attempts) + 1,
                    },
                    out,
                )
                out.flush()
                os.fsync(out.fileno())
        except FileExistsError:
            raise Blocked("PLAN_ALREADY_ATTEMPTED") from None
        return receipt


def finish_attempt(path, status):
    value = json.loads(path.read_text())
    value.update(status=status, finished_at=int(time.time()))
    path.write_text(json.dumps(value, indent=2) + "\n")
