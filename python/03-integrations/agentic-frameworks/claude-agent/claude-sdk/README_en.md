# Host Claude Agent SDK on AgentKit Runtime

## Overview

This sample follows AWS's [Claude Agent SDK on AgentCore Runtime](https://github.com/awslabs/agentcore-samples/tree/main/03-integrations/agentic-frameworks/claude-agent/claude-sdk). It preserves the native Python Claude Agent SDK execution model and hosts it on AgentKit Runtime through **`AgentkitAgentServerApp` from `agentkit-sdk-python`**.

A custom ADK `BaseAgent._run_async_impl()` delegates to Claude Agent SDK, while the AgentKit SDK owns HTTP, sessions, and event protocols. Application code does not directly create a FastAPI app, and no VeADK Agent or model replaces Claude Agent SDK.

Every Claude invocation starts a separate Claude CLI subprocess with its own temporary working and configuration directories. Tools, MCP, host settings, and automatic memory are disabled by default, and each Claude call performs one text-generation turn. This is a customizable hosting scaffold, not a coding sandbox with Shell or filesystem writes enabled by default.

### AWS Parity and AgentKit Additions

| AWS reference | This scaffold | Status |
| --- | --- | --- |
| Request-scoped temporary workspace | Isolated workspace removed after each call | Parity |
| Isolated Claude CLI configuration | Request-scoped `CLAUDE_CONFIG_DIR` plus disabled auto-memory | Parity |
| Tools, MCP, and subagents disabled | Empty tools/MCP and one-turn execution | Parity |
| Two-minute deadline | Configurable, defaulting to 120 seconds | Enhanced |
| Input validation and error redaction | Retained, with bounded model concurrency added | Enhanced |
| Non-root Linux container | Non-root AgentKit Python 3.12 container | Parity |
| Offline tests | 13 execution and Agent Server protocol tests | Enhanced |
| CloudFormation Runtime template | AgentKit YAML, cloud build, release, and rollback | Parity |
| Bedrock IAM role without a model key | Model key/token, or credential injection by a compatible proxy | **Integration difference; not an IAM equivalent** |
| Fixed `{"response":...}` JSON | Standard AgentKit ADK Events/SSE, `/run`, and sessions | **Protocol difference** |

AgentKit additionally provides gateway authentication, autoscaling, instance logs, and version management. A2A, custom JWT, durable memory, knowledge, MCP, private networking, and APMPlus are optional extensions; they are not implicitly enabled when their resources are unconfigured. The default in-memory session store is not durable memory.

## Key Features

- `AgentkitAgentServerApp(agent=root_agent)` provides the standard Agent Server boundary.
- `POST /invoke` accepts `{"prompt":"..."}` and streams serialized ADK Events over SSE.
- Supports `GET /list-apps`, session creation, `POST /run`, and related AgentKit/ADK protocols.
- Request-scoped Claude workspaces are isolated and removed after every call.
- Tools, MCP, user/project settings, and automatic memory are disabled by default.
- One-turn execution, overall deadlines, input limits, bounded concurrency, configuration checks, and error redaction are included.
- Offline tests, a custom Dockerfile, AgentKit release configuration, and cloud debugging instructions are included.

## Agent Capabilities

- **Claude Agent SDK**: owns the model and agent loop; the Python package bundles the matching Claude CLI binary.
- **Custom ADK BaseAgent**: passes the current user message to Claude and wraps its final text in an ADK Event.
- **AgentkitAgentServerApp**: owns application discovery, sessions, SSE, `/run`, and service startup.
- **AgentKit Runtime**: hosts the container and provides scaling, gateway authentication, releases, and logs.
- **Model**: defaults to `claude-opus-5-5`; override it with `ANTHROPIC_MODEL`.

The default security boundary is defined in `options()` in `agent.py`. A system prompt is not an authorization boundary. Review filesystem, network, and credential exposure before enabling tools.

## Directory Structure

```text
claude-sdk/
├── .agentkit/
│   ├── .gitignore          # Exclude release artifacts
│   └── agentkit.yaml       # Runtime, environment, and gateway authentication
├── tests/
│   └── test_agent.py       # Offline execution and Agent Server protocol tests
├── .dockerignore           # Keep secrets and local artifacts out of builds
├── .env.example            # Environment template without real credentials
├── .gitignore              # Ignore .env, virtual environments, and artifacts
├── Dockerfile              # AgentKit Runtime image
├── LICENSE                 # Apache 2.0
├── README.md               # Chinese guide
├── README_en.md            # English guide
├── agent.py                # Claude, BaseAgent, and AgentKit service entrypoint
├── dataset.json            # Example questions and answers
├── project.yaml            # Sample metadata
├── requirements-dev.txt    # Local test dependencies
└── requirements.txt        # Runtime dependencies
```

