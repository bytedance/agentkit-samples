"""S03 Shared Demo delivery; Terraform owns every resource write."""

import argparse
import asyncio
import json
import os
from pathlib import Path
import re
import sys
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
RUNTIME_ROOT = ROOT / "runtime"
BUILD_INPUTS = RUNTIME_ROOT / "build-inputs.json"
sys.path.insert(1, str(ROOT.parents[1]))  # repository root: shared `engine` package
from engine.provision.customer import (  # noqa: E402
    CustomerCloud,
    CustomerTerraform,
    probe_deployment_tools,
    provisioning_receipt,
    save,
)
from engine.errors import Blocked, digest, emit, require  # noqa: E402
from engine.source_files import engine_sources  # noqa: E402
from engine.provision.cloud import Cloud, request_id, trusted_url  # noqa: E402
from engine.provision.discovery import private_directory  # noqa: E402
from engine.build.cloud_build import BuildBlocked, check_dependencies, install  # noqa: E402
import run_evidence  # noqa: E402

BOOTSTRAP = {
    "volcenginecc_cr_repository.s03[0]",
    "volcenginecc_iam_policy.runtime_key_read[0]",
    "volcenginecc_cr_registry.s03[0]",
    "volcenginecc_cr_name_space.s03[0]",
    "volcenginecc_iam_role.s03[0]",
    "volcenginecc_iam_policy.runtime_supplement[0]",
    "volcenginecc_agentkit_gateway_consumer.s03",
    "volcenginecc_agentkit_gateway_consumer_api_key.s03",
    "volcenginecc_agentkit_model_gateway_consumer_config.s03",
}
BACKEND = {
    "terraform_data.publish_image[0]",
    "volcenginecc_agentkit_runtime.backend[0]",
}
MANAGED_BACKEND = {"terraform_data.publish_image[0]"}
MCP = {
    "volcenginecc_agentkit_mcp_service.s03[0]",
    "volcenginecc_agentkit_mcp_toolset.s03[0]",
    "volcenginecc_agentkit_mcp_toolset.replacement[0]",
}
AGENT = {"volcenginecc_agentkit_runtime.agent[0]"}
OWNED = BOOTSTRAP | BACKEND | MCP | AGENT
PHASES = (
    ("bootstrap", BOOTSTRAP),
    ("backend", BACKEND),
    ("mcp", MCP),
    ("agent", AGENT),
)
# Evidence fields a failed report may keep, after the same secret scan as a passed report.
FAILED_REPORT_EVIDENCE = (
    "provider_sha256",
    "provisionedBy",
    "delivery_run",
    "stage_durations",
    "mcp_checks",
    "requests",
    "runtime_read_request_id",
    "outputs",
    "trace_status",
    "trace",
)
ORDER_TOOL = "sample-order-tools_lookup_order"
# Current run only: the Terraform wrapper (its known secrets and last inspected plan).
_RUN = {}


