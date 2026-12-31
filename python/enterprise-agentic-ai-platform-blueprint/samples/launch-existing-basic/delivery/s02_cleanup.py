"""Owned S02 dependency roots. Terraform writes; platform APIs verify deletion."""

from copy import copy
import json
import os
import re
import time

from engine.errors import Blocked, digest, require
from engine.provision import build_dependencies, model_dependencies
from engine.provision.authorization import ScopeAuthorization
from engine.provision.cloud import TIMEOUT, request_id
from engine.provision.destroy import inspect_destroy_plan
from engine.provision.discovery import page_items
from engine.provision.terraform import scan

BUILD, MODEL = "build-dependencies", "model-dependencies"
ROOTS = (MODEL, BUILD)  # deployment order
BUCKET = "volcenginecc_tos_bucket.build[0]"
WORKSPACE = "volcenginecc_cp_workspace.build[0]"
PIPELINE = "volcenginecc_cp_pipeline.build[0]"
PROVIDER = "volcenginecc_agentkit_model_gateway_provider.model"
GATEWAY = "volcenginecc_agentkit_model_gateway.model[0]"
INSTANCE = model_dependencies.GATEWAY_ADDRESS
UNPROVEN = "S02_DEPENDENCY_OWNERSHIP_UNPROVEN"
BUILD_FIELDS = (
    (BUCKET, "tos_bucket", "tos_bucket", "name", "reference.build-bucket"),
    (WORKSPACE, "cp_workspace_id", "cp_workspace", "id", "reference.build-workspace"),
    (
        PIPELINE,
        "cp_pipeline_id",
        "cp_pipeline",
        "pipeline_id",
        "reference.build-pipeline",
    ),
)


def _record(path):
    try:
        return ScopeAuthorization.record(path)
    except Blocked:
        raise Blocked(UNPROVEN) from None


def _identifier(value):
    return isinstance(value, str) and bool(value.strip()) and value == value.strip()


def _cp_observation(cloud, region, address, workspace, pipeline=None):
    import volcenginesdkcore as core

    kind, identifier = (
        ("Workspace", workspace)
        if address == WORKSPACE
        else ("Pipeline", f"{workspace}|{pipeline}")
    )
    config = copy(cloud.api.configuration)
    config.host = f"cloudcontrol.{region}.volcengineapi.com"
    api = core.ApiClient(config)
    evidence = {
        "resource_id": pipeline if kind == "Pipeline" else workspace,
        "operation": "CloudControl GetResource",
        "observed_at": int(time.time()),
    }
    try:
        obj, status, headers = api.call_api(
            "/GetResource/2025-06-01/cloudcontrol/post/application_json/",
            "POST",
            {},
            [],
            {"Accept": "application/json", "Content-Type": "application/json"},
            body={
                "TypeName": "Volcengine::CP::" + kind,
                "Identifier": identifier,
                "RegionID": region,
            },
            response_type="object",
            auth_settings=["volcengineSign"],
            _return_http_data_only=False,
            **TIMEOUT,
        )
    except Exception as exc:
        require(getattr(exc, "status", None) == 404, "S02_CP_CLEANUP_READ_FAILED")
        meta = json.loads(exc.body)["ResponseMetadata"]
        require(meta["Error"]["Code"] == "NotFound", "S02_CP_CLEANUP_READ_FAILED")
        rid = meta.get("RequestId")
        evidence.update(
            http=404,
            code="NotFound",
            request_id=rid
            if isinstance(rid, str) and re.fullmatch(r"[\w.-]{6,128}", rid, re.ASCII)
            else None,
        )
        return {"state": "absent", "evidence": evidence}
    desc = obj.get("Result", obj).get("ResourceDescription")
    require(
        status == 200
        and isinstance(desc, dict)
        and desc.get("Identifier") == identifier
        and not (obj.get("ResponseMetadata") or {}).get("Error"),
        "S02_CP_CLEANUP_READ_FAILED",
    )
    evidence.update(http=status, request_id=request_id(headers))
    return {"state": "present", "evidence": evidence}


