# Confirmed message template operations

Use a [private form](forms.md) for ordinary customer input. Native JSON requests are also supported:

```bash
python3 -E -B <skill-directory>/scripts/messaging_cli.py --profile <profile> operation-preview --action ApplyChannelTemplate --params-file <file>
python3 -E -B <skill-directory>/scripts/messaging_cli.py --profile <profile> operation-submit --action ApplyChannelTemplate --params-file <same-file> --confirmation <id>
```

Inspect the private preview, obtain explicit confirmation and submit the same ID. The preview binds
the account, environment, API version, parameters and current resource state. After acceptance,
check the returned verification/read action. An application is not approval. An unavailable readback
does not authorize another write.

SMS applications use `subAccount`, `area=overseas`, `category=SMS`, `templateName`, `content` and
`channelType=I18N_OTP` or `I18N_MKT`. Optional `openId`, `shortUrlConfig` and `signature` belong inside
`sms`; `desc`, `callbackUrl` and `bind` remain top-level fields. Do not send WhatsApp fields or a caller
override. Unresolved applications prepared before the Action migration still block resubmission.
SMS template changes require a new application.

WhatsApp authentication fixed template creation supports both the private form and native JSON,
using `category=WA`, `channelType=I18N_WA_AUTH`, `languages` and `whatsapp.templateType=1`.
See [WhatsApp templates](whatsapp.md) for the exact structure. WABA membership, language availability
and template name are checked before preparation and again before submission.
Marketing/utility custom templates use `I18N_WA_MKT`/`I18N_WA_UTILITY` and `whatsapp.templateType=2`.
Marketing carousel templates use `I18N_WA_MKT` and `whatsapp.templateType=3`; each language's
`carouselSettings` holds shared media/button types and independent cards. The same preview,
resource rechecks and single-submission confirmation rules apply.
WhatsApp edits use `EditChannelTemplate` with the same native WA payload plus `id` (positive integer)
and `templateId` (string). Only current rejected templates (list status 2) can be edited.
Load `GetChannelTemplateDetail {subAccount,category:WA,id}` first. Match its name, category,
WABA, template type and IDs; only languages and content can change. Both native requests and forms
query `GetChannelTemplateList {subAccount,area:overseas,category:WA,templateId}` and match exactly
one record `id` before opening, preview and submission. Detail need not contain top-level `status`;
never infer review status from `whatsapp.templateStatus` or from a form refusal. Missing, ambiguous
or unreadable review state means unverified, not non-rejected. Recheck authoritative detail, group
membership and languages before preview and submission. Detail hydration projects only
`wabaId`, `templateType` and `templateContent` into writable `whatsapp`; read-only fields remain
in the full detail snapshot. Native writes still reject unsupported fields.
The existing name skips creation's duplicate-name check. Confirmation binds the complete detail
snapshot; concurrent changes invalidate it. Old edit confirmations do not restore unsupported contracts.
An omitted, null or empty Result requires a nonblank string RequestId; missing acknowledgement
evidence marks the outcome unknown and blocks retry. No new applyId is required. Read back the same
detail ID after acceptance. Unsupported template types remain blocked locally.

Message groups are read-only; service callback settings are outside this release. For confirmed
batch-task start/cancellation operations, see [Batch sending](batch.md).
