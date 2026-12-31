"""S01 add-ons around the customer entry: unified report, scope draft and destroy.

Nothing here writes cloud resources directly; destroy goes through saved Terraform
plans of the S01 roots and `engine.provision.destroy`. Receipts are read, never State content.
"""

import json
import os
import subprocess
import sys
import time

from engine.errors import Blocked, CREDENTIALS, digest, emit, require
from engine.provision.model_dependencies import GATEWAY_ADDRESS as MODEL_INSTANCE
from engine.provision.terraform import scan
from s01_replay import CONSUMER, CR, IMAGE, RUNTIME, ROOT as MAIN_ROOT

ROLE = "volcenginecc_iam_role.s01[0]"
ROLE_POLICY = "volcenginecc_iam_policy.runtime_supplement[0]"
MODEL_KEY_POLICY = "volcenginecc_iam_policy.runtime_model_key[0]"
RUNTIME_GATEWAY = "volcenginecc_agentkit_gateway.s01[0]"
GATEWAY_LOG_TLS = "volcenginecc_tls_project.gateway_log[0]"
MAIN_PHASES = ("bootstrap", "image", "runtime")
MAIN_DECLARED = (
    CONSUMER
    | CR
    | {
        IMAGE,
        RUNTIME,
        ROLE,
        ROLE_POLICY,
        MODEL_KEY_POLICY,
        RUNTIME_GATEWAY,
        GATEWAY_LOG_TLS,
    }
)
BUILD_KEYS = (
    ("volcenginecc_tos_bucket.build[0]", "tos_bucket"),
    ("volcenginecc_cp_workspace.build[0]", "cp_workspace_id"),
    ("volcenginecc_cp_pipeline.build[0]", "cp_pipeline_id"),
)
MODEL_PROVIDER = "volcenginecc_agentkit_model_gateway_provider.model"
MODEL_GATEWAY = "volcenginecc_agentkit_model_gateway.model[0]"
DEPENDENCIES = ("model-dependencies", "build-dependencies")


def _secrets():
    return [os.environ.get(name) for name in CREDENTIALS]


def _read(path):
    try:
        if path.is_symlink() or not path.is_file():
            return None
        value = json.loads(path.read_text())
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def _write_private(path, obj):
    require(not path.is_symlink(), "RECEIPT_SYMLINK")
    raw = json.dumps(obj, indent=2, ensure_ascii=False).encode() + b"\n"
    require(not any(s and s.encode() in raw for s in _secrets()), "SECRET_IN_RECEIPT")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(raw)


# ---------------------------------------------------------------- unified report


def _first_deployment(directory, source, mode):
    """Keep the successful first receipt private and immutable across subsequent checks."""
    from engine.verify.report import assert_no_secrets
    from engine.verify.security_probe import _write_new

    if (
        source.get("status") != "passed"
        or not source.get("runtime_id")
        or not source.get("delivery_run")
    ):
        return None
    identity = digest(
        json.dumps([source["delivery_run"], source["runtime_id"]]).encode()
    )
    path = directory / f"first-deployment-{identity}.json"
    if mode == "deploy" and source.get("timing_scope") == "fresh-deploy":
        assert_no_secrets(source, _secrets())
        try:
            _write_new(path, source)
        except FileExistsError:
            require(_read(path) == source, "S01_FIRST_DEPLOYMENT_CONFLICT")
    return _read(path)


def write_unified_report(directory, mode):
    """Map deployment.json to delivery-report/v1; failures never change the exit code.

    Destroy merges E07 from the cleanup receipt into the original report.
    """
    if mode not in ("deploy", "verify", "destroy"):
        return
    if mode == "destroy":
        merge_unified_report(directory)
        return
    try:
        from engine.verify import report, report_adapters
        from engine.provision.discovery import private_directory

        directory = private_directory(directory)
        source = _read(directory / "deployment.json")
        require(source is not None, "S01_DEPLOYMENT_RECEIPT_REQUIRED")
        first = _first_deployment(directory, source, mode)
        unified = report_adapters.adapt_s01(source, first_deployment=first)
        report.write_report(directory / "delivery-report.v1.json", unified, _secrets())
    except Exception as exc:  # noqa: BLE001 - the original result stays authoritative
        print(
            f"delivery-report.v1.json not written: {getattr(exc, 'code', type(exc).__name__)}",
            file=sys.stderr,
        )


