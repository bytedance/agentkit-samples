# BytePlus Runtime Quick Create and Lifecycle HTTP Example

Select a project with `--project-name <name>`, `HARNESS_INFRA_PROJECT_NAME`
(also `AGENTKIT_PROJECT_NAME`), then top-level YAML `project_name`, in that order.
CreateRuntimeTemplate and ListRuntimes send ProjectName before signing.
Creation defaults to `default`; an omitted list project keeps account scope.
Pagination keeps the same project. Get/Update/Delete use RuntimeId without
project or Workspace selectors. Local state records the creation project and
endpoint without changing the configured list scope.
`--min-replicas 0` or YAML `min_replicas: 0` enables scaling to zero.

Storage can use a Ready SessionStore reference via
`--session-store-id`, `AGENTKIT_SESSION_STORE_ID`, or
`runtime_template.session_store_id`, or database environment variables.
The reference cannot be combined with `DATABASE_POSTGRESQL_*` /
`DATABASE_MYSQL_*` environment variables. Creation fails if both sources are omitted.

[火山引擎中文](README.md)

This example calls Runtime quick creation and lifecycle through the BytePlus
TOP HTTP endpoint without the AgentKit SDK:

1. `CreateRuntimeTemplate`
2. `GetRuntime`
3. `ListRuntimes`
4. `UpdateRuntime`
5. `DeleteRuntime`

Script filenames remain compatible. The four old RuntimeTemplate management
Actions have been retired; quick creation now returns only `RuntimeId`.

Requests use API Version `2025-10-30` and are sent to
`https://agentkit.ap-southeast-1.byteplusapi.com`. The field-level contract follows
`akx origin/master:docs/harness-infra/api/runtime-template-api.md`.

## 1. Install Dependencies

```bash
cd python/01-tutorials/01-agentkit-runtime/runtime_template_http
uv venv --allow-existing
uv pip install -r requirements.txt \
  --index-url https://mirrors.aliyun.com/pypi/simple/
source .venv/bin/activate
```

## 2. Create the Configuration File

```bash
cp -n config.yaml.example config.yaml
chmod 600 config.yaml
```

Set the `runtime_template` creation specification in `config.yaml`. The scripts
resolve this file relative to their own directory, independently of the current
working directory. Use `--config <path>` or
`AGENTKIT_RUNTIME_TEMPLATE_CONFIG` to select another file. CLI arguments
override the corresponding YAML values.

The included control-plane fields target Volcengine. For BytePlus, keep the
RuntimeTemplate specification in YAML and provide the BytePlus endpoint and
credentials through the existing provider variables:

```bash
export AGENTKIT_CLOUD_PROVIDER=byteplus
export BYTEPLUS_ACCESS_KEY='<access-key>'
export BYTEPLUS_SECRET_KEY='<secret-key>'
# Optional for STS temporary credentials
export BYTEPLUS_SESSION_TOKEN=<Your Session Token>
export BYTEPLUS_AGENTKIT_REGION=ap-southeast-1
```

`runtime_template.name_prefix` receives a UTC timestamp and random suffix
automatically because deleted template names cannot be reused.

Set `runtime_template.role_name` to a pre-created Runtime execution role in the
current account. This example does not create or modify BytePlus IAM roles.
For Volcengine STS temporary credentials, also set `volcengine.session_token`
in `config.yaml` (optional; empty falls back to the corresponding environment
variable). For BytePlus, continue to provide temporary credentials through
`BYTEPLUS_AGENTKIT_SESSION_TOKEN`.

## 3. Preview Create

`--dry-run` does not load credentials, access the network, or update runtime
state in the configuration:

```bash
python 01_create_runtime_template.py --dry-run --json
```

## 4. Create and Wait for Ready

```bash
python 01_create_runtime_template.py --wait
```

When YAML contains `image_url: null` and `runtime: {}`, the service defaults
are used. Supply an image only when the current account can pull it.

The service stores `Envs` in plaintext. Never put API
keys, tokens, passwords, or other secrets in this field.

Once Create is accepted, the script saves `RuntimeId` to `runtime_template.id`.
Status remains empty until Get returns it; `--wait` polls `GetRuntime` until Ready.
The YAML node name is retained for compatibility and now stores Runtime state.

## 5. Get and Paginate

```bash
python 02_get_runtime_template.py
python 03_list_runtime_templates.py --max-results 1 --all
```

For a single page, pass the returned cursor to
`--next-token '<previous-next-token>'`.

## 6. Update Description and Tags

```bash
python 04_update_runtime_template.py \
  --description 'Updated description' \
  --meta '{"purpose":"review"}' \
  --wait
```

The script calls `UpdateRuntime`. `--meta` becomes a `Tags` array with `Key` and
`Value` fields. Requests contain `RuntimeId` and the selected Description/Tags,
without UpdateMask, Meta, or ClientToken. GetRuntime reads the actual state.

To clear description and metadata:

```bash
python 04_update_runtime_template.py \
  --clear-description \
  --clear-meta
```

## 7. Delete and Verify

Remove Session and other workload references to the Runtime before deletion:

```bash
python 05_delete_runtime_template.py \
  --reason 'Tutorial resource cleanup' \
  --wait
```

`--wait` calls Get until the service returns `404 ResourceNotFound`. After
confirmation, the script clears `id/status/endpoint` in `config.yaml`. Without
`--wait`, state remains available for recovery. Delete sends only RuntimeId;
`--reason` is retained as a local compatibility option.

## Idempotent Retries

Only quick creation uses ClientToken; reuse it with the identical body when
recovering an uncertain result. UpdateRuntime and DeleteRuntime do not support
ClientToken and writes are not replayed automatically. Reads allow bounded retries.

## State, Security, and Tests

At runtime, only the signing endpoint, RuntimeId, and Status are written back to
`config.yaml`. Response `Envs` and complete request bodies are not persisted.
The configuration mode is fixed at `0600`. Select a Runtime explicitly with
`AGENTKIT_RUNTIME_ID` or `--runtime-id`. The old `--runtime-template-id` option
accepts a RuntimeId for command-line compatibility.

```bash
uv run --with-requirements requirements.txt \
  python -m unittest discover -s tests -v
```

| Variable | Default | Purpose |
| --- | --- | --- |
| `AGENTKIT_RUNTIME_TEMPLATE_CONFIG` | `./config.yaml` | YAML config path |
| `AGENTKIT_HTTP_TIMEOUT_SECONDS` | `30` | Per-request timeout |
| `AGENTKIT_HTTP_ATTEMPTS` | `3` | Attempts for network errors, 429, and 503 |
| `AGENTKIT_POLL_INTERVAL_SECONDS` | `5` | Poll interval |
| `AGENTKIT_POLL_TIMEOUT_SECONDS` | `900` | Overall poll timeout |

See [doc/runtime_template_contract.md](doc/runtime_template_contract.md) for
the contract boundaries.
