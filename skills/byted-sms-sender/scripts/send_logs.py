# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd. and/or its affiliates.
# Licensed under the Apache License, Version 2.0 (the "License").
"""国内与国际短信共用的 ListSmsSendLogForAgent 请求参数。"""

from typing import Any, Mapping

_QUERY_FIELDS = frozenset({
    "SubAccount", "MessageId", "Mobile", "TemplateId", "Signature",
    "FromTime", "ToTime", "Page", "PageSize",
})


def build_send_log_query(params: Mapping[str, Any], now: int) -> dict:
    """保留客户指定的条件，补齐查单时间窗，拒绝会被服务端忽略的筛选。"""
    if params.keys() - _QUERY_FIELDS:
        raise ValueError("发送记录查询仅支持消息 ID、消息组、收件号码、模板、签名、时间和分页")
    start, end = params.get("FromTime"), params.get("ToTime")
    if any(value is not None and (type(value) is not int or value <= 0) for value in (start, end)):
        raise ValueError("起止时间须为正整数 Unix 秒")
    if end is None:
        end = now
    if start is None:
        start = max(1, end - 86400)
    if start > end:
        raise ValueError("截止时间须大于等于起始时间")
    return {**params, "FromTime": start, "ToTime": end}