def merge_unified_report(directory):
    """Merge cleanup evidence while preserving the original report and revision."""
    try:
        from engine.verify import report, report_adapters
        from engine.provision.discovery import private_directory

        directory = private_directory(directory)
        path = directory / "delivery-report.v1.json"
        if path.is_symlink() or not path.is_file():
            return
        current = report.loads_report(path.read_text())
        source = _read(directory / "deployment.json")
        receipt = _read(directory / "destroy-receipt.json")
        if (
            not source
            or not receipt
            or not report_adapters.bound_source(current, source, "S01")
            or receipt.get("status") != "destroyed"
            or receipt.get("delivery_run") != current["run_id"]
            or receipt.get("runtime_id") != source["runtime_id"]
        ):
            return
        refreshed = report_adapters.adapt_s01(
            source, destroy_receipt=receipt, run_id=current["run_id"]
        )
        if refreshed["versions"]["contract"] != current["versions"]["contract"]:
            return
        assertion_id = "terraform.destroy-keeps-referenced"
        previous = next(
            (
                row
                for row in current["assertions"]
                if row["assertion_id"] == assertion_id
            ),
            None,
        )
        updated = next(
            (
                row
                for row in refreshed["assertions"]
                if row["assertion_id"] == assertion_id
            ),
            None,
        )
        if (
            previous is None
            or updated is None
            or updated["status"] != "passed"
            or (
                current["cleanup"]["retained"] is False
                and refreshed["cleanup"]["retained"] is not False
            )
        ):
            return
        unified = report_adapters.merge_evidence(current, refreshed, "destroy")
        if unified and unified["assertions"] != current["assertions"]:
            report.write_report(path, unified, _secrets())
    except Exception as exc:  # noqa: BLE001 - the original result stays authoritative
        print(
            f"unified report not merged: {getattr(exc, 'code', type(exc).__name__)}",
            file=sys.stderr,
        )


# ---------------------------------------------------------------- creation receipts


def record_creation(directory, phase):
    """Keep the applied creates of a main-root phase; its review file is overwritten by later runs."""
    try:
        review = _read(directory / f"{phase}-review.json")
        if not review or review.get("status") != "applied" or not review.get("changes"):
            return
        folder = directory / "creation-receipts"
        require(not folder.is_symlink(), "CREATION_RECEIPT_DIRECTORY_SYMLINK")
        folder.mkdir(mode=0o700, exist_ok=True)
        path = folder / f"{phase}-{review['plan_sha256']}.json"
        if not path.exists():
            _write_private(
                path,
                {
                    "schema_version": 1,
                    "phase": phase,
                    "status": "applied",
                    "plan_sha256": review["plan_sha256"],
                    "created": sorted(review["changes"]),
                },
            )
    except (Blocked, OSError, KeyError, TypeError):
        pass  # the review/attempt and scope ledger sources below still apply


