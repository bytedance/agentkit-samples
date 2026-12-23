# Customer workflows

Use these paths to complete the customer's task with the packaged commands. Keep the selected bp
profile, resource choices and private inputs through each step. Resolve names to current resources;
ask the customer to choose when matches are ambiguous. Prefill known values and preserve drafts
while an activation or template review is pending.

## Prepare a draft without signing in

For writing, planning and first-use preparation, deliver a useful local draft before requesting
account setup. No CLI command, dependency installation, network request or account check is needed.
Use the host's file tools and private preview to create a Markdown or HTML document in the task's
workspace. Keep personal data and full message content in that file, with owner-only permissions;
return its location and a short summary in the conversation. Use the customer's known facts and
mark missing facts visibly. Ask only for details needed to make the draft useful.
Keep the first deliverable short: proposed content or plan, unresolved inputs and the next step.
After opening the private preview, summarize it instead of repeating the complete message body in chat.
SMS variable names use ASCII letters, digits and underscores, such as `${offer_details}`; explanatory
labels may use the customer's language. Sample values must be identified as examples, not business facts.

| Request | Local deliverable |
| --- | --- |
| First SMS | Proposed message text, meaningful variables, destination and purpose, plus the next missing setup step. |
| Campaign from a recipient file | Proposed message and variable mapping, the supplied file name and an explicit planned time/time zone. Inspect the file with available local tools; if it cannot be read, say that recipient counts and columns remain unchecked. |
| WhatsApp template | Proposed category, name, language, body, variable examples, header/media choice and button text/target. Reuse supplied local media for a draft preview when available; missing media remains a placeholder, not an uploaded handle. |

Label the result as a local draft: not sent, submitted, approved or scheduled. Account availability,
message groups, WABAs, sender registration, destination permission and template approval remain
unverified until queried. Do not invent identifiers, recipient counts, resource availability or
prices. Explain that an online quote or official pricing is needed for costs. A local draft is not
a business submission preview and cannot authorize a later write.
The Skill can query message/segment counts, not prices or account balances. Sender registration,
marketing consent and destination permissions may require customer or console verification; do not
promise automated checks outside the supported actions. Avoid adding a generic compliance checklist
when the customer only asks for copy or a simple plan.

When the customer needs actual account resources, an application, or sending, continue with
[Authentication](auth.md), query current resources and carry the draft into the normal private form.
An already configured customer's concrete online request can go directly to that flow. For actual
statistics or saved-template queries, explain any access blocker; local examples are not query results.

## Prepare the first SMS

Example: "I want to text my overseas customers, but I have never used a messaging service."

For a broad first-use request, begin with the message purpose and destination country or region.
Reuse either when already supplied. When either is missing, ask for that business context before
resource discovery. Do not add Sender ID, message-group or CLI-profile questions to this opening;
guide those choices after the purpose and destination are known. Defer recipient files until needed.
An existing customer's specific query or send does not need this introduction.

