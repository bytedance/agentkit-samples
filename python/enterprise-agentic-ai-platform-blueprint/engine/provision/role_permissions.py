"""Read-only IAM permission comparison. Terraform owns supplementary policies."""

import json
from engine.provision.cloud import TIMEOUT, cloud_call
from engine.errors import require


def statements(document):
    try:
        obj = json.loads(document) if isinstance(document, str) else document
    except (TypeError, ValueError):
        obj = None
    require(
        isinstance(obj, dict)
        and set(obj) <= {"Statement", "Version"}
        and isinstance(obj.get("Statement"), list)
        and obj["Statement"],
        "IAM_POLICY_DOCUMENT_UNKNOWN",
    )
    result = []
    for row in obj["Statement"]:
        require(
            isinstance(row, dict)
            and set(row) <= {"Effect", "Action", "Resource", "Sid"}
            and row.get("Effect") in ("Allow", "Deny"),
            "IAM_POLICY_SEMANTICS_UNKNOWN",
        )
        values = {}
        for field in ("Action", "Resource"):
            value = row.get(field)
            value = [value] if isinstance(value, str) else value
            require(
                isinstance(value, list)
                and value
                and all(isinstance(v, str) and v and v == v.strip() for v in value),
                "IAM_POLICY_DOCUMENT_UNKNOWN",
            )
            values[field] = value
        result.append(dict(values, Effect=row["Effect"]))
    return result


def covers(grant, required):
    """Prove equality, universal, or trailing-prefix containment; never guess glob overlap."""
    if grant in ("*", required):
        return True
    if grant.endswith("*") and "*" not in grant[:-1] and "?" not in grant:
        return required.startswith(grant[:-1])
    return False


def missing_document(required, attached):
    needs = statements(required)
    require(
        all(row["Effect"] == "Allow" for row in needs), "IAM_REQUIRED_POLICY_INVALID"
    )
    grants = []
    for document, global_scope in attached:
        rows = statements(document)
        # An Allow cannot repair an explicit Deny. Unknown conditions are rejected above.
        require(all(row["Effect"] == "Allow" for row in rows), "IAM_ROLE_EXPLICIT_DENY")
        if global_scope:
            grants.extend(rows)
    missing = []
    for row in needs:
        for action in row["Action"]:
            resources = [
                resource
                for resource in row["Resource"]
                if not any(
                    any(covers(a, action) for a in grant["Action"])
                    and any(covers(r, resource) for r in grant["Resource"])
                    for grant in grants
                )
            ]
            if resources:
                missing.append(
                    {"Effect": "Allow", "Action": [action], "Resource": resources}
                )
    if not missing:
        return None
    obj = json.loads(required) if isinstance(required, str) else required
    return json.dumps(
        {
            **({"Version": obj["Version"]} if "Version" in obj else {}),
            "Statement": missing,
        },
        sort_keys=True,
    )


def read_policy(api, name, kind):
    import volcenginesdkiam as iam

    out = cloud_call(
        "IAM_GET_POLICY",
        api.get_policy,
        iam.GetPolicyRequest(policy_name=name, policy_type=kind),
        **TIMEOUT,
    ).to_dict()
    policy = out.get("policy")
    require(
        isinstance(policy, dict)
        and policy.get("policy_name") == name
        and policy.get("policy_type") == kind,
        "IAM_POLICY_READBACK_MISMATCH",
    )
    statements(policy.get("policy_document"))
    return policy["policy_document"]


