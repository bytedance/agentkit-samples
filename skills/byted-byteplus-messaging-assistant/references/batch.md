# Immediate and scheduled SMS batches

Use the approved international marketing template in the selected message group. OTP and WhatsApp
batch sending are outside the current console's scope. The customer supplies the sender ID and task name.
The agent can prefill the form; the recipient file stays private.

First download the current server CSV example:

```bash
python3 -E -B <skill-directory>/scripts/messaging_cli.py --profile <profile> batch-template --sub-account <group> --template-id <template> --output <new-private-csv>
```

Keep its exact header names and order. UTF-8 CSV and XLSX, up to 50 MB and one million rows, are supported.
Each row requires an E.164 number including its country code. Variables are taken from the current
server example. CSV bytes are uploaded unchanged; XLSX is converted locally to UTF-8 CSV before
preview and submission. The server owns deduplication.
XLSX requires one worksheet and literal values, without formulas or Excel errors. Keep phone numbers
as text including `+`; headers and text variables are preserved exactly. Numeric variable cells use
their stored numeric value, without Excel display formatting. Expanded XLSX content is limited to
256 MB and converted CSV to 50 MB. Legacy `.xls` files are unsupported.

A request file contains `subAccount`, `name`, `sid`, `templateId`, `scheduled`, and `sendTime`.
Immediate sends require `scheduled=false` and `sendTime=0`. Scheduled sends require `scheduled=true`
and a future Unix-second timestamp or ISO 8601 timestamp with an explicit offset, within 30 days.
The private preview shows the equivalent UTC time. The session does not run the schedule itself.

Prefer `form --kind batch-send --prefill-file <request-file> --display host|browser`.
The form provides Send now / Schedule for later choices and a date/time picker. Customers choose
calendar values rather than typing timestamps. The UTC offset is chosen explicitly
(-12 through +12, default UTC); the submitted instant is explicit UTC.
Changing offset preserves that instant. Switching to Send now ignores the
inactive date field. Prefilled timestamps or offset-aware ISO values retain their exact instant.
For local-file workflows:

```bash
python3 -E -B <skill-directory>/scripts/messaging_cli.py --profile <profile> batch-preview --request-file <request> --recipients-file <csv-or-xlsx>
python3 -E -B <skill-directory>/scripts/messaging_cli.py --profile <profile> batch-submit --request-file <same-request> --recipients-file <same-csv-or-xlsx> --confirmation <id>
```

Preview performs reads and local validation only. After confirmation, `UploadFile` uploads the
reviewed CSV bytes (original CSV or locally converted XLSX) as a multipart file. Its returned file identifier is passed unchanged to
`SetBatchTask`; the created task ID is persisted before `ConsentBatchTask` starts that same task. Unknown outcomes block new tasks and automatic retries.

If launch is explicitly rejected, the result is `created_not_started`. Inspect/fix the original task
and prepare ConsentBatchTask with `{subAccount,taskId}`; never create another one automatically.
If the outcome is unknown, use `confirmation-status --confirmation <id>` to recover any known task ID.

GetBatchTaskDetail and GetBatchTaskList report actual execution. State 2 is validated, 3 consented,
6 done, 7 cancelled, and 8 failed. Task completion is not delivery confirmation.
After a successful launch, query `GetBatchTaskDetail` for the returned task ID and selected group.
Report the observation time and the task's current state. Show native counts only when present;
`totalCount` counts recipient requests, while receipt counts refer to SMS segments. `failCount`
can include missing receipts and must not be presented entirely as confirmed delivery failures.
For a scheduled task, report its pending state and exact time; query again when the customer follows up.
To cancel, preview/confirm DeleteBatchTask with `{subAccount,taskId}`, then check the same task.
Cancellation requires a current state from 1 through 5 and a sending time more than one minute ahead,
using the native sendTimeStamp field. An immediate task whose sending time has arrived cannot be
cancelled through this flow. The service remains authoritative.
`cancel --confirmation <id>` only cancels an unsubmitted local preview.

The Arco page supports CSV template download and CSV/XLSX upload; recipient entry is file-only.
Task and test SMS have separate secondary confirmation modals. The task confirmation displays the
uploaded file name and the validated recipient and duplicate counts.
Test variables update the phone preview and GetSmsMsgCount estimate. CheckForeignPhoneNum and
GetSmsSendLogDetail use version 2026-01-01. See [Interface status](interface-status.md) for dated
verification coverage. Test sending uses native SendSms and never starts a batch task.
