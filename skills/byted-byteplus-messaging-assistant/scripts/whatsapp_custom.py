"""WhatsApp 营销与交易相关自定义模板的原生字段校验。"""

import re
from urllib.parse import urlsplit

from whatsapp_form import MAX_LANGUAGES, button_text, invalid, object_fields


CUSTOM_CHANNELS = {"I18N_WA_MKT", "I18N_WA_UTILITY"}
VARIABLE = re.compile(r"\{\{([1-9][0-9]*)\}\}")


def text_length(value):
    return len(value.encode("utf-16-le")) // 2


def bounded_text(value, maximum, label):
    if not isinstance(value, str) or not value or text_length(value) > maximum:
        invalid(f"{label} is required and must not exceed {maximum} characters.")


def text_component(value, key, maximum, variable_limit, label):
    object_fields(value, ("type", "content", "example") if key == "headerText"
                  else ("content", "example"), label)
    text = value.get("content")
    if not isinstance(text, str) or not text:
        invalid(f"{label} is required.")
    variables = {int(match) for match in VARIABLE.findall(text)}
    remainder = VARIABLE.sub("x", text)
    if "{{" in remainder or "}}" in remainder:
        invalid(f"{label} contains invalid variables.")
    if (len(variables) > variable_limit
            or (key == "headerText" and len(VARIABLE.findall(text)) > 1)
            or variables != set(range(1, len(variables) + 1))
            or text_length(remainder) > maximum):
        invalid(f"{label} exceeds its length or sequential variable limit.")
    example = value.get("example", {})
    object_fields(example, (key,), f"{label} examples")
    examples = example.get(key, [])
    if (not isinstance(examples, list) or len(examples) != len(variables)
            or any(not isinstance(item, str) or not item for item in examples)):
        invalid(f"Provide one nonempty example for each {label} variable in numeric order.")


def url(value):
    if not isinstance(value, str) or not value or text_length(value) > 2000:
        invalid("Enter a URL of up to 2000 characters.")
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in {"https", "http"} or not parsed.hostname:
            invalid("Enter an HTTP or HTTPS URL.")
    except ValueError:
        invalid("Enter a valid URL.")


def validate_buttons(content, channel, *, carousel=False):
    if "buttons" not in content and "buttonTypeOrder" not in content:
        return
    buttons = content.get("buttons")
    object_fields(buttons, ("CALL_TO_ACTION", "QUICK_REPLY"), "Custom buttons")
    order = content.get("buttonTypeOrder")
    if (not isinstance(order, list) or any(not isinstance(item, str) for item in order)
            or len(set(order)) != len(order) or set(order) != set(buttons)):
        invalid("Button category order must match the configured categories.")
    counts, texts, total = {}, set(), 0
    for category in order:
        items = buttons[category]
        if not isinstance(items, list) or not items:
            invalid("Button categories must contain buttons.")
        for item in items:
            if not isinstance(item, dict):
                invalid("Custom buttons must be objects.")
            kind = item.get("type")
            allowed = {
                "quick_reply": ("type", "buttonText"),
                "phone_number": ("type", "buttonText", "phoneNumber"),
                "copy_code": ("type", "buttonText", "offerCode"),
                "url": ("type", "buttonText", "url", "urlType", "example"),
            }
            if (not isinstance(kind, str) or kind not in allowed or (carousel and kind == "copy_code")
                    or ((kind == "quick_reply") != (category == "QUICK_REPLY"))):
                invalid("Choose a supported button type in its native category.")
            object_fields(item, allowed[kind], "Custom button")
            button_text(item.get("buttonText"))
            if not carousel and item["buttonText"] in texts:
                invalid("Button texts must be unique within each language.")
            texts.add(item["buttonText"])
            counts[kind] = counts.get(kind, 0) + 1
            total += 1
            if kind == "phone_number":
                if not isinstance(item.get("phoneNumber"), str) or not re.fullmatch(
                        r"\+?\d+", item["phoneNumber"], flags=re.ASCII):
                    invalid("Enter a phone number containing digits and an optional leading plus.")
            elif kind == "copy_code":
                if channel != "I18N_WA_MKT":
                    invalid("Coupon buttons are available only for marketing templates.")
                bounded_text(item.get("offerCode"), 15, "Coupon code")
            elif kind == "url":
                url(item.get("url"))
                if "{{" in item["url"] or "}}" in item["url"]:
                    invalid("The URL field contains the base URL; the dynamic suffix is displayed separately.")
                if item.get("urlType") not in {"static", "dynamic"}:
                    invalid("Choose a static or dynamic URL.")
                example = item.get("example", {})
                object_fields(example, ("buttonHandle",), "URL example")
                handles = example.get("buttonHandle", [])
                if item["urlType"] == "dynamic":
                    if not isinstance(handles, list) or len(handles) != 1:
                        invalid("Provide one complete example URL for a dynamic button.")
                    url(handles[0])
                elif handles != []:
                    invalid("Static URL buttons do not accept variable examples.")
    if carousel:
        if total > 2:
            invalid("Carousel cards accept up to two buttons.")
        return
    if total > 10 or any(counts.get(kind, 0) > maximum for kind, maximum in (
            ("url", 2), ("phone_number", 1), ("copy_code", 1))):
        invalid("Use up to ten buttons, including two URLs, one phone and one coupon button.")