def runtime_gap(client, role_name, *, required_document=None):
    import volcenginesdkiam as iam

    api = iam.IAMApi(client)
    required = read_policy(api, "AgentKitDefaultRuntimeAccess", "System")
    out = cloud_call(
        "IAM_LIST_ATTACHED_ROLE_POLICIES",
        api.list_attached_role_policies,
        iam.ListAttachedRolePoliciesRequest(role_name=role_name),
        **TIMEOUT,
    ).to_dict()
    rows = out.get("attached_policy_metadata")
    require(
        isinstance(rows, list) and all(isinstance(row, dict) for row in rows),
        "DISCOVERY_ROLE_POLICY_SCHEMA_UNKNOWN",
    )
    attached = []
    for row in rows:
        name, kind, scopes = (
            row.get("policy_name"),
            row.get("policy_type"),
            row.get("policy_scope"),
        )
        require(
            isinstance(name, str)
            and name
            and kind in ("System", "Custom")
            and isinstance(scopes, list)
            and scopes
            and all(
                isinstance(s, dict)
                and s.get("policy_scope_type") in ("Global", "Project")
                for s in scopes
            ),
            "DISCOVERY_ROLE_POLICY_SCHEMA_UNKNOWN",
        )
        document = (
            required
            if (name, kind) == ("AgentKitDefaultRuntimeAccess", "System")
            else read_policy(api, name, kind)
        )
        attached.append(
            (document, any(s["policy_scope_type"] == "Global" for s in scopes))
        )
    return missing_document(
        required if required_document is None else required_document, attached
    )


def runtime_model_key_gap(client, role_name, *, include_mcp=False):
    """Check the referenced role's Consumer Key read and optional MCP Toolset read."""
    import volcenginesdkiam as iam

    api = iam.IAMApi(client)
    out = cloud_call(
        "IAM_LIST_ATTACHED_ROLE_POLICIES",
        api.list_attached_role_policies,
        iam.ListAttachedRolePoliciesRequest(role_name=role_name),
        **TIMEOUT,
    ).to_dict()
    rows = out.get("attached_policy_metadata")
    require(
        isinstance(rows, list) and all(isinstance(row, dict) for row in rows),
        "DISCOVERY_ROLE_POLICY_SCHEMA_UNKNOWN",
    )
    attached = []
    for row in rows:
        name, kind, scopes = (
            row.get("policy_name"),
            row.get("policy_type"),
            row.get("policy_scope"),
        )
        require(
            isinstance(name, str)
            and name
            and kind in ("System", "Custom")
            and isinstance(scopes, list)
            and scopes
            and all(
                isinstance(s, dict)
                and s.get("policy_scope_type") in ("Global", "Project")
                for s in scopes
            ),
            "DISCOVERY_ROLE_POLICY_SCHEMA_UNKNOWN",
        )
        attached.append(
            (
                read_policy(api, name, kind),
                any(s["policy_scope_type"] == "Global" for s in scopes),
            )
        )
    actions = ["agentkit:GetGatewayConsumerApiKey"]
    if include_mcp:
        actions.append("agentkit:GetMCPToolset")
    required = {
        "Statement": [{"Effect": "Allow", "Action": actions, "Resource": ["*"]}]
    }
    return missing_document(required, attached)


def validate_supplement(config):
    document = config.get("runtime_role_policy_document")
    if document is not None:
        require(
            isinstance(document, str)
            and not config.get("runtime_role_create", False)
            and all(row["Effect"] == "Allow" for row in statements(document)),
            "IAM_ROLE_SUPPLEMENT_INVALID",
        )


def check_before_bootstrap(cloud, config):
    """Recheck actual permissions; a saved supplement must cover the current gap."""
    from engine.provision.discovery import runtime_trust
    import volcenginesdkiam as iam

    name = config["runtime_deployment"]["role_name"]
    role = cloud_call(
        "IAM_RUNTIME_ROLE",
        iam.IAMApi(cloud.api).get_role,
        iam.GetRoleRequest(role_name=name),
        **TIMEOUT,
    ).role
    require(
        role.role_name == name and runtime_trust(role.trust_policy_document),
        "RUNTIME_ROLE_TRUST_MISMATCH",
    )
    gap = runtime_gap(cloud.api, name)
    supplement = config.get("runtime_role_policy_document")
    require(
        not gap or supplement and missing_document(gap, [(supplement, True)]) is None,
        "IAM_ROLE_PERMISSION_GAP_CHANGED",
    )
    if supplement:
        # The saved document cannot grant beyond the authoritative Runtime baseline.
        required = read_policy(
            iam.IAMApi(cloud.api), "AgentKitDefaultRuntimeAccess", "System"
        )
        require(
            missing_document(supplement, [(required, True)]) is None,
            "IAM_ROLE_SUPPLEMENT_OUTSIDE_REQUIRED_SCOPE",
        )
