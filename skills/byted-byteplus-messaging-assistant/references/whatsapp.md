# WhatsApp templates

## View an existing template

Use this flow when the customer asks to view, inspect or separately preview a saved template:

1. Resolve the known message group using `GetSubAccountListForAgent` and `subAccountName`.
   If several groups match, let the customer choose by name and ID.
2. Call `GetChannelTemplateList` with `subAccount`, `area=overseas`, `category=WA` and the known
   `name` or `templateId`. Do not restrict viewing to rejected templates.
   List matching names, record IDs and review states; ask for one selection when ambiguous.
   Permission failures are not empty results. The list is capped at 1000 and has no total.
3. Save only the selected group's `subAccount` and numeric record `id` in a private selection file.
   The API record `id` is different from the business `templateId`; never substitute the latter.
4. Open the independent viewer and present its exact `PRIVATE_FORM_READY` URL.
   Keep the process running while the customer inspects the page.
5. The customer can switch template languages, inspect media and all buttons, navigate carousel
   cards, or close the viewer. Closing returns `status=closed` and changes no template.

```json
{"subAccount": "selected-message-group", "id": 41}
```

```bash
python3 -E -B <skill-directory>/scripts/messaging_cli.py --profile <profile> form --kind whatsapp-template-view --prefill-file <selection-file> --locale en --display host
```

The viewer calls `GetChannelTemplateDetail` and verifies the returned identity before opening.
It shows saved name, record ID, template ID, group ID, WABA ID, category and type.
The detail endpoint does not provide review status, so the viewer omits that field.
Use the template list to verify the current review state. All review states can be viewed.
Authentication fixed, marketing/utility custom and marketing carousel previews reuse the creation
page's rendering, including saved variable examples and media handles. Template languages remain
independent of the English/Chinese interface selector. Customer content is never translated.

Viewing does not apply creation/edit validation or fill missing language content with defaults.
Missing or unsupported detail content prevents opening. Media URL failures show an unavailable
notice while keeping text readable. Fixed copy and verification codes remain illustrative, as in
the main console; actual fixed text comes from Meta in the template language.
Full text and media URLs stay in the private page. No uploads, resource changes, preparations,
submissions or write-confirmation records are permitted through the viewer's HTTP routes.
The page is a snapshot from opening; reopen it for the latest detail.

If the customer subsequently asks to edit, check the current review state and open the separate
editing flow below only for rejected templates. Never turn a viewing request into an edit operation.

## Create a template

Prefill choices already expressed by the customer. A promotion maps to `I18N_WA_MKT`; known template
language, header type and button text belong in the draft before opening the form. Query resource
names to resolve known groups and WABAs. Leave unknown resources, copy, media and URLs blank for
the customer instead of inventing them or sending a checklist of fields to fill manually.

The agent can create this partial draft for "English, a picture, and a Shop now button":

```json
{
  "channelType": "I18N_WA_MKT",
  "languages": ["en"],
  "whatsapp": {
    "templateContent": {
      "en": {
        "header": {"type": "image"},
        "buttonTypeOrder": ["CALL_TO_ACTION"],
        "buttons": {"CALL_TO_ACTION": [
          {"type": "url", "buttonText": "Shop now", "urlType": "static", "url": ""}
        ]}
      }
    }
  }
}
```

Save it locally and pass `--prefill-file <draft-file>` to the command below. The form fills only
structural defaults such as the custom template type; it does not create a body, media or destination
URL. Application validation still requires the missing business values before submission.

Open the self-contained private form with the customer's bp profile:

```bash
python3 -E -B <skill-directory>/scripts/messaging_cli.py --profile <profile> form --kind whatsapp-template-create --prefill-file <draft-file> --locale en --display host
```

Use `--locale zh-CN` for a Chinese interface. Both interface languages are available on the page.
Template languages come from the backend's language inventory and are independent of the interface.
Do not translate template names, resource names or customer-entered button text.

This iteration supports `I18N_WA_AUTH` with fixed template type `1`, and `I18N_WA_MKT` /
`I18N_WA_UTILITY` with custom template type `2`, and `I18N_WA_MKT` with carousel template type `3`.
The single page contains
message-group and WABA selectors, template name, template languages, a content editor and live preview.
Only a sole WABA is selected automatically. Changing message group clears the previous WABA.
Each language stores its own settings; there is no cross-language consistency requirement.
Removing a language requires confirmation and deletes only its configuration.

