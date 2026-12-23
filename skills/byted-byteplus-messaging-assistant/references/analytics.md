# Sending records and statistics

Query native APIs using the exact account, group, channel, time interval, filters, and verified time zone
requested by the customer. Do not silently widen the window or reinterpret a failed query as zero traffic.
Resolve relative dates such as "last week" into explicit boundaries and the requested time zone.
For period comparisons, keep the group, channel, filters and metric definitions the same. Summaries
include the named scope, time window, native units and observation time; sending/receipt metrics do
not establish campaign conversion, revenue or billed cost.

SMS records use the same `ListSmsSendLogForAgent / 2026-01-01` action as the domestic Skill.
Send POST JSON with `FromTime`, `ToTime` (Unix seconds), `Page`, `PageSize`; optional filters are
`SubAccount`, `MessageId`, `Mobile`, `TemplateId` and `Signature`. Results preserve `List`/`Total`
and the native PascalCase record fields. The current backend wrapper does not forward task, status,
error-code or country filters; these fields are rejected rather than silently ignored. Use the
official console if the customer needs those filters.
Use the returned message ID for a test SMS. For campaign-level execution and aggregate counts,
query `GetBatchTaskDetail` with its group and task ID as described in [Batch sending](batch.md).
Records sharing a group, template and time window do not prove membership in that task.
When `SubAccount` or SMS statistics `SmsAccount` is supplied, the Skill verifies it against
`GetSubAccountDetail` under the current credentials. Use the ID returned by a resource query;
never retry a display name as an ID. A failed lookup remains an error, not an empty dataset.

WhatsApp records keep `GetWhatsappSendLog` with `fromTime`, `toTime`, `pageIndex`, `pageSize`
and `queryLogType=1` (outbound) or `2` (inbound).
Use `subAccount`, `mobile`, `fromNumber`, or `isoCodeFilter` to filter inbound records.
The `messageId`, `templateId`, `channelType`, and `status` filters apply to outbound records.
Public record queries do not request plaintext numbers and remove message bodies and private error text.
Use a private response file when the customer needs to inspect the current query's details.

`statistics --channel sms|whatsapp --params-file <file>` returns native metrics with requested_scope.
SMS uses GetTotalSendCountStat: StartTime, EndTime, TimeZone; optional SmsAccount/ChannelType/IsoCode/Signature.
WhatsApp uses GetWhatsappStatistic: fromTime, toTime, timeZone; optional subAccount/wabaId/isoCode/channelType.
When a query specifies `wabaId`, the Skill checks the current account's WABA bindings and requires
a match for the requested message group when one is supplied. This verifies the selected resource.
Report the requested scope alongside `scope_verification`, which reflects that the statistics
response leaves the filters applied by the server unverified.
Only Etc/GMT and Asia/Shanghai have verified server semantics. Legacy WhatsApp statistics can ignore
the requested time zone; preserve that limitation in the answer.

`statistics` and `api-read` mark an empty native statistics list with `data_status=empty_unverified`.
Report that the requested scope returned no statistics. Activity and the downstream query outcome
remain unverified. Keep `request_id` for investigation when the customer expects data.

Keep native units and denominators. Do not total SMS segments, WhatsApp messages, and conversations
together or infer a bill. Missing fields are unknown rather than zero. The SMS V6 SendSuccessRate is
ReceiptSuccessCount / SendSuccessCount. The current day excludes roughly the most recent ten minutes.
Record count and submitted segment count need not match.

Explain failures from recorded state, error codes, and receipts. Do not invent an internal root cause
when those fields do not establish one. Server export tasks and statistics-file export are not supported.
