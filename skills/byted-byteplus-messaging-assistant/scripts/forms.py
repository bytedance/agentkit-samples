"""支持中英文页面的私密表单，复用本地传输和生命周期。"""

import copy
import json
from pathlib import Path
import secrets
import threading
from urllib.parse import urlsplit
import webbrowser

from batch import Batch, MAX_FILE_BYTES, schedule_value
from batch_form import BatchForm
from contracts import MessagingError
from form_resources import FormResources
from local_form import LocalFormHandler, LocalFormLifecycle, serve_local_form
from messaging import digest
from operations import Operations
from sms_form import apply_sms_form, short_url_values, sms_preview_fields
from sms_count import sms_count
from recipient_file import XLSX_MIME, recipient_csv


ASSETS = Path(__file__).resolve().parents[1] / "assets"
FORMS = {
    "sms-template-create": ("创建短信模板", "ApplyChannelTemplate"),
    "whatsapp-template-create": ("创建 WhatsApp 模板", "ApplyChannelTemplate"),
    "whatsapp-template-edit": ("编辑 WhatsApp 模板", "EditChannelTemplate"),
    "whatsapp-template-view": ("View WhatsApp template", None),
    "batch-send": ("Send an SMS batch", None),
    "sms-send": ("Send a test SMS", "SendSms"),
}
LABELS = {
    "id": "Template record ID",
    "subAccount": "Message group", "desc": "Description",
    "name": "Task name", "sid": "Sender ID", "templateId": "Template", "channelType": "Message category",
    "content": "Message body", "scheduled": "Send time", "sendTime": "Scheduled date and time",
    "templateName": "Template name",
    "languages": "Template languages", "whatsapp": "WhatsApp settings",
    "testPhone": "Mobile number", "variables": "Template variables",
}
FIELDS = {
    "sms-template-create": ("subAccount", "templateName", "channelType", "shortUrlConfig", "desc", "content"),
    "whatsapp-template-create": ("subAccount", "templateName", "channelType", "languages", "whatsapp"),
    "whatsapp-template-edit": ("subAccount", "templateName", "channelType", "languages", "whatsapp", "id", "templateId"),
    "whatsapp-template-view": ("subAccount", "templateName", "channelType", "languages", "whatsapp", "id", "templateId"),
    "batch-send": ("subAccount", "name", "sid", "templateId", "scheduled", "sendTime"),
    "sms-send": ("subAccount", "sid", "templateId", "testPhone", "variables"),
}

def form_fields(kind, prefill):
    values = copy.deepcopy(prefill)
    if kind not in FORMS:
        raise MessagingError("unsupported_form", "This private form is not supported.")
    if kind in {"whatsapp-template-edit", "whatsapp-template-view"}:
        from whatsapp_form import validate_template
        if kind == "whatsapp-template-edit":
            validate_template(values)
        return [{"name": name, "label": LABELS[name], "value": values[name]} for name in FIELDS[kind]]
    if kind == "whatsapp-template-create":
        defaults = {"subAccount": "", "templateName": "", "channelType": "I18N_WA_AUTH",
                    "languages": ["en"], "whatsapp": {
                        "wabaId": "", "templateType": 2 if values.get("channelType") in {
                            "I18N_WA_MKT", "I18N_WA_UTILITY"} else 1, "templateContent": {}}}
        if "whatsapp" in values and not isinstance(values["whatsapp"], dict):
            raise MessagingError("invalid_form", "WhatsApp prefill must be an object.")
        # Structural defaults allow a partial draft without inventing message content or resource IDs.
        values["whatsapp"] = {**defaults["whatsapp"], **values.get("whatsapp", {})}
        return [{"name": name, "label": LABELS[name], "value": values.get(name, defaults[name])}
                for name in FIELDS[kind]]
    result = []
    for name in FIELDS[kind]:
        if kind == "sms-template-create" and name == "shortUrlConfig":
            result.append({"name": name, "label": "短链配置", "type": "sms-short-url",
                           "value": short_url_values(prefill)})
            continue
        default = {"scheduled": False, "sendTime": 0}.get(name, "") if kind == "batch-send" else ""
        value = values.get(name, {} if name == "variables" else default)
        if name == "sendTime" and value not in ("", 0):
            value = schedule_value(True, value)
        options = None
        if name == "channelType":
            options = (
                ("I18N_MKT", "国际营销短信"), ("I18N_OTP", "国际验证码短信"))
        resource = {"subAccount": "groups", "templateId": "templates"}.get(name)
        labels = {"subAccount": "消息组", "templateName": "模板名称", "channelType": "模板类型",
                  "desc": "模板用途", "content": "模板内容"} if kind == "sms-template-create" else LABELS
        result.append({"name": name, "label": labels[name], "value": value, "resource": resource,
                       "searchable": resource in {"groups", "templates"},
                       "options": options,
                       "type": "textarea" if name in {"content", "desc"} else
                               "select" if options or resource else
                               "radio" if name == "scheduled" else
                               "datetime-local" if name == "sendTime" else "text"})
    return result


