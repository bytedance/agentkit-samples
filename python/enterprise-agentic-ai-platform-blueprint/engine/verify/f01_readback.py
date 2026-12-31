"""Read the complete tagged F01 Runtime graph and its authorization binding."""

from datetime import datetime, timezone
from hashlib import sha256
import json
import re

from engine.errors import Blocked, require

SCOPE = "agentkit-runtime-deployment"
FIELDS = {"expected_account_id", "delivery_run", "binding_id", "namespace_name"}
RECEIPT_FIELDS = {
    "schema_version",
    "status",
    "scope",
    "runtime_id",
    "gateway_instance_id",
    "binding_id",
    "namespace_name",
    "delivery_run",
    "runtime_count",
    "public_endpoint_count",
    "public_endpoint_sha256",
    "request_ids",
    "observed_at",
    "sha256",
}


def validate_config(config):
    value = config.get("deployment_readback")
    require(
        isinstance(value, dict) and set(value) == FIELDS,
        "F01_DEPLOYMENT_CONFIG_INVALID",
    )
    require(
        all(
            isinstance(value[name], str) and re.fullmatch(pattern, value[name])
            for name, pattern in (
                ("expected_account_id", r"[0-9]{5,20}"),
                ("delivery_run", r"[a-z0-9][a-z0-9-]{2,39}"),
                ("binding_id", r"[A-Za-z0-9-]{8,128}"),
                ("namespace_name", r"[A-Za-z][A-Za-z0-9_-]{0,127}"),
            )
        )
        and isinstance(config.get("gateway_audit"), dict),
        "F01_DEPLOYMENT_CONFIG_INVALID",
    )


def digest(value):
    return sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


def validated_receipt(value, runtime_id):
    if not isinstance(value, dict) or set(value) != RECEIPT_FIELDS:
        return False
    payload = {key: item for key, item in value.items() if key != "sha256"}
    return (
        type(value.get("schema_version")) is int
        and value["schema_version"] == 1
        and value.get("status") == "passed"
        and value.get("scope") == SCOPE
        and value.get("runtime_id") == runtime_id
        and type(value.get("runtime_count")) is int
        and value["runtime_count"] == 1
        and type(value.get("public_endpoint_count")) is int
        and value["public_endpoint_count"] == 1
        and isinstance(value.get("request_ids"), list)
        and len(value["request_ids"]) >= 4
        and all(
            isinstance(x, str) and re.fullmatch(r"[A-Za-z0-9_-]{8,128}", x)
            for x in value["request_ids"]
        )
        and len(set(value["request_ids"])) == len(value["request_ids"])
        and isinstance(value.get("observed_at"), str)
        and isinstance(value.get("public_endpoint_sha256"), str)
        and re.fullmatch(r"[0-9a-f]{64}", value["public_endpoint_sha256"]) is not None
        and value.get("sha256") == digest(payload)
    )


