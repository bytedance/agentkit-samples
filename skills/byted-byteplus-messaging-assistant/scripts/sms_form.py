"""短信模板表单的控制台字段、联动和校验边界。"""

import copy
import re

from contracts import MessagingError


SHORT_URL_DEFAULTS = {
    "belong": "DEFAULT",
    "isEnabled": "0",
    "isNeedClickDetails": "0",
    "expiration": "0",
    "longUrlType": "0",
    "uaCheckStrategy": 0,
}


def short_url_values(prefill):
    config = prefill.get("sms", {}).get("shortUrlConfig") or {}
    return {**SHORT_URL_DEFAULTS, **copy.deepcopy(config)}


def apply_sms_form(result, values):
    # 表单拥有控制台长度校验；原生 API 的字节限制仍由操作边界校验。
    name, content, description = (
        result.get("templateName"), result.get("content"), result.get("desc", "")
    )
    if not isinstance(name, str) or not name or len(name.encode("utf-16-le")) // 2 > 50:
        raise MessagingError("invalid_form", "模板名称必填，最多输入 50 字。")
    if not isinstance(description, str) or len(description.encode("utf-16-le")) // 2 > 300:
        raise MessagingError("invalid_form", "模板用途最多输入 300 字。")
    if not isinstance(content, str) or not content:
        raise MessagingError("invalid_form", "请输入短信模板内容。")
    if "${volc_sms_url_token}" in content:
        raise MessagingError("invalid_form", '不能使用变量名 "volc_sms_url_token"，请修改变量名。')
    if any(not re.fullmatch(r"[a-zA-Z0-9_]+", name) for name in re.findall(r"\$\{(.*?)\}", content)):
        raise MessagingError("invalid_form", "变量名称只支持英文、数字及下划线。")
    config = values.get("shortUrlConfig")
    sms = result.get("sms")
    if sms is not None and not isinstance(sms, dict):
        raise MessagingError("invalid_form", "短信配置格式无效。")
    if result.get("channelType") == "I18N_MKT" and config is not None:
        if not isinstance(config, dict) or set(config) - SHORT_URL_DEFAULTS.keys():
            raise MessagingError("invalid_form", "短链配置包含不支持的字段。")
        config = {**SHORT_URL_DEFAULTS, **copy.deepcopy(config)}
        if (config["belong"] != "DEFAULT"
                or any(config[key] not in ("0", "1") for key in ("isEnabled", "isNeedClickDetails"))
                or type(config["uaCheckStrategy"]) is not int or config["uaCheckStrategy"] not in (0, 1)
                or any(config[key] != "0" for key in ("expiration", "longUrlType"))):
            raise MessagingError("invalid_form", "请选择有效的短链配置。")
        result.setdefault("sms", {})["shortUrlConfig"] = config
    elif result.get("channelType") != "I18N_MKT" and isinstance(sms, dict):
        # 切换到验证码类型时，隐藏的营销短链配置不能随请求提交。
        sms.pop("shortUrlConfig", None)
    result.pop("shortUrlConfig", None)
    result.update(area="overseas", category="SMS")
    return result


def sms_preview_fields(request):
    labels = {"templateName": "模板名称", "desc": "模板用途", "content": "模板内容",
              "callbackUrl": "模板回调地址", "bind": "集成绑定"}
    fields = [[label, request[key]] for key, label in labels.items() if key in request]
    fields.insert(1, ["模板类型", {"I18N_MKT": "国际营销短信",
                                 "I18N_OTP": "国际验证码短信"}[request["channelType"]]])
    sms = request.get("sms", {})
    for key, label in (("signature", "发送方标识"), ("openId", "外部引用")):
        if key in sms:
            fields.append([label, sms[key]])
    if request["channelType"] == "I18N_MKT":
        config = sms.get("shortUrlConfig") or {}
        enabled = config.get("isEnabled", "0") == "1"
        fields.append(["使用平台生成短链", "是" if enabled else "否"])
        if enabled:
            fields.extend([
                ["个性化点击情况统计", "是" if config.get("isNeedClickDetails") == "1" else "否"],
                ["短链接访问设备", "所有设备可访问" if config.get("uaCheckStrategy") == 1 else "仅移动设备可访问"],
            ])
    return fields
