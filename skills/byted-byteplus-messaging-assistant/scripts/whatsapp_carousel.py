"""WhatsApp 营销轮播模板的卡片和共享结构校验。"""

from whatsapp_custom import (
    bounded_text, template_contents, text_component, validate_buttons,
)
from whatsapp_form import invalid, object_fields


def validate_carousel_template(params):
    """语言之间独立；同一语言的卡片必须遵守共享媒体类型和按钮结构。"""
    for content in template_contents(params, 3, {"I18N_WA_MKT"}):
        object_fields(content, ("body", "carouselSettings"), "Carousel content")
        text_component(content.get("body"), "bodyText", 1024, 10, "Body")
        settings = content.get("carouselSettings")
        object_fields(settings, ("headerSetting", "buttonSettings", "cards"), "Carousel settings")
        header = settings.get("headerSetting")
        object_fields(header, ("type",), "Carousel header setting")
        kind = header.get("type")
        if kind not in ("image", "video"):
            invalid("Carousel cards require image or video headers.")
        buttons = settings.get("buttonSettings", [])
        if not isinstance(buttons, list) or len(buttons) > 2:
            invalid("Configure up to two shared carousel buttons.")
        for button in buttons:
            object_fields(button, ("type",), "Carousel button setting")
            if button.get("type") not in ("url", "phone_number", "quick_reply"):
                invalid("Choose a URL, phone or quick reply carousel button.")
        expected = [button["type"] for button in buttons]
        # 原生协议按按钮类别分组，共享类型列表必须使用相同的分组顺序。
        groups = ["QUICK_REPLY" if button == "quick_reply" else "CALL_TO_ACTION"
                  for button in expected]
        order = list(dict.fromkeys(groups))
        if groups != sorted(groups, key=order.index):
            invalid("Shared button settings must follow their native category order.")
        cards = settings.get("cards")
        if not isinstance(cards, list) or not 1 <= len(cards) <= 10:
            invalid("Configure one to ten carousel cards.")
        for card in cards:
            object_fields(card, ("header", "body", "buttons", "buttonTypeOrder"), "Carousel card")
            media = card.get("header")
            object_fields(media, ("type", "example"), "Carousel card header")
            if media.get("type") != kind:
                invalid("All cards in a language must use the shared media type.")
            example = media.get("example")
            object_fields(example, ("headerHandle",), "Carousel media example")
            handles = example.get("headerHandle")
            if not isinstance(handles, list) or len(handles) != 1:
                invalid("Upload one media handle for each carousel card.")
            bounded_text(handles[0], 8192, "Uploaded carousel media handle")
            text_component(card.get("body"), "bodyText", 160, 20, "Card body")
            validate_buttons(card, params["channelType"], carousel=True)
            actual = [button["type"] for group in card.get("buttonTypeOrder", [])
                      for button in card.get("buttons", {}).get(group, [])]
            if actual != expected or card.get("buttonTypeOrder", []) != order:
                invalid("Each card must match the shared button types and category order.")
