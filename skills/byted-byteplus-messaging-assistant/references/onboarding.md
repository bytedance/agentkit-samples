# Service onboarding

Use `service-status --channel sms|whatsapp` to check account and product status separately.
Both come from `ListAllSmsProduct`: `isNewAccount` and account `status`, plus separate `sms_intl`
and `Whatsapp_SMS` product entries. Missing fields are unknown, not proof of availability.
Omit the channel to inspect both. Service activation does not establish that a sender, WABA,
phone number, or approved template is ready.

`service-onboarding --channel <channel>` reads current state and identifies the next activation flow.
It does not call the activation API. If the selected service is already available, continue checking
its resources rather than activating it again. Omit the channel to check both services or prepare
first activation. An existing product with a nonzero status requires choosing a channel to add.

## Confirmed activation

```bash
python3 -E -B <skill-directory>/scripts/messaging_cli.py --profile <profile> service-onboarding
python3 -E -B <skill-directory>/scripts/messaging_cli.py --profile <profile> service-activation-preview
python3 -E -B <skill-directory>/scripts/messaging_cli.py --profile <profile> service-activation-submit --confirmation <id>
```

For an additional service, pass the same `--channel sms|whatsapp` to preview and submit.
The customer reviews the private preview and explicitly confirms before submission.
The preview returns `submit_arguments`; use those arguments unchanged after confirmation so the
selected channel and confirmation stay paired. Keep the same global `--profile` option.
Use the same selected profile, channel and confirmation. The tools derive native parameters from
the current product inventory; do not provide arbitrary product IDs or identity overrides.

| Current inventory | Native activation request | Official purchase page |
| --- | --- | --- |
| All products have status 0, including an existing account with no purchases | `{"product":[]}` | Messaging |
| At least one product has a nonzero status; selected SMS is allowed and status 0 or 5 | `{"product":["sms_intl"]}` | International SMS |
| At least one product has a nonzero status; selected WhatsApp is allowed and status 0 or 5 | `{"product":["Whatsapp_SMS"]}` | WhatsApp |

The all-zero condition follows the main frontend's activation overlay. A nonzero status can include
pending, arrears, expired or unsubscribed products; it does not prove that any channel can send.
Missing, duplicate or unknown product state, missing permissions, disabled accounts and an
unactionable selected product block activation. Do not reopen a pending or already active product
or treat arrears as a request to purchase another instance.

Submission rechecks identity, product state, permissions, API versions and the purchase destination.
`ActivateSmsProductInOneStep / 2026-01-01` is POST. Overseas account initialization accepts
`product=[]` and may return a null/empty Result or only response metadata. Require a valid RequestId
and no API error. If an order list exists, `orderStatus=2` returns `activation_failed`, retains
`orderDetail`, and supplies no purchase link. Invalid response shapes produce an unknown outcome.

After acknowledgement, `purchase_required` includes the configured `purchase_url`; open that exact
official URL in the customer's browser. The production destinations mirror the main frontend:

- Messaging: `https://console.byteplus.com/common-buy/sms_intl%7C%7Cct99abfog65trua9i360`
- SMS: `https://console.byteplus.com/common-buy/sms_intl%7C%7C7291580783171539244`
- WhatsApp: `https://console.byteplus.com/common-buy/Whatsapp_SMS%7C%7C7291580783171539244`

The customer completes purchase and agreement on the official site. Do not automate agreement or
payment. Then run `service-status --channel <channel>` (or omit the channel to inspect both).
Opening a purchase URL and API acknowledgement both leave `completed=false`; only verified
account and selected product availability establish completion.

Repeated submission of the same accepted confirmation returns its original result without another
activation call. Pending/unknown activation blocks other activation requests for the same identity
and environment, including switching from first activation to an additional service.
Use `confirmation-status --confirmation <id>` and `service-status` to investigate; never automatically
retry, clear an unknown confirmation, or use an older API version. Cancellation and expiry remain
handled by the existing confirmation store.

The existing overseas `ActivateSmsProductInOneStep` implementation creates an account and delegates
product purchase to the official website. Do not represent that API as successful product ordering.
Domestic EULA and qualification workflows do not apply to BytePlus Messaging.

Registration and live responses for the new `2026-01-01` activation binding remain unverified.
Offline tests verify both paths and confirmation boundaries, not actual account creation or purchase.
