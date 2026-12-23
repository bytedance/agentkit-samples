# Resources

Native parameters are case-sensitive. Put them in a local JSON file and use:

```bash
python3 -E -B <skill-directory>/scripts/messaging_cli.py --profile <profile> api-read --action <Action> --params-file <file>
```

| Resource | Action | Main parameters |
| --- | --- | --- |
| Message groups | GetSubAccountListForAgent | subAccount, subAccountName, pageIndex, pageSize |
| Group details | GetSubAccountDetail | subAccount |
| SMS templates/applications | GetChannelTemplateList | subAccount, area=overseas, category=SMS; templateId/name |
| WhatsApp business accounts | GetWabaAccountList | subAccount |
| WhatsApp numbers | GetSubAccountWaFromNumberList | subAccount; fromNumber |
| WhatsApp templates | GetChannelTemplateList | subAccount, area=overseas, category=WA; templateId/name/status |
| WhatsApp template details | GetChannelTemplateDetail | subAccount, category=WA, numeric id |
| Template languages | GetTemplateLanguageList | category when supported |

`ChannelTemplate` is the backend's shared name for templates belonging to a messaging channel,
such as SMS or WhatsApp. Listing uses `category=SMS` for SMS and `category=WA` for WhatsApp.
Applications support SMS, WhatsApp authentication fixed, marketing/utility custom and marketing carousel templates.
The detail endpoint currently implements only the WhatsApp category.
For a viewing request, resolve the group, list WA templates by name without a rejected-status filter,
and select one numeric record `id` from the matches. Do not substitute its `templateId`.
Open `form --kind whatsapp-template-view` with `{subAccount,id}` to show private detail and preview.
See [WhatsApp templates](whatsapp.md) for the complete viewing, creation and editing flows.

Use `--private-output <new-file>` when details need to include phone numbers, content, or callback URLs.
The output file is owner-only; credentials are removed even from private response files. Public results strip
private fields without rewriting the original response.

Template listing supports the filters above only. SMS status filtering and client pagination are not
implemented by this endpoint. SMS merges separately capped template/application lists; WhatsApp
returns up to 1000 templates. Neither returns a total. Do not claim a complete inventory. Permission errors and unavailable APIs are not empty lists.
Sender ID is entered by the customer, as in the console; there is no sender-list query in this Skill.
Registration and WABA/number onboarding retain their official console or support process.
Message groups support queries only. Service callback settings, frequency controls, volume thresholds
and blocklists are outside this release; use the official console when those settings need inspection.

## When a sending prerequisite is missing

| Missing item | How to help the customer |
| --- | --- |
| Account or SMS service | Guide official sign-in and the confirmed [service setup](onboarding.md). The customer completes purchase and agreements. Verify service state before continuing. |
| Sending workspace (message group) | For an empty search, try the known name or clear the filter. If the account has no available groups, explain what the workspace is and guide the customer to create one in the [Messaging console](https://console.byteplus.com/sms). This Skill cannot create groups; query the new group afterward instead of asking the customer to copy its ID. |
| Sender name (Sender ID) | Explain that this is the name recipients see. Ask whether the customer already has an approved sender name. If not, help prepare the brand name, destination and use case for BytePlus support, following the [official sender requirements](https://docs.byteplus.com/en/docs/byteplus-sms/docs-sendsms). Registration is outside the current API set; do not use the proposed brand as an approved sender or contact support without permission. Continue preparing the message while registration is pending. |
| Suitable template | Offer to draft one from supplied facts and open the template application form. If an application is pending or rejected, query that application and explain its state or returned reason before taking another action. |

Keep the customer's purpose and draft when handing off a prerequisite. State what the customer needs
to do and what can resume afterward. Do not replace missing resources with another account or group.
