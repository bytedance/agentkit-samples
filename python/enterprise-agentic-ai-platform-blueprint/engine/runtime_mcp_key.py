"""Read the selected Toolset key with Runtime credentials; never persist it."""

import os
import re
from urllib.parse import urlsplit

try:
    from runtime_model_key import (
        ModelKeyUnavailable,
        api_error,
        public_id,
        role_credentials,
        valid_key,
    )
except ModuleNotFoundError:
    from engine.runtime_model_key import (
        ModelKeyUnavailable,
        api_error,
        public_id,
        role_credentials,
        valid_key,
    )


class McpKeyUnavailable(Exception):
    def __init__(self, code, *, request_id=None):
        super().__init__(code)
        self.code, self.request_id = code, public_id(request_id)

    def receipt(self):
        return {
            "schema_version": 1,
            "status": "blocked",
            "code": self.code,
            "stage": "mcp_key_lookup",
            "request_id": self.request_id,
        }


def check(condition, code, request_id=None):
    if not condition:
        raise McpKeyUnavailable(code, request_id=request_id)


def endpoint(value):
    check(
        isinstance(value, str)
        and not any(c.isspace() for c in value)
        and not any(c in value for c in "\x00\r\n\\"),
        "MCP_KEY_ENDPOINT_INVALID",
    )
    try:
        parsed = urlsplit(value)
        valid = (
            parsed.scheme == "https"
            and parsed.hostname
            and parsed.port in (None, 443)
            and not parsed.username
            and not parsed.password
            and not parsed.query
            and not parsed.fragment
        )
    except ValueError:
        valid = False
    check(valid, "MCP_KEY_ENDPOINT_INVALID")
    return value.rstrip("/")


def read_toolset_with_role(toolset_id, region):
    try:
        import volcenginesdkcore as core

        ak, sk, token = role_credentials()
        config = core.Configuration()
        config.ak, config.sk, config.session_token = ak, sk, token
        config.region, config.debug, config.auto_retry = region, False, False
        api = core.ApiClient(config)
        value, status, _ = api.call_api(
            "/GetMCPToolset/2025-10-30/agentkit/post/application_json/",
            "POST",
            {},
            [],
            {"Accept": "application/json", "Content-Type": "application/json"},
            body={"MCPToolsetId": toolset_id},
            response_type="object",
            auth_settings=["volcengineSign"],
            _return_http_data_only=False,
            _request_timeout=(3, 10),
        )
    except ModelKeyUnavailable:
        raise McpKeyUnavailable("MCP_KEY_ROLE_CREDENTIALS_UNAVAILABLE") from None
    except ImportError:
        raise McpKeyUnavailable("MCP_KEY_READER_DEPENDENCY_UNAVAILABLE") from None
    except Exception as exc:
        request_id, _ = api_error(exc)
        raise McpKeyUnavailable(
            "MCP_KEY_ACCESS_DENIED"
            if getattr(exc, "status", None) in (401, 403)
            else "MCP_KEY_LOOKUP_FAILED",
            request_id=request_id,
        ) from None
    check(status == 200 and isinstance(value, dict), "MCP_KEY_RESPONSE_INVALID")
    metadata = value.get("ResponseMetadata", {})
    check(isinstance(metadata, dict), "MCP_KEY_RESPONSE_INVALID")
    request_id = public_id(metadata.get("RequestId"))
    check(not metadata.get("Error"), "MCP_KEY_LOOKUP_FAILED", request_id)
    return value.get("Result", value), request_id


