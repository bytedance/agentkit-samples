# 国际/港澳台短信服务开通（`sms_intl`）

运行 `service-status --product sms_intl`，或查询 `ListAllSmsProduct`，核实当前授权账号的国际/港澳台短信商品 `sms_intl`。
`available=true` 表示国际/港澳台短信商品与协议均已可用；遇到未开通、协议待更新或 `RE:0001` 时按本流程处理。
实名认证与套餐包充值由客户在官方控制台办理，接口提示受限时引导客户完成后再继续。

## 表单（默认入口）

国际专属开通页复用统一执行逻辑，显式指定商品 `sms_intl`：
- MCP：`open_sms_service_onboarding(product="sms_intl")`，通过 `ensure_sms_service_onboarding_visible` 确认展示，完成后用 `get_sms_service_onboarding_result` 读取结果。
- CLI：`service-wizard --product sms_intl --display host`（或 `--display browser`）。

总览页也可同页勾选国际及港澳台短信直接开通，不跳转；同时勾选国内时公共协议去重，各自 SLA 均展示。
页面不展示计费信息。
页面展示国际/港澳台短信对应协议（含国际/港澳台短信 SLA `136520` / BOE `108345`），由客户阅读并确认。
首次开通先签署协议再开通 `sms_intl`；已开通但协议更新时，仅签署待更新协议。提交后以 `service-status --product sms_intl` 核实结果。

## 会话回退与控制台

网页不可用或客户明确选择会话确认时：
1. 运行 `service-preview --product sms_intl`，向客户完整展示账号、商品 `sms_intl`、当前协议清单；
2. 客户明确同意后执行：

```text
service-submit --product sms_intl --preview-digest <当前摘要> --authorization-digest <客户确认的摘要>
```

国内待签协议（如 `66708`）不会阻塞国际/港澳台短信开通，但存在未知协议编号时停止提交并引导控制台核对。
接口未发布或权限受限时，引导客户前往 `runtime-info` 的 `console_url` 办理。
