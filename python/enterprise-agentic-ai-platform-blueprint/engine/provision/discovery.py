"""Read-only dependency discovery shared by the scenario deliveries; cloud writes remain Terraform-only."""

import json
import os
from pathlib import Path
import re
import time

from engine.provision.cloud import Cloud, TIMEOUT, cloud_call, trusted_url
from engine.errors import Blocked, require

# Public model name from the real S02 shared-key evidence; availability is still queried.
DEMO_MODEL = "doubao-seed-2-1-lite-260915"


def private_directory(directory):
    require(not directory.is_symlink(), "RUN_DIRECTORY_SYMLINK")
    directory = directory.resolve()
    require(
        not directory.is_relative_to(Path(__file__).resolve().parents[2]),
        "PRIVATE_RUN_DIRECTORY_REQUIRED",
    )
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    require(
        directory.stat().st_uid == os.getuid()
        and directory.stat().st_mode & 0o077 == 0,
        "RUN_DIRECTORY_PERMISSIONS",
    )
    return directory


def page_items(fetch, field, total_field, *, size=100):
    """Require complete, bounded inventories; null, missing and repeated pages are not absence."""
    records, seen, total = [], set(), None
    for page in range(1, 101):
        obj = fetch(page, size)
        require(
            isinstance(obj, dict)
            and isinstance(obj.get(field), list)
            and type(obj.get(total_field)) is int
            and obj[total_field] >= 0,
            "DISCOVERY_RESPONSE_INVALID",
        )
        rows = obj[field]
        require(
            all(isinstance(row, dict) for row in rows), "DISCOVERY_RESPONSE_INVALID"
        )
        require(len(rows) <= size, "DISCOVERY_RESPONSE_INVALID")
        total = obj[total_field] if total is None else total
        require(total == obj[total_field], "DISCOVERY_TOTAL_CHANGED")
        fingerprint = json.dumps(rows, sort_keys=True)
        require(not rows or fingerprint not in seen, "DISCOVERY_PAGINATION_LOOP")
        seen.add(fingerprint)
        records.extend(rows)
        require(len(records) <= obj[total_field], "DISCOVERY_TOTAL_CHANGED")
        if len(records) == obj[total_field]:
            return records
        require(bool(rows), "DISCOVERY_INCOMPLETE")
    raise Blocked("DISCOVERY_PAGE_LIMIT")


def runtime_trust(policy):
    """Accept the observed production service trust, not a substring or dev principal."""
    try:
        obj = json.loads(policy)
    except (TypeError, ValueError):
        return False
    statements = obj.get("Statement") if isinstance(obj, dict) else None
    if not isinstance(statements, list):
        return False
    services = set()
    for statement in statements:
        if not isinstance(statement, dict) or statement.get("Effect") != "Allow":
            return False
        actions = statement.get("Action")
        actions = [actions] if isinstance(actions, str) else actions
        principal = statement.get("Principal")
        values = principal.get("Service") if isinstance(principal, dict) else None
        values = [values] if isinstance(values, str) else values
        if (
            not isinstance(actions, list)
            or "sts:AssumeRole" not in actions
            or not isinstance(values, list)
            or not all(isinstance(v, str) for v in values)
            or statement.get("Condition")
        ):
            return False
        services.update(values)
    return {"vefaas", "apig"}.issubset(services)


