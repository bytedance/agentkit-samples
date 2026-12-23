"""群发表单的文件下载及独立测试发送生命周期。"""

import base64
import json
from pathlib import Path
from contracts import MessagingError
from messaging import digest


class BatchForm:
    def __init__(self, messaging, batch):
        self.messaging = messaging
        self.batch = batch
        self.prepared = None
        self.messages = {}
        self.unknown = None

    def download(self, values):
        if not isinstance(values, dict) or set(values) != {"subAccount", "templateId"}:
            raise MessagingError("invalid_form", "Choose a message group and template.")
        self.messaging._scope()
        self.batch.template(values["subAccount"], values["templateId"])
        data = self.messaging.client.template_csv(values)
        return {"filename": "recipients.csv", "base64": base64.b64encode(data).decode("ascii")}

    def invalidate(self):
        if self.prepared:
            try:
                self.messaging.store.cancel(self.prepared["confirmation"])
            except MessagingError as exc:
                if exc.code != "confirmation_not_active":
                    raise
            self.prepared = None

    def preview(self, values):
        if self.unknown:
            raise MessagingError("submission_outcome_unknown", "Check the previous test send before sending again.",
                                 outcome_unknown=True)
        if not isinstance(values, dict) or set(values) != {
                "subAccount", "templateId", "sid", "testPhone", "variables"}:
            raise MessagingError("invalid_form", "Provide the template, sender, test number and variables.")
        if not isinstance(values["variables"], dict) or any(
                not isinstance(value, str) or not value for value in values["variables"].values()):
            raise MessagingError("invalid_template_parameters", "Fill in every test variable.")
        self.invalidate()
        request = {"SmsAccount": values["subAccount"], "TemplateID": values["templateId"],
                   "From": values["sid"], "PhoneNumbers": values["testPhone"],
                   "TemplateParam": json.dumps(values["variables"], ensure_ascii=False)}
        self.messaging._sms_request(request)
        self.batch.template(values["subAccount"], values["templateId"])
        self.messaging.client.call("CheckForeignPhoneNum", {"phoneNum": values["testPhone"]}, read_only=True)
        preview = self.messaging.sms_preview(request)
        if preview["status"] == "already_submitted":
            result = preview["result"]
            self.messages[result["message_id"]] = result
            return {"result": result}
        self.prepared = {"request": request, "digest": digest(values), "confirmation": preview["confirmation"]}
        return {"confirmation": preview["confirmation"], "summary": preview["summary"],
                "document": Path(preview["private_preview_file"]).read_text()}

    def submit(self, values, confirmation, confirmed):
        if self.unknown:
            return self.unknown
        if confirmed is not True or not self.prepared or self.prepared["confirmation"] != confirmation:
            raise MessagingError("confirmation_required", "Review and confirm the test SMS.")
        if digest(values) != self.prepared["digest"]:
            self.invalidate()
            raise MessagingError("preview_changed", "The test SMS changed after review.")
        try:
            result = self.messaging.sms_submit(self.prepared["request"], confirmation)
        except MessagingError as exc:
            if exc.outcome_unknown:
                self.unknown = {"status": "unknown", "confirmation": confirmation, "error": exc.as_dict()["error"]}
                self.prepared = None
                return self.unknown
            self.invalidate()
            raise
        self.messages[result["message_id"]] = result
        return result

    def log(self, values):
        if not isinstance(values, dict) or set(values) != {"MessageID"} or \
                values["MessageID"] not in self.messages:
            raise MessagingError("invalid_message", "Choose a test message sent from this form.")
        return self.messaging.client.call("GetSmsSendLogDetail", values, read_only=True)["result"]
