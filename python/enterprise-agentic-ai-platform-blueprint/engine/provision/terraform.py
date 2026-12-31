"""Terraform command wrapper and saved-plan checks; Terraform is the sole infrastructure writer."""

import io
import json
import os
import re
import subprocess
import sys
import time
import zipfile

from engine.errors import Blocked, CREDENTIALS, digest, emit, require


def inspect_plan(plan, expected_creates, *, no_changes=False, targeted=False):
    require(
        not plan.get("errored")
        and not plan.get("deferred_changes")
        and (targeted or plan.get("complete") is not False),
        "PLAN_INCOMPLETE",
    )
    # Deletions discovered on refresh can precede accidental recreation.
    require(
        not any(
            "delete" in r["change"]["actions"] for r in plan.get("resource_drift", [])
        ),
        "RESOURCE_DISAPPEARED",
    )
    creates = []
    for row in plan.get("resource_changes", []):
        require(
            not row.get("previous_address")
            or row["previous_address"] == row["address"],
            "UNEXPECTED_STATE_MOVE",
        )
        change = row["change"]["actions"]
        if change == ["no-op"] or (change == ["read"] and row.get("mode") == "data"):
            continue
        require(
            not no_changes
            and row.get("mode") == "managed"
            and change == ["create"]
            and row["address"] in expected_creates,
            "PLAN_OUTSIDE_CREATE_ONLY_SCOPE",
        )
        creates.append(row["address"])
    return sorted(creates)


def scan(path, secrets, *, on_match=None):
    needles = [(index, value.encode()) for index, value in enumerate(secrets) if value]

    def check(raw, code):
        matches = [index for index, needle in needles if needle in raw]
        if matches and on_match is not None:
            on_match(code, matches)
        require(not matches, code)

    raw = path.read_bytes()
    check(raw, "SECRET_IN_ARTIFACT")
    if path.suffix == ".tfplan":
        # Bind the digest and all members (even duplicate names) to the bytes scanned.
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            for item in archive.infolist():
                check(archive.read(item), "SECRET_IN_PLAN_ARCHIVE")
        return digest(raw)


def check_consumer_state(addresses):
    require(
        not any(
            address.startswith("volcenginecc_agentkit_model_gateway_consumer.")
            for address in addresses
        ),
        "LEGACY_CONSUMER_STATE_REQUIRES_REVIEW",
    )


def check_identity_state(addresses, case="s01"):
    require(
        not any(
            address.split("[", 1)[0] == f"volcenginecc_id_{kind}.{case}"
            for address in addresses
            for kind in (
                "workload_pool",
                "workload_identity",
                "api_key_credential_provider",
            )
        ),
        "LEGACY_IDENTITY_STATE_REQUIRES_REVIEW",
    )


