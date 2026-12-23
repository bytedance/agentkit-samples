"""Confirmed template applications, WhatsApp edits and batch operations."""

import json
import logging
import time

from contracts import MessagingError, credential_free_result, public_result, validate_action
from messaging import digest
from private_files import write_preview


MUTATIONS = {
    "ApplyChannelTemplate": "Apply for a message template",
    "EditChannelTemplate": "Edit an existing WhatsApp template",
    "ConsentBatchTask":
        "Start an existing SMS batch task",
    "DeleteBatchTask":
        "Cancel an existing SMS batch task",
}
SMS_TYPES = {"I18N_OTP", "I18N_MKT"}


def require_text(value, label):
    if not isinstance(value, str) or not value:
        raise MessagingError("invalid_params", f"{label} must be a nonempty string.")


def preview_details(params):
    labels = {"subAccount": "Message group", "desc": "Description",
              "name": "Name", "content": "Message body", "channelType": "Message category",
              "templateName": "Template name",
              "templateId": "Template ID", "taskId": "Task ID", "category": "Channel",
              "shortUrlConfig": "Short URL settings", "signature": "Sender", "callbackUrl": "Template callback", "openId": "External reference", "bind": "Integration binding"}
    return {labels.get(key, key): value for key, value in params.items() if key != "area"}


def validate_mutation(action, params):
    if action not in MUTATIONS:
        raise MessagingError("action_not_supported", "Use the dedicated SMS or batch preparation flow for this operation.")
    if action in {"ApplyChannelTemplate", "EditChannelTemplate"}:
        if params["category"] == "WA":
            from whatsapp_form import validate_template_submission
            validate_template_submission(params)
            return
        if params["category"] != "SMS" or params["area"] != "overseas" or params["channelType"] not in SMS_TYPES:
            raise MessagingError("invalid_channel", "SMS templates must target overseas I18N_OTP or I18N_MKT.")
        require_text(params["templateName"], "Template name")
        require_text(params.get("content"), "Template content")
        if len(params["templateName"].encode()) > 100:
            raise MessagingError("invalid_params", "SMS template names have a maximum of 100 UTF-8 bytes.")
        sms = params.get("sms", {})
        if ("languages" in params or "whatsapp" in params or not isinstance(sms, dict)
                or set(sms) - {"openId", "shortUrlConfig", "signature"}):
            raise MessagingError("invalid_template", "SMS templates accept only SMS fields; caller overrides are not supported.")
        config = sms.get("shortUrlConfig")
        if config is not None and (not isinstance(config, dict) or set(config) - {
                "isEnabled", "belong", "isNeedClickDetails", "uaCheckStrategy",
                "expiration", "longUrlType"}):
            raise MessagingError("invalid_params", "The short URL configuration contains unsupported fields.")


def mutation_fingerprint(action, params):
    if action == "EditChannelTemplate":
        # Old edit confirmations cannot bypass the current detail verification contract.
        return digest({"action": action, "params": params, "contract_version": 1})
    # Keep unresolved SMS applications blocked across the move to the console's channel API.
    if action == "ApplyChannelTemplate" and params["category"] == "SMS":
        legacy = {key: value for key, value in params.items()
                  if key not in {"category", "templateName", "sms"}}
        legacy.update(name=params["templateName"], **params.get("sms", {}))
        return digest({"action": "ApplySmsTemplate", "params": legacy})
    return digest({"action": action, "params": params})


