"""Private recipient preparation and the existing two-step SMS batch service."""

import csv
from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import re
import time

from contracts import MessagingError
from messaging import VARIABLE, digest
from private_files import write_preview, write_private
from recipient_file import MAX_FILE_BYTES, MAX_ROWS, recipient_csv


E164 = re.compile(r"\+[1-9][0-9]{6,14}")
BATCH_FIELDS = {"subAccount", "name", "sid", "templateId", "scheduled", "sendTime"}


def schedule_value(scheduled, value):
    if type(scheduled) is not bool:
        raise MessagingError("invalid_schedule", "Choose immediate or scheduled sending explicitly.")
    if not scheduled:
        if value != 0 or type(value) is not int:
            raise MessagingError("invalid_schedule", "Immediate sending requires sendTime=0.")
        return 0
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError as exc:
            raise MessagingError("invalid_schedule", "Use an ISO 8601 date with an explicit UTC offset.") from exc
        if parsed.tzinfo is None:
            raise MessagingError("invalid_schedule", "The scheduled time needs an explicit UTC offset.")
        value = int(parsed.timestamp())
    if type(value) is not int:
        raise MessagingError("invalid_schedule", "Use Unix seconds or an ISO 8601 date with an explicit UTC offset.")
    return value


def schedule_time(scheduled, value):
    value = schedule_value(scheduled, value)
    if scheduled and not time.time() < value <= time.time() + 30 * 86400:
        raise MessagingError("invalid_schedule", "Schedule a time in the future, within 30 days.")
    return value


def native_request(request):
    if not isinstance(request, dict) or set(request) != BATCH_FIELDS:
        raise MessagingError("invalid_batch_request", "Provide the message group, task name, sender, template, schedule, and time.")
    for key in ("subAccount", "name", "sid", "templateId"):
        if not isinstance(request[key], str) or not request[key]:
            raise MessagingError("invalid_batch_request", "Batch resource identifiers and names must be nonempty strings.")
    return {**request, "sendTime": schedule_value(request["scheduled"], request["sendTime"])}


def request_identity(request, file_sha256):
    native = native_request(request)
    native.pop("name")
    return digest({"action": "batch-send", "request": native, "file_sha256": file_sha256})


def read_recipients(path):
    path = Path(path)
    if path.suffix.lower() not in {".csv", ".xlsx"}:
        raise MessagingError("unsupported_file_type", "Use a CSV or XLSX with the current template's columns.")
    try:
        with path.open("rb") as stream:
            data = stream.read(MAX_FILE_BYTES + 1)
    except OSError as exc:
        raise MessagingError("file_unavailable", "The recipient file could not be read.") from exc
    return recipient_csv(data, path.suffix.lower()[1:])


def check_recipients(data, demo):
    if not isinstance(data, bytes) or not data or len(data) > MAX_FILE_BYTES:
        raise MessagingError("invalid_file", "The recipient CSV must be nonempty and no larger than 50 MB.")
    try:
        example_rows = list(csv.reader(io.StringIO(demo.decode("utf-8-sig"), newline="")))
        if not example_rows or example_rows[0][0] != "phone":
            raise ValueError("invalid template header")
        columns = example_rows[0]
        if any(not name for name in columns) or columns.count("phone") != 1:
            raise ValueError("invalid template columns")
        stream = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
        if next(stream) != columns:
            raise MessagingError("invalid_csv_header", "CSV columns must exactly match the current server template example.")
        count, unique, examples = 0, set(), []
        for row in stream:
            if len(row) != len(columns) or not E164.fullmatch(row[0]):
                raise MessagingError("invalid_recipient", "Every CSV row needs one E.164 number and all template columns.")
            if any(not value for value in row[1:]):
                raise MessagingError("invalid_csv_variables", "Every recipient needs a value for each template variable.")
            values = {}
            for name, value in zip(columns[1:], row[1:]):
                if any("${" + variable + "}" in value for variable in columns[1:]):
                    raise MessagingError("nested_template_parameter", "Variable values must not contain template placeholders.")
                if name in values and values[name] != value:
                    raise MessagingError("conflicting_variable", "Repeated variable columns must contain identical values.")
                values[name] = value
            unique.add(row[0])
            count += 1
            if count > MAX_ROWS:
                raise MessagingError("too_many_recipients", "A batch may contain at most one million rows.")
            if len(examples) < 5:
                examples.append({"recipient": row[0], "variables": values})
        if count == 0:
            raise MessagingError("empty_recipients", "The CSV has no recipient rows.")
    except MessagingError:
        raise
    except (ValueError, UnicodeError, csv.Error, StopIteration, IndexError) as exc:
        raise MessagingError("invalid_csv", "The CSV or server template example is invalid UTF-8 CSV.") from exc
    return {"file_sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data), "columns": columns,
            "recipient_rows": count, "unique_recipients": len(unique), "duplicate_rows": count - len(unique)}, examples


