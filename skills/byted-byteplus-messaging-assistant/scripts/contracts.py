"""Native BytePlus Messaging contracts with explicit per-action API versions."""

from dataclasses import dataclass
import json
from pathlib import Path
import re


class MessagingError(Exception):
    """A public diagnostic without credentials or raw request bodies."""

    def __init__(self, code, message, *, request_id=None, outcome_unknown=False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.request_id = request_id
        self.outcome_unknown = outcome_unknown

    def as_dict(self):
        return {"success": False, "error": {
            "code": self.code, "message": self.message,
            "request_id": self.request_id, "outcome_unknown": self.outcome_unknown,
        }}


@dataclass(frozen=True)
class Action:
    method: str = "GET"
    read_only: bool = True
    required: tuple = ()
    optional: tuple = ()
    time_fields: tuple = ()
    timezone_field: str | None = None
    max_page_size: int | None = None
    private_result_fields: tuple = ()
    allow_empty: tuple = ()
    allow_empty_result: bool = False


RECORD_PRIVATE_FIELDS = ("description", "desc", "detail", "originErrDesc", "smpcStat")
ACTIONS = {
    "CheckForeignPhoneNum": Action(required=("phoneNum",), allow_empty_result=True),
    "GetSmsSendLogDetail": Action(required=("MessageID",)),
    "GetSmsMsgCount": Action(method="POST", required=("content",), allow_empty=("content",)),
    "GetSubAccountListForAgent": Action(method="POST", optional=("subAccount", "subAccountName", "pageIndex", "pageSize",
                                                                "tagFilter", "project", "allStatus")),
    "GetSubAccountDetail": Action(required=("subAccount",)),
    "SendSms": Action(method="POST", read_only=False,
                      required=("SmsAccount", "TemplateID", "TemplateParam", "PhoneNumbers", "From"),
                      optional=("Tag",)),
    "ListAllSmsProduct": Action(),
    "ActivateSmsProductInOneStep": Action(
        method="POST", read_only=False, required=("product",), allow_empty_result=True),
    "GetWabaAccountList": Action(optional=("subAccount",)),
    "GetSubAccountWaFromNumberList": Action(required=("subAccount",), optional=("fromNumber",)),
    "GetChannelTemplateList": Action(required=("subAccount", "area", "category"),
                                     optional=("templateId", "name", "status")),
    "ListSmsSendLogForAgent": Action(method="POST", required=("FromTime", "ToTime", "Page", "PageSize"),
                                     optional=("SubAccount", "MessageId", "Mobile", "TemplateId", "Signature"),
                                     time_fields=("FromTime", "ToTime"), private_result_fields=RECORD_PRIVATE_FIELDS),
    "GetWhatsappSendLog": Action(required=("fromTime", "toTime", "pageIndex", "pageSize", "queryLogType"),
                                  optional=("subAccount", "messageId", "mobile", "fromNumber", "templateId",
                                            "channelType", "isoCodeFilter", "status", "isPhonePlainText"),
                                  time_fields=("fromTime", "toTime"), private_result_fields=RECORD_PRIVATE_FIELDS),
    # TemplateId is declared but not forwarded to the statistics service; reject that filter.
    "GetTotalSendCountStat": Action(required=("StartTime", "EndTime", "TimeZone"),
                                    optional=("SmsAccount", "ChannelType", "IsoCode", "Signature"),
                                    time_fields=("StartTime", "EndTime"), timezone_field="TimeZone"),
    "GetWhatsappStatistic": Action(required=("fromTime", "toTime", "timeZone"),
                                   optional=("subAccount", "wabaId", "isoCode", "channelType"),
                                   time_fields=("fromTime", "toTime"), timezone_field="timeZone"),
}

CALLBACK_FIELDS = ("moUrl", "reportUrl", "templateUrl", "clickUrl",
                   "waMoUrl", "waReportUrl", "waTemplateUrl")
CHANNEL_TEMPLATE_FIELDS = ("subAccount", "category", "channelType", "area", "templateName")
ACTIONS.update({
    "GetChannelTemplateDetail": Action(required=("subAccount", "category", "id")),
    "GetTemplateLanguageList": Action(optional=("category",)),
    "CheckChannelTemplateLanguageDup": Action(required=("category", "subAccount", "templateName", "wabaId"),
                                             allow_empty_result=True),
    "ApplyChannelTemplate": Action("POST", False, CHANNEL_TEMPLATE_FIELDS,
                                    ("content", "sms", "desc", "callbackUrl", "bind", "languages", "whatsapp")),
    "EditChannelTemplate": Action("POST", False, CHANNEL_TEMPLATE_FIELDS + ("id", "templateId"),
                                   ("languages", "whatsapp"), allow_empty_result=True),
    "GetBatchTaskList": Action(required=("subAccount", "pageIndex", "pageSize"),
                               optional=("taskName", "signature", "templateId", "templateName",
                                         "createTimeRangeStart", "createTimeRangeEnd", "isSchedule")),
    "GetBatchTaskDetail": Action(required=("subAccount", "taskId")),
    "TemplateUploadDemo": Action("POST", True, ("subAccount", "templateId")),
    "SetBatchTask": Action("POST", False,
                           ("subAccount", "name", "sid", "templateId", "templateName", "channelType",
                            "scheduled", "sendTime", "fileUrl")),
    "ConsentBatchTask": Action("POST", False, ("subAccount", "taskId"), allow_empty_result=True),
    "DeleteBatchTask": Action("POST", False, ("subAccount", "taskId"), allow_empty_result=True),
    "UploadFile": Action("POST", False, ("suffix",)),
    "GetFilePublicTosURL": Action(required=("fileName",)),
})

IDENTITY_FIELDS = frozenset({"Account", "account", "AccountId", "accountId", "account_id",
                             "X-Account-Id", "X-Top-Account-Id", "X-Top-User-Id"})
PROTOCOL_FIELDS = frozenset({"Action", "Version", "Service", "Region", "Authorization"})
PRIVATE_FIELDS = frozenset({
    "Mobile", "mobile", "Mobiles", "mobiles", "PhoneNumbers", "phoneNumbers",
    "PhoneNumber", "phoneNumber", "Phone", "phone", "encryptMobile",
    "FromNumber", "fromNumber", "from_number",
    "Content", "content", "TemplateParam", "templateParam", "TemplateParams", "templateParams",
    "AccessKey",
    "SecretKey",
    "SessionToken",
    "access_key",
    "secret_key",
    "session_token",
    "Authorization",
    "authorization",
    "Password",
    "password",
    "token",
    "Token",
    "apiKey",
    "access-key",
    "secret-key",
    "session-token",
    "access_token",
    "refresh_token",
    "ErrorMessage", "errorMessage", "components", "example", "examples", "Tag", "tag",
    "sendContent", "templateContent", "resultUrl", "ResultURL", "url", "fileUrl", "fileViewUrl", "file", "key", "callbackUrl",
    "apiPassword",
    "rawUrl", "RawUrl", *CALLBACK_FIELDS,
    "signatureUrl", "vmsMoUrl", "vmsReportUrl", "vmsTemplateUrl", "aimMoUrl", "aimReportUrl",
    "aimTemplateUrl", "aimSmsReportUrl", "aimMaterialUrl", "signatureIdentificationUrl", "urlConfig",
})

CREDENTIAL_FIELDS = frozenset({
    "AccessKey",
    "SecretKey",
    "SessionToken",
    "access_key",
    "secret_key",
    "session_token",
    "Authorization",
    "authorization",
    "Password",
    "password",
    "apiPassword",
    "apiKey",
    "token",
    "Token",
    "access-key",
    "secret-key",
    "session-token",
    "access_token",
    "refresh_token",
})


def load_runtime(path=None):
    """Load the packaged environment without guessing missing API versions."""
    path = Path(path) if path else Path(__file__).with_name("runtime_environment.json")
    config = json.loads(path.read_text(encoding="utf-8"))
    for key in ("environment", "api_endpoint", "service", "region", "console_url",
                "onboarding_document", "onboarding_console_url", "signin_endpoint", "login_region", "sts_endpoint", "sts_region"):
        if not isinstance(config.get(key), str) or not config[key]:
            raise MessagingError("runtime_invalid", "The package runtime configuration is incomplete.")
    if config["service"] != "volcSMS" or not isinstance(config.get("action_versions"), dict):
        raise MessagingError("runtime_invalid", "This package does not target the existing BytePlus Messaging API.")
    for key in ("api_endpoint", "sts_endpoint"):
        if not re.fullmatch(r"[a-z0-9.-]+\.byteplusapi\.com", config[key]):
            raise MessagingError("runtime_invalid", "The package must use declared BytePlus HTTPS endpoints.")
    if set(config["action_versions"]) != set(ACTIONS):
        raise MessagingError("runtime_invalid", "Action contracts and API version bindings do not match.")
    for version in config["action_versions"].values():
        if version is not None and (not isinstance(version, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", version)):
            raise MessagingError("runtime_invalid", "An API version has an invalid format.")
    return config


def validate_action(config, name, params, *, read_only=False):
    if name not in ACTIONS:
        raise MessagingError("action_not_supported", "This action is outside the supported skill capabilities.")
    action = ACTIONS[name]
    if read_only and not action.read_only:
        raise MessagingError("write_requires_confirmation", "Preview and confirmation are required before a write operation.")
    if not isinstance(params, dict) or any(not isinstance(key, str) for key in params):
        raise MessagingError("invalid_params", "API parameters must be a JSON object.")
    if (IDENTITY_FIELDS | PROTOCOL_FIELDS).intersection(params):
        raise MessagingError("identity_override_forbidden", "Identity and protocol fields come from authorization and the package.")
    if (name == "ApplyChannelTemplate" and params.get("category") == "SMS"
            and {"languages", "whatsapp"}.intersection(params)):
        raise MessagingError("unsupported_params", "SMS applications do not accept WhatsApp fields.")
    if (name == "EditChannelTemplate" or
            name == "ApplyChannelTemplate" and "category" in params and params["category"] != "SMS"):
        whatsapp = params.get("whatsapp")
        supported = {"I18N_WA_AUTH": (1,), "I18N_WA_MKT": (2, 3), "I18N_WA_UTILITY": (2,)}
        if (params.get("category") != "WA" or params.get("channelType") not in supported
                or not isinstance(whatsapp, dict) or type(whatsapp.get("templateType")) is not int
                or whatsapp["templateType"] not in supported[params["channelType"]]):
            raise MessagingError("template_write_not_supported",
                                 "Only SMS, WhatsApp authentication, custom and marketing carousel templates are supported.")
        from whatsapp_form import validate_template
        validate_template(params)
    if set(params) - set(action.required + action.optional):
        raise MessagingError("unsupported_params", "The request contains unsupported fields; filters and field names are never silently rewritten.")
    if name == "GetSmsMsgCount" and not isinstance(params.get("content"), str):
        raise MessagingError("invalid_params", "SMS content must be a string.")
    if name == "ActivateSmsProductInOneStep":
        products = params.get("product")
        if (not isinstance(products, list) or len(products) > 1
                or any(not isinstance(product, str) or product not in ("sms_intl", "Whatsapp_SMS")
                       for product in products)):
            raise MessagingError("invalid_params", "Activation accepts an empty product list or one SMS/WhatsApp product.")
    if any(key not in params or params[key] is None or
           (params[key] == "" and key not in action.allow_empty) for key in action.required):
        raise MessagingError("invalid_params", "Required API parameters are missing.")
    for key in ("subAccount", "SmsAccount", "templateId", "TemplateID", "messageId",
                "senderId", "fromNumber", "area", "wabaId", "channelType", "ChannelType",
                "isoCode", "IsoCode", "isoCodeFilter", "Signature", "SubAccount", "TemplateId", "MessageId", "Mobile",
                "MessageID", "phoneNum"):
        if key in params and (not isinstance(params[key], str) or not params[key]):
            raise MessagingError("invalid_params", "Identifiers and filters must be nonempty strings.")
    for key in ("pageIndex", "pageSize", "page", "id", "Page", "PageSize"):
        if key in params and (type(params[key]) is not int or params[key] < 1):
            raise MessagingError("invalid_pagination", "Pagination parameters must be positive integers.")
    if action.max_page_size and params.get("pageSize", 0) > action.max_page_size:
        raise MessagingError("invalid_pagination", "pageSize exceeds the supported maximum for this action.")
    if action.time_fields:
        start, end = (params.get(key) for key in action.time_fields)
        if type(start) is not int or type(end) is not int or not 0 < start < end:
            raise MessagingError("invalid_time_range", "Use an increasing range of Unix seconds; the range is never expanded automatically.")
    if action.timezone_field and params[action.timezone_field] not in ("Etc/GMT", "Asia/Shanghai"):
        raise MessagingError("unsupported_timezone", "Only Etc/GMT and Asia/Shanghai have verified server semantics for this action.")
    if name == "GetChannelTemplateList":
        if params["category"] not in ("SMS", "WA"):
            raise MessagingError("invalid_channel", "Choose SMS or WA for template queries.")
        if params["category"] == "SMS" and "status" in params:
            raise MessagingError("unsupported_params", "The SMS branch ignores status; inspect the returned review state instead.")
    if name == "GetChannelTemplateDetail" and params["category"] != "WA":
        raise MessagingError("invalid_channel", "Template detail is supported for WhatsApp only; use the list for SMS.")
    if name == "GetWhatsappSendLog":
        if type(params["queryLogType"]) is not int or params["queryLogType"] not in (1, 2):
            raise MessagingError("invalid_params", "queryLogType must be 1 (outbound) or 2 (inbound).")
        if params["queryLogType"] == 2 and {"messageId", "templateId", "channelType", "status"}.intersection(params):
            raise MessagingError(
                "unsupported_params",
                "Message ID, template ID, channel type, and send status filters apply to outbound WhatsApp records.",
            )
        if params.get("isPhonePlainText", False) is not False:
            raise MessagingError("private_query_not_supported", "Generic record queries do not request plaintext phone numbers.")
    if not config["action_versions"].get(name):
        raise MessagingError("api_binding_unverified", f"The package has no verified API version binding for {name}.")
    return action


def public_result(value, *, additional_private_fields=()):
    """Preserve structure while removing declared private fields from a copy."""
    if isinstance(value, dict):
        return {key: public_result(item, additional_private_fields=additional_private_fields)
                for key, item in value.items()
                if key not in PRIVATE_FIELDS and key not in additional_private_fields}
    if isinstance(value, list):
        return [public_result(item, additional_private_fields=additional_private_fields) for item in value]
    return value


def credential_free_result(value):
    """Allow private business data in local files, but never persist credentials."""
    if isinstance(value, dict):
        return {key: credential_free_result(item) for key, item in value.items() if key not in CREDENTIAL_FIELDS}
    if isinstance(value, list):
        return [credential_free_result(item) for item in value]
    return value
