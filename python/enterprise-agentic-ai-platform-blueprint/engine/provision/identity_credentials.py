"""Read an Agent Identity API Key with a Workload access token."""


class IdentityKeyUnavailable(Exception):
    """Retain the failed stage and HTTP status without the SDK response."""

    def __init__(self, stage, status=None, request_id=None):
        super().__init__(stage)
        self.stage = stage
        self.request_id = request_id
        self.status = status if type(status) is int else None


def managed_api_key(
    region, workload_pool, workload, credential_pool, provider_name, *, credentials=None
):
    stage = "identity_sdk"
    try:
        import volcenginesdkcore as core
        import volcenginesdkid as identity
        from volcenginesdkcore.auth.providers.default_provider import (
            DefaultCredentialProvider,
        )

        config = core.Configuration()
        config.region = region
        if credentials is None:
            config.credential_provider = DefaultCredentialProvider()
        else:
            config.ak, config.sk, config.session_token = credentials
        config.debug = False
        config.auto_retry = False
        api = identity.IDApi(core.ApiClient(config))

        stage = "workload_token"
        token = api.get_workload_access_token(
            identity.GetWorkloadAccessTokenRequest(
                name=workload, workload_pool_name=workload_pool
            ),
            _request_timeout=(5, 10),
        ).workload_access_token
        if not token:
            raise ValueError

        stage = "get_resource_api_key"
        response, _, headers = api.get_resource_api_key_with_http_info(
            identity.GetResourceApiKeyRequest(
                identity_token=token,
                pool_name=credential_pool,
                provider_name=provider_name,
            ),
            _request_timeout=(5, 10),
            _return_http_data_only=False,
        )
        key = response.api_key
        if (
            not isinstance(key, str)
            or not key
            or key != key.strip()
            or "\r" in key
            or "\n" in key
        ):
            raise ValueError
        return key, headers
    except Exception as exc:
        import json
        import re

        try:
            request_id = json.loads(exc.body)["ResponseMetadata"]["RequestId"]
        except (AttributeError, KeyError, ValueError, TypeError):
            request_id = None
        if not isinstance(request_id, str) or not re.fullmatch(
            r"[A-Za-z0-9_.-]{6,128}", request_id
        ):
            request_id = None
        raise IdentityKeyUnavailable(
            stage, getattr(exc, "status", None), request_id
        ) from None
