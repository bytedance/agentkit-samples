# Host Claude Agent SDK on AgentKit Runtime

## Overview

This sample follows AWS's [Claude Agent SDK on AgentCore Runtime](https://github.com/awslabs/agentcore-samples/tree/main/03-integrations/agentic-frameworks/claude-agent/claude-sdk). It preserves the native Python Claude Agent SDK execution model and replaces AWS Bedrock credentials and the AgentCore adapter with FastAPI and AgentKit Runtime.

Every invocation starts a separate Claude CLI subprocess with its own temporary working and configuration directories. Tools, MCP, host settings, and automatic memory are disabled by default, and each request performs one text-generation turn. This is a customizable hosting scaffold, not a coding sandbox with Shell or filesystem writes enabled by default.

## Key Features

- `POST /invoke` accepts `{"prompt":"..."}` and returns `{"response":"..."}`.
- Request-scoped workspaces are isolated and removed after every call.
- Tools, MCP, user/project settings, and automatic memory are disabled by default.
- One-turn execution, wall-clock timeouts, input limits, configuration checks, and redacted client errors are included.
- Offline tests require no model calls; a custom Dockerfile and AgentKit release configuration are included.
- Local debugging, cloud invocation, instance logs, and version rollback use the same source tree.

## Agent Capabilities

- **Claude Agent SDK**: owns the model and agent loop; the Python package bundles the matching Claude CLI binary.
- **AgentKit Runtime**: hosts the container and provides scaling, gateway authentication, releases, and logs.
- **FastAPI**: exposes `/invoke` and the `/ping` health endpoint.
- **Model**: defaults to `claude-opus-5-5`; override it with `ANTHROPIC_MODEL`.

The default security boundary is defined in `options()` in `agent.py`. A system prompt is not an authorization boundary. Review filesystem, network, and credential exposure before enabling tools.

## Directory Structure

```text
claude-sdk/
├── .agentkit/
│   ├── .gitignore          # Exclude release artifacts
│   └── agentkit.yaml       # Runtime, environment, and gateway authentication
├── tests/
│   └── test_agent.py       # Offline options and HTTP contract tests
├── .dockerignore           # Keep secrets and local artifacts out of builds
├── .env.example            # Environment template without real credentials
├── .gitignore              # Ignore .env, virtual environments, and artifacts
├── Dockerfile              # AgentKit Runtime image
├── LICENSE                 # Apache 2.0
├── README.md               # Chinese guide
├── README_en.md            # English guide
├── agent.py                # Claude Agent SDK and FastAPI entrypoint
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
4. Docker for container verification.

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
| `SYSTEM_PROMPT` | Concise text response | Agent system prompt |
| `REQUEST_TIMEOUT_SECONDS` | `120` | Request deadline in `(0, 600]` seconds |

> **Protocol boundary**: AgentKit model-service documentation shows OpenAI-compatible examples for `MODEL_AGENT_API_BASE`. Such an address is not a drop-in `ANTHROPIC_BASE_URL`. Use it only after confirming Claude Code/Anthropic Messages API support; an OpenAI `/v1/chat/completions` endpoint is not compatible.

`.env` is excluded by both `.gitignore` and `.dockerignore`. Never put real credentials in source code, Dockerfiles, YAML, or documentation.

### Debugging

Run offline tests without model credentials:

```bash
python -m unittest discover -s tests -v
```

Start the local server. It loads `.env` from the current directory, while existing shell variables take precedence:

```bash
python agent.py
```

From another terminal:

```bash
curl -sS http://127.0.0.1:8000/ping