class Terraform(CustomerTerraform):
    def __init__(self, run, binary, checksum, *args, **kwargs):
        from input_binding import preserve, select_provider

        preserve(run)
        select_provider(run, binary, checksum)
        super().__init__(run, binary, checksum, *args, **kwargs)

    def scope_input_config(self):
        from input_binding import scope_config

        return scope_config(self)

    def _scan_delivery_artifact(self, path):
        from engine.provision.terraform import scan

        labels = {
            self.env.get(name): label
            for name, label in (
                ("VOLCENGINE_ACCESS_KEY", "execution-access-key"),
                ("VOLCENGINE_SECRET_KEY", "execution-secret-key"),
                ("VOLCENGINE_SESSION_TOKEN", "execution-session-token"),
            )
            if self.env.get(name)
        }
        for label, indices in getattr(self, "_secret_categories", {}).items():
            for index in indices:
                labels[self.secrets[index]] = label
        kind = {
            "terraform.tfstate": "state",
            "terraform.tfstate.backup": "state-backup",
        }.get(path.name, "saved-plan" if path.suffix == ".tfplan" else "artifact")

        def on_match(code, matches):
            emit(
                "s03_credential_scan_blocked",
                code=code,
                artifact_kind=kind,
                credential_categories=sorted(
                    {labels.get(self.secrets[i], "unclassified") for i in matches}
                ),
            )

        scan(path, self.secrets, on_match=on_match)

    def provenance_input_digest(self):
        from input_binding import provenance_digest

        return provenance_digest(self)

    def _current_image_marker(self):
        from engine.build.runtime_wheels import INSTALLER, artifact_hashes

        context = Path(self.config["build_context"])
        files = json.loads(BUILD_INPUTS.read_text())
        fingerprint = digest(
            ":".join(
                [
                    *[digest((context / name).read_bytes()) for name in files],
                    *[
                        digest((ROOT.parents[1] / "engine" / name).read_bytes())
                        for name in ("runtime_model_key.py", "runtime_mcp_key.py")
                    ],
                    digest(INSTALLER.read_bytes()),
                    *artifact_hashes(context),
                    "linux/amd64",
                    "0.57.4",
                    digest(
                        (ROOT.parents[1] / "modules/cloud-pipeline.yaml").read_bytes()
                    ),
                ]
            ).encode()
        )
        publisher = digest(
            ":".join(
                digest(path.read_bytes())
                for path in (
                    ROOT / "terraform/image_artifact.py",
                    ROOT.parents[1] / "engine/build/cloud_image.py",
                    ROOT.parents[1] / "engine/build/cloud_build.py",
                    INSTALLER,
                )
            ).encode()
        )
        prefix = (
            f"{self.config['registry']}-{self.config['region']}.cr.volces.com/"
            f"{self.config['namespace']}/{self.config['run_name']}:s03-"
        )
        tag = prefix + fingerprint[:24]
        return {
            "input": {"tag": tag},
            "triggers_replace": [tag, fingerprint, publisher],
        }

    def call(self, args, *, exits=(0,), stdin=None, env=None):
        out = super().call(args, exits=tuple(range(256)), stdin=stdin, env=env)
        if out.returncode not in exits:
            # Retain fixed diagnostic labels before the generic shell error.
            # Never persist raw Terraform output, request bodies or State.
            raw = (out.stdout + b"\n" + out.stderr).decode(errors="replace")
            rows = re.findall(
                r"\b(?:initialize|initialized|tools_list|model)/"
                r"(?:dns|connection|deadline|timeout|transport|invalid_result|invalid_shape|"
                r"real_key_unavailable|invalid_tool_schema|http_[0-9]{3}_or_"
                r"(?:protocol|body)_invalid)\b",
                raw,
            )
            attempts = re.findall(r"\bproof_attempts=([0-9]+)\b", raw)
            lines = raw.splitlines()
            errors = []
            for index, line in enumerate(lines):
                # Keep only the short Error blocks with known secrets removed; never the raw output.
                if not re.match(r"\s*Error:\s*\S", line) or len(errors) >= 6:
                    continue
                excerpt = [line.strip()]
                for follow in lines[index + 1 : index + 12]:
                    if re.match(r"\s*Error:", follow):
                        break
                    excerpt += [follow.strip()] if follow.strip() else []
                excerpt = excerpt[:8]
                for secret in getattr(self, "secrets", []):
                    excerpt = [item.replace(secret, "[REDACTED]") for item in excerpt]
                # Long opaque values may be credentials; 32-character uppercase hex are request IDs.
                errors.append(
                    [
                        re.sub(
                            r"\b(?![0-9A-F]{32}\b)[A-Za-z0-9]{28,}\b", "[MASKED]", item
                        )[:600]
                        for item in excerpt
                    ]
                )
            save(
                self.run / "terraform-failure.json",
                {
                    "schema_version": 1,
                    "scenario": "s03",
                    "observed_at": int(time.time()),
                    "operation": args[0],
                    "exit_code": out.returncode,
                    "mcp_failures": rows,
                    "proof_attempts": [int(x) for x in attempts],
                    "last_mcp_failure": rows[-1] if rows else "UNKNOWN",
                    "terraform_errors": errors,
                },
                self.secrets,
            )
            raise Blocked("TERRAFORM_" + args[0].upper().replace("-", "_") + "_FAILED")
        return out

    def _inspect_customer_plan(self, name, parsed, allowed, **options):
        from recovery import authorize

        self.last_plan = (
            name,
            parsed,
        )  # reused for the scope draft; never persisted as-is
        supported = {"backend": BACKEND, "mcp": MCP, "agent": AGENT}.get(name, set())
        remaining, recovered = [], []
        for row in parsed.get("resource_changes", []):
            change = row["change"]
            actions, address = change["actions"], row["address"]
            require(not change.get("importing"), "S03_RECOVERY_IMPORT_UNSUPPORTED")
            if address == "volcenginecc_iam_policy.runtime_key_read[0]" and actions != [
                "no-op"
            ]:
                after = change.get("after") or {}
                roles = after.get("policy_roles") or []
                require(
                    self.config.get("runtime_role_create") is True
                    and json.loads(after.get("policy_document") or "{}")
                    == {
                        "Statement": [
                            {
                                "Effect": "Allow",
                                "Action": [
                                    "agentkit:GetGatewayConsumerApiKey",
                                    "agentkit:GetMCPToolset",
                                ],
                                "Resource": ["*"],
                            }
                        ]
                    }
                    and after.get("policy_type") == "Custom"
                    and after.get("policy_name")
                    == self.config["run_name"][:40]
                    + "-"
                    + digest(self.config["run_name"].encode())[:8]
                    + "-key-read"
                    and len(roles) == 1
                    and roles[0].get("name") == self.config["role_name"]
                    and not roles[0].get("policy_scope"),
                    "S03_RUNTIME_KEY_POLICY_SCOPE_CHANGED",
                )
            if address in {
                "volcenginecc_agentkit_runtime.backend[0]",
                "volcenginecc_agentkit_runtime.agent[0]",
            }:
                require(
                    actions != ["create"]
                    or (change.get("after") or {}).get("release_enable") is None,
                    "S03_RUNTIME_CREATE_UPDATE_FIELD",
                )
            if actions not in (["update"], ["delete", "create"]):
                remaining.append(row)
                continue
            require(
                not options.get("no_changes")
                and row.get("mode") == "managed"
                and address in supported
                and address in allowed
                and row.get("type") == address.split(".")[0]
                and not row.get("previous_address"),
                "S03_RECOVERY_PLAN_OUTSIDE_SCOPE",
            )
            authorize(self, address, actions)
            if address == "terraform_data.publish_image[0]":
                before, after = change.get("before") or {}, change.get("after") or {}
                expected = self._current_image_marker()
                prefix = expected["input"]["tag"][:-24]
                require(
                    actions == ["delete", "create"]
                    and row.get("type") == "terraform_data"
                    and row.get("action_reason")
                    in ("replace_because_tainted", "replace_because_cannot_update")
                    and after.get("input") == expected["input"]
                    and after.get("triggers_replace") == expected["triggers_replace"]
                    and isinstance(before.get("input"), dict)
                    and re.fullmatch(
                        re.escape(prefix) + "[a-f0-9]{24}",
                        before["input"].get("tag", ""),
                    )
                    and isinstance(before.get("triggers_replace"), list)
                    and before["triggers_replace"],
                    "S03_LOCAL_IMAGE_RECOVERY_SCOPE_CHANGED",
                )
            recovered.append(address)
        created = super()._inspect_customer_plan(
            name, {**parsed, "resource_changes": remaining}, allowed, **options
        )
        return sorted(created + recovered)

    def _customer_plan_counts(self, name, parsed, changes):
        rows = [
            row
            for row in parsed.get("resource_changes", [])
            if row.get("mode") == "managed"
        ]
        counts = {
            verb: sum(verb in row["change"]["actions"] for row in rows)
            for verb in ("create", "update", "delete")
        }
        local = [row for row in rows if row.get("type") == "terraform_data"]
        counts.update(
            local_replace=sum(
                row["change"]["actions"] == ["delete", "create"] for row in local
            ),
            cloud_create=sum(
                "create" in row["change"]["actions"] for row in rows if row not in local
            ),
            cloud_delete=sum(
                "delete" in row["change"]["actions"] for row in rows if row not in local
            ),
        )
        return counts

    @staticmethod
    def implementation_digest():
        from engine.bootstrap.provider_package import MANIFEST_PATH

        files = [
            ROOT / "deploy.py",
            *(ROOT / "delivery").glob("*.py"),
            ROOT / "delivery/requirements-delivery.txt",
            BUILD_INPUTS,
            *[RUNTIME_ROOT / name for name in json.loads(BUILD_INPUTS.read_text())],
            *ROOT.glob("terraform/*.tf"),
            ROOT / "terraform/image_artifact.py",
            ROOT / "terraform/.terraform.lock.hcl",
            *engine_sources(ROOT.parents[1]),
            ROOT.parents[1] / "engine/requirements.txt",
            MANIFEST_PATH,
            ROOT.parents[1] / "modules/cloud-pipeline.yaml",
            ROOT.parents[1] / "modules/cloud-pipeline-parameters.json",
            ROOT.parents[1] / "deploy.py",
            *[
                path
                for name in ("model-dependencies", "build-dependencies")
                for path in (ROOT.parents[1] / "modules" / name).rglob("*.tf")
                if ".terraform" not in path.parts
            ],
        ]
        return digest(
            "\n".join(
                f"{p.relative_to(ROOT.parents[1])}:{digest(p.read_bytes())}"
                for p in sorted(set(files))
            ).encode()
        )


def runtime(cloud, resource_id):
    obj, _, headers = cloud.agent("GetRuntime", {"RuntimeId": resource_id})
    require(
        isinstance(obj, dict)
        and obj.get("RuntimeId") == resource_id
        and obj.get("Status") == "Ready",
        "S03_RUNTIME_READBACK",
    )
    auth = obj.get("AuthorizerConfiguration", {}).get("KeyAuth", {})
    keys = auth.get("ApiKeys")
    if keys is not None:
        require(
            isinstance(keys, list) and len(keys) == 1 and isinstance(keys[0], dict),
            "S03_RUNTIME_KEY_AMBIGUOUS",
        )
        key = keys[0].get("Key")
    else:
        key = auth.get("ApiKey")
    require(
        isinstance(key, str) and key and not any(c in key for c in "\x00\r\n"),
        "S03_RUNTIME_KEY_UNAVAILABLE",
    )
    return obj, key, request_id(headers)