def read_deployment(config, env=None, *, cloud=None):
    from engine.provision.cloud import Cloud, request_id, trusted_url

    if config.get("deployment_readback") is None:
        return {"status": "blocked", "code": "F01_DEPLOYMENT_READBACK_CONFIG_REQUIRED"}
    try:
        validate_config(config)
        scope = config["deployment_readback"]
        if cloud is None:
            cloud = Cloud({"region": "cn-beijing"}, scope["expected_account_id"], env)
        cloud.account()
        requests = []

        def read(action, body):
            obj, status, headers = cloud.agent(action, body)
            req = request_id(headers)
            require(
                status == 200
                and isinstance(req, str)
                and re.fullmatch(r"[A-Za-z0-9_-]{8,128}", req),
                "F01_DEPLOYMENT_READ_REQUEST_INVALID",
            )
            requests.append(req)
            return obj

        body = {
            "MaxResults": 100,
            "TagFilters": [{"Key": "delivery-run", "Values": [scope["delivery_run"]]}],
        }
        rows, seen = [], set()
        for _ in range(100):
            obj = read("ListRuntimes", body)
            require(
                isinstance(obj.get("AgentKitRuntimes"), list),
                "F01_DEPLOYMENT_INVENTORY_INVALID",
            )
            rows.extend(obj["AgentKitRuntimes"])
            token = obj.get("NextToken")
            if not token:
                break
            require(
                isinstance(token, str) and token not in seen,
                "F01_DEPLOYMENT_PAGINATION_INVALID",
            )
            seen.add(token)
            body["NextToken"] = token
        else:
            raise Blocked("F01_DEPLOYMENT_PAGINATION_INVALID")
        require(
            len(rows) == 1 and rows[0].get("RuntimeId") == config["runtime_id"],
            "F01_DEPLOYMENT_RUNTIME_GRAPH_MISMATCH",
        )
        runtime = read("GetRuntime", {"RuntimeId": config["runtime_id"]})
        gateway_id = config["gateway_audit"]["gateway_instance_id"]
        require(
            runtime.get("RuntimeId") == config["runtime_id"]
            and runtime.get("Status") == "Ready"
            and runtime.get("CurrentVersionType") == "Formal"
            and type(runtime.get("CurrentVersionNumber")) is int
            and runtime["CurrentVersionNumber"] > 0
            and runtime.get("GatewayMode") == "Exclusive"
            and runtime.get("GatewayInstanceId") == gateway_id
            and runtime.get("Name") == "f01-" + scope["delivery_run"],
            "F01_DEPLOYMENT_RUNTIME_INVALID",
        )
        for resource in (rows[0], runtime):
            tags = resource.get("Tags")
            tagged = [
                x
                for x in tags or []
                if isinstance(x, dict) and x.get("Key") == "delivery-run"
            ]
            require(
                isinstance(tags, list)
                and len(tagged) == 1
                and tagged[0].get("Value") == scope["delivery_run"],
                "F01_DEPLOYMENT_TAG_READBACK_INVALID",
            )
        auth = runtime.get("AuthorizerConfiguration")
        auth = json.loads(auth) if isinstance(auth, str) else auth
        if isinstance(auth, dict):
            auth = dict(auth)
            if auth.get("KeyAuth") is None:
                auth.pop("KeyAuth", None)
            jwt = auth.get("CustomJwtAuthorizer")
            if isinstance(jwt, dict):
                jwt = dict(jwt)
                if jwt.get("AccessToken") in (None, ""):
                    jwt.pop("AccessToken", None)
                auth["CustomJwtAuthorizer"] = jwt
        require(
            auth
            == {
                "CustomJwtAuthorizer": {
                    "DiscoveryUrl": config["discovery_url"],
                    "AllowedClients": [config["client_id"]],
                }
            },
            "F01_DEPLOYMENT_AUTHORIZER_MISMATCH",
        )
        endpoint = trusted_url(runtime.get("Endpoint"))
        require(
            trusted_url(config["gateway_url"]) == endpoint + "/invoke",
            "F01_DEPLOYMENT_ENDPOINT_MISMATCH",
        )
        networks = runtime.get("NetworkConfigurations")
        require(
            isinstance(networks, list)
            and networks
            and all(
                isinstance(x, dict) and x.get("NetworkType") in {"public", "private"}
                for x in networks
            ),
            "F01_DEPLOYMENT_PUBLIC_READBACK_INVALID",
        )
        public = [
            x
            for x in networks
            if isinstance(x, dict) and x.get("NetworkType") == "public"
        ]
        require(
            len(public) == 1
            and public[0].get("EndpointType") == "Formal"
            and trusted_url(public[0].get("Endpoint")) == endpoint,
            "F01_DEPLOYMENT_PUBLIC_READBACK_INVALID",
        )
        gateway = read("GetGatewayInstance", {"GatewayInstanceId": gateway_id}).get(
            "GatewayInstance", {}
        )
        require(
            gateway.get("GatewayInstanceId") == gateway_id
            and gateway.get("Status") == "Running"
            and "RuntimeGateway" in (gateway.get("GatewayInstanceTypes") or []),
            "F01_DEPLOYMENT_GATEWAY_INVALID",
        )
        binding = read(
            "GetGatewayPluginBinding", {"GatewayPluginBindingId": scope["binding_id"]}
        ).get("GatewayPluginBinding", {})
        require(
            binding.get("GatewayPluginBindingId") == scope["binding_id"]
            and binding.get("GatewayInstanceId") == gateway_id
            and binding.get("TargetId") == config["runtime_id"]
            and binding.get("TargetName") == runtime["Name"]
            and binding.get("Enable") is True
            and binding.get("Status") == "Running"
            and binding.get("GatewayPluginName") == "IdentityAuthorization",
            "F01_DEPLOYMENT_BINDING_MISMATCH",
        )
        settings = binding.get("GatewayPluginBindingConfig")
        settings = json.loads(settings) if isinstance(settings, str) else settings
        require(
            settings
            == {
                "Namespace": scope["namespace_name"],
                "TokenPosition": {"Header": "Authorization", "Prefix": "Bearer"},
            },
            "F01_DEPLOYMENT_BINDING_CONFIG_MISMATCH",
        )
        receipt = {
            "schema_version": 1,
            "status": "passed",
            "scope": SCOPE,
            "runtime_id": config["runtime_id"],
            "gateway_instance_id": gateway_id,
            "binding_id": scope["binding_id"],
            "namespace_name": scope["namespace_name"],
            "delivery_run": scope["delivery_run"],
            "runtime_count": 1,
            "public_endpoint_count": 1,
            "public_endpoint_sha256": sha256(endpoint.encode()).hexdigest(),
            "request_ids": requests,
            "observed_at": datetime.now(timezone.utc).isoformat(),
        }
        receipt["sha256"] = digest(receipt)
        return receipt
    except Blocked as error:
        return {"status": "blocked", "code": str(error)}
    except Exception:
        return {"status": "blocked", "code": "F01_DEPLOYMENT_READBACK_FAILED"}
