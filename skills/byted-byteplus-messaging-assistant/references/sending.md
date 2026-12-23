# Send one international SMS

Choose an international SMS template record, message group, customer-supplied registered Sender ID, and one
E.164 recipient. Verify the current template and variables; do not append domestic signature brackets.
Resolve the exact template ID through `GetChannelTemplateList` with `category=SMS`. A capped,
malformed or ambiguous response cannot prepare a send. The console labels template records approved;
current send eligibility is still checked by the sending service.
Keep the full number, message body, and variable values in local files and the private preview.

For interactive test sending, open the private form:

```bash
python3 -E -B <skill-directory>/scripts/messaging_cli.py --profile <profile> form --kind sms-send --prefill-file <agent-prepared-json> --display host
```

The agent writes the optional prefill, using known `subAccount`, `templateId` and customer-supplied
`sid`. Optional `testPhone` and `variables` are used only when already supplied privately. Omit
unknown values. Customers choose templates by name and enter one mobile number and the template's
variable fields in the form; no spreadsheet or JSON authoring is needed. Both approved international
OTP and marketing templates are available. A brand name alone must not fill `sid`.

The phone preview updates as variables are entered. The confirmation modal reviews the exact
recipient, Sender ID and rendered message. Confirm submits one native `SendSms`, returns its ID
and ends the form. Query the receipt with the same ID afterward. An unknown outcome ends the form
without enabling another send; investigate its confirmation and original request instead.

For agent-managed local-file workflows, use `SendSms` with the native international request fields: SmsAccount, TemplateID, From,
PhoneNumbers, TemplateParam, and optionally Tag. Do not translate them to `SendSmsForAgent` fields.
The runtime uses `SendSms / 2026-01-01`.
TemplateParam is a JSON string containing string-valued variables. Variables must match the current
`${name}` placeholders exactly and must not themselves contain this template's placeholders.

```bash
python3 -E -B <skill-directory>/scripts/messaging_cli.py --profile <profile> sms-preview --request-file <private-json>
python3 -E -B <skill-directory>/scripts/messaging_cli.py --profile <profile> sms-submit --request-file <same-json> --confirmation <id>
```

Open the returned owner-only private preview. Obtain confirmation for that exact content and recipient,
then submit the same request and confirmation. A changed request, identity, API version, template,
or expired/cancelled confirmation requires another preview. Equivalent JSON formatting or tracking tags
do not justify a second SMS.

Return the message ID and acceptance state, then query ListSmsSendLogForAgent with MessageId, FromTime, ToTime, Page and PageSize.
API acceptance is not delivery. Unknown outcomes block resubmission. No automatic retry or resend is used.