class Batch:
    def __init__(self, messaging):
        self.messaging = messaging
        self.client = messaging.client
        self.config = messaging.config
        self.store = messaging.store

    def template(self, group, template_id):
        template = self.messaging.sms_template(group, template_id)
        if template["channelType"] != "I18N_MKT":
            raise MessagingError("template_not_ready", "Batch sending requires an international marketing SMS template.")
        return template

    def template_file(self, group, template_id, output):
        self.messaging._scope()
        self.template(group, template_id)
        data = self.client.template_csv({"subAccount": group, "templateId": template_id})
        return {"private_file": write_private(output, data), "message_group": group, "template_id": template_id}

    def _prepare(self, request, data):
        native = native_request(request)
        schedule_time(native["scheduled"], native["sendTime"])
        identity, scope = self.messaging._scope()
        template = self.template(request["subAccount"], request["templateId"])
        demo = self.client.template_csv({"subAccount": request["subAccount"], "templateId": request["templateId"]})
        report, examples = check_recipients(data, demo)
        for example in examples:
            if any("${" + name + "}" in value for name in VARIABLE.findall(template["content"])
                   for value in example["variables"].values()):
                raise MessagingError("nested_template_parameter", "Variable values must not contain template placeholders.")
        request_hash = request_identity(request, report["file_sha256"])
        native.update(templateName=template.get("name", ""), channelType=template["channelType"])
        if not native["templateName"]:
            raise MessagingError("template_unverified", "The template name is missing from the current resource.")
        view_hash = digest({
            "request": request,
            "native": native,
            "file_sha256": report["file_sha256"],
            "template": template,
            "demo_sha256": hashlib.sha256(demo).hexdigest(),
            "versions": {
                name: self.config["action_versions"][name]
                for name in (
                    "TemplateUploadDemo",
                    "UploadFile",
                    "SetBatchTask",
                    "ConsentBatchTask",
                )
            },
        })
        return identity, scope, native, template, report, examples, request_hash, view_hash

    def preview(self, request, data):
        identity, scope, native, template, report, examples, request_hash, view_hash = self._prepare(request, data)
        summary = {"account_id": identity["account_id"], "message_group": native["subAccount"],
                   "template_id": native["templateId"], "sender": native["sid"], "scheduled": native["scheduled"],
                   "send_time": native["sendTime"], **report}
        record = self.store.save(scope, request_hash, view_hash, summary)
        if record["state"] == "accepted":
            return {
                "status": "already_submitted",
                "confirmation": record["token"],
                "result": json.loads(record["result"]),
            }
        details = {"Account": identity["account_id"], "Message group": native["subAccount"], "Sender": native["sid"],
                   "Task": native["name"], "Template content": template["content"], "Recipient file": report,
                   "Send time (UTC)": datetime.fromtimestamp(native["sendTime"], timezone.utc).isoformat()
                       if native["scheduled"] else "Immediately after confirmation", "First five rows": examples}
        path = write_preview(self.store, record, "Review SMS batch sending", details)
        return {
            "status": "awaiting_confirmation",
            "confirmation": record["token"],
            "summary": summary,
            "private_preview_file": path,
        }

    def submit(self, request, data, confirmation):
        _, scope = self.messaging._scope()
        request_hash = request_identity(request, hashlib.sha256(data).hexdigest())
        record = self.store.get(confirmation, scope, request_hash)
        if record["state"] == "accepted":
            return json.loads(record["result"])
        _, _, native, _, report, _, _, view_hash = self._prepare(request, data)
        prior = self.store.reserve(confirmation, scope, request_hash, view_hash)
        if prior is not None:
            return prior
        progress = {}
        phase = "upload"
        try:
            uploaded = self.client.upload_csv(data)["result"]
            if not isinstance(uploaded, dict) or not isinstance(uploaded.get("file"), str) or not uploaded["file"]:
                raise MessagingError("invalid_upload", "The upload response has no file identifier.")
            phase = "create"
            created = self.client.call("SetBatchTask", {**native, "fileUrl": uploaded["file"]})
            value = created["result"]
            if not isinstance(value, dict) or not isinstance(value.get("taskId"), str) or not value["taskId"]:
                raise MessagingError("submission_outcome_unknown", "The task response has no valid task ID.", outcome_unknown=True)
            progress = {"task_id": value["taskId"], "message_group": native["subAccount"],
                        "create_request_id": created["request_id"], "total_count": value.get("totalCount"),
                        "duplicate_count": value.get("dupCount")}
            self.store.note(confirmation, {"status": "created_not_started", **progress})
            if any(type(value.get(field)) is not int or value[field] < 0 for field in ("totalCount", "dupCount")):
                raise MessagingError("submission_outcome_unknown", "The created task has incomplete recipient counts.", outcome_unknown=True)
            if value["totalCount"] != report["unique_recipients"] or value["dupCount"] != report["duplicate_rows"]:
                raise MessagingError("recipient_counts_changed", "Server recipient counts differ from the preview. Review the existing task before starting it.")
            phase = "launch"
            started = self.client.call("ConsentBatchTask", {"subAccount": native["subAccount"], "taskId": value["taskId"]})
            result = {"status": "accepted", **progress, "launch_request_id": started["request_id"],
                      "execution_status": "unverified", "delivery_status": "unknown"}
        except Exception as exc:
            error = exc if isinstance(exc, MessagingError) else MessagingError(
                "submission_outcome_unknown", "The batch outcome is unknown. Check the original task.", outcome_unknown=True)
            if progress and not error.outcome_unknown:
                result = {"status": "created_not_started", **progress, "error": error.as_dict()["error"]}
                self.store.finish(confirmation, "accepted", result)
                return result
            unknown = phase != "upload" and error.outcome_unknown
            self.store.finish(confirmation, "unknown" if unknown else "rejected", {**progress, **error.as_dict()})
            raise error
        self.store.finish(confirmation, "accepted", result)
        return result