def toolset(cloud, resource_id):
    from engine.verify.mcp_probe import public_toolset_endpoint, read_toolset

    obj, receipt = read_toolset(cloud, resource_id, prefix="S03")
    keys = (
        obj.get("AuthorizerConfiguration", {})
        .get("Authorizer", {})
        .get("KeyAuth", {})
        .get("ApiKeys")
    )
    require(
        isinstance(keys, list) and len(keys) == 1 and isinstance(keys[0], dict),
        "S03_TOOLSET_KEY_AMBIGUOUS",
    )
    key = keys[0].get("Key")
    require(
        isinstance(key, str) and key and not any(c in key for c in "\x00\r\n"),
        "S03_TOOLSET_KEY_UNAVAILABLE",
    )
    return {**obj, "Endpoint": public_toolset_endpoint(obj, prefix="S03")}, key, receipt


def managed_backend(cloud, cfg, values):
    """Read the Service-owned backend; only a real tool call proves its behavior."""
    obj, _, headers = cloud.agent(
        "GetMCPService", {"MCPServiceId": values["service_id"]}
    )
    obj = obj.get("MCPService", obj) if isinstance(obj, dict) else obj
    require(
        isinstance(obj, dict)
        and obj.get("MCPServiceId") == values["service_id"]
        and obj.get("Name") == cfg["run_name"] + "-service"
        and obj.get("BackendType") == "CustomPrivate"
        and obj.get("Status") == "Ready",
        "S03_MANAGED_BACKEND_BINDING",
    )
    backend = obj.get("BackendConfiguration") or {}
    custom = backend.get("CustomMcpConfiguration")
    legacy = backend.get("CustomMCPConfiguration")
    require(
        custom is None or legacy is None or custom == legacy,
        "S03_MANAGED_BACKEND_IMAGE_BINDING",
    )
    custom = custom if custom is not None else legacy or {}
    package = custom.get("PrivatePackage") or {}
    require(
        package.get("ImageUrl") == values["image_tag"]
        and package.get("Command") == "python /app/backend_app.py"
        and isinstance(custom.get("FunctionId"), str)
        and bool(custom["FunctionId"]),
        "S03_MANAGED_BACKEND_IMAGE_BINDING",
    )
    return {
        "backend_type": "CustomPrivate",
        "service_id": values["service_id"],
        "function_id": custom["FunctionId"],
        "request_id": request_id(headers),
        "behavior": "pending-tool-call",
    }


def require_backend_catalog(names):
    require(
        isinstance(names, list)
        and all(isinstance(name, str) and name for name in names)
        and len(names) == len(set(names))
        and "lookup_order" in names,
        "S03_BACKEND_TOOL_SCOPE",
    )
    return {"status": "passed", "tool_names": names}


async def backend_tool_catalog(url, key):
    from engine.verify.mcp_probe import session
    from gateway_http import async_transport

    async with session(url, key, transport=async_transport()) as client:
        await client.initialize()
        tools = await client.list_tools()
        return require_backend_catalog([tool.name for tool in tools.tools])


def preflight_scope(args, directory, image, roles, route, build):
    from engine.provision import scope_draft
    from engine.provision.authorization import launch_selection_digest
    from engine.provision.model_dependencies import model_actions

    addresses = (
        BOOTSTRAP
        | MANAGED_BACKEND
        | (MCP - {"volcenginecc_agentkit_mcp_toolset.replacement[0]"})
        | AGENT
    )
    for keep, address in (
        (image["existing_registry"], "volcenginecc_cr_registry.s03[0]"),
        (image["existing_namespace"], "volcenginecc_cr_name_space.s03[0]"),
        (roles, "volcenginecc_iam_role.s03[0]"),
        (roles, "volcenginecc_iam_policy.runtime_key_read[0]"),
        (True, "volcenginecc_iam_policy.runtime_supplement[0]"),
    ):
        if keep:
            addresses.discard(address)
    model = (
        model_actions(run_evidence.read(directory / "model-dependencies/config.json"))
        if route is None
        else set()
    )
    removable = addresses | model
    if build is None:
        config = run_evidence.read(directory / "build-dependencies/config.json")
        addresses.update(
            address
            for address, field in (
                ("volcenginecc_tos_bucket.build[0]", "tos_bucket"),
                ("volcenginecc_cp_workspace.build[0]", "cp_workspace_id"),
                ("volcenginecc_cp_pipeline.build[0]", "cp_pipeline_id"),
            )
            if config[field] is None
        )
    draft, summary = scope_draft.build_draft(
        {},
        scenario="s03",
        run_dir=str(directory),
        account_id=args.account_id,
        region=args.region,
        expected_later_actions={
            a: ["create"] + (["delete"] if a in removable else [])
            for a in sorted(addresses | model)
        },
        launch_selection_sha256=launch_selection_digest(args, "s03"),
        suggested_max_model_tokens=args.token_quota,
        suggested_budget_cny=args.budget_cny,
        suggested_max_apply_attempts=12,
    )
    path = directory / f"scope-draft-preflight-{draft['draft_sha256'][:12]}.json"
    scope_draft.write_private(
        path, scope_draft.dumps_authorization(draft), reuse_existing=True
    )
    print(scope_draft.render_summary(summary), file=sys.stderr)
    print(
        f"范围草稿：{path}；默认新建模型时确认命令需带 --include-destructive",
        file=sys.stderr,
    )
    return path


def _created_phase(report, tf, name, allowed, check, **options):
    review = _timed(report, name, tf.phase, name, allowed, check, **options)
    if isinstance(review, dict):
        run_evidence.record_creation(tf, name, review)
    provisioning_receipt(tf, record_phase=name)