Template names use lowercase letters, digits and underscores, up to 256 characters.
Blur checks name availability using the console's native duplicate-name action. Errors preserve
the upstream code and request ID; permission or registration failures are not reported as duplicates.
Preparation and submission repeat that check, verify WABA membership in the selected group, and
verify every selected language against the current inventory. Failed resource reads offer retry
and block preparation rather than presenting an empty inventory as a successful read.

Meta defines the message body. Each language can include security advice (enabled by default),
an optional expiration time (integer 1–90 minutes, default 1 when enabled), and an OTP copy button.
The button uses `type=otp`, `otpType=copy_code`; text defaults to `Copy Code` and is required,
up to 25 UTF-16 code units. Entered text is preserved, including whitespace.
Preview uses example code `123456` and the main console's illustrative English fixed copy.
Actual fixed copy is generated by Meta in the template language.

Submission validates all languages, highlights invalid language tabs and opens an Arco confirmation
modal. Cancelling returns to editing. Interface language may change while confirming without changing
the prepared request. Confirm submits the exact prepared request once. A successful application
is not approval; readback failure does not authorize another submission. Unknown outcomes terminate
the form and require checking the original application.

The native application has this structure (business identifiers below are examples):

```json
{
  "subAccount": "message-group-id",
  "area": "overseas",
  "category": "WA",
  "channelType": "I18N_WA_AUTH",
  "templateName": "login_code",
  "languages": ["en"],
  "whatsapp": {
    "wabaId": "waba-id",
    "templateType": 1,
    "templateContent": {
      "en": {
        "body": {"addSecurityRecommendation": true},
        "footer": {"codeExpirationMinutes": 5},
        "buttonTypeOrder": ["OTP"],
        "buttons": {
          "OTP": [{"type": "otp", "otpType": "copy_code", "buttonText": "Copy Code"}]
        }
      }
    }
  }
}
```

The form prefill accepts those native fields. Omit `footer` when expiration is disabled.
Never submit arbitrary fixed message content, SMS fields or hidden settings from other template types.
Rejected templates can be edited through the detail-backed flow below.

## Custom templates

Select Marketing or Utility on the same page. Switching between fixed and custom templates requires
confirmation before resetting content in all languages. Switching to Utility preserves custom text
and confirms removal of coupon buttons when present.
Each language has its own header, body, variable examples, footer and buttons.

Omit the header for none. Text headers accept up to 60 UTF-16 code units with variables counted
as one character, and at most one variable occurrence. The required body accepts up to 1024 units
and ten distinct variables. Variables use `{{1}}`, `{{2}}`, etc., consecutively from 1, with
nonempty examples in numeric order in `header.example.headerText` / `body.example.bodyText`.
The editor derives variables from the entered text, avoiding a second variable declaration store.
Open Add variable to manage variables in a shared header/body popover: select a variable to reuse it,
use its delete icon to remove it, or select New variable to insert at the cursor.
At the variable limit, adding is hidden but existing variables remain available for removal.
Header variables cannot be reused because only one occurrence is allowed.
Explicit Delete variable confirms removal
of all occurrences and its example, and renumbers later variables and examples together.
Raw typing remains unchanged and nonconsecutive variables are validation errors.
Body formatting tools wrap the selection with WhatsApp bold, italic, strikethrough or monospace
markers. The native emoji picker inserts Unicode characters. Preview parses formatting with Marked
and renders safe React nodes; raw HTML and embedded links/images remain text.
An optional footer accepts up to 60 units and no variables. Customer text is preserved unchanged.
The body shows the main console's nonblocking density warning when the whitespace-separated
word count after removing variables is less than three times the variable occurrence count.
Repeated variables count separately for this warning; Chinese text uses the same whitespace
counting as the console, not character count. Errors take precedence over the warning.

Image, video and document headers upload JPG/PNG, MP4 and PDF respectively, up to 8 MB.
The private authenticated route validates file signatures and uploads the exact binary bytes
through signed `UploadFile`. Credentials remain server-side. The native `Result.file` value is
passed unchanged as scalar `header.example.headerHandle`. A private read-only route calls
`GetFilePublicTosURL {fileName}` with that unchanged handle. It accepts only HTTP/HTTPS URLs from the
backend, displays images/videos and offers a document link. It does not embed PDFs or fetch media
server-side. Stale responses are discarded, and preview failure never blocks template submission.
Media URLs remain private form data and are omitted from generic query output.
Selecting/uploading a file authorizes that media upload; application submission still requires
the separate confirmation modal. No automatic retry is made on upload or submission.

