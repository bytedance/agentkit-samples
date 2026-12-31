"""Customer plan review, scope-authorized Apply and provisioning receipts shared by the deliveries."""

import json
import os
from pathlib import Path
import re
import tempfile
import time
import uuid

from engine.provision.cloud import Cloud, TIMEOUT, cloud_call
from engine.build.cloud_build import BuildBlocked
from engine.provision.discovery import DiscoveryCloud, page_items, private_directory
from engine.errors import Blocked, CREDENTIALS, digest, emit, require
from engine.source_files import engine_sources
from engine.provision.terraform import Terraform, inspect_plan, scan

REPO = Path(__file__).resolve().parents[2]
# Default case for callers that do not pass one (S01 shipped these phases first).
# New callers pass `case` explicitly; the default keeps existing digests unchanged.
S01_CASE = REPO / "samples/launch-new-basic"


class CustomerCloud(DiscoveryCloud):
    # DiscoveryCloud permits only list/get model actions; acceptance uses the base read adapter.
    agent = Cloud.agent

    def build_dependencies(self, args, *, preflight_only=False):
        try:
            from engine.provision.build_dependencies import ensure

            return ensure(args, self, scenario="s01", preflight_only=preflight_only)
        except BuildBlocked as exc:
            raise Blocked(str(exc)) from None
        except Blocked:
            raise
        except Exception:
            raise Blocked("S01_CLOUD_BUILD_DISCOVERY_FAILED") from None

    def model_routes(self, args):
        reader = DiscoveryCloud(
            self.config,
            self.expected,
            {name: os.environ.get(name) for name in CREDENTIALS},
        )
        return reader.model_routes(args)

    def image_targets(self, args, *, explicit_only=False):
        if explicit_only:
            require(
                not args.namespace or args.registry,
                "S01_NAMESPACE_REQUIRES_REGISTRY_REFERENCE",
            )
            if not args.registry:
                return dict(
                    registry="s01-" + uuid.uuid4().hex[:12],
                    namespace="demo",
                    existing_registry=False,
                    existing_namespace=False,
                    public_endpoint=True,
                )
            parents = self.image_parents(args, require_running=True)
            require(parents, "S01_SELECTED_CR_PARENT_NOT_FOUND")
            return dict(
                registry=parents[0]["registry"],
                namespace=args.namespace or "s01-" + uuid.uuid4().hex[:12],
                existing_registry=True,
                existing_namespace=bool(args.namespace),
            )
        import volcenginesdkcr as cr

        def registries(page, size):
            return cloud_call(
                "CR_LIST_REGISTRIES",
                self.cr.list_registries,
                cr.ListRegistriesRequest(page_number=page, page_size=size),
                **TIMEOUT,
            ).to_dict()

        candidates = page_items(registries, "items", "total_count")
        candidates = sorted(
            (
                r
                for r in candidates
                if isinstance(r.get("name"), str)
                and r["name"]
                and (not args.registry or r["name"] == args.registry)
            ),
            key=lambda r: r["name"],
        )
        require(not args.registry or candidates, "S01_SELECTED_REGISTRY_NOT_FOUND")
        if not candidates:
            require(not args.namespace, "S01_SELECTED_NAMESPACE_NOT_FOUND")
            return dict(
                registry="s01-" + uuid.uuid4().hex[:12],
                namespace="demo",
                existing_registry=False,
                existing_namespace=False,
                public_endpoint=True,
            )
        registry = candidates[0]["name"]

        def namespaces(page, size):
            return cloud_call(
                "CR_LIST_NAMESPACES",
                self.cr.list_namespaces,
                cr.ListNamespacesRequest(
                    registry=registry, page_number=page, page_size=size
                ),
                **TIMEOUT,
            ).to_dict()

        rows = page_items(namespaces, "items", "total_count")
        names = sorted(
            r["name"]
            for r in rows
            if isinstance(r.get("name"), str)
            and r["name"]
            and (not args.namespace or args.namespace == r["name"])
        )
        require(not args.namespace or names, "S01_SELECTED_NAMESPACE_NOT_FOUND")
        return dict(
            registry=registry,
            namespace=names[0] if names else "s01-" + uuid.uuid4().hex[:12],
            existing_registry=True,
            existing_namespace=bool(names),
        )