def form_request(kind, values, prefill):
    if kind not in FORMS:
        raise MessagingError("unsupported_form", "This private form is not supported.")
    if kind == "whatsapp-template-view":
        raise MessagingError("unsupported_form_action", "The template viewer is read-only.")
    if not isinstance(values, dict) or set(values) - set(FIELDS[kind]):
        raise MessagingError("invalid_form", "The form contains unsupported fields.")
    result = copy.deepcopy(prefill)
    for name in FIELDS[kind]:
        if name not in values:
            continue
        value = values[name]
        if name == "sendTime" and isinstance(value, str) and value.isdecimal():
            value = int(value)
        result[name] = value
    if kind == "sms-template-create":
        result = apply_sms_form(result, values)
    if kind == "sms-send":
        if set(result) - set(FIELDS[kind]) or not isinstance(result.get("variables", {}), dict):
            raise MessagingError("invalid_form", "Use the selected template and fill its variable fields.")
        return {"SmsAccount": result.get("subAccount", ""), "TemplateID": result.get("templateId", ""),
                "From": result.get("sid", ""), "PhoneNumbers": result.get("testPhone", ""),
                "TemplateParam": json.dumps(result.get("variables", {}), ensure_ascii=False)}
    if kind in {"whatsapp-template-create", "whatsapp-template-edit"}:
        from whatsapp_form import validate_template_submission
        result.update(area="overseas", category="WA")
        validate_template_submission(result)
        if kind == "whatsapp-template-edit":
            from whatsapp_edit import validate_edit
            validate_edit(result, prefill)
    if kind == "batch-send" and result.get("scheduled") is False and result.get("sendTime") == "":
        result["sendTime"] = 0
    return result


