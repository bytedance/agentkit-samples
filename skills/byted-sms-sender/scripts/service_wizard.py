# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd.
# Licensed under the Apache License, Version 2.0 (the "License").
"""国内及国际短信商品总览和单商品协议确认的本机页面。"""

from __future__ import annotations

import secrets
import threading
import time
from http import HTTPStatus
from pathlib import Path
from typing import Callable, Mapping, Optional
from urllib.parse import urlsplit

from api_client import SmsApiClient, sanitize_output
from local_form import LocalFormHandler, LocalFormLifecycle, serve_local_form
from qualification_display import browser_display_adapter
from qualification_upload import QualificationUploadError
import service_onboarding
import service_products
from service_observation import ServiceClient, ServiceObservation


OVERVIEW = "all"
FORM_PRODUCTS = (*service_onboarding.SUPPORTED_PRODUCTS, OVERVIEW)

ASSETS = Path(__file__).resolve().parents[1] / "assets"
VENDOR = ASSETS / "qualification_wizard_vendor"
CONTEXT_HEADER = "X-Service-Onboarding-Context"
STATIC_ASSETS = {
    "/service-static/react.production.min.js": VENDOR / "react.production.min.js",
    "/service-static/react-dom.production.min.js": VENDOR / "react-dom.production.min.js",
    "/service-static/arco.min.js": VENDOR / "arco.min.js",
    "/service-static/arco.min.css": VENDOR / "arco.min.css",
    "/service-static/arco-icon.min.js": VENDOR / "arco-icon.min.js",
    "/service-static/service_wizard.css": ASSETS / "service_wizard.css",
    "/service-static/service_wizard.js": ASSETS / "service_wizard.js",
}
DISCONNECT_TIMEOUT_SECONDS = 5 * 60
DETACH_GRACE_SECONDS = 60
IDLE_TIMEOUT_SECONDS = 30 * 60


def _page_presentation(
    status: str,
    product: str = service_onboarding.PRODUCT,
) -> dict:
    label = service_onboarding.product_label(product)
    if status == "protocol_confirmation_required":
        return {
            "title": "重新签署短信服务协议",
            "subtitle": f"短信服务协议已更新，请阅读并重新签署后继续使用{label}服务。",
            "sectionTitle": "更新协议",
            "hint": "请逐项阅读以下更新后的协议。",
            "consentText": "我已阅读并同意以上更新协议。",
            "submitLabel": "同意并重新签署",
            "cancelTitle": "已取消重新签署",
            "cancelDescription": "本次未重新签署更新后的短信服务协议。",
            "successTitle": "短信服务协议已重新签署",
            "successDescription": f"更新后的协议已生效，可继续使用{label}服务。",
            "failureTitle": "短信服务协议重新签署未完成",
        }
    return {
        "title": f"开通{label}服务",
        "subtitle": "阅读并同意相关协议后开通服务。",
        "sectionTitle": "服务协议",
        "hint": "请逐项阅读当前版本的协议。",
        "consentText": f"我已阅读并同意以上全部协议，并确认开通{label}服务。",
        "submitLabel": "同意协议并开通",
        "cancelTitle": "已取消开通",
        "cancelDescription": f"本次未提交{label}服务开通请求。",
        "successTitle": f"{label}服务已开通",
        "successDescription": "服务与相关协议已经生效。",
        "failureTitle": f"{label}服务开通未完成",
    }


def _public_failure(
    error: service_onboarding.ServiceOnboardingError,
    client: SmsApiClient,
    presentation: Mapping,
) -> dict:
    response = error.response if isinstance(error.response, Mapping) else {}
    response_error = response.get("error") if isinstance(response.get("error"), Mapping) else {}
    message = response_error.get("message") or str(error)
    request_id = error.request_id or response.get("request_id")
    outcome_unknown = bool(
        error.outcome_unknown or response_error.get("outcome_unknown")
    )
    return {
        "status": "service_onboarding_failed",
        "code": response_error.get("code") or error.code,
        "message": sanitize_output(message, secrets=tuple(client.output_secrets)),
        "requestId": request_id,
        "outcomeUnknown": outcome_unknown,
        "display": {
            "status": "warning" if outcome_unknown else "error",
            "title": (
                "操作结果待核实"
                if outcome_unknown
                else presentation["failureTitle"]
            ),
            "description": sanitize_output(
                message,
                secrets=tuple(client.output_secrets),
            ),
        },
    }