curl -sS http://127.0.0.1:8000/invoke \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"Explain rainbows in one sentence."}'
```

Edit `options()` in `agent.py` to customize behavior:

- Change `system_prompt` for instructions.
- Change `model`, `max_turns`, or the timeout to adjust execution bounds.
- `tools=[]` restricts the actual tool set. `allowed_tools` only auto-approves tools and is not a standalone allowlist.
- Filesystem, Shell, MCP, or multi-turn support requires explicit isolation, persistence, and security changes—not just removal of one restriction.

To debug in the same container environment used by AgentKit:

```bash
docker build -t claude-agent-sdk:local .
docker run --rm --env-file .env -p 127.0.0.1:8000:8000 claude-agent-sdk:local
```

## AgentKit Deployment

### 1. Check CLI and Cloud Credentials

This sample uses the `release` workflow in AgentKit CLI `1.0.0`:

```bash
agentkit --version
agentkit --provider volcengine whoami
```

If necessary, use your organization's console login flow with `agentkit --provider volcengine login --console`, or provide cloud credentials through protected environment variables. Cloud management credentials and model API keys are separate.

The defaults are Volcengine `cn-beijing`, project `default`, and Runtime name `claude-agent-sdk`. Change them in `.agentkit/agentkit.yaml` before deployment if needed.

### 2. Configure Runtime Environment Variables

The CLI reads `.env` during release and injects values referenced by `.agentkit/agentkit.yaml`. Only variable references such as `${ANTHROPIC_API_KEY}` are committed; plaintext credentials are not.

The release configuration supports API keys, Bearer tokens, and custom base URLs without YAML changes. For direct Anthropic access, set only the API key. For a compatible gateway, set its token and base URL as required and leave the API key empty. A trusted credential-injecting proxy may need only a base URL. The application rejects requests when all three are empty instead of misreporting missing configuration as an upstream failure.

### 3. Build and Release

Run separate steps to distinguish build failures from Runtime failures:

```bash
agentkit release build
agentkit release apply
agentkit runtime show claude-agent-sdk --region cn-beijing
```

Alternatively, `agentkit release` runs both steps. The root Dockerfile takes precedence over a generated Dockerfile. The application listens on `0.0.0.0:8000`, and the Runtime gateway uses `key_auth`.

> **Sensitive output**: `runtime show` in AgentKit CLI 1.0.0 prints environment-variable values, including model tokens. Do not paste its output into tickets, chats, or public logs; redact credentials before sharing.

### 4. Invoke and Troubleshoot

```bash
agentkit invoke run "Explain rainbows in one sentence." \
  --runtime-id claude-agent-sdk

agentkit runtime logs claude-agent-sdk --region cn-beijing --limit 200
agentkit runtime versions claude-agent-sdk --region cn-beijing
```

Add `--raw` to `invoke run` for the unmodified response. A successful business invocation proves the model path; a successful build or Ready Runtime alone does not.

After code changes, rerun `agentkit release build` and `agentkit release apply`. For model-only `.env` changes, rerun `agentkit release apply`. Roll back to an existing version with:

```bash
agentkit runtime release claude-agent-sdk --rev <revision> --region cn-beijing
```

Use `agentkit runtime attach claude-agent-sdk` for instance-level debugging. Terminal edits are not written back to local source or the image; rebuild and release persistent changes.

The default `min_instance: 0` permits scale-to-zero and can cause cold starts. Set it to `1` for a warm instance. AgentKit CLI 1.0.0 requires Runtime `max_concurrency` to be at least 10, so `MODEL_CONCURRENCY_LIMIT = 2` in `agent.py` caps active Claude CLI subprocesses at two. Excess requests wait within the same overall deadline. Measure memory before increasing concurrency.

## Example Prompts

- Explain rainbows in one sentence.
- Give three reasons unit tests should not call a real model.
- Rewrite “requests must not share temporary files” as an engineering rule.

## Expected Output

The response contract is shown below; the model generates the actual answer text:

```json
{
  "response": "A rainbow is a colored arc formed when sunlight is refracted, reflected, and dispersed in raindrops."
}
```

Offline tests cover tool restrictions, actual CLI argument rendering, input boundaries, workspace cleanup, concurrency limits, missing configuration, timeouts, and error redaction:

```text
Ran 11 tests
OK
```

## FAQ

### Why do I see `Not logged in` or `Invalid API key`?

Check that `.env` is in the current directory, variables reached the Runtime, and the key, base URL, and model belong to the same access method. Do not reuse a personal Claude subscription's OAuth login as product credentials.

### Why does a model gateway return 404 or a protocol error?

Confirm that it implements the Anthropic Messages API rather than only OpenAI Chat Completions. Use the address supplied for Claude Code/Anthropic SDK clients, without appending a concrete `/v1/messages` path.

### Why are upstream details hidden from callers?

The default redaction prevents prompts, credentials, and provider responses from leaking to callers. Use local console output or `agentkit runtime logs`, and protect logs according to your data policy.

### Does this sample support multi-turn conversations?

No. Like the AWS reference, every request is an independent single turn and temporary state is removed. Multi-turn support requires a separate `ClaudeSDKClient` or SessionStore design with durable storage; it cannot rely on the temporary directory.

### How do I enable tools?

Update `tools`, permission mode, and workspace policy together in `options()`. Reassess the container user, network egress, concurrency, and credential isolation. A system prompt is not an authorization control.

## License

This project is licensed under Apache 2.0.
