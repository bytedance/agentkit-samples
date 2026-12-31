"""Read-only platform probes shared by every scenario delivery."""

import hmac
import json
import logging
import re
from urllib import parse

import volcenginesdkcore as core
import volcenginesdkcr as cr
import volcenginesdkiam as iam
import volcenginesdkquota as quota
import volcenginesdksts as sts

from engine.errors import Blocked, CREDENTIALS, emit, emit_diagnostic, require

TIMEOUT = {"_request_timeout": (5, 20)}
logging.disable(logging.CRITICAL)


def request_id(headers):
    for key in ("x-faas-request-id", "x-request-id", "X-TT-LOGID"):
        value = headers.get(key)
        if value and re.fullmatch(r"[\w.-]{6,128}", value, re.ASCII):
            return value
    return None


def cloud_call(label, action, *args, **kwargs):
    try:
        return action(*args, **kwargs)
    except Exception as exc:
        code, req = None, None
        try:
            meta = json.loads(exc.body).get("ResponseMetadata", {})
            code, req = meta.get("Error", {}).get("Code"), meta.get("RequestId")
        except (TypeError, AttributeError, ValueError):
            pass
        emit_diagnostic(
            "cloud_error",
            operation=label,
            http=getattr(exc, "status", None),
            api_code=code
            if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", code)
            else None,
            request_id=req
            if isinstance(req, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,128}", req)
            else None,
        )
        raise Blocked(label + "_FAILED") from None


def trusted_url(url):
    u = parse.urlsplit(url)
    require(
        u.scheme == "https"
        and u.hostname
        and u.hostname.endswith((".volceapi.com", ".volces.com", ".volcengine.com"))
        and not u.username
        and not u.password
        and not u.query
        and not u.fragment
        and u.port in (443, None),
        "UNTRUSTED_HTTPS_ENDPOINT",
    )
    return url.rstrip("/")