def _public_success(result: Mapping, presentation: Mapping) -> dict:
    available = result.get("available") is True
    status = result.get("status")
    pending = status in ("activation_pending", "protocol_confirmation_pending")
    blocked = status in (
        "product_not_allowed", "product_forced_closed", "account_disabled", "arrears_closed", "expired_closed",
    )
    # 只有明确的处理中状态可以展示受理；未知协议、未知服务状态不能投影为成功。
    unknown = not available and not pending and not blocked
    if available:
        display = {"status": "success", "title": presentation["successTitle"],
                   "description": presentation["successDescription"]}
    elif pending:
        display = {"status": "info", "title": "请求已提交", "description": "系统正在处理，请稍后查询服务状态。"}
    elif blocked:
        display = {"status": "error", "title": "服务暂不可用", "description": STATUS_LABELS[status]}
    else:
        display = {"status": "warning", "title": "操作结果待核实", "description": "请先查询服务状态，不要重复提交。"}
    return {
        "status": "service_onboarding_completed" if available else str(status or "submission_outcome_unknown"),
        "available": available,
        "verified": result.get("verified") is True,
        "requestId": result.get("requestId"),
        "outcomeUnknown": unknown,
        "display": display,
    }


PRODUCT_DESCRIPTIONS = {
    service_onboarding.PRODUCT: "支持向中国大陆号码发送验证码短信、通知短信、推广/营销短信。",
    service_onboarding.INTL_PRODUCT: "支持向国际及中国港澳台地区发送短信验证码、短信通知、短信推广消息。",
}
STATUS_LABELS = {
    "activation_required": "未开通",
    "reopening_required": "已退订，可重新开通",
    "activation_pending": "开通处理中",
    "protocol_confirmation_required": "协议待更新",
    "available": "已开通",
    "not_submitted": "尚未提交开通",
    "product_not_allowed": "当前账号不允许使用",
    "product_forced_closed": "服务已被关停，请联系支持",
    "account_disabled": "当前账号不可用",
    "arrears_closed": "欠费关停，请前往控制台处理",
    "expired_closed": "过期关停，请前往控制台处理",
    "protocol_state_unknown": "协议状态待核实，请前往控制台处理",
    "submission_outcome_unknown": "原请求结果待核实，请勿重复提交",
    "service_state_unknown": "服务状态待核实",
}


def _overview_state(client, selection=None, *, scope=None):
    views = service_products.snapshots(client, list(service_onboarding.SUPPORTED_PRODUCTS), scope=scope)
    products = []
    for view in views:
        product = view["product"]["product"]
        client.observation.emit("path", phase="product_status", product=product, status=view["status"])
        products.append({
            "product": product, "name": service_onboarding.product_label(product),
            "description": PRODUCT_DESCRIPTIONS[product], "status": view["status"],
            "statusLabel": STATUS_LABELS[view["status"]], "canSubmit": view["can_submit"],
        })
    selected = [view["product"]["product"] for view in (selection or {}).get("products", [])]
    names = "、".join(service_onboarding.product_label(product) for product in selected)
    return {
        "view": "overview", "products": products, "selectedProducts": selected,
        "canSubmit": bool(selected),
        "presentation": {
            "title": "短信服务开通", "subtitle": "请选择要开通的产品，阅读并同意相关协议后直接开通。",
            "sectionTitle": "服务协议", "hint": "协议随所选商品更新，请逐项阅读当前版本的协议。",
            "consentText": f"我已阅读并同意以上全部协议，并确认办理{names or '所选短信商品'}。",
            "submitLabel": "同意协议并开通",
        },
        "protocols": [{"title": item["title"], "url": item["url"]}
                      for item in (selection or {}).get("protocols", [])],
    }


def _public_products(result):
    rows = []
    for item in result["products"]:
        status = item["status"]
        rows.append({**item, "name": service_onboarding.product_label(item["product"]),
                     "statusLabel": STATUS_LABELS.get(status, "开通未完成" if status == "service_onboarding_failed"
                                                      else "请求已提交，等待核实")})
    available = result["available"]
    unknown = result["outcomeUnknown"]
    failed = any(item["status"] in ("service_onboarding_failed", "product_not_allowed", "product_forced_closed",
                                   "account_disabled", "arrears_closed", "expired_closed", "not_submitted") for item in rows)
    status = ("service_onboarding_completed" if available else "submission_outcome_unknown" if unknown else
              "service_onboarding_failed" if failed else "activation_pending")
    return {**result, "products": rows, "status": status, "verified": available,
            "display": {
                "status": "success" if available else "warning" if unknown or failed else "info",
                "title": "所选短信服务已开通" if available else "操作结果待核实" if unknown else
                         "部分或全部商品开通未完成" if failed else "请求已提交",
                "description": "各商品结果见下方明细；未完成或待核实的商品请查询原请求，不要重复提交。" if not available
                               else "所选商品的服务与相关协议已经生效。",
            }}


