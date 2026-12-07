# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd. and/or its affiliates.
# Licensed under the Apache License, Version 2.0 (the "License").
"""国际/港澳台短信模板查询与申请确认（area=overseas）。"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence

from action_contracts import ACTION_REGISTRY, MAX_CATALOG_PAGE
from api_client import sanitize_output
from template_catalog import (
    TemplateCatalogError,
    custom_catalog_page,
    custom_query_params,
    filter_catalog_rows,
    public_catalog_page,
    public_query_requests,
    validate_overseas_query,
)


OVERSEAS_AREA = "overseas"
OVERSEAS_CHANNEL_TYPES = {
    "I18N_OTP": "国际验证码短信",
    "I18N_MKT": "国际营销短信",
}
INVALID_PLACEHOLDER_RE = re.compile(r"\$\{([^}]*)\}")
MAX_NAME_LENGTH = 50
MAX_DESCRIPTION_LENGTH = 300
RESERVED_VARIABLE = "volc_sms_url_token"
ALLOWED_APPLY_KEYS = frozenset({
    "subAccount",
    "name",
    "channelType",
    "content",
    "area",
    "desc",
    "shortUrlConfig",
})
ALLOWED_SHORT_URL_KEYS = frozenset({"isEnabled", "isNeedClickDetails"})


class OverseasTemplateError(ValueError):
    def __init__(
        self,
        message: str,
        code: str = "overseas_template_invalid",
        *,
        response: Optional[Mapping[str, Any]] = None,
        outcome_unknown: bool = False,
        request_id: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.response = response
        self.outcome_unknown = outcome_unknown
        self.request_id = request_id


def extract_placeholders(content: str) -> List[str]:
    """按出现顺序提取模板变量，并校验变量名仅含英文、数字和下划线。"""
    variables: List[str] = []
    seen = set()
    for match in INVALID_PLACEHOLDER_RE.finditer(content):
        raw_name = match.group(1)
        if not raw_name or not re.fullmatch(r"[A-Za-z0-9_]+", raw_name):
            raise OverseasTemplateError(
                f"模板变量 ${{{raw_name}}} 格式无效，仅支持英文、数字和下划线",
                "argument_error",
            )
        if raw_name == RESERVED_VARIABLE:
            raise OverseasTemplateError("不能使用保留变量 volc_sms_url_token，请修改变量名", "argument_error")
        if raw_name not in seen:
            seen.add(raw_name)
            variables.append(raw_name)
    return variables


def list_overseas_templates(
    client: Any, *, sub_accounts: Sequence[str], signatures: Sequence[str],
    channel_type: Optional[str], template_id: Optional[str], name: Optional[str],
    keywords: Sequence[str], page: int, page_size: int, custom_only: bool = False,
) -> Dict[str, Any]:
    """统一查询国际自建与公共模板目录，自建优先、公共兜底并保持单一返回结构。"""
    request_id = None
    try:
        sub_account = validate_overseas_query(
            sub_accounts=sub_accounts, signatures=signatures, template_id=template_id,
            name=name, page=page, max_page=MAX_CATALOG_PAGE, custom_only=custom_only,
        )
        custom_pages = 0
        if sub_account is not None:
            response = client.call(
                "GetSmsTemplateList",
                custom_query_params(
                    sub_account=sub_account, template_id=template_id,
                    name=name, channel_type=channel_type,
                ),
                use_cli=False,
            )
            if response.get("success") is not True:
                return response
            request_id = response.get("request_id")
            custom_rows = filter_catalog_rows(
                response.get("result"), source="custom", template_id=template_id,
                channel_type=channel_type, keywords=keywords,
            )
            custom_pages, result = custom_catalog_page(
                custom_rows, page=page, page_size=page_size, max_page=MAX_CATALOG_PAGE,
                template_id=template_id, custom_only=custom_only,
            )
            if result is not None:
                return {**response, "result": result}
        for params in public_query_requests(
            template_id=template_id, name=name, page=page - custom_pages, page_size=page_size,
            filtered=bool(channel_type or keywords), max_page=MAX_CATALOG_PAGE - custom_pages,
        ):
            response = client.call("GetPublicTemplateList", params, use_cli=False)
            if response.get("success") is not True:
                return response
            request_id = response.get("request_id")
            rows = filter_catalog_rows(
                response.get("result"), source="public", template_id=template_id,
                channel_type=channel_type, keywords=keywords,
            )
            if rows:
                break
        result = public_catalog_page(
            rows, page=page, page_size=page_size, last_page=custom_pages + params["pageIndex"],
            max_page=MAX_CATALOG_PAGE, template_id=template_id,
        )
        return {**response, "result": result}
    except TemplateCatalogError as exc:
        raise OverseasTemplateError(str(exc), exc.code, request_id=request_id) from exc


def _normalize_apply_params(params: Mapping[str, Any]) -> Dict[str, Any]:
    if not isinstance(params, Mapping):
        raise OverseasTemplateError("params 必须是 JSON 对象", "argument_error")
    unknown = sorted(set(params) - ALLOWED_APPLY_KEYS)
    if unknown:
        raise OverseasTemplateError(
            "国际模板申请包含不支持的参数：" + "、".join(unknown),
            "argument_error",
        )
    area = params.get("area", OVERSEAS_AREA)
    if area != OVERSEAS_AREA:
        raise OverseasTemplateError(
            "国际模板申请的 area 必须为 overseas",
            "argument_error",
        )

    sub_account = params.get("subAccount")
    if not isinstance(sub_account, str) or not sub_account.strip():
        raise OverseasTemplateError("subAccount 必填", "argument_error")

    name = params.get("name")
    if not isinstance(name, str) or not name.strip():
        raise OverseasTemplateError("模板名称 name 必填", "argument_error")
    if len(name) > MAX_NAME_LENGTH:
        raise OverseasTemplateError(f"模板名称最多 {MAX_NAME_LENGTH} 个字符", "argument_error")
    try:
        name_bytes = name.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise OverseasTemplateError("模板名称包含无法编码的字符", "argument_error") from exc
    if len(name_bytes) > 100:
        raise OverseasTemplateError("模板名称不能超过 100 个字节", "argument_error")

    channel_type = params.get("channelType")
    if channel_type not in OVERSEAS_CHANNEL_TYPES:
        raise OverseasTemplateError(
            "国际模板类型 channelType 仅支持 I18N_OTP 或 I18N_MKT",
            "argument_error",
        )

    content = params.get("content")
    if not isinstance(content, str) or not content.strip():
        raise OverseasTemplateError("模板内容 content 必填", "argument_error")
    extract_placeholders(content)

    body: Dict[str, Any] = {
        "subAccount": sub_account.strip(),
        "area": OVERSEAS_AREA,
        "name": name,
        "channelType": channel_type,
        "content": content,
    }
    if "desc" in params and params["desc"] is not None:
        if not isinstance(params["desc"], str):
            raise OverseasTemplateError("模板用途 desc 必须是字符串", "argument_error")
        if len(params["desc"]) > MAX_DESCRIPTION_LENGTH:
            raise OverseasTemplateError("模板用途不能超过300个字符", "argument_error")
        if params["desc"]:
            body["desc"] = params["desc"]

    if "shortUrlConfig" in params and params["shortUrlConfig"] is not None:
        short_url = params["shortUrlConfig"]
        if not isinstance(short_url, Mapping):
            raise OverseasTemplateError("shortUrlConfig 必须是对象", "argument_error")
        unknown_short = sorted(set(short_url) - ALLOWED_SHORT_URL_KEYS)
        if unknown_short:
            raise OverseasTemplateError(
                "shortUrlConfig 包含不支持的字段：" + "、".join(unknown_short),
                "argument_error",
            )
        if short_url.get("isEnabled") == "1" and channel_type != "I18N_MKT":
            raise OverseasTemplateError(
                "仅国际营销短信（I18N_MKT）支持启用短链配置",
                "argument_error",
            )
        body["shortUrlConfig"] = dict(short_url)
    return body


def _digest(scope: str, body: Mapping[str, Any]) -> str:
    payload = {"scope": scope, "action": "ApplySmsTemplate", "body": body}
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def template_group(client, sub_account, *, scope=None, require_available=False):
    """template_group 私密表单须核实启用状态与通道，原会话查询保留已有边界。"""
    response = client.call("GetSubAccountDetail", {"subAccount": sub_account},
                           use_cli=False, expected_credential_scope=scope)
    if response.get("success") is not True:
        raise OverseasTemplateError("消息组查询失败，请确认消息组编号", response=response)
    if not client.credential_scope or scope is not None and client.credential_scope != scope:
        raise OverseasTemplateError("登录身份已变化或无法绑定，请重新打开表单", "confirmation_identity_changed")
    group = response.get("result")
    if not isinstance(group, Mapping) or group.get("subAccountId") != sub_account:
        raise OverseasTemplateError("消息组记录不完整或与当前选择不一致", "message_group_unavailable")
    if require_available:
        channels = group.get("enabledChannelType")
        if type(group.get("status")) is not int or group["status"] != 1 or not isinstance(channels, list):
            raise OverseasTemplateError("消息组已禁用或启用状态不完整，请先核对消息组", "message_group_unavailable")
        enabled = [item["value"] for item in channels if isinstance(item, Mapping)
                   and item.get("value") in OVERSEAS_CHANNEL_TYPES]
        if not enabled:
            raise OverseasTemplateError("消息组未启用国际短信通道", "message_group_unavailable")
    return group


def preview_overseas_template(client: Any, params: Mapping[str, Any], *, scope=None, private=False) -> Dict[str, Any]:
    """校验并预览国际模板；私密表单允许原文展示，且必须核实消息组状态与通道。"""
    body = _normalize_apply_params(params)
    group = template_group(client, body["subAccount"], scope=scope, require_available=private)
    scope = client.credential_scope
    if private and body["channelType"] not in [item.get("value") for item in group["enabledChannelType"]
                                               if isinstance(item, Mapping)]:
        raise OverseasTemplateError("所选消息组未启用该国际模板类型", "message_group_unavailable")
    # 对话中无法完整展示的参数不能签发确认摘要。
    visible = sanitize_output(
        body, secrets=tuple(getattr(client, "output_secrets", ())), preserve_business_values=True, confirmation=True,
    )
    if not private and visible != body:
        raise OverseasTemplateError(
            "模板参数含需要脱敏的信息，无法在对话中完整确认。请修改后重新预览，或在短信控制台申请。",
            "template_preview_unavailable",
        )
    variables = extract_placeholders(body["content"])
    return {
        "area": OVERSEAS_AREA,
        "action": "ApplySmsTemplate",
        "request": body,
        "channelTypeName": OVERSEAS_CHANNEL_TYPES[body["channelType"]],
        "variables": variables,
        "signatureRequired": False,
        "digest": _digest(scope, body),
    }


def submit_overseas_template(
    client: Any,
    params: Mapping[str, Any],
    preview_digest: str,
    *, scope=None, private=False,
) -> Dict[str, Any]:
    """校验确认摘要后提交国际/港澳台模板申请（ApplySmsTemplate）。"""
    preview = preview_overseas_template(client, params, scope=scope, private=private)
    if not hmac.compare_digest(preview_digest, preview["digest"]):
        raise OverseasTemplateError(
            "模板参数或登录身份已变化，请重新预览并确认后再提交",
            "digest_mismatch",
        )
    scope = client.credential_scope
    response = client.call(
        "ApplySmsTemplate",
        preview["request"],
        use_cli=False,
        expected_credential_scope=scope,
    )
    if response.get("success") is not True:
        error = response.get("error") or {}
        uncertain = (
            error.get("outcome_unknown") is True
            or error.get("code") in ACTION_REGISTRY["ApplySmsTemplate"].uncertain_error_codes
        )
        raise OverseasTemplateError(
            error.get("message") or "国际模板申请提交失败",
            code=str(error.get("code") or "overseas_template_submit_failed"),
            response=response,
            outcome_unknown=uncertain,
            request_id=response.get("request_id"),
        )
    result = response.get("result") or {}
    return {
        "area": OVERSEAS_AREA,
        "action": "ApplySmsTemplate",
        "request": preview["request"],
        "result": result,
        "requestId": response.get("request_id"),
        **({"nextQuery": {"argv": [
            "list-templates", "--area", OVERSEAS_AREA, "--sub-account", preview["request"]["subAccount"],
            "--template-id", result["templateId"], "--custom-only",
        ]}} if result.get("templateId") else {}),
    }