def discover(args, directory):
    from engine.provision.model_dependencies import require_preview_route, select
    from engine.provision.authorization import SCOPE_ENV, check_launch_scope_selection

    require(
        bool(args.gateway_id) == bool(args.model_provider_id),
        "MODEL_REFERENCE_PAIR_REQUIRED",
    )
    if args.mode == "deploy":
        check_launch_scope_selection(args, "s03")
    path = directory / "profile.json"
    marker = directory / "input.sha256"
    require(not path.is_symlink() and not marker.is_symlink(), "S03_PROFILE_SYMLINK")
    if path.exists():
        cfg = json.loads(path.read_text())
        require(
            isinstance(cfg, dict)
            and cfg.get("schema_version") == 1
            and marker.is_file()
            and marker.read_text() == digest(path.read_bytes()),
            "S03_PROFILE_BINDING_INVALID",
        )
        require(
            cfg["account_id"] == args.account_id and cfg["region"] == args.region,
            "S03_RUN_INPUT_CHANGED",
        )
        for name in ("run_name", "role_name", "registry", "namespace"):
            require(getattr(args, name) in (None, cfg[name]), "S03_RUN_INPUT_CHANGED")
        for name, field in (
            ("model_name", "model_name"),
            ("gateway_id", "gateway_id"),
            ("model_provider_id", "provider_id"),
        ):
            require(
                getattr(args, name) in (None, cfg["route"][field]),
                "S03_RUN_INPUT_CHANGED",
            )
        require(args.token_quota == cfg["token_quota"], "S03_RUN_INPUT_CHANGED")
        require(
            isinstance(cfg.get("cloud_build"), dict),
            "S03_PROFILE_CLOUD_BUILD_MIGRATION_REQUIRED",
        )
        for name in ("tos_bucket", "cp_workspace_id", "cp_pipeline_id"):
            require(
                getattr(args, name, None) in (None, cfg["cloud_build"].get(name)),
                "S03_RUN_INPUT_CHANGED",
            )
        if cfg.get("upstream_key_storage") == "private-terraform-artifacts":
            require(
                require_preview_route(directory, cfg["route"]),
                "MODEL_PREVIEW_RECONCILIATION_REQUIRED",
            )
        return cfg
    require(
        not marker.exists() and not (directory / "terraform.tfstate").exists(),
        "S03_UNBOUND_EXISTING_STATE",
    )
    require(0 < args.token_quota <= 100000, "S03_TOKEN_QUOTA_INVALID")
    cloud = CustomerCloud({"region": args.region}, args.account_id, os.environ)
    cloud.account()
    image = cloud.image_targets(args)
    roles = cloud.runtime_roles(args, require_mcp_key=True)
    require(not args.role_name or roles, "S03_SELECTED_RUNTIME_ROLE_NOT_FOUND")
    if args.mode in ("deploy", "preflight"):
        probe_deployment_tools(
            args, Terraform, root=ROOT / "terraform", check=check_deployment_tools
        )
        install(directory / "tools")
    from engine.provision.build_dependencies import ensure

    build_args = argparse.Namespace(
        **(
            vars(args)
            | {
                "plan_approval": [
                    value
                    for value in args.plan_approval
                    if value.startswith("build-dependencies=")
                ]
            }
        )
    )
    build = ensure(build_args, cloud, scenario="s03", preflight_only=True)
    awaiting_scope = (
        args.mode == "deploy"
        and not args.model_provider_id
        and not os.environ.get(SCOPE_ENV)
    )
    model_args = (
        argparse.Namespace(**(vars(args) | {"mode": "preflight"}))
        if awaiting_scope
        else args
    )
    route = select(
        model_args, cloud, scenario="s03", after_creation=run_evidence.record_creation
    )
    if args.mode == "preflight" or awaiting_scope and route is None:
        _RUN["scope_draft"] = preflight_scope(
            args, directory, image, roles, route, build
        )
        if awaiting_scope:
            raise Blocked("SCOPE_AUTHORIZATION_REQUIRED")
        return None
    if build is None:
        build = ensure(build_args, cloud, scenario="s03")
    run_name = args.run_name or "s03-" + uuid4().hex[:16]
    cfg = {
        "schema_version": 1,
        "account_id": args.account_id,
        "region": args.region,
        "run_name": run_name,
        "backend_type": "CustomPrivate",
        "role_name": roles[0] if roles else run_name + "-runtime",
        "runtime_role_create": not bool(roles),
        "existing_registry": image["existing_registry"],
        "existing_namespace": image["existing_namespace"],
        "public_endpoint": bool(image.get("public_endpoint", False)),
        "registry": image["registry"],
        "namespace": image["namespace"],
        "route": route,
        "token_quota": args.token_quota,
        "cloud_build": build,
    }
    if not args.model_provider_id:
        cfg["upstream_key_storage"] = "private-terraform-artifacts"
    save(
        path,
        cfg,
        [os.environ.get(k) for k in ("VOLCENGINE_ACCESS_KEY", "VOLCENGINE_SECRET_KEY")],
    )
    marker.write_text(digest(path.read_bytes()))
    return cfg


def inputs(cfg):
    route = cfg["route"]
    return {
        k: cfg[k] for k in ("region", "run_name", "role_name", "registry", "namespace")
    } | {
        **({"backend_type": cfg["backend_type"]} if "backend_type" in cfg else {}),
        "runtime_role_create": cfg.get("runtime_role_create", False),
        "runtime_role_policy_document": cfg.get("runtime_role_policy_document"),
        "existing_registry": cfg.get("existing_registry", True),
        "existing_namespace": cfg.get("existing_namespace", True),
        "public_endpoint": cfg.get("public_endpoint", False),
        "build_context": str(RUNTIME_ROOT),
        "cloud_build": cfg["cloud_build"],
        "enable_backend": True,
        "enable_mcp": True,
        "enable_agent": True,
        "exclusive_gateway_create": cfg.get("exclusive_gateway_create"),
        "toolset_replacement": cfg.get("toolset_replacement", False),
        "retire_original_toolset": cfg.get("retire_original_toolset", False),
        "mcp_key_version": cfg.get("mcp_key_version", 1),
        "model": {
            "name": route["model_name"],
            "api_base": route["api_base_url"],
            "gateway_id": route["gateway_id"],
            "provider_id": route["provider_id"],
            "token_quota": cfg["token_quota"],
        },
    }


async def agent_request(url, key, probe_id, tf):
    """Wait for a real-key read-only lookup before testing authentication denials."""
    import httpx
    from gateway_http import async_transport

    deadline = time.monotonic() + 600
    attempts = []
    try:
        async with (
            asyncio.timeout(600),
            httpx.AsyncClient(
                timeout=180,
                trust_env=False,
                follow_redirects=False,
                transport=async_transport(),
            ) as http,
        ):
            for attempt in range(1, 61):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise Blocked("S03_AGENT_READINESS_DEADLINE")
                response = None
                trace_id, trace_parent_id = uuid4().hex, uuid4().hex[:16]
                started_at = time.time()
                row = {
                    "attempt": attempt,
                    "real_key_used": True,
                    "observed_at": started_at,
                    "trace_id": trace_id,
                    "trace_parent_id": trace_parent_id,
                }
                try:
                    response = await http.post(
                        url,
                        json={"probe_id": probe_id},
                        headers={
                            "Authorization": "Bearer " + key,
                            "traceparent": f"00-{trace_id}-{trace_parent_id}-01",
                        },
                        timeout=min(180, remaining),
                    )
                    row.update(
                        http=response.status_code,
                        request_id=request_id(response.headers),
                    )
                except (httpx.ConnectError, httpx.TimeoutException) as exc:
                    row.update(http=None, error_type=type(exc).__name__)
                attempts.append(row)
                save(
                    tf.run / "agent-readiness-checks.json",
                    {"schema_version": 1, "attempts": attempts},
                    tf.secrets,
                )
                if response is not None and response.status_code == 200:
                    require(time.monotonic() < deadline, "S03_AGENT_READINESS_DEADLINE")
                    return response, trace_id, trace_parent_id, started_at
                if response is not None and (
                    response.status_code not in (502, 503, 504) or attempt == 60
                ):
                    agent_business_evidence(response, probe_id, tf)
                require(
                    response is None or response.status_code in (502, 503, 504),
                    "S03_AGENT_INVOKE_FAILED",
                )
                if attempt == 60:
                    raise Blocked("S03_AGENT_READINESS_DEADLINE")
                await asyncio.sleep(min(10, max(0, deadline - time.monotonic())))
    except TimeoutError:
        save(
            tf.run / "agent-readiness-checks.json",
            {
                "schema_version": 1,
                "attempts": attempts,
                "status": "blocked",
                "code": "S03_AGENT_READINESS_DEADLINE",
            },
            tf.secrets,
        )
        raise Blocked("S03_AGENT_READINESS_DEADLINE") from None