class PrivateForm:
    def __init__(self, messaging, kind, prefill, *, batch=None, locale="en"):
        if kind not in FORMS:
            raise MessagingError("unsupported_form", "This private form is not supported.")
        self.messaging = messaging
        self.kind = kind
        self.locale = "en" if locale == "en" else "zh-CN"
        self.prefill = copy.deepcopy(prefill)
        self.batch = batch or Batch(messaging)
        self.detail = None
        if kind in {"whatsapp-template-edit", "whatsapp-template-view"}:
            if not isinstance(prefill, dict) or set(prefill) != {"subAccount", "id"}:
                raise MessagingError("invalid_form", "Select a template using only its subAccount and id.")
            from whatsapp_edit import load_template
            from whatsapp_view import load_view
            messaging._scope()
            loader = load_view if kind == "whatsapp-template-view" else load_template
            self.prefill, self.detail = loader(messaging.client, prefill)
            self.operations = (None if kind == "whatsapp-template-view"
                               else Operations(messaging, expected_template=self.detail))
        else:
            self.operations = Operations(messaging)
        self.resources = FormResources(messaging, kind)
        self.batch_form = BatchForm(messaging, self.batch)
        self.file = None
        self.prepared = None
        self.result = None

    @property
    def metadata(self):
        return {"title": FORMS[self.kind][0], "kind": self.kind, "fields": form_fields(self.kind, self.prefill),
                **({"read_only": True} if self.kind == "whatsapp-template-view" else {}),
                "language": self.locale,
                "recipients": self.kind == "batch-send", "max_file_bytes": MAX_FILE_BYTES}

    def invalidate(self):
        if self.prepared is not None:
            self.messaging.store.cancel(self.prepared["confirmation"])
            self.prepared = None


    def upload(self, data, file_type="csv"):
        if self.result is not None:
            raise MessagingError("form_finished", "This form has finished. Use its recorded result to continue.")
        if self.kind != "batch-send":
            raise MessagingError("unsupported_form_action", "Recipient files belong to the batch form.")
        self.invalidate()
        self.file = None
        self.file = recipient_csv(data, file_type)
        return {"bytes": len(data)}

    def upload_media(self, data, suffix):
        """素材上传与模板申请分开；上传成功只返回素材引用，不代表已申请模板。"""
        if self.kind not in {"whatsapp-template-create", "whatsapp-template-edit"} or self.result is not None:
            raise MessagingError("unsupported_form_action", "This form operation is not supported.")
        self.invalidate()
        self.messaging._scope()
        response = self.messaging.client.upload_media(data, suffix)
        value = response.get("result")
        handle = value.get("file") if isinstance(value, dict) else None
        if not isinstance(handle, str) or not handle or len(handle) > 8192:
            raise MessagingError("invalid_media_response", "The upload response has no valid media handle.",
                                 request_id=response.get("request_id"), outcome_unknown=True)
        return {"file": handle}

    def preview(self, values):
        if self.result is not None:
            return {"result": self.result}
        self.invalidate()
        request = form_request(self.kind, values, self.prefill)
        if self.kind == "batch-send":
            data = self.file
            if data is None:
                raise MessagingError("recipients_required", "Upload the recipient CSV or XLSX before reviewing.")
            preview = self.batch.preview(request, data)
        elif self.kind == "sms-send":
            preview = self.messaging.sms_preview(request)
        else:
            preview = self.operations.preview(FORMS[self.kind][1], request)
        if preview["status"] == "already_submitted":
            self.result = preview["result"]
            return {"result": self.result}
        self.prepared = {"confirmation": preview["confirmation"], "request": request, "digest": digest(values)}
        if self.kind == "batch-send":
            self.prepared["file"] = data
        return {"confirmation": preview["confirmation"], "document": Path(preview["private_preview_file"]).read_text(),
                "summary": preview["summary"],
                **({"preview_fields": sms_preview_fields(request)} if self.kind == "sms-template-create" else {})}

    def submit(self, values, confirmation, confirmed):
        if self.result is not None:
            return self.result
        if confirmed is not True or not self.prepared or confirmation != self.prepared["confirmation"]:
            raise MessagingError("confirmation_required", "Review the private preview and confirm this operation.")
        if digest(values) != self.prepared["digest"]:
            self.invalidate()
            raise MessagingError("preview_changed", "The form changed after review. Create another preview.")
        try:
            if self.kind == "batch-send":
                self.result = self.batch.submit(self.prepared["request"], self.prepared["file"], confirmation)
            elif self.kind == "sms-send":
                self.result = self.messaging.sms_submit(self.prepared["request"], confirmation)
            else:
                self.result = self.operations.submit(FORMS[self.kind][1], self.prepared["request"], confirmation)
        except MessagingError as exc:
            if exc.outcome_unknown:
                self.result = {"status": "unknown", "confirmation": confirmation, "error": exc.as_dict()["error"]}
            else:
                _, scope = self.messaging._scope()
                if self.messaging.store.status(confirmation, scope)["status"] == "rejected":
                    self.prepared = None
            raise
        return self.result

    def close(self, reason):
        if self.kind != "whatsapp-template-view":
            self.batch_form.invalidate()
        if self.result is None:
            self.invalidate()
            self.result = {"status": "closed" if self.kind == "whatsapp-template-view" else "cancelled",
                           "reason": reason}
        self.file = None
        return self.result


class FormDisplay:
    def __init__(self, mode):
        self.mode = mode
        self.allows_embedding = mode == "host"

    def present(self, url):
        print("PRIVATE_FORM_READY " + json.dumps({"url": url, "language": getattr(self, "language", "en")}), flush=True)
        if self.mode == "browser" and not webbrowser.open(url):
            raise MessagingError("form_display_unavailable", "The browser could not open the private form.")


