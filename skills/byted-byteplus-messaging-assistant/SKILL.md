---
name: byted-byteplus-messaging-assistant
description: 无需登录即可准备国际短信和 WhatsApp 模板草稿，再通过 BytePlus 查询资源、申请模板、发送经确认的短信群发并查看结果。用于消息准备、服务开通、模板管理和送达查询。
license: Apache-2.0
metadata:
  version: 0.2.7
---

# BytePlus 国际消息助手

## 概述

帮助用户把业务需求转化为可预览确认的短信草稿、首次测试短信或定时营销群发。
首次使用时，按 `references/workflows.md` 的首次短信准备流程，
从发送目的和目标地区开始，先准备有用的草稿，再说明下一步。
用户无需了解 API 名称、账号配置名称或资源 ID。已有用户提出发送、查询或 WhatsApp 任务时，
直接处理；只有缺少前置条件时才补充开通指引。

撰写消息、规划营销活动或解释开通步骤不需要 BytePlus 账号、SDK、CLI 或网络访问。
先使用宿主助手的文件及预览工具交付私密本地草稿，
按 `references/workflows.md` 的免登录草稿准备流程执行。
查询真实账号数据和提交操作需要认证。本地草稿不代表模板已审核、任务已安排或账号配置已核实。

从用户目标出发，复用已提供的信息，只询问影响操作且尚未明确的选择。
查询消息组、模板和 WABA，让用户按名称选择，不要求用户先提供 ID。
任务中持续使用选定的账号配置和资源，把已知信息预填到私密表单。
Sender ID 必须由用户提供已注册的发送方名称；在用户提供前保持为空，
公司或品牌名称不能证明 Sender ID 已注册。相关术语在用到时再解释。
缺少发送方名称或其他条件时，按 `references/resources.md` 的
发送前置条件缺失指引给出具体下一步，并继续准备有用的草稿。
根据用户提供的业务事实建议消息文案；日期、优惠和链接仍需用户提供或确认。

六种表单均支持中文和英文，默认英文。使用 `form --locale zh-CN` 打开中文页面。
短信正文、模板语言和原始资源数据保持不变；界面语言不会自动翻译用户内容。

使用随 Skill 打包的 CLI：

```bash
python3 -E -B "<skill-directory>/scripts/messaging_cli.py" --help
```

调用 CLI 时，在子命令前用 `--platform <产品名>` 填写当前宿主，例如 WorkBuddy 中传 `--platform workbuddy`。
打开私密表单也沿用该参数。宿主不明确时填 `unknown`，不要按安装渠道或模型名猜测。

执行前，将 `<skill-directory>` 替换为已安装 Skill 的绝对路径，并替换示例中的所有占位值。
使用已安装依赖的同一 Python 环境。需要在线操作时，助手安装并验证缺失的官方 `bp` 和 SDK 工具，
使用用户选定的账号配置，通过 `auth-status` 核实账号；用户在官方页面完成设备授权。
配置受阻时说明原因，并继续有用的本地准备。认证失败不代表业务操作成功，不在聊天中索要凭证。
认证步骤见 `references/auth.md`。

完整任务先读取 `references/workflows.md`，再按需读取对应操作参考。
下列文件随 Skill 安装，路径是相对于 Skill 目录的本地文件路径；通过宿主文件工具读取。

| 用户目标 | 随包参考文件 |
| --- | --- |
| 无账号时准备文案或发送计划 | `references/workflows.md`（免登录草稿准备） |
| 安装工具、登录或处理凭证不可用 | `references/auth.md` |
| 准备首次短信或检查缺失条件 | `references/workflows.md`（首次短信准备） |
| 检查服务状态后开通短信或 WhatsApp | `references/onboarding.md` |
| 从收件人表格准备群发 | `references/batch.md` 和 `references/forms.md` |
| 申请短信模板并在审核通过后测试 | `references/operations.md` 和 `references/sending.md` |
| 查看、预览、创建或编辑 WhatsApp 验证、文字、多媒体或轮播模板 | `references/whatsapp.md` |
| 查询任务、回执或每周发送结果 | `references/analytics.md` 和 `references/batch.md` |
| 查找消息组、模板、WABA 或号码 | `references/resources.md` |
| 核对 API 绑定和验证覆盖范围 | `references/interface-status.md` |

测试短信使用 `form --kind sms-send`，在私密表单中收集号码和变量，无需用户编写 JSON。
WhatsApp 表单通过 `--prefill-file` 传入已知类别、语言、头部和按钮选择；
部分草稿示例见 `references/whatsapp.md`。
仅查看 WhatsApp 模板时，先通过只读查询确定消息组和模板，
再使用 `form --kind whatsapp-template-view`，只传入 `{subAccount,id}`。
选择有歧义时展示候选名称和 ID。查看请求只打开只读查看页。
查看页加载已保存详情，支持切换模板语言，不需要写操作确认。

号码、消息正文、变量值、回调 URL、收件人文件和凭证保存在私密本地文件或表单中，
对话只展示摘要。原生查询使用 `api-read`；
用户需要检查业务详情时，通过 `--private-output` 保存到本地。
本版本不支持数据导出，不创建或下载导出任务，不通过直接调用 bp 或 SDK 绕过打包的操作白名单；
使用限定范围的记录和统计查询。消息组只读。
服务回调设置、频控、发送量阈值和黑名单不在本版本范围内，需通过官方控制台设置。
支持的写操作为服务初始化、短信及 WhatsApp 模板申请、WhatsApp 模板编辑、
媒体上传和单条或批量短信发送。开通使用专用预览和提交命令，
用户在返回的官方页面完成购买及协议流程，之后查询 `service-status`。
账号初始化不代表产品已可用。

开通、模板申请、编辑和发送均需当前有效预览及用户明确确认。
在私密表单中选择媒体文件授权该文件上传，不代表已申请模板。
使用同一确认、同一请求及同一身份提交；后续查询复用返回的任务或资源 ID。
完整消息正文保留在私密预览中，对话摘要说明选定模板和操作，不复制正文或变量值。
结果未知时先核实，不发起新请求。部分操作完成后，
使用 `confirmation-status` 找回已知群发任务 ID。

提交后用返回的申请、消息或任务标识查询同一资源。
报告已确认状态、查询时间和下一步，区分已受理、审核、执行和送达。
结果待定或不可用时保持该状态，不重新提交。定时发送由 BytePlus 执行；
Skill 不承诺在对话结束后持续后台监控。

短信模板修改需要重新申请。WhatsApp 创建支持固定验证模板、
营销或服务类自定义模板，以及营销轮播模板；只读查看支持这些类型的全部审核状态。
重新打开查看页刷新状态或内容。只有当前审核状态为拒绝（2）时才支持编辑，
使用 `form --kind whatsapp-template-edit`，传入 `{subAccount,id}`；
表单加载权威详情，基础设置保持固定。
本版本不支持 WhatsApp 发送。WABA、号码开通和号码迁移使用用户在官方页面操作的流程。

使用 `runtime_environment.json` 中的显式绑定。全部 28 个业务操作使用 `2026-01-01`，
包括共用查询 `GetSubAccountListForAgent` 和 `ListSmsSendLogForAgent`。
STS 保持 `2018-01-01`。接口注册、账号权限和业务结果分别核实。
接口不可用时，不通过改变版本、端点或身份绕过限制。
