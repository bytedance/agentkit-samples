"""Read existing WhatsApp templates without applying creation or editing constraints."""

from contracts import MessagingError
from whatsapp_edit import read_template


def readable_content(content):
    if not isinstance(content, dict) or not isinstance(content.get("body"), dict):
        return False
    for name in ("header", "body", "footer"):
        part = content.get(name)
        if part is None:
            continue
        if not isinstance(part, dict) or ("content" in part and not isinstance(part["content"], str)):
            return False
        if ("codeExpirationMinutes" in part
                and type(part["codeExpirationMinutes"]) not in (int, float)):
            return False
        example = part.get("example", {})
        if not isinstance(example, dict):
            return False
        for key in ("headerText", "bodyText"):
            value = example.get(key, [])
            if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
                return False
    order, buttons = content.get("buttonTypeOrder", []), content.get("buttons", {})
    if (not isinstance(order, list) or any(not isinstance(group, str) for group in order)
            or not isinstance(buttons, dict)):
        return False
    for group in order:
        items = buttons.get(group, [])
        if (not isinstance(items, list)
                or any(not isinstance(button, dict)
                       or not isinstance(button.get("buttonText", ""), str)
                       or not isinstance(button.get("type", ""), str) for button in items)):
            return False
    return True


def load_view(client, params):
    template, detail = read_template(client, params)
    languages = template.get("languages")
    whatsapp = template.get("whatsapp")
    supported = {"I18N_WA_AUTH": (1,), "I18N_WA_MKT": (2, 3), "I18N_WA_UTILITY": (2,)}
    if (not isinstance(languages, list) or not languages
            or any(not isinstance(code, str) or not code for code in languages)
            or len(set(languages)) != len(languages)
            or not isinstance(whatsapp, dict)
            or type(whatsapp.get("templateType")) is not int
            or whatsapp["templateType"] not in supported.get(template.get("channelType"), ())
            or not isinstance(whatsapp.get("templateContent"), dict)
            or any(value is not None and not isinstance(value, str)
                   for value in (template.get("templateName"), template.get("templateId"),
                                 whatsapp.get("wabaId")))
            or any(not isinstance(whatsapp["templateContent"].get(code), dict) for code in languages)):
        raise MessagingError("template_unavailable", "The template detail has missing or unsupported content.")
    for code in languages:
        content = whatsapp["templateContent"][code]
        readable = readable_content(content)
        if whatsapp["templateType"] == 3:
            settings = content.get("carouselSettings")
            cards = settings.get("cards") if isinstance(settings, dict) else None
            readable = (readable and isinstance(cards, list) and bool(cards)
                        and all(readable_content(card) for card in cards))
        if not readable:
            raise MessagingError("template_unavailable", "The saved template content cannot be rendered.")
    return template, detail