def configure_mcp_key(environ=None, *, read_toolset=None):
    env = os.environ if environ is None else environ
    existing = env.get("MCP_GATEWAY_API_KEY")
    if existing:
        check(valid_key(existing, 4096), "MCP_KEY_VALUE_INVALID")
        return {
            "schema_version": 1,
            "status": "passed",
            "source": "existing-environment",
        }
    ids = {
        name: env.get(name)
        for name in (
            "MCP_GATEWAY_TOOLSET_ID",
            "MCP_GATEWAY_SERVICE_ID",
            "MCP_GATEWAY_KEY_NAME",
        )
    }
    check(
        all(
            isinstance(v, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,160}", v)
            for v in ids.values()
        ),
        "MCP_KEY_REFERENCE_REQUIRED",
    )
    region = env.get("MCP_GATEWAY_REGION", "cn-beijing")
    check(
        isinstance(region, str)
        and re.fullmatch(r"[a-z]{2}-[a-z0-9]+(?:-[a-z0-9]+)*", region),
        "MCP_KEY_REGION_INVALID",
    )
    expected_endpoint = endpoint(env.get("MCP_GATEWAY_URL"))
    value, request_id = (read_toolset or read_toolset_with_role)(
        ids["MCP_GATEWAY_TOOLSET_ID"], region
    )
    check(isinstance(value, dict), "MCP_KEY_RESPONSE_INVALID", request_id)
    obj = value.get("MCPToolset", value)
    check(
        isinstance(obj, dict)
        and obj.get("MCPToolsetId") == ids["MCP_GATEWAY_TOOLSET_ID"]
        and obj.get("Status") == "Ready",
        "MCP_KEY_TOOLSET_MISMATCH",
        request_id,
    )
    services = obj.get("MCPServices")
    check(
        isinstance(services, list)
        and len(services) == 1
        and isinstance(services[0], dict)
        and services[0].get("MCPServiceId") == ids["MCP_GATEWAY_SERVICE_ID"],
        "MCP_KEY_SERVICE_MISMATCH",
        request_id,
    )
    networks = obj.get("NetworkConfigurations")
    if networks is not None:
        check(isinstance(networks, list), "MCP_KEY_ENDPOINT_INVALID", request_id)
        public = [
            row
            for row in networks
            if isinstance(row, dict)
            and str(row.get("NetworkType", "")).lower() == "public"
        ]
        check(len(public) == 1, "MCP_KEY_ENDPOINT_AMBIGUOUS", request_id)
        url = public[0].get("Endpoint")
    else:
        url = obj.get("Endpoint")
    url = endpoint(url)
    if urlsplit(url).path in ("", "/"):
        path = obj.get("Path")
        check(
            isinstance(path, str)
            and path.startswith("/")
            and not path.startswith("//"),
            "MCP_KEY_ENDPOINT_INVALID",
            request_id,
        )
        url = endpoint(url + path)
    check(url == expected_endpoint, "MCP_KEY_ENDPOINT_MISMATCH", request_id)
    auth = obj.get("AuthorizerConfiguration")
    check(
        isinstance(auth, dict) and auth.get("AuthorizerType") == "ApiKey",
        "MCP_KEY_AUTHORIZER_MISMATCH",
        request_id,
    )
    authorizer = auth.get("Authorizer")
    check(
        isinstance(authorizer, dict) and isinstance(authorizer.get("KeyAuth"), dict),
        "MCP_KEY_RESPONSE_INVALID",
        request_id,
    )
    key_auth = authorizer["KeyAuth"]
    check(
        key_auth.get("Parameter") == "Authorization"
        and str(key_auth.get("ApiKeyLocation", "")).lower() == "header",
        "MCP_KEY_AUTHORIZER_MISMATCH",
        request_id,
    )
    keys = key_auth.get("ApiKeys")
    check(
        isinstance(keys, list)
        and len(keys) == 1
        and isinstance(keys[0], dict)
        and keys[0].get("Name") == ids["MCP_GATEWAY_KEY_NAME"],
        "MCP_KEY_NAME_MISMATCH",
        request_id,
    )
    key = keys[0].get("Key")
    check(valid_key(key) and "*" not in key, "MCP_KEY_VALUE_INVALID", request_id)
    env["MCP_GATEWAY_API_KEY"] = key
    return {
        "schema_version": 1,
        "status": "passed",
        "source": "runtime-role",
        "toolset_id": ids["MCP_GATEWAY_TOOLSET_ID"],
        "request_id": public_id(request_id),
    }
