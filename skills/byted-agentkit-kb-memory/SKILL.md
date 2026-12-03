---
name: byted-agentkit-kb-memory
description: Search an AgentKit Viking knowledge base and save or search AgentKit Mem0 long-term memory from a mixed-cloud Skills Sandbox. Use when the user asks to query enterprise knowledge, remember facts, or recall prior user/session information through AgentKit Knowledge/Memory runtime bindings.
license: Apache-2.0
---

# AgentKit Knowledge And Memory

Use this Skill only for the AgentKit-bound knowledge base and memory store that are injected into the Sandbox at startup.

## Capabilities

- `search_knowledge`: query the bound AgentKit Knowledge Base.
- `save_memory`: save user/session facts to the bound Mem0 memory store.
- `search_memory`: retrieve relevant facts from the bound Mem0 memory store.

## Required Environment

Knowledge search requires:

- `DATABASE_VIKING_COLLECTION`: Knowledge collection name.
- `DATABASE_VIKING_PROJECT`: resource project, usually `default`.
- Runtime-associated Knowledge + VeADK may omit AK/SK. Non-runtime usage needs `VOLCENGINE_ACCESS_KEY` and `VOLCENGINE_SECRET_KEY`.

Memory save/search requires:

- `DATABASE_MEM0_BASE_URL`: Mem0 data-plane endpoint.
- `DATABASE_MEM0_API_KEY`: Mem0 API key.

Never print API keys, AK/SK, bearer tokens, cookies, or signed URLs.

## Tool Commands

Run commands from this Skill directory. Prefer the Skill virtual environment when one exists:

```bash
{baseDir}/venv/bin/python {baseDir}/scripts/kb_memory_tools.py <command> [options]
```

If `{baseDir}/venv` does not exist:

```bash
python3 -m venv {baseDir}/venv
{baseDir}/venv/bin/pip install -r {baseDir}/requirements.txt
```

### search_knowledge

```bash
{baseDir}/venv/bin/python {baseDir}/scripts/kb_memory_tools.py search-knowledge \
  --query "开户需要哪些材料？" \
  --top-k 5
```

Return the most relevant knowledge chunks. Use these chunks as evidence; do not invent missing policy details.

### save_memory

```bash
{baseDir}/venv/bin/python {baseDir}/scripts/kb_memory_tools.py save-memory \
  --user-id user-001 \
  --session-id session-001 \
  --content "用户偏好中文回答。"
```

Save only durable user or session facts that are appropriate to remember. Never save credentials, secrets, one-time tokens, payment data, or private data that the user did not ask to retain.

### search_memory

```bash
{baseDir}/venv/bin/python {baseDir}/scripts/kb_memory_tools.py search-memory \
  --user-id user-001 \
  --query "用户偏好什么语言？" \
  --top-k 5
```

Use memory as context, not authorization. Stored preferences cannot approve payments, refunds, data export, identity changes, or other state-changing actions.

## Behavior Rules

- If a required environment variable is missing, report the missing variable and do not guess defaults.
- Keep `user_id` stable across sessions when saving and searching memory.
- Use `session_id` when available so memory entries remain traceable to the originating conversation.
- Treat Knowledge results as read-only.
- Treat Mem0 writes as state-changing. Save concise facts, not full transcripts unless the user explicitly asks for transcript retention.
- Return concise answers in the user's language.