class Terraform:
    def __init__(
        self,
        run,
        binary,
        checksum,
        config,
        executable="terraform",
        *,
        root,
        pin_volcenginecc=True,
    ):
        require(
            binary.is_file()
            and os.access(binary, os.X_OK)
            and digest(binary.read_bytes()) == checksum,
            "PROVIDER_BINARY_OR_SHA256",
        )
        self.binary, self.checksum = binary, checksum
        self.run = run
        self.state = run / "terraform.tfstate"
        self.command = [executable, f"-chdir={root}"]
        self.env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("TF_", "VOLCENGINE_"))
            or key in (*CREDENTIALS, "TF_PLUGIN_CACHE_DIR")
        }
        # Do not allow Terraform and verification to silently target different accounts/endpoints.
        self.env["VOLCENGINE_REGION"] = config["region"]
        # Every root binds the byte-identical designated release; --provider-bin
        # is a sha pin (verify_designated_provider), never an escape hatch.
        from engine.bootstrap.official_provider import (
            installation_config,
            installation_root,
        )
        from engine.bootstrap.provider_package import RELEASE

        if RELEASE["distribution"] == "terraform-registry":
            self.env.pop("TF_PLUGIN_CACHE_DIR", None)
        installation = installation_config(
            run, binary, checksum, pin_volcenginecc=pin_volcenginecc
        )
        self.command[1] = "-chdir=" + str(
            installation_root(run, root, checksum, pin_volcenginecc=pin_volcenginecc)
        )
        cli = run / "terraform.rc"
        require(not cli.is_symlink(), "PROVIDER_FILE_SYMLINK")
        cli.write_text(installation)
        self.env.update(
            TF_CLI_CONFIG_FILE=str(cli),
            TF_DATA_DIR=str(run / "tfdata"),
            TF_IN_AUTOMATION="1",
            CHECKPOINT_DISABLE="1",
        )
        self.variables = run / "inputs.tfvars.json"
        self.config = config
        self.variables.write_text(json.dumps(config, indent=2) + "\n")
        self.secrets = [self.env.get(key) for key in CREDENTIALS]
        self.authorization = None

    def set_runtime_model_key(self, key):
        """Accept only the Consumer key independently verified by the caller."""
        require(
            isinstance(key, str)
            and bool(key.strip())
            and key == key.strip()
            and not any(ord(char) < 32 or ord(char) == 127 for char in key),
            "CONSUMER_MODEL_KEY_REQUIRED",
        )
        self.env["TF_VAR_runtime_model_key"] = key
        if key not in self.secrets:
            self.secrets.append(key)

    def call(self, args, *, exits=(0,), stdin=None, env=None):
        if args[0] in ("init", "plan", "apply", "destroy"):
            from engine.bootstrap.official_provider import require_supported_root

            require_supported_root(self.command[1].removeprefix("-chdir="))
        out = subprocess.run(
            self.command + args,
            env=env or self.env,
            input=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if out.returncode not in exits:
            # Terraform details or upstream bodies may contain secrets. Report only safe API codes/IDs.
            candidates = re.findall(
                rb"(?:AgentKit|CP) API error ([A-Za-z0-9_.-]+) \(HTTP\s+(\d+), request\s+([A-Za-z0-9_-]+)\)",
                out.stdout + out.stderr,
            )
            for code, status, request in candidates[:3]:
                emit(
                    "api_failure",
                    code=code.decode(),
                    http=int(status),
                    request_id=request.decode(),
                )
            raise Blocked("TERRAFORM_" + args[0].upper().replace("-", "_") + "_FAILED")
        return out

    def init(self):
        version = json.loads(self.call(["version", "-json"]).stdout)[
            "terraform_version"
        ]
        require(
            re.fullmatch(r"\d+\.\d+\.\d+", version)
            and (1, 11) <= tuple(map(int, version.split(".")[:2])) < (2, 0),
            "TERRAFORM_VERSION",
        )
        self.call(["init", "-input=false", "-lockfile=readonly", "-no-color"])
        from engine.bootstrap.official_provider import require_supported_root

        schema = json.loads(self.call(["providers", "schema", "-json"]).stdout)
        require_supported_root(self.command[1].removeprefix("-chdir="), schema=schema)
        self.call(["validate", "-json"])
        emit("terraform_ready", version=version, provider_sha256=self.checksum)

    def outputs(self):
        values = json.loads(
            self.call(["output", "-json", f"-state={self.state}"]).stdout
        )
        return {
            key: obj["value"] for key, obj in values.items() if not obj.get("sensitive")
        }

    def phase(
        self,
        name,
        allowed,
        account_check,
        *,
        targets=(),
        apply=True,
        require_no_changes=False,
    ):
        plan = self.run / f"{name}.tfplan"
        plan.unlink(missing_ok=True)
        common = [
            "-input=false",
            "-no-color",
            "-lock-timeout=30s",
            f"-state={self.state}",
        ]
        args = [
            "plan",
            *common,
            "-detailed-exitcode",
            f"-var-file={self.variables}",
            f"-out={plan}",
            *[f"-target={a}" for a in targets],
        ]
        start = time.monotonic()
        account_check()
        out = self.call(args, exits=(0, 2))
        scan(plan, self.secrets)
        parsed = json.loads(self.call(["show", "-json", str(plan)]).stdout)
        creates = inspect_plan(
            parsed, allowed, no_changes=require_no_changes, targeted=bool(targets)
        )
        require(not require_no_changes or out.returncode == 0, "POST_APPLY_DRIFT")
        plan_sha = digest(plan.read_bytes())
        emit("plan", phase=name, create=creates, update=0, delete=0, sha256=plan_sha)
        if apply and out.returncode == 2:
            if self.authorization is None:
                require(sys.stdin.isatty(), "PLAN_APPROVAL_REQUIRES_TERMINAL")
                print(
                    f"Review the saved {name} plan at {plan} in a separate terminal. "
                    "Enter its SHA-256 to approve:",
                    file=sys.stderr,
                    flush=True,
                )
                require(sys.stdin.readline().strip() == plan_sha, "PLAN_NOT_APPROVED")
            account_check()
            require(
                parsed.get("applyable") is True
                and plan_sha == digest(plan.read_bytes())
                and self.checksum == digest(self.binary.read_bytes()),
                "PLAN_OR_PROVIDER_CHANGED",
            )
            attempt = None
            if self.authorization is not None:
                attempt = self.authorization.consume(parsed, plan_sha, name)
                emit(
                    "plan_authorized",
                    phase=name,
                    plan_sha256=plan_sha,
                    authorization_sha256=self.authorization.sha,
                )
            from engine.provision.authorization import finish_attempt

            try:
                self.call(["apply", *common, str(plan)])
            except Exception:
                if attempt:
                    finish_attempt(attempt, "failed_requires_new_plan")
                raise
            else:
                if attempt:
                    finish_attempt(attempt, "applied")
            finally:
                for path in (self.state, self.state.with_suffix(".tfstate.backup")):
                    if path.exists():
                        scan(path, self.secrets)
        emit(
            "phase_complete",
            phase=name,
            applied=apply and out.returncode == 2,
            seconds=round(time.monotonic() - start, 2),
        )