class Cloud:
    def __init__(self, config, expected, env):
        self.config, self.expected = config, expected
        cfg = core.Configuration()
        cfg.region = config["region"]
        require(
            all(env.get(name) for name in CREDENTIALS[:2]),
            "VOLCENGINE_CREDENTIALS_REQUIRED",
        )
        cfg.ak, cfg.sk, cfg.session_token = (env.get(key) for key in CREDENTIALS)
        cfg.debug, cfg.auto_retry = False, False
        self.api = core.ApiClient(cfg)
        self.cr = cr.CRApi(self.api)
        self.iam = iam.IAMApi(self.api)
        self.quota_api = quota.QUOTAApi(self.api)

    def account(self):
        result = cloud_call(
            "STS_ACCOUNT",
            sts.STSApi(self.api).get_caller_identity,
            sts.GetCallerIdentityRequest(),
            **TIMEOUT,
        )
        require(
            hmac.compare_digest(str(result.account_id), self.expected),
            "STS_ACCOUNT_MISMATCH",
        )

    def whoami(self):
        """STS GetCallerIdentity without an account match.

        Returns ``(account_id, identity_type, trn)``. ``trn`` looks like
        ``trn:iam::ACCOUNT:user/NAME`` for a user; non-user identities (for
        example an assumed role) use a different suffix. Never returns secrets.
        """
        result = cloud_call(
            "STS_IDENTITY",
            sts.STSApi(self.api).get_caller_identity,
            sts.GetCallerIdentityRequest(),
            **TIMEOUT,
        )
        return str(result.account_id), result.identity_type, result.trn

    def iam_policies(self):
        """Attached IAM policy names for the caller, or ``None`` when not enumerable.

        Returns ``None`` for non-User identities (for example an assumed role)
        so callers treat permission coverage as unknown rather than empty. An
        empty list means the user has no attached policy and cannot act on the
        platform. Fine-grained action grants are not simulated here; the
        platform enforces them at Apply and returns a clear error on denial.
        """
        _account_id, identity_type, trn = self.whoami()
        if identity_type != "User" or not isinstance(trn, str) or ":user/" not in trn:
            return None
        user_name = trn.split(":user/")[-1]
        result = cloud_call(
            "IAM_USER_POLICIES",
            self.iam.list_attached_user_policies,
            iam.ListAttachedUserPoliciesRequest(user_name=user_name),
            **TIMEOUT,
        )
        metadata = getattr(result, "attached_policy_metadata", None) or []
        return [
            item.policy_name for item in metadata if getattr(item, "policy_name", None)
        ]

    def quota(self, provider_code, quota_code, region):
        """Look up a product quota and return ``(total, usage_value)`` or ``None``.

        Uses quota.ListProductQuotas filtered by ``provider_code`` +
        ``quota_code``, then selects the row matching the target region or the
        global row (``region_code`` empty). Some quotas are region-scoped and
        others are global; filtering by region up front would drop global rows,
        so the filter is applied here on the returned rows.

        ``usage_value`` is ``None`` when the platform does not report usage for
        that quota; callers must treat ``None`` as unknown and never block on
        it. ``total`` is ``None`` only when no matching row exists.
        """
        request = quota.ListProductQuotasRequest(
            provider_code=provider_code, quota_code=quota_code, max_results=50
        )
        result = cloud_call(
            "QUOTA_LOOKUP", self.quota_api.list_product_quotas, request, **TIMEOUT
        )
        data = result.to_dict() if hasattr(result, "to_dict") else (result or {})
        rows = data.get("quotas") or []

        def region_value(row):
            for dim in row.get("dimensions") or []:
                if dim.get("name") == "region_code":
                    return dim.get("value")
            return None

        exact = [row for row in rows if region_value(row) == region]
        global_rows = [row for row in rows if region_value(row) in (None, "")]
        selected = (exact or global_rows or [None])[0]
        if selected is None:
            return None
        total = selected.get("total_quota")
        usage = selected.get("total_usage") or {}
        usage_value = usage.get("value")
        return (
            float(total) if isinstance(total, (int, float)) else None,
            float(usage_value) if isinstance(usage_value, (int, float)) else None,
        )

    def agent(self, action, body):
        return cloud_call(
            action,
            self.api.call_api,
            f"/{action}/2025-10-30/agentkit/post/application_json/",
            "POST",
            {},
            [],
            {"Accept": "application/json", "Content-Type": "application/json"},
            body=body,
            response_type="object",
            auth_settings=["volcengineSign"],
            _return_http_data_only=False,
            **TIMEOUT,
        )

    def model_route(self, route):
        obj, _, headers = self.agent(
            "GetModelGatewayProvider", {"ProviderId": route["provider_id"]}
        )
        provider = obj["Provider"]
        require(
            provider["ProviderId"] == route["provider_id"]
            and provider["ModelGatewayId"] == route["gateway_id"],
            "MODEL_GATEWAY_PROVIDER_MISMATCH",
        )
        require(
            any(
                (m["ProviderModelId"], m["ProviderModelName"])
                == (route["model_id"], route["model_name"])
                for m in provider.get("ProviderModels") or []
            ),
            "MODEL_NOT_FOUND_IN_PROVIDER",
        )
        url = trusted_url(route["api_base_url"])
        require(
            any(
                row.get("BaseUrl", "").rstrip("/") == url
                for row in provider.get("BaseUrls") or []
            ),
            "MODEL_API_BASE_MISMATCH",
        )
        return request_id(headers)

    def preflight(self, *, skip_role=False):
        route_read = self.model_route(self.config["model_route"])
        if not skip_role:
            role_name = self.config["runtime_deployment"]["role_name"]
            role = cloud_call(
                "IAM_RUNTIME_ROLE",
                iam.IAMApi(self.api).get_role,
                iam.GetRoleRequest(role_name=role_name),
                **TIMEOUT,
            ).role
            require(
                role.role_name == role_name and "vefaas" in role.trust_policy_document,
                "RUNTIME_ROLE_TRUST_MISMATCH",
            )
        emit("model_route_verified", request_id=route_read)
        if self.config.get("consumer_reference"):
            # Before creating other resources, verify the referenced Consumer without persisting its key.
            self.consumer(**self.config["consumer_reference"])

    def consumer(self, consumer_id, api_key_id, config_id):
        require(
            all(
                isinstance(value, str)
                and re.fullmatch(prefix + r"[A-Za-z0-9-]+", value)
                for value, prefix in (
                    (consumer_id, "gc-"),
                    (api_key_id, "gck-"),
                    (config_id, "c-"),
                )
            ),
            "CONSUMER_REFERENCE_IDS",
        )

        def read(action, body, wrapper):
            obj, _, headers = self.agent(action, body)
            model = obj.get(wrapper) if isinstance(obj, dict) else None
            require(isinstance(model, dict), "CONSUMER_READBACK_FIELDS")
            return model, headers

        identity, _ = read(
            "GetGatewayConsumer", {"ConsumerId": consumer_id}, "Consumer"
        )
        require(
            identity.get("ConsumerId") == consumer_id
            and identity.get("Enable") is True,
            "CONSUMER_IDENTITY_MISMATCH_OR_DISABLED",
        )
        consumer, headers = read(
            "GetModelGatewayConsumerConfig", {"ConsumerId": config_id}, "Consumer"
        )
        route, quota = self.config["model_route"], self.config["model_token_quota"]
        require(
            consumer.get("ConsumerId") == config_id
            and consumer.get("ModelGatewayId") == route["gateway_id"],
            "CONSUMER_GATEWAY_MISMATCH",
        )
        source = consumer.get("ConsumerSource")
        require(
            isinstance(source, dict)
            and source.get("Type") == "GatewayConsumer"
            and source.get("ResourceId") == consumer_id,
            "CONSUMER_SOURCE_MISMATCH",
        )
        auth, rate = consumer.get("AuthzConfig"), consumer.get("RateLimitConfig")
        require(
            isinstance(auth, dict) and isinstance(rate, dict),
            "CONSUMER_READBACK_FIELDS",
        )
        require(
            auth.get("AllowAllProviders") is False
            and auth.get("AllowAllModelGatewayModels", False) is False
            and not auth.get("AllowedModelGatewayModels"),
            "CONSUMER_SCOPE_TOO_BROAD",
        )
        rows = auth.get("ProviderAuthzConfigs")
        require(
            isinstance(rows, list)
            and len(rows) == 1
            and isinstance(rows[0], dict)
            and rows[0].get("ProviderId") == route["provider_id"]
            and rows[0].get("AllowAllProviderModels") is False,
            "CONSUMER_PROVIDER_SCOPE_MISMATCH",
        )
        models = rows[0].get("AllowedProviderModels")
        require(
            isinstance(models, list)
            and len(models) == 1
            and isinstance(models[0], dict)
            and models[0].get("ProviderModelName") == route["model_name"],
            "CONSUMER_MODEL_SCOPE_MISMATCH",
        )
        rules = rate.get("Rules")
        require(
            rate.get("Enable") is True
            and quota["time_window"] == 60
            and isinstance(rules, list)
            and len(rules) == 1
            and isinstance(rules[0], dict)
            and rules[0].get("Type") == "Token"
            and rules[0].get("Period") == {"PeriodType": "Minute"}
            and rules[0].get("Value") == quota["value"],
            "CONSUMER_QUOTA_MISMATCH",
        )
        key, _ = read(
            "GetGatewayConsumerApiKey",
            {"ConsumerApiKeyId": api_key_id},
            "ConsumerApiKey",
        )
        require(
            key.get("ConsumerApiKeyId") == api_key_id
            and key.get("ConsumerId") == consumer_id,
            "CONSUMER_KEY_OWNER_MISMATCH",
        )
        value = key.get("ApiKey")
        require(
            isinstance(value, str)
            and 1 <= len(value) <= 256
            and not any(c.isspace() for c in value),
            "CONSUMER_KEY_INVALID",
        )
        emit(
            "consumer_verified",
            consumer_id=consumer_id,
            api_key_id=api_key_id,
            config_id=config_id,
            request_id=request_id(headers),
        )
        return value

    def runtime_ownership(self, known_id, *, scenario="s01"):
        name = scenario + "-" + self.config["delivery_run"]
        body = {"MaxResults": 100}
        matches = []
        seen = set()
        for _ in range(100):
            result, _, _ = self.agent("ListRuntimes", body)
            matches.extend(
                row["RuntimeId"]
                for row in result.get("AgentKitRuntimes") or []
                if row["Name"] == name
            )
            token = result.get("NextToken")
            if not token:
                require(
                    matches == ([known_id] if known_id else []),
                    "S02_RUNTIME_OWNERSHIP_MISMATCH"
                    if scenario == "s02"
                    else "RUNTIME_OWNERSHIP_MISMATCH",
                )
                return
            require(token not in seen, "RUNTIME_LIST_PAGINATION_LOOP")
            seen.add(token)
            body["NextToken"] = token
        raise Blocked("RUNTIME_LIST_PAGINATION_LIMIT")

    def image(self, image_tag, image_digest, *, repository=None):
        cfg = repository or self.config["runtime_image_build"]
        prefix = f"{cfg['registry']}-{self.config['region']}.cr.volces.com/{cfg['namespace']}/{cfg['repository']}"
        require(
            image_tag.startswith(prefix + ":")
            and image_digest.startswith(prefix + "@sha256:"),
            "IMAGE_REPOSITORY_MISMATCH",
        )
        tag = image_tag.rsplit(":", 1)[1]
        digest = image_digest.rsplit("@", 1)[1]
        result, _, headers = cloud_call(
            "CR_READ_TAG",
            self.cr.list_tags_with_http_info,
            cr.ListTagsRequest(
                registry=cfg["registry"],
                namespace=cfg["namespace"],
                repository=cfg["repository"],
                page_number=1,
                page_size=10,
                filter=cr.FilterForListTagsInput(names=[tag]),
            ),
            _return_http_data_only=False,
            **TIMEOUT,
        )
        matches = [item for item in result.items or [] if item.name == tag]
        require(
            len(matches) == 1
            and matches[0].digest == digest
            and [(i.os, i.architecture) for i in matches[0].image_attributes or []]
            == [("linux", "amd64")],
            "CR_TAG_DIGEST_OR_PLATFORM_MISMATCH",
        )
        emit(
            "cr_image_verified",
            digest=digest,
            platform="linux/amd64",
            request_id=request_id(headers),
        )
        return request_id(headers)


