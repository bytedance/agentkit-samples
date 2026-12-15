# Sandbox InvokeTool data-plane adapter

This example exposes a reusable `InvokeTool` function. It retains the caller's
`ToolId`, `SessionId`, `OperationType`, and `OperationPayload`, resolves the latest
Endpoint using SDK `GetSession`, and sends HTTP JSON directly to the sandbox.
It does not call the gateway InvokeTool Action or require VeADK/Skills.

See [README.md](README.md) for the Chinese guide.

## Complete operation mapping

| OperationType | Corresponding SDK capability | HTTP method / path | Main payload fields |
| --- | --- | --- | --- |
| RunCode | Jupyter.ExecuteCode | POST /v1/jupyter/execute | code, timeout, kernel_name, session_id, cwd |
| CreateShellSession | Shell.CreateSession | POST /v1/shell/sessions/create | id, exec_dir, no_change_timeout, preserve_symlinks |
| ExecShell | Shell.ExecCommand | POST /v1/shell/exec | command, id, exec_dir, async_mode, timeout, hard_timeout |
| ViewShell | Shell.View | POST /v1/shell/view | id |
| ExecBash | Bash.Exec | POST /v1/bash/exec | command, session_id, exec_dir, env, async_mode, timeout, hard_timeout |

The adapter uses HTTP rather than the SDK capabilities listed above.
`OPERATIONS` is the immutable routing table. Extra JSON fields are forwarded,
not silently dropped; support depends on the target image's API contract.

## Prerequisites and setup

- Python 3.10+ and an existing Ready sandbox instance.
- Control-plane credentials with GetSession permission.
- Network access to the control plane and the instance Endpoint.
- A template image implementing the relevant Jupyter, Shell, and Bash APIs,
  including the selected Jupyter kernel.

The example never creates, resumes, or deletes AgentKit instances.
CreateShellSession creates a shell inside an existing instance, not an AgentKit
instance. Manage the instance separately using your existing flow or the
[lifecycle](../sandbox_lifecycle/README_en.md) example.

From the repository root:

```bash
cd python/01-tutorials/04-agentkit-tools/sandbox_invoke_tool
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r requirements.txt

export AGENTKIT_CLOUD_PROVIDER=volcengine
export VOLCENGINE_AGENTKIT_REGION=cn-beijing
export AGENTKIT_TOOL_ID="<existing-template-id>"
export AGENTKIT_SESSION_ID="<existing-instance-id>"
```

Inject `VOLCENGINE_ACCESS_KEY`, `VOLCENGINE_SECRET_KEY`, and, for STS,
`VOLCENGINE_SESSION_TOKEN` using protected runtime configuration. Do not embed
real credentials in source, documentation, or command-line literals.
`.env.example` is a reference; scripts do not load it automatically.
For BytePlus, select `AGENTKIT_CLOUD_PROVIDER=byteplus` and use the corresponding
`BYTEPLUS_*` credentials and `BYTEPLUS_AGENTKIT_REGION`. Verify the target image's
API compatibility first.

## Import the public function

Copy `invoke_tool.py` into an importable directory in your application:

```python
import json

from invoke_tool import InvokeTool

response = InvokeTool(
    ToolId=tool_id,
    SessionId=instance_id,
    OperationType="RunCode",
    OperationPayload=json.dumps(
        {
            "code": "print(sum([1, 2, 3]))",
            "timeout": 60,
            "kernel_name": "python3",
            "session_id": "customer-kernel",
            "cwd": "/tmp",
        }
    ),
    client=existing_agentkit_client,
)
result = json.loads(response["Result"])
```

Alternatively copy the complete directory as an application package and use
`from sandbox_invoke_tool import InvokeTool`.

Public signature:

```python
def InvokeTool(
    ToolId: str,
    SessionId: str,
    OperationType: str,
    OperationPayload: str | dict,
    *,
    client=None,
    http_timeout: int | None = None,
) -> dict:
    ...
```