class DiscoveryCloud(Cloud):
    def __init__(self, config, expected, env):
        super().__init__(config, expected, env)
        self.env = dict(env)

    def build_dependencies(self, args=None, *, preflight_only=False):
        from engine.build.cloud_build import BuildBlocked, discover_dependencies

        try:
            if args is not None:
                from engine.provision.build_dependencies import ensure

                return ensure(args, self, scenario="s02", preflight_only=preflight_only)
            return discover_dependencies(self.api, self.config["region"], self.env)
        except BuildBlocked as exc:
            raise Blocked(str(exc)) from None

    def inspect_build_dependencies(self, args=None, *, explicit_only=False):
        """Inspect both dependencies even when one inventory is empty or unreadable."""
        from engine.build.cloud_build import compatible_pipeline, cp_rows, tos_client

        results = {}
        bucket = getattr(args, "tos_bucket", None)
        workspace_id = getattr(args, "cp_workspace_id", None)
        pipeline_id = getattr(args, "cp_pipeline_id", None)
        client = None
        try:
            if explicit_only and not bucket:
                results["tos"] = {"status": "planned"}
            else:
                client = tos_client(self.config["region"], self.env)
                rows = client.list_buckets().buckets
                require(isinstance(rows, list), "S02_TOS_INVENTORY_INVALID")
                names = sorted(
                    row.name
                    for row in rows
                    if row.location == self.config["region"]
                    and (not bucket or row.name == bucket)
                )
                require(bool(names), "S02_TOS_BUCKET_NOT_FOUND")
                client.head_bucket(names[0])
                results["tos"] = {"status": "referenced"}
        except Exception as exc:
            results["tos"] = {
                "status": "blocked",
                "code": safe_code(exc, "S02_TOS_READ_FAILED"),
            }
        finally:
            if client is not None:
                client.close()
        try:
            found = False
            require(not pipeline_id or workspace_id, "CP_REFERENCE_PAIR_REQUIRED")
            if explicit_only and not pipeline_id:
                if workspace_id:
                    require(
                        any(
                            row.get("Id") == workspace_id
                            for row in cp_rows(
                                self.api,
                                "ListWorkspaces",
                                Filter={"Ids": [workspace_id]},
                            )
                        ),
                        "BUILD_SELECTED_WORKSPACE_NOT_FOUND",
                    )
                results["pipeline"] = {"status": "planned"}
                return results
            filters = {"Filter": {"Ids": [workspace_id]}} if workspace_id else {}
            for workspace in cp_rows(self.api, "ListWorkspaces", **filters):
                wid = workspace.get("Id")
                require(isinstance(wid, str) and wid, "CP_WORKSPACE_ID_MISSING")
                if workspace_id and wid != workspace_id:
                    continue
                # One complete matching spec proves existence. Do not scan unrelated
                # build history after finding it; errors before a match still block.
                selected = (
                    {"Filter": {"Ids": [pipeline_id]}}
                    if pipeline_id
                    else {"Filter": {"Name": "cli"}}
                )
                found = any(
                    (not pipeline_id or row.get("Id") == pipeline_id)
                    and compatible_pipeline(row)
                    for row in cp_rows(
                        self.api, "ListPipelines", WorkspaceId=wid, **selected
                    )
                )
                if found:
                    break
            require(found, "S02_CP_PIPELINE_NOT_FOUND")
            results["pipeline"] = {"status": "referenced"}
        except Exception as exc:
            results["pipeline"] = {
                "status": "blocked",
                "code": safe_code(exc, "S02_CP_READ_FAILED"),
            }
        return results

    def agent(self, action, body):
        require(
            action
            in (
                "ListModelGateways",
                "ListModelGatewayProviders",
                "GetModelGatewayProvider",
                "GetGatewayInstance",
                "ListRuntimes",
            ),
            "DISCOVERY_WRITE_FORBIDDEN",
        )

        def read():
            for attempt in range(3):
                delay = getattr(self, "_next_request_at", 0) - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
                self._next_request_at = time.monotonic() + 0.5
                try:
                    return self.api.call_api(
                        f"/{action}/2025-10-30/agentkit/post/application_json/",
                        "POST",
                        {},
                        [],
                        {
                            "Accept": "application/json",
                            "Content-Type": "application/json",
                        },
                        body=body,
                        response_type="object",
                        auth_settings=["volcengineSign"],
                        _return_http_data_only=False,
                        **TIMEOUT,
                    )
                except Exception as exc:
                    try:
                        code = json.loads(exc.body)["ResponseMetadata"]["Error"]["Code"]
                    except (AttributeError, ValueError, TypeError, KeyError):
                        code = None
                    if (
                        getattr(exc, "status", None) != 429
                        or code != "AccountFlowLimitExceeded"
                        or attempt == 2
                    ):
                        raise
                    time.sleep(2**attempt)

        return cloud_call(action, read)

    def agent_pages(self, action, field, **body):
        return page_items(
            lambda page, size: self.agent(
                action, dict(body, PageNumber=page, PageSize=size)
            )[0],
            field,
            "Total",
        )

    def model_routes(self, args):
        gateways = self.agent_pages("ListModelGateways", "ModelGateways")
        candidates = []
        requested_model = args.model_name or DEMO_MODEL
        for gateway in sorted(
            gateways, key=lambda row: str(row.get("ModelGatewayId", ""))
        ):
            gid = gateway.get("ModelGatewayId")
            require(isinstance(gid, str) and gid, "DISCOVERY_GATEWAY_ID_MISSING")
            if args.gateway_id and args.gateway_id != gid:
                continue
            entries = self.agent_pages(
                "ListModelGatewayProviders", "Providers", ModelGatewayId=gid
            )
            for entry in sorted(
                entries, key=lambda row: str(row.get("ProviderId", ""))
            ):
                pid = entry.get("ProviderId")
                require(isinstance(pid, str) and pid, "DISCOVERY_PROVIDER_ID_MISSING")
                if args.model_provider_id and args.model_provider_id != pid:
                    continue
                obj, _, _ = self.agent("GetModelGatewayProvider", {"ProviderId": pid})
                provider = obj.get("Provider")
                require(
                    isinstance(provider, dict)
                    and provider.get("ProviderId") == pid
                    and provider.get("ModelGatewayId") == gid,
                    "DISCOVERY_PROVIDER_MISMATCH",
                )
                models, urls = provider.get("ProviderModels"), provider.get("BaseUrls")
                require(
                    isinstance(models, list) and isinstance(urls, list),
                    "DISCOVERY_ROUTE_SCHEMA_UNKNOWN",
                )
                for model in models:
                    require(isinstance(model, dict), "DISCOVERY_ROUTE_SCHEMA_UNKNOWN")
                    mid, name = (
                        model.get("ProviderModelId"),
                        model.get("ProviderModelName"),
                    )
                    require(
                        isinstance(mid, str) and mid and isinstance(name, str) and name,
                        "DISCOVERY_ROUTE_SCHEMA_UNKNOWN",
                    )
                    if requested_model != name:
                        continue
                    for base in urls:
                        require(
                            isinstance(base, dict), "DISCOVERY_ROUTE_SCHEMA_UNKNOWN"
                        )
                        # Actual GetModelGatewayProvider returns Type=Public/Private.
                        if base.get("Type") != "Public":
                            continue
                        try:
                            url = trusted_url(base.get("BaseUrl", ""))
                        except (Blocked, ValueError):
                            continue
                        candidates.append(
                            {
                                "gateway_id": gid,
                                "provider_id": pid,
                                "model_id": mid,
                                "model_name": name,
                                "api_base_url": url,
                            }
                        )
                if candidates:
                    return candidates
        return candidates

    def image_parents(self, args, *, require_running=False):
        import volcenginesdkcr as cr

        def registries(page, size):
            out = cloud_call(
                "CR_LIST_REGISTRIES",
                self.cr.list_registries,
                cr.ListRegistriesRequest(page_number=page, page_size=size),
                **TIMEOUT,
            )
            return out.to_dict()

        parents = []
        for registry in page_items(registries, "items", "total_count"):
            name = registry.get("name")
            require(isinstance(name, str) and name, "DISCOVERY_REGISTRY_NAME_MISSING")
            if args.registry and args.registry != name:
                continue
            if require_running:
                status = registry.get("status")
                require(
                    isinstance(status, dict)
                    and isinstance(status.get("phase"), str)
                    and status["phase"],
                    "DISCOVERY_REGISTRY_STATUS_UNKNOWN",
                )
                if status["phase"] != "Running":
                    continue
            if (require_running or args.registry) and not args.namespace:
                parents.append({"registry": name, "namespace": ""})
                continue

            def namespaces(page, size):
                out = cloud_call(
                    "CR_LIST_NAMESPACES",
                    self.cr.list_namespaces,
                    cr.ListNamespacesRequest(
                        registry=name, page_number=page, page_size=size
                    ),
                    **TIMEOUT,
                )
                return out.to_dict()

            for namespace in page_items(namespaces, "items", "total_count"):
                ns = namespace.get("name")
                require(isinstance(ns, str) and ns, "DISCOVERY_NAMESPACE_NAME_MISSING")
                if not args.namespace or args.namespace == ns:
                    parents.append({"registry": name, "namespace": ns})
        return parents

    def runtime_roles(
        self,
        args,
        *,
        allow_policy_supplement=False,
        require_model_key=False,
        require_mcp_key=False,
    ):
        import volcenginesdkiam as iam

        api = iam.IAMApi(self.api)

        def roles(page, size):
            out = cloud_call(
                "IAM_LIST_ROLES",
                api.list_roles,
                iam.ListRolesRequest(limit=size, offset=(page - 1) * size),
                **TIMEOUT,
            )
            obj = out.to_dict()
            return {"roles": obj.get("role_metadata"), "total": obj.get("total")}

        candidates = []
        repairable = []
        for role in sorted(
            page_items(roles, "roles", "total"),
            key=lambda row: str(row.get("role_name", "")),
        ):
            name, policy = role.get("role_name"), role.get("trust_policy_document")
            if not isinstance(name, str) or not name:
                continue
            if args.role_name:
                if args.role_name != name:
                    continue
            elif not name.startswith("AgentKit_Runtime_Default_ServiceRole_"):
                continue
            if not runtime_trust(policy):
                continue
            from engine.provision.role_permissions import (
                runtime_gap,
                runtime_model_key_gap,
            )

            if (require_model_key or require_mcp_key) and runtime_model_key_gap(
                self.api, name, include_mcp=require_mcp_key
            ) is not None:
                continue
            gap = runtime_gap(self.api, name)
            if gap is None:
                candidates.append(name)
                break
            if allow_policy_supplement:
                repairable.append(name)
        return candidates or repairable[:1]

    def runtime_policy_supplement(self, name):
        from engine.provision.role_permissions import runtime_gap

        return runtime_gap(self.api, name)


