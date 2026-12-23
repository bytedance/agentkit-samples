# Interface bindings and verification

The package targets existing BytePlus Messaging (`SmsAccount`, service `volcSMS`). The official `bp`
CLI supplies credentials; the BytePlus Python SDK signs requests without automatic business retries.
All **28 business actions use `2026-01-01`**. STS `GetCallerIdentity` remains `2018-01-01`.
There is no Action alias or fallback to an older API version.

Message-group queries use `GetSubAccountListForAgent` with native lower-camel-case parameters.
SMS records use `ListSmsSendLogForAgent` with the existing Agent request/response casing and filters.
See [analytics](analytics.md) for actual backend filter limits; OpenTOP documentation fields are not
runtime parameter validation. Single SMS uses native `SendSms` and its `From` Sender ID field.
International batch operations retain their native interfaces and server-side scheduling.

Applications use `ApplyChannelTemplate` for SMS, WhatsApp authentication fixed, marketing/utility
custom or marketing carousel templates.
Template lists support SMS and WhatsApp; detail queries remain WhatsApp-only. `EditChannelTemplate`
is bound for confirmed edits of rejected WA templates. Existing OpenTOP registrations are unchanged.
`ListAllSmsProduct` supplies account and product activation state. Sender ID is customer input;
the Skill does not query a sender inventory. No backend changes are required.

## Scope

Message groups are read-only. Service callback settings, frequency controls, volume thresholds,
blocklists, configuration writes and data exports are excluded. Supported writes are SMS and
WhatsApp authentication fixed, marketing/utility custom and marketing carousel template applications,
template edits for those same rejected WA types, header media uploads, confirmed single SMS and native batch operations.
Confirmed service activation is also supported; product purchase remains customer-operated on the official site.

## Verification boundaries

WA editing follows the main frontend's detail hydration and EditChannelTemplate POST payload,
including its list status=2 entry restriction. The form queries by templateId and exactly matches
the record id at opening, preview and submission; detail top-level status is not required.
Read-only whatsapp.templateStatus stays in the original snapshot and never enters the write payload.
Missing or ambiguous list status is unverified, not evidence of a non-rejected template.
The package binds this action at 2026-01-01,
rechecks immutable settings and full detail snapshots, skips creation's name check and reads back
the original ID. Empty acknowledgements require a nonblank string RequestId; missing evidence blocks
retry as an unknown outcome. On 2026-11-11, a confirmed edit of a rejected custom template was
accepted and read back under the original ID. The response was pending review, not approval.
A separate rejected carousel template was edited once, read back under its original ID and then
approved. A rejected authentication template was edited once and read back with only the confirmed
OTP-button label changed. It was pending review at the last check; acceptance is not approval.

The authentication edit loader now accepts empty display-only fields in native details while
preserving the original snapshot. A production detail replay matched the original writable
application, and a real rejected authentication template loaded into the form service. Regression
tests cover hydration, preserved values, stale-detail checks and strict direct-write validation.
The authenticated form service opened successfully; the refreshed page was not visually rechecked
because browser control was unavailable during that check.

Confirmed service activation uses POST `ActivateSmsProductInOneStep / 2026-01-01`, then returns
the official common-buy destination. First activation uses `product=[]`; adding an allowed
unopened/unsubscribed SMS or WhatsApp product uses a one-element array. Empty overseas acknowledgement
requires a RequestId and no API error; order failures prevent purchase navigation. Service readiness
is checked after customer-operated purchase. This binding and flow have offline verification only;
registration and live activation responses remain unverified. On 2026-11-11, service status and
the already-open activation guard were verified on an existing account; this does not cover first
activation or purchase. See [Service onboarding](onboarding.md).

All seven actions used by authentication template creation target `2026-01-01`.
On 2026-11-11, one authentication, one text marketing, one image marketing and one two-card carousel
template were created on a test WABA and later read back as approved. The rejected carousel edit
also reached approved status. This verifies application, editing and review results, not WhatsApp
message delivery. An earlier test WABA lacked permission to create templates; that rejection was
kept distinct from API acceptance and the successful tests on the second WABA.
See [WhatsApp templates](whatsapp.md) for the complete interface list.

Custom templates additionally reuse `UploadFile` for JPG/PNG/MP4/PDF header media at `2026-01-01`.
The existing CSV multipart path now signs arbitrary binary bytes without UTF-8 conversion.
Media preview uses GET `GetFilePublicTosURL {fileName}` at `2026-01-01`. On 2026-11-11, one synthetic
JPG, PNG, MP4 and PDF were each uploaded successfully, and all four preview URLs were returned.
JPG/PNG images rendered, the one-second MP4 loaded, and PDF exposed an HTTPS document link.
Image template and carousel approval were verified separately. Video/PDF template applications
still lack a production submission test.
Carousel creation reuses all nine creation/media bindings with no new actions or version changes.
Offline verification covers independent languages, shared card structure, media arrays, card/variable
limits, private uploads and unchanged confirmation/replay behavior. The production two-card image
carousel was created and approved; a rejected single-card carousel was edited and approved.

The CreateTask page adds GET `CheckForeignPhoneNum {phoneNum}` and
`GetSmsSendLogDetail {MessageID}` at version 2026-01-01. Both returned successful production
responses on 2026-11-11. The number check used a synthetic test number; the historical message ID
returned an empty detail, so the current page's populated receipt display still needs a fresh test.

`GetSmsMsgCount / 2026-01-01` was live-verified on 2026-11-11. This read-only POST action returned
the native length and segment count for synthetic content. The form preserves these native values;
they are not a billing estimate after variable substitution.

On 2026-11-11, all 20 declared read actions returned successfully, including media URL lookup and
the native CSV input example. Empty records or statistics do not establish successful delivery or zero traffic.
The production candidate was installed in WorkBuddy; a fresh chat installed SDK dependencies,
verified the account, opened the private WhatsApp form and loaded group/WABA choices. The preview
was cancelled without submission. This verifies local installation, not marketplace publication.

The same session exposed temporary credentials retained for the lifetime of a form. The fix follows
the domestic Skill's request-time credential resolution and stable-identity checks. Regression tests
cover credential rotation, changed identity, failed refresh and failed STS checks. A test process
forced one SDK cache expiry, then performed a real official refresh, STS verification and read-only
production query with changed credentials and the same identity. No server expiry setting changed.

As of 2026-11-04, production `UploadFile / 2026-01-01` was live-verified using the packaged Skill.
A one-recipient scheduled batch was uploaded, created, started and cancelled; the same task was
read back as status 7. The previous immediate-batch attempt failed before task creation and was not
retried. This verifies scheduling and cancellation, not message delivery.
All 15 read actions returned successfully. SMS template creation was accepted and read back.
The test SMS was accepted but blocked by an account destination restriction. Earlier WhatsApp-write
tests describe a previous candidate. Invalid carousel structure and carousel categories other than
Marketing remain rejected locally before any API request.
API registration, account permissions, business outcomes and delivery remain separate facts.
Current release evidence must identify the tested version, account, request IDs and supported flows.
A valid package and offline tests do not establish target-host installation or marketplace listing.

Recipient files use the console-native `UploadFile` action, followed by `SetBatchTask` and
`ConsentBatchTask`. The legacy `GetUploadTosURL`/TOS PUT flow is not a batch upload fallback.
The production package does not use BOE routes or credentials.