def created_addresses(root, run, phases):
    """Applied creates for `phases` of one root, from S01 receipts and the scope ledger only."""
    created = set()
    for path in sorted((run / "creation-receipts").glob("*.json")):
        item = _read(path)
        if item and item.get("status") == "applied" and item.get("phase") in phases:
            created.update(a for a in item.get("created") or [] if isinstance(a, str))
    for phase in phases:
        review = _read(run / f"{phase}-review.json")
        if not review or review.get("status") != "applied":
            continue
        attempt = _read(run / f"customer-attempt-{review.get('plan_sha256')}.json")
        if (
            attempt
            and attempt.get("status") == "applied"
            and attempt.get("phase") == phase
        ):
            created.update(a for a in review.get("changes") or [] if isinstance(a, str))
    ledger = sorted((root / "scope-attempts").glob("s01-attempt-*.json"))
    for path in ledger:
        item = _read(path)
        if (
            not item
            or item.get("status") != "applied"
            or item.get("phase") not in phases
        ):
            continue
        for change in item.get("changes") or []:
            if isinstance(change, dict) and change.get("actions") == ["create"]:
                created.add(change.get("address"))
    # Deletions already applied by an earlier destroy leave the set.
    stage = "main" if run == root else run.name
    for path in sorted((root / "destroy-receipts").glob(f"destroy-{stage}-*.json")):
        item = _read(path)
        if item and item.get("status") == "applied":
            created.difference_update(item.get("delete") or [])
    for path in ledger:
        item = _read(path)
        if (
            item
            and item.get("status") == "applied"
            and item.get("phase") == "destroy-" + stage
        ):
            created.difference_update(
                c.get("address")
                for c in item.get("changes") or []
                if isinstance(c, dict) and c.get("actions") == ["delete"]
            )
    return {a for a in created if isinstance(a, str)}


# ---------------------------------------------------------------- scope draft


def _dependency_root(name):
    from engine.provision import build_dependencies, model_dependencies

    return (
        build_dependencies if name == "build-dependencies" else model_dependencies
    ).ROOT