def agent_business_evidence(response, probe_id, tf):
    """Persist bounded diagnostic facts before any response assertion can fail."""
    raw = response.content
    within_limit = len(raw) <= 1024 * 1024
    result = None
    if within_limit:
        try:
            result = response.json()
        except (ValueError, UnicodeError, RecursionError):
            pass
    obj = result if isinstance(result, dict) else {}
    output = obj.get("output")
    output = output if isinstance(output, dict) else {}
    answer = output.get("answer")
    rows = output.get("tool_results")
    rows = rows if isinstance(rows, list) else []
    row = rows[0] if len(rows) == 1 and isinstance(rows[0], dict) else {}
    tool_response = row.get("response")
    tool_response = tool_response if isinstance(tool_response, dict) else {}
    expected_sha = digest((RUNTIME_ROOT / "runtime_app.py").read_bytes())
    checks = {
        "http_200": response.status_code == 200,
        "body_within_limit": within_limit,
        "json_object": isinstance(result, dict),
        "status_passed": obj.get("status") == "passed",
        "probe_id_matches": obj.get("probe_id") == probe_id,
        "application_sha256_matches": obj.get("application_sha256") == expected_sha,
        "output_object": isinstance(obj.get("output"), dict),
        "called_tools_match": output.get("called_tools") == [ORDER_TOOL],
        "answer_nonempty": isinstance(answer, str) and bool(answer.strip()),
        "order_result_matches": len(rows) == 1
        and tool_response.get("structuredContent")
        == {"order_id": "DEMO-1001", "status": "shipped"},
    }
    # Remote strings, answers, headers and tool bodies can contain credentials.
    # Retain only fixed labels, hashes and assertion results, never raw content.
    actual_sha = obj.get("application_sha256")
    code = obj.get("code")
    remote_request_id = request_id(response.headers)
    safe_request_id = (
        remote_request_id
        if isinstance(remote_request_id, str)
        and re.fullmatch("[a-zA-Z0-9_-]{1,128}", remote_request_id)
        and not any(secret and secret in remote_request_id for secret in tf.secrets)
        else None
    )
    evidence = {
        "schema_version": 1,
        "scenario": "s03",
        "observed_at": time.time(),
        "probe_id": probe_id,
        "http": response.status_code,
        "response_bytes": len(raw),
        "response_sha256": digest(raw),
        "request_id": safe_request_id,
        "request_id_sha256": digest(str(remote_request_id or "").encode()),
        "expected_application_sha256": expected_sha,
        "actual_application_sha256": actual_sha
        if isinstance(actual_sha, str) and re.fullmatch("[a-f0-9]{64}", actual_sha)
        else None,
        "application_status": obj.get("status")
        if obj.get("status") in ("passed", "blocked")
        else "UNKNOWN",
        "application_code": code
        if code in ("S03_INPUT_INVALID", "S03_INVOCATION_FAILED")
        else "UNKNOWN",
        "checks": {
            name: "pass" if passed else "fail" for name, passed in checks.items()
        },
        "failed_checks": [name for name, passed in checks.items() if not passed],
        "status": "passed" if all(checks.values()) else "blocked",
    }
    save(tf.run / "agent-business-checks.json", evidence, tf.secrets)
    return result, checks


def register_credential(tf, label, *secrets):
    if not hasattr(tf, "_secret_categories"):
        tf._secret_categories = {}
    indices = tf._secret_categories.setdefault(label, [])
    indices.extend(range(len(tf.secrets), len(tf.secrets) + len(secrets)))
    tf.secrets.extend(secrets)


def verify(cloud, tf, cfg, values, report):
    import httpx
    from gateway_http import transport

    obj, key, receipt = runtime(cloud, values["agent_id"])
    register_credential(tf, "agent-inbound-key", key, "Bearer " + key)
    require(
        obj["Name"] == cfg["run_name"] + "-agent"
        and obj.get("CurrentVersionType") == "Formal"
        and not obj.get("MCPToolsetId"),
        "S03_AGENT_BINDING",
    )
    for artifact in (tf.state, tf.state.with_suffix(".tfstate.backup")):
        if artifact.is_file():
            tf._scan_delivery_artifact(artifact)
    endpoint = trusted_url(obj["Endpoint"])
    from engine.verify import security_probe as security

    identity = security.target(
        "s03", values["agent_id"], endpoint, version=obj.get("CurrentVersionNumber")
    )
    security.ensure_no_failure(tf.run, identity)
    requests = report.setdefault("requests", [])
    with httpx.Client(
        timeout=180, trust_env=False, follow_redirects=False, transport=transport()
    ) as http:
        for name, credential in (
            ("missing-key", None),
            ("wrong-key", uuid4().hex),
        ):
            headers = {"Authorization": "Bearer " + credential} if credential else {}
            try:
                denial = security.check(
                    lambda: security.httpx_response(
                        http, endpoint + "/invoke", headers=headers
                    ),
                    tf.run,
                    identity,
                    secrets=tf.secrets,
                )
            except security.AuthenticationFailure as exc:
                requests.append(
                    {
                        "case": name,
                        "http": exc.security_event.get("http"),
                        "request_id": exc.security_event.get("request_id"),
                    }
                )
                save(
                    tf.run / "agent-auth-checks.json",
                    {"schema_version": 1, "requests": requests},
                    tf.secrets,
                )
                raise
            requests.append(
                {
                    "case": name,
                    "http": denial["http"],
                    "request_id": denial["request_id"],
                }
            )
            save(
                tf.run / "agent-auth-checks.json",
                {"schema_version": 1, "requests": requests},
                tf.secrets,
            )
        verify_key_references(cloud, tf, cfg, values, obj)
        probe_id = str(uuid4())
        response, trace_id, trace_parent_id, started_at = asyncio.run(
            agent_request(endpoint + "/invoke", key, probe_id, tf)
        )
        result, business_checks = agent_business_evidence(response, probe_id, tf)
        require(
            all(
                business_checks[name]
                for name in ("http_200", "body_within_limit", "json_object")
            ),
            "S03_AGENT_INVOKE_FAILED",
        )
        model_request_id = request_id(response.headers)
        require(
            all(
                passed
                for name, passed in business_checks.items()
                if name != "order_result_matches"
            ),
            "S03_AGENT_BUSINESS_FAILED",
        )
        require(business_checks["order_result_matches"], "S03_ORDER_RESULT_FAILED")
        requests.append(
            {
                "case": "model-order-lookup",
                "http": 200,
                "probe_id": probe_id,
                "trace_id": trace_id,
                "trace_parent_id": trace_parent_id,
                "observed_at": started_at,
                "request_id": model_request_id,
                "result": result,
                "business_verified": True,
            }
        )
    from engine.verify import runtime_trace

    trace = runtime_trace.lookup(
        cloud,
        trace_id,
        started_at,
        values["agent_id"],
        model=cfg["route"]["model_name"],
        tools=(ORDER_TOOL,),
        trace_parent_id=trace_parent_id,
    )
    report.update(
        runtime_read_request_id=receipt,
        outputs=values,
        trace_status="passed" if trace["matched"] else "blocked",
        trace=trace,
        subject_isolation="not-verified",
    )


