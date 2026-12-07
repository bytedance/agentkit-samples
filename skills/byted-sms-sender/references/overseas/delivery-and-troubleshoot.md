# 国际/港澳台短信试发与查询排障

## 客户要求测试发送

收件号码采用 E.164 格式，包含国际区号。`00` 国际前缀会转换为 `+`，中国大陆号码（`+86`）走国内短信流程。

- 客户可用 `--from-sender` 指定已报备的 Sender ID，作为本次试发的 `From`。
- **火山国内站不支持国际群发任务（`SetBatchTask`）**；如客户询问国际大批量群发任务，如实说明当前仅支持单条/少量同步发送（单次最多 200 个号码），不支持创建国际群发任务。
- App 接入准备与参数交付见[接入清单](app-integration.md)。明确要求测试时再收取本次测试号码。

两步发送流程：
1. 调用预览，展示掩码收件人和渲染后的正文，保留本次确认摘要。
   ```text
   overseas-send-preview --sub-account <消息组ID> --template-id <模板ID> --mobile "+85291234567" --template-params '{"code":"123456"}' [--from-sender <SenderID>] [--signature <可选签名>]
   ```
2. 向客户展示预览摘要并取得明确确认后提交：
   ```text
   overseas-send-submit --sub-account <消息组ID> --template-id <模板ID> --mobile "+85291234567" --template-params '{"code":"123456"}' --preview-digest <摘要> --authorization-digest <客户确认摘要> [--from-sender <SenderID>] [--signature <可选签名>]
   ```
3. 提交后返回 `MessageID` 仅表示受理，不代表已送达；若响应丢失或超时，先按发送记录查询对账，禁止重复发送。

## 发送记录与回执

拿到发送返回的消息 ID 后，用共用命令查回执。已知发送时间时传覆盖该时刻的 Unix 秒时间窗。

```text
send-status --message-id <消息ID> [--sub-account <消息组ID>] [--from-time <起始秒>] [--to-time <截止秒>]
```

没有消息 ID 时，可通过 `ListSmsSendLogForAgent` 按消息组、模板、签名或收件号码在指定时间窗内分页核对。国际号码使用带区号的 E.164 格式。[发送记录参数](../delivery-contracts.md#发送日志与统计)

分页和 `Total` 沿用接口回包，可能包含国内与国际短信。按每条记录的 `ChannelType` 识别 `I18N_OTP` 和 `I18N_MKT`。明细接口不支持按国家或运营商筛选。只有部分页时，说明已核对的范围。

- 上行记录（MO）与发送记录离线导出不在当前支持范围。

## 发送统计分析（复用 `GetTotalSendCountStatV4ForAgent`）

国际/港澳台短信与国内短信共用同一个聚合统计接口 `GetTotalSendCountStatV4ForAgent`，通过 `api-read` 调用时**必须固定传 `"IsDomestic": 2`**（国内为 `1`，国际/港澳台为 `2`，不是 `0`）：

```json
{
  "StartTime": 1794844800,
  "EndTime": 1795449599,
  "IsDomestic": 2,
  "DateGroup": 1,
  "IsoCodeGroup": 1
}
```

- 可选筛选：`SmsAccount`、`Project`、`ChannelType`（`["I18N_OTP"]` / `["I18N_MKT"]`）、`IsoCode`（字符串数组）、`Carrier`（**单个运营商字符串**，不可传数组）、`TemplateId`、`StandardErrorCode`、`NotSplit`。
- 可选分组：`DateGroup`、`SmsAccountGroup`、`ChannelGroup`、`IsoCodeGroup`、`CarrierGroup`、`TemplateIdGroup`、`StandardErrorCodeGroup`（传 `1` 开启）。
- 只问提交量和成功回执时，以指定时段、`IsDomestic=2` 返回的 `TotalAllSendCount`、`TotalReceiptSuccessCount` 为准。字段齐全就答复，0 也是有效合计。扩展到国内、其他日期或单条明细须有客户提出的排查目标。
- 成功率口径、实时/离线粒度说明与国内统计保持一致（提交成功率=`TotalSendSuccessCount/TotalAllSendCount`，回执成功率=`TotalReceiptSuccessCount/TotalSendSuccessCount`）。
