"""国际短信模板私密草稿拥有字段校验、当前预览、一次提交和原申请审核回查。"""

from __future__ import annotations

import copy
import secrets
from typing import Mapping

from api_client import sanitize_output
from overseas_template import (
    OverseasTemplateError, OVERSEAS_CHANNEL_TYPES, _normalize_apply_params,
    preview_overseas_template, submit_overseas_template, template_group,
)
from service_observation import ServiceClient, ServiceObservation


FORM_FIELDS = frozenset({"subAccount", "name", "channelType", "desc", "content"})
EDIT_FIELDS = FORM_FIELDS - {"subAccount"}


def validate_template_prefill(params):
    """validate_template_prefill 仅接受业务预填，不接收摘要、签名、短链或提交结果。"""
    if not isinstance(params, dict) or set(params) - FORM_FIELDS:
        raise OverseasTemplateError("模板表单仅支持消息组、名称、类型、用途和正文", "argument_error")
    if any(not isinstance(value, str) for value in params.values()):
        raise OverseasTemplateError("模板预填字段必须是字符串", "argument_error")
    group = params.get("subAccount")
    if not isinstance(group, str) or not group or group != group.strip():
        raise OverseasTemplateError("请先提供已核实的消息组编号", "argument_error")
    if params.get("channelType") is not None and params["channelType"] not in OVERSEAS_CHANNEL_TYPES:
        raise OverseasTemplateError("国际模板类型仅支持 I18N_OTP 或 I18N_MKT", "argument_error")
    return copy.deepcopy(params)


def public_template_result(result):
    """public_template_result 只交接结构化终态；下游文案可能引用正文，不能返回模型。"""
    fields = (
        "status", "submitted", "outcomeUnknown", "templateId", "requestId", "subAccount", "code",
        "completed", "operation_id", "source_metadata_available", "displayStatus", "displayMode", "reason",
    )
    public = {key: copy.deepcopy(result[key]) for key in fields if key in result}
    fallback = result.get("preferredFallback")
    if isinstance(fallback, Mapping):
        public["preferredFallback"] = {key: fallback[key] for key in (
            "displayMode", "requires", "cancelCurrentFlow",
        ) if key in fallback}
    if result.get("browserFallbackTool") == "open_overseas_template_in_browser":
        public["browserFallbackTool"] = result["browserFallbackTool"]
        arguments = result.get("browserFallbackArguments")
        if isinstance(arguments, Mapping) and isinstance(arguments.get("flowId"), str):
            public["browserFallbackArguments"] = {"flowId": arguments["flowId"]}
    if isinstance(result.get("review"), Mapping):
        review = result["review"]
        public["review"] = {
            "exact": review.get("exact") is True, "requestId": review.get("requestId"),
            "records": [{key: row.get(key) for key in ("templateId", "status", "isOrder")}
                        for row in review.get("records", []) if isinstance(row, Mapping)],
        }
    return public


class TemplateClient(ServiceClient):
    """TemplateClient 只在实际模板申请调用时标记写入，校验失败不能伪装已提交。"""

    def __init__(self, client, observation):
        super().__init__(client, observation)
        self.write_started = False
        self.write_response = None

    def call(self, action, params, **options):
        if action == "ApplySmsTemplate":
            self.write_started = True
        result = super().call(action, params, **options)
        if action == "ApplySmsTemplate":
            self.write_response = result
        return result


