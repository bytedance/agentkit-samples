# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd. and/or its affiliates.
# Licensed under the Apache License, Version 2.0 (the "License").
"""国际/港澳台短信测试发送预览与确认。"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from template_catalog import TemplateCatalogError, catalog_rows, custom_template_for_send
from overseas_template import (
    OVERSEAS_AREA,
    OVERSEAS_CHANNEL_TYPES,
    OverseasTemplateError,
    extract_placeholders,
    list_overseas_templates,
)


E164_OVERSEAS_RE = re.compile(r"^(?:\+|00)[1-9]\d{5,14}$")
FROM_SENDER_RE = re.compile(r"^[A-Za-z0-9_\-\s]{1,15}$")
MAX_SINGLE_SEND_MOBILES = 200
APPROVED_TEMPLATE_STATUSES = {3, 5}  # 3 审核通过，5 免审


class OverseasSendError(ValueError):
    def __init__(
        self,
        message: str,
        code: str = "overseas_send_invalid",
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


def normalize_overseas_mobile(raw: str) -> str:
    """校验并规范化 E.164 国际/港澳台手机号（拒绝 +86 中国大陆号码）。"""
    if not isinstance(raw, str):
        raise OverseasSendError("手机号必须是字符串", "argument_error")
    value = raw.strip()
    if not E164_OVERSEAS_RE.match(value):
        raise OverseasSendError(
            "国际/港澳台手机号必须使用带国际区号的 E.164 格式（例如 +85291234567 或 +14155550100）",
            "invalid_overseas_mobile",
        )
    normalized = "+" + value[2:] if value.startswith("00") else value
    if normalized.startswith("+86"):
        raise OverseasSendError(
            "检测到 +86 中国大陆号码，请使用国内短信发送流程",
            "domestic_mobile_in_overseas_send",
        )
    return normalized


def mask_overseas_mobile(mobile: str) -> str:
    """对国际手机号脱敏，仅保留前 4 位与后 4 位。"""
    if len(mobile) <= 8:
        return mobile[:2] + "****" + mobile[-2:]
    return mobile[:4] + "****" + mobile[-4:]


def _dedupe_mobiles(mobiles: Sequence[str], dedupe_policy: str) -> List[str]:
    if not mobiles:
        raise OverseasSendError("至少需要提供一个收件人手机号", "argument_error")
    if dedupe_policy not in ("reject", "keep-first"):
        raise OverseasSendError("dedupe_policy 仅支持 reject 或 keep-first", "argument_error")
    result: List[str] = []
    seen = set()
    for raw in mobiles:
        normalized = normalize_overseas_mobile(raw)
        if normalized in seen:
            if dedupe_policy == "reject":
                raise OverseasSendError(
                    "收件人列表中存在重复手机号；如需自动去重请显式传 --dedupe-policy keep-first",
                    "duplicate_mobile",
                )
            continue
        seen.add(normalized)
        result.append(normalized)
    if len(result) > MAX_SINGLE_SEND_MOBILES:
        raise OverseasSendError(
            f"单次最多发送 {MAX_SINGLE_SEND_MOBILES} 个海外手机号",
            "too_many_mobiles",
        )
    return result


def _find_overseas_template(
    client: Any,
    sub_account: str,
    template_id: str,
) -> Dict[str, Any]:
    resp = client.call(
        "GetSmsTemplateList", {"subAccount": sub_account, "area": OVERSEAS_AREA, "templateId": template_id},
        use_cli=False,
    )
    if resp.get("success") is not True:
        raise OverseasSendError("查询国际模板失败", response=resp)
    request_id = resp.get("request_id")
    try:
        record = custom_template_for_send(catalog_rows(resp.get("result")), template_id)
        if record is None:
            public = list_overseas_templates(
                client, sub_accounts=(), signatures=(), template_id=template_id,
                name=None, channel_type=None, keywords=(), page=1, page_size=100,
            )
            if public.get("success") is not True:
                raise OverseasSendError("查询国际公共模板失败", response=public)
            request_id = public.get("request_id")
            record = next(iter(public["result"]["list"]), None)
    except OverseasTemplateError as exc:
        raise OverseasSendError(str(exc), exc.code, request_id=exc.request_id, response=exc.response) from exc
    except TemplateCatalogError as exc:
        raise OverseasSendError(str(exc), exc.code, request_id=request_id) from exc
    if record is None:
        raise OverseasSendError(
            f"本次可见目录范围内未核实模板 {template_id}，无法生成试发预览",
            "template_catalog_incomplete", request_id=request_id,
        )
    channel_type = str(record.get("channelType") or record.get("ChannelType") or "")
    if channel_type not in OVERSEAS_CHANNEL_TYPES:
        raise OverseasSendError(
            f"模板 {template_id} 的类型为 {channel_type}，不是国际/港澳台模板",
            "template_area_mismatch",
        )
    status = record.get("status")
    if status is None:
        status = record.get("reviewStatus")
    if isinstance(status, int) and status not in APPROVED_TEMPLATE_STATUSES:
        raise OverseasSendError(
            f"国际模板 {template_id} 当前状态为 {status}，尚未审核通过",
            "template_not_approved",
        )
    return record


def _render_content(template_content: str, variables: Mapping[str, Any]) -> str:
    expected = extract_placeholders(template_content)
    provided = set(variables.keys())
    expected_set = set(expected)
    missing = sorted(expected_set - provided)
    extra = sorted(provided - expected_set)
    if missing or extra:
        parts = []
        if missing:
            parts.append("缺少变量：" + "、".join(missing))
        if extra:
            parts.append("多余变量：" + "、".join(extra))
        raise OverseasSendError("模板变量不匹配（" + "；".join(parts) + "）", "template_params_mismatch")
    rendered = template_content
    for name in expected:
        value = variables[name]
        if not isinstance(value, (str, int, float)) or isinstance(value, bool):
            raise OverseasSendError(f"变量 {name} 必须是字符串或数字", "argument_error")
        rendered = rendered.replace("${" + name + "}", str(value))
    return rendered


def _parse_template_params(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise OverseasSendError("template-params 必须是合法 JSON 对象", "argument_error") from exc
        if not isinstance(parsed, dict):
            raise OverseasSendError("template-params 必须是 JSON 对象", "argument_error")
        return parsed
    raise OverseasSendError("template-params 必须是 JSON 对象", "argument_error")


def _build_send_plan(
    client: Any,
    *,
    sub_account: str,
    template_id: str,
    mobiles: Sequence[str],
    template_params: Any,
    from_sender: Optional[str] = None,
    signature: Optional[str] = None,
    dedupe_policy: str = "reject",
) -> Tuple[Dict[str, Any], Dict[str, Any], List[str], Dict[str, Any]]:
    if not isinstance(sub_account, str) or not sub_account.strip():
        raise OverseasSendError("subAccount 必填", "argument_error")
    if not isinstance(template_id, str) or not template_id.strip():
        raise OverseasSendError("templateId 必填", "argument_error")
    recipients = _dedupe_mobiles(mobiles, dedupe_policy)
    variables = _parse_template_params(template_params)
    if from_sender is not None and from_sender != "":
        if not isinstance(from_sender, str) or not FROM_SENDER_RE.match(from_sender.strip()):
            raise OverseasSendError("From（Sender ID）格式无效", "argument_error")
        from_sender = from_sender.strip()
    else:
        from_sender = ""
    signature_clean = signature.strip() if isinstance(signature, str) else ""

    template_record = _find_overseas_template(client, sub_account.strip(), template_id.strip())
    template_content = template_record.get("content") or template_record.get("Content")
    if not isinstance(template_content, str) or not template_content:
        raise OverseasSendError("国际模板缺少正文，无法生成预览", "invalid_response")
    rendered = _render_content(template_content, variables)
    scope = getattr(client, "credential_scope", None)
    if not scope:
        raise OverseasSendError("无法绑定当前登录身份", "confirmation_identity_unavailable")

    compact_params = json.dumps(variables, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    rendered_sha256 = hashlib.sha256(rendered.encode("utf-8")).hexdigest()
    canonical = {
        "scope": scope,
        "action": "SendSms",
        "area": OVERSEAS_AREA,
        "subAccount": sub_account.strip(),
        "templateId": template_id.strip(),
        "mobiles": recipients,
        "templateParam": compact_params,
        "renderedContentSha256": rendered_sha256,
        "from": from_sender,
        "sign": signature_clean,
    }
    encoded = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()

    preview = {
        "area": OVERSEAS_AREA,
        "action": "SendSms",
        "subAccount": sub_account.strip(),
        "templateId": template_id.strip(),
        "channelType": template_record.get("channelType") or template_record.get("ChannelType") or "",
        "recipientCount": len(recipients),
        "maskedRecipients": [mask_overseas_mobile(mobile) for mobile in recipients],
        "from": from_sender or None,
        "sign": signature_clean or None,
        "renderedPreview": rendered,
        "digest": digest,
    }
    return canonical, preview, recipients, variables


def preview_overseas_send(
    client: Any,
    *,
    sub_account: str,
    template_id: str,
    mobiles: Sequence[str],
    template_params: Any,
    from_sender: Optional[str] = None,
    signature: Optional[str] = None,
    dedupe_policy: str = "reject",
) -> Dict[str, Any]:
    """预览国际/港澳台单发（不实际发送，输出脱敏收件人与确认摘要）。"""
    _, preview, _, _ = _build_send_plan(
        client,
        sub_account=sub_account,
        template_id=template_id,
        mobiles=mobiles,
        template_params=template_params,
        from_sender=from_sender,
        signature=signature,
        dedupe_policy=dedupe_policy,
    )
    return preview


def submit_overseas_send(
    client: Any,
    *,
    sub_account: str,
    template_id: str,
    mobiles: Sequence[str],
    template_params: Any,
    preview_digest: str,
    authorization_digest: str,
    from_sender: Optional[str] = None,
    signature: Optional[str] = None,
    dedupe_policy: str = "reject",
) -> Dict[str, Any]:
    """校验客户确认摘要后提交国际/港澳台单发请求（SendSms）。"""
    if not hmac.compare_digest(preview_digest, authorization_digest):
        raise OverseasSendError("授权未绑定当前发送预览", "authorization_mismatch")
    canonical, preview, recipients, _ = _build_send_plan(
        client,
        sub_account=sub_account,
        template_id=template_id,
        mobiles=mobiles,
        template_params=template_params,
        from_sender=from_sender,
        signature=signature,
        dedupe_policy=dedupe_policy,
    )
    if not hmac.compare_digest(preview_digest, preview["digest"]):
        raise OverseasSendError("发送参数、模板状态或登录身份已变化，请重新预览", "digest_mismatch")

    payload: Dict[str, Any] = {
        "SmsAccount": canonical["subAccount"],
        "TemplateID": canonical["templateId"],
        "PhoneNumbers": ",".join(recipients),
        "TemplateParam": canonical["templateParam"],
    }
    if canonical["from"]:
        payload["From"] = canonical["from"]
    if canonical["sign"]:
        payload["Sign"] = canonical["sign"]

    response = client.call(
        "SendSms",
        payload,
        use_cli=False,
        expected_credential_scope=canonical["scope"],
    )
    if response.get("success") is not True:
        error = response.get("error") or {}
        raise OverseasSendError(
            error.get("message") or "国际短信发送失败",
            code=str(error.get("code") or "overseas_send_failed"),
            response=response,
            outcome_unknown=bool(error.get("outcome_unknown")),
            request_id=response.get("request_id"),
        )
    return {
        "area": OVERSEAS_AREA,
        "action": "SendSms",
        "subAccount": canonical["subAccount"],
        "templateId": canonical["templateId"],
        "recipientCount": len(recipients),
        "maskedRecipients": preview["maskedRecipients"],
        "result": response.get("result") or {},
        "requestId": response.get("request_id"),
        "reconciliationAction": "ListSmsSendLogForAgent",
    }