class Operations:
    def __init__(self, messaging, *, expected_template=None):
        self.messaging = messaging
        self.client = messaging.client
        self.config = messaging.config
        self.store = messaging.store
        self.expected_template = expected_template

    def _snapshot(self, action, params):
        if action in {"ApplyChannelTemplate", "EditChannelTemplate"}:
            group = self.client.call("GetSubAccountDetail", {"subAccount": params["subAccount"]}, read_only=True)["result"]
            if not isinstance(group, dict) or group.get("subAccountId") != params["subAccount"]:
                raise MessagingError("group_unverified", "The resource response does not identify this message group.")
            if params["category"] == "WA":
                from whatsapp_form import resource_snapshot
                if action == "EditChannelTemplate":
                    from whatsapp_edit import load_template, require_current, validate_edit
                    original, detail = load_template(self.client, params)
                    validate_edit(params, original)
                    require_current(detail, self.expected_template)
                    return {"group": group, "template": detail,
                            **resource_snapshot(self.client, params, check_duplicate=False)}
                return {"group": group, **resource_snapshot(self.client, params)}
            return group
        if action in {
            "ConsentBatchTask",
            "DeleteBatchTask",
        }:
            task = self.client.call("GetBatchTaskDetail", params, read_only=True)["result"]
            if not isinstance(task, dict) or task.get("taskId") != params["taskId"]:
                raise MessagingError("task_unverified", "The task response does not identify the requested task.")
            state = task.get("status")
            allowed = {2} if action == "ConsentBatchTask" else {1, 2, 3, 4, 5}
            if type(state) is not int or state not in allowed:
                raise MessagingError("task_not_actionable", "The task's current state does not allow this operation.")
            if action == "DeleteBatchTask":
                send_time = task.get("sendTimeStamp")
                if type(send_time) is not int or send_time <= time.time() + 60:
                    raise MessagingError("cancellation_too_late", "Tasks must be cancelled more than one minute before their sending time.")
            return {key: value for key, value in task.items() if key != "fileViewUrl"}
        return None

    def _prepare(self, action, params):
        validate_action(self.config, action, params)
        validate_mutation(action, params)
        identity, scope = self.messaging._scope()
        snapshot = self._snapshot(action, params)
        request_hash = mutation_fingerprint(action, params)
        view_hash = digest({"action": action, "params": params, "snapshot": snapshot,
                            "version": self.config["action_versions"][action]})
        return identity, scope, request_hash, view_hash

    def preview(self, action, params):
        identity, scope, request_hash, view_hash = self._prepare(action, params)
        summary = {"action": action, "account_id": identity["account_id"]}
        for key in ("subAccount", "taskId", "category", "id", "templateId"):
            if key in params:
                summary[key] = params[key]
        record = self.store.save(scope, request_hash, view_hash, summary)
        if record["state"] == "accepted":
            return {
                "status": "already_submitted",
                "confirmation": record["token"],
                "result": json.loads(record["result"]),
            }
        details = {"Account": identity["account_id"], **preview_details(credential_free_result(params))}
        path = write_preview(self.store, record, MUTATIONS[action], details)
        return {"status": "awaiting_confirmation", "confirmation": record["token"],
                "summary": summary, "private_preview_file": path}

    def submit(self, action, params, confirmation):
        validate_action(self.config, action, params)
        validate_mutation(action, params)
        _, scope = self.messaging._scope()
        request_hash = mutation_fingerprint(action, params)
        record = self.store.get(confirmation, scope, request_hash)
        if record["state"] == "accepted":
            return json.loads(record["result"])
        _, _, _, view_hash = self._prepare(action, params)
        prior = self.store.reserve(confirmation, scope, request_hash, view_hash)
        if prior is not None:
            return prior
        try:
            response = self.client.call(action, params)
            value = response["result"]
            if action == "EditChannelTemplate" and (
                    not isinstance(response.get("request_id"), str) or not response["request_id"].strip()):
                logging.getLogger("byteplus_messaging").info(
                    "mutation_response action=%s outcome=unknown reason=missing_request_id", action)
                raise MessagingError("submission_outcome_unknown", "The edit response is missing its Request ID.",
                                     outcome_unknown=True)
            identifier = "applyId" if action == "ApplyChannelTemplate" else None
            if identifier and (not isinstance(value, dict) or not value.get(identifier)):
                raise MessagingError("submission_outcome_unknown", "The response is missing the created resource identifier.",
                                     request_id=response["request_id"], outcome_unknown=True)
            result = {"status": "accepted", "action": action, "result": public_result(value),
                      "request_id": response["request_id"], "verification": self._readback(action, params)}
        except MessagingError as exc:
            self.store.finish(confirmation, "unknown" if exc.outcome_unknown else "rejected", exc.as_dict())
            raise
        except Exception as exc:
            self.store.finish(confirmation, "unknown", {"status": "unknown"})
            raise MessagingError("submission_outcome_unknown", "The outcome is unknown. Check the original resource before retrying.",
                                 outcome_unknown=True) from exc
        self.store.finish(confirmation, "accepted", result)
        return result

    def _readback(self, action, params):
        if action == "EditChannelTemplate":
            from whatsapp_edit import detail_query
            name, query = "GetChannelTemplateDetail", detail_query(params)
        elif action == "ApplyChannelTemplate":
            name, query = "GetChannelTemplateList", {"subAccount": params["subAccount"], "area": "overseas", "category": params["category"], "name": params["templateName"]}
        else:
            name, query = "GetBatchTaskDetail", params
        try:
            return {"status": "queried", **self.messaging.query(name, query)}
        except Exception:
            return {"status": "unavailable", "action": name,
                    "message": "The write was accepted, but its resulting state still needs a readback."}