async def mcp_business_check(url, key, fixture, mode):
    """Bound read-only initialize retries; keep every failed attempt as evidence."""
    from probe import invoke

    attempts = []
    checks = []
    budget, limit = (600, 60) if mode == "allow" else (30, 3)
    try:
        async with asyncio.timeout(budget):
            for attempt in range(1, limit + 1):
                started_at, started = time.time(), time.monotonic()
                checks = await invoke(
                    url,
                    key,
                    "sample-order-tools_lookup_order",
                    fixture["request"],
                    ["sample-order-tools_lookup_order"],
                    fixture["result"],
                    mode,
                )
                attempts.append(
                    {
                        "mode": mode,
                        "attempt": attempt,
                        "checks": checks,
                        "started_at": started_at,
                        "finished_at": time.time(),
                        "elapsed_seconds": round(time.monotonic() - started, 3),
                    }
                )
                failed = [row for row in checks if row.get("status") != "pass"]
                retryable = failed and all(
                    row.get("stage") == "initialize"
                    and row.get("http_status") in (None, 502, 503, 504)
                    for row in failed
                )
                if not retryable or attempt == limit:
                    break
                delay = min(5 * attempt, 10)
                attempts[-1]["retry_delay_seconds"] = delay
                await asyncio.sleep(delay)
    except TimeoutError:
        checks = [{"check": mode, "status": "blocked", "reason": "MCP_CHECK_DEADLINE"}]
        attempts.append({"mode": mode, "attempt": len(attempts) + 1, "checks": checks})
    return checks, attempts


def check_deployment_tools(tf):
    schema = json.loads(tf.call(["providers", "schema", "-json"]).stdout)
    resources = schema["provider_schemas"][
        "registry.terraform.io/volcengine/volcenginecc"
    ]["resource_schemas"]
    check_runtime_key_schema(resources)
    attrs = (
        resources.get("volcenginecc_agentkit_mcp_service", {})
        .get("block", {})
        .get("attributes", {})
    )
    custom = (
        attrs.get("backend_configuration", {})
        .get("nested_type", {})
        .get("attributes", {})
        .get("custom_mcp_configuration", {})
        .get("nested_type", {})
        .get("attributes", {})
    )
    package = (
        custom.get("private_package", {}).get("nested_type", {}).get("attributes", {})
    )
    require(
        all(
            package.get(name, {}).get("type") == "string"
            for name in ("image_url", "command")
        )
        and custom.get("function_id", {}).get("computed") is True
        and attrs.get("role_name", {}).get("type") == "string",
        "S03_MANAGED_BACKEND_SCHEMA_REQUIRED",
    )


def check_runtime_key_schema(resources):
    attrs = (
        resources.get("volcenginecc_agentkit_runtime", {})
        .get("block", {})
        .get("attributes", {})
    )
    fields = attrs.get("envs", {}).get("nested_type", {}).get("attributes", {})
    require(
        all(fields.get(name, {}).get("type") == "string" for name in ("key", "value")),
        "S03_RUNTIME_REFERENCE_SCHEMA_REQUIRED",
    )


def _timed(report, name, function, *args, **kwargs):
    started = time.monotonic()
    result = function(*args, **kwargs)
    report.setdefault("stage_durations", []).append(
        {"name": name, "duration_ms": round((time.monotonic() - started) * 1000)}
    )
    return result


