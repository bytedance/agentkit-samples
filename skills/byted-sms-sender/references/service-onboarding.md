# 短信服务开通

办理指定商品时，运行 `service-status`（国内）或 `service-status --product sms_intl`（国际），
也可查询 `ListAllSmsProduct` 核实当前授权账号的目标商品。查看总览可直接打开下述总览入口。
`available=true` 表示目标服务与协议已可用，其余状态按接口返回处理；`RE:0001` 时核实本次业务对应商品。
实名认证由客户在当前环境的官方控制台办理；接口提示需要认证时，引导客户完成后继续。

## 商品总览与直达入口

| 客户目的 | MCP 页面入口 | CLI 页面入口 |
| --- | --- | --- |
| 查看全部商品或由客户选择 | `open_sms_service_onboarding(product="all")` | `service-wizard --product all --display host` |
| 开通国内短信 | `open_sms_service_onboarding(product="sms")`（默认） | `service-wizard --product sms --display host` |
| 开通国际及港澳台短信 | `open_sms_service_onboarding(product="sms_intl")` | `service-wizard --product sms_intl --display host` |

总览只展示国内短信和国际及港澳台短信，客户可同页勾选一个或两个商品，阅读并同意协议后直接开通，不跳转。
协议随勾选动态更新：公共协议只展示一次，再加所选商品的专属 SLA；选择变化清除旧同意并重新预览。
提交前校验原账号及整个选择集合，先逐商品签署全部对应协议，再开通本次需要开通的商品。
已开通但协议更新的商品仅重签，不再次开通；结果逐商品回查，部分失败或结果未知不得整体报成功。
已开通可用不重复开通；欠费、关停、处理中或待核实状态不提供普通开通提交。
页面不展示计费信息。国际协议及任务恢复见 [国际服务开通](overseas/service-onboarding.md)。

## 表单

展示方式按 [表单展示](form-display.md) 选择。MCP 使用 `open_sms_service_onboarding`，
通过 `ensure_sms_service_onboarding_visible` 确认展示，完成后用
`get_sms_service_onboarding_result` 读取结果；CLI 入口为 `service-wizard --display host`。

页面展示国内短信的当前协议，由客户阅读并确认。首次开通先签协议再开通服务；
服务已开通且协议更新时，仅展示并签署待更新协议。提交后用 `service-status` 核实结果。

## 会话回退与控制台

网页不可用或客户明确选择会话时，用 `service-preview` 展示账号、商品与当前协议。
客户明确同意协议并确认开通或重签后，执行：

```text
service-submit --preview-digest <当前摘要> --authorization-digest <客户确认的摘要>
```

参数和身份由脚本重新核对；结果待核实时，按请求编号和 `service-status` 查询。
协议使用安装包当前环境的官方目录，不混用国内与国际专属协议。

接口未发布或权限受限时，通过 `runtime-info` 的 `console_url` 进入官方控制台办理。
完成后查询服务状态，恢复客户原来的短信任务。

官方依据：[快速入门](https://www.volcengine.com/docs/6361/1840927)、
[企业实名认证](https://www.volcengine.com/docs/6261/64935)、[国内短信计费](https://www.volcengine.com/docs/6361/67320)。