def implementation_digest(case=None):
    """Digest of the scenario case directory (default S01) plus the shared engine and modules."""
    from engine.bootstrap.provider_package import MANIFEST_PATH

    case = S01_CASE if case is None else Path(case)
    terraform, modules = case / "terraform", REPO / "modules"
    paths = [
        case / "deploy.py",
        *sorted((case / "delivery").glob("*.py")),
        *sorted(terraform.glob("*.tf")),
        terraform / ".terraform.lock.hcl",
        terraform / "image_artifact.py",
        *(sorted((case / "runtime").iterdir()) if (case / "runtime").is_dir() else []),
        *engine_sources(REPO),
        REPO / "engine/requirements.txt",
        modules / "cloud-pipeline.yaml",
        modules / "cloud-pipeline-parameters.json",
        # The Registry pin is already bound through the shared engine sources.
        *(
            [REPO / "docs" / MANIFEST_PATH.name]
            if MANIFEST_PATH.suffix == ".json"
            else []
        ),
        *sorted((modules / "build-dependencies").rglob("*")),
        *sorted((modules / "model-dependencies").rglob("*")),
    ]
    return digest(
        "\n".join(
            f"{p.relative_to(REPO)}:{digest(p.read_bytes())}"
            for p in paths
            if p.is_file() and not p.name.endswith(".disabled")
        ).encode()
    )


def save(path, obj, secrets):
    require(not path.is_symlink(), "RECEIPT_SYMLINK")
    raw = json.dumps(obj, indent=2, ensure_ascii=False).encode()
    require(
        not any(secret and secret.encode() in raw for secret in secrets),
        "SECRET_IN_RECEIPT",
    )
    path.write_bytes(raw + b"\n")


def provisioning_receipt(
    tf, *, record_phase=None, verify_outputs=True, output_match=None
):
    """Bind delivery evidence to approved outputs; never inspect or modify State."""
    path = tf.run / "provisioning.json"
    require(not path.is_symlink(), "PROVISIONING_RECEIPT_SYMLINK")
    binding = {
        "schema_version": 1,
        "account_sha256": digest(str(tf.expected_account_id).encode()),
        "input_sha256": digest(tf.variables.read_bytes()),
    }
    if not record_phase and hasattr(tf, "provenance_input_digest"):
        binding["input_sha256"] = tf.provenance_input_digest()
    if record_phase:
        review = json.loads((tf.run / f"{record_phase}-review.json").read_text())
        if review.get("status") != "applied":
            return
        location = (
            {"run_dir_sha256": digest(os.fsencode(tf.run.resolve()))}
            if record_phase in {"build-dependencies", "model-dependencies"}
            else {}
        )
        save(
            path,
            {
                **binding,
                **location,
                "phase": record_phase,
                "plan_sha256": review["plan_sha256"],
                "outputs": tf.outputs(),
            },
            tf.secrets,
        )
    elif tf.state.exists():
        require(path.is_file(), "EXISTING_STATE_CREATION_EVIDENCE_REQUIRED")
        receipt = json.loads(path.read_text())
        require(
            all(receipt.get(k) == v for k, v in binding.items()),
            "EXISTING_STATE_PROVENANCE_MISMATCH",
        )
        if verify_outputs:
            previous = receipt.get("outputs")
            current = tf.outputs()
            require(
                previous == current
                or (
                    output_match is not None
                    and isinstance(previous, dict)
                    and output_match(previous, current)
                ),
                "EXISTING_STATE_PROVENANCE_MISMATCH",
            )
        sha = receipt.get("plan_sha256", "")
        require(
            isinstance(sha, str) and re.fullmatch("[a-f0-9]{64}", sha),
            "EXISTING_STATE_CREATION_EVIDENCE_REQUIRED",
        )
        attempt_path = tf.run / ("customer-attempt-" + sha + ".json")
        require(
            attempt_path.is_file() and not attempt_path.is_symlink(),
            "EXISTING_STATE_CREATION_EVIDENCE_REQUIRED",
        )
        attempt = json.loads(attempt_path.read_text())
        require(
            attempt.get("status") == "applied"
            and attempt.get("plan_sha256") == sha
            and attempt.get("phase") == receipt.get("phase"),
            "EXISTING_STATE_CREATION_EVIDENCE_REQUIRED",
        )
        return receipt, attempt