def execute(args, report):
    directory = private_directory(args.run_dir)
    from engine.provision.authorization import SCOPE_ENV

    first_started = time.monotonic()
    cold = (
        run_evidence.start_cold(directory, args, Terraform.implementation_digest())
        if args.mode == "deploy" and (os.environ.get(SCOPE_ENV) or args.plan_approval)
        else None
    )
    if args.mode in ("preflight", "deploy"):
        from engine.build.runtime_wheels import MANIFEST, WheelError, prepare

        try:
            artifacts = prepare(
                RUNTIME_ROOT / MANIFEST, directory / "tools" / "runtime-wheels"
            )
        except WheelError as exc:
            raise Blocked(f"S03_{exc}") from None
        report["wheel_artifacts_verified"] = len(artifacts)
    cfg = discover(args, directory)
    if cfg is None:
        require(args.mode == "preflight", "S03_MODEL_ROUTE_REQUIRED")
        report.update(
            status="preflight-passed",
            scope_draft=str(_RUN["scope_draft"]),
            model_route="referenced" if args.model_provider_id else "pending-creation",
            route_dependent_checks="pending",
        )
        return
    require(
        cfg.get("backend_type", "Domain") == "CustomPrivate",
        "S03_MCP_BACKEND_CREDENTIAL_PATH_UNAVAILABLE",
    )
    if cfg.get("upstream_key_storage") == "private-terraform-artifacts":
        report["upstream_key_storage"] = "private-terraform-artifacts"
    report["delivery_run"] = cfg["run_name"]
    model, quota = cfg["route"], {"time_window": 60, "value": cfg["token_quota"]}
    image = {
        "registry": cfg["registry"],
        "namespace": cfg["namespace"],
        "repository": cfg["run_name"],
    }
    cloud = Cloud(
        {
            "region": cfg["region"],
            "model_route": model,
            "model_token_quota": quota,
            "runtime_image_build": image,
            "runtime_deployment": {"role_name": cfg["role_name"]},
        },
        args.account_id,
        os.environ,
    )
    cloud.account()
    cloud.preflight(skip_role=cfg.get("runtime_role_create", False))
    from engine.provision.role_permissions import (
        check_before_bootstrap,
        runtime_gap,
        runtime_model_key_gap,
    )

    role_config = {
        "runtime_deployment": {"role_name": cfg["role_name"]},
        "runtime_role_policy_document": cfg.get("runtime_role_policy_document"),
    }
    if not cfg.get("runtime_role_create", False):
        require(
            not cfg.get("runtime_role_policy_document"), "S03_REFERENCED_ROLE_READ_ONLY"
        )
        check_before_bootstrap(cloud, role_config)
        require(
            runtime_model_key_gap(cloud.api, cfg["role_name"], include_mcp=True)
            is None,
            "S03_RUNTIME_KEY_READ_PERMISSION_NOT_VERIFIED",
        )
    receipts = private_directory(directory / "image-receipts")
    tf = Terraform(
        directory,
        args.provider_bin.resolve(),
        args.provider_sha256,
        inputs(cfg) | {"image_receipt_directory": str(receipts)},
        args.terraform,
        root=ROOT / "terraform",
    )
    _RUN["tf"] = tf
    tf.env.update(
        S03_AGENTKIT_TOOLS=str(directory / "tools"),
        S03_EXPECTED_ACCOUNT_ID=args.account_id,
        AGENT_INFRA_CR_EXPECTED_ACCOUNT_ID=args.account_id,
    )
    tf.expected_account_id, tf.budget_cny = args.account_id, args.budget_cny
    from engine.provision.authorization import scope_authorization

    tf.approvals = {}
    for approval in args.plan_approval:
        phase, _, sha = approval.partition("=")
        require(
            phase in ("build-dependencies", "bootstrap", "backend", "mcp", "agent")
            and re.fullmatch("[a-f0-9]{64}", sha)
            and phase not in tf.approvals,
            "S03_PLAN_APPROVAL_INVALID",
        )
        tf.approvals[phase] = sha
    tf.init()
    partial = False
    if args.mode != "verify":
        from input_binding import prepare, reconcile_partial

        if not (directory / "provisioning.json").exists() and (
            getattr(args, "recover_failed_apply", False)
            or (directory / "bootstrap-partial-reconciliation.json").exists()
        ):
            partial = reconcile_partial(
                tf, cloud, getattr(args, "failed_apply_evidence", None)
            )
        else:
            prepare(tf)
    tf.authorization = (
        scope_authorization(tf, args.account_id, "s03")
        if args.mode == "deploy"
        else None
    )
    if tf.authorization and tf.budget_cny is None:
        tf.budget_cny = tf.authorization.policy["budget_cny"]
    if args.mode != "verify" and not partial:
        provisioning_receipt(tf)
    if tf.state.exists():
        addresses = (
            tf.call(["state", "list", f"-state={tf.state}"])
            .stdout.decode()
            .splitlines()
        )
        require(
            all(a.startswith("data.") or a in OWNED for a in addresses),
            "S03_STATE_OWNERSHIP",
        )
    check_deployment_tools(tf)
    report.update(
        provider_sha256=args.provider_sha256,
        scope="shared-demo",
        provisionedBy="terraform" if args.mode != "verify" else "external",
    )
    if args.mode != "verify":
        check_dependencies(cloud.api, cfg["region"], tf.env, cfg["cloud_build"])
        install(directory / "tools")
    if args.mode == "preflight":
        report["status"] = "preflight-passed"
        return
    if args.mode != "verify":
        if cold:
            report["stage_durations"] = [
                {
                    "name": "preflight-and-dependencies",
                    "duration_ms": round((time.monotonic() - first_started) * 1000),
                }
            ]

        def role_account_check():
            cloud.account()
            if not cfg.get("runtime_role_create", False):
                check_before_bootstrap(cloud, role_config)

        allowed = (
            BOOTSTRAP
            - (
                {
                    "volcenginecc_iam_role.s03[0]",
                    "volcenginecc_iam_policy.runtime_key_read[0]",
                }
                if not cfg.get("runtime_role_create")
                else set()
            )
            - (
                {"volcenginecc_iam_policy.runtime_supplement[0]"}
                if not cfg.get("runtime_role_policy_document")
                else set()
            )
        )
        _created_phase(
            report,
            tf,
            "bootstrap",
            allowed,
            role_account_check,
            targets=sorted(allowed),
        )
    cloud.preflight()
    require(
        runtime_gap(cloud.api, cfg["role_name"]) is None,
        "S03_RUNTIME_ROLE_PERMISSION_NOT_VERIFIED",
    )
    require(
        runtime_model_key_gap(cloud.api, cfg["role_name"], include_mcp=True) is None,
        "S03_RUNTIME_KEY_READ_PERMISSION_NOT_VERIFIED",
    )
    if args.mode != "verify":
        _created_phase(
            report,
            tf,
            "backend",
            MANAGED_BACKEND,
            cloud.account,
            targets=sorted(MANAGED_BACKEND),
        )
    values = tf.outputs()
    register_credential(
        tf, "model-consumer-key", cloud.consumer(**values["consumer_reference"])
    )
    if args.mode != "verify":
        _created_phase(report, tf, "mcp", MCP, cloud.account, targets=sorted(MCP))
    values = tf.outputs()
    report["managed_backend"] = _timed(
        report, "managed-backend-readback", managed_backend, cloud, cfg, values
    )
    tool, key, _ = toolset(cloud, values["toolset_id"])
    require(
        tool.get("Name")
        == cfg["run_name"]
        + ("-toolset-r2" if cfg.get("toolset_replacement") else "-toolset")
        and len(tool.get("MCPServices") or []) == 1
        and tool["MCPServices"][0]["MCPServiceId"] == values["service_id"],
        "S03_SERVICE_BINDING",
    )
    register_credential(tf, "mcp-toolset-key", key, "Bearer " + key)
    gateway_url = trusted_url(tool["Endpoint"])
    fixture = json.loads((ROOT / "fixtures/probe.json").read_text())
    checks = []
    attempts = []
    for credential, mode in ((key, "allow"), ("", "missing_token")):
        result, observed = _timed(
            report,
            "mcp-check-" + mode.replace("_", "-"),
            asyncio.run,
            mcp_business_check(gateway_url, credential, fixture, mode),
        )
        checks.extend(result)
        attempts.extend(observed)
    save(
        directory / "mcp-business-checks.json",
        {
            "schema_version": 1,
            "scenario": "s03",
            "checks": checks,
            "attempts": attempts,
        },
        tf.secrets,
    )
    report["mcp_checks"] = checks
    require(
        checks and all(row["status"] == "pass" for row in checks),
        "S03_MCP_BUSINESS_FAILED",
    )
    report["managed_backend"]["behavior"] = "passed-tool-call"
    if args.mode != "verify":
        # The final create plan is non-targeted, so Terraform records all root outputs.
        # The existing create-only guard rejects every additional managed operation.
        _created_phase(report, tf, "agent", AGENT, cloud.account)
    values = tf.outputs()
    _timed(report, "agent-verify", verify, cloud, tf, cfg, values, report)
    _timed(
        report,
        "complete",
        tf.phase,
        "complete",
        OWNED,
        cloud.account,
        apply=False,
        require_no_changes=True,
    )
    report.update(status="passed", observed_at=int(time.time()))
    if cold:
        elapsed = round((time.monotonic() - first_started) * 1000)
        remaining = elapsed - sum(
            row["duration_ms"] for row in report["stage_durations"]
        )
        report["stage_durations"].append(
            {"name": "orchestration-overhead", "duration_ms": max(0, remaining)}
        )
        run_evidence.seal_cold(tf, cfg, report, cold)
    save(directory / "deployment.json", report, tf.secrets)