def safe_code(exc, fallback):
    # Never persist SDK bodies, URLs, credentials or arbitrary exception messages.
    from engine.build.cloud_build import BuildBlocked

    code = str(exc) if isinstance(exc, (Blocked, BuildBlocked)) else ""
    return code if re.fullmatch(r"[A-Z][A-Z0-9_]{1,100}", code) else fallback


def check_provider_schema(
    schema, *, role_create=False, role_policy_create=False, credential_via_role=False
):
    providers = schema.get("provider_schemas") if isinstance(schema, dict) else None
    require(isinstance(providers, dict), "PROVIDER_SCHEMA_INVALID")
    provider = providers.get("registry.terraform.io/volcengine/volcenginecc", {})
    resources = provider.get("resource_schemas", {})
    names = (
        "runtime",
        "gateway_consumer",
        "gateway_consumer_api_key",
        "model_gateway_consumer_config",
    )
    require(
        all("volcenginecc_agentkit_" + name in resources for name in names),
        "S02_PROVIDER_RESOURCES_MISSING",
    )
    if role_create:
        role = (
            resources.get("volcenginecc_iam_role", {})
            .get("block", {})
            .get("attributes", {})
        )
        require(
            {"role_name", "trust_policy_document", "policies", "tags"} <= set(role),
            "S02_PROVIDER_ROLE_SCHEMA_MISSING",
        )
    if role_policy_create or (credential_via_role and role_create):
        policy = (
            resources.get("volcenginecc_iam_policy", {})
            .get("block", {})
            .get("attributes", {})
        )
        required = {"policy_name", "policy_type", "policy_document"}
        if role_policy_create:
            required.add("policy_roles")
        require(required <= set(policy), "S02_PROVIDER_ROLE_POLICY_SCHEMA_MISSING")
    fields = (
        resources["volcenginecc_agentkit_runtime"]
        .get("block", {})
        .get("attributes", {})
    )
    if credential_via_role:
        env = fields.get("envs", {}).get("nested_type", {}).get("attributes", {})
        require(
            fields.get("role_name", {}).get("type") == "string"
            and all(
                env.get(name, {}).get("type") == "string" for name in ("key", "value")
            ),
            "S01_PROVIDER_RUNTIME_REFERENCE_SCHEMA_MISSING",
        )
        return
    key = fields.get("model_api_key_wo", {})
    require(
        key.get("write_only") is True
        and key.get("sensitive") is True
        and "model_api_key_version" in fields,
        "S02_PROVIDER_WRITE_ONLY_KEY_MISSING",
    )