Buttons use `buttons.CALL_TO_ACTION` / `buttons.QUICK_REPLY` and explicit `buttonTypeOrder`.
The first added category determines category order; buttons remain grouped. Up to ten total
buttons are allowed: two `url`, one `phone_number`, one marketing-only `copy_code`, and quick replies.
Texts are required, unique within a language and up to 25 units. Phone numbers contain digits with
an optional leading plus. Coupon codes are required, up to 15 units; the initial fixed button
label uses the current interface locale and is never translated after creation.
URL buttons use `urlType=static|dynamic`, a HTTP/HTTPS base `url` up to 2000 units and, for
dynamic URLs, one full example URL in `example.buttonHandle`. The `{{1}}` suffix is displayed
separately, matching the main console; it is not appended to the submitted `url`.
Preview shows the first two buttons and a centered, full-width See all options row when more
are configured. This illustrative client label remains English as in the main console;
the all-buttons modal follows the page interface locale.

A custom language content example:

```json
{
  "header": {"type": "text", "content": "Order update", "example": {"headerText": []}},
  "body": {"content": "Hello {{1}}, order {{2}} is ready.", "example": {"bodyText": ["Alex", "A123"]}},
  "footer": {"content": "Thank you"},
  "buttonTypeOrder": ["CALL_TO_ACTION", "QUICK_REPLY"],
  "buttons": {
    "CALL_TO_ACTION": [{"type": "url", "buttonText": "View order", "urlType": "dynamic",
      "url": "https://example.com/orders/", "example": {"buttonHandle": ["https://example.com/orders/A123"]}}],
    "QUICK_REPLY": [{"type": "quick_reply", "buttonText": "Received"}]
  }
}
```

## Carousel templates

Select Marketing, then Carousel template. Switching template type or selecting a category that
does not support carousel requires confirmation before clearing content in all languages.
Only Marketing accepts `templateType=3`.

Each language uses `body` and `carouselSettings` only. The main body accepts 1024 UTF-16 units
and ten sequential variables, with the same formatting tools and nonblocking density warning
as custom templates. Each language starts with one card and allows up to ten, matching the main
console. The last card cannot be deleted. Adding a card initializes the shared media type and
button structure while leaving the card's content empty.

`carouselSettings.headerSetting` contains `{type: "image"}` or `{type: "video"}`.
Every card uses the same type in `header.type`; its uploaded handle is a one-element array
in `header.example.headerHandle`. Uploads reuse the existing signed binary route and freeze editing
until completion. The result is written only if the original language and card still exist.
Changing shared media type confirms clearing every card's media while preserving text and buttons.

`carouselSettings.buttonSettings` is a list of up to two `{type}` objects, allowing `url`,
`phone_number` and `quick_reply`, including two phone buttons. Coupon buttons are excluded.
The shared settings follow native button category order. Every card has matching grouped `buttons`
and `buttonTypeOrder`, with independent button text, phone number, URL type, URL and example.
Duplicate button labels are allowed on carousel cards, matching the main console.
Removing a shared button confirms deletion of its corresponding content from all cards.
Every card in every selected language requires at least one button before creating or editing a
template. Pages give immediate feedback; private-form preparation and native CLI preparation/submission
enforce the same submission rule. Previously issued confirmations cannot bypass the current rule.
Saved templates without buttons can still be viewed and opened for editing, with live draft previews;
add buttons before preparing a submission. Native structure validation and detail hydration remain
separate from submission checks and preserve empty/omitted `buttonSettings` and card buttons.
Platform acceptance and approval are determined by BytePlus/Meta; report any returned rejection reason.
Saved details may represent no shared buttons with `buttonSettings: null`. The edit loader
converts only that explicit null to an empty list in its writable copy, preserving the original
detail for concurrent-change checks and read-only viewing. Native writes still require a list or
an omitted field; malformed shared settings or cards with mismatched buttons remain invalid.

Each card's required `body` accepts 160 UTF-16 units and twenty sequential variables with nonempty
`body.example.bodyText` examples. Variables count as one unit. Card bodies provide variable management
without formatting/emoji tools or the density warning. Cards have no footer or text/document header.
Deleting a card confirms removing its content and media. Different languages can have different
card counts, media types, variables and button structures.

Preview displays the main body above horizontally scrollable cards, with image/video media,
example-substituted text and buttons. Arrow controls navigate the cards. Media preview reads extract
the scalar handle from the array; failed preview reads do not block application submission.
Application confirmation binds the complete original native structure, including all languages,
cards, examples and array media handles.

A carousel language content example:

