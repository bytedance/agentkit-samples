"""沿用主项目前端的 WhatsApp 详情回填与编辑边界。"""

import copy
import logging

from contracts import MessagingError, validate_action
from form_resources import resource_rows
from messaging import digest
from whatsapp_form import validate_template


IMMUTABLE_FIELDS = ("subAccount", "id", "templateId", "templateName", "channelType")


def detail_query(params):
    return {"subAccount": params["subAccount"], "category": "WA", "id": params["id"]}


def read_template(client, params):
    """read_template 校验详情身份，保留各审核状态的原始内容供查看和编辑使用。"""
    query = detail_query(params)
    validate_action(client.config, "GetChannelTemplateDetail", query, read_only=True)
    detail = client.call("GetChannelTemplateDetail", query, read_only=True)["result"]
    if (not isinstance(detail, dict) or detail.get("id") not in (query["id"], str(query["id"]))
            or detail.get("category") != "WA"
            or detail.get("subAccount", query["subAccount"]) != query["subAccount"]):
        raise MessagingError("template_unverified", "The detail does not identify the requested WhatsApp template.")
    # 与主项目一致读取 name 兼容字段；不为缺失的语言或内容编造默认值。
    template = {**query, "area": "overseas",
                "templateId": detail.get("templateId"),
                "templateName": detail.get("templateName") or detail.get("name"),
                "channelType": detail.get("channelType"),
                "languages": copy.deepcopy(detail.get("languages")),
                "whatsapp": copy.deepcopy(detail.get("whatsapp"))}
    return template, copy.deepcopy(detail)


def hydrate_authentication_content(content):
    """只在编辑副本中移除共享展示 DTO 的空字段，保留原始详情用于并发校验。"""
    if not isinstance(content, dict):
        return
    body = content.get("body")
    if isinstance(body, dict):
        # Go 展示 DTO 的 bool 使用 omitempty；存在展示字段时，省略代表 false。
        if "content" in body or "example" in body:
            body.setdefault("addSecurityRecommendation", False)
        if body.get("content") == "":
            del body["content"]
        if body.get("example") == {}:
            del body["example"]
    footer = content.get("footer")
    if isinstance(footer, dict) and footer.get("content") == "":
        del footer["content"]
    buttons = content.get("buttons")
    otp = buttons.get("OTP") if isinstance(buttons, dict) else None
    if isinstance(otp, list):
        for button in otp:
            if isinstance(button, dict) and button.get("example") == {}:
                del button["example"]
    # 非空旧正文、未知字段和非 OTP 按钮仍交给严格校验，不能自动改写成固定模板。


def load_template(client, params):
    """load_template 以详情回填身份和内容，以列表审核状态决定编辑资格。"""
    template, detail = read_template(client, params)
    status = review_status(client, template)
    if status != 2:
        raise MessagingError("template_not_actionable", "Only rejected WhatsApp templates can be edited.")
    # 详情包含只读审核信息；只在回填写入表单的边界投影原生可写字段。
    whatsapp = template.get("whatsapp")
    if isinstance(whatsapp, dict):
        template["whatsapp"] = {key: copy.deepcopy(whatsapp[key])
                               for key in ("wabaId", "templateType", "templateContent")
                               if key in whatsapp}
        whatsapp = template["whatsapp"]
        contents = whatsapp.get("templateContent")
        if whatsapp.get("templateType") == 1 and isinstance(contents, dict):
            for content in contents.values():
                hydrate_authentication_content(content)
            logging.getLogger("byteplus_messaging").info(
                "template_hydration template_type=authentication path=display_defaults")
        if whatsapp.get("templateType") == 3 and isinstance(contents, dict):
            for content in contents.values():
                settings = content.get("carouselSettings") if isinstance(content, dict) else None
                # 后端用 null 表示无共享按钮；仅转换回填副本，原始详情仍用于并发检查。
                if (isinstance(settings, dict) and "buttonSettings" in settings
                        and settings["buttonSettings"] is None):
                    settings["buttonSettings"] = []
                    logging.getLogger("byteplus_messaging").info(
                        "template_hydration field=buttonSettings outcome=null_to_empty_list")
    validate_action(client.config, "EditChannelTemplate", template)
    validate_template(template)
    return template, copy.deepcopy(detail)


def review_status(client, template):
    """review_status 使用模板 ID 收窄列表，并精确匹配记录 ID；不推断详情私有状态。"""
    logger = logging.getLogger("byteplus_messaging")
    template_id = template.get("templateId")
    if not isinstance(template_id, str) or not template_id:
        logger.info("template_review outcome=identity_unverified")
        raise MessagingError("template_unverified", "The detail has no template ID for review verification.")
    query = {"subAccount": template["subAccount"], "area": "overseas",
             "category": "WA", "templateId": template_id}
    try:
        response = client.call("GetChannelTemplateList", query, read_only=True)
        rows = resource_rows(response, "list")
    except MessagingError as exc:
        logger.info("template_review outcome=query_failed code=%s", exc.code)
        raise
    matches = [row for row in rows
               if type(row.get("id")) in (int, str)
               and row["id"] in (template["id"], str(template["id"]))]
    if len(matches) != 1:
        logger.info("template_review outcome=record_unverified matches=%d", len(matches))
        raise MessagingError("template_unverified", "The list does not uniquely identify this template's review state.",
                             request_id=response["request_id"])
    row = matches[0]
    if any(key in row and row[key] != template[key]
           for key in ("templateId", "subAccount", "category")):
        logger.info("template_review outcome=identity_unverified")
        raise MessagingError("template_unverified", "The list and detail identify different templates.",
                             request_id=response["request_id"])
    status = row.get("status")
    if type(status) is not int or status not in (0, 1, 2, 3, 4):
        logger.info("template_review outcome=status_unverified")
        raise MessagingError("template_unverified", "The template's review state could not be verified.",
                             request_id=response["request_id"])
    logger.info("template_review outcome=verified status=%d editable=%s", status, status == 2)
    return status


def validate_edit(params, original):
    """表单和原生请求都不能改写详情中的基础配置。"""
    if (any(params.get(key) != original.get(key) for key in IMMUTABLE_FIELDS)
            or any(params["whatsapp"].get(key) != original["whatsapp"].get(key)
                   for key in ("wabaId", "templateType"))):
        raise MessagingError("template_identity_changed", "Template identity and base settings cannot be changed.")


def require_current(detail, expected):
    if expected is not None and digest(detail) != digest(expected):
        raise MessagingError("preview_changed", "The template changed after this form opened. Reopen its latest detail.")
