"""Queries, service onboarding, and confirmed international SMS operations."""

import hashlib
import html
import json
import os
import re

from contracts import ACTIONS, MessagingError, credential_free_result, public_result, validate_action
from private_files import write_private


SMS_FIELDS = frozenset({"SmsAccount", "TemplateID", "TemplateParam", "PhoneNumbers", "From", "Tag"})
VARIABLE = re.compile(r"\$\{([^{}]+)\}")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode()).hexdigest()


def sms_fingerprint(request, variables):
    """Identify equivalent sends independently of JSON formatting and tracking tags."""
    payload = {key: value for key, value in request.items() if key != "Tag"}
    payload["TemplateParam"] = variables
    return digest(payload)


def unique_fields(items):
    result = {}
    for key, value in items:
        if key in result:
            raise MessagingError("invalid_json", "The JSON document contains duplicate fields.")
        result[key] = value
    return result


def read_json(path):
    try:
        with open(path, encoding="utf-8") as stream:
            value = json.load(stream, object_pairs_hook=unique_fields)
    except (OSError, ValueError) as exc:
        raise MessagingError("input_unavailable", "The request JSON file could not be read.") from exc
    if not isinstance(value, dict):
        raise MessagingError("invalid_json", "The request file must contain a JSON object.")
    return value


def statistics_metadata(action, result):
    rows_key = {
        "GetTotalSendCountStat": "list",
        "GetWhatsappStatistic": "data",
    }.get(action)
    if rows_key is None:
        return {}
    metadata = {"scope_verification": "server_response_does_not_echo_filters"}
    if isinstance(result, dict) and result.get(rows_key) == []:
        metadata.update(
            data_status="empty_unverified",
            statistics_note=(
                "The statistics API returned no rows for this scope. Activity and the downstream query outcome "
                "remain unverified. Use the Request ID to investigate an unexpected empty result."
            ),
        )
    return metadata