def _evidence(main, account, name, *, dependency_only=False):
    directory = main.run / name
    require(not directory.is_symlink(), UNPROVEN)
    if not directory.exists():
        return None
    require(
        directory.is_dir()
        and directory.stat().st_uid == os.getuid()
        and not directory.stat().st_mode & 0o077,
        UNPROVEN,
    )
    state = directory / "terraform.tfstate"
    provision = directory / "provisioning.json"
    attempts = list(directory.glob("customer-attempt-*.json"))
    require(not state.is_symlink() and not provision.is_symlink(), UNPROVEN)
    if not (state.exists() or provision.exists() or attempts):
        return None  # discovery only; no Apply attempted in this root
    require(state.is_file(), UNPROVEN)
    config, receipt = _record(directory / "config.json"), _record(provision)
    original = (json.dumps(config, indent=2) + "\n").encode()
    input_sha = digest(original)
    sha, outputs = receipt.get("plan_sha256"), receipt.get("outputs")
    require(
        config.get("account_id") == account
        and config.get("region") == main.config["region"]
        and isinstance(config.get("delivery_run"), str)
        and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", config["delivery_run"])
        and receipt.get("schema_version") == 1
        and receipt.get("phase") == name
        and receipt.get("input_sha256") == input_sha
        and receipt.get("account_sha256") == digest(account.encode())
        and receipt.get("run_dir_sha256") == digest(os.fsencode(directory.resolve()))
        and isinstance(sha, str)
        and re.fullmatch(r"[a-f0-9]{64}", sha)
        and isinstance(outputs, dict),
        UNPROVEN,
    )
    attempt_path = directory / f"customer-attempt-{sha}.json"
    attempt = _record(attempt_path)
    require(
        attempt.get("schema_version") == 1
        and attempt.get("phase") == name
        and attempt.get("status") == "applied"
        and attempt.get("plan_sha256") == sha
        and attempt.get("input_sha256") == input_sha
        and isinstance(attempt.get("changes"), list),
        UNPROVEN,
    )
    for path in attempts:
        if path != attempt_path:
            require(_record(path).get("status") == "failed_requires_new_plan", UNPROVEN)

    references, identities, expected = {}, {}, set()
    if name == BUILD:
        selected = (
            outputs if dependency_only else main.config.get("runtime_image_build") or {}
        )
        for address, key, created_key, attr, label in BUILD_FIELDS:
            value = outputs.get(key)
            require(
                key in config and _identifier(value) and selected.get(key) == value,
                UNPROVEN,
            )
            identities[address] = (attr, value)
            if config[key] is None:
                expected.add(address)
            else:
                require(config[key] == value, UNPROVEN)
                references[label] = address
        flags = {flag: address in expected for address, _, flag, _, _ in BUILD_FIELDS}
    else:
        route = outputs.get("model_route")
        selected = route if dependency_only else main.config.get("model_route")
        if (
            isinstance(route, dict)
            and route.get("model_id") is None
            and route != selected
        ):
            refs = _record(directory / "references.json")
            require(
                isinstance(selected, dict)
                and refs.get("model_route") == selected
                and _identifier(selected.get("model_id"))
                and {**selected, "model_id": None} == route,
                UNPROVEN,
            )
            route = selected
        require(
            config.get("scenario") == "s02"
            and not main.config.get("consumer_reference")
            and {"model_gateway_id", "gateway_instance_id"} <= config.keys()
            and isinstance(route, dict)
            and route == selected
            and all(_identifier(route.get(k)) for k in ("gateway_id", "provider_id")),
            UNPROVEN,
        )
        expected.add(PROVIDER)
        identities = {
            PROVIDER: ("id", route["provider_id"]),
            GATEWAY: ("id", route["gateway_id"]),
            INSTANCE: ("name", "model-" + config["delivery_run"]),
        }
        if config["model_gateway_id"] is None:
            expected.add(GATEWAY)
            if config["gateway_instance_id"] is None:
                expected.add(INSTANCE)
            else:
                require(_identifier(config["gateway_instance_id"]), UNPROVEN)
                identities[INSTANCE] = ("id", config["gateway_instance_id"])
                references["reference.model-gateway-instance"] = INSTANCE
        else:
            require(config["model_gateway_id"] == route["gateway_id"], UNPROVEN)
            references["reference.model-gateway"] = GATEWAY
        flags = {
            "model_provider": True,
            "model_gateway": GATEWAY in expected,
            "gateway_instance": INSTANCE in expected,
        }
    created = outputs.get("created")
    changes = attempt["changes"]
    require(
        isinstance(created, dict)
        and created.keys() == flags.keys()
        and all(created[k] is v for k, v in flags.items())
        and len(changes) == len(expected)
        and all(
            isinstance(row, dict)
            and isinstance(row.get("address"), str)
            and row.get("actions") == ["create"]
            for row in changes
        )
        and {row["address"] for row in changes} == expected,
        UNPROVEN,
    )
    return config, expected, references, identities, outputs


