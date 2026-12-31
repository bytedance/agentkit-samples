#!/usr/bin/env python3
"""S02 candidate delivery. Every Apply uses an individually or automatically approved saved plan."""

import argparse
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import time
from uuid import uuid4

CASE = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    os.environ["AGENT_INFRA_SCENARIO"] = "s02"
sys.path.insert(1, str(CASE.parents[1]))  # repository root: shared `engine` package
# Direct execution must set the scenario and repo path before loading these modules.
from engine.errors import Blocked, CREDENTIALS, digest, emit, require  # noqa: E402
from engine.source_files import engine_sources  # noqa: E402
from engine.provision.profile import read_config as read_config  # noqa: E402
from engine.verify import report as delivery_report  # noqa: E402
from engine.provision.terraform import (  # noqa: E402
    Terraform as BaseTerraform,
    check_identity_state,
    inspect_plan,
    scan,
)
from engine.provision.cloud import (  # noqa: E402
    Cloud as BaseCloud,
    request_id,
    trusted_url,
    verify_model_envs,
)
from migration import (  # noqa: E402
    dependency_inventory,
    emit_receipt,
    endpoint_url,
    inspect_destroy_plan,
    invoke,
    replay,
    source_digest,
)
from engine.verify import credential_scan  # noqa: E402
from engine.bootstrap import readiness  # noqa: E402
from engine.verify.framework_support import (  # noqa: E402
    evaluate_candidate,
    evaluate_inventory,
    evaluate_preflight,
    oci_digest,
)
from engine.provision.authorization import StandingAuthorization, finish_attempt  # noqa: E402
from engine.provision.discovery import (  # noqa: E402
    DiscoveryCloud,
    check_provider_schema,
    page_items,
    private_directory,
)
from discovery import (  # noqa: E402
    discover_config,
    prepare_dependencies,
    read_s02_config,
    validate_image,
)
from migration import verify_demo  # noqa: E402
from s02_cleanup import (  # noqa: E402
    MODEL,
    dependency_stages,
    destroy_attempts,
    model_provider_delete_attempted,
    owned_model_route,
)

CONSUMER = {
    f"volcenginecc_agentkit_{kind}.s02[0]"
    for kind in (
        "gateway_consumer",
        "gateway_consumer_api_key",
        "model_gateway_consumer_config",
    )
}
CR = {
    f"volcenginecc_cr_{kind}.s02[0]"
    for kind in ("registry", "name_space", "repository")
}
IMAGE, RUNTIME = "terraform_data.publish_image[0]", "volcenginecc_agentkit_runtime.s02"
ROLE = "volcenginecc_iam_role.s02[0]"
ROLE_POLICY = "volcenginecc_iam_policy.runtime_supplement[0]"
MODEL_KEY_POLICY = "volcenginecc_iam_policy.runtime_model_key[0]"
OWNED = CONSUMER | CR | {IMAGE, RUNTIME, ROLE, ROLE_POLICY, MODEL_KEY_POLICY}
PHASES = {
    "bootstrap": CONSUMER | CR | {ROLE, ROLE_POLICY, MODEL_KEY_POLICY},
    "image": {IMAGE},
    "runtime": {RUNTIME},
    "drift": set(),
    "destroy": OWNED,
}


def owned_resources(config):
    image = config.get("runtime_image_build") or {}
    return (
        OWNED
        - CR
        - ({IMAGE} if not image else set())
        - (CONSUMER if config.get("consumer_reference") else set())
        - ({ROLE, MODEL_KEY_POLICY} if not config.get("runtime_role_create") else set())
        - ({ROLE_POLICY} if not config.get("runtime_role_policy_document") else set())
    ) | {
        f"volcenginecc_cr_{resource}.s02[0]"
        for resource, flag in (
            ("registry", "registry"),
            ("name_space", "namespace"),
            ("repository", "repository"),
        )
        if image.get("existing_" + flag) is False
    }


def confirmed_absent(resource, status, code):
    """Match only resource-specific 404 codes observed in the validation account."""
    codes = {
        "Runtime": "InvalidAgentKitRuntime.NotFound",
        "Consumer": "ResourceNotFound.GatewayConsumer",
        "Consumer API Key": "ResourceNotFound.GatewayConsumerApiKey",
        "model authorization": "ResourceNotFound.Consumer",
    }
    return status == 404 and resource in codes and code == codes[resource]


def implementation_digest():
    from engine.bootstrap.provider_package import MANIFEST_PATH

    repo = CASE.parents[1]
    paths = [
        *sorted((CASE / "terraform").glob("*")),
        CASE / "terraform/image/main.tf",
        *sorted((CASE / "delivery").glob("*.py")),
        CASE / "runtime/build-inputs.json",
        CASE / "fixtures/requests.yaml",
        CASE / "deploy.py",
        CASE / "delivery/requirements.txt",
    ]
    # Shared setup, Terraform, cloud and image code moved from S01 into the repository `engine` package.
    dependencies = engine_sources(repo) + [repo / "engine/requirements.txt"]
    dependencies += [
        repo / "modules/cloud-pipeline.yaml",
        repo / "modules/cloud-pipeline-parameters.json",
    ]
    dependencies += list((repo / "modules/build-dependencies").rglob("*"))
    dependencies += list((repo / "modules/model-dependencies").rglob("*"))
    dependencies.append(MANIFEST_PATH)
    return digest(
        (
            source_digest()
            + "\n"
            + "\n".join(
                f"{p.relative_to(CASE.parents[1])}:{digest(p.read_bytes())}"
                for p in paths + dependencies
                if p.is_file()
            )
        ).encode()
    )


def save(path, value, secrets):
    require(not path.is_symlink(), "RECEIPT_SYMLINK")
    raw = json.dumps(value, indent=2, ensure_ascii=False).encode()
    require(not any(s and s.encode() in raw for s in secrets), "SECRET_IN_RECEIPT")
    path.write_bytes(raw + b"\n")


TIMING = "deploy-timing.json"  # legacy single-Runtime receipt (E13)