def run_form(draft, *, display):
    if draft.kind != "whatsapp-template-view":
        draft.messaging.store.check()
    display.language = draft.locale
    token = secrets.token_urlsafe(24)
    lifecycle = LocalFormLifecycle(300, 60, 1800)
    cancel_event = threading.Event()

    class Handler(LocalFormHandler):
        context_header = "X-Messaging-Context"
        context_token = token
        allows_embedding = display.allows_embedding
        allows_remote_media = draft.kind in {"whatsapp-template-create", "whatsapp-template-edit",
                                            "whatsapp-template-view"}
        static_assets = {"/form.js": ASSETS / "form.js", "/form.css": ASSETS / "form.css",
                         "/i18n.js": ASSETS / "i18n.js",
                         "/sms-template.js": ASSETS / "sms_template.js",
                         "/sms-template.css": ASSETS / "sms_template.css",
                         "/whatsapp-template.js": ASSETS / "whatsapp_template.js",
                         "/whatsapp-view.js": ASSETS / "whatsapp_view.js",
                         "/whatsapp-template.css": ASSETS / "whatsapp_template.css",
                         "/batch-task.js": ASSETS / "batch_task.js",
                         "/batch-task.css": ASSETS / "batch_task.css",
                         **{"/sms-static/" + name: ASSETS / "vendor" / name for name in (
                             "react.production.min.js", "react-dom.production.min.js",
                             "arco.min.js", "arco.min.css")}}

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/":
                pages = {"sms-template-create": "sms_template.html",
                         "whatsapp-template-create": "whatsapp_template.html",
                         "whatsapp-template-edit": "whatsapp_template.html",
                         "whatsapp-template-view": "whatsapp_view.html",
                         "batch-send": "batch_task.html", "sms-send": "batch_task.html"}
                self._html((ASSETS / pages[draft.kind]).read_text())
            elif self._asset(path):
                return
            elif not self._authorized():
                self.send_error(404)
            elif path == "/api/state":
                try:
                    self._json(200, {"success": True, "state": draft.metadata})
                except MessagingError as exc:
                    self._json(400, exc.as_dict())
            else:
                self.send_error(404)

        def do_POST(self):
            if not self._authorized():
                self.send_error(404)
                return
            path = urlsplit(self.path).path
            try:
                if path == "/api/heartbeat":
                    value = self._document()
                    lifecycle.touch(active=value.get("active") is True)
                    result = {"active": True}
                else:
                    lifecycle.touch(active=True)
                    result = self._operation(path)
                self._json(200, {"success": True, "result": result})
            except MessagingError as exc:
                if draft.result is not None:
                    self._json(200, {"success": True, "result": draft.result})
                else:
                    self._json(400, exc.as_dict())
            except (ValueError, KeyError, TypeError):
                self._json(400, {"success": False, "error": {"message": "The local form request is invalid."}})
            except Exception:
                self._json(500, {"success": False, "error": {"message": "The form operation failed. Check its original outcome before retrying."}})

        def _operation(self, path):
            if draft.kind == "whatsapp-template-view" and path not in {
                    "/api/whatsapp-media-preview", "/api/cancel"}:
                raise MessagingError("unsupported_form_action", "The template viewer is read-only.")
            if path == "/api/resources":
                if draft.result is not None:
                    raise MessagingError("form_finished", "This form has finished.")
                return draft.resources.query(self._document())
            elif path == "/api/whatsapp-name-check":
                if draft.kind != "whatsapp-template-create" or draft.result is not None:
                    raise MessagingError("unsupported_form_action", "This form operation is not supported.")
                from whatsapp_form import check_name
                return check_name(draft.messaging.client, self._document())
            elif path == "/api/whatsapp-media":
                from whatsapp_media import MAX_MEDIA_BYTES, MEDIA_TYPES
                suffix = self.headers.get("X-Messaging-Media-Type", "")
                if self.headers.get_content_type() != MEDIA_TYPES.get(suffix):
                    raise MessagingError("invalid_media", "Choose a supported media file type.")
                return draft.upload_media(self._body(MAX_MEDIA_BYTES), suffix)
            elif path == "/api/whatsapp-media-preview":
                if draft.kind not in {"whatsapp-template-create", "whatsapp-template-edit",
                                      "whatsapp-template-view"} or draft.result is not None:
                    raise MessagingError("unsupported_form_action", "This form operation is not supported.")
                from whatsapp_media import media_preview
                return media_preview(draft.messaging.client, self._document())
            elif path == "/api/sms-count":
                if draft.result is not None:
                    raise MessagingError("unsupported_form_action", "This form operation is not supported.")
                return sms_count(draft.messaging, self._document())
            elif path in {"/api/batch-template",
                          "/api/test-preview", "/api/test-submit", "/api/test-log"}:
                if draft.kind != "batch-send" or draft.result is not None:
                    raise MessagingError("unsupported_form_action", "This form operation is not supported.")
                value = self._document()
                if path == "/api/batch-template":
                    return draft.batch_form.download(value)
                if path == "/api/test-preview":
                    return draft.batch_form.preview(value["values"])
                if path == "/api/test-submit":
                    return draft.batch_form.submit(value["values"], value.get("confirmation"), value.get("confirmed"))
                return draft.batch_form.log(value)
            elif path == "/api/file":
                content_type = self.headers.get_content_type()
                if content_type not in {"text/csv", XLSX_MIME}:
                    raise MessagingError("invalid_file", "Upload CSV or XLSX content.")
                return draft.upload(self._body(MAX_FILE_BYTES), "xlsx" if content_type == XLSX_MIME else "csv")
            elif path == "/api/preview":
                return draft.preview(self._document()["values"])
            elif path == "/api/submit":
                value = self._document()
                return draft.submit(value["values"], value.get("confirmation"), value.get("confirmed"))
            elif path == "/api/cancel":
                self._document()
                return draft.close("customer_cancelled")
            else:
                raise MessagingError("unsupported_form_action", "This form operation is not supported.")

    try:
        reason = serve_local_form(Handler, display, token, lifecycle,
                                  completed=lambda: draft.result is not None, cancel_event=cancel_event)
        return draft.result if draft.result is not None else draft.close(reason or "closed")
    finally:
        draft.close("closed")
