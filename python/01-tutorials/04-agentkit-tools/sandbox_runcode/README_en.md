# Direct sandbox RunCode example

Manage sandbox sessions with the AgentKit SDK and execute Python by sending HTTP
requests directly to the Endpoint returned by `GetSession`.
The sample uses `POST /v1/jupyter/execute` and follows the numbered script layout
of [sandbox file operations](../sandbox_file_operations/README_en.md).

See [README.md](README.md) for the Chinese guide.

## Prerequisites and setup

- Python 3.10 or later.
- An existing sandbox template with a Jupyter backend and the selected kernel.
- Account permissions to create, inspect, and delete sandbox sessions.
- Network access to the control plane and the session's public Endpoint.

The default kernel is `python3`. Images without a code interpreter may return
HTTP 503 for this endpoint.

From the repository root:

```bash
cd python/01-tutorials/04-agentkit-tools/sandbox_runcode
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r requirements.txt
export AGENTKIT_CLOUD_PROVIDER=volcengine
export VOLCENGINE_ACCESS_KEY="<your-access-key>"
export VOLCENGINE_SECRET_KEY="<your-secret-key>"
# Optional for STS temporary credentials
export VOLCENGINE_SESSION_TOKEN=<Your Session Token>
export VOLCENGINE_AGENTKIT_REGION=cn-beijing
export AGENTKIT_TOOL_ID="<your-sandbox-template-id>"
```

Temporary credentials also require `VOLCENGINE_SESSION_TOKEN`. The SDK resolves
provider and credentials. `.env.example` lists configuration; scripts do not
load `.env` automatically.

For BytePlus, use `AGENTKIT_CLOUD_PROVIDER=byteplus`, `BYTEPLUS_ACCESS_KEY`,
`BYTEPLUS_SECRET_KEY`, and `BYTEPLUS_AGENTKIT_REGION=ap-southeast-1`, with a
template in that provider and region whose image supports code execution.

## Run the example

From this directory:

```bash
python 01_create_session.py
python 02_run_code.py --code 'print(sum([1, 2, 3]))'
python 02_run_code.py --code-file assets/hello.py
python 03_delete_session.py
```

- Script 01 creates an eight-hour session and waits for readiness and Endpoint.
- Script 02 queries the current session, then executes code at its Endpoint.
- Script 03 deletes the session and confirms Deleted or resource-not-found.

All scripts support `--help`. Inline code and a UTF-8 code file are mutually
exclusive options. Without either, execution defaults to a Hello example.

## HTTP request and execution results

Every execution calls `GetSession`, verifies its SessionId and readiness,
replaces the Endpoint path with `/v1/jupyter/execute`, and preserves routing
and authentication query parameters such as `faasInstanceName` and `Authorization`.

The request body is direct JSON:

```json
{
  "code": "print(sum([1, 2, 3]))",
  "timeout": 30,
  "kernel_name": "python3"
}
```

The script prints HTTP status and the complete JSON response, redacting
authentication query values. Python output is in `data.outputs`; stdout is
typically an entry with `output_type: stream`, `name: stdout`, and `text`.
Inspect the instance's `/v1/docs` for its response contract.

HTTP 200 can contain a Python error. The script checks `success`, `data.status`,
`data.error`, and error entries in `data.outputs`, prints the response, then
raises an error on execution failure. HTTP errors and malformed responses also
fail. Execution requests are not retried after a network failure.

## Execution options and kernel reuse

```bash
python 02_run_code.py --code-file assets/hello.py --kernel-name python3 --timeout 60
python 02_run_code.py --kernel-session-id demo-kernel --code 'answer = 42'
python 02_run_code.py --kernel-session-id demo-kernel --code 'print(answer)'
```

`--kernel-session-id` sets the Jupyter body's `session_id` to reuse variables
within one sandbox. This is separate from the sandbox instance SessionId and
logical UserSessionId. Without it, the service selects or creates a kernel
session and typically returns its ID. Kernel restarts and sandbox deletion
discard this context.

## Existing sessions and configuration

```bash
export AGENTKIT_RUNCODE_STATE=/tmp/my-runcode-state.json
export AGENTKIT_TOOL_ID="<your-sandbox-template-id>"
export AGENTKIT_SESSION_ID="<SessionId>"
python 02_run_code.py --code 'print("existing sandbox")'
```

Use a new state path or an existing state matching the target instance.
The execution script only queries the session and executes code; it does not
create or delete a sandbox, or write local state.

State defaults to `.sandbox_runcode_state.json` next to the scripts. It is
written atomically with mode `0600`, without Endpoint credentials or execution
results. Custom relative paths resolve from the working directory.
Use separate state paths when switching templates or sessions.

Creation records the logical ID before sending and saves the instance ID before
waiting. If the creation response is lost, locate the instance with control-plane
`ListSessions` using the recorded UserSessionId before attempting another creation.