class StageTimer:
    """Stage durations of one invocation, as in S01 customer.py; local setup comes from ../deploy.py."""

    def __init__(self, scope):
        self.scope, self.fresh, self.stages = scope, False, []
        self.last = time.monotonic_ns()
        setup = os.environ.get("AGENT_INFRA_S02_SETUP_MS", "")
        if re.fullmatch(r"[0-9]{1,12}", setup):
            self.stages.append({"name": "local-setup", "duration_ms": int(setup)})

    def finish(self, name):
        now = time.monotonic_ns()
        self.stages.append(
            {"name": name, "duration_ms": (now - self.last) // 1_000_000}
        )
        self.last = now


def untouched_run(directory, addresses):
    """No earlier deploy applied anything here: the State holds no managed resource and every phase
    review is only a plan saved for review (scope draft, prepare-dependencies). Same rule as S01."""

    def status(path):
        try:
            return json.loads(path.read_text()).get("status")
        except (OSError, ValueError, AttributeError):
            return None

    reviews = [
        directory / f"{phase}-review.json"
        for phase in ("bootstrap", "image", "runtime")
    ]
    return (
        all(address.startswith("data.") for address in addresses)
        and not (directory / TIMING).exists()
        and not any(directory.glob("deploy-timing-*.json"))
        and all(
            status(path) == "awaiting_specific_plan_approval"
            for path in (directory / "plans").glob("*/*-review-*.json")
            if not path.name.startswith(("destroy-", "drift-"))
        )
        and all(
            status(path) == "awaiting_specific_plan_approval"
            for path in reviews
            if path.exists()
        )
    )


def cleaned_run(directory, addresses, authorization):
    """Allow a new clock after a completed, independently verified cleanup."""
    from engine.provision.authorization import scope_attempt_paths

    if any(not address.startswith("data.") for address in addresses):
        return False
    try:
        receipt = _private_json(directory / "destroy-receipt.json")
        (stage,) = [
            row
            for row in receipt["stages"]
            if row["name"] == "s02" and row["status"] == "applied"
        ]
        readback = receipt["readback"]
        deleted = set(stage["delete"])
        if not (
            receipt["scenario"] == "s02"
            and receipt["status"] == "destroyed"
            and receipt["runtime_id"]
            and RUNTIME in deleted
            and set(receipt["deleted"]) == deleted
            and readback["status"] == "passed"
            and deleted <= set(readback["absent"])
        ):
            return False
        for phase in ("bootstrap", "image", "runtime"):
            path = directory / f"{phase}-review.json"
            if not path.exists():
                continue
            review = _private_json(path)
            if review["status"] == "applied":
                if not (
                    set(review["changes"]) <= deleted
                    and review["applied_at"] <= receipt["observed_at"]
                ):
                    return False
            elif review["status"] not in {
                "awaiting_specific_plan_approval",
                "no_changes",
            }:
                return False
        ledger = getattr(authorization, "ledger", None)
        if ledger is not None and isinstance(ledger, Path):
            attempts = [
                _private_json(p)
                for p in scope_attempt_paths(ledger)
                if p.name.startswith("s02-attempt-")
            ]
            if attempts and not (
                attempts[-1]["phase"] == "destroy"
                and attempts[-1]["status"] == "applied"
                and attempts[-1]["plan_sha256"] == stage["plan_sha256"]
            ):
                return False
        return True
    except (Blocked, OSError, ValueError, TypeError, KeyError):
        return False


def timing_path(directory, runtime_id, delivery_run):
    identity = digest(json.dumps([delivery_run, runtime_id]).encode())
    return directory / f"deploy-timing-{identity}.json"


def deployment_binding(tf, values, runtime):
    return {
        "revision": delivery_report.collect_revision(),
        "provider_sha256": tf.checksum,
        "image_digest": values["runtime_image_digest"],
        "runtime_version": runtime.get("CurrentVersionNumber"),
    }


def save_first_timing(tf, receipt):
    """Write the first timing for this run and Runtime once, for either S02 artifact path."""
    from engine.verify.security_probe import _write_new

    record = {
        key: receipt[key]
        for key in (
            "schema_version",
            "delivery_run",
            "runtime_id",
            "runtime_version",
            "revision",
            "provider_sha256",
            "image_digest",
            "timing_scope",
            "stage_durations",
            "observed_at",
        )
    }
    path = timing_path(tf.run, record["runtime_id"], record["delivery_run"])
    require(not path.is_symlink(), "TIMING_RECEIPT_SYMLINK")
    delivery_report.assert_no_secrets(record, tf.secrets)
    try:
        _write_new(path, record)
    except FileExistsError:
        require(_private_json(path) == record, "S02_FIRST_DEPLOYMENT_CONFLICT")


def first_deploy_timing(directory, runtime_id, delivery_run, *, binding=None):
    """Timing of the deploy that created ``runtime_id``; another Runtime's timing is never carried."""
    path = timing_path(directory, runtime_id, delivery_run)
    if not path.exists() and not path.is_symlink():
        path = directory / TIMING
    try:
        record = (
            None
            if path.is_symlink() or not path.is_file()
            else json.loads(path.read_text())
        )
    except (OSError, ValueError):
        return {"timing_code": "S02_FIRST_DEPLOY_TIMING_INVALID"}
    if record is None:
        return {"timing_code": "S02_FIRST_DEPLOY_TIMING_MISSING"}
    if not (
        isinstance(record, dict)
        and record.get("schema_version") == 1
        and record.get("timing_scope") == "fresh-deploy"
        and isinstance(record.get("stage_durations"), list)
    ):
        return {"timing_code": "S02_FIRST_DEPLOY_TIMING_INVALID"}
    if (
        not runtime_id
        or record.get("runtime_id") != runtime_id
        or record.get("delivery_run") != delivery_run
    ):
        return {"timing_code": "S02_FIRST_DEPLOY_TIMING_OTHER_RUNTIME"}
    if binding is not None and any(
        not value or record.get(key) != value for key, value in binding.items()
    ):
        return {"timing_code": "S02_FIRST_DEPLOY_BINDING_MISMATCH"}
    return {
        "timing_scope": "fresh-deploy",
        "stage_durations": record["stage_durations"],
    }


class Terraform(BaseTerraform):
    def scope_input_config(self):
        return getattr(self, "profile", self.config)

    def __init__(self, *args, **kwargs):
        kwargs["root"] = CASE / "terraform"
        super().__init__(*args, **kwargs)
        self.env.pop("TF_PLUGIN_CACHE_DIR", None)
        receipts = self.run / "image-receipts"
        require(not receipts.is_symlink(), "IMAGE_RECEIPT_DIRECTORY_SYMLINK")
        receipts.mkdir(exist_ok=True, mode=0o700)
        require(
            receipts.stat().st_uid == os.getuid()
            and receipts.stat().st_mode & 0o077 == 0,
            "IMAGE_RECEIPT_DIRECTORY_PERMISSIONS",
        )
        variables = dict(self.config, image_receipt_directory=str(receipts))
        if not self.config.get("runtime_image_build"):
            variables["runtime_deployment"] = dict(
                self.config["runtime_deployment"], verify_image_locally=False
            )
        self.variables.write_text(json.dumps(variables))
        self.env["S02_AGENTKIT_TOOLS"] = str(self.run / "tools")

    def init(self):
        super().init()
        schema = self.call(["providers", "schema", "-json"]).stdout
        check_provider_schema(
            json.loads(schema),
            role_create=self.config.get("runtime_role_create", False),
            role_policy_create=bool(self.config.get("runtime_role_policy_document")),
            credential_via_role=True,
        )
        self.provider_schema = schema

    def archive_plan(self, phase):
        """Keep each plan and every receipt revision before replacing them."""
        plan, review = (
            self.run / (phase + ".tfplan"),
            self.run / (phase + "-review.json"),
        )
        require(not plan.is_symlink() and not review.is_symlink(), "PLAN_FILE_SYMLINK")
        if not plan.exists():
            require(not review.exists(), "SAVED_PLAN_MISSING")
            return
        root = self.run / "plans"
        require(not root.is_symlink(), "PLAN_ARCHIVE_SYMLINK")
        root.mkdir(exist_ok=True, mode=0o700)
        directory = root / digest(plan.read_bytes())
        require(not directory.is_symlink(), "PLAN_ARCHIVE_SYMLINK")
        directory.mkdir(exist_ok=True, mode=0o700)
        paths = [(plan, directory / (phase + ".tfplan"))]
        if review.exists():
            paths.append(
                (
                    review,
                    directory
                    / (phase + "-review-" + digest(review.read_bytes()) + ".json"),
                )
            )
        # The official-Provider fresh-run check rejects saved plans in any directory without
        # a matching provenance marker, so archived copies must carry the run directory's marker.
        marker = self.run / "official-provider.json"
        if marker.is_file() and not marker.is_symlink():
            paths.append((marker, directory / marker.name))
        for source, target in paths:
            require(not target.is_symlink(), "PLAN_ARCHIVE_SYMLINK")
            if target.exists():
                require(
                    target.read_bytes() == source.read_bytes(), "PLAN_ARCHIVE_CHANGED"
                )
            else:
                with target.open("xb") as output:
                    output.write(source.read_bytes())
                target.chmod(0o600)

    def call(self, args, **kwargs):
        start = time.monotonic()
        timed = args[0] in {"apply", "plan"}
        durations = self.run / "durations.jsonl"
        if timed:
            require(
                not durations.is_symlink()
                and (not durations.exists() or durations.is_file()),
                "E10_UNSAFE_ARTIFACT",
            )
        try:
            out = subprocess.run(
                self.command + args,
                env=kwargs.get("env") or self.env,
                input=kwargs.get("stdin"),
                capture_output=True,
            )
            if args[0] not in {"show", "output", "state"} and args[:2] != [
                "providers",
                "schema",
            ]:
                # Retain full command output privately; redact known credentials before writing.
                raw = out.stdout + out.stderr
                for secret in self.secrets:
                    if secret:
                        raw = raw.replace(secret.encode(), b"[REDACTED]")
                require(
                    not (self.run / "terraform.log").is_symlink(), "E10_UNSAFE_ARTIFACT"
                )
                with (self.run / "terraform.log").open("ab") as log:
                    log.write(raw)
            require(
                out.returncode in kwargs.get("exits", (0,)),
                "TERRAFORM_" + args[0].upper() + "_FAILED",
            )
            return out
        finally:
            if timed:
                try:
                    descriptor = os.open(
                        durations,
                        os.O_WRONLY
                        | os.O_APPEND
                        | os.O_CREAT
                        | os.O_NOFOLLOW
                        | os.O_NONBLOCK,
                        0o600,
                    )
                    with os.fdopen(descriptor, "a") as record:
                        if not stat.S_ISREG(os.fstat(record.fileno()).st_mode):
                            raise OSError("invalid timing destination")
                        record.write(
                            json.dumps(
                                {
                                    "command": args[0],
                                    "observed_at": int(time.time()),
                                    "seconds": round(time.monotonic() - start, 3),
                                }
                            )
                            + "\n"
                        )
                except OSError:
                    # Timing diagnostics cannot change the outcome of an already attempted operation.
                    print(
                        "S02_TERRAFORM_TIMING_UNAVAILABLE", file=sys.stderr, flush=True
                    )

    def plan(self, phase, cloud):
        review_path = self.run / (phase + "-review.json")
        require(not review_path.is_symlink(), "PLAN_FILE_SYMLINK")
        if review_path.exists():
            require(
                json.loads(review_path.read_text()).get("status")
                not in {"executing", "interrupted_requires_reconciliation"},
                "APPLY_OUTCOME_UNKNOWN",
            )
        self.archive_plan(phase)
        cloud.account()
        if (
            self.config.get("runtime_deployment", {}).get("image")
            and phase != "destroy"
        ):
            cloud.image(
                self.config["runtime_deployment"]["image"],
                self.config["runtime_deployment"]["image"].rsplit(":", 1)[0]
                + "@"
                + self.config["runtime_deployment"]["expected_image_digest"],
            )
        require(
            phase != "image" or self.config.get("runtime_image_build"),
            "S02_CUSTOMER_IMAGE_HAS_NO_BUILD_PHASE",
        )
        plan = self.run / (phase + ".tfplan")
        args = [
            "plan",
            "-input=false",
            "-no-color",
            "-detailed-exitcode",
            "-lock-timeout=30s",
            f"-state={self.state}",
            f"-var-file={self.variables}",
            f"-out={plan}",
        ]
        if phase == "destroy":
            require(self.state.exists(), "DESTROY_REQUIRES_EXISTING_DELIVERY")
            args.append("-destroy")
        elif phase not in {"runtime", "drift"}:
            args.extend(f"-target={address}" for address in sorted(PHASES[phase]))
            if phase == "image":
                args.append("-target=data.external.published_image")
        out = self.call(args, exits=(0, 2))
        scan(plan, self.secrets)
        parsed = json.loads(self.call(["show", "-json", str(plan)]).stdout)
        allowed = PHASES[phase] & owned_resources(self.config)
        changes = (
            inspect_destroy_plan(parsed, allowed)
            if phase == "destroy"
            else inspect_plan(
                parsed,
                allowed,
                no_changes=phase == "drift",
                targeted=phase not in {"runtime", "drift"},
            )
        )
        require(phase != "drift" or out.returncode == 0, "POST_APPLY_DRIFT")
        receipt = {
            "schema_version": 1,
            "status": "awaiting_specific_plan_approval" if changes else "no_changes",
            "phase": phase,
            "account_suffix": cloud.expected[-4:],
            "region": self.config["region"],
            "plan_sha256": digest(plan.read_bytes()),
            "provider_sha256": self.checksum,
            "implementation_sha256": implementation_digest(),
            "input_sha256": (self.run / "input.sha256").read_text(),
            "changes": changes,
            "create": 0 if phase == "destroy" else len(changes),
            "update": 0,
            "delete": len(changes) if phase == "destroy" else 0,
            "applyable": parsed.get("applyable") is True,
            "selected_references": {
                "model_route": self.config["model_route"],
                "runtime_role": self.config["runtime_deployment"]["role_name"],
                "image_build": self.config.get("runtime_image_build"),
                "customer_image": self.config["runtime_deployment"].get("image"),
                "consumer_reference": self.config.get("consumer_reference"),
            },
            "references_retained": [
                "original service",
                "S01 environment",
                "model gateway/provider",
                *(
                    ["TOS build bucket", "Code Pipeline workspace/pipeline"]
                    if self.config.get("runtime_image_build")
                    else ["customer CR image"]
                ),
            ]
            + ["Runtime IAM role"] * (not self.config.get("runtime_role_create", False))
            + [
                "CR " + kind
                for kind in ("registry", "namespace", "repository")
                if (self.config.get("runtime_image_build") or {}).get(
                    "existing_" + kind
                )
            ],
            "observed_at": int(time.time()),
        }
        if phase == "drift":
            receipt["scope"] = (
                "full"
                if parsed.get("complete") is True
                and not any(
                    self.env.get(key) for key in ("TF_CLI_ARGS", "TF_CLI_ARGS_plan")
                )
                else "unknown"
            )
        save(self.run / (phase + "-review.json"), receipt, self.secrets)
        self.archive_plan(phase)
        if phase == "destroy":
            values = self.outputs()
            save(
                self.run / "cleanup-targets.json",
                {
                    "runtime_id": values.get("runtime_id"),
                    "consumer_reference": values.get("consumer_reference"),
                    "owned": changes,
                    "source_sha256": source_digest(),
                },
                self.secrets,
            )
        emit_receipt("plan_review", receipt)
        return receipt

    def apply_saved(self, phase, sha, cloud):
        require(phase != "drift", "DRIFT_IS_READ_ONLY")
        plan = self.run / (phase + ".tfplan")
        review = json.loads((self.run / (phase + "-review.json")).read_text())
        require(
            review["phase"] == phase
            and review["applyable"]
            and review["changes"]
            and review["status"] == "awaiting_specific_plan_approval",
            "PLAN_NOT_APPLYABLE",
        )
        require(
            (sha is not None or self.authorization is not None),
            "SPECIFIC_PLAN_APPROVAL_REQUIRED",
        )
        require(
            (sha is None or sha == review["plan_sha256"])
            and review["plan_sha256"] == digest(plan.read_bytes()),
            "PLAN_APPROVAL_MISMATCH",
        )
        sha = review["plan_sha256"]
        require(
            review["provider_sha256"]
            == self.checksum
            == digest(self.binary.read_bytes())
            and review["implementation_sha256"] == implementation_digest()
            and review["input_sha256"] == (self.run / "input.sha256").read_text(),
            "APPROVED_INPUT_CHANGED",
        )
        cloud.account()
        if (
            self.config.get("runtime_deployment", {}).get("image")
            and phase != "destroy"
        ):
            cloud.image(
                self.config["runtime_deployment"]["image"],
                self.config["runtime_deployment"]["image"].rsplit(":", 1)[0]
                + "@"
                + self.config["runtime_deployment"]["expected_image_digest"],
            )
        if phase == "bootstrap" and not self.config.get("runtime_role_create", False):
            from engine.provision.role_permissions import check_before_bootstrap

            check_before_bootstrap(cloud, self.config)
            cloud.require_model_key_permission()
        if phase == "runtime":
            cloud.require_model_key_permission()
        scan(plan, self.secrets)
        parsed = json.loads(self.call(["show", "-json", str(plan)]).stdout)
        allowed = PHASES[phase] & owned_resources(self.config)
        changes = (
            inspect_destroy_plan(parsed, allowed)
            if phase == "destroy"
            else inspect_plan(
                parsed, allowed, targeted=phase not in {"runtime", "drift"}
            )
        )
        require(
            changes == review["changes"] and parsed.get("applyable") is True,
            "PLAN_REVIEW_CHANGED",
        )
        if phase == "runtime" and self.config.get("runtime_image_build"):
            verify_built_runtime_plan(parsed, self.outputs(), cloud)
        require(
            sha == digest(plan.read_bytes())
            and self.checksum == digest(self.binary.read_bytes()),
            "PLAN_OR_PROVIDER_CHANGED",
        )
        attempt = (
            self.authorization.consume(parsed, sha, phase)
            if self.authorization
            else None
        )
        if attempt:
            emit(
                "plan_authorized",
                phase=phase,
                plan_sha256=sha,
                authorization_sha256=self.authorization.sha,
            )
        review.update(status="executing")
        save(self.run / (phase + "-review.json"), review, self.secrets)
        self.archive_plan(phase)
        # No re-plan, State parsing, or control-plane write API.
        try:
            self.call(
                [
                    "apply",
                    "-input=false",
                    "-no-color",
                    "-lock-timeout=30s",
                    f"-state={self.state}",
                    str(plan),
                ]
            )
        except BaseException as exc:
            review.update(
                status="interrupted_requires_reconciliation"
                if isinstance(exc, (KeyboardInterrupt, SystemExit))
                else "failed_requires_new_plan"
            )
            save(self.run / (phase + "-review.json"), review, self.secrets)
            self.archive_plan(phase)
            if attempt:
                finish_attempt(attempt, review["status"])
            raise
        if attempt:
            finish_attempt(attempt, "applied")
        review.update(status="applied", applied_at=int(time.time()))
        save(self.run / (phase + "-review.json"), review, self.secrets)
        self.archive_plan(phase)
        emit("applied", phase=phase, plan_sha256=sha)


class Cloud(BaseCloud):
    def release_artifact(self, runtime_id, version, expected_digest):
        """Only the version's immutable artifact URL proves its digest; CR tags do not."""
        try:
            obj, _, headers = self.agent(
                "GetRuntimeVersion", {"RuntimeId": runtime_id, "VersionNumber": version}
            )
        except Blocked:
            return {
                "status": "blocked",
                "actual_digest": "UNKNOWN",
                "code": "S02_RELEASE_ARTIFACT_UNREADABLE",
            }
        require(
            obj.get("RuntimeId") == runtime_id
            and obj.get("VersionNumber") == version
            and obj.get("ArtifactType") == "image",
            "S02_RELEASE_VERSION_MISMATCH",
        )
        artifact = obj.get("ArtifactUrl")
        match = (
            re.fullmatch(r"[^\s@]+@(sha256:[a-f0-9]{64})", artifact)
            if isinstance(artifact, str)
            else None
        )
        if not match or not request_id(headers):
            return {
                "status": "blocked",
                "actual_digest": "UNKNOWN",
                "runtime_version": version,
                "request_id": request_id(headers),
                "code": "S02_RELEASE_DIGEST_NOT_EXPOSED",
            }
        actual = match.group(1)
        return {
            "status": "passed" if actual == expected_digest else "failed",
            "actual_digest": actual,
            "runtime_version": version,
            "request_id": request_id(headers),
            "code": None
            if actual == expected_digest
            else "S02_RELEASE_DIGEST_MISMATCH",
        }

    def image(self, image_tag, image_digest):
        from customer_migration import image_reference

        repository = (
            None
            if self.config.get("runtime_image_build")
            else image_reference(self.config)
        )
        return super().image(image_tag, image_digest, repository=repository)

    def preflight(
        self, *, skip_role=False, skip_gateway_check=False, skip_model_route=False
    ):
        if not skip_model_route:
            super().preflight(skip_role=True)
        if not skip_gateway_check and self.config.get("runtime_gateway_id"):
            self.audit_gateway()
        if not skip_role:
            from types import SimpleNamespace

            name = self.config["runtime_deployment"]["role_name"]
            require(
                DiscoveryCloud.runtime_roles(self, SimpleNamespace(role_name=name))
                == [name],
                "S02_RUNTIME_ROLE_TRUST_OR_POLICY_MISMATCH",
            )

    def require_model_key_permission(self):
        from engine.provision.role_permissions import runtime_model_key_gap

        require(
            runtime_model_key_gap(
                self.api, self.config["runtime_deployment"]["role_name"]
            )
            is None,
            "S02_RUNTIME_KEY_READ_PERMISSION_NOT_VERIFIED",
        )

    def audit_gateway(self, *, require_logs=True):
        from engine.verify.gateway_audit import read_runtime_gateway

        return read_runtime_gateway(
            self,
            self.config["region"],
            self.config["runtime_gateway_id"],
            require_logs=require_logs,
            scenario="S02",
        )

    def runtime_ownership(self, known_id):
        body, found, seen = {"MaxResults": 100}, [], set()
        for _ in range(100):
            obj, _, _ = self.agent("ListRuntimes", body)
            found.extend(
                row["RuntimeId"]
                for row in obj.get("AgentKitRuntimes") or []
                if row["Name"] == "s02-" + self.config["delivery_run"]
            )
            token = obj.get("NextToken")
            if not token:
                require(
                    found == ([known_id] if known_id else []),
                    "S02_RUNTIME_OWNERSHIP_MISMATCH",
                )
                return
            require(token not in seen, "RUNTIME_LIST_PAGINATION_LOOP")
            seen.add(token)
            body["NextToken"] = token
        raise Blocked("RUNTIME_LIST_PAGINATION_LIMIT")

    def runtime(self, values, expected_model_key):
        obj, _, headers = self.agent("GetRuntime", {"RuntimeId": values["runtime_id"]})
        expected = {row["Key"]: row["Value"] for row in values["runtime_model_envs"]}
        actual = {row["Key"]: row["Value"] for row in obj.get("Envs") or []}
        require(
            obj.get("RuntimeId") == values["runtime_id"]
            and obj.get("Name") == "s02-" + self.config["delivery_run"]
            and obj.get("Status") == "Ready"
            and obj.get("CurrentVersionType") == "Formal"
            and obj.get("RoleName") == self.config["runtime_deployment"]["role_name"]
            and obj.get("ArtifactUrl") == values["runtime_image_tag"]
            and obj.get("ApmplusEnable") is True,
            "S02_RUNTIME_READBACK_MISMATCH",
        )
        gateway_id = self.config.get("runtime_gateway_id")
        if gateway_id:
            require(
                obj.get("GatewayMode") == "Exclusive"
                and obj.get("GatewayInstanceId") == gateway_id,
                "S02_RUNTIME_GATEWAY_READBACK_MISMATCH",
            )
        binding = verify_model_envs(
            actual,
            expected,
            expected_model_key,
            reference=values.get("consumer_reference"),
            region=self.config.get("region"),
            require_role_reference=True,
        )
        key = obj["AuthorizerConfiguration"]["KeyAuth"]["ApiKey"]
        require(
            isinstance(key, str) and key and not any(c.isspace() for c in key),
            "INBOUND_KEY_INVALID",
        )
        endpoint = trusted_url(obj["Endpoint"])
        require(
            endpoint == trusted_url(values["runtime_endpoint"]),
            "RUNTIME_ENDPOINT_MISMATCH",
        )
        return obj, key, request_id(headers), binding

    def attribution_tags(self, values, runtime, runtime_request, *, directory, env):
        from engine.verify.delivery_attribution import tag_readback, tags_evidence

        cfg = self.config
        expected = {
            **cfg.get("extra_tags", {}),
            **cfg.get("tags", {}),
            "blueprint": "launch-existing-basic",
            "blueprint-version": "0.1.0",
            "delivery-run": cfg["delivery_run"],
        }
        supported = {
            RUNTIME,
            ROLE,
            "volcenginecc_cr_registry.s02[0]",
            "volcenginecc_agentkit_gateway_consumer.s02[0]",
            "volcenginecc_agentkit_model_gateway_consumer_config.s02[0]",
        }
        owned = owned_resources(cfg) - {IMAGE}  # terraform_data has no cloud resource.
        rows = [
            tag_readback(
                RUNTIME,
                values["runtime_id"],
                runtime_request,
                runtime.get("Tags"),
                expected,
            )
        ]
        refs = values["consumer_reference"]
        for kind, action, reference in (
            ("gateway_consumer", "GetGatewayConsumer", "consumer_id"),
            (
                "model_gateway_consumer_config",
                "GetModelGatewayConsumerConfig",
                "config_id",
            ),
        ):
            address = f"volcenginecc_agentkit_{kind}.s02[0]"
            if address not in owned:
                continue
            try:
                ref = refs[reference]
                obj, status, headers = self.agent(action, {"ConsumerId": ref})
                obj = obj.get("Consumer", obj)
                if status == 200 and obj.get("ConsumerId") == ref:
                    rows.append(
                        tag_readback(
                            address, ref, request_id(headers), obj.get("Tags"), expected
                        )
                    )
            except (Blocked, OSError, ValueError, TypeError, KeyError, AttributeError):
                pass
        image = cfg["runtime_image_build"]
        address = "volcenginecc_cr_registry.s02[0]"
        if address in owned:
            try:
                import volcenginesdkcr as cr

                result, status, headers = self.cr.list_registries_with_http_info(
                    cr.ListRegistriesRequest(
                        page_number=1,
                        page_size=10,
                        filter=cr.FilterForListRegistriesInput(
                            names=[image["registry"]]
                        ),
                    ),
                    _return_http_data_only=False,
                    _request_timeout=(5, 20),
                )
                if (
                    status == 200
                    and result.total_count == 1
                    and len(result.items or []) == 1
                ):
                    item = result.items[0]
                    if item.name == image["registry"]:
                        rows.append(
                            tag_readback(
                                address,
                                item.name,
                                request_id(headers),
                                [
                                    {"Key": t.key, "Value": t.value}
                                    for t in item.resource_tags or []
                                ],
                                expected,
                            )
                        )
            except (
                Exception
            ):  # SDK failure blocks coverage without exposing response data.
                pass
        if ROLE in owned:
            try:
                import volcenginesdkiam as iam

                name = cfg["runtime_deployment"]["role_name"]
                result, status, headers = iam.IAMApi(self.api).get_role_with_http_info(
                    iam.GetRoleRequest(role_name=name),
                    _return_http_data_only=False,
                    _request_timeout=(5, 20),
                )
                item = result.role
                if status == 200 and item.role_name == name:
                    rows.append(
                        tag_readback(
                            ROLE,
                            name,
                            request_id(headers),
                            [{"Key": t.key, "Value": t.value} for t in item.tags or []],
                            expected,
                        )
                    )
            except Exception:
                pass
        taggable, unsupported = owned & supported, owned - supported
        inventory_error = None
        build = directory / "build-dependencies"
        if (build / "terraform.tfstate").exists():
            from engine.build.cloud_build import tos_client

            refs = _private_json(build / "references.json") or {}
            created = refs.get("created")
            if not (
                isinstance(created, dict)
                and set(created) == {"tos_bucket", "cp_workspace", "cp_pipeline"}
                and all(type(v) is bool for v in created.values())
                and all(
                    refs.get(k) and refs[k] == image.get(k)
                    for k in ("tos_bucket", "cp_workspace_id", "cp_pipeline_id")
                )
            ):
                inventory_error = "S02_BUILD_TAG_OWNERSHIP_UNKNOWN"
            else:
                if created["cp_workspace"]:
                    unsupported.add(
                        "build-dependencies/volcenginecc_cp_workspace.build[0]"
                    )
                if created["cp_pipeline"]:
                    unsupported.add(
                        "build-dependencies/volcenginecc_cp_pipeline.build[0]"
                    )
                if created["tos_bucket"]:
                    obj = _private_json(build / "config.json") or {}
                    run = obj.get("delivery_run")
                    address = "build-dependencies/volcenginecc_tos_bucket.build[0]"
                    taggable.add(address)
                    if not isinstance(run, str) or not run:
                        inventory_error = "S02_BUILD_TAG_OWNERSHIP_UNKNOWN"
                    else:
                        try:
                            client = tos_client(cfg["region"], env)
                            try:
                                bucket = refs["tos_bucket"]
                                result = client.get_bucket_tagging(bucket)
                                rows.append(
                                    tag_readback(
                                        address,
                                        bucket,
                                        result.request_id,
                                        [
                                            {"Key": t.key, "Value": t.value}
                                            for t in result.tag_set
                                        ],
                                        {
                                            "blueprint": "launch-build-dependencies",
                                            "delivery-run": run,
                                        },
                                    )
                                )
                            finally:
                                client.close()
                        except Exception:
                            pass
        # Registry v0.0.83 cannot create this write-only model dependency root.
        # Never silently drop a separately provisioned model root from the denominator.
        if (directory / "model-dependencies" / "terraform.tfstate").exists():
            inventory_error = "S02_MODEL_TAG_OWNERSHIP_UNVERIFIED"
        return tags_evidence(
            rows,
            expected,
            taggable,
            unsupported,
            observed_at=int(time.time()),
            inventory_error=inventory_error,
        )

    def trace(self, trace_id, started, runtime_id, *, tools=None, require_model=True):
        import volcenginesdkapmplusserver as apm

        trace_api = apm.APMPLUSSERVERApi(self.api)
        query = apm.GetTraceDetailRequest(trace_id=trace_id, suggest_time=started)
        for attempt in range(8):
            try:
                out, _, headers = trace_api.get_trace_detail_with_http_info(
                    query, _return_http_data_only=False, _request_timeout=(5, 20)
                )
            except Exception:
                out = None
            if (
                out
                and out.trace
                and out.summary
                and out.trace.trace_id == trace_id
                and out.summary.span_nums
            ):
                raw = json.dumps(out.trace.to_dict(), default=str)
                require(
                    isinstance(out.trace.service_name, str)
                    and out.trace.service_name.startswith(runtime_id + ".")
                    and (
                        not require_model
                        or self.config["model_route"]["model_name"] in raw
                    )
                    and all(
                        tool in raw
                        for tool in (["lookup_order"] if tools is None else tools)
                    )
                    and not out.summary.error_span_ids,
                    "S02_TRACE_CONTENT_MISMATCH",
                )
                # Avoid raw telemetry attributes, which can contain platform hostnames or credentials.
                return {
                    "status": "passed",
                    "trace_id": trace_id,
                    "span_count": out.summary.span_nums,
                    "error_spans": 0,
                    "model_and_tool_found": True,
                    "request_id": request_id(headers),
                }
            if attempt < 7:
                time.sleep(3)
        return {"status": "blocked", "code": "TRACE_NOT_FOUND", "trace_id": trace_id}

    def cleanup(
        self,
        targets,
        *,
        deleted_at=None,
        wait_key_cache_ttl=True,
        clock=time.time,
        sleep=time.sleep,
        skip_model_route=False,
    ):
        owned = targets.get("owned")
        require(
            isinstance(owned, list)
            and all(isinstance(address, str) for address in owned),
            "S02_CLEANUP_TARGETS_INVALID",
        )
        check_identity_state(owned, case="s02")
        require(set(owned) <= OWNED, "S02_UNEXPECTED_CLEANUP_RESOURCE")
        require(
            set(owned) <= owned_resources(self.config),
            "S02_REFERENCED_RESOURCE_CLEANUP_FORBIDDEN",
        )
        import volcenginesdkcr as cr
        from engine.verify.acceptance import MODEL_GATEWAY_KEY_CACHE_TTL_SECONDS
        from engine.verify.cleanup_readback import (
            verify_runtime_inbound_auth_absent,
            wait_for_key_cache_window,
        )

        records = []

        def absent(label, action, **extra):
            try:
                action()
            except Exception as exc:
                try:
                    meta = json.loads(exc.body)["ResponseMetadata"]
                    code, rid = meta["Error"]["Code"], meta["RequestId"]
                except (ValueError, TypeError, KeyError, AttributeError):
                    raise Blocked("CLEANUP_UNVERIFIABLE_ERROR") from None
                require(
                    confirmed_absent(label, getattr(exc, "status", None), code),
                    "CLEANUP_NOT_FOUND_CODE_UNVERIFIED",
                )
                records.append(
                    {
                        "resource": label,
                        "absent": True,
                        "http": 404,
                        "api_code": code,
                        "request_id": rid,
                        "observed_at": int(clock()),
                        **extra,
                    }
                )
                return
            raise Blocked("CREATED_RESOURCE_STILL_PRESENT")

        def agent_read(action, body):
            return self.api.call_api(
                f"/{action}/2025-10-30/agentkit/post/application_json/",
                "POST",
                {},
                [],
                {"Accept": "application/json", "Content-Type": "application/json"},
                body=body,
                response_type="object",
                auth_settings=["volcengineSign"],
                _return_http_data_only=False,
                _request_timeout=(5, 20),
            )

        if RUNTIME in targets["owned"]:
            absent(
                "Runtime",
                lambda: agent_read("GetRuntime", {"RuntimeId": targets["runtime_id"]}),
            )
            inbound_ids = targets.get("inbound_auth_config_ids") or targets.get(
                "inbound_auth_config_id"
            )
            inbound_state, inbound_detail = verify_runtime_inbound_auth_absent(
                self, targets["runtime_id"], inbound_ids, return_detail=True
            )
            if inbound_state == "present":
                raise Blocked("CREATED_RESOURCE_STILL_PRESENT")
            if targets.get("inbound_auth_capture_failed") and not inbound_ids:
                raise Blocked("CLEANUP_INBOUND_AUTH_CAPTURE_FAILED")
            require(inbound_state == "absent", "CLEANUP_INBOUND_AUTH_UNVERIFIED")
            records.append(
                {
                    "resource": "Runtime inbound API Key",
                    "absent": True,
                    **inbound_detail,
                }
            )
        refs = targets["consumer_reference"] or {}
        for address, label, action, body in (
            (
                "volcenginecc_agentkit_gateway_consumer.s02[0]",
                "Consumer",
                "GetGatewayConsumer",
                {"ConsumerId": refs.get("consumer_id")},
            ),
            (
                "volcenginecc_agentkit_gateway_consumer_api_key.s02[0]",
                "Consumer API Key",
                "GetGatewayConsumerApiKey",
                {"ConsumerApiKeyId": refs.get("api_key_id")},
            ),
            (
                "volcenginecc_agentkit_model_gateway_consumer_config.s02[0]",
                "model authorization",
                "GetModelGatewayConsumerConfig",
                {"ConsumerId": refs.get("config_id")},
            ),
        ):
            if address in targets["owned"]:
                extra = {"operation": action}
                if label == "Consumer API Key":
                    elapsed = (
                        wait_for_key_cache_window(
                            deleted_at,
                            clock=clock,
                            sleep=sleep,
                            wait=wait_key_cache_ttl,
                        )
                        if deleted_at is not None
                        else None
                    )
                    window_ok = (
                        elapsed is not None
                        and elapsed >= MODEL_GATEWAY_KEY_CACHE_TTL_SECONDS
                    )
                    extra.update(
                        consumer_api_key_id=refs.get("api_key_id"),
                        revoked=window_ok,
                        data_plane_cache_ttl_seconds=MODEL_GATEWAY_KEY_CACHE_TTL_SECONDS,
                    )
                    if elapsed is not None:
                        extra["elapsed_seconds"] = elapsed
                        extra["cache_window_elapsed"] = window_ok
                absent(
                    label,
                    lambda action=action, body=body: agent_read(action, body),
                    **extra,
                )
        from customer_migration import image_reference

        image = self.config.get("runtime_image_build") or image_reference(self.config)
        if not self.config.get("runtime_image_build"):
            deployment = self.config["runtime_deployment"]
            rid = self.image(
                deployment["image"],
                deployment["image"].rsplit(":", 1)[0]
                + "@"
                + deployment["expected_image_digest"],
            )
            records.append(
                {
                    "resource": "customer CR repository and image",
                    "retained": True,
                    "request_id": rid,
                }
            )
        out, _, headers = self.cr.list_registries_with_http_info(
            cr.ListRegistriesRequest(
                page_number=1,
                page_size=10,
                filter=cr.FilterForListRegistriesInput(names=[image["registry"]]),
            ),
            _return_http_data_only=False,
            _request_timeout=(5, 20),
        )
        registry_owned = "volcenginecc_cr_registry.s02[0]" in owned
        require(
            (out.total_count == 0 and not out.items)
            if registry_owned
            else (
                out.total_count == 1
                and len(out.items or []) == 1
                and out.items[0].name == image["registry"]
            ),
            "CREATED_CR_REGISTRY_STILL_PRESENT"
            if registry_owned
            else "REFERENCED_CR_PARENT_NOT_RETAINED",
        )
        records.append(
            {
                "resource": "CR registry",
                "absent": registry_owned,
                "retained": not registry_owned,
                "request_id": request_id(headers),
            }
        )
        if not registry_owned:
            out, _, headers = self.cr.list_namespaces_with_http_info(
                cr.ListNamespacesRequest(
                    registry=image["registry"],
                    page_number=1,
                    page_size=10,
                    filter=cr.FilterForListNamespacesInput(names=[image["namespace"]]),
                ),
                _return_http_data_only=False,
                _request_timeout=(5, 20),
            )
            namespace_owned = "volcenginecc_cr_name_space.s02[0]" in owned
            require(
                (out.total_count == 0 and not out.items)
                if namespace_owned
                else (
                    out.total_count == 1
                    and len(out.items or []) == 1
                    and out.items[0].name == image["namespace"]
                ),
                "CREATED_CR_NAMESPACE_STILL_PRESENT"
                if namespace_owned
                else "REFERENCED_CR_PARENT_NOT_RETAINED",
            )
            records.append(
                {
                    "resource": "CR namespace",
                    "absent": namespace_owned,
                    "retained": not namespace_owned,
                    "request_id": request_id(headers),
                }
            )
        # Deleted parent inventory proves parent absence. Do not invent child 404 codes.
        if (
            "volcenginecc_cr_repository.s02[0]" in owned
            and not registry_owned
            and "volcenginecc_cr_name_space.s02[0]" not in owned
        ):
            out, _, headers = self.cr.list_repositories_with_http_info(
                cr.ListRepositoriesRequest(
                    registry=image["registry"],
                    page_number=1,
                    page_size=10,
                    filter=cr.FilterForListRepositoriesInput(
                        names=[image["repository"]], namespaces=[image["namespace"]]
                    ),
                ),
                _return_http_data_only=False,
                _request_timeout=(5, 20),
            )
            require(out.total_count == 0 and not out.items, "REPOSITORY_STILL_PRESENT")
            records.append(
                {
                    "resource": "CR repository",
                    "absent": True,
                    "request_id": request_id(headers),
                }
            )
        if ROLE in owned:
            import volcenginesdkiam as iam
            from engine.provision.cloud import TIMEOUT, cloud_call

            api = iam.IAMApi(self.api)

            def roles(page, size):
                out = cloud_call(
                    "IAM_LIST_ROLES",
                    api.list_roles,
                    iam.ListRolesRequest(limit=size, offset=(page - 1) * size),
                    **TIMEOUT,
                ).to_dict()
                return {"roles": out.get("role_metadata"), "total": out.get("total")}

            inventory = page_items(roles, "roles", "total")
            require(
                all(
                    isinstance(row.get("role_name"), str) and row["role_name"]
                    for row in inventory
                ),
                "CLEANUP_ROLE_INVENTORY_INVALID",
            )
            require(
                not any(
                    row["role_name"] == self.config["runtime_deployment"]["role_name"]
                    for row in inventory
                ),
                "CREATED_RESOURCE_STILL_PRESENT",
            )
            records.append(
                {
                    "resource": "Runtime role",
                    "absent": True,
                    "source": "IAM ListRoles complete inventory",
                }
            )
        if ROLE_POLICY in owned:
            import volcenginesdkiam as iam
            from engine.provision.cloud import TIMEOUT, cloud_call

            name = self.config["runtime_deployment"]["role_name"]
            attached = cloud_call(
                "IAM_LIST_ATTACHED_ROLE_POLICIES",
                iam.IAMApi(self.api).list_attached_role_policies,
                iam.ListAttachedRolePoliciesRequest(role_name=name),
                **TIMEOUT,
            ).to_dict()
            rows = attached.get("attached_policy_metadata")
            require(
                isinstance(rows, list) and all(isinstance(row, dict) for row in rows),
                "CLEANUP_ROLE_POLICY_INVENTORY_INVALID",
            )
            require(
                not any(
                    row.get("policy_name")
                    == "S02_Runtime_" + self.config["delivery_run"] + "_supplement"
                    for row in rows
                ),
                "CREATED_ROLE_POLICY_STILL_ATTACHED",
            )
            records.append(
                {"resource": "Runtime supplementary policy binding", "absent": True}
            )
            policy_name = "S02_Runtime_" + self.config["delivery_run"] + "_supplement"
            api = iam.IAMApi(self.api)

            def policies(page, size):
                out = cloud_call(
                    "IAM_LIST_POLICIES",
                    api.list_policies,
                    iam.ListPoliciesRequest(limit=size, offset=(page - 1) * size),
                    **TIMEOUT,
                ).to_dict()
                return {
                    "policies": out.get("policy_metadata"),
                    "total": out.get("total"),
                }

            inventory = page_items(policies, "policies", "total")
            require(
                all(
                    isinstance(row.get("policy_name"), str)
                    and row.get("policy_type") in ("System", "Custom")
                    for row in inventory
                ),
                "CLEANUP_ROLE_POLICY_INVENTORY_INVALID",
            )
            require(
                not any(
                    row["policy_name"] == policy_name and row["policy_type"] == "Custom"
                    for row in inventory
                ),
                "CREATED_ROLE_POLICY_STILL_PRESENT",
            )
            records.append(
                {
                    "resource": "Runtime supplementary policy",
                    "absent": True,
                    "source": "IAM ListPolicies complete inventory",
                }
            )
        if MODEL_KEY_POLICY in owned:
            import volcenginesdkiam as iam
            from engine.provision.cloud import TIMEOUT, cloud_call

            policy_name = (
                "S02_ModelKey_"
                + hashlib.sha256(self.config["delivery_run"].encode()).hexdigest()[:16]
            )
            api = iam.IAMApi(self.api)

            def model_key_policies(page, size):
                out = cloud_call(
                    "IAM_LIST_POLICIES",
                    api.list_policies,
                    iam.ListPoliciesRequest(limit=size, offset=(page - 1) * size),
                    **TIMEOUT,
                ).to_dict()
                return {
                    "policies": out.get("policy_metadata"),
                    "total": out.get("total"),
                }

            inventory = page_items(model_key_policies, "policies", "total")
            require(
                all(
                    isinstance(row.get("policy_name"), str)
                    and row.get("policy_type") in ("System", "Custom")
                    for row in inventory
                ),
                "CLEANUP_ROLE_POLICY_INVENTORY_INVALID",
            )
            require(
                not any(
                    row["policy_name"] == policy_name and row["policy_type"] == "Custom"
                    for row in inventory
                ),
                "CREATED_ROLE_POLICY_STILL_PRESENT",
            )
            records.append(
                {
                    "resource": "Runtime model Key policy",
                    "absent": True,
                    "source": "IAM ListPolicies complete inventory",
                }
            )
        # Removing our supplement restores the referenced role's original permissions.
        if skip_model_route:
            # The exact owned route is handled by the separate model-dependencies root.
            if not self.config.get("runtime_role_policy_document"):
                self.preflight(
                    skip_role=ROLE in owned,
                    skip_gateway_check=True,
                    skip_model_route=True,
                )
        elif self.config.get("runtime_role_policy_document"):
            super().preflight(skip_role=ROLE in owned)
        else:
            self.preflight(skip_role=ROLE in owned)
        if not skip_model_route:
            records.append({"resource": "referenced model route", "retained": True})
        if self.config.get("consumer_reference"):
            self.consumer(**self.config["consumer_reference"])
            records.append({"resource": "referenced Consumer", "retained": True})
        if self.config.get("runtime_gateway_id"):
            _, gateway_request = self.audit_gateway(require_logs=False)
            records.append(
                {
                    "resource": "referenced Runtime Gateway",
                    "retained": True,
                    "request_id": gateway_request,
                }
            )
        if not self.config.get("runtime_role_create"):
            records.append({"resource": "referenced Runtime role", "retained": True})
        return {
            "schema_version": 1,
            "status": "passed",
            "probes": records,
            "observed_at": int(time.time()),
        }


def authentication(tf, values, obj, endpoint, *, deployment):
    from engine.verify import security_probe as security
    from engine.verify.data_plane import exchange

    probes = []

    def send():
        nonce = uuid4().hex
        headers = {
            **security.HEADERS,
            "User-Agent": f"agentinfra-s02-denial-{nonce}",
            "traceparent": f"00-{nonce}-{uuid4().hex[:16]}-01",
        }
        start = time.time_ns() // 1_000_000
        result = exchange(
            endpoint + "/invoke",
            data=security.BODY,
            headers=headers,
            read_error_body=True,
            return_headers=True,
            use_proxy=True,
        )
        probes.append((headers, start, time.time_ns() // 1_000_000))
        return result

    try:
        result = security.check(
            send,
            tf.run,
            security.target(
                "s02",
                values["runtime_id"],
                endpoint,
                version=obj.get("CurrentVersionNumber"),
            ),
            secrets=tf.secrets,
        )
        return result if deployment else (result, probes)
    except security.AuthenticationFailure as exc:
        event = exc.security_event
        name = "denies-unauthorized" if deployment else "access.denies-unauthorized"
        code = (
            "S02_DENIAL_LAYER_MISMATCH" if event.get("http") == 403 else event["code"]
        )
        save(
            tf.run / ("deployment.json" if deployment else "acceptance.json"),
            {
                "schema_version": 1,
                "status": event["status"],
                "code": code,
                "scope": "s02_demo_deployment"
                if deployment
                else "s02_candidate_acceptance",
                "provisioned_by": "terraform",
                "runtime_id": values["runtime_id"],
                "observed_at": event["observed_at"],
                "assertions": {
                    name: {
                        "status": event["status"],
                        "http": event.get("http"),
                        "request_id": event.get("request_id"),
                        "code": code,
                    }
                },
            },
            tf.secrets,
        )
        raise


def verify(tf, cloud, args, expected_model_key):
    from engine.verify.gateway_audit import read_denial_audit

    require(bool(args.baseline_endpoint), "BASELINE_ENDPOINT_REQUIRED")
    baseline = endpoint_url(args.baseline_endpoint, local=True)
    values = tf.outputs()
    obj, key, read_id, binding = cloud.runtime(values, expected_model_key)
    tf.secrets.append(key)
    cloud.image(values["runtime_image_tag"], values["runtime_image_digest"])
    endpoint = trusted_url(obj["Endpoint"])
    health = invoke(endpoint, {"method": "GET", "path": "/healthz"}, key)
    denial, probes = authentication(tf, values, obj, endpoint, deployment=False)
    before_key = os.environ.get("S02_BASELINE_INVOKE_AUTH")
    tf.secrets.append(before_key)
    comparison = replay(
        baseline, endpoint, baseline_key=before_key, candidate_key=key, progress=emit
    )
    save(tf.run / "replay.json", comparison, tf.secrets)
    require(comparison["mismatches"] == 0, "S02_BEHAVIOR_MISMATCH")
    save(
        tf.run / "baseline-snapshot.json",
        {
            "schema_version": 1,
            "endpoint": baseline,
            "source_sha256": source_digest(),
            "image_digest": values["runtime_image_digest"],
            "cases": [
                {
                    "case": row["case"],
                    "http": row["baseline"]["http"],
                    "output": row["baseline"]["response"].get("output"),
                    "tool_calls": row["baseline"]["response"].get("tool_calls"),
                }
                for row in comparison["cases"]
            ],
        },
        tf.secrets,
    )
    first = comparison["cases"][0]
    trace = cloud.trace(first["trace_id"], first["observed_at"], values["runtime_id"])
    drift = tf.plan("drift", cloud)
    keyed = first[
        "candidate"
    ]  # E01, twin of E08: the same /invoke entry, with the Runtime Key
    audit = {"status": "blocked", "code": "S02_SHARED_GATEWAY_AUDIT_UNAVAILABLE"}
    if (
        tf.config.get("runtime_gateway_id")
        and keyed["http"] == 200
        and keyed["request_id"]
    ):
        try:
            gateway, gateway_request = cloud.audit_gateway()
            audit = read_denial_audit(
                gateway,
                tf.config["region"],
                endpoint,
                probes,
                denial["http"],
                scenario="S02",
            )
            audit["gateway_read_request_id"] = gateway_request
        except Blocked as exc:
            audit = {"status": "blocked", "code": str(exc)}
    elif tf.config.get("runtime_gateway_id"):
        audit = {"status": "blocked", "code": "S02_AUDIT_POSITIVE_TWIN_REQUIRED"}
    framework = (
        health[1].get("framework")
        if health[0] == 200 and health[2] and isinstance(health[1], dict)
        else None
    )
    framework = framework if isinstance(framework, dict) else {}
    framework_candidate = {
        "framework": framework.get("name"),
        "version": framework.get("version"),
        "source_sha256": source_digest(),
        "image_digest": oci_digest(values["runtime_image_digest"]),
    }
    assertions = {
        "agent.endpoint-reachable": {
            "status": ("passed" if health[2] else "blocked")
            if health[0] == 200
            else "failed",
            "http": health[0],
            "request_id": health[2],
        },
        "agent.invoke-with-key": {
            "status": ("passed" if keyed["request_id"] else "blocked")
            if keyed["http"] == 200
            else "failed",
            "http": keyed["http"],
            "request_id": keyed["request_id"],
            "case": first["case"],
            "trace_id": first["trace_id"],
        },
        "migration.behavior-unchanged": {
            "status": "passed",
            "compared_cases": comparison["compared_cases"],
            "mismatches": 0,
        },
        "telemetry.trace-queryable": trace,
        # The contract declares the authentication layer: only 401 counts, 403 is a layer mismatch.
        "access.denies-unauthorized": {
            **audit,
            "http": denial["http"],
            "request_id": denial["request_id"],
        },
        "terraform.reapply-no-change": {
            "status": "passed",
            "changes": len(drift["changes"]),
            "plan_sha256": drift["plan_sha256"],
            "scope": drift.get("scope", "unknown"),
        },
        "migration.rollback": {
            "status": "blocked",
            "code": "DESTROY_AND_BASELINE_REPLAY_PENDING",
        },
        "terraform.destroy-keeps-referenced": {
            "status": "blocked",
            "code": "DESTROY_PENDING",
        },
        "attribution.tags-present": cloud.attribution_tags(
            values, obj, read_id, directory=tf.run, env=tf.env
        ),
        "framework.supported": evaluate_candidate(
            tf.run / "preflight.json", framework_candidate
        ),
    }
    deployment = deployment_binding(tf, values, obj)
    # Re-verification cannot reassign the first deployment to a different candidate.
    receipt = {
        "schema_version": 1,
        "status": "blocked",
        "scope": "s02_candidate_acceptance",
        "provisioned_by": "terraform",
        "runtime_id": values["runtime_id"],
        "runtime_read_request_id": read_id,
        "model_key_binding": binding,
        **deployment,
        "source_sha256": source_digest(),
        "delivery_run": tf.config["delivery_run"],
        "framework_candidate": framework_candidate,
        "assertions": assertions,
        **first_deploy_timing(
            tf.run,
            values["runtime_id"],
            tf.config.get("delivery_run"),
            binding=deployment,
        ),
        "unverified": ["approved-performance-threshold"],
        "observed_at": int(time.time()),
    }
    credential_scan.record(
        tf.run,
        receipt,
        tf.secrets,
        "S02",
        provider_schema=getattr(tf, "provider_schema", None),
    )
    save(tf.run / "acceptance.json", receipt, tf.secrets)
    emit(
        "acceptance", status=receipt["status"], receipt=str(tf.run / "acceptance.json")
    )
    return "blocked"


def verify_customer(tf, cloud, args, expected_model_key, timer=None):
    from customer_migration import replay as declared_replay, fingerprint

    values = tf.outputs()
    obj, key, read_id, binding = cloud.runtime(values, expected_model_key)
    tf.secrets.append(key)
    image_read = cloud.image(
        values["runtime_image_tag"], values["runtime_image_digest"]
    )
    version = obj.get("CurrentVersionNumber")
    require(
        type(version) is int and version > 0 and read_id and image_read,
        "S02_CUSTOMER_RELEASE_EVIDENCE_REQUIRED",
    )
    release_artifact = cloud.release_artifact(
        values["runtime_id"],
        version,
        tf.config["runtime_deployment"]["expected_image_digest"],
    )
    if release_artifact["status"] == "failed":
        stopped = {
            "status": "blocked",
            "code": "S02_CUSTOMER_REQUESTS_STOPPED_AFTER_ARTIFACT_MISMATCH",
        }
        receipt = {
            "schema_version": 1,
            "scope": "s02_candidate_acceptance",
            "status": "failed",
            "provisioned_by": "terraform",
            "application": "customer-image",
            "delivery_run": tf.config["delivery_run"],
            "runtime_id": values["runtime_id"],
            "runtime_version": version,
            "runtime_read_request_id": read_id,
            "cr_read_request_id": image_read,
            "image_digest": values["runtime_image_digest"],
            "expected_runtime_image_digest": tf.config["runtime_deployment"][
                "expected_image_digest"
            ],
            "actual_runtime_image_digest": release_artifact["actual_digest"],
            "model_key_binding": binding,
            "source_sha256": source_digest(),
            "contract_sha256": fingerprint(tf.profile["migration"]["contract"]),
            "input_sha256": (tf.run / "input.sha256").read_text(),
            "provider_sha256": tf.checksum,
            "assertions": {
                **{
                    name: dict(stopped)
                    for name in (
                        "agent.endpoint-reachable",
                        "agent.invoke-with-key",
                        "access.denies-unauthorized",
                        "telemetry.trace-queryable",
                        "migration.behavior-unchanged",
                        "terraform.reapply-no-change",
                    )
                },
                "runtime.artifact-consistent": release_artifact,
            },
            "replay_cases": [],
            "build": "not_applicable",
            "observed_at": int(time.time()),
            "unverified": ["customer-replay-stopped", "full-G2"],
        }
        save(tf.run / "acceptance.json", receipt, tf.secrets)
        emit(
            "acceptance",
            status="failed",
            code=release_artifact["code"],
            receipt=str(tf.run / "acceptance.json"),
        )
        return "blocked"
    endpoint = trusted_url(obj["Endpoint"])
    denial = authentication(tf, values, obj, endpoint, deployment=False)
    health = invoke(endpoint, {"method": "GET", "path": "/healthz"}, key)
    migration = tf.profile.get("migration")
    require(migration is not None, "S02_CUSTOMER_REPLAY_CONTRACT_REQUIRED")
    require(
        args.baseline_endpoint in (None, migration["baseline_endpoint"]),
        "S02_BASELINE_INPUT_CHANGED",
    )
    baseline_key = os.environ.get("S02_BASELINE_INVOKE_AUTH")
    tf.secrets.append(baseline_key)
    comparison = declared_replay(
        migration["contract"],
        migration["baseline_endpoint"],
        endpoint,
        invoke=invoke,
        trace=lambda tid, at, case: cloud.trace(
            tid,
            at,
            values["runtime_id"],
            tools=[tool["name"] for tool in case["tools"]],
            require_model=case["require_model"],
        ),
        baseline_key=baseline_key,
        candidate_key=key,
    )
    save(tf.run / "replay.json", comparison, tf.secrets)
    positive = next(
        (
            row["candidate"]
            for row in comparison["cases"]
            if row["candidate"]["http"] == 200
        ),
        {},
    )
    trace = positive.get("trace") or {
        "status": "blocked",
        "code": "S02_CUSTOMER_TRACE_REQUIRED",
    }
    drift = tf.plan("drift", cloud)
    assertions = {
        "agent.endpoint-reachable": {
            "status": "passed" if health[0] == 200 and health[2] else "blocked",
            "http": health[0],
            "request_id": health[2],
        },
        "agent.invoke-with-key": positive,
        "migration.behavior-unchanged": {
            "status": (
                comparison["status"]
                if comparison["status"] != "passed"
                else release_artifact["status"]
            ),
            "compared_cases": comparison["compared_cases"],
            "mismatches": comparison["mismatches"],
            "code": release_artifact.get("code"),
        },
        "runtime.artifact-consistent": release_artifact,
        "telemetry.trace-queryable": trace,
        "access.denies-unauthorized": {
            "status": "passed",
            "http": denial["http"],
            "request_id": denial["request_id"],
        },
        "terraform.reapply-no-change": {
            "status": "passed",
            "changes": len(drift["changes"]),
            "plan_sha256": drift["plan_sha256"],
        },
        "migration.rollback": {
            "status": "blocked",
            "code": "DESTROY_AND_BASELINE_REPLAY_PENDING",
        },
        "terraform.destroy-keeps-referenced": {
            "status": "blocked",
            "code": "DESTROY_PENDING",
        },
        "framework.supported": evaluate_preflight(tf.run / "preflight.json"),
        "attribution.tags-present": {
            "status": "blocked",
            "code": "PARTIAL_PROVIDER_TAG_COVERAGE",
        },
    }
    if timer is not None:
        timer.finish("business-verification")
        timer.finish("convergence")
    deployment = deployment_binding(tf, values, obj)
    timing = first_deploy_timing(
        tf.run, values["runtime_id"], tf.config["delivery_run"], binding=deployment
    )
    first_success = (
        timer is not None
        and timer.scope == "fresh-deploy"
        and comparison["status"] == "passed"
        and release_artifact["status"] == "passed"
        and health[0] == 200
        and health[2]
    )
    if first_success:
        timing = {"timing_scope": "fresh-deploy", "stage_durations": list(timer.stages)}
    snapshot = {
        "schema_version": 1,
        "runtime_id": values["runtime_id"],
        "source_sha256": source_digest(),
        "endpoint": migration["baseline_endpoint"],
        "baseline_version": migration["baseline_version"],
        "contract_sha256": fingerprint(migration["contract"]),
        "image_digest": values["runtime_image_digest"],
        "cases": [
            {
                "case": row["case"],
                "http": row["baseline"]["http"],
                "status": row["baseline"]["status"],
            }
            for row in comparison["cases"]
            if "baseline" in row
        ],
    }
    if migration["baseline_endpoint"] is not None:
        save(tf.run / "baseline-snapshot.json", snapshot, tf.secrets)
    receipt = {
        "schema_version": 1,
        "scope": "s02_candidate_acceptance",
        "status": "failed"
        if comparison["status"] == "failed" or release_artifact["status"] == "failed"
        else "blocked",
        "provisioned_by": "terraform",
        "application": "customer-image",
        "delivery_run": tf.config["delivery_run"],
        "runtime_id": values["runtime_id"],
        "revision": deployment["revision"],
        "runtime_version": version,
        "runtime_read_request_id": read_id,
        "cr_read_request_id": image_read,
        "image_digest": values["runtime_image_digest"],
        "model_key_binding": binding,
        "source_sha256": source_digest(),
        "actual_runtime_image_digest": release_artifact["actual_digest"],
        "contract_sha256": comparison["contract_sha256"],
        "input_sha256": (tf.run / "input.sha256").read_text(),
        "provider_sha256": tf.checksum,
        "assertions": assertions,
        "replay_cases": comparison["cases"],
        "build": "not_applicable",
        **timing,
        "observed_at": int(time.time()),
        "unverified": ["full-G2"],
    }
    credential_scan.record(
        tf.run,
        receipt,
        tf.secrets,
        "S02",
        provider_schema=getattr(tf, "provider_schema", None),
    )
    if first_success:
        save_first_timing(tf, receipt)
    save(tf.run / "acceptance.json", receipt, tf.secrets)
    return "blocked"


def rollback_customer(tf, cloud, args):
    from customer_migration import replay as declared_replay, fingerprint

    migration = tf.profile["migration"]
    require(migration["baseline_endpoint"] is not None, "BASELINE_ENDPOINT_REQUIRED")
    targets = json.loads((tf.run / "cleanup-targets.json").read_text())
    snapshot = json.loads((tf.run / "baseline-snapshot.json").read_text())
    require(
        snapshot["runtime_id"] == targets["runtime_id"]
        and snapshot["contract_sha256"] == fingerprint(migration["contract"])
        and snapshot["baseline_version"] == migration["baseline_version"]
        and args.baseline_endpoint in (None, migration["baseline_endpoint"]),
        "S02_ROLLBACK_INPUT_CHANGED",
    )
    cleanup = rollback_cleanup(tf, cloud, targets)
    key = os.environ.get("S02_BASELINE_INVOKE_AUTH")
    tf.secrets.append(key)
    # The exact authorized baseline is re-evaluated against customer truth after cleanup.
    result = declared_replay(
        migration["contract"],
        None,
        migration["baseline_endpoint"],
        invoke=invoke,
        trace=None,
        candidate_key=key,
    )
    cases = [
        {
            "case": row["case"],
            "http": row["candidate"]["http"],
            "status": row["candidate"]["status"],
        }
        for row in result["cases"]
    ]
    passed = cases == snapshot["cases"] and all(
        row["status"] == "passed" for row in cases
    )
    receipt = {
        "schema_version": 1,
        "runtime_id": targets["runtime_id"],
        "status": "passed" if passed else "failed",
        "delivery_run": tf.config["delivery_run"],
        "revision": delivery_report.collect_revision(),
        "code": None if passed else "ROLLBACK_BASELINE_MISMATCH",
        "cleanup": cleanup,
        "baseline_replay": {
            "compared_cases": len(cases),
            "mismatches": 0 if passed else 1,
            "cases": cases,
        },
        "contract_sha256": snapshot["contract_sha256"],
        "source_sha256": source_digest(),
        "observed_at": int(time.time()),
    }
    save(tf.run / "rollback.json", receipt, tf.secrets)
    require(passed, "ROLLBACK_BASELINE_MISMATCH")


def verify_deployment(tf, cloud, expected_model_key, require_trace=False, timer=None):
    """Customer Demo deployment evidence, independent of migration/G2 acceptance.

    With ``timer``, a passed receipt carries this invocation's stage durations; a passed first
    deployment also saves them as this Runtime's ``deploy-timing-<digest>.json`` for migration acceptance.
    """
    lap = timer.finish if timer is not None else (lambda name: None)
    values = tf.outputs()
    obj, key, read_id, binding = cloud.runtime(values, expected_model_key)
    tf.secrets.append(key)
    cloud.image(values["runtime_image_tag"], values["runtime_image_digest"])
    endpoint = trusted_url(obj["Endpoint"])
    from engine.verify.security_probe import AuthenticationFailure

    try:
        denial = authentication(tf, values, obj, endpoint, deployment=True)
    except AuthenticationFailure:
        return "blocked"
    assertions = {
        "model-key-binding": {
            "status": "passed" if binding == "role-reference-verified" else "blocked",
            "binding": binding,
        }
    }
    assertions["denies-unauthorized"] = {
        "status": "passed",
        "http": denial["http"],
        "request_id": denial["request_id"],
    }
    for name, row, auth, accepted in (
        ("endpoint-reachable", {"method": "GET", "path": "/healthz"}, key, (200,)),
    ):
        try:
            status, body, rid = invoke(endpoint, row, auth)
            passed = status in accepted and (
                name != "endpoint-reachable"
                or isinstance(body, dict)
                and body.get("status") == "ok"
            )
            assertions[name] = {
                "status": "passed" if passed else "failed",
                "http": status,
                "request_id": rid,
            }
            if (
                name == "denies-unauthorized" and status == 403
            ):  # denied by another layer, not KeyAuth
                assertions[name].update(
                    status="blocked", code="S02_DENIAL_LAYER_MISMATCH"
                )
        except (OSError, ValueError):
            assertions[name] = {"status": "blocked", "code": "REQUEST_FAILED"}
    business = verify_demo(endpoint, key, progress=emit)
    assertions["demo.business-model-tool"] = business
    trace = {"status": "not-verified", "code": "OPTIONAL_TRACE_NOT_REQUESTED"}
    if require_trace:
        first = business["cases"][0]
        try:
            trace = cloud.trace(
                first["trace_id"], first["observed_at"], values["runtime_id"]
            )
        except Blocked as exc:
            trace = {"status": "blocked", "code": str(exc)}
        assertions["telemetry.trace-queryable"] = trace
    lap("business-verification")
    try:
        drift = tf.plan("drift", cloud)
        assertions["terraform.reapply-no-change"] = {
            "status": "passed",
            "plan_sha256": drift["plan_sha256"],
            "changes": len(drift["changes"]),
            "scope": drift.get("scope", "unknown"),
        }
    except Blocked as exc:
        assertions["terraform.reapply-no-change"] = {
            "status": "blocked",
            "code": str(exc),
        }
    lap("convergence")
    status = (
        "failed"
        if any(value["status"] == "failed" for value in assertions.values())
        else "blocked"
        if any(value["status"] != "passed" for value in assertions.values())
        else "passed"
    )
    receipt = {
        "schema_version": 1,
        "status": status,
        "scope": "s02_demo_deployment",
        "provisioned_by": "terraform",
        "application": "bundled-orders-demo",
        "runtime_id": values["runtime_id"],
        "endpoint": endpoint,
        "runtime_read_request_id": read_id,
        "model_key_binding": binding,
        **deployment_binding(tf, values, obj),
        "source_sha256": source_digest(),
        "assertions": assertions,
        "trace": trace,
        "delivery_run": tf.config["delivery_run"],
        "unverified": [
            "customer-application-migration",
            "rollback",
            "audit-event",
            "approved-performance-threshold",
            "full-G2",
        ],
        "credential": "Runtime KeyAuth; read via authorized GetRuntime, never printed",
        "observed_at": int(time.time()),
    }
    if assertions["terraform.reapply-no-change"]["status"] == "passed":
        credential_scan.record(
            tf.run,
            receipt,
            tf.secrets,
            "S02",
            provider_schema=getattr(tf, "provider_schema", None),
        )
    # As in S01, only a passed deployment carries durations; a failed one was not ready.
    if timer is not None and status == "passed":
        receipt.update(timing_scope=timer.scope, stage_durations=list(timer.stages))
        if timer.scope == "fresh-deploy":
            save_first_timing(tf, receipt)
    save(tf.run / "deployment.json", receipt, tf.secrets)
    emit(
        "deployment",
        status=status,
        scope=receipt["scope"],
        endpoint=endpoint,
        receipt=str(tf.run / "deployment.json"),
    )
    return None if status == "passed" else "blocked"


LATER_PHASES = {"bootstrap": ("image", "runtime"), "image": ("runtime",), "runtime": ()}
DESTROY_RESIDUALS = (
    {
        "item": "CR image tags",
        "note": "a referenced CR repository keeps pushed tags; delete them manually if unwanted",
    },
    {
        "item": "Code Pipeline build runs and TOS build source objects",
        "note": "not deleted separately; a nonempty bucket or retained build history may need owner action",
    },
    {
        "item": "local image-receipts/ and plans/ in the run directory",
        "note": "private records, kept",
    },
)


def write_scope_draft(tf, cloud, phase, review):
    """Print an unconfirmed scope draft for the whole run; never an authorization, never fatal."""
    try:
        from engine.provision.scope_draft import (
            build_draft,
            render_summary,
            write_private,
        )

        sha = review["plan_sha256"]
        parsed = json.loads(
            tf.call(["show", "-json", str(tf.run / (phase + ".tfplan"))]).stdout
        )
        owned = owned_resources(tf.config)
        later = {
            address: ["create"]
            for later_phase in LATER_PHASES.get(phase, ())
            for address in sorted(PHASES[later_phase] & owned)
        }
        draft, summary = build_draft(
            {phase: parsed},
            scenario="s02",
            run_dir=str(tf.run),
            account_id=cloud.expected,
            region=tf.config["region"],
            plan_sha256={phase: sha},
            expected_later_actions=later or None,
        )
        path = tf.run / f"scope-draft-{sha[:12]}.json"
        text = render_summary(summary)
        if not path.exists():
            write_private(
                path, json.dumps(draft, indent=2, ensure_ascii=False).encode() + b"\n"
            )
            write_private(path.with_suffix(".summary.txt"), text.encode() + b"\n")
        print(text, file=sys.stderr)
        print(
            f"python3 deploy.py s02 --confirm-scope {path} --confirmed-by <姓名> "
            f"--out {tf.run / 'scope-authorization.json'}",
            file=sys.stderr,
            flush=True,
        )
    except Exception as exc:  # The per-plan approval path stays authoritative.
        print(
            f"scope draft not generated: {type(exc).__name__}",
            file=sys.stderr,
            flush=True,
        )


REPORT = "delivery-report.v1.json"
REPORT_SOURCES = {
    "s02_demo_deployment": "deployment.json",
    "s02_candidate_acceptance": "acceptance.json",
}


def _private_json(path):
    try:
        value = (
            None
            if path.is_symlink() or not path.is_file()
            else json.loads(path.read_text())
        )
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def wait_for_model_quota(directory, runtime_id):
    """Successive commands use the same Consumer; prior receipts record the last round."""
    if not runtime_id:
        return
    observed = []
    for name in ("deployment.json", "acceptance.json", "rollback.json"):
        record = _private_json(Path(directory) / name)
        if (
            record
            and record.get("runtime_id") == runtime_id
            and record.get("source_sha256") == source_digest()
            and type(record.get("observed_at")) is int
        ):
            observed.append(record["observed_at"])
    if not observed:
        return
    remaining = max(observed) + 61 - time.time()
    require(remaining <= 361, "S02_MODEL_QUOTA_TIMESTAMP_INVALID")
    deadline = time.monotonic() + max(0, remaining)
    while time.monotonic() < deadline:
        emit("quota_wait", phase="between-rounds")
        time.sleep(max(0, min(20, deadline - time.monotonic())))


def write_rollback_result(
    directory, targets, cleanup, results, snapshot, secrets, *, run_id=None
):
    current = [
        {
            "case": row["case"],
            "http": row["baseline"]["http"],
            "output": row["baseline"]["response"].get("output"),
            "tool_calls": row["baseline"]["response"].get("tool_calls"),
        }
        for row in results["cases"]
    ]
    code = (
        "ROLLBACK_BASELINE_MISMATCH"
        if results["mismatches"]
        else "ROLLBACK_BASELINE_SNAPSHOT_MISMATCH"
        if current != snapshot["cases"]
        else None
    )
    save(
        Path(directory) / "rollback.json",
        {
            "schema_version": 1,
            "status": "failed" if code else "passed",
            "code": code,
            "runtime_id": targets.get("runtime_id"),
            "cleanup": cleanup,
            "baseline_replay": results,
            "delivery_run": run_id,
            "revision": delivery_report.collect_revision(),
            "source_sha256": source_digest(),
            "observed_at": int(time.time()),
        },
        secrets,
    )
    return code


def report_receipts(directory, runtime_id, run_id=None):
    """Destroy and rollback receipts recorded for ``runtime_id``; another Runtime's are never merged."""
    found = {}
    for key, name in (
        ("destroy_receipt", "destroy-receipt.json"),
        ("rollback_receipt", "rollback.json"),
    ):
        value = _private_json(directory / name)
        if (
            isinstance(runtime_id, str)
            and runtime_id
            and value
            and value.get("runtime_id") == runtime_id
            and run_id
            and value.get("delivery_run") == run_id
            and (key != "destroy_receipt" or value.get("status") == "destroyed")
        ):
            found[key] = value
    return found


@contextmanager
def _report_lock(directory):
    # Serialize the report's read/merge/write transaction across CLI processes.
    descriptor = os.open(
        directory / ".delivery-report.lock",
        os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK,
        0o600,
    )
    with os.fdopen(descriptor, "r+b") as lock:
        info = os.fstat(lock.fileno())
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and not info.st_mode & 0o077,
            "S02_REPORT_LOCK_INVALID",
        )
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _write_report(directory, obj, run_id=None):
    from engine.verify.report_adapters import adapt_s02

    require(
        not run_id or not obj.get("delivery_run") or run_id == obj["delivery_run"],
        "S02_REPORT_RUN_MISMATCH",
    )
    run_id = run_id or obj.get("delivery_run")
    profile = directory / "profile.json"
    if not run_id and profile.is_file():
        run_id = (
            json.loads(profile.read_text()).get("terraform", {}).get("delivery_run")
        )
    with _report_lock(directory):
        receipts = report_receipts(directory, obj.get("runtime_id"), run_id)
        delivery_report.write_report(
            directory / REPORT, adapt_s02(obj, run_id=run_id, **receipts)
        )


def write_unified_report(directory, scope, started, code=None, run_id=None):
    """Additional delivery-report/v1 from the original receipt; failures never change the exit code."""
    try:
        directory = Path(directory).resolve()
        source = directory / REPORT_SOURCES[scope]
        if (
            source.is_file()
            and not source.is_symlink()
            and source.stat().st_mtime >= started
        ):
            obj = json.loads(source.read_text())
        else:  # No receipt from this run: every check is blocked by the stop code.
            entry = {
                "status": "blocked",
                "code": code or "RUN_STOPPED_BEFORE_VERIFICATION",
            }
            names = (
                ("endpoint-reachable", "denies-unauthorized")
                if scope == "s02_demo_deployment"
                else ("agent.endpoint-reachable", "access.denies-unauthorized")
            )
            obj = {
                "schema_version": 1,
                "status": "blocked",
                "scope": scope,
                "provisioned_by": "terraform",
                "assertions": {
                    **{name: dict(entry) for name in names},
                    "terraform.reapply-no-change": dict(entry),
                },
                "trace": dict(entry),
            }
        _write_report(directory, obj, run_id=run_id)
    except Exception as exc:
        print(
            f"unified report not written: {type(exc).__name__}",
            file=sys.stderr,
            flush=True,
        )


def merge_unified_report(directory, action, run_id=None):
    """After destroy/rollback, re-map the receipt behind the current report with the new receipt.

    The report's earlier facts (E01, E02, E14, ...) come from the same receipt again; the destroy
    (E07) or rollback receipt is added only when it belongs to that report's Runtime. Otherwise the
    report is left untouched, so a cleanup run never supersedes it with fewer facts.
    """
    try:
        from engine.verify.report import loads_report, write_report
        from engine.verify.report_adapters import (
            adapt_s02,
            bound_source,
            merge_evidence,
        )

        directory = Path(directory).resolve()
        path = directory / REPORT
        with _report_lock(directory):
            if path.is_symlink() or not path.is_file():
                return
            current = loads_report(path.read_text())
            scope = current["source"].get("scope")
            obj = (
                _private_json(directory / REPORT_SOURCES[scope])
                if scope in REPORT_SOURCES
                else None
            )
            if (
                not obj
                or not bound_source(current, obj, "S02")
                or (run_id and run_id != current["run_id"])
            ):
                return
            key = "destroy_receipt" if action == "destroy" else "rollback_receipt"
            receipts = report_receipts(directory, obj["runtime_id"], current["run_id"])
            if key in receipts:
                refreshed = adapt_s02(
                    obj, run_id=current["run_id"], **{key: receipts[key]}
                )
                merged = merge_evidence(current, refreshed, action)
                if merged:
                    write_report(path, merged)
    except Exception as exc:
        print(
            f"unified report not merged: {type(exc).__name__}",
            file=sys.stderr,
            flush=True,
        )


INBOUND_AUTH_REF_FILE = "cleanup-inbound-auth-references.json"


def _load_inbound_auth_ref(run_dir, runtime_id):
    path = Path(run_dir) / INBOUND_AUTH_REF_FILE
    if path.is_symlink():
        raise Blocked("S02_INBOUND_AUTH_REFERENCE_INVALID")
    if not path.exists():
        return None
    try:
        info = path.stat()
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and not info.st_mode & 0o077,
            "S02_INBOUND_AUTH_REFERENCE_INVALID",
        )
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        raise Blocked("S02_INBOUND_AUTH_REFERENCE_INVALID") from None
    if not isinstance(data, dict) or data.get("runtime_id") != runtime_id:
        return None
    return data


def _capture_inbound_auth_ref(run_dir, cloud, runtime_id, secrets=()):
    if (
        not isinstance(runtime_id, str)
        or not runtime_id
        or getattr(cloud, "api", None) is None
    ):
        return None
    existing = _load_inbound_auth_ref(run_dir, runtime_id)
    if existing and existing.get("inbound_auth_config_ids"):
        return existing
    from engine.verify.cleanup_readback import discover_runtime_inbound_auth_ids

    found = discover_runtime_inbound_auth_ids(cloud, runtime_id)
    payload = {
        "schema_version": 1,
        "runtime_id": runtime_id,
        "inbound_auth_config_ids": list(found) if isinstance(found, list) else [],
        "capture_failed": found is None,
    }
    save(Path(run_dir) / INBOUND_AUTH_REF_FILE, payload, secrets)
    return payload


class DestroyRoot:
    """engine.provision.destroy adapter for the S02 root: targeted saved destroy plans only."""

    def __init__(self, tf, cloud):
        self.tf, self.cloud = tf, cloud
        self.deleted_at = None

    def plan_destroy(self, targets):
        tf = self.tf
        require(tf.state.exists(), "DESTROY_REQUIRES_EXISTING_DELIVERY")
        self.cloud.account()
        plan = tf.run / "entry-destroy.tfplan"
        tf.call(
            [
                "plan",
                "-destroy",
                "-input=false",
                "-no-color",
                "-lock-timeout=30s",
                f"-state={tf.state}",
                f"-var-file={tf.variables}",
                f"-out={plan}",
                *(f"-target={address}" for address in targets),
            ]
        )
        scan(plan, tf.secrets)
        return plan, json.loads(tf.call(["show", "-json", str(plan)]).stdout)

    def apply(self, plan):
        self.cloud.account()
        outputs = self.tf.outputs() if self.tf.state.exists() else {}
        _capture_inbound_auth_ref(
            self.tf.run,
            self.cloud,
            outputs.get("runtime_id"),
            getattr(self.tf, "secrets", ()),
        )
        self.tf.call(
            [
                "apply",
                "-input=false",
                "-no-color",
                "-lock-timeout=30s",
                f"-state={self.tf.state}",
                str(plan),
            ]
        )
        self.deleted_at = time.time()


def referenced_labels(config):
    """Read-only references that Cloud.cleanup proves are still present after destroy."""
    from customer_migration import image_reference

    image = config.get("runtime_image_build") or image_reference(config)
    labels = ["reference.model-route"]
    if config.get("consumer_reference"):
        labels.append("reference.consumer")
    if config.get("runtime_gateway_id"):
        labels.append("reference.runtime-gateway")
    if not config.get("runtime_role_create"):
        labels.append("reference.runtime-role")
    if image.get("existing_registry"):
        labels.append("reference.cr-registry")
        if image.get("existing_namespace"):
            labels.append("reference.cr-namespace")
    if not config.get("runtime_image_build"):
        labels.append("reference.cr-repository-image")
    return labels


def rollback_cleanup(tf, cloud, targets):
    if model_provider_delete_attempted(tf, cloud.expected):
        return cloud.cleanup(targets, skip_model_route=True)
    return cloud.cleanup(targets)


def destroy_delivery(
    tf,
    cloud,
    args,
    addresses,
    *,
    root=None,
    wait_key_cache_ttl=True,
    clock=time.time,
    sleep=time.sleep,
):
    """Customer destroy: engine.provision.destroy orchestration with S02 ownership and readback."""
    from engine.provision import destroy as engine_destroy
    from engine.provision.authorization import (
        finish_attempt as finish,
        scope_authorization,
    )

    include = getattr(args, "include_dependencies", False)
    confirmed = getattr(args, "yes", False) is True
    state = set(addresses)
    managed = {address for address in state if not address.startswith("data.")}
    outputs = tf.outputs() if tf.state.exists() else {}
    active_root = root or DestroyRoot(tf, cloud)
    stages = dependency_stages(tf, cloud, args, include=include)
    deps = {
        stage["name"]: stage["terraform"] for stage in stages if "terraform" in stage
    }
    owned_route = MODEL in deps
    route_delete_attempted = model_provider_delete_attempted(tf, cloud.expected)
    main_created = managed & owned_resources(tf.config)
    require(
        not deps or managed == main_created, "S02_DEPENDENCY_MAIN_CLEANUP_UNVERIFIED"
    )
    prior_main = list(destroy_attempts(tf, "s02")) if deps else []
    targets_path = tf.run / "cleanup-targets.json"
    previous_targets = (
        _private_json(targets_path)
        if prior_main or (not managed and route_delete_attempted)
        else None
    )
    if prior_main:
        previously_targeted = {a for record in prior_main for a in record["delete"]}
        missing_targets = previously_targeted - managed
        if missing_targets:
            require(
                previous_targets
                and isinstance(previous_targets.get("owned"), list)
                and missing_targets
                <= set(previous_targets["owned"])
                <= owned_resources(tf.config)
                and previous_targets.get("source_sha256") == source_digest()
                and outputs.get("runtime_id")
                in (None, previous_targets.get("runtime_id")),
                "S02_DEPENDENCY_MAIN_CLEANUP_UNVERIFIED",
            )
    main_refs = referenced_labels(tf.config)
    if owned_route or route_delete_attempted:
        main_refs.remove("reference.model-route")
    stages.append(
        {
            "name": "s02",
            "terraform": active_root,
            "created": sorted(main_created),
            "referenced": main_refs,
            "protected": [],
            "declared": sorted(managed & OWNED),
        }
    )
    authorize = None
    authorization = (
        None if confirmed else scope_authorization(tf, cloud.expected, "s02")
    )
    if authorization and any(
        "delete" in verbs for verbs in authorization.scope["resource_actions"].values()
    ):
        auth_by_stage = {"s02": authorization}
        for name, dependency in deps.items():
            auth = scope_authorization(dependency.tf, cloud.expected, "s02")
            require(
                auth is not None
                and auth.sha == authorization.sha
                and all(
                    "delete" in auth.scope["resource_actions"].get(a, [])
                    for a in dependency.managed
                ),
                "SCOPE_AUTHORIZATION_PLAN_OUTSIDE_SCOPE",
            )
            auth_by_stage[name] = auth

        def authorize(name, parsed, sha):
            phase = "destroy" if name == "s02" else "destroy-" + name
            return auth_by_stage[name].consume(parsed, sha, phase)

    probes = {}

    def read_main(deleted, referenced):
        inbound_ref = _load_inbound_auth_ref(tf.run, outputs.get("runtime_id")) or {}
        targets = {
            "owned": list(deleted),
            "runtime_id": outputs.get("runtime_id"),
            "consumer_reference": outputs.get("consumer_reference"),
            **(
                {"inbound_auth_config_ids": inbound_ref["inbound_auth_config_ids"]}
                if inbound_ref.get("inbound_auth_config_ids")
                else {}
            ),
            **(
                {"inbound_auth_capture_failed": True}
                if inbound_ref.get("capture_failed")
                else {}
            ),
        }
        if previous_targets and (prior_main or not managed):
            # Preserve the original identifiers when the main outputs have been removed.
            require(
                isinstance(previous_targets.get("owned"), list)
                and set(previous_targets["owned"]) <= owned_resources(tf.config)
                and previous_targets.get("source_sha256") == source_digest()
                and outputs.get("runtime_id")
                in (None, previous_targets.get("runtime_id")),
                "S02_CLEANUP_TARGETS_INVALID",
            )
            targets = {
                **targets,
                **previous_targets,
                "owned": sorted(set(deleted) | set(previous_targets["owned"])),
            }
        # Same record as the phase destroy plan writes, so `rollback` can re-verify this cleanup.
        save(targets_path, dict(targets, source_sha256=source_digest()), tf.secrets)
        deleted_at = getattr(active_root, "deleted_at", None)
        if isinstance(cloud, Cloud):
            # Before the first dependency Apply we can still verify the route as part of main cleanup.
            result = cloud.cleanup(
                targets,
                deleted_at=deleted_at,
                wait_key_cache_ttl=wait_key_cache_ttl,
                clock=clock,
                sleep=sleep,
                **({"skip_model_route": True} if route_delete_attempted else {}),
            )
        else:
            result = cloud.cleanup(targets)
        probes["cleanup"] = result
        probe_rows = (
            result.get("probes")
            if isinstance(result, dict)
            else (result if isinstance(result, list) else [])
        )
        remaining = (
            set(
                tf.call(["state", "list", f"-state={tf.state}"])
                .stdout.decode()
                .splitlines()
            )
            if tf.state.exists()
            else set()
        )
        states = {
            address: "present" if address in remaining else "absent"
            for address in targets["owned"]
        }
        key_address = "volcenginecc_agentkit_gateway_consumer_api_key.s02[0]"
        if states.get(key_address) == "absent":
            key_probe = next(
                (
                    r
                    for r in probe_rows
                    if isinstance(r, dict) and r.get("resource") == "Consumer API Key"
                ),
                None,
            )
            if key_probe is not None:
                key_ev = {
                    "consumer_api_key_id": key_probe.get("consumer_api_key_id"),
                    "operation": key_probe.get("operation", "GetGatewayConsumerApiKey"),
                    "http": key_probe.get("http"),
                    "code": key_probe.get("api_code"),
                    "request_id": key_probe.get("request_id"),
                    "observed_at": key_probe.get("observed_at"),
                    "revoked": key_probe.get("revoked"),
                    "data_plane_cache_ttl_seconds": key_probe.get(
                        "data_plane_cache_ttl_seconds", 30
                    ),
                }
                for opt in ("elapsed_seconds", "cache_window_elapsed"):
                    if opt in key_probe and key_probe[opt] is not None:
                        key_ev[opt] = key_probe[opt]
                states[key_address] = {"state": "absent", "evidence": key_ev}
        if states.get(RUNTIME) == "absent":
            inbound_probe = next(
                (
                    r
                    for r in probe_rows
                    if isinstance(r, dict)
                    and r.get("resource") == "Runtime inbound API Key"
                ),
                None,
            )
            if inbound_probe is not None:
                states[RUNTIME] = {
                    "state": "absent",
                    "evidence": {
                        k: v
                        for k, v in inbound_probe.items()
                        if k not in ("resource", "absent")
                    },
                }
        states.update({label: "present" for label in referenced})
        return states

    main_states = None

    def check_main_before_dependencies():
        nonlocal main_states
        if main_states is None:
            main_states = read_main(sorted(main_created), main_refs)
            require(
                all(
                    item == "absent"
                    or isinstance(item, dict)
                    and item.get("state") == "absent"
                    for a, item in main_states.items()
                    if a in OWNED
                ),
                "S02_DEPENDENCY_MAIN_CLEANUP_UNVERIFIED",
            )

    if confirmed or authorize:
        for dependency in deps.values():
            dependency.before_plan = check_main_before_dependencies

    def readback(deleted, referenced):
        states = (
            dict(main_states)
            if main_states is not None
            else read_main(sorted(set(deleted) & OWNED), main_refs)
        )
        for dependency in deps.values():
            states.update(dependency.readback(deleted, referenced))
        return states

    directory = tf.run / "destroy-receipts"
    require(not directory.is_symlink(), "DESTROY_RECEIPT_DIRECTORY")
    directory.mkdir(mode=0o700, exist_ok=True)
    receipt = engine_destroy.run_destroy(
        stages,
        receipts_dir=directory,
        readback=readback,
        authorize=authorize,
        finish_attempt=finish,
        confirmed=confirmed,
        include_dependencies=include,
        residuals=DESTROY_RESIDUALS if tf.config.get("runtime_image_build") else (),
    )
    # runtime_id binds this receipt to the delivery report of the same Runtime (E07).
    receipt.update(
        scenario="s02",
        runtime_id=outputs.get("runtime_id")
        or (_private_json(targets_path) or {}).get("runtime_id"),
        cleanup_probes=probes.get("cleanup"),
        revision=delivery_report.collect_revision(),
        delivery_run=tf.config.get("delivery_run"),
        observed_at=int(time.time()),
    )
    path = tf.run / "destroy-receipt.json"
    require(not path.is_symlink(), "DESTROY_RECEIPT_SYMLINK")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump(receipt, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    print(receipt["summary"], file=sys.stderr, flush=True)
    emit(
        "destroy", status=receipt["status"], code=receipt.get("code"), receipt=str(path)
    )
    return "blocked" if receipt["status"] == engine_destroy.BLOCKED else None


def destroy_before_profile(args, directory):
    """Use proven dependency roots if the main delivery was never bound."""
    from types import SimpleNamespace
    from engine.provision import destroy as engine_destroy
    from engine.provision.authorization import finish_attempt, scope_authorization

    engine_destroy.require_unstarted_main(directory)
    require(
        isinstance(args.account_id, str)
        and re.fullmatch(r"[0-9]{5,20}", args.account_id)
        and isinstance(args.region, str)
        and re.fullmatch(r"[a-z]{2}-[a-z0-9]+(-[a-z0-9]+)*", args.region),
        "DEPENDENCY_CLEANUP_TARGET_REQUIRED",
    )
    config = {"region": args.region}
    env = dict(os.environ)
    cloud = Cloud(config, args.account_id, env)
    cloud.account()
    main = SimpleNamespace(
        run=directory,
        binary=args.provider_bin.resolve(),
        checksum=args.provider_sha256,
        config=config,
    )
    stages = dependency_stages(main, cloud, args, include=True, dependency_only=True)
    require(stages, "DEPENDENCY_CLEANUP_NOTHING_OWNED")
    roots = {stage["name"]: stage["terraform"] for stage in stages}
    authorize = None
    if not args.yes:
        authorizations = {
            name: scope_authorization(root.tf, args.account_id, "s02")
            for name, root in roots.items()
        }
        if any(
            auth
            and any(
                "delete" in verbs for verbs in auth.scope["resource_actions"].values()
            )
            for auth in authorizations.values()
        ):

            def authorize(name, parsed, sha):
                auth = authorizations[name]
                require(auth is not None, "SCOPE_AUTHORIZATION_REQUIRED")
                return auth.consume(parsed, sha, "destroy-" + name)

    def readback(deleted, referenced):
        return {
            key: value
            for root in roots.values()
            for key, value in root.readback(deleted, referenced).items()
        }

    ledger = directory / "destroy-receipts"
    require(not ledger.is_symlink(), "DESTROY_RECEIPT_DIRECTORY")
    ledger.mkdir(mode=0o700, exist_ok=True)
    receipt = engine_destroy.run_destroy(
        stages,
        receipts_dir=ledger,
        readback=readback,
        authorize=authorize,
        finish_attempt=finish_attempt,
        confirmed=args.yes,
        include_dependencies=True,
        residuals=DESTROY_RESIDUALS,
    )
    receipt.update(
        scenario="s02", scope="dependencies-only", observed_at=int(time.time())
    )
    path = directory / "destroy-receipt.json"
    require(not path.is_symlink(), "DESTROY_RECEIPT_SYMLINK")
    save(path, receipt, [env.get(name) for name in CREDENTIALS])
    emit(
        "destroy", status=receipt["status"], code=receipt.get("code"), receipt=str(path)
    )
    return "blocked" if receipt["status"] == engine_destroy.BLOCKED else None


def plan_approvals(values):
    approvals = {}
    for value in values or []:
        phase, separator, sha = value.partition("=")
        require(
            separator
            and phase in ("build-dependencies", "bootstrap", "image", "runtime")
            and len(sha) == 64
            and all(char in "0123456789abcdef" for char in sha)
            and phase not in approvals,
            "DEPLOY_PLAN_APPROVAL_INVALID",
        )
        approvals[phase] = sha
    return approvals


def prepare_cloud_build(tf, cloud):
    """Fail before paid resource creation; CLI must use frozen existing build parents."""
    if not tf.config.get("runtime_image_build"):
        deployment = tf.config["runtime_deployment"]
        cloud.image(
            deployment["image"],
            deployment["image"].rsplit(":", 1)[0]
            + "@"
            + deployment["expected_image_digest"],
        )
        return
    from engine.build.cloud_build import BuildBlocked, check_dependencies, install

    image = tf.config["runtime_image_build"]
    require(
        all(image.get(k) for k in ("tos_bucket", "cp_workspace_id", "cp_pipeline_id")),
        "S02_CLOUD_BUILD_REFERENCES_REQUIRED_NEW_PROFILE",
    )
    try:
        check_dependencies(cloud.api, tf.config["region"], tf.env, image)
        install(tf.run / "tools")
    except BuildBlocked as exc:
        raise Blocked(str(exc)) from None


def verify_published_image(tf, cloud, values):
    """Targeted image Apply can expose only the tag until the Runtime phase."""
    tag = values.get("runtime_image_tag")
    require(isinstance(tag, str) and tag, "PUBLISHED_IMAGE_REFERENCE_INVALID")
    out = subprocess.run(
        [sys.executable, str(CASE / "terraform/image_artifact.py"), "resolve"],
        input=json.dumps({"tag": tag}).encode(),
        capture_output=True,
        env=tf.env,
    )
    require(out.returncode == 0, "IMAGE_MANIFEST_READ_FAILED")
    try:
        resolved = json.loads(out.stdout)
    except (ValueError, TypeError):
        raise Blocked("PUBLISHED_IMAGE_REFERENCE_INVALID") from None
    require(
        isinstance(resolved, dict)
        and resolved.get("tag") == tag
        and isinstance(resolved.get("image"), str),
        "PUBLISHED_IMAGE_REFERENCE_INVALID",
    )
    require(
        values.get("runtime_image_digest") in (None, resolved["image"]),
        "CR_TAG_DIGEST_OR_PLATFORM_MISMATCH",
    )
    cloud.image(tag, resolved["image"])


def verify_built_runtime_plan(plan, published, cloud):
    """Bind the saved Runtime plan to the built tag and recheck the sealed digest in CR."""
    outputs = (plan.get("planned_values") or {}).get("outputs") or {}
    tag = (outputs.get("runtime_image_tag") or {}).get("value")
    image = (outputs.get("runtime_image_digest") or {}).get("value")
    changes = [
        row["change"] for row in plan["resource_changes"] if row["address"] == RUNTIME
    ]
    require(len(changes) == 1, "RUNTIME_IMAGE_PLAN_MISMATCH")
    change = changes[0]
    artifact = change.get("after") or {}
    require(
        isinstance(tag, str)
        and tag
        and tag == published.get("runtime_image_tag")
        and change["actions"] == ["create"]
        and artifact.get("artifact_type") == "image"
        and artifact.get("artifact_url") == tag
        and isinstance(image, str)
        and re.fullmatch(
            re.escape(tag.rsplit(":", 1)[0]) + r"@sha256:[0-9a-f]{64}", image
        ),
        "RUNTIME_IMAGE_PLAN_MISMATCH",
    )
    require(
        published.get("runtime_image_digest") in (None, image),
        "CR_TAG_DIGEST_OR_PLATFORM_MISMATCH",
    )
    cloud.image(tag, image)


def deploy(tf, cloud, args, timer=None):
    require(not args.phase and not args.approval_sha256, "DEPLOY_USES_PLAN_APPROVAL")
    approvals = plan_approvals(getattr(args, "plan_approval", []))
    applied = {}
    lap = timer.finish if timer is not None else (lambda name: None)

    def apply_phase(phase):
        path = tf.run / (phase + "-review.json")
        review = json.loads(path.read_text()) if path.exists() else None
        require(
            not review
            or review["status"]
            not in {"executing", "interrupted_requires_reconciliation"},
            "APPLY_OUTCOME_UNKNOWN",
        )
        if review and review["status"] == "awaiting_specific_plan_approval":
            current = (
                review.get("implementation_sha256") == implementation_digest()
                and review.get("provider_sha256") == tf.checksum
                and review.get("input_sha256") == (tf.run / "input.sha256").read_text()
            )
            if not current:
                require(phase not in approvals, "APPROVED_INPUT_CHANGED")
                review = None
        # Reuse only a pending saved plan. Applied/failed plans are never replayed.
        if not review or review["status"] != "awaiting_specific_plan_approval":
            review = tf.plan(phase, cloud)
        if review["changes"]:
            sha = approvals.get(phase)
            if sha is None and tf.authorization is None:
                emit(
                    "blocked",
                    code="SCOPE_AUTHORIZATION_REQUIRED",
                    phase=phase,
                    plan_sha256=review["plan_sha256"],
                    review=str(path),
                )
                write_scope_draft(tf, cloud, phase, review)
                return False
            tf.apply_saved(phase, sha, cloud)
            applied[phase] = review["changes"]
        return True

    prepare_cloud_build(tf, cloud)
    if not apply_phase("bootstrap"):
        return "blocked"
    cloud.preflight()
    cloud.require_model_key_permission()
    values = tf.outputs()
    model_key = cloud.consumer(**values["consumer_reference"])
    tf.secrets.append(
        model_key
    )  # Only for evidence scanning and comparison, never Terraform input.
    lap("bootstrap")
    for phase in (
        ("runtime",)
        if tf.config.get("runtime_deployment", {}).get("image")
        else ("image", "runtime")
    ):
        if not apply_phase(phase):
            return "blocked"
        values = tf.outputs()
        if phase == "image":
            verify_published_image(tf, cloud, values)
        elif phase == "runtime":
            _, inbound_key, read_id, binding = cloud.runtime(values, model_key)
            tf.secrets.append(inbound_key)
            emit("runtime_verified", model_key_binding=binding, request_id=read_id)
            # Only this invocation creating the Runtime from an untouched run directory is a first deployment.
            if (
                timer is not None
                and timer.fresh
                and RUNTIME in applied.get("runtime", ())
            ):
                timer.scope = "fresh-deploy"
        lap(phase)
    if tf.config.get("runtime_deployment", {}).get("image"):
        return verify_customer(tf, cloud, args, model_key, timer)
    return verify_deployment(
        tf, cloud, model_key, getattr(args, "require_trace", False), timer=timer
    )


def run(args):
    if args.action == "report":
        directory = private_directory(args.run_dir)
        receipt = _private_json(directory / "acceptance.json")
        require(
            receipt is not None and receipt.get("scope") == "s02_candidate_acceptance",
            "S02_MIGRATION_ACCEPTANCE_REQUIRED",
        )
        require(receipt.get("revision") is not None, "S02_MIGRATION_REVISION_REQUIRED")
        _write_report(directory, receipt)
        emit("report", receipt=str(directory / REPORT))
        return None
    budget = getattr(args, "budget_cny", None)
    quota = getattr(args, "token_quota", None)
    require(budget is None or 0 < budget < float("inf"), "BUDGET_INVALID")
    require(
        quota is None or type(quota) is int and quota > 0, "MODEL_TOKEN_QUOTA_INVALID"
    )
    if args.action in ("deploy", "apply"):
        from engine.provision.authorization import check_launch_scope_selection

        check_launch_scope_selection(args, "s02")
    timer = StageTimer("verify" if args.action == "verify" else "deploy-rerun")
    if args.action == "prepare-dependencies":
        require(args.config is None, "DEPENDENCY_PREPARATION_USES_ACCOUNT_REGION")
        report = prepare_dependencies(args)
        emit(
            "dependencies",
            status=report["status"],
            report=str(private_directory(args.run_dir) / "dependencies.json"),
        )
        if report["status"] == "blocked":
            return "blocked"
        if report["status"] == "needs-dependency-creation":
            return
    require(
        args.provider_bin is not None and args.provider_sha256,
        "PROVIDER_OVERRIDE_PAIR_REQUIRED",
    )
    if args.action in {"deploy", "check", "preflight"} and not args.config:
        if discover_config(args):
            return
    if args.action in ("verify", "destroy") and not args.config:
        directory = private_directory(args.run_dir)
        args.config = directory / "profile.json"
        if (
            args.action == "destroy"
            and not args.config.is_file()
            and getattr(args, "include_dependencies", False)
        ):
            return destroy_before_profile(args, directory)
        require(args.config.is_file(), "CONFIG_REQUIRED")
    require(args.config is not None, "CONFIG_REQUIRED")
    obj = read_s02_config(args.config)
    require(
        quota in (None, obj["terraform"]["model_token_quota"]["value"]),
        "RUN_INPUT_CHANGED",
    )
    require(
        getattr(args, "account_id", None) in (None, obj["expected_account_id"])
        and getattr(args, "region", None) in (None, obj["terraform"]["region"])
        and getattr(args, "runtime_gateway_id", None)
        in (None, obj["terraform"].get("runtime_gateway_id")),
        "CONFIG_TARGET_MISMATCH",
    )
    cfg = obj["terraform"]
    image = cfg.get("runtime_image_build")
    explicit_image, explicit_digest = (
        getattr(args, "image", None),
        getattr(args, "expected_image_digest", None),
    )
    if explicit_image is not None or explicit_digest is not None:
        require(
            explicit_image is not None and explicit_digest is not None,
            "S02_IMAGE_PAIR_REQUIRED",
        )
        require(
            not image
            and explicit_image == cfg["runtime_deployment"].get("image")
            and explicit_digest
            == cfg["runtime_deployment"].get("expected_image_digest"),
            "RUN_INPUT_CHANGED",
        )
    if image:
        validate_image(image)
        require(
            set(cfg["runtime_deployment"]) == {"role_name", "inbound_key_name"},
            "S02_SOURCE_BUILD_ONLY",
        )
    else:
        require(
            not any(
                getattr(args, key, None)
                for key in (
                    "tos_bucket",
                    "cp_workspace_id",
                    "cp_pipeline_id",
                    "registry",
                    "namespace",
                )
            ),
            "S02_CUSTOMER_IMAGE_BUILD_OPTIONS_FORBIDDEN",
        )
        require(
            getattr(args, "image", None) in (None, cfg["runtime_deployment"]["image"])
            and getattr(args, "expected_image_digest", None)
            in (None, cfg["runtime_deployment"]["expected_image_digest"]),
            "RUN_INPUT_CHANGED",
        )
    directory = private_directory(args.run_dir)
    if args.action not in ("rollback", "destroy") and args.phase != "destroy":
        from engine.provision.model_dependencies import require_preview_route

        require_preview_route(directory, cfg["model_route"])
    bound = digest(json.dumps(obj, sort_keys=True).encode())
    marker = directory / "input.sha256"
    if not marker.exists():
        require(
            not (directory / "terraform.tfstate").exists(), "UNBOUND_EXISTING_STATE"
        )
        marker.write_text(bound)
    require(marker.read_text() == bound, "RUN_INPUT_CHANGED")
    args.bound_delivery_run = cfg["delivery_run"]
    tf = Terraform(
        directory,
        args.provider_bin.resolve(),
        args.provider_sha256,
        cfg,
        args.terraform,
    )
    tf.profile = obj
    tf.budget_cny = budget
    tf.env["S02_EXPECTED_ACCOUNT_ID"] = obj["expected_account_id"]
    from engine.provision.authorization import scope_authorization

    tf.authorization = (
        scope_authorization(tf, obj["expected_account_id"], "s02")
        if args.action in ("deploy", "apply")
        else None
    )
    if getattr(args, "authorization", None):
        require(tf.authorization is None, "AUTHORIZATION_MODES_CONFLICT")
        require(
            obj["environment"] == "validation",
            "CUSTOMER_REQUIRES_SPECIFIC_PLAN_APPROVAL",
        )
        tf.authorization = StandingAuthorization(
            args.authorization, tf, obj["expected_account_id"], "s02"
        )
    tf.init()
    addresses = []
    if tf.state.exists():
        addresses = (
            tf.call(["state", "list", f"-state={tf.state}"])
            .stdout.decode()
            .splitlines()
        )
        check_identity_state(addresses, case="s02")
        require(
            all(
                address.startswith("data.") or address in OWNED for address in addresses
            ),
            "S02_UNEXPECTED_MANAGED_RESOURCE",
        )
    timer.fresh = args.action == "deploy" and (
        untouched_run(directory, addresses)
        or cleaned_run(directory, addresses, tf.authorization)
    )
    if args.action == "check":
        return
    cloud = Cloud(cfg, obj["expected_account_id"], tf.env)
    cloud.account()
    cleanup_only = args.phase == "destroy" or args.action in ("rollback", "destroy")
    skip_model_route = (
        cleanup_only
        and model_provider_delete_attempted(tf, cloud.expected)
        or args.action == "destroy"
        and getattr(args, "include_dependencies", False)
        and owned_model_route(tf, cloud.expected)
    )
    cloud.preflight(
        skip_role=cleanup_only
        or (cfg.get("runtime_role_create", False) and ROLE not in addresses)
        or bool(cfg.get("runtime_role_policy_document")),
        **({"skip_model_route": True} if skip_model_route else {}),
        **(
            {"skip_gateway_check": True}
            if cleanup_only and cfg.get("runtime_gateway_id")
            else {}
        ),
    )
    if not cleanup_only and not cfg.get("runtime_role_create", False):
        from engine.provision.role_permissions import check_before_bootstrap

        check_before_bootstrap(cloud, cfg)
        cloud.require_model_key_permission()
    environment = dict(
        MODEL_AGENT_PROVIDER="openai",
        MODEL_AGENT_NAME=cfg["model_route"]["model_name"],
        MODEL_AGENT_API_BASE=cfg["model_route"]["api_base_url"],
    )
    inventory = (
        dependency_inventory(
            {
                "source_sha256": source_digest(),
                "environment": environment,
                "egress": [cfg["model_route"]["api_base_url"]],
            }
        )
        if image
        else {
            "schema_version": 1,
            "status": "passed",
            "source": "customer-image-reference",
            "image": cfg["runtime_deployment"]["image"],
            "image_digest": cfg["runtime_deployment"]["expected_image_digest"],
            "application": obj["application"],
            "build": "not_applicable",
        }
    )
    if args.action != "preflight":
        save(directory / "preflight.json", inventory, tf.secrets)
    require(inventory["status"] == "passed", "S02_DEPENDENCY_UNKNOWN")
    if image and not cleanup_only:
        framework = evaluate_inventory(inventory)
        require(
            framework["status"] == "passed",
            framework.get("code", "FRAMEWORK_SCOPE_INVALID"),
        )
    cloud.runtime_ownership(
        tf.outputs().get("runtime_id") if RUNTIME in addresses else None
    )  # outputs outlive a targeted destroy
    if args.action == "destroy":
        return destroy_delivery(tf, cloud, args, addresses)
    if args.action == "prepare-dependencies":
        prepare_cloud_build(tf, cloud)
        review = tf.plan("bootstrap", cloud)
        report.update(
            status="awaiting_specific_plan_approval"
            if review["changes"]
            else "no_changes",
            plan_sha256=review["plan_sha256"],
            provider_sha256=tf.checksum,
            implementation_sha256=implementation_digest(),
            review=str(directory / "bootstrap-review.json"),
            tools={
                "terraform": "verified",
                "provider": "schema_verified",
                "agentkit_cli": "checksum_verified",
            },
            observed_at=int(time.time()),
        )
        save(directory / "dependencies.json", report, tf.secrets)
        emit(
            "dependencies_prepared",
            status=report["status"],
            profile=str(args.config),
            review=str(directory / "bootstrap-review.json"),
            plan_sha256=review["plan_sha256"],
        )
        return
    if args.action == "preflight":
        prepare_cloud_build(tf, cloud)
        inventory["readiness"] = readiness.summary(
            "s02",
            config=cfg,
            budget=budget is not None
            or bool(os.environ.get("AGENT_INFRA_DEPLOYMENT_AUTHORIZATION")),
        )
        save(directory / "preflight.json", inventory, tf.secrets)
        emit(
            "preflight",
            status="passed",
            source_sha256=source_digest(),
            readiness=inventory["readiness"],
        )
        return
    if args.action == "deploy":
        timer.finish("preflight")
        return deploy(tf, cloud, args, timer)
    if args.action == "rollback":
        if not image:
            return rollback_customer(tf, cloud, args)
        require(bool(args.baseline_endpoint), "BASELINE_ENDPOINT_REQUIRED")
        targets = json.loads((directory / "cleanup-targets.json").read_text())
        snapshot = json.loads((directory / "baseline-snapshot.json").read_text())
        require(
            targets["source_sha256"] == snapshot["source_sha256"] == source_digest(),
            "BASELINE_SOURCE_CHANGED",
        )
        cleanup = rollback_cleanup(tf, cloud, targets)
        baseline = endpoint_url(args.baseline_endpoint, local=True)
        require(baseline == snapshot["endpoint"], "ROLLBACK_BASELINE_ENDPOINT_CHANGED")
        key = os.environ.get("S02_BASELINE_INVOKE_AUTH")
        tf.secrets.append(key)
        wait_for_model_quota(directory, targets.get("runtime_id"))
        try:
            results = replay(
                baseline, baseline, baseline_key=key, candidate_key=key, progress=emit
            )
        except (OSError, ValueError):
            save(
                directory / "rollback.json",
                {
                    "schema_version": 1,
                    "status": "blocked",
                    "code": "ROLLBACK_BASELINE_REQUEST_FAILED",
                    "runtime_id": targets.get("runtime_id"),
                    "cleanup": cleanup,
                    "delivery_run": tf.config["delivery_run"],
                    "revision": delivery_report.collect_revision(),
                    "source_sha256": source_digest(),
                    "observed_at": int(time.time()),
                },
                tf.secrets,
            )
            raise Blocked("ROLLBACK_BASELINE_REQUEST_FAILED") from None
        code = write_rollback_result(
            directory,
            targets,
            cleanup,
            results,
            snapshot,
            tf.secrets,
            run_id=tf.config["delivery_run"],
        )
        if code:
            raise Blocked(code)
        emit("rollback", status="passed", receipt=str(directory / "rollback.json"))
        return
    require(bool(args.phase) or args.action == "verify", "PHASE_REQUIRED")
    if args.phase in {"runtime", "drift"} or args.action == "verify":
        cloud.preflight()
        cloud.require_model_key_permission()
        key = cloud.consumer(
            **(cfg.get("consumer_reference") or tf.outputs()["consumer_reference"])
        )
        tf.secrets.append(key)
    if args.phase in {"bootstrap", "image"}:
        prepare_cloud_build(tf, cloud)
    if args.action == "plan":
        tf.plan(args.phase, cloud)
    elif args.action == "apply":
        tf.apply_saved(args.phase, args.approval_sha256, cloud)
        values = tf.outputs()
        if args.phase == "bootstrap":
            cloud.preflight()
            cloud.require_model_key_permission()
            tf.secrets.append(cloud.consumer(**values["consumer_reference"]))
        elif args.phase == "image":
            verify_published_image(tf, cloud, values)
        elif args.phase == "runtime":
            _, inbound_key, read_id, binding = cloud.runtime(values, key)
            tf.secrets.append(inbound_key)
            emit("runtime_verified", model_key_binding=binding, request_id=read_id)
    elif args.action == "verify":
        if not image:
            return verify_customer(tf, cloud, args, key, timer)
        wait_for_model_quota(directory, tf.outputs().get("runtime_id"))
        if getattr(args, "verification_scope", "migration") == "deployment":
            timer.finish("preflight")
            return verify_deployment(
                tf, cloud, key, getattr(args, "require_trace", False), timer
            )
        return verify(tf, cloud, args, key)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action",
        choices=(
            "deploy",
            "check",
            "preflight",
            "prepare-dependencies",
            "plan",
            "apply",
            "verify",
            "rollback",
            "destroy",
            "report",
        ),
    )
    parser.add_argument("--phase", choices=tuple(PHASES))
    parser.add_argument(
        "--config",
        type=Path,
        help="private profile; deploy can discover it automatically",
    )
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--provider-bin", type=Path)
    parser.add_argument("--provider-sha256")
    parser.add_argument("--terraform", default="terraform")
    parser.add_argument("--approval-sha256")
    parser.add_argument(
        "--authorization",
        type=Path,
        help="private standing development/test authorization JSON",
    )
    parser.add_argument("--baseline-endpoint")
    parser.add_argument(
        "--image", help="customer CR image; requires a private customer profile"
    )
    parser.add_argument(
        "--expected-image-digest", help="expected sha256 OCI digest paired with --image"
    )
    parser.add_argument(
        "--verification-scope", choices=("migration", "deployment"), default="migration"
    )
    parser.add_argument("--require-trace", action="store_true")
    parser.add_argument(
        "--plan-approval", action="append", default=[], metavar="PHASE=SHA256"
    )
    parser.add_argument(
        "--budget-cny",
        type=float,
        help="review budget for newly created build dependencies",
    )
    parser.add_argument("--tos-bucket", help="optional existing build bucket")
    parser.add_argument("--cp-workspace-id", help="optional existing build workspace")
    parser.add_argument(
        "--cp-pipeline-id", help="optional existing reviewed build pipeline"
    )
    parser.add_argument(
        "--account-id", help="expected customer account for automatic discovery"
    )
    parser.add_argument("--region", help="approved region for automatic discovery")
    parser.add_argument("--delivery-run")
    parser.add_argument("--model-name")
    parser.add_argument("--gateway-id")
    parser.add_argument(
        "--runtime-gateway-id",
        help="existing exclusive Runtime Gateway with TLS access logs",
    )
    parser.add_argument("--model-provider-id")
    parser.add_argument("--registry")
    parser.add_argument("--namespace")
    parser.add_argument("--role-name")
    parser.add_argument(
        "--token-quota", type=int, help="per-minute model quota; defaults to 1000"
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="destroy: execute the reviewed destroy plan once",
    )
    parser.add_argument(
        "--include-dependencies",
        action="store_true",
        help="destroy: include owned build/model dependencies from this run",
    )
    args = parser.parse_args()
    os.umask(0o077)
    started, code = time.time(), None
    try:
        result = run(args)
        code = "DEPLOYMENT_NOT_COMPLETED" if result == "blocked" else None
        return 2 if result == "blocked" else 0
    except Blocked as exc:
        code = str(exc)
        if args.action != "preflight":
            emit("blocked", code=code)
    except Exception as exc:
        from traceback import extract_tb

        at = extract_tb(exc.__traceback__)[-1]
        code = "UNEXPECTED_ERROR"
        if args.action != "preflight":
            emit(
                "blocked",
                code=code,
                error_type=type(exc).__name__,
                location=f"{Path(at.filename).name}:{at.lineno}",
            )
    finally:
        if args.action == "preflight" and code:
            result = readiness.failure("s02", code)
            emit("blocked", status="blocked", code=code, readiness=result)
            try:
                save(
                    private_directory(args.run_dir) / "preflight.json",
                    {
                        "schema_version": 1,
                        "status": "blocked",
                        "code": code,
                        "readiness": result,
                    },
                    [],
                )
            except (Blocked, OSError):
                pass
        if args.action in ("deploy", "verify"):
            customer = bool(
                args.config
                and args.config.is_file()
                and not json.loads(args.config.read_text())
                .get("terraform", {})
                .get("runtime_image_build")
            )
            scope = (
                "s02_candidate_acceptance"
                if customer
                else "s02_demo_deployment"
                if args.action == "deploy" or args.verification_scope == "deployment"
                else "s02_candidate_acceptance"
            )
            write_unified_report(
                args.run_dir,
                scope,
                started,
                code,
                run_id=getattr(args, "bound_delivery_run", None),
            )
        elif args.action in ("destroy", "rollback"):
            merge_unified_report(
                args.run_dir,
                args.action,
                run_id=getattr(args, "bound_delivery_run", None),
            )
    return 1


if __name__ == "__main__":
    sys.exit(main())