class CustomerTerraform(Terraform):
    approvals = None
    budget_cny = None
    case = None  # scenario case directory; None keeps the S01 default

    def implementation_digest(self):
        return (
            implementation_digest(self.case)
            if self.case is not None
            else implementation_digest()
        )

    def _record_provisioning_receipt(self, name):
        provisioning_receipt(self, record_phase=name)

    def _inspect_customer_plan(self, name, parsed, allowed, **options):
        return inspect_plan(parsed, allowed, **options)

    def _customer_plan_counts(self, name, parsed, changes):
        return {"create": len(changes), "update": 0, "delete": 0}

    def __init__(self, run, *args, **kwargs):
        for name in (
            "terraform.tfstate",
            "terraform.tfstate.backup",
            "inputs.tfvars.json",
            "terraform.rc",
            "candidate",
            "tfdata",
        ):
            require(not (run / name).is_symlink(), "PRIVATE_RUN_FILE_SYMLINK")
        case = kwargs.pop("case", None)
        if case is not None:
            self.case = Path(case)
        kwargs.setdefault("root", (self.case or S01_CASE) / "terraform")
        super().__init__(run, *args, **kwargs)

    def _scan_delivery_artifact(self, path):
        # The S01/S02 preview may retain just its Ark upstream Key in the
        # private model root's Terraform artifacts. Receipt checks still
        # receive the full secret list.
        allowed = getattr(self, "private_terraform_key", None)
        scan(
            path,
            [secret for secret in self.secrets if secret != allowed or allowed is None],
        )

    def phase(
        self,
        name,
        allowed,
        account_check,
        *,
        targets=(),
        apply=True,
        require_no_changes=False,
        replace=(),
        fresh_plan=False,
    ):
        from engine.provision.authorization import scope_authorization

        if apply and self.authorization is None:
            self.authorization = scope_authorization(
                self, getattr(self, "expected_account_id", None)
            )
        plan = self.run / f"{name}.tfplan"
        review_path = self.run / f"{name}-review.json"
        require(
            not plan.is_symlink() and not review_path.is_symlink(), "PLAN_FILE_SYMLINK"
        )
        review = json.loads(review_path.read_text()) if review_path.exists() else None
        require(
            not review or review.get("status") != "executing",
            "PREVIOUS_APPLY_REQUIRES_RECONCILIATION",
        )
        require(
            not any(
                json.loads(p.read_text()).get("status") == "executing"
                for p in self.run.glob("customer-attempt-*.json")
            ),
            "PREVIOUS_APPLY_REQUIRES_RECONCILIATION",
        )
        binding = dict(
            provider_sha256=self.checksum,
            implementation_sha256=self.implementation_digest(),
            input_sha256=digest(self.variables.read_bytes()),
            budget_cny=self.budget_cny,
            account_sha256=digest(
                str(getattr(self, "expected_account_id", None)).encode()
            ),
        )
        if (
            review
            and review.get("status") == "awaiting_specific_plan_approval"
            and any(review.get(k) != v for k, v in binding.items())
        ):
            require(name not in (self.approvals or {}), "APPROVED_INPUT_CHANGED")
            # A code fix invalidates old approval. Without an approval, prepare a fresh review.
            review = None
        if fresh_plan:
            require(name not in (self.approvals or {}), "APPROVED_INPUT_CHANGED")
        if (
            fresh_plan
            or not review
            or review.get("status") != "awaiting_specific_plan_approval"
        ):
            account_check()
            out = self.call(
                [
                    "plan",
                    "-input=false",
                    "-no-color",
                    "-lock-timeout=30s",
                    "-detailed-exitcode",
                    f"-state={self.state}",
                    f"-var-file={self.variables}",
                    f"-out={plan}",
                    *[f"-target={a}" for a in targets],
                    *[f"-replace={a}" for a in replace],
                ],
                exits=(0, 2),
            )
            self._scan_delivery_artifact(plan)
            parsed = json.loads(self.call(["show", "-json", str(plan)]).stdout)
            changes = self._inspect_customer_plan(
                name,
                parsed,
                allowed,
                no_changes=require_no_changes,
                targeted=bool(targets),
            )
            require(not require_no_changes or out.returncode == 0, "POST_APPLY_DRIFT")
            review = dict(
                schema_version=1,
                phase=name,
                changes=changes,
                **self._customer_plan_counts(name, parsed, changes),
                status="awaiting_specific_plan_approval" if changes else "no_changes",
                plan_sha256=digest(plan.read_bytes()),
                applyable=parsed.get("applyable") is True,
                region=self.config["region"],
                delivery_run=self.config.get(
                    "delivery_run", self.config.get("run_name")
                ),
                selected_references=self.config,
                cost_estimate="UNKNOWN",
                observed_at=int(time.time()),
                **binding,
            )
            if require_no_changes and not apply:
                # Do not certify a full refresh if caller flags could have changed plan scope.
                review["scope"] = (
                    "full"
                    if not targets
                    and parsed.get("complete") is True
                    and not any(
                        self.env.get(key) for key in ("TF_CLI_ARGS", "TF_CLI_ARGS_plan")
                    )
                    else "unknown"
                )
            save(review_path, review, self.secrets)
            public_review = {k: v for k, v in review.items() if k != "schema_version"}
            if review["status"] == "awaiting_specific_plan_approval":
                public_review["approval_mode"] = (
                    "scope_authorization"
                    if self.authorization is not None
                    else "specific_plan"
                )
                if self.authorization is not None:
                    public_review["status"] = "pending_scope_authorization"
            emit("plan_review", **public_review, review=str(review_path))
        if not review["changes"]:
            return review
        require(apply, "SPECIFIC_PLAN_APPROVAL_REQUIRED")
        require(
            all(review.get(k) == v for k, v in binding.items()),
            "APPROVED_INPUT_CHANGED",
        )
        sha = (self.approvals or {}).get(name)
        if sha is None and self.authorization is None:
            raise Blocked("SCOPE_AUTHORIZATION_REQUIRED")
        require(sha is None or sha == review["plan_sha256"], "PLAN_APPROVAL_MISMATCH")
        account_check()
        require(
            review["plan_sha256"] == digest(plan.read_bytes())
            and digest(self.binary.read_bytes()) == self.checksum,
            "PLAN_OR_PROVIDER_CHANGED",
        )
        self._scan_delivery_artifact(plan)
        parsed = json.loads(self.call(["show", "-json", str(plan)]).stdout)
        require(
            parsed.get("applyable") is True
            and self._inspect_customer_plan(
                name, parsed, allowed, targeted=bool(targets)
            )
            == review["changes"],
            "PLAN_REVIEW_CHANGED",
        )
        require(
            self.implementation_digest() == binding["implementation_sha256"]
            and digest(self.variables.read_bytes()) == binding["input_sha256"],
            "APPROVED_INPUT_CHANGED",
        )
        before_apply = getattr(self, "before_customer_apply", None)
        if before_apply is not None:
            before_apply(plan)
        attempt = None
        if self.authorization:
            attempt = self.authorization.consume(parsed, review["plan_sha256"], name)
            emit(
                "plan_authorized",
                phase=name,
                plan_sha256=review["plan_sha256"],
                approval_mode="scope_authorization",
                authorization_sha256=self.authorization.sha,
            )
        # Receipt is not State. A failed or interrupted saved plan is never replayed.
        attempt_path = self.run / (
            "customer-attempt-" + review["plan_sha256"] + ".json"
        )
        require(
            not attempt_path.exists() and not attempt_path.is_symlink(),
            "PLAN_ALREADY_ATTEMPTED",
        )
        with attempt_path.open("x") as stream:
            json.dump(
                {
                    "schema_version": 1,
                    "phase": name,
                    "status": "executing",
                    "plan_sha256": review["plan_sha256"],
                    "input_sha256": binding["input_sha256"],
                },
                stream,
            )
            stream.flush()
            os.fsync(stream.fileno())
        review["status"] = "executing"
        save(review_path, review, self.secrets)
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
        except Exception:
            review["status"] = "failed_requires_new_plan"
            raise
        else:
            review["status"] = "applied"
        finally:
            save(review_path, review, self.secrets)
            receipt = {
                "schema_version": 1,
                "phase": name,
                "status": review["status"],
                "plan_sha256": review["plan_sha256"],
                "input_sha256": binding["input_sha256"],
            }
            if review["status"] == "applied":
                # Addresses and actions only, never values: lets destroy tooling
                # know which managed resources this saved plan created or changed.
                receipt["changes"] = plan_change_addresses(parsed)
            save(attempt_path, receipt, self.secrets)
            if attempt:
                from engine.provision.authorization import finish_attempt

                finish_attempt(attempt, review["status"])
        for path in (self.state, self.state.with_suffix(".tfstate.backup")):
            if path.exists():
                self._scan_delivery_artifact(path)
        self._record_provisioning_receipt(name)
        emit("phase_complete", phase=name, status=review["status"])
        return review


def plan_change_addresses(parsed):
    """Return managed resource addresses and actions from a `terraform show -json` plan."""
    return [
        {
            "address": item["address"],
            "actions": list(item.get("change", {}).get("actions", [])),
        }
        for item in parsed.get("resource_changes", []) or []
        if item.get("mode", "managed") == "managed"
        and item.get("address")
        and item.get("change", {}).get("actions", []) not in ([], ["no-op"], ["read"])
    ]


def probe_deployment_tools(args, terraform_class, *, root=None, check=None):
    """Validate the deployment template without binding the real run inputs."""
    directory = private_directory(args.run_dir)
    with tempfile.TemporaryDirectory(
        prefix=".deployment-preflight-", dir=directory
    ) as probe:
        tf = terraform_class(
            Path(probe),
            args.provider_bin.resolve(),
            args.provider_sha256,
            {"region": args.region},
            args.terraform,
            root=root,
        )
        tf.init()
        if check is not None:
            check(tf)