| Environment variable | Default / purpose |
| --- | --- |
| `AGENTKIT_RUNCODE_STATE` | Local session state path. |
| `AGENTKIT_TOOL_ID` | Template ID; also accepts `AGENTKIT_SANDBOX_TOOL_ID`, which must match. |
| `AGENTKIT_SESSION_ID` | Existing instance ID; otherwise read from state. |
| `AGENTKIT_SESSION_TTL_SECONDS` | `28800`, creation TTL. |
| `AGENTKIT_USER_SESSION_ID` | Logical creation ID; also selects instances in the VeADK tool when configured; otherwise generated on creation. |
| `AGENTKIT_WAIT_TIMEOUT_SECONDS` | `600`, creation/deletion wait timeout. |
| `AGENTKIT_POLL_INTERVAL_SECONDS` | `5`, control-plane polling interval. |
| `AGENTKIT_RUNCODE_CODE` | Default code when neither source option is specified. |
| `AGENTKIT_RUNCODE_KERNEL_NAME` | `python3`; overridden by `--kernel-name`. |
| `AGENTKIT_RUNCODE_TIMEOUT_SECONDS` | `30`; overridden by `--timeout`. |
| `AGENTKIT_RUNCODE_HTTP_TIMEOUT_SECONDS` | `max(60, code timeout + 15)`; must exceed code timeout. |
| `AGENTKIT_REGION` | SDK region override; provider-specific `*_AGENTKIT_REGION` also supported. |

## VeADK with one tool

`veadk_agent.py` registers only `tools=[run_code]`, without skills.
The function in `veadk_run_code.py` returns the Jupyter response as a JSON string:

- With `AGENTKIT_USER_SESSION_ID` configured, it first uses the exact
  `UserSessionId` filter in `ListSessions`, including pagination. It then calls
  `GetSession` with the matching instance ID, or creates with the logical ID
  when no instance matches. Query errors do not trigger creation.
- With no session ID, or an explicit not-found error from `GetSession`, it calls
  `CreateSession` and waits until ready.
- For a `Paused` session, it calls `ResumeSession`, waits until ready, and uses
  the fresh `GetSession.Endpoint`.
- A ready session with an Endpoint executes directly without creation or resume.
  Other transitional states wait until ready.
- Permission, network, and terminal-state errors propagate without creating a
  replacement. Code execution is not retried.

Logical-ID lookup requires `ListSessions` permission; automatic resume requires
`ResumeSession` permission.

Automatic creation uses `AGENTKIT_SESSION_TTL_SECONDS` (default `28800` seconds)
and saves the new instance ID locally. If the configured `AGENTKIT_SESSION_ID`
no longer exists, state records its replacement so subsequent calls and the
deletion script reuse the new instance without modifying process environment.
Switching to an unrelated instance still requires a separate state file.
Logical-ID lookup runs on every call and saves discovered IDs for the deletion
script. Multiple distinct matches, mismatched response identities, or a
conflicting explicit `AGENTKIT_SESSION_ID` fail without choosing or creating.
Use a separate state file when switching logical IDs. Without a configured
logical ID, instance-ID lookup remains unchanged and creation generates one.
The logical ID does not determine the Jupyter kernel ID or provide tenant isolation.
For an unknown creation result, logical-ID lookup can recover a unique existing
instance; an empty result still blocks duplicate creation. Without that
configuration, recover manually through `ListSessions`, as described above.
There is no automatic deletion or lock for
concurrent first-time creation; serialize initial calls sharing a state file.

To reuse or create by logical ID:

```bash
export AGENTKIT_USER_SESSION_ID="customer-a-conversation-001"
export AGENTKIT_RUNCODE_STATE="/tmp/customer-a-conversation-001.json"
```

```bash
uv pip install -r requirements-veadk.txt
export MODEL_AGENT_API_KEY
python veadk_agent.py
```

Before starting, read the model key through hidden terminal input or inject
`MODEL_AGENT_API_KEY` through your secret manager. Do not put the key in a command
literal, documentation, code, or logs. The `export` above only exports the
securely populated variable; it does not assign a value.

For an existing Agent, replace the built-in import with
`from veadk_run_code import run_code` and register it in the Agent's tools.
The sample supports `code`, `language`, `tool_context`, `timeout`, and
`hard_timeout`. ADK injects ToolContext automatically.
It supports Python Jupyter kernels only; Bash, `exec_dir`, `env`, and
`max_output_length` are outside this simplified interface.
For Python, only `timeout` controls execution; `hard_timeout` is validated for
call compatibility. HTTP read timeout is execution timeout plus 30 seconds.

Agent name, user ID, and ADK session ID determine a stable Jupyter session ID
for variable reuse. These kernel sessions share the configured sandbox and its
filesystem. Configure separate sandbox instances for different tenants.
Concurrent calls to the same kernel do not have a guaranteed execution order.
Code failures raise an exception rather than returning a successful tool result.
Deletion remains explicit; run `03_delete_session.py` after use.
The validated combination is VeADK `1.1.14`, Google ADK `2.2.0`, and AgentKit SDK `0.8.7`.

## Local validation

```bash
uv pip install pytest ruff==0.11.12
python -m pytest -q tests
ruff check .
ruff format --check .
```

Tests use a local HTTP service and simulated control-plane responses.
Live verification requires an explicitly selected provider, environment,
region, and sandbox template.
With `requirements-veadk.txt` installed, tests also verify the tool declaration
and returned JSON. Those tests are skipped when Google ADK is unavailable.
