"""短信计数页面边界：保留正文，校验服务端计数，不推算计费。"""

from contracts import MessagingError


def sms_count(messaging, params):
    """仅向计数接口传递原始 content，不改变表单或确认状态。"""
    if not isinstance(params, dict) or set(params) != {"content"} or not isinstance(params["content"], str):
        raise MessagingError("invalid_params", "SMS content must be a string.")
    if params["content"] == "":
        return {"length": 0, "msg_count": 0}
    response = messaging.client.call("GetSmsMsgCount", params, read_only=True)
    result = response["result"]
    if not isinstance(result, dict):
        raise MessagingError("invalid_sms_count", "The SMS count response is incomplete.",
                             request_id=response.get("request_id"))
    projected = {}
    # 主项目 useSmsPreview 支持的原生字段词形；只在页面边界投影，原始 API 结果仍原样提供。
    for field, names in (
        ("length", ("length", "Length")),
        ("msg_count", ("msg_count", "msgCount", "MsgCount")),
    ):
        value = next((result[name] for name in names if result.get(name) is not None), None)
        if type(value) is not int or not 0 <= value <= 9007199254740991:
            raise MessagingError("invalid_sms_count", "The SMS count response is incomplete.",
                                 request_id=response.get("request_id"))
        projected[field] = value
    return projected