def verify_model_envs(
    actual,
    expected,
    expected_model_key,
    *,
    reference=None,
    region=None,
    require_role_reference=False,
):
    require(
        all(actual.get(k) == v for k, v in expected.items()),
        "RUNTIME_ENV_READBACK_MISMATCH",
    )
    # A server-side secret need not appear in GetRuntime. If returned, compare
    # only in memory; never include it in Terraform variables or evidence.
    returned_key = actual.get("MODEL_AGENT_API_KEY")
    require(
        returned_key is None
        or (
            isinstance(returned_key, str)
            and returned_key.isascii()
            and hmac.compare_digest(returned_key, expected_model_key)
        ),
        "RUNTIME_MODEL_KEY_MISMATCH",
    )
    if require_role_reference:
        require(reference is not None, "RUNTIME_MODEL_KEY_REFERENCE_MISMATCH")
        require(returned_key is None, "RUNTIME_MODEL_KEY_UNEXPECTED_PLAINTEXT")
    if returned_key is None and reference is not None:
        require(
            isinstance(reference, dict)
            and re.fullmatch(r"gc-[A-Za-z0-9-]+", str(reference.get("consumer_id", "")))
            and re.fullmatch(r"gck-[A-Za-z0-9-]+", str(reference.get("api_key_id", "")))
            and isinstance(region, str)
            and region
            and actual.get("MODEL_AGENT_REGION") == region
            and actual.get("MODEL_AGENT_CONSUMER_ID") == reference["consumer_id"]
            and actual.get("MODEL_AGENT_CONSUMER_API_KEY_ID")
            == reference["api_key_id"],
            "RUNTIME_MODEL_KEY_REFERENCE_MISMATCH",
        )
        return "role-reference-verified"
    return "verified" if returned_key is not None else "UNKNOWN"