## Local Run

### Prerequisites

1. Python 3.12 or later.
2. An Anthropic API key or a gateway that implements the Anthropic Messages API.
3. For deployment, AgentKit CLI and a Volcengine account with the required Runtime build permissions.
4. Docker for optional container verification.

Real model calls incur provider charges. Offline unit tests neither start a model process nor consume model tokens.

### Install Dependencies

From this directory:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
```

Or use `uv`:

```bash
uv venv --python 3.12 .venv
source .venv/bin/activate
uv pip install -r requirements-dev.txt
```

The core versions are `agentkit-sdk-python==0.9.5`, `google-adk==2.7.0`, and `claude-agent-sdk==0.2.187`.

### Environment Preparation

```bash
cp .env.example .env
```

Edit `.env` and configure one model access method:

| Variable | Default | Purpose |
| --- | --- | --- |
| `ANTHROPIC_API_KEY` | None | Direct Anthropic access, or a gateway using the API-key header |
| `ANTHROPIC_AUTH_TOKEN` | None | Optional Bearer authentication for a compatible gateway; do not mix with an API key |
| `ANTHROPIC_BASE_URL` | Anthropic API | Compatible gateway URL; a trusted proxy may inject credentials |
| `ANTHROPIC_MODEL` | `claude-opus-5-5` | Model or gateway target name |
| `SYSTEM_PROMPT` | Concise text response | Claude Agent system prompt |
| `REQUEST_TIMEOUT_SECONDS` | `120` | Claude deadline in `(0, 600]` seconds, including queue time |

> **Protocol boundary**: AgentKit model-service documentation shows OpenAI-compatible examples for `MODEL_AGENT_API_BASE`. Such an address is not a drop-in `ANTHROPIC_BASE_URL`. Use it only after confirming Claude Code/Anthropic Messages API support; an OpenAI `/v1/chat/completions` endpoint is not compatible.

`.env` is excluded by both `.gitignore` and `.dockerignore`. Never put real credentials in source code, Dockerfiles, YAML, or documentation.

### Debugging

Run offline tests without model credentials:

```bash
python -m unittest discover -s tests -v
```

Start the local service managed by `AgentkitAgentServerApp`:

```bash
python agent.py
```

From another terminal, verify application discovery and a real `/invoke` call:

```bash
curl -sS http://127.0.0.1:8000/list-apps

curl -N -sS http://127.0.0.1:8000/invoke \
  -H 'Content-Type: application/json' \
  -H 'user_id: local-user' \
  -H 'session_id: local-invoke-session' \
  -d '{"prompt":"Explain rainbows in one sentence."}'
```

`/invoke` returns `text/event-stream`. Each `data:` frame is a serialized ADK Event, with final text in `content.parts[].text`; it is not a custom `{"response":...}` JSON response.

Verify the standard session and `/run` protocol:

```bash
curl -sS -X POST \
  http://127.0.0.1:8000/apps/claude_agent/users/local-user/sessions/local-run-session \
  -H 'Content-Type: application/json' \
  -d '{}'

curl -sS -X POST http://127.0.0.1:8000/run \
  -H 'Content-Type: application/json' \
  -d '{
    "app_name": "claude_agent",
    "user_id": "local-user",
    "session_id": "local-run-session",
    "new_message": {"role":"user", "parts":[{"text":"Explain rainbows in one sentence."}]},
    "streaming": false
  }'