def _confirmation_state(preview, product):
    presentation = _page_presentation(str(preview["status"]), product)
    return {
        "view": "confirmation",
        "canReturn": False,
        "presentation": {
            key: presentation[key]
            for key in ("title", "subtitle", "sectionTitle", "hint", "consentText", "submitLabel")
        },
        "product": {
            "name": service_onboarding.product_label(product),
            "description": PRODUCT_DESCRIPTIONS[product],
        },
        "protocols": [{"title": item["title"], "url": item["url"]} for item in preview["protocols"]],
    }


def run_service_wizard(
    client: SmsApiClient,
    *,
    product: str = service_onboarding.PRODUCT,
    display=None,
    cancel_event: Optional[threading.Event] = None,
    on_display_ready: Optional[Callable[[], None]] = None,
    disconnect_timeout_seconds: float = DISCONNECT_TIMEOUT_SECONDS,
    detach_grace_seconds: float = DETACH_GRACE_SECONDS,
    idle_timeout_seconds: float = IDLE_TIMEOUT_SECONDS,
) -> dict:
    """打开短信服务确认页，并在客户确认后执行现有开通契约。"""
    if product not in FORM_PRODUCTS:
        raise service_onboarding.ServiceOnboardingError("不支持的商品页面", "unsupported_product")
    observation = ServiceObservation(client)
    client = ServiceClient(client, observation)
    overview = product == OVERVIEW
    normalized_product = None if overview else service_onboarding.normalize_product(product)
    display = display or browser_display_adapter()
    cancel_event = cancel_event or threading.Event()
    lifecycle = LocalFormLifecycle(
        disconnect_timeout_seconds, detach_grace_seconds, idle_timeout_seconds,
    )
    with observation.span("page_prepare", view="overview" if overview else "confirmation"):
        preview = None if overview else service_onboarding.preview(client, product=normalized_product)
        if preview is not None and not preview.get("can_submit"):
            raise service_onboarding.ServiceOnboardingError(
                "当前账号不能提交短信服务开通", preview["status"],
                outcome_unknown=preview["status"] == "submission_outcome_unknown",
            )
        state = _overview_state(client) if overview else _confirmation_state(preview, normalized_product)
    scope = client.credential_scope
    revision = None
    token = secrets.token_urlsafe(24)
    ready = False
    result = None
    submitted = False
    document = (ASSETS / "service_wizard.html").read_text(encoding="utf-8")
    presentation = _page_presentation(
        preview["status"] if preview is not None else "activation_required",
        normalized_product or service_onboarding.PRODUCT,
    )
    if overview:
        presentation = {**presentation, "cancelDescription": "本次未提交短信服务开通请求。"}

    class Handler(LocalFormHandler):
        context_header = CONTEXT_HEADER
        context_token = token
        static_assets = STATIC_ASSETS
        allows_embedding = display.allows_embedding

        def do_GET(self) -> None:
            path = urlsplit(self.path).path
            if path == "/":
                self._html(document)
            elif self._asset(path):
                return
            elif not self._authorized():
                self.send_error(HTTPStatus.NOT_FOUND)
            elif path == "/api/state":
                lifecycle.touch(active=True)
                self._json(HTTPStatus.OK, {"success": True, "state": state})
            else:
                self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            nonlocal ready, result, submitted, preview, state, normalized_product, presentation, revision, scope
            if not self._authorized():
                self.send_error(HTTPStatus.NOT_FOUND)
                return
            try:
                path = urlsplit(self.path).path
                value = self._document()
                observation.emit("path", phase="page_request", path=(
                    path if path in ("/api/heartbeat", "/api/detach", "/api/select",
                                     "/api/submit", "/api/abandon") else "not_found"
                ))
                if submitted or result is not None:
                    raise ValueError("请求已结束，请勿重复操作")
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
                elif path == "/api/select":
                    if not overview or set(value) != {"products"}:
                        raise ValueError("请选择国内短信或国际及港澳台短信")
                    # 先废弃旧确认；选择变化仍留在总览页，不跳转到单商品页面。
                    preview = None
                    revision = None
                    with observation.span("product_select"):
                        candidate = service_products.preview(client, value["products"], scope=scope)
                        state = _overview_state(client, candidate, scope=scope)
                        revision = secrets.token_urlsafe(16) if candidate is not None else None
                        preview = candidate
                        state["revision"] = revision
                    lifecycle.touch(active=True)
                    self._json(HTTPStatus.OK, {"success": True, "state": state})
                elif path == "/api/submit":
                    expected = {"confirmed": True, "revision": revision} if overview else {"confirmed": True}
                    if value != expected or preview is None or (overview and revision is None):
                        raise ValueError("请先阅读并同意全部协议")
                    submitted = True
                    try:
                        with observation.span("product_submit", product=normalized_product) as outcome:
                            if overview:
                                selected = [item["product"]["product"] for item in preview["products"]]
                                submitted_result = sanitize_output(_public_products(service_products.submit(
                                    client, selected, preview["digest"], scope=scope,
                                )), secrets=tuple(client.output_secrets))
                            else:
                                submitted_result = service_onboarding.submit(
                                    client, preview["digest"], preview["digest"], product=normalized_product, scope=scope,
                                )
                            outcome["result_class"] = submitted_result["status"]
                    except service_onboarding.ServiceOnboardingError as error:
                        result = {**_public_failure(error, client, presentation), "product": normalized_product}
                        self._json(
                            HTTPStatus.CONFLICT,
                            {
                                "success": False,
                                "message": result["message"],
                                "result": result,
                            },
                        )
                    else:
                        result = (submitted_result if overview else
                                  {**_public_success(submitted_result, presentation), "product": normalized_product})
                        self._json(
                            HTTPStatus.OK,
                            {"success": True, "result": result},
                        )
                elif path == "/api/abandon":
                    result = {
                        "status": "service_onboarding_abandoned",
                        "available": False,
                        "outcomeUnknown": False,
                        "display": {
                            "status": "info",
                            "title": presentation["cancelTitle"],
                            "description": presentation["cancelDescription"],
                        },
                    }
                    self._json(
                        HTTPStatus.OK,
                        {"success": True, "result": result},
                    )
                else:
                    self.send_error(HTTPStatus.NOT_FOUND)
            except ValueError as error:
                observation.emit("path", phase="request_rejected", error_code=getattr(error, "code", "invalid_request"))
                if submitted and result is None:
                    # 写入开始后的未分类异常不能作为可重试的页面校验错误。
                    result = _public_failure(service_onboarding.ServiceOnboardingError(
                        "请先查询服务状态，不要重复提交。", "submission_outcome_unknown", outcome_unknown=True,
                    ), client, presentation)
                    self._json(HTTPStatus.CONFLICT, {"success": False, "message": result["message"], "result": result})
                else:
                    self._json(HTTPStatus.BAD_REQUEST, {
                        "success": False, "message": sanitize_output(str(error), secrets=tuple(client.output_secrets)),
                    })
            except Exception:
                observation.emit("path", phase="request_failed", error_code="internal_error", result_class="unknown" if submitted else "failed")
                result = {
                    "status": "service_onboarding_failed",
                    "code": "internal_error",
                    "available": False,
                    "outcomeUnknown": submitted,
                    "display": {
                        "status": "warning" if submitted else "error",
                        "title": (
                            "操作结果待核实"
                            if submitted
                            else presentation["failureTitle"]
                        ),
                        "description": (
                            "请先查询服务状态，不要重复提交。"
                            if submitted
                            else "本次请求未能完成，请关闭页面后重试。"
                        ),
                    },
                }
                self._json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {
                        "success": False,
                        "message": result["display"]["description"],
                        "result": result,
                    },
                )

    def completed() -> bool:
        return result is not None

    try:
        with observation.span("page_lifecycle") as outcome:
            reason = serve_local_form(
                Handler, display, token, lifecycle, completed=completed, cancel_event=cancel_event,
            )
            outcome.update({"result_class": (result or {}).get("status", "closed"),
                            "error_code": (result or {}).get("code")})
    except QualificationUploadError:
        # 浏览器未启动时本机服务已关闭，未收到页面确认，也没有执行开通或协议签署。
        reason = "not_displayed"
    if result is not None:
        return result
    return {
        "status": "service_onboarding_closed",
        "reason": reason or "closed",
        "available": False,
        "outcomeUnknown": submitted,
    }
