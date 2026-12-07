"""国际模板创建页复用本机回环传输和 MCP App 展示，确认后仅申请一次。"""

from __future__ import annotations

import secrets
import threading
from http import HTTPStatus
from pathlib import Path
from urllib.parse import urlsplit

from api_client import sanitize_output
from local_form import LocalFormHandler, LocalFormLifecycle, serve_local_form
from overseas_template_form import OverseasTemplateDraft
from qualification_display import browser_display_adapter
from qualification_upload import QualificationUploadError


ASSETS = Path(__file__).resolve().parents[1] / "assets"
VENDOR = ASSETS / "qualification_wizard_vendor"
CONTEXT_HEADER = "X-Template-Context"
STATIC_ASSETS = {
    "/template-static/react.production.min.js": VENDOR / "react.production.min.js",
    "/template-static/react-dom.production.min.js": VENDOR / "react-dom.production.min.js",
    "/template-static/arco.min.js": VENDOR / "arco.min.js",
    "/template-static/arco.min.css": VENDOR / "arco.min.css",
    "/template-static/overseas_template_wizard.css": ASSETS / "overseas_template_wizard.css",
    "/template-static/overseas_template_wizard.js": ASSETS / "overseas_template_wizard.js",
}


def run_overseas_template_wizard(client, *, params, display=None, cancel_event=None,
                                on_display_ready=None, disconnect_timeout_seconds=300,
                                detach_grace_seconds=60, idle_timeout_seconds=1800):
    """run_overseas_template_wizard 原文仅留在私密页面，申请未知仍允许原请求只读核实。"""
    draft = OverseasTemplateDraft(client, params)
    display = display or browser_display_adapter()
    cancel_event = cancel_event or threading.Event()
    lifecycle = LocalFormLifecycle(disconnect_timeout_seconds, detach_grace_seconds, idle_timeout_seconds)
    token = secrets.token_urlsafe(24)
    ready = False
    finished = None
    document = (ASSETS / "overseas_template_wizard.html").read_text(encoding="utf-8")

    class Handler(LocalFormHandler):
        context_header = CONTEXT_HEADER
        context_token = token
        static_assets = STATIC_ASSETS
        allows_embedding = display.allows_embedding

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/":
                self._html(document)
            elif self._asset(path):
                return
            elif not self._authorized():
                self.send_error(HTTPStatus.NOT_FOUND)
            elif path == "/api/state":
                lifecycle.touch(active=True)
                self._json(HTTPStatus.OK, {"success": True, "state": draft.metadata})
            else:
                self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self):
            nonlocal ready, finished
            if not self._authorized():
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            path = urlsplit(self.path).path
            known_paths = {"/api/heartbeat", "/api/detach", "/api/preview", "/api/submit", "/api/review", "/api/close"}
            draft.observation.emit("path", phase="page_request", path=path if path in known_paths else "not_found")
            try:
                value = self._document()
                if finished is not None:
                    raise ValueError("页面已经结束")
                lifecycle.touch(active=True)
                if path == "/api/heartbeat":
                    lifecycle.touch(active=value.get("active") is True)
                    if not ready:
                        ready = True
                        if on_display_ready is not None:
                            on_display_ready()
                    self._json(HTTPStatus.OK, {"success": True})
                elif path == "/api/detach":
                    lifecycle.detach()
                    self._json(HTTPStatus.OK, {"success": True})
                elif path == "/api/preview":
                    self._json(HTTPStatus.OK, {"success": True, "preview": draft.preview(value)})
                elif path == "/api/submit":
                    self._json(HTTPStatus.OK, {"success": True, "result": draft.create(value)})
                elif path == "/api/review":
                    if value:
                        raise ValueError("查询只使用本次申请，不接收外部筛选参数")
                    self._json(HTTPStatus.OK, {"success": True, "review": draft.review()})
                elif path == "/api/close":
                    if value:
                        raise ValueError("关闭页面不接收业务参数")
                    finished = draft.close("closed")
                    self._json(HTTPStatus.OK, {"success": True, "result": finished})
                else:
                    self.send_error(HTTPStatus.NOT_FOUND)
            except ValueError as error:
                draft.observation.emit("path", phase="page_rejected", error_code=getattr(error, "code", "argument_error"))
                self._json(HTTPStatus.BAD_REQUEST, {"success": False, "submitted": draft.submitted, "code": getattr(error, "code", "argument_error"),
                           "message": sanitize_output(str(error), secrets=tuple(draft.client.output_secrets))})
            except Exception:
                draft.observation.emit("path", phase="page_failed", error_code="internal_error")
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {
                    "success": False, "message": "页面操作未完成，请关闭后核对原申请，不要重复提交。",
                })

    try:
        with draft.observation.span("page_lifecycle") as outcome:
            reason = serve_local_form(Handler, display, token, lifecycle, completed=lambda: finished is not None,
                                      cancel_event=cancel_event)
            outcome["result_class"] = (finished or draft.result or {}).get("status", "closed")
    except QualificationUploadError:
        reason = "not_displayed"
    finally:
        result = draft.close(locals().get("reason") or "closed")
    return finished or result