Payloads can be JSON strings or dictionaries; the HTTP body is always a JSON
object, not a doubly encoded string. Pass an existing AgentkitToolsClient or let
the SDK create one using environment configuration. The return value is a
dictionary with `SessionId` and a JSON-string `Result`, not an SDK model.
Adapt callers using attribute access or other gateway metadata.

Invalid arguments raise ValueError; session validation, HTTP, and execution
failures raise InvokeToolError. Control-plane SDK exceptions propagate.
The public method does not log responses or URLs. Scripts print the returned
Result JSON string directly.

## Run the examples

```bash
python 01_run_code.py
python 02_create_shell_session.py
python 03_exec_shell.py
python 04_view_shell.py
python 05_exec_bash.py

```

Run 02 before 03 and 04; they share `invoke-demo-shell`. Scripts 01 and 05 are
independent. Fixed internal IDs are teaching examples, not safe defaults for
concurrent customer conversations. Repeated shell creation follows the server's
actual response; there is no automatic replacement.

Scripts 01–05 import InvokeTool directly, read ToolId/SessionId from environment
variables, and explicitly pass the operation and payload without a shared wrapper
or CLI arguments. Edit their OperationPayload dictionaries to customize them.

Other scenarios can import InvokeTool directly and pass an operation and complete
payload. Use protected files or in-process dictionaries rather than embedding
sensitive payloads in sample source.

## Semantics and boundaries

- SessionId identifies the AgentKit instance. Shell `id` and Jupyter/Bash
  `session_id` identify internal sessions, not UserSessionId.
- `cwd`, `exec_dir`, and Bash's string-to-string `env` are forwarded unchanged.
- The default synchronous HTTP timeout is
  `max(60, max(timeout, hard_timeout) + 30)` seconds. An explicit HTTP timeout must
  exceed supplied synchronous execution timeouts. Without supplied execution
  timeouts, account for server defaults yourself.
- Asynchronous requests use a default 60-second HTTP timeout and return without
  polling. `running` is not completion. ViewShell can query Shell output;
  asynchronous Bash polling is outside these five mappings.
- Execution and hard timeouts are implemented by the server. A local HTTP
  timeout does not prove remote execution stopped.
- HTTP 2xx requires `success=true` and an object `data`. Failure statuses,
  `data.error`, or a nonzero integer `exit_code` raise an error. RunCode also
  validates execution status and error outputs.
- Only trusted GetSession Endpoints are accepted. Query parameters are preserved
  exactly; redirects and execution retries are disabled. Do not substitute AK/SK
  for the Endpoint's data-plane authorization.
- A lost response may mean execution already started. Do not blindly replay
  side-effecting code or commands. HTTP exceptions hide sensitive URLs; protect
  SDK/application logs separately. Scripts print remote Result without generic
  redaction; never run demo code or commands that print credentials, and apply
  your own sensitive-output policy in production.
- There is no state file, Endpoint persistence, environment mutation, automatic
  cleanup, or tenant mapping. Pass tenant-specific clients and isolate instances
  and internal session IDs in shared applications.

## Validation

```bash
uv pip install pytest ruff==0.11.12
python -m pytest -q tests
ruff check .
ruff format --check .
```

Offline tests cover all mappings, public imports, payload forms, fresh Endpoints,
query preservation, errors, no retries/lifecycle changes, and script entrypoints.
They include a local HTTP server but never allocate cloud resources or execute
remote commands.

For live acceptance, run the five scripts against a compatible image, check
RunCode stdout `6`, Shell/Bash output and working directory, and ViewShell status.
Then test Python errors, nonzero exit codes, asynchronous Shell execution, and
missing instances using custom payloads. Inspect that image's `/v1/docs` or
`/v1/openapi.json` for actual defaults and schemas; retain routing/authentication
query parameters without exposing full URLs. The supplied mapping and offline
tests are not proof of compatibility with every template version.
