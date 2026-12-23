# Private forms

Run forms in a persistent foreground process and retain its process/session handle:

```bash
python3 -E -B "<skill-directory>/scripts/messaging_cli.py" --profile <profile> form --kind <kind> --prefill-file <local-json> --display host
```

Add `--locale en` to open an English page, or `--locale zh-CN` for Chinese. Omitted locales use
English; unsupported locales use Chinese. The page language selector preserves entered values, recipient files,
scheduled instants, previews and customer confirmation. Locale is presentation metadata, never
a business parameter or confirmation input. Only page copy is localized; CLI output and original
downstream diagnostics retain their existing language.
See [Page localization](localization.md) for interface-language behavior.

The six available forms are `sms-template-create`, `whatsapp-template-create`, `whatsapp-template-edit`,
`whatsapp-template-view`, `sms-send` and `batch-send`.
WhatsApp viewing starts with `{subAccount,id}` and reads saved detail for any review state.
It displays the template identity and per-language preview without editors, uploads or submission.
Review status comes from the template list and is not displayed in this viewer.
Closing returns `status=closed`; no business operation or confirmation record is created.
The local server permits only state, heartbeat, media URL reads and close for this viewer.
WhatsApp creation supports authentication fixed, marketing/utility custom and marketing carousel templates.
WhatsApp editing starts with `{subAccount,id}` and loads the rejected template's authoritative detail.
Name, group, category, template type, WABA and native IDs stay fixed; languages and content remain editable.
Changed detail requires reopening the form. Editing reuses media upload and preview endpoints.
See [WhatsApp templates](whatsapp.md) for its fields, validation and interface list.