```json
{
  "body": {"content": "Explore our offers", "example": {"bodyText": []}},
  "carouselSettings": {
    "headerSetting": {"type": "image"},
    "buttonSettings": [{"type": "quick_reply"}],
    "cards": [{
      "header": {"type": "image", "example": {"headerHandle": ["uploaded-handle"]}},
      "body": {"content": "Hello {{1}}", "example": {"bodyText": ["Alex"]}},
      "buttonTypeOrder": ["QUICK_REPLY"],
      "buttons": {"QUICK_REPLY": [{"type": "quick_reply", "buttonText": "Interested"}]}
    }]
  }
}
```

## Edit a rejected template

Query the selected message group's WA templates by name and resolve one existing `id`.
Only templates with current list `status=2` (rejected) can be edited, matching the main frontend.
The form rechecks `GetChannelTemplateList` filtered by the detail's `templateId` and exactly matches
one record `id` at opening, preview and submission. Detail has no required top-level `status`.
Missing, ambiguous or unreadable list status means unverified; form refusal alone never proves
that a template is not rejected. Do not interpret read-only `whatsapp.templateStatus` as this status.
Keep template detail private. Open the same editor with a selection file containing only:

```json
{"subAccount": "selected-message-group", "id": 41}
```

```bash
python3 -E -B <skill-directory>/scripts/messaging_cli.py --profile <profile> form --kind whatsapp-template-edit --prefill-file <selection-file> --locale en --display host
```

The form calls `GetChannelTemplateDetail` before opening and loads its original languages and
`whatsapp.templateContent`. Group, name, channel category, WABA, template type, `id` and `templateId`
are immutable in both the UI and native operation boundary. Authentication, custom and marketing
carousel content use the existing editors, including independent languages and original media handles.
Missing/unsupported detail content fails closed; it is never replaced with a blank draft.
Only `wabaId`, `templateType` and `templateContent` are copied into writable `whatsapp`.
Preserve the complete original detail for stale checks; native writes still reject read-only fields.
For authentication details, remove only the shared DTO's empty body `content`/`example`, footer
`content` and OTP-button `example` from the writable copy. A security-advice boolean omitted by the
native display DTO means false. Keep the original snapshot unchanged. Nonempty legacy custom
content and unsupported buttons remain errors rather than being silently rewritten.

Review and confirm the modification separately. Submission uses `EditChannelTemplate` with the
native creation fields plus the existing `id` and `templateId`. Skip creation's duplicate-name check.
Detail changes while the form or preview is open require fresh review of the latest template.
An omitted, null or empty Result requires a nonblank string RequestId and no API error;
it needs no new application ID. Missing RequestId means an unknown outcome and blocks retry.
Query the template list to follow review and the same detail ID to inspect content;
acceptance does not establish approval. Unknown outcomes never authorize a retry.
See [Interface status](interface-status.md) for dated live-edit coverage and remaining verification gaps.

## Interface list

All business actions use service `volcSMS`, endpoint `sms.byteplusapi.com`, region `ap-singapore-1`
and version **2026-01-01**, with no older-version fallback.

| Action | Method | Use |
| --- | --- | --- |
| GetSubAccountListForAgent | POST | Search message groups using pageIndex, pageSize and optional subAccountName |
| GetSubAccountDetail | GET | Verify the selected group before preparation and submission |
| GetWabaAccountList | GET | List and verify WABAs using subAccount |
| GetTemplateLanguageList | GET | Fetch the available languageList using no parameters |
| CheckChannelTemplateLanguageDup | GET | Check category=WA, subAccount, wabaId and templateName |
| UploadFile | POST multipart | Upload header media using suffix=jpg/png/mp4/pdf; reuse existing binding |
| GetFilePublicTosURL | GET | Read the uploaded header media URL using fileName; preview only |
| ApplyChannelTemplate | POST | Submit the confirmed native authentication, custom or marketing carousel template |
| GetChannelTemplateDetail | GET | Hydrate/recheck an existing WA template using subAccount, category=WA and id |
| EditChannelTemplate | POST | Edit a rejected template using the original id and templateId; skips duplicate-name check |
| GetChannelTemplateList | GET | Verify review by templateId and exact record id; query by name for selection |

`CheckChannelTemplateLanguageDup` and `GetFilePublicTosURL` are newly bound for this flow on 2026-11-06.
The other seven actions reuse existing package bindings. Registration and live verification of
this creation flow are pending the user's confirmation. No business writes were made during local tests.
Carousel creation adds no actions or API versions and has offline verification only.
Authentication additionally uses STS `GetCallerIdentity / 2018-01-01`, separate from Messaging actions.