def template_contents(params, template_type, channels):
    """核验原生模板公共字段，返回各语言内容而不改写输入。"""
    if (params.get("category") != "WA" or params.get("area") != "overseas"
            or params.get("channelType") not in channels):
        invalid("Choose an overseas WhatsApp marketing or utility category.")
    name = params.get("templateName")
    if not isinstance(name, str) or not re.fullmatch(r"[a-z0-9_]{1,256}", name):
        invalid("Template names use lowercase letters, digits and underscores, up to 256 characters.")
    if {"content", "sms", "desc", "callbackUrl", "bind"}.intersection(params):
        invalid("Custom templates accept only WhatsApp fields.")
    languages = params.get("languages")
    if (not isinstance(languages, list) or not 1 <= len(languages) <= MAX_LANGUAGES
            or any(not isinstance(code, str) or not code for code in languages)
            or len(set(languages)) != len(languages)):
        invalid("Choose at least one unique template language.")
    settings = params.get("whatsapp")
    object_fields(settings, ("wabaId", "templateType", "templateContent"), "WhatsApp settings")
    if not isinstance(settings.get("wabaId"), str) or not settings["wabaId"]:
        invalid("Choose a WABA.")
    if type(settings.get("templateType")) is not int or settings["templateType"] != template_type:
        invalid("Choose a supported template type for this category.")
    contents = settings.get("templateContent")
    if not isinstance(contents, dict) or set(contents) != set(languages):
        invalid("Template content must match the selected languages.")
    return contents.values()


def validate_custom_template(params):
    """校验每种语言的文本、示例、媒体引用与按钮，不改写客户输入。"""
    for content in template_contents(params, 2, CUSTOM_CHANNELS):
        object_fields(content, ("header", "body", "footer", "buttons", "buttonTypeOrder"), "Template content")
        text_component(content.get("body"), "bodyText", 1024, 10, "Body")
        if "header" in content:
            header = content["header"]
            if not isinstance(header, dict):
                invalid("Choose a supported header.")
            kind = header.get("type")
            if kind == "text":
                text_component(header, "headerText", 60, 1, "Header")
            elif kind in {"image", "video", "document"}:
                object_fields(header, ("type", "example"), "Media header")
                example = header.get("example")
                object_fields(example, ("headerHandle",), "Media example")
                bounded_text(example.get("headerHandle"), 8192, "Uploaded media handle")
            else:
                invalid("Choose text, image, video or document, or omit the header.")
        if "footer" in content:
            footer = content["footer"]
            object_fields(footer, ("content",), "Footer")
            bounded_text(footer.get("content"), 60, "Footer")
            if "{{" in footer["content"] or "}}" in footer["content"]:
                invalid("Footer variables are not supported.")
        validate_buttons(content, params["channelType"])