The `PRIVATE_FORM_READY` event contains a local capability URL. Open that exact URL in the host's
preview/browser; do not reconstruct it or expose its token elsewhere. `--display browser` opens
the system browser. Keep the process running until the customer finishes, then read its final result.
Use the host's support for long-running commands and retained sessions. Once `PRIVATE_FORM_READY`
arrives, present the page and let the customer continue; do not wait for process exit before replying.
A running form is waiting for interaction, not evidence of a failed request. If the host cannot
retain the process or display the page, report that limitation and offer a local draft through
[Local preparation](workflows.md#prepare-a-draft-without-signing-in). Do not restart the form repeatedly
or shorten its lifecycle to make an interactive operation appear complete.

Sign in with the selected bp profile before opening a form. Message groups and approved international
SMS templates are queried for selection by name. Batch sending shows marketing templates; single
SMS testing also shows OTP templates. Group changes reload template choices.
The SMS template page uses a single searchable message-group dropdown. Each option displays
the name and ID, and typing queries `subAccountName` after a short debounce. Reopening the dropdown
retries a failed query. The batch and single-SMS pages use the same dropdown interaction for groups and templates.
Permission errors are not empty inventories.
Sender ID remains customer input, as in the console; leave it blank when only a brand name is known. Prefill only declared writable parameters;
prefilled resources must still appear in the current choices.

The SMS template creation form uses bundled Arco Design components with Chinese and English labels.
It follows the console's CreateMessageTemplate/sms.view.tsx and sms.data.tsx field behavior.
Marketing SMS shows the platform short-link choice; enabling it reveals individual click statistics
and device access settings. Verification SMS hides and excludes short-link settings from submission.
Switching back to marketing restores the customer's choices. Native prefill reads sms.shortUrlConfig;
the form submits its edited shortUrlConfig through that same nested API field with console defaults.
Other prefilled native SMS fields remain intact.

Template name is required with a 50-character limit, alongside the existing 100-UTF-8-byte API limit.
Description is optional with a 300-character limit. Content is required; each ${variable} accepts only
English letters, digits and underscores, and ${volc_sms_url_token} is reserved. Whitespace warnings
never trim the content. The live preview displays the original text. The page calls read-only
`GetSmsMsgCount / 2026-01-01` with POST `{content}` after a 300 ms input debounce and displays the
server's length and SMS segment count. Empty content shows zero without a request. Changed inputs
cancel pending requests and discard stale responses. Missing or invalid counts and request failures
show an unavailable notice without blocking submission or inventing a local billing estimate.
Actual charges depend on the signature and variable substitution at sending time.
SMS submission validates the form, prepares the same request on the local service, and opens
an Arco confirmation modal. The page does not show an additional confirmation-details section
or checkbox. Confirm submits the prepared values once; cancelling the modal returns to editing.
The editor is locked while the modal is open. Changed values or resource queries require a new
preparation before another confirmation.

SMS and WhatsApp template submissions finish with a localized result card showing the template name
and message group, plus WhatsApp type and languages. Acceptance means submitted, not approved.
Review results are shown only for a unique readback list row with the exact returned `applyId`;
known list status 2 means rejected and 3 means approved. Unsupported or unverified status, and edit
detail readbacks, show "Review status not yet available". Technical details contain only available
application/template, request and confirmation IDs and error codes, collapsed by default with a copy
button. Unknown outcomes show a warning to query before retrying. Done closes the page when permitted,
otherwise tells the customer to close it and return to the assistant. These cards make no new requests;
review follow-up happens in the assistant conversation after the local form server has finished.

The batch page follows the console's CreateTask with General templates only; no template-type selector is shown. Sender ID and task
name are customer input. Download the selected template's CSV example before filling and uploading
it. Files stay on the local form server until confirmation; CSV retains its original bytes and XLSX
is converted locally to CSV. Files are
limited to 50 MB and one million rows. Exact header order and all variable values are validated.
Recipients are supplied only through CSV or XLSX upload. XLSX uses one worksheet with literal cell values;
phone numbers must be text in E.164 format. Formula cells and Excel errors are rejected.
Text variable values are preserved; numeric variable cells use their stored values without display formatting.
Expanded XLSX content is capped at 256 MB and converted CSV at 50 MB.

Batch forms offer Send now or Schedule for later. Scheduled sends use Arco DatePicker with an
explicit UTC offset selector (-12 through +12, default UTC). The display and Unix-second conversion
use that offset independently of the browser time zone. Changing offset preserves the selected
instant. Exact prefilled seconds remain intact. Send now hides the picker and submits sendTime=0.
The picker disables past dates and times, down to seconds, and values beyond 30 days.
Missing or expired values are checked again before preview and submission.

Test SMS has independent variable fields, phone preview, confirmation modal and lifecycle.
CheckForeignPhoneNum validates the destination before preparing a native SendSms preview.
Only test confirmation sends one SMS. GetSmsSendLogDetail queries the returned MessageID, with
manual refresh and send time/status, billable count and error fields. A test send never finishes
the batch form. Unknown test outcomes block repeat test sends in that form.

Preparation does not submit a business write. SMS, WhatsApp, batch and test SMS use separate confirmation
modals. Batch confirmation shows the uploaded file name, total rows, unique recipients and duplicate
rows. It does not expand the recipient list.
Submission requires the current prepared request
and explicit customer confirmation; changed fields or recipient files invalidate it.
Cancelling the form ends the current form session. Closing a read-only viewer ends only the viewing session.
Unknown submission outcomes remain terminal and require investigation.

The forms reuse the domestic skill's local_form.py transport, origin/token checks, bounded input,
heartbeat lifecycle and owner-private confirmation storage. Each package is self-contained.

## Single SMS testing

Use `form --kind sms-send` for one OTP or marketing test message. It reuses the SMS resource
selectors, variable fields, phone preview and confirmation modal without showing a task name,
recipient-file upload or schedule. Prefill known `subAccount`, `templateId`, `sid`, and any privately
supplied `testPhone` / `variables`. Missing values stay editable; the customer never needs to author
JSON. Confirmation submits native SendSms once and returns the message ID to the agent for receipt
queries. Unknown outcomes end the form and keep the existing no-retry confirmation record.