def verify_key_references(cloud, tf, cfg, values, obj):
    from engine.provision.cloud import verify_model_envs

    actual = {row["Key"]: row["Value"] for row in obj.get("Envs") or []}
    model_key = cloud.consumer(**values["consumer_reference"])
    register_credential(tf, "model-consumer-key", model_key)
    require(
        verify_model_envs(
            actual,
            {
                "MODEL_AGENT_PROVIDER": "openai",
                "MODEL_AGENT_NAME": cfg["route"]["model_name"],
                "MODEL_AGENT_API_BASE": cfg["route"]["api_base_url"],
            },
            model_key,
            reference=values["consumer_reference"],
            region=cfg["region"],
        )
        == "role-reference-verified",
        "S03_RUNTIME_MODEL_REFERENCE_REQUIRED",
    )
    require(
        actual.get("MCP_GATEWAY_TOOLSET_ID") == values["toolset_id"]
        and actual.get("MCP_GATEWAY_SERVICE_ID") == values["service_id"]
        and actual.get("MCP_GATEWAY_REGION") == cfg["region"]
        and actual.get("MCP_GATEWAY_KEY_NAME") == cfg["run_name"] + "-auth"
        and not {"MCP_GATEWAY_API_KEY", "TOOL_MCP_ROUTER_API_KEY"}.intersection(actual),
        "S03_RUNTIME_MCP_REFERENCE_MISMATCH",
    )


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--account-id", required=True)
    p.add_argument("--region", required=True)
    p.add_argument("--run-dir", required=True, type=Path)
    p.add_argument("--provider-bin", required=True, type=Path)
    p.add_argument("--provider-sha256", required=True)
    p.add_argument("--terraform", default="terraform")
    p.add_argument(
        "--mode",
        choices=("deploy", "preflight", "verify", "destroy"),
        default="deploy",
        help="destroy plans a receipt-scoped Terraform destroy; it applies only with --yes "
        "or a scope authorization that grants delete",
    )
    p.add_argument(
        "--yes",
        action="store_true",
        help="destroy: execute the reviewed saved destroy plans once",
    )
    p.add_argument(
        "--include-dependencies",
        action="store_true",
        help="destroy: also remove this run's receipted model root after independent consumer readback",
    )
    p.add_argument("--plan-approval", action="append", default=[])
    p.add_argument(
        "--recover-failed-apply",
        action="store_true",
        help="Reconcile a failed bootstrap's successfully created private CR repository",
    )
    p.add_argument(
        "--failed-apply-evidence",
        type=Path,
        help="Original structured Terraform Apply result; required for first partial recovery",
    )
    p.add_argument("--budget-cny", type=float)
    for name in (
        "run-name",
        "role-name",
        "registry",
        "namespace",
        "model-name",
        "gateway-id",
        "model-provider-id",
    ):
        p.add_argument("--" + name)
    for name in ("tos-bucket", "cp-workspace-id", "cp-pipeline-id"):
        p.add_argument(
            "--" + name,
            help="optional cloud build reference; otherwise discovered or prepared",
        )
    p.add_argument("--token-quota", type=int, default=1000)
    return p


def write_scope_draft(args, directory):
    """At the plan-approval stop, draft one scope covering this and the later phases."""
    from engine.provision import scope_draft

    tf = _RUN.get("tf")
    names = [name for name, _ in PHASES]
    stopped = None
    for name in names:
        path = directory / f"{name}-review.json"
        if path.is_file() and not path.is_symlink():
            review = json.loads(path.read_text())
            if review.get("status") == "awaiting_specific_plan_approval":
                stopped = name, review
    if tf is None or stopped is None:
        return
    name, review = stopped
    last = getattr(tf, "last_plan", None)
    parsed = (
        last[1]
        if last and last[0] == name
        else json.loads(
            tf.call(["show", "-json", str(directory / f"{name}.tfplan")]).stdout
        )
    )
    later = [
        address
        for phase, group in PHASES[names.index(name) + 1 :]
        for address in sorted(group)
    ]
    draft, summary = scope_draft.build_draft(
        {name: parsed},
        scenario="s03",
        run_dir=str(directory),
        account_id=args.account_id,
        region=args.region,
        plan_sha256={name: review["plan_sha256"]},
        expected_later_actions={address: ["create"] for address in later},
        suggested_budget_cny=args.budget_cny
        if args.budget_cny and args.budget_cny > 0
        else None,
    )
    path = directory / f"scope-draft-{review['plan_sha256'][:12]}.json"
    try:
        scope_draft.write_private(
            path, json.dumps(draft, indent=2, ensure_ascii=False).encode() + b"\n"
        )
        scope_draft.write_private(
            path.with_suffix(".summary.txt"),
            scope_draft.render_summary(summary).encode(),
        )
    except scope_draft.DraftBlocked as exc:
        if exc.code != "SCOPE_DRAFT_OUTPUT_EXISTS":
            raise
    print(scope_draft.render_summary(summary), file=sys.stderr)
    print(
        "推荐一次确认全流程：python3 deploy.py s03 --confirm-scope "
        + str(path)
        + " --confirmed-by <姓名> --out <授权文件路径>；也可继续按逐计划批准（--plan-approval）。",
        file=sys.stderr,
    )


def main():
    args = parser().parse_args()
    os.umask(0o077)
    directory = private_directory(args.run_dir)
    _RUN.clear()
    if args.mode == "destroy":
        import cleanup

        return cleanup.main(args, directory)
    report = {
        "schema_version": 1,
        "scenario": "s03",
        "status": "blocked",
        "scope": "shared-demo",
    }
    # Preflight never replaces the deploy/verify result.
    result_path = directory / (
        "preflight.json" if args.mode == "preflight" else "deployment.json"
    )
    try:
        require(
            re.fullmatch("[0-9]{5,20}", args.account_id)
            and args.region == "cn-beijing",
            "S03_TARGET_INVALID",
        )
        execute(args, report)
    except Exception as exc:
        report.update(
            status="blocked",
            code=str(exc)
            if isinstance(exc, (Blocked, BuildBlocked))
            else "S03_DELIVERY_FAILED",
        )
    secrets = getattr(_RUN.get("tf"), "secrets", None)
    # Failed attempts overwrite stale success without copying exception details or secrets.
    if report["status"] not in ("passed", "preflight-passed"):
        failed = {
            "schema_version": 1,
            "scenario": "s03",
            "scope": "shared-demo",
            "status": report["status"],
            "code": report.get("code"),
            "observed_at": int(time.time()),
        }
        if report.get("code") == "SCOPE_AUTHORIZATION_REQUIRED" and _RUN.get(
            "scope_draft"
        ):
            failed["scope_draft"] = str(_RUN["scope_draft"])
        # Even request IDs can echo a credential: keep collected evidence only after the
        # same known-secret scan as a passed report, and never after a secret rejection.
        kept = failed | {k: report[k] for k in FAILED_REPORT_EVIDENCE if k in report}
        report = failed
        if (
            isinstance(secrets, list)
            and report.get("code") != "SECRET_IN_RECEIPT"
            and kept != failed
        ):
            try:
                save(result_path, kept, secrets)
                report = kept
            except Blocked:
                pass
        if report is failed:
            save(result_path, failed, [])
    elif args.mode == "preflight":
        save(result_path, report, secrets or [])
    if args.mode in ("deploy", "verify"):
        try:
            from unified_report import write as write_unified

            write_unified(
                report, directory, mode=args.mode, known_secrets=secrets or []
            )
        except Exception as exc:  # never changes the exit code; no exception details
            print(
                "S03: delivery-report.v1.json 未写入（"
                + str(getattr(exc, "code", type(exc).__name__))
                + "）",
                file=sys.stderr,
            )
    if (
        args.mode == "deploy"
        and report.get("code") == "SCOPE_AUTHORIZATION_REQUIRED"
        and not _RUN.get("scope_draft")
    ):
        try:
            write_scope_draft(args, directory)
        except Exception as exc:
            print(
                "S03: 范围授权草稿未生成（"
                + str(getattr(exc, "code", type(exc).__name__))
                + "）；仍可按逐计划批准继续",
                file=sys.stderr,
            )
    print(
        json.dumps(
            {
                "schema_version": 1,
                "scenario": "s03",
                "status": report["status"],
                "code": report.get("code"),
                "report": str(result_path),
            }
        )
    )
    return 0 if report["status"] in ("passed", "preflight-passed") else 2


if __name__ == "__main__":
    raise SystemExit(main())