class OverseasTemplateDraft:
    """OverseasTemplateDraft 固定原账号和消息组；私密原文仅交给本机页面。"""

    def __init__(self, client, params):
        prefill = validate_template_prefill(params)
        self.observation = ServiceObservation(client, prefix="SMS_TEMPLATE")
        self.client = TemplateClient(client, self.observation)
        with self.observation.span("form_prepare"):
            group = template_group(self.client, prefill["subAccount"], require_available=True)
        self.scope = self.client.credential_scope
        self.sub_account = prefill.pop("subAccount")
        self.group = {
            "subAccountId": self.sub_account,
            "subAccountName": group.get("subAccountName") or "当前消息组",
        }
        self.channels = [item["value"] for item in group["enabledChannelType"]
                         if isinstance(item, Mapping) and item.get("value") in OVERSEAS_CHANNEL_TYPES]
        self.prefill = prefill
        self.current = None
        self.revision = None
        self.submitted = False
        self.result = None
        self.closed = False

    @property
    def metadata(self):
        return {"group": self.group, "prefill": self.prefill,
                "channels": [{"value": value, "label": OVERSEAS_CHANNEL_TYPES[value]} for value in self.channels]}

    def _body(self, params):
        if not isinstance(params, dict) or set(params) - EDIT_FIELDS:
            raise OverseasTemplateError("表单不能修改消息组、区域或内部确认字段", "argument_error")
        return _normalize_apply_params({**params, "subAccount": self.sub_account, "area": "overseas"})

    def preview(self, params):
        with self.observation.span("template_preview"):
            if self.submitted or self.closed:
                raise OverseasTemplateError("申请已经结束或提交，请勿重新提交", "template_already_submitted")
            self.current = self.revision = None
            body = self._body(params)
            self.current = preview_overseas_template(self.client, body, scope=self.scope, private=True)
            self.revision = secrets.token_urlsafe(20)
            # 私密预览不向模型返回，也不携带可复用的内部摘要。
            return {"revision": self.revision, "request": body, "variables": self.current["variables"],
                    "channelTypeName": self.current["channelTypeName"], "group": self.group}

    def create(self, value):
        with self.observation.span("template_submit") as outcome:
            if (not isinstance(value, dict) or set(value) != {"params", "revision", "confirmed"}
                    or value["confirmed"] is not True or not isinstance(value["revision"], str)
                    or not self.revision or not secrets.compare_digest(value["revision"], self.revision)):
                raise OverseasTemplateError("请先核对本次申请，再明确确认提交", "digest_mismatch")
            if self.submitted or self.closed:
                raise OverseasTemplateError("申请已经提交，请勿重复操作", "template_already_submitted")
            if self._body(value["params"]) != self.current["request"]:
                self.current = self.revision = None
                raise OverseasTemplateError("模板内容已变化，请重新核对申请", "digest_mismatch")
            try:
                response = submit_overseas_template(
                    self.client, self.current["request"], self.current["digest"], scope=self.scope, private=True,
                )
            except Exception as error:
                if not self.client.write_started:
                    self.current = self.revision = None
                    raise
                self.submitted = True
                envelope = self.client.write_response or getattr(error, "response", None) or {}
                detail = envelope.get("error") or {}
                unknown = (self.client.write_response is None or envelope.get("success") is True
                           or not detail.get("code") or bool(
                               detail.get("outcome_unknown") or getattr(error, "outcome_unknown", False)
                           ))
                self.result = {
                    "status": "template_submission_outcome_unknown" if unknown else "template_submission_failed",
                    "outcomeUnknown": unknown, "submitted": True,
                    "requestId": envelope.get("request_id"),
                    "code": detail.get("code") or getattr(error, "code", "submission_outcome_unknown"),
                    "message": sanitize_output(detail.get("message") or "申请未完成，请按原请求核对", secrets=tuple(self.client.output_secrets)),
                    "display": {"status": "warning" if unknown else "error",
                                "title": "申请结果待核实" if unknown else "模板申请未完成"},
                }
            else:
                self.submitted = True
                receipt = response.get("result")
                receipt = receipt if isinstance(receipt, Mapping) else {}
                template_id = receipt.get("templateId")
                valid_id = lambda value: (isinstance(value, str) and bool(value.strip()) and value == value.strip()) or (type(value) is int and value > 0)
                unknown = not valid_id(template_id)
                self.result = {
                    "status": "template_submission_outcome_unknown" if unknown else "template_submitted",
                    "submitted": True, "outcomeUnknown": unknown,
                    "templateId": template_id if valid_id(template_id) else None,
                    "requestId": response.get("requestId"),
                    "display": {"status": "warning" if unknown else "success",
                                "title": "申请结果待核实" if unknown else "模板申请已受理",
                                "description": "申请受理不等于审核通过，请查询原模板审核状态。"},
                }
            self.result["subAccount"] = self.sub_account
            self.result = sanitize_output(self.result, secrets=tuple(self.client.output_secrets))
            outcome.update({"result_class": self.result["status"], "error_code": self.result.get("code")})
            return copy.deepcopy(self.result)

    def review(self):
        """review 只查原消息组和模板；无模板编号时同名记录仅供对账，不能当成同一申请。"""
        with self.observation.span("template_review"):
            if not self.submitted or self.closed:
                raise OverseasTemplateError("请先提交申请后查询原结果", "argument_error")
            template_id = self.result.get("templateId")
            query = {"subAccount": self.sub_account, "area": "overseas"}
            query.update({"templateId": template_id} if template_id else {"name": self.current["request"]["name"]})
            response = self.client.call("GetSmsTemplateList", query, use_cli=False, expected_credential_scope=self.scope)
            if response.get("success") is not True or self.client.credential_scope != self.scope:
                raise OverseasTemplateError("审核查询失败，请用原账号核对", response=response)
            data = response.get("result")
            rows = data.get("list") if isinstance(data, Mapping) else None
            if not isinstance(rows, list):
                raise OverseasTemplateError("审核查询响应不完整，请稍后核对", "invalid_response")
            rows = [row for row in rows if isinstance(row, Mapping) and (
                row.get("templateId") == template_id if template_id else row.get("name") == query["name"]
            )]
            fields = ("templateId", "name", "status", "isOrder", "reason", "createdTime")
            review = {"exact": bool(template_id), "records": [{key: row.get(key) for key in fields} for row in rows],
                      "requestId": response.get("request_id")}
            # 审核查询失败是旁路，只有成功查询才替换上次审核事实。
            review = sanitize_output(review, secrets=tuple(self.client.output_secrets))
            self.result["review"] = review
            return review

    def close(self, reason="closed"):
        with self.observation.span("form_close"):
            self.closed = True
            if self.result is not None:
                return public_template_result(self.result)
            return {"status": "template_form_closed", "reason": reason, "submitted": False, "outcomeUnknown": False}
