# Authentication and environment

Use this setup for actual account queries and business operations. Content drafts, campaign plans
and setup explanations can be prepared with the host's local file tools before installing anything
or signing in; see [Local preparation](workflows.md#prepare-a-draft-without-signing-in).

Use Python 3.10 or later. Install the official SDK in an isolated environment using
`scripts/requirements.txt`. The `bp` CLI supplies login credentials; business calls use the official
Python SDK with the same profile. No request is automatically retried.

Check the current PATH and existing installation before installing another copy. If bp is absent,
the agent installs it from the [official CLI](https://github.com/byteplus-sdk/byteplus-cli):

```bash
npm install -g @byteplus/cli
bp --version
bp login --help
```

Use an existing user-writable installation directory if the global npm directory is unavailable.
Without npm, choose the matching operating-system/architecture artifact from the official releases
and verify its published checksum. Install dependencies from the packaged requirements file, then
run `runtime-info` in the same execution environment. Resume the original task after preparation.

Select the customer's profile explicitly for a new login:

The profile is a local CLI label managed by the agent, not a field a new customer must understand.
Reuse the already selected profile. When a new profile is needed, choose a descriptive local label
and have the customer authorize their intended account; ask which account only when it is ambiguous.

```bash
python3 -E -B "<skill-directory>/scripts/messaging_cli.py" --profile <profile> auth-login
python3 -E -B "<skill-directory>/scripts/messaging_cli.py" --profile <profile> auth-status
```

Keep the running login process. Show its current official authorization URL/device code to the customer,
wait for them to authorize, read the same process's result, and verify the identity with STS.
Do not create OAuth requests manually or reuse domestic Volcengine credentials.

If `dependency_missing` or `credentials_unavailable` is returned, the requested online operation
has not succeeded. Explain the required setup or authorization and preserve the customer's draft.
If installation or sign-in cannot be completed in this environment, continue local preparation
where useful and state which online checks remain unverified. Do not repeat a blocked installation,
invent account data, weaken authentication or treat local preparation as a completed cloud action.

If the customer explicitly selects environment credentials, configure `BYTEPLUS_ACCESS_KEY`,
`BYTEPLUS_SECRET_KEY`, and optionally `BYTEPLUS_SESSION_TOKEN` locally, then use
`--credential-source env` without a profile. Never paste or print their values.

Messaging uses `sms.byteplusapi.com`, service `volcSMS`, region `ap-singapore-1`.
STS uses `sts.ap-southeast-1.byteplusapi.com`, region `ap-southeast-1`, API version `2018-01-01`.
Before each API request, the skill resolves credentials through the same official SDK provider,
allowing it to refresh expired temporary credentials. Each signed request uses one fixed snapshot.
When credentials rotate, STS must still identify the same account and principal before a business
request is sent. A changed identity requires reopening the form and preparing a new preview.
Refresh or identity-verification failures stop the request; business writes are never automatically
retried. TLS verification remains enabled.

## Local confirmation storage

Confirmation records use a private, stable directory under the system temporary directory,
separated by operating-system user and runtime environment, matching the domestic SMS Skill.
The official `bp` credential location is unchanged. Write forms check a complete SQLite transaction
before opening; read-only template viewing does not require confirmation storage.

Close older form processes before upgrading and prepare a new preview afterward. Previous
confirmation records are not imported, and files in the previous directory are left unchanged.
Reconcile any earlier uncertain cloud operation before preparing another submission.

These records provide local protection, not cloud idempotency. If the operating system removes
temporary state, reconcile any uncertain cloud operation before preparing another submission.