class Messaging:
    def __init__(self, client, store):
        self.client = client
        self.config = client.config
        self.store = store

    def _scope(self):
        identity = self.client.identity()
        realm = {key: self.config[key] for key in ("environment", "api_endpoint", "service", "region")}
        return identity, digest({"identity": identity, "realm": realm})

    def query(self, action, params, *, private_output=None):
        if action == "TemplateUploadDemo":
            raise MessagingError("private_query_not_supported", "Use the dedicated batch-template command for this response.")
        spec = validate_action(self.config, action, params, read_only=True)
        group_field = {"GetTotalSendCountStat": "SmsAccount",
                       "ListSmsSendLogForAgent": "SubAccount"}.get(action)
        if group_field and group_field in params:
            group = params[group_field]
            lookup = self.client.call("GetSubAccountDetail", {"subAccount": group}, read_only=True)
            detail = lookup["result"]
            if not isinstance(detail, dict) or detail.get("subAccountId") != group:
                raise MessagingError("message_group_unverified",
                                     "Use a message-group ID returned for this account; do not substitute its display name.",
                                     request_id=lookup["request_id"])
        if action == "GetWhatsappStatistic" and "wabaId" in params:
            group = params.get("subAccount")
            scope = {"subAccount": group} if group is not None else {}
            lookup = self.client.call("GetWabaAccountList", scope, read_only=True)
            bindings = lookup["result"]
            rows = bindings.get("wabaList") if isinstance(bindings, dict) else None
            if not isinstance(rows, list) or not any(
                isinstance(row, dict) and row.get("wabaId") == params["wabaId"]
                and (group is None or row.get("subAccount") == group)
                for row in rows
            ):
                raise MessagingError(
                    "waba_scope_unverified",
                    "Choose a WABA listed for the current account and, when specified, the selected message group.",
                    request_id=lookup["request_id"],
                )
        response = self.client.call(action, params, read_only=True)
        metadata = {"request_id": response["request_id"], **statistics_metadata(action, response["result"])}
        if private_output:
            body = json.dumps(credential_free_result(response), ensure_ascii=False, indent=2).encode()
            return {"action": action, "private_file": write_private(private_output, body), **metadata}
        result = {"action": action, "result": public_result(
            response["result"], additional_private_fields=spec.private_result_fields), **metadata}
        if action == "GetChannelTemplateList":
            result["coverage"] = {"complete": None, "limit_per_source": 1000,
                                  "note": "The server returns no total. SMS merges capped template and application lists; WhatsApp returns a capped template list. Completeness is unknown."}
        return result

    def statistics(self, channel, params):
        action = {"sms": "GetTotalSendCountStat", "whatsapp": "GetWhatsappStatistic"}.get(channel)
        if action is None:
            raise MessagingError("invalid_channel", "The statistics channel must be sms or whatsapp.")
        result = self.query(action, params)
        spec = ACTIONS[action]
        return {**result, "channel": channel, "requested_scope": {
            "start_time": params[spec.time_fields[0]], "end_time": params[spec.time_fields[1]],
            "timezone": params[spec.timezone_field], "filters": public_result(params),
        },
            "metric_policy": "Preserve native metrics and units without zero filling or cross-channel totals. Legacy WhatsApp statistics use server day boundaries and may ignore the requested time zone."}

    def service_status(self, channel=None):
        if channel is not None and channel not in ("sms", "whatsapp"):
            raise MessagingError("invalid_channel", "The service channel must be sms or whatsapp.")
        response = self.client.call("ListAllSmsProduct", {}, read_only=True)
        return self._service_state(response, channel)

    def _service_state(self, response, channel=None):
        products = {"sms": "sms_intl", "whatsapp": "Whatsapp_SMS"}
        if channel is not None and channel not in products:
            raise MessagingError("invalid_channel", "The service channel must be sms or whatsapp.")
        result = response["result"]
        if (not isinstance(result, dict) or type(result.get("isNewAccount")) is not bool
                or type(result.get("status")) is not int or not isinstance(result.get("list"), list)):
            raise MessagingError("service_state_unknown", "Account or product state fields are incomplete; availability cannot be determined.",
                                 request_id=response["request_id"])
        if result["isNewAccount"]:
            state = "activation_required" if result["status"] == 0 else "unknown"
        elif result["status"] == 1:
            state = "available"
        elif result["status"] == 2:
            state = "account_disabled"
        elif result["status"] == 3:
            state = "account_terminated"
        else:
            state = "unknown"
        channel_states = {}
        for name, product in products.items():
            if channel is not None and channel != name:
                continue
            rows = [row for row in result["list"]
                    if isinstance(row, dict) and row.get("product") == product]
            item = rows[0] if len(rows) == 1 else {}
            code = item.get("status")
            product_state = {
                0: "activation_required", 1: "activation_pending", 2: "available",
                3: "arrears", 4: "expired", 5: "unsubscribed",
            }.get(code, "unknown") if type(code) is int else "unknown"
            if product_state == "available" and item.get("userStatus") != 1:
                product_state = "product_disabled"
            channel_states[name] = {"product": product, "status": product_state,
                                    "available": state == "available" and product_state == "available",
                                    "detail": public_result(item)}
        available = state == "available" and all(item["available"] for item in channel_states.values())
        return {"status": state if state != "available" or available else "channel_unavailable",
                "available": available, "account_status": state, "channels": channel_states,
                "account_state": public_result({key: value for key, value in result.items() if key != "list"}),
                "request_id": response["request_id"],
                "resource_readiness": "separate_resource_checks_required"}

    def onboarding(self, channel=None):
        from onboarding import ServiceOnboarding
        return ServiceOnboarding(self).status(channel)

    def _sms_request(self, request):
        validate_action(self.config, "SendSms", request)
        if set(request) - SMS_FIELDS:
            raise MessagingError("unsupported_sms_fields", "The SMS request contains unsupported fields.")
        for name in ("SmsAccount", "TemplateID", "From"):
            if not isinstance(request[name], str) or not request[name]:
                raise MessagingError("invalid_sms_request", "The message group, template, and sender must be nonempty strings.")
        number = request["PhoneNumbers"]
        if not isinstance(number, str) or not re.fullmatch(r"\+[1-9][0-9]{1,14}", number):
            raise MessagingError("invalid_recipient", "Use one E.164 recipient. Country codes and numbers are never filled in or rewritten.")
        if not isinstance(request["TemplateParam"], str):
            raise MessagingError("invalid_template_parameters", "TemplateParam must be the native API JSON string.")
        try:
            variables = json.loads(request["TemplateParam"], object_pairs_hook=unique_fields)
        except ValueError as exc:
            raise MessagingError("invalid_template_parameters", "TemplateParam must contain a valid JSON object.") from exc
        if not isinstance(variables, dict) or any(not isinstance(value, str) for value in variables.values()):
            raise MessagingError("invalid_template_parameters", "Template variables must be string keys and string values.")
        if "Tag" in request and (not isinstance(request["Tag"], str) or len(request["Tag"]) > 512):
            raise MessagingError("invalid_tag", "Tag must be a string of at most 512 characters.")
        return variables

    def sms_template(self, group, template_id):
        """Resolve an exact SMS template for single and batch previews."""
        response = self.client.call("GetChannelTemplateList", {
            "subAccount": group, "templateId": template_id,
            "area": "overseas", "category": "SMS",
        }, read_only=True)
        result = response["result"]
        if not isinstance(result, dict) or not isinstance(result.get("list"), list):
            raise MessagingError("template_unverified", "The template query did not return a valid list.")
        rows = result["list"]
        if any(not isinstance(row, dict) for row in rows):
            raise MessagingError("template_unverified", "The template list contains invalid entries.")
        if len(rows) >= 1000:
            raise MessagingError("template_query_incomplete", "The template query is incomplete; a send preview cannot be prepared.")
        candidates = [row for row in rows if row.get("templateId") == template_id
                      and row.get("category") == "SMS" and type(row.get("status")) is int
                      and row["status"] == 3 and row.get("isOrder") is False]
        if not candidates:
            raise MessagingError("template_not_ready", "No matching SMS template record was found in this message group.")
        snapshots = [{key: row.get(key) for key in ("templateId", "content", "channelType", "name")}
                     for row in candidates]
        if any(item != snapshots[0] for item in snapshots[1:]):
            raise MessagingError("template_ambiguous", "The same template has conflicting content or message types. Verify it first.")
        template = snapshots[0]
        if not isinstance(template["content"], str) or not template["content"]:
            raise MessagingError("template_unverified", "The template has no content; a preview cannot be generated.")
        if template["channelType"] not in {"I18N_OTP", "I18N_MKT"}:
            raise MessagingError("template_channel_mismatch", "The selected template is not an international SMS template.")
        # The console labels template rows approved; sending still validates their current eligibility.
        return candidates[0]

    def _template(self, request, variables):
        row = self.sms_template(request["SmsAccount"], request["TemplateID"])
        template = {"template_id": row["templateId"], "content": row["content"],
                    "channel_type": row["channelType"]}
        names = set(VARIABLE.findall(template["content"]))
        if set(variables) != names:
            raise MessagingError("template_parameter_mismatch", "The supplied variables do not match the current template.")
        if any(set(VARIABLE.findall(value)) & names for value in variables.values()):
            raise MessagingError("nested_template_parameter", "Variable values must not contain this template's placeholders; preview and delivery must remain identical.")
        rendered = VARIABLE.sub(lambda match: variables[match.group(1)], template["content"])
        return template, rendered

    def sms_preview(self, request):
        variables = self._sms_request(request)
        identity, scope = self._scope()
        template, rendered = self._template(request, variables)
        request_hash = sms_fingerprint(request, variables)
        view_hash = digest({"request": request, "template": template,
                            "send_version": self.config["action_versions"]["SendSms"]})
        number = request["PhoneNumbers"]
        summary = {"account_id": identity["account_id"], "message_group": request["SmsAccount"],
                   "template_id": request["TemplateID"], "sender": request["From"],
                   "recipient_count": 1, "recipient": number[:3] + "***" + number[-2:]}
        record = self.store.save(scope, request_hash, view_hash, summary)
        if record["state"] == "accepted":
            return {"status": "already_submitted", "confirmation": record["token"],
                    "result": json.loads(record["result"])}
        path = self.store.preview_path(record["token"])
        document = (
            '<!doctype html><html lang="en"><meta charset="utf-8">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
            '<title>BytePlus international SMS preview</title>'
            '<style>body{font:18px sans-serif;max-width:760px;margin:48px auto;line-height:1.7}'
            'pre{white-space:pre-wrap;background:#f4f6fa;padding:20px}</style>'
            '<h1>Review this international SMS</h1><p>Account: ' + html.escape(str(identity["account_id"]))
            + '</p><p>Message group: ' + html.escape(request["SmsAccount"])
            + '</p><p>Recipient: ' + html.escape(number)
            + '</p><p>Sender: ' + html.escape(request["From"])
            + '</p><p>Template: ' + html.escape(request["TemplateID"])
            + '</p><pre>' + html.escape(rendered) + '</pre>'
            '<p>Confirm or cancel in the conversation. Acceptance and delivery are verified separately.</p></html>')
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(document)
        except OSError as exc:
            self.store.cancel(record["token"])
            raise MessagingError("preview_unavailable", "The private preview file could not be created. No send was prepared.") from exc
        return {"status": "awaiting_confirmation", "confirmation": record["token"],
                "summary": summary, "private_preview_file": str(path)}

    def sms_submit(self, request, confirmation):
        variables = self._sms_request(request)
        _, scope = self._scope()
        request_hash = sms_fingerprint(request, variables)
        record = self.store.get(confirmation, scope, request_hash)
        if record["state"] == "accepted":
            return json.loads(record["result"])
        template, _ = self._template(request, variables)
        previous = self.store.reserve(confirmation, scope, request_hash,
                                      digest({"request": request, "template": template,
                            "send_version": self.config["action_versions"]["SendSms"]}))
        if previous is not None:
            return previous
        try:
            response = self.client.call("SendSms", request)
            value = response["result"]
            ids = value.get("MessageID") if isinstance(value, dict) else None
            if not isinstance(ids, list) or len(ids) != 1 or not isinstance(ids[0], str) or not ids[0]:
                raise MessagingError("submission_outcome_unknown", "The send response has no valid message ID. Check the original request.",
                                     request_id=response["request_id"], outcome_unknown=True)
            result = {"status": "accepted", "message_id": ids[0],
                      "request_id": response["request_id"], "delivery_status": "unknown"}
        except MessagingError as exc:
            self.store.finish(confirmation, "unknown" if exc.outcome_unknown else "rejected", exc.as_dict())
            raise
        except Exception as exc:
            self.store.finish(confirmation, "unknown", {"status": "unknown"})
            raise MessagingError("submission_outcome_unknown", "The submission outcome is unknown. Do not resend automatically.",
                                 outcome_unknown=True) from exc
        self.store.finish(confirmation, "accepted", result)
        return result