Prepare the message and setup notes using [local preparation](#prepare-a-draft-without-signing-in).
If business facts are incomplete, use clear placeholders or one focused follow-up; do not make
sign-in a prerequisite for a useful first draft.

When the customer needs online resources or wants to continue to an application or test send,
install missing tools and check the selected account through [Authentication](auth.md). The agent
manages the local environment and profile label; the customer chooses the account and completes
official sign-in. Check `service-status --channel sms`, then query the relevant groups and templates.
If activation is needed, use [Service onboarding](onboarding.md), including a confirmed API request,
customer-operated purchase and a status check. Do not reset an already available service.

Give a short account of what is ready, what still needs the customer or BytePlus, and what can be
done next. Explain a message group as a sending workspace, a template as the reviewed message
pattern, and Sender ID as the sender name shown to recipients. Use those explanations when relevant,
not as a glossary the customer must learn. [Missing prerequisites](resources.md#when-a-sending-prerequisite-is-missing)
has the supported next steps. A successful service check does not verify a sender name, destination
permission or template; `CheckForeignPhoneNum` checks the number, not all sending permissions.

When refining the draft, use the customer's stated purpose and facts.
Suggest a clear template name and meaningful `${variable}` names. Keep personal values in the
private form. Ask for missing facts needed to make the draft useful; do not invent an offer, date,
link or registered sender. Where a fact is still unknown, keep it visibly incomplete rather than
presenting the draft as ready to send. After sign-in, reuse a suitable existing approved template or open
`form --kind sms-template-create` with the proposed draft. Explain review status and keep the
same application ID when approval is pending; a follow-up request is not a new application.

Once the prerequisites are ready, offer one test SMS. Open `form --kind sms-send` with known choices
prefilled and let the customer provide the test number and variables privately. Review and confirm
before sending, then query the returned message ID. A request to prepare, inspect or apply for a
template does not authorize this test. A campaign customer may skip it and proceed to batch review.
If the customer asks about cost, explain that BytePlus charges apply and use the official pricing or
account quote; the current Skill has no pricing query, and segment count alone does not establish cost.

After the test, explain the observed result and the next step in business terms. Continue with the
same draft and resources for a campaign. If a purchase, registration or review is pending, preserve
that progress and say how to resume; do not promise immediate approval, delivery or background monitoring.

## Prepare an international SMS campaign

Example: "Use this Excel file to prepare tomorrow's promotion at 10:00 UTC+8. Let me review it first."

For a planning request without a selected account, prepare the local campaign draft first. Local
file inspection does not upload recipients, verify an approved template or schedule a task.
Continue below when online preparation is needed.

1. Use the requested message group and query approved international marketing templates by name.
   If none matches, offer an [SMS template application](operations.md) and continue after approval.
   Query failures and capped inventories do not establish that no template exists.
2. Obtain the registered Sender ID, recipient file and sending time; suggest a task name from the
   customer's stated purpose. Never substitute the store or brand name for an unknown Sender ID.
   Leave that field blank in the private form until the customer supplies it. Resolve relative dates
   to an explicit date and UTC offset; ask when the time zone is ambiguous. Reuse known choices.
3. Open `form --kind batch-send` with those values prefilled. The customer can choose resources,
   download the selected template's file example, upload CSV/XLSX and use the date/time picker.
   Follow [Batch sending](batch.md) for file rules. Explain missing columns or variables without
   silently dropping recipients, rewriting content or inventing values. Prepared-only requests stop
   at the preview; they do not authorize upload or sending.
4. Show template content, recipient/duplicate counts and the exact sending time. A test SMS, when
   requested, has a separate preview and confirmation; its approval does not authorize the batch.
5. After batch confirmation, the packaged flow uploads, creates and starts the task. Retain its ID
   and query `GetBatchTaskDetail` with the same `subAccount` and `taskId`. Report its current state,
   rather than treating `accepted` as completed. For `created_not_started`, work on the existing
   task; for an unknown result, recover known IDs with `confirmation-status` before investigating.

To follow up later, query that task again. If its ID is not in the conversation, use
`GetBatchTaskList` with the known group and task name, then let the customer choose an ambiguous match.
Confirm cancellation through the existing flow and read back the same task.

## Apply for or test an SMS template

Example: "Help me test my approved SMS template and check the delivery result."

1. Query SMS templates in the selected group. Reuse an appropriate approved template. If the customer
   needs a new one, help draft the message from their purpose and supplied facts, then prefill
   `form --kind sms-template-create` with the draft and intended category for review.
   Follow [Template operations](operations.md), then inspect the returned verification and application ID.
   Query by the same group/name; match returned identifiers where available. Ambiguous results remain
   unverified. Pending review is a waiting state, not permission to submit another application.
2. After approval, open `form --kind sms-send` using [Single SMS](sending.md), with the chosen group,
   template and any known Sender ID prefilled. The customer enters the number and variables privately;
   do not ask them to make a JSON file. This flow does not require a spreadsheet or a batch task.
   A batch page's built-in test is for its selected
   marketing template and has its own confirmation.
3. After explicit confirmation, submit once. Use the returned message ID to query
   `ListSmsSendLogForAgent` in the same group and a time window covering that send. Distinguish API
   acceptance, a recorded error, and delivery confirmed by a receipt. A missing record or pending
   receipt needs a later read, not another SMS. Explain only causes supported by returned evidence.

## Create a WhatsApp template

Example: "Prepare a WhatsApp promotion template with an image header and a website button for review."

Start with a local content draft when the customer is still preparing copy or has no account.
WABA selection, supported platform languages and media uploads belong to the later online flow.

1. Query groups, WABAs and supported template languages. Keep interface language separate from
   template language; use customer-supplied language content without automatic translation.
2. Write an agent-owned partial draft and pass it through `--prefill-file` to
   `form --kind whatsapp-template-create`. Carry known category, language, header and button choices
   into the page; see the small draft example in [WhatsApp templates](whatsapp.md). Keep missing copy,
   media and URLs blank. An empty form plus manual instructions does not carry those choices forward.
   Use authentication fixed templates for OTP, custom templates for marketing/utility text or media,
   and marketing carousel templates for multiple cards. Follow [WhatsApp templates](whatsapp.md)
   for supported fields, language-specific content and shared carousel structure.
3. Let the customer select media in the private form. Selecting a file authorizes its upload;
   applying for the template requires a separate confirmation. Review every selected language's
   content, examples, buttons and media before submission.
4. After confirmed submission, inspect the returned verification. Query `GetChannelTemplateList`
   with the same group, `category=WA`, `area=overseas` and template name; match returned identifiers
   where available. Use the returned numeric `id` for `GetChannelTemplateDetail` when needed.
   Report accepted, pending, rejected or approved only when supported by the response. A template
   application does not send a WhatsApp message; sending uses the official console.

## Edit a rejected WhatsApp template

Resolve the selected group and template through `GetChannelTemplateList`. Open
`form --kind whatsapp-template-edit` with only `subAccount` and the numeric record `id`.
The form loads saved content and verifies the current list status is `2` before opening,
preview and submission. Missing detail status or a refused form is not evidence of a non-rejected
template. Follow [WhatsApp templates](whatsapp.md) for verification failures and fixed base settings.
Confirm the changes separately; an unknown acknowledgement blocks retry.

## Check sending results

Example: "Summarize last week's SMS results for this message group."

1. Resolve the requested resource, dates and time zone. For a comparison, use explicit periods with
   the same scope and metric definitions. Follow [Analytics](analytics.md) for supported filters
   and time zones; report unavailable scope rather than silently using another filter or time zone.
2. For a batch, query `GetBatchTaskDetail` by its ID. Show task state and available native counts;
   keep recipient counts and SMS segments separate. `failCount` can include missing receipts, so
   do not label it entirely as confirmed delivery failures or infer final delivery from task completion.
3. For a period, use `statistics --channel sms|whatsapp` with the selected scope. Summarize native
   sending/receipt metrics and their denominators. Keep channels separate; delivery statistics do
   not measure orders, revenue or campaign conversion. An empty/unavailable response is not zero traffic.
4. For an individual SMS, query by its returned message ID. Inspect error codes and receipt fields
   within the existing filters. The current SMS record binding cannot enumerate records by batch
   task ID; do not attribute every record in the same time window to that campaign.

Finish with the named scope, time window or observation time, verified outcome, relevant resource ID
and any unresolved next step. Reuse a write's included verification when it already answers the
question. Refresh when it is missing, pending or the customer asks for the current state. If the
result remains pending, report it and the follow-up query; do not promise unattended monitoring.
Keep resolved IDs for later queries; a display name is not an alternative ID to try after an empty
response. Keep supplementary diagnostic queries separate from the customer's requested period.