```

If a local proxy returns a non-application 403 for localhost, add `--noproxy '*'` to curl before diagnosing the application.

To customize behavior:

- Edit `options()` for Claude instructions, model, and execution bounds.
- Edit `ClaudeAgent._run_async_impl()` for the ADK-to-Claude conversion.
- `tools=[]` restricts the actual tool set. `allowed_tools` only auto-approves tools and is not a standalone allowlist.
- Filesystem, Shell, MCP, or native Claude multi-turn support requires explicit isolation, persistence, and security changes—not just removal of one restriction.

## AgentKit Deployment

### 1. Check CLI and Cloud Credentials

This sample uses the `release` workflow in AgentKit CLI `1.0.0`:

```bash
agentkit --version
agentkit --provider volcengine whoami
```

If necessary, use `agentkit --provider volcengine login --console`, or provide cloud credentials through protected environment variables. Cloud management credentials and model API keys are separate.

The defaults are Volcengine `cn-beijing`, project `default`, and Runtime name `claude-agent-sdk`. Change them in `.agentkit/agentkit.yaml` before deployment if needed.

### 2. Configure Runtime Environment Variables

The CLI reads `.env` during release and injects values referenced by `.agentkit/agentkit.yaml`. Only variable references are committed.

The release configuration supports API keys, Bearer tokens, and custom base URLs without YAML changes. For direct Anthropic access, set only the API key. For a compatible gateway, set its token and base URL as required and leave the API key empty. A trusted credential-injecting proxy may need only a base URL. The application rejects Claude calls when all three are empty.

### 3. Build and Release

Run separate steps to distinguish build failures from Runtime failures:

```bash
agentkit release build
agentkit release apply
agentkit runtime versions claude-agent-sdk --region cn-beijing
```

Alternatively, `agentkit release` runs both steps. The root Dockerfile takes precedence. `agent_server_app.run()` listens on `0.0.0.0:8000`, and the Runtime gateway uses `key_auth`.

> **Sensitive output**: `runtime show` in AgentKit CLI 1.0.0 prints environment-variable values, including model tokens. Do not paste its output into tickets, chats, or public logs. Prefer list or version commands that do not expose environment values.

### 4. Invoke and Troubleshoot

```bash
agentkit invoke run "Explain rainbows in one sentence." \
  --runtime-id claude-agent-sdk

agentkit runtime logs claude-agent-sdk --region cn-beijing --limit 50
agentkit runtime versions claude-agent-sdk --region cn-beijing
```

Add `--raw` to `invoke run` for unmodified SSE events. A successful business invocation proves the model path; a successful build or Ready Runtime alone does not.

After code changes, rerun `agentkit release build` and `agentkit release apply`. For model-only `.env` changes, rerun `agentkit release apply`. Roll back to an existing version with:

```bash
agentkit runtime release claude-agent-sdk --rev <revision> --region cn-beijing
```

Use `agentkit runtime attach claude-agent-sdk` for instance-level debugging. Terminal edits are not written back to local source or the image; rebuild and release persistent changes.

The default `min_instance: 0` permits scale-to-zero and can cause cold starts. Set it to `1` for a warm instance. AgentKit CLI 1.0.0 requires Runtime `max_concurrency` to be at least 10, so `MODEL_CONCURRENCY_LIMIT = 2` caps active Claude CLI subprocesses at two. Excess requests wait within the same overall deadline. Measure memory before increasing concurrency.

## Example Prompts

- Explain rainbows in one sentence.
- Give three reasons unit tests should not call a real model.
- Rewrite “requests must not share temporary files” as an engineering rule.

## Expected Output

An `/invoke` SSE data frame contains a standard ADK Event. Other runtime metadata is omitted below:

```text
data: {"content":{"parts":[{"text":"ok"}],"role":"model"},"turnComplete":true,"author":"claude_agent"}
```

Offline tests cover tool restrictions, actual CLI argument rendering, input boundaries, workspace cleanup, concurrency limits, missing configuration, timeouts, error redaction, and real AgentKit `/list-apps` and `/invoke` SSE contracts:

```text
Ran 13 tests
OK
```

## FAQ

### Why do I see `Not logged in` or `Invalid API key`?

Check that `.env` is in the current directory, variables reached the Runtime, and the key, base URL, and model belong to the same access method. Do not reuse a personal Claude subscription's OAuth login as product credentials.

### Why does a model gateway return 404 or a protocol error?

Confirm that it implements the Anthropic Messages API rather than only OpenAI Chat Completions. Use the address supplied for Claude Code/Anthropic SDK clients, without appending a concrete `/v1/messages` path.

### Why are there no custom HTTP status codes or fixed JSON response?

`AgentkitAgentServerApp` owns HTTP, SSE, sessions, and event serialization. The Claude execution layer returns text or raises redacted errors rather than bypassing the standard AgentKit protocol.

### Does this sample support multi-turn conversations?

AgentKit's default in-memory session service stores ADK sessions and events, but they do not survive instance restarts. Each Claude call is still an independent single turn: it does not resume Claude CLI sessions or automatically inject ADK history. Full multi-turn support requires an explicit history mapping or SessionStore design.

### How do I enable tools?

Update `tools`, permission mode, and workspace policy together in `options()`. Reassess the container user, network egress, concurrency, and credential isolation. A system prompt is not an authorization control.

## License

This project is licensed under Apache 2.0.
