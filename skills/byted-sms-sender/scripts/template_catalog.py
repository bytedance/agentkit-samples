# Copyright (c) 2026 Beijing Volcano Engine Technology Co., Ltd. and/or its affiliates.
# Licensed under the Apache License, Version 2.0 (the "License").
"""火山 CN 国际模板统一目录的查询参数、结果聚合与正式模板判定。"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

PUBLIC_FILTER_PAGES = 20
PLACEHOLDER_RE = re.compile(r"\$\{([A-Za-z0-9_]+)\}")


class TemplateCatalogError(ValueError):
    def __init__(self, message: str, code: str = "argument_error"):
        super().__init__(message)
        self.code = code


def catalog_rows(result: Any) -> list[Mapping[str, Any]]:
    rows = result.get("list") if isinstance(result, Mapping) else None
    if not isinstance(rows, list) or any(not isinstance(row, Mapping) for row in rows):
        raise TemplateCatalogError("国际模板查询未返回有效的记录列表", "invalid_response")
    return rows


def validate_overseas_query(
    *,
    sub_accounts: Sequence[str] | None,
    signatures: Sequence[str] | None,
    template_id: str | None,
    name: str | None,
    page: int,
    max_page: int,
    exact_name: bool = False,
    custom_only: bool = False,
) -> str | None:
    """校验国际模板统一查询参数，返回可选的单个消息组 ID。"""
    if template_id is not None and not template_id.strip():
        raise TemplateCatalogError("模板编号不能为空")
    if name is not None and not name.strip():
        raise TemplateCatalogError("模板名称不能为空")
    if signatures:
        raise TemplateCatalogError("国际模板查询无需国内签名")
    if not 1 <= page <= max_page:
        raise TemplateCatalogError("国际模板页码超出可查询范围")
    if exact_name and (not name or not sub_accounts):
        raise TemplateCatalogError("精确名称核对需要指定消息组和国际模板名称")
    if not sub_accounts:
        if custom_only:
            raise TemplateCatalogError("查询国际自建模板需要一个消息组 ID")
        return None
    if len(sub_accounts) != 1 or not sub_accounts[0].strip():
        raise TemplateCatalogError("查询国际模板最多指定一个非空消息组 ID")
    return sub_accounts[0].strip()


def custom_query_params(
    *,
    sub_account: str,
    template_id: str | None,
    name: str | None,
    channel_type: str | None,
) -> dict[str, Any]:
    """构造 CN 自建国际模板查询参数（GetSmsTemplateList 不分页）。"""
    params: dict[str, Any] = {"area": "overseas", "subAccount": sub_account}
    if template_id is not None:
        params["templateId"] = template_id
    if name is not None:
        params["name"] = name
    if channel_type is not None:
        params["channelType"] = channel_type
    return params


def public_query_requests(
    *,
    template_id: str | None,
    name: str | None,
    page: int,
    page_size: int,
    filtered: bool,
    max_page: int,
) -> Iterator[dict[str, Any]]:
    """生成公共目录读请求。公共模板与白名单独立分页，精确读未命中时按可见目录补查。"""
    if not 1 <= page <= max_page:
        raise TemplateCatalogError("国际模板页码超出可查询范围")
    params: dict[str, Any] = {"area": "overseas", "pageIndex": page, "pageSize": page_size}
    if name is not None:
        params["name"] = name
    if template_id is not None:
        if page == 1:
            yield {**params, "templateId": template_id}
        filtered = True
    pages = PUBLIC_FILTER_PAGES if filtered else 1
    last = min(page + pages - 1, max_page)
    for current in range(page, last + 1):
        yield {**params, "pageIndex": current}


def _approved_custom(row: Mapping[str, Any]) -> bool:
    return row.get("isOrder") is False and type(row.get("status")) is int and row["status"] in (3, 5)


def _extract_variable_names(content: Any) -> list[str] | None:
    if not isinstance(content, str):
        return None
    if "${" in PLACEHOLDER_RE.sub("", content):
        return None
    return list(dict.fromkeys(PLACEHOLDER_RE.findall(content)))


def filter_catalog_rows(
    result: Any,
    *,
    source: str,
    template_id: str | None,
    channel_type: str | None,
    keywords: Sequence[str],
    exact_name: str | None = None,
) -> list[dict[str, Any]]:
    """按统一筛选条件过滤单源记录，并补充 source、variableNames 与白名单命中事实。"""
    rows = catalog_rows(result)
    matched: list[dict[str, Any]] = []
    for row in rows:
        if template_id is not None and row.get("templateId") != template_id:
            continue
        if exact_name is not None and row.get("name") != exact_name:
            continue
        if channel_type is not None and row.get("channelType") != channel_type:
            continue
        if keywords:
            fields = (row.get(k) or "" for k in ("name", "content", "desc", "templateId"))
            text = " ".join(str(value) for value in fields).lower()
            if not any(word.lower() in text for word in keywords):
                continue
        item: dict[str, Any] = {**row, "source": source}
        variables = _extract_variable_names(row.get("content"))
        if variables is not None:
            item["variableNames"] = variables
        # 公共目录已按请求账号过滤。保留模板的门槛，同时给出本次查询已核实的账号事实。
        if source == "public" and row.get("needWhitelist") is True:
            item["currentAccountInWhitelist"] = True
        matched.append(item)
    if source == "custom" and template_id is None and exact_name is None:
        # 可直接发送的正式自建模板排在工单和未通过记录之前，组内保持上游顺序。
        matched.sort(key=lambda row: 0 if _approved_custom(row) else 1)
    return matched


def _catalog_page(rows: list[dict[str, Any]], page: int, next_page: int | None, matched_count: int) -> dict[str, Any]:
    return {
        "list": rows, "matchedCount": matched_count, "pageIndex": page,
        "mayHaveMore": next_page is not None, "nextPageIndex": next_page, "totalKnown": False,
    }


def custom_catalog_page(
    rows: list[dict[str, Any]], *, page: int, page_size: int, max_page: int,
    template_id: str | None, custom_only: bool,
) -> tuple[int, dict[str, Any] | None]:
    """返回自建占用的页数及当前自建页。自建尾页独占一页，续查公共时沿用统一页码。"""
    custom_pages = (len(rows) + page_size - 1) // page_size
    scoped = custom_only or (template_id is not None and bool(rows))
    if page > custom_pages and not scoped:
        return custom_pages, None

    start = (page - 1) * page_size
    items = rows[start:start + page_size]
    has_more = page < max_page and (page < custom_pages or not scoped)
    count = len(rows) if scoped else len(items)
    result = _catalog_page(items, page, page + 1 if has_more else None, count)
    if has_more and page == custom_pages:
        result["nextSource"] = "public"
    return custom_pages, result


def public_catalog_page(
    rows: list[dict[str, Any]], *, page: int, page_size: int, last_page: int,
    max_page: int, template_id: str | None,
) -> dict[str, Any]:
    """命中时返回实际页。整段扫描无匹配时保留请求页码，续查从最后已读页之后开始。"""
    if len(rows) > page_size:
        raise TemplateCatalogError("公共模板接口返回的记录超过请求页大小", "invalid_response")
    next_page = last_page + 1 if last_page < max_page and not (template_id is not None and rows) else None
    return _catalog_page(rows, last_page if rows else page, next_page, len(rows))


def custom_template_for_send(rows: Sequence[Mapping[str, Any]], template_id: str) -> Mapping[str, Any] | None:
    """同一编号可同时命中工单和模板；发送正文只取唯一的正式、已通过记录。"""
    matches = [row for row in rows if row.get("templateId") == template_id]
    if not matches:
        return None
    approved = [row for row in matches if _approved_custom(row)]
    if not approved:
        raise TemplateCatalogError("该模板尚未查到可发送的正式记录", "template_not_approved")
    if len(approved) != 1:
        raise TemplateCatalogError("同一模板编号返回多条正式记录，无法确定预览正文", "invalid_response")
    return approved[0]