def owned_model_route(main, account):
    """Used before model checks when this registered route is part of an opt-in destroy."""
    return _evidence(main, account, MODEL) is not None


def model_provider_delete_attempted(main, account):
    """Recognize only this root's recorded delete when re-running cleanup or rollback."""
    return any(
        PROVIDER in r["delete"] for r in destroy_attempts(main, MODEL)
    ) and owned_model_route(main, account)


def destroy_attempts(main, stage):
    folder = main.run / "destroy-receipts"
    require(not folder.is_symlink(), "DESTROY_RECEIPT_DIRECTORY")
    for path in folder.glob(f"destroy-{stage}-*.json"):
        record = _record(path)
        require(
            record.get("schema_version") == 1
            and record.get("stage") == stage
            and path.name == f"destroy-{stage}-{record.get('plan_sha256')}.json"
            and isinstance(record.get("delete"), list)
            and all(isinstance(a, str) for a in record["delete"]),
            "DESTROY_RECEIPT_INVALID",
        )
        if record.get("status") in ("applied", "failed_requires_new_plan"):
            yield record


class DependencyRoot:
    def __init__(self, main, cloud, args, name, evidence, *, dependency_only=False):
        from engine.provision.customer import CustomerTerraform

        config, self.created, self.references, self.identities, outputs = evidence
        self.cloud, self.name = cloud, name
        root = model_dependencies.ROOT if name == MODEL else build_dependencies.ROOT
        if (
            name == BUILD
            and config["cp_workspace_id"] is not None
            and config["cp_pipeline_id"] is not None
        ):
            root = root / "references"
        self.tf = CustomerTerraform(
            main.run / name,
            main.binary,
            main.checksum,
            config,
            getattr(args, "terraform", None) or main.command[0],
            root=root,
        )
        self.tf.init()
        self.managed = self.managed_addresses()
        require(self.managed <= self.created, UNPROVEN)
        if PROVIDER in self.managed:
            schema = json.loads(self.tf.call(["providers", "schema", "-json"]).stdout)
            refs_path = main.run / name / "references.json"
            refs = _record(refs_path) if refs_path.is_file() else {}
            key = refs.get("upstream_credential") or {}
            selected = main.config.get("model_route")
            if dependency_only or (
                refs.get("model_route") == selected
                and key.get("source") == "Ark/GetApiKey"
                and key.get("storage") == "private-terraform-artifacts"
            ):
                resources = schema["provider_schemas"][
                    "registry.terraform.io/volcengine/volcenginecc"
                ]["resource_schemas"]
                model_dependencies.require_preview_key_provider(resources)
            else:
                model_dependencies.require_write_only_provider(schema)
        if self.managed == self.created:
            require(self.tf.outputs() == outputs, UNPROVEN)
        self.before_plan = None

    def managed_addresses(self):
        return {
            a
            for a in self.tf.call(["state", "list", f"-state={self.tf.state}"])
            .stdout.decode()
            .splitlines()
            if not a.startswith("data.")
        }

    def plan_destroy(self, targets):
        if self.before_plan:
            self.before_plan()
        self.cloud.account()
        tf = self.tf
        plan = tf.run / f"destroy-{self.name}.tfplan"
        require(not plan.is_symlink(), "PLAN_FILE_SYMLINK")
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
                *(f"-target={a}" for a in targets),
            ]
        )
        scan(plan, tf.secrets)
        parsed = json.loads(tf.call(["show", "-json", str(plan)]).stdout)
        deletes = set(
            inspect_destroy_plan(parsed, created=self.created, targeted=True)["delete"]
        )
        for row in parsed.get("resource_changes") or []:
            if row["address"] in deletes:
                before = row["change"].get("before")
                attr, value = self.identities[row["address"]]
                require(
                    isinstance(before, dict) and before.get(attr) == value, UNPROVEN
                )
                if row["address"] == PIPELINE:
                    require(
                        before.get("workspace_id") == self.identities[WORKSPACE][1],
                        UNPROVEN,
                    )
                elif row["address"] == PROVIDER:
                    require(
                        before.get("model_gateway_id") == self.identities[GATEWAY][1],
                        UNPROVEN,
                    )
        return plan, parsed

    def apply(self, plan):
        self.cloud.account()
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

    def read(self, address):
        try:
            if address in (WORKSPACE, PIPELINE):
                return _cp_observation(
                    self.cloud,
                    self.tf.config["region"],
                    address,
                    self.identities[WORKSPACE][1],
                    self.identities[PIPELINE][1] if address == PIPELINE else None,
                )
            if address in (PROVIDER, GATEWAY) and GATEWAY in self.created:
                from engine.verify.cleanup_readback import model_delete_observation

                return model_delete_observation(
                    self.cloud, address, self.identities[address][1]
                )
            state, operation = self._read(address)
            return {
                "state": state,
                "evidence": {
                    "resource_id": self.identities[address][1],
                    "operation": operation,
                },
            }
        except (
            Exception
        ):  # no exception text: platform responses can contain private data
            return {"state": "not-readable", "reason": "独立查询失败或资源清单不完整"}

    def readback(self, deleted, referenced):
        managed = self.managed_addresses()
        require(managed <= self.created, UNPROVEN)
        result = {
            address: self.read(address)
            for address in deleted
            if address in self.created
        }
        result.update(
            {
                label: self.read(self.references[label])
                for label in referenced
                if label in self.references
            }
        )
        require(not managed.intersection(result), "S02_DEPENDENCY_STATE_NOT_RECONCILED")
        return result

    def _read(self, address):
        from engine.build.cloud_build import tos_client

        _, value = self.identities[address]
        if address == BUCKET:
            import tos

            client = tos_client(self.tf.config["region"], self.tf.env)
            try:
                try:
                    client.head_bucket(value)
                except tos.exceptions.TosServerError as exc:
                    require(
                        exc.status_code == 404 and exc.code in ("", "NoSuchBucket"),
                        "S02_TOS_CLEANUP_READ_FAILED",
                    )
                    return "absent", "HeadBucket"
                return "present", "HeadBucket"
            finally:
                client.close()
        attr, _ = self.identities[address]
        operation, field, id_field, match_field, parent = {
            PROVIDER: (
                "ListModelGatewayProviders",
                "Providers",
                "ProviderId",
                "ProviderId",
                {"ModelGatewayId": self.identities[GATEWAY][1]},
            ),
            GATEWAY: (
                "ListModelGateways",
                "ModelGateways",
                "ModelGatewayId",
                "ModelGatewayId",
                {},
            ),
            INSTANCE: (
                "ListGatewayInstances",
                "GatewayInstances",
                "GatewayInstanceId",
                "GatewayInstanceName" if attr == "name" else "GatewayInstanceId",
                {},
            ),
        }[address]

        def fetch(page, size):
            obj, status, _ = self.cloud.agent(
                operation, dict(parent, PageNumber=page, PageSize=size)
            )
            require(
                status == 200
                and isinstance(obj, dict)
                and not (obj.get("ResponseMetadata") or {}).get("Error"),
                "S02_MODEL_CLEANUP_READ_FAILED",
            )
            return obj

        rows = page_items(fetch, field, "Total")
        require(
            all(
                _identifier(r.get(match_field)) and _identifier(r.get(id_field))
                for r in rows
            )
            and len({r[id_field] for r in rows}) == len(rows),
            "S02_MODEL_CLEANUP_INVENTORY_INVALID",
        )
        return (
            "present" if any(r[match_field] == value for r in rows) else "absent"
        ), operation


def dependency_stages(main, cloud, args, *, include, dependency_only=False):
    stages = []
    for name in ROOTS:
        if not include:
            if (main.run / name / "terraform.tfstate").exists():
                stages.append({"name": name, "dependency": True})
            continue
        evidence = _evidence(
            main, cloud.expected, name, dependency_only=dependency_only
        )
        if evidence is not None:
            root = DependencyRoot(
                main, cloud, args, name, evidence, dependency_only=dependency_only
            )
            stages.append(
                {
                    "name": name,
                    "terraform": root,
                    "dependency": True,
                    "created": root.created,
                    "referenced": root.references,
                }
            )
    return stages
