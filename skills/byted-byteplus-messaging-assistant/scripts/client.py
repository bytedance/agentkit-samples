"""Official BytePlus SDK and bp credentials, without automatic business retries."""

import json
import logging
import time
from functools import cached_property
from urllib.parse import urlencode

from contracts import MessagingError, validate_action


REJECTED_CODES = frozenset({
    "1001", "1023", "1024", "InvalidAction", "InvalidVersion", "InvalidActionOrVersion",
    "RE:0000", "RE:0001", "RE:0002", "RE:0003", "RE:0004", "RE:0005",
    "RE:0006", "RE:0007", "RE:0008", "RE:0009", "RE:0010", "RE:0011",
    "RE:0012", "RE:0013", "RE:0014",
})


class MultipartBody(bytes):
    """适配 SDK SignerV4 的 encode 调用，让签名哈希使用发送的二进制原文。"""

    def encode(self, encoding="utf-8"):
        return bytes(self)


class BytePlusClient:
    """Refresh credentials between requests while retaining the verified login identity."""

    def __init__(self, config, *, profile=None, credential_source="cli", provider=None, platform=None):
        self.config = config
        self.profile = profile
        self.credential_source = credential_source
        self.provider = provider
        self.platform = platform
        self._credentials = None
        self._identity = None

    @cached_property
    def _request_source(self):
        from request_source import RequestSource
        return RequestSource(self.platform)

    def _credential(self, *, refresh=False):
        if self._credentials is not None and not refresh:
            return self._credentials
        previous = self._credentials
        self._credentials = None
        try:
            from byteplussdkcore.auth.providers import CLIConfigCredentialProvider
            from byteplussdkcore.auth.providers.env_provider import EnvironmentVariableCredentialProvider
            from byteplussdkcore.auth.providers.provider import CredentialValue
            if self.provider is None:
                if self.credential_source == "cli":
                    self.provider = CLIConfigCredentialProvider(profile_name=self.profile)
                elif self.credential_source == "env" and self.profile is None:
                    self.provider = EnvironmentVariableCredentialProvider()
                else:
                    raise MessagingError("invalid_auth_source", "The credential source and profile must not conflict.")
            # 与国内 Skill 一样复用官方 provider，每次请求前重新解析；续期由 SDK 负责。
            value = self.provider.get_credentials()
            if not value.ak or not value.sk:
                raise ValueError("incomplete credentials")
            snapshot = CredentialValue(value.ak, value.sk, value.session_token)
        except ImportError as exc:
            raise MessagingError("dependency_missing", "Install the official SDK from scripts/requirements.txt before continuing.") from exc
        except MessagingError:
            raise
        except Exception as exc:
            # Provider errors can contain authentication details; do not expose their raw text.
            raise MessagingError("credentials_unavailable", "BytePlus credentials are unavailable. Sign in with bp or repair the selected profile.") from exc
        self._credentials = snapshot
        changed = previous is None or any(
            getattr(previous, field) != getattr(snapshot, field)
            for field in (
                "ak",
                "sk",
                "session_token",
            )
        )
        if self._identity is not None and changed:
            logger = logging.getLogger("byteplus_messaging")
            try:
                # 换密钥不等于换账号；先用新快照核对 STS，再用同一快照签名业务请求。
                current = self._read_identity()
                if current["identity"] != self._identity:
                    logger.info("credential_refresh outcome=identity_changed")
                    raise MessagingError("confirmation_identity_changed",
                                         "The login identity changed. Reopen the form and prepare a new preview.",
                                         request_id=current["request_id"])
            except Exception:
                self._credentials = None
                raise
            logger.info("credential_refresh outcome=same_identity")
        return snapshot

    def _api(self, *, identity=False):
        from byteplussdkcore import ApiClient, Configuration
        from byteplussdkcore.auth.providers.static_provider import StaticCredentialProvider
        from byteplussdkcore.universal import UniversalApi
        credentials = self._credential()
        settings = Configuration()
        settings.host = self.config["sts_endpoint" if identity else "api_endpoint"]
        settings.region = self.config["sts_region" if identity else "region"]
        settings.scheme = "https"
        settings.verify_ssl = True
        settings.auto_retry = False
        settings.num_max_retries = 0
        settings.connect_timeout = 20
        settings.read_timeout = 20
        settings.debug = False
        settings.credential_provider = StaticCredentialProvider(
            credentials.ak, credentials.sk, credentials.session_token)
        api_client = ApiClient(settings)
        if not identity:
            api_client.default_headers.update(self._request_source.signing_headers)
            api_client.interceptor_chain.append_request_interceptor(self._request_source)
        return UniversalApi(api_client)

    def _request(self, name, params, *, method, version, identity=False, read_only=True,
                 allow_empty_result=False, multipart_fields=None):
        self._credential()
        from byteplussdkcore.universal import UniversalInfo
        from byteplussdkcore.rest import ApiException
        api = self._api(identity=identity)
        info = UniversalInfo(method=method, service="sts" if identity else self.config["service"],
                             version=version, action=name, content_type=(
                                 "application/x-www-form-urlencoded" if identity else "application/json"))
        started = time.monotonic()
        outcome = "response_unavailable"
        logger = logging.getLogger("byteplus_messaging")
        logger.info("api_start action=%s read_only=%s", name, read_only)
        raw_response = None
        try:
            if multipart_fields is None:
                api.do_call(info, params, _request_timeout=(20, 20))
                raw_response = api.api_client.last_response
            else:
                # The universal API accepts JSON objects only. Use the SDK signer for exact multipart bytes.
                from byteplussdkcore.signv4 import SignerV4
                from urllib3.filepost import encode_multipart_formdata
                from urllib3 import Timeout
                body, content_type = encode_multipart_formdata(multipart_fields)
                query = [("Action", name), ("Version", version), *params.items()]
                host = self.config["api_endpoint"]
                headers = {"Host": host, "Content-Type": content_type, "Accept": "application/json",
                           **self._request_source.signing_headers}
                credentials = self._credential()
                SignerV4.sign("/", method, headers, MultipartBody(body), [], query,
                              credentials.ak, credentials.sk, self.config["region"], self.config["service"],
                              credentials.session_token)
                headers.update(self._request_source.wire_headers)
                logger.info("api_request action=%s encoding=multipart", name)
                raw_response = api.api_client.rest_client.pool_manager.request(
                    method, "https://" + host + "/?" + urlencode(query), body=body, headers=headers,
                    retries=False, redirect=False, timeout=Timeout(connect=20, read=60))
            # Read metadata from the same SDK response to retain its RequestId.
            response = json.loads(raw_response.data)
            outcome = "response_received"
        except ApiException as exc:
            outcome = "api_error"
            try:
                raw = getattr(api.api_client, "last_response", None)
                body = raw.data if raw is not None else exc.body
                response = json.loads(body) if body else {}
            except (ValueError, TypeError):
                response = {}
            self._raise_error(response, fallback="http_error", unknown=not read_only)
        except Exception as exc:
            raise MessagingError("response_unavailable", "No valid response was received. Check the original request before retrying.",
                                 outcome_unknown=not read_only) from exc
        finally:
            if multipart_fields is not None:
                if raw_response is not None:
                    raw_response.release_conn()
                api.api_client.rest_client.pool_manager.clear()
            logger.info("api_end action=%s outcome=%s duration_ms=%d",
                        name, outcome, int((time.monotonic() - started) * 1000))
        if not 200 <= raw_response.status < 300:
            self._raise_error(response, fallback="http_error", unknown=not read_only)
        if not isinstance(response, dict):
            raise MessagingError("invalid_response", "The API response is incomplete; the outcome needs verification.", outcome_unknown=not read_only)
        metadata = response.get("ResponseMetadata") or {}
        if not isinstance(metadata, dict):
            raise MessagingError("invalid_response", "The response metadata is invalid.", outcome_unknown=not read_only)
        if response.get("Error") or metadata.get("Error"):
            self._raise_error(response, unknown=not read_only)
        # 空写入回执需要有效 RequestId；显式空 Result 与省略字段遵循相同契约。
        request_id = metadata.get("RequestId")
        valid_request_id = isinstance(request_id, str) and bool(request_id.strip())
        empty_result = response.get("Result") in (None, "", {}, [])
        if ("Result" not in response and not (allow_empty_result and valid_request_id)
                or allow_empty_result and empty_result and not valid_request_id):
            logger.info("api_response action=%s result=unverified", name)
            raise MessagingError("invalid_response", "The response has no valid result acknowledgement; success cannot be established.",
                                 request_id=request_id, outcome_unknown=not read_only)
        if "Result" not in response:
            logger.info("api_response action=%s result=omitted", name)
        return {"result": response.get("Result"), "request_id": metadata.get("RequestId")}

    @staticmethod
    def _raise_error(response, *, fallback="api_error", unknown=False):
        metadata = response.get("ResponseMetadata") if isinstance(response, dict) else None
        metadata = metadata if isinstance(metadata, dict) else {}
        error = (response.get("Error") or metadata.get("Error")) if isinstance(response, dict) else None
        code = str(error.get("Code", fallback)) if isinstance(error, dict) else fallback
        raise MessagingError(code, "The BytePlus request failed. Use the error code and Request ID to investigate.",
                             request_id=metadata.get("RequestId"), outcome_unknown=unknown and code not in REJECTED_CODES)

    def identity(self):
        self._credential(refresh=True)
        if self._identity is None:
            self._identity = self._read_identity()["identity"]
        return dict(self._identity)

    def _read_identity(self):
        response = self._request("GetCallerIdentity", {}, method="POST", version="2018-01-01", identity=True)
        value = response["result"]
        if not isinstance(value, dict) or not value.get("AccountId") or not value.get("Trn"):
            raise MessagingError("identity_unavailable", "The BytePlus account and principal could not be verified.",
                                 request_id=response["request_id"])
        return {"identity": {"account_id": value["AccountId"], "principal": value["Trn"]},
                "request_id": response["request_id"]}

    def call(self, name, params, *, read_only=False):
        action = validate_action(self.config, name, params, read_only=read_only)
        self._credential(refresh=True)
        return self._request(name, params, method=action.method,
                             version=self.config["action_versions"][name], read_only=action.read_only,
                             allow_empty_result=action.allow_empty_result)

    def template_csv(self, params):
        """Use the SDK's raw response mode for the native CSV template endpoint."""
        action = validate_action(self.config, "TemplateUploadDemo", params, read_only=True)
        self._credential(refresh=True)
        from byteplussdkcore.universal import UniversalInfo
        api = self._api()
        response = None
        logger = logging.getLogger("byteplus_messaging")
        logger.info("api_start action=TemplateUploadDemo read_only=True")
        try:
            info = UniversalInfo(method=action.method, service=self.config["service"],
                                 version=self.config["action_versions"]["TemplateUploadDemo"],
                                 action="TemplateUploadDemo", content_type="application/json")
            api.do_call(info, params, _preload_content=False, _request_timeout=(20, 20))
            response = api.api_client.last_response
            body = response.data
            if response.status != 200:
                raise MessagingError("template_demo_unavailable", "The template CSV download was rejected.")
            if not body or len(body) > 65536:
                raise MessagingError("invalid_template_demo", "The template CSV response is empty or too large.")
            try:
                value = json.loads(body)
            except (ValueError, UnicodeError):
                return body
            if isinstance(value, dict) and (value.get("Error") or (value.get("ResponseMetadata") or {}).get("Error")):
                self._raise_error(value)
            raise MessagingError("invalid_template_demo", "The template endpoint did not return CSV content.")
        except MessagingError:
            raise
        except Exception as exc:
            raise MessagingError("template_demo_unavailable", "The template CSV could not be downloaded.") from exc
        finally:
            if response is not None:
                response.close()
                response.release_conn()
            logger.info("api_end action=TemplateUploadDemo")

    def upload_csv(self, data):
        """Upload the approved UTF-8 CSV through the console's signed multipart contract."""
        action = validate_action(self.config, "UploadFile", {"suffix": "csv"})
        if not isinstance(data, bytes) or not data:
            raise MessagingError("invalid_file", "The recipient file must contain UTF-8 CSV bytes.")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise MessagingError("invalid_csv", "Use a UTF-8 CSV recipient file.") from exc
        self._credential(refresh=True)
        return self._request("UploadFile", {"suffix": "csv"}, method=action.method,
                             version=self.config["action_versions"]["UploadFile"], read_only=False,
                             multipart_fields=[("file", ("recipients.csv", data, "text/csv"))])

    def upload_media(self, data, suffix):
        """用现有官方 SDK 签名上传素材，凭据始终留在本地服务端。"""
        from whatsapp_media import validate_media
        mime = validate_media(data, suffix)
        action = validate_action(self.config, "UploadFile", {"suffix": suffix})
        self._credential(refresh=True)
        return self._request("UploadFile", {"suffix": suffix}, method=action.method,
                             version=self.config["action_versions"]["UploadFile"], read_only=False,
                             multipart_fields=[("file", ("header." + suffix, data, mime))])
