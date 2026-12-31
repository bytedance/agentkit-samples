"""Read a Consumer Key with Runtime IAM credentials before importing the agent."""

import json
import os
from pathlib import Path
import re
import time

IAM_FILE = Path("/var/run/secrets/iam/credential")
MAX_BYTES = 64 * 1024
REFERENCE = re.compile(r"gck-[A-Za-z0-9-]{1,100}")
CONSUMER = re.compile(r"gc-[A-Za-z0-9-]{1,100}")
REGION = re.compile(r"[a-z]{2}-[a-z0-9]+(?:-[a-z0-9]+)*")
PUBLIC_ID = re.compile(r"[A-Za-z0-9_.-]{1,160}")


class ModelKeyUnavailable(Exception):
    """Only stable, non-secret diagnostics may leave the credential loader."""

    def __init__(self, code, *, stage=None, request_id=None, api_code=None):
        super().__init__(code)
        self.code, self.stage = code, stage
        self.request_id = public_id(request_id)
        self.api_code = public_id(api_code)

    def receipt(self):
        return {
            "schema_version": 1,
            "status": "blocked",
            "code": self.code,
            "stage": self.stage,
            "request_id": self.request_id,
            "api_code": self.api_code,
        }


def public_id(value):
    return value if isinstance(value, str) and PUBLIC_ID.fullmatch(value) else None


def valid_key(value, maximum=256):
    return (
        isinstance(value, str)
        and 0 < len(value) <= maximum
        and value.isascii()
        and all(32 < ord(c) < 127 for c in value)
    )


def role_credentials(path=IAM_FILE):
    try:
        with Path(path).open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError()
        data = json.loads(raw)
        names = ("access_key_id", "secret_access_key", "session_token")
        if not isinstance(data, dict) or any(
            not valid_key(data.get(k), MAX_BYTES) for k in names
        ):
            raise ValueError()
        return tuple(data[k] for k in names)
    except (OSError, ValueError, TypeError):
        raise ModelKeyUnavailable(
            "MODEL_KEY_ROLE_CREDENTIALS_UNAVAILABLE", stage="role_credentials"
        ) from None


def api_error(exc):
    metadata = {}
    try:
        parsed = json.loads(getattr(exc, "body", ""))
        metadata = (
            parsed.get("ResponseMetadata", {}) if isinstance(parsed, dict) else {}
        )
    except (ValueError, TypeError):
        pass
    metadata = metadata if isinstance(metadata, dict) else {}
    error = metadata.get("Error")
    error = error if isinstance(error, dict) else {}
    return public_id(metadata.get("RequestId")), public_id(error.get("Code"))


def read_key_with_role(key_id, region):
    """GetGatewayConsumerApiKey is the only API this loader can call."""
    try:
        import volcenginesdkcore as core
    except ImportError:
        raise ModelKeyUnavailable(
            "MODEL_KEY_READER_DEPENDENCY_UNAVAILABLE", stage="key_lookup"
        ) from None
    ak, sk, token = role_credentials()
    config = core.Configuration()
    config.ak, config.sk, config.session_token = ak, sk, token
    config.region, config.debug, config.auto_retry = region, False, False
    api = core.ApiClient(config)
    deadline = time.monotonic() + 30
    for attempt in range(3):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ModelKeyUnavailable("MODEL_KEY_LOOKUP_TIMEOUT", stage="key_lookup")
        connect = min(3, remaining / 3)
        try:
            value, status, headers = api.call_api(
                "/GetGatewayConsumerApiKey/2025-10-30/agentkit/post/application_json/",
                "POST",
                {},
                [],
                {"Accept": "application/json", "Content-Type": "application/json"},
                body={"ConsumerApiKeyId": key_id},
                response_type="object",
                auth_settings=["volcengineSign"],
                _return_http_data_only=False,
                _request_timeout=(connect, min(7, remaining - connect)),
            )
        except Exception as exc:
            request_id, code = api_error(exc)
            status = getattr(exc, "status", None)
            if status in (502, 503, 504) and attempt < 2:
                time.sleep(min(attempt + 1, max(0, deadline - time.monotonic())))
                continue
            raise ModelKeyUnavailable(
                "MODEL_KEY_ACCESS_DENIED"
                if status in (401, 403)
                else "MODEL_KEY_LOOKUP_FAILED",
                stage="key_lookup",
                request_id=request_id,
                api_code=code,
            ) from None
        if status != 200 or not isinstance(value, dict):
            raise ModelKeyUnavailable("MODEL_KEY_RESPONSE_INVALID", stage="key_lookup")
        headers = headers if hasattr(headers, "get") else {}
        request_id = next(
            (
                public_id(headers.get(name))
                for name in ("x-faas-request-id", "x-request-id", "X-TT-LOGID")
                if public_id(headers.get(name))
            ),
            None,
        )
        metadata = value.get("ResponseMetadata")
        if isinstance(metadata, dict):
            request_id = public_id(metadata.get("RequestId")) or request_id
            error = metadata.get("Error")
            if isinstance(error, dict) and error:
                raise ModelKeyUnavailable(
                    "MODEL_KEY_LOOKUP_FAILED",
                    stage="key_lookup",
                    request_id=request_id,
                    api_code=error.get("Code"),
                )
        return value.get("Result", value), request_id
    raise ModelKeyUnavailable("MODEL_KEY_LOOKUP_TIMEOUT", stage="key_lookup")


def configure_model_key(environ=None, *, read_key=None):
    env = os.environ if environ is None else environ
    existing = env.get("MODEL_AGENT_API_KEY")
    if existing:
        if not valid_key(existing, 4096):
            raise ModelKeyUnavailable(
                "MODEL_KEY_VALUE_INVALID", stage="existing_environment"
            )
        return {
            "schema_version": 1,
            "status": "passed",
            "source": "existing-environment",
        }
    key_id = env.get("MODEL_AGENT_CONSUMER_API_KEY_ID")
    consumer_id = env.get("MODEL_AGENT_CONSUMER_ID")
    region = env.get("MODEL_AGENT_REGION", "cn-beijing")
    if (
        not isinstance(key_id, str)
        or not REFERENCE.fullmatch(key_id)
        or not isinstance(consumer_id, str)
        or not CONSUMER.fullmatch(consumer_id)
    ):
        raise ModelKeyUnavailable("MODEL_KEY_REFERENCE_REQUIRED", stage="references")
    if not isinstance(region, str) or not REGION.fullmatch(region):
        raise ModelKeyUnavailable("MODEL_KEY_REGION_INVALID", stage="references")
    value, request_id = (read_key or read_key_with_role)(key_id, region)
    key = value.get("ConsumerApiKey") if isinstance(value, dict) else None
    if not isinstance(key, dict):
        raise ModelKeyUnavailable(
            "MODEL_KEY_RESPONSE_INVALID", stage="key_lookup", request_id=request_id
        )
    if key.get("ConsumerApiKeyId") != key_id or key.get("ConsumerId") != consumer_id:
        raise ModelKeyUnavailable(
            "MODEL_KEY_REFERENCE_MISMATCH", stage="key_lookup", request_id=request_id
        )
    if not valid_key(key.get("ApiKey")) or "*" in key["ApiKey"]:
        raise ModelKeyUnavailable(
            "MODEL_KEY_VALUE_INVALID", stage="key_lookup", request_id=request_id
        )
    env["MODEL_AGENT_API_KEY"] = key["ApiKey"]
    return {
        "schema_version": 1,
        "status": "passed",
        "source": "runtime-role",
        "key_id": key_id,
        "consumer_id": consumer_id,
        "request_id": public_id(request_id),
    }