def _show(run, root, plan, terraform):
    # The Registry flow initializes a private staged root with its verified
    # lock. The checked-in bootstrap lock can describe an older artifact.
    staged = (
        run / "official-terraform-roots" / digest(str(root.resolve()).encode())[:16]
    )
    if staged.is_dir() and not staged.is_symlink():
        root = staged
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("TF_", "VOLCENGINE_")) or k in CREDENTIALS
    }
    env.update(
        TF_CLI_CONFIG_FILE=str(run / "terraform.rc"),
        TF_DATA_DIR=str(run / "tfdata"),
        TF_IN_AUTOMATION="1",
        CHECKPOINT_DISABLE="1",
    )
    out = subprocess.run(
        [terraform, f"-chdir={root}", "show", "-json", str(plan)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    require(out.returncode == 0, "TERRAFORM_SHOW_FAILED")
    return json.loads(out.stdout)


def _expected_later(directory, profile):
    """Fixed S01 addresses whose plans cannot exist yet; narrowed by the saved inputs."""
    expected = set()
    cfg = (profile or {}).get("terraform")
    if isinstance(cfg, dict):
        expected |= CONSUMER if not cfg.get("consumer_reference") else set()
        image = cfg.get("runtime_image_build")
        if image:
            expected |= {
                f"volcenginecc_cr_{kind}.s01[0]"
                for kind, flag in (
                    ("registry", "existing_registry"),
                    ("name_space", "existing_namespace"),
                    ("repository", "existing_repository"),
                )
                if not image.get(flag)
            } | {IMAGE}
        if cfg.get("runtime_role_create"):
            expected.update({ROLE, MODEL_KEY_POLICY})
        if cfg.get("runtime_role_policy_document"):
            expected.add(ROLE_POLICY)
        if cfg.get("runtime_gateway_create"):
            expected.update({RUNTIME_GATEWAY, GATEWAY_LOG_TLS})
        expected.add(RUNTIME)
    else:  # profile not saved yet: the new-template set without role choices
        expected |= CONSUMER | CR | {IMAGE, RUNTIME}
    build = _read(directory / "build-dependencies/config.json")
    if build:
        expected |= {a for a, key in BUILD_KEYS if build.get(key) is None}
    model = _read(directory / "model-dependencies/config.json")
    if model:
        expected.add(MODEL_PROVIDER)
        if model.get("model_gateway_id") is None:
            expected.add(MODEL_GATEWAY)
            if model.get("gateway_instance_id") is None:
                expected.add(MODEL_INSTANCE)
    created = created_addresses(directory, directory, MAIN_PHASES)
    for name in DEPENDENCIES:
        created |= created_addresses(directory, directory / name, (name,))
    return {a: ["create"] for a in sorted(expected - created)}, created


def write_scope_draft(directory, args):
    """At a 'waiting for approval' stop, draft one scope covering the remaining S01 flow."""
    try:
        from engine.provision import scope_draft
        from engine.provision.discovery import private_directory

        directory = private_directory(directory)
        plans, shas, latest = {}, {}, None
        roots = [(directory, MAIN_ROOT, phase) for phase in MAIN_PHASES]
        roots += [
            (directory / name, _dependency_root(name), name) for name in DEPENDENCIES
        ]
        for run, root, phase in roots:
            review = _read(run / f"{phase}-review.json")
            plan = run / f"{phase}.tfplan"
            if (
                not review
                or review.get("status") != "awaiting_specific_plan_approval"
                or not plan.is_file()
            ):
                continue
            sha = digest(plan.read_bytes())
            if sha != review.get("plan_sha256"):
                continue
            plans[phase], shas[phase] = _show(run, root, plan, args.terraform), sha
            if latest is None or review.get("observed_at", 0) >= latest[0]:
                latest = (review.get("observed_at", 0), sha)
        if not plans:
            return
        profile = _read(directory / "profile.json")
        expected, created = _expected_later(directory, profile)
        planned = {
            row.get("address")
            for p in plans.values()
            for row in p.get("resource_changes") or []
        }
        expected = {a: v for a, v in expected.items() if a not in planned}
        quota = (
            ((profile or {}).get("terraform") or {})
            .get("model_token_quota", {})
            .get("value")
        )
        draft, summary = scope_draft.build_draft(
            plans,
            scenario="s01",
            run_dir=str(directory),
            account_id=args.account_id or (profile or {}).get("expected_account_id"),
            region=args.region
            or ((profile or {}).get("terraform") or {}).get("region"),
            created_addresses=created,
            plan_sha256=shas,
            expected_later_actions=expected,
            suggested_budget_cny=args.budget_cny,
            suggested_max_model_tokens=quota,
        )
        path = directory / f"scope-draft-{latest[1][:12]}.json"
        summary_path = path.with_suffix(".summary.txt")
        text = scope_draft.render_summary(summary)
        for target, data in (
            (path, json.dumps(draft, indent=2, ensure_ascii=False).encode() + b"\n"),
            (summary_path, text.encode()),
        ):
            try:
                scope_draft.write_private(target, data)
            except scope_draft.DraftBlocked as exc:
                if exc.code != "SCOPE_DRAFT_OUTPUT_EXISTS":
                    raise
        print(text, file=sys.stderr)
        command = (
            f"python3 deploy.py s01 --confirm-scope {path} --confirmed-by <姓名> "
            f"--out <授权文件路径>"
        )
        emit(
            "scope_draft",
            status="draft_not_authorization",
            draft=str(path),
            summary=str(summary_path),
            confirm_command=command,
        )
    except Exception as exc:  # noqa: BLE001 - a draft is optional and never blocks the original flow
        print(
            f"scope draft not generated: {getattr(exc, 'code', type(exc).__name__)}",
            file=sys.stderr,
        )


# ---------------------------------------------------------------- destroy

RESIDUALS = (
    {
        "item": "CR image tags s01-<delivery_run>-*",
        "note": "pushed by the cloud build; terraform_data only "
        "records the tag. Check the repository if it is referenced or kept.",
    },
    {
        "item": "Code Pipeline run records and TOS build-context objects",
        "note": "created per build in the build-dependencies pipeline/bucket",
    },
    {
        "item": "APMPlus Trace data and Runtime logs",
        "note": "platform retention applies",
    },
    {
        "item": "local image-receipts/ and saved plans in the run directory",
        "note": "private files, not cloud resources",
    },
)


class DestroyRoot:
    """`engine.provision.destroy` adapter for one S01 Terraform root (saved destroy plan, then Apply)."""

    def __init__(self, tf, stage, *, init=False, reader=None):
        self.tf, self.stage, self.needs_init = tf, stage, init
        self.reader = reader
        self._planned_deletes = []

    def plan_destroy(self, targets):
        if self.needs_init:
            self.tf.init()
            self.needs_init = False
        plan = self.tf.run / f"destroy-{self.stage}.tfplan"
        require(not plan.is_symlink(), "PLAN_FILE_SYMLINK")
        previous = _read(self.tf.run / "destroy-receipt.json") or {}
        if (
            self.reader
            and plan.exists()
            and any(
                s.get("name") == self.stage
                and s.get("plan_sha256") == digest(plan.read_bytes())
                for s in previous.get("stages") or []
            )
        ):
            self.reader.remember(
                json.loads(self.tf.call(["show", "-json", str(plan)]).stdout), targets
            )
        plan.unlink(missing_ok=True)
        self.tf.call(
            [
                "plan",
                "-destroy",
                "-input=false",
                "-no-color",
                "-lock-timeout=30s",
                f"-state={self.tf.state}",
                f"-var-file={self.tf.variables}",
                f"-out={plan}",
                *[f"-target={a}" for a in targets],
            ]
        )
        scan(plan, self.tf.secrets)
        parsed = json.loads(self.tf.call(["show", "-json", str(plan)]).stdout)
        self._planned_deletes = [
            row["address"]
            for row in parsed.get("resource_changes") or []
            if row.get("mode") == "managed"
            and row.get("change", {}).get("actions") == ["delete"]
        ]
        if self.reader:
            self.reader.remember(parsed, targets)
        return plan, parsed

    def apply(self, plan_path):
        if self.reader:
            self.reader.capture_runtime_inbound_auth(self.reader.resources)
        self.tf.call(
            [
                "apply",
                "-input=false",
                "-no-color",
                "-lock-timeout=30s",
                f"-state={self.tf.state}",
                str(plan_path),
            ]
        )
        if self.reader:
            self.reader.mark_deleted(self._planned_deletes)


def _readback(cloud, reader=None):
    def read(deleted, referenced):
        result = (
            reader.states_with_evidence(deleted, referenced)
            if reader
            else {a: "unknown" for a in [*deleted, *referenced]}
        )
        for address in deleted:
            if address == IMAGE:
                result[address] = "absent"  # terraform_data has no remote object
        if RUNTIME in deleted and reader is None:
            try:
                cloud.runtime_ownership(None)  # ListRuntimes by name s01-<delivery_run>
                result[RUNTIME] = "absent"
            except Blocked as exc:
                result[RUNTIME] = (
                    "present" if str(exc) == "RUNTIME_OWNERSHIP_MISMATCH" else "unknown"
                )
        return result

    return read


def _authorizer(stages, account):
    """Use a supplied scope authorization only when it grants delete; else --yes is needed."""
    from engine.provision.authorization import (
        SCOPE_ENV,
        ScopeAuthorization,
        finish_attempt,
    )

    path = os.environ.get(SCOPE_ENV)
    if not path:
        return None, None
    tf = stages[0]["terraform"].tf
    probe = ScopeAuthorization(path, tf, account, "s01")
    if not any("delete" in verbs for verbs in probe.scope["resource_actions"].values()):
        return None, None
    by_name = {s["name"]: s["terraform"].tf for s in stages}

    def authorize(name, parsed, sha):
        auth = (
            probe
            if by_name[name] is tf
            else ScopeAuthorization(path, by_name[name], account, "s01")
        )
        return auth.consume(parsed, sha, "destroy-" + name)

    return authorize, finish_attempt


def destroy(
    tf, cloud, directory, args, account, terraform_class, *, wait_key_cache_ttl=True
):
    from engine.provision import destroy as engine_destroy

    stages = []
    from engine.verify.cleanup_readback import Reader, model_delete_observation

    config_main = tf.config if tf is not None else {}
    reader = (
        Reader(cloud, directory, config_main, wait_key_cache_ttl=wait_key_cache_ttl)
        if tf
        else None
    )
    dependency_readers = {}
    referenced_model_gateway = None
    gateway_label = "reference.model-gateway"
    main_created = created_addresses(directory, directory, MAIN_PHASES) if tf else set()
    outputs = tf.outputs() if tf else {}
    if reader:
        reader.seed_outputs(outputs, main_created)
    for name in DEPENDENCIES:
        run = directory / name
        config = _read(run / "config.json")
        if not (run / "terraform.tfstate").exists():
            continue
        require(
            config is not None or tf is not None,
            "EXISTING_STATE_CREATION_EVIDENCE_REQUIRED",
        )
        if config is None:
            continue
        created = created_addresses(directory, run, (name,))
        retained = []
        if args.include_dependencies:
            from engine.provision.discovery import private_directory

            private_directory(run)
            template = _dependency_root(name)
            if (
                name == "build-dependencies"
                and config.get("cp_workspace_id")
                and config.get("cp_pipeline_id")
            ):
                template /= "references"
            if tf is None:
                require(
                    config.get("account_id") == account
                    and config.get("region") == args.region
                    and (
                        name != "model-dependencies" or config.get("scenario") == "s01"
                    ),
                    "DEPENDENCY_CLEANUP_TARGET_MISMATCH",
                )
            dep = terraform_class(
                run,
                args.provider_bin.resolve(),
                args.provider_sha256,
                config,
                args.terraform,
                root=template,
            )
            dep.expected_account_id = account
            dep_reader = Reader(cloud, run, config)
            if tf is None:
                from engine.provision.customer import provisioning_receipt

                dep.init()
                # Creation provenance is validated before the first delete.
                # A recorded cleanup attempt can change outputs; pre-existing
                # readback identifiers then bind the retry to the original targets.
                previous = [
                    _read(path) or {}
                    for path in (directory / "destroy-receipts").glob(
                        f"destroy-{name}-*.json"
                    )
                ]
                verify_outputs = not any(
                    item.get("status") in ("applied", "failed_requires_new_plan")
                    for item in previous
                )
                creation, attempt = provisioning_receipt(
                    dep, verify_outputs=verify_outputs
                )
                require(
                    creation.get("phase") == name
                    and creation.get("run_dir_sha256")
                    == digest(os.fsencode(run.resolve())),
                    "EXISTING_STATE_CREATION_EVIDENCE_REQUIRED",
                )
                from engine.provision.model_dependencies import model_actions

                expected = (
                    {address for address, key in BUILD_KEYS if config[key] is None}
                    if name == "build-dependencies"
                    else model_actions(config)
                )
                changes = attempt.get("changes") or []
                require(
                    len(changes) == len(expected)
                    and all(row.get("actions") == ["create"] for row in changes)
                    and {row.get("address") for row in changes} == expected,
                    "EXISTING_STATE_CREATION_EVIDENCE_REQUIRED",
                )
                managed = set(
                    dep.call(["state", "list", f"-state={dep.state}"])
                    .stdout.decode()
                    .splitlines()
                )
                require(
                    {address for address in managed if not address.startswith("data.")}
                    <= expected,
                    "EXISTING_STATE_PROVENANCE_MISMATCH",
                )
                created = expected  # Retain original targets for independent readback on cleanup retries.
            dependency_readers[name] = dep_reader
            root = DestroyRoot(dep, name, init=tf is not None, reader=dep_reader)
            if name == "model-dependencies" and config.get("model_gateway_id"):
                referenced_model_gateway = config["model_gateway_id"]
                retained.append(gateway_label)
        else:
            root = None
        declared = (
            {a for a, _ in BUILD_KEYS}
            if name == "build-dependencies"
            else {MODEL_PROVIDER, MODEL_GATEWAY, MODEL_INSTANCE}
        )
        stages.append(
            {
                "name": name,
                "terraform": root,
                "dependency": True,
                "declared": declared,
                "created": created,
                "referenced": retained,
            }
        )
    image = config_main.get("runtime_image_build") or {}
    model_run = directory / "model-dependencies"
    model_provenance = _read(model_run / "provisioning.json") or {}
    route = (model_provenance.get("outputs") or {}).get("model_route") or {}
    selected = config_main.get("model_route") or {}
    model_delete_applied = any(
        item.get("status") == "applied" and MODEL_PROVIDER in (item.get("delete") or [])
        for path in (directory / "destroy-receipts").glob(
            "destroy-model-dependencies-*.json"
        )
        if (item := _read(path)) is not None
    )
    owns_model_route = (
        args.include_dependencies
        and all(
            selected.get(key) and selected[key] == route.get(key)
            for key in ("gateway_id", "provider_id")
        )
        and (
            model_delete_applied
            or any(
                MODEL_PROVIDER in stage["created"] and stage["terraform"] is not None
                for stage in stages
            )
        )
    )
    references = [] if owns_model_route else ["reference.model-route"]
    if config_main.get("consumer_reference"):
        references.append("reference.consumer")
    if not config_main.get("runtime_role_create"):
        references.append("reference.runtime-role")
    if image.get("existing_registry"):
        references.append("reference.cr-registry")
    if image.get("existing_namespace"):
        references.append("reference.cr-namespace")
    if tf is not None:
        stages.append(
            {
                "name": "main",
                "terraform": DestroyRoot(tf, "main", reader=reader),
                "declared": MAIN_DECLARED,
                "created": main_created,
                "referenced": references,
            }
        )
    else:
        require(stages, "DEPENDENCY_CLEANUP_NOTHING_OWNED")
    authorize, finish = (
        (None, None)
        if args.yes
        else _authorizer([s for s in stages if s["terraform"] is not None], account)
    )
    folder = directory / "destroy-receipts"
    require(not folder.is_symlink(), "DESTROY_RECEIPT_DIRECTORY")
    folder.mkdir(mode=0o700, exist_ok=True)

    def readback(deleted, referenced):
        result = _readback(cloud, reader)(
            deleted, [label for label in referenced if label != gateway_label]
        )
        for dep_reader in dependency_readers.values():
            result.update(
                dep_reader.states([a for a in deleted if a in dep_reader.resources], [])
            )
        if gateway_label in referenced:
            observed = model_delete_observation(
                cloud, MODEL_GATEWAY, referenced_model_gateway
            )
            require(
                isinstance(observed, dict), "MODEL_GATEWAY_REFERENCE_READBACK_REQUIRED"
            )
            result[gateway_label] = observed
        return result

    receipt = engine_destroy.run_destroy(
        stages,
        receipts_dir=folder,
        readback=readback,
        authorize=authorize,
        finish_attempt=finish,
        confirmed=bool(args.yes),
        include_dependencies=args.include_dependencies,
        residuals=RESIDUALS,
    )
    from engine.verify.report import collect_revision

    receipt.update(
        runtime_id=outputs.get("runtime_id"),
        delivery_run=config_main.get("delivery_run"),
        revision=collect_revision(),
        observed_at=int(time.time()),
    )
    if tf is None:
        receipt["scope"] = "dependencies-only"
    _write_private(directory / "destroy-receipt.json", receipt)
    print(receipt["summary"], file=sys.stderr)
    emit(
        "destroy",
        status=receipt["status"],
        code=receipt.get("code"),
        receipt=str(directory / "destroy-receipt.json"),
        next_step=(
            "rerun with --yes to execute the saved destroy plans"
            if receipt["status"] == engine_destroy.AWAITING
            else receipt.get("next_step")
        ),
    )
    return receipt["status"]
