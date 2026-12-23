"""WhatsApp 模板的校验入口和资源核验。"""

import logging
import re

from contracts import MessagingError
from form_resources import choices, resource_rows


AUTH_CHANNEL = "I18N_WA_AUTH"
MAX_LANGUAGES = 100


def invalid(message):
    raise MessagingError("invalid_whatsapp_template", message)


def object_fields(value, allowed, label):
    if not isinstance(value, dict) or set(value) - set(allowed):
        invalid(f"{label} contains unsupported fields.")


def button_text(value):
    if (not isinstance(value, str) or not value
            or len(value.encode("utf-16-le")) // 2 > 25):
        invalid("Button text is required and must not exceed 25 characters.")


def validate_auth_template(params):
    """仅开放本轮实现的固定模板，独立校验每种语言，不增加跨语言配置约束。"""
    if (params.get("category") != "WA" or params.get("area") != "overseas"
            or params.get("channelType") != AUTH_CHANNEL):
        invalid("Choose the overseas WhatsApp authentication category.")
    name = params.get("templateName")
    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9_]{1,256}", name):
        invalid("Template names use lowercase letters, digits and underscores, up to 256 characters.")
    if {"content", "sms", "desc", "callbackUrl", "bind"}.intersection(params):
        invalid("Authentication templates accept only WhatsApp fields.")
    languages = params.get("languages")
    if (not isinstance(languages, list) or not 1 <= len(languages) <= MAX_LANGUAGES
            or any(not isinstance(code, str) or not code for code in languages)
            or len(set(languages)) != len(languages)):
        invalid("Choose at least one unique template language.")
    whatsapp = params.get("whatsapp")
    object_fields(whatsapp, ("wabaId", "templateType", "templateContent"), "WhatsApp settings")
    if not isinstance(whatsapp.get("wabaId"), str) or not whatsapp["wabaId"]:
        invalid("Choose a WABA.")
    if type(whatsapp.get("templateType")) is not int or whatsapp["templateType"] != 1:
        invalid("Only authentication fixed templates are supported.")
    contents = whatsapp.get("templateContent")
    if not isinstance(contents, dict) or set(contents) != set(languages):
        invalid("Template content must match the selected languages.")
    for content in contents.values():
        object_fields(content, ("body", "footer", "buttons", "buttonTypeOrder"), "Template content")
        body = content.get("body")
        object_fields(body, ("addSecurityRecommendation",), "Authentication body")
        if type(body.get("addSecurityRecommendation")) is not bool:
            invalid("Choose whether to include security advice.")
        if "footer" in content:
            footer = content["footer"]
            object_fields(footer, ("codeExpirationMinutes",), "Authentication footer")
            minutes = footer.get("codeExpirationMinutes")
            if type(minutes) is not int or not 1 <= minutes <= 90:
                invalid("Code expiration must be an integer from 1 to 90 minutes.")
        if content.get("buttonTypeOrder") != ["OTP"]:
            invalid("Authentication templates require the OTP copy button.")
        buttons = content.get("buttons")
        object_fields(buttons, ("OTP",), "Authentication buttons")
        otp = buttons.get("OTP")
        if not isinstance(otp, list) or len(otp) != 1:
            invalid("Choose exactly one OTP copy button.")
        object_fields(otp[0], ("type", "otpType", "buttonText"), "OTP button")
        if otp[0].get("type") != "otp" or otp[0].get("otpType") != "copy_code":
            invalid("Choose the copy verification code button.")
        button_text(otp[0].get("buttonText"))


def validate_template(params):
    """校验原生结构，保留旧详情中可修复的空按钮；不代表可以提交。"""
    if params.get("channelType") == AUTH_CHANNEL:
        validate_auth_template(params)
        return
    if isinstance(params.get("whatsapp"), dict) and params["whatsapp"].get("templateType") == 3:
        from whatsapp_carousel import validate_carousel_template
        validate_carousel_template(params)
        return
    from whatsapp_custom import validate_custom_template
    validate_custom_template(params)


def validate_template_submission(params):
    """表单和命令行共用提交规则；详情回填继续使用原生结构校验。"""
    validate_template(params)
    whatsapp = params["whatsapp"]
    if whatsapp["templateType"] == 3:
        for content in whatsapp["templateContent"].values():
            # 原生校验已保证每张卡片的按钮与共享配置一致，此处要求共享配置非空。
            if not content["carouselSettings"].get("buttonSettings"):
                logging.getLogger("byteplus_messaging").info(
                    "template_validation stage=submission outcome=rejected reason=carousel_buttons_missing")
                invalid("Each carousel card requires at least one button.")


def wabas(client, group):
    response = client.call("GetWabaAccountList", {"subAccount": group}, read_only=True)
    rows = resource_rows(response, "wabaList")
    return choices(rows, "wabaId", "wabaDisplayName")


def languages(client):
    response = client.call("GetTemplateLanguageList", {}, read_only=True)
    rows = resource_rows(response, "languageList")
    if len(rows) > 1000:
        invalid("The template language list is too large.")
    options = choices(rows, "languageCode", "descEn")
    for option in options:
        row = next(row for row in rows if row["languageCode"] == option["value"])
        option["chinese_label"] = row.get("desc") if isinstance(row.get("desc"), str) else option["label"]
    return options


def check_name(client, params):
    """原样传递控制台的重名检查字段，接口失败保留原始错误分类。"""
    object_fields(params, ("subAccount", "wabaId", "templateName"), "Template name check")
    if any(not isinstance(params.get(key), str) or not params[key]
           for key in ("subAccount", "wabaId", "templateName")):
        invalid("Choose a message group, WABA and template name first.")
    if not re.fullmatch(r"[a-z0-9_]{1,256}", params["templateName"]):
        invalid("Template names use lowercase letters, digits and underscores, up to 256 characters.")
    client.call("CheckChannelTemplateLanguageDup", {"category": "WA", **params}, read_only=True)
    return {"available": True}


def resource_snapshot(client, params, *, check_duplicate=True):
    """在准备和提交边界重新核验资源归属、语言以及名称可用性。"""
    waba = params["whatsapp"]["wabaId"]
    accounts = wabas(client, params["subAccount"])
    selected = next((option for option in accounts if option["value"] == waba), None)
    if selected is None:
        raise MessagingError("waba_unverified", "The WABA is not available in this message group.")
    available = languages(client)
    by_code = {option["value"]: option for option in available}
    if any(code not in by_code for code in params["languages"]):
        raise MessagingError("language_unverified", "A selected template language is no longer available.")
    if check_duplicate:
        check_name(client, {"subAccount": params["subAccount"], "wabaId": waba,
                            "templateName": params["templateName"]})
    return {"waba": selected, "languages": [by_code[code] for code in params["languages"]]}
