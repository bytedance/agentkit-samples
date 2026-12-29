# Sandbox file operations

Create an AgentKit Sandbox Session with the SDK, then call the session's `/v1/file/*`
HTTP API using `requests`. Independent numbered scripts cover directory creation,
upload, listing and metadata, text reading, binary download, and cleanup.

See [README.md](README.md) for the Chinese guide.

## Prerequisites and setup

Prerequisites:

- Python 3.10 or later.
- An existing sandbox template supporting `/v1/file/*`.
- Account permissions to create, inspect, and delete sandbox sessions.
- Network access to the control plane and the session's public Endpoint.

From the repository root:

```bash
cd python/01-tutorials/04-agentkit-tools/sandbox_file_operations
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

For temporary credentials, also set `VOLCENGINE_SESSION_TOKEN`. `.env.example` lists
configuration fields; scripts do not load `.env` automatically. The SDK resolves
credentials and cloud provider.

For BytePlus, set `AGENTKIT_CLOUD_PROVIDER=byteplus`, `BYTEPLUS_ACCESS_KEY`,
`BYTEPLUS_SECRET_KEY`, and `BYTEPLUS_AGENTKIT_REGION=ap-southeast-1`. Use a template
belonging to that provider and region whose Endpoint supports the file API.

## Run the example

Run from this directory:

```bash
python 01_create_session.py
python 02_mkdir.py
python 03_upload_file.py
python 04_query_files.py
python 05_read_file.py
python 06_download_file.py
cmp assets/hello.txt downloads/hello.txt
python 07_delete_file.py
python 07_delete_file.py --path /tmp/agentkit-file-demo
python 08_delete_session.py
```

The remote directory defaults to `/tmp/agentkit-file-demo`, the remote file to
`hello.txt` within it, and the downloaded file to this sample's `downloads/hello.txt`.
Create the parent directory before uploading. Download reports the file size
and its SHA-256 digest.
All scripts support `--help`.

| Script | API |
| --- | --- |
| `01_create_session.py` | SDK `CreateSession`, then `GetSession` until ready with an Endpoint |
| `02_mkdir.py` | `POST /v1/file/mkdir`, JSON `path` and `parents: true` |
| `03_upload_file.py` | `POST /v1/file/upload`, multipart fields `file` and `path` |
| `04_query_files.py` | `POST /v1/file/list` and `POST /v1/file/stat` |
| `05_read_file.py` | `POST /v1/file/read`, JSON field `file` |
| `06_download_file.py` | `GET /v1/file/download`, query field `path` |
| `07_delete_file.py` | `POST /v1/file/delete`, JSON `path` and `recursive` |
| `08_delete_session.py` | SDK `DeleteSession`, then wait for Deleted or resource-not-found |

Each file script calls `GetSession` to check readiness and obtain a current Endpoint.
The client preserves routing and authentication query parameters such as
`faasInstanceName` and `Authorization` when constructing file API URLs.

## Custom paths and existing sessions

```bash
python 02_mkdir.py --path /tmp/my-files
python 03_upload_file.py --local-file ./report.pdf --remote-path /tmp/my-files/report.pdf
python 04_query_files.py --path /tmp/my-files --file /tmp/my-files/report.pdf --recursive
python 06_download_file.py --remote-path /tmp/my-files/report.pdf --local-file ./downloads/report.pdf
python 07_delete_file.py --path /tmp/my-files/report.pdf
```

Use the read script for text and download for binary files. Download refuses to
replace an existing local file unless `--overwrite` is supplied. Interrupted
downloads discard the temporary file and preserve the previous destination.
Directory listings may contain `data.truncated: true`; the script preserves this flag.
Pass `--recursive` to the delete-file script to delete a non-empty directory.

To reuse an existing instance, set `AGENTKIT_TOOL_ID`, `AGENTKIT_SESSION_ID` to the
API's instance SessionId, and `AGENTKIT_FILE_STATE` to a separate state path.
SessionId is different from the logical UserSessionId.

## State and configuration

State defaults to `.sandbox_file_state.json` next to the scripts. It is written
atomically with mode `0600`, without Endpoint credentials. State and downloads are
ignored by the repository. Use separate state files when changing provider, region,
template, or session.

- `AGENTKIT_FILE_STATE`: custom state path, relative to the current working directory.
- `AGENTKIT_SESSION_TTL_SECONDS`: default `28800` (8 hours).
- `AGENTKIT_USER_SESSION_ID`: optional logical ID; otherwise a unique ID is generated.
- `AGENTKIT_WAIT_TIMEOUT_SECONDS`: default `600`, for creation and deletion.
- `AGENTKIT_POLL_INTERVAL_SECONDS`: default `5`.
- `AGENTKIT_FILE_HTTP_TIMEOUT_SECONDS`: default `60`, for file HTTP requests and reads.
- `AGENTKIT_SANDBOX_TOOL_ID`: alternative ToolId variable; must match `AGENTKIT_TOOL_ID`.
- `AGENTKIT_REGION`: alternative to the provider-specific AgentKit region variable.

Creation records `create_requested` before sending and saves the returned SessionId
before waiting. If the response is lost, use control-plane `ListSessions` and the
recorded UserSessionId to locate and clean up the instance before creating again.
Deletion timeout retains `delete_requested`; rerun the deletion script to check it.

## API reference and validation

The file contract follows AIO Sandbox Daemon `0.6.0` `/v1/openapi.json`.
Replace an instance Endpoint's path with `/v1/docs` or `/v1/openapi.json` while
preserving its query parameters to inspect its API. Authentication query values are
redacted in output.

```bash
uv pip install pytest ruff==0.11.12
python -m pytest -q tests
ruff check .
ruff format --check .
```

Tests use a local HTTP server for file requests and SDK response models for lifecycle
simulation. They do not create cloud resources.

On 2026-12-01, the example passed a live run on Volcengine PROD in Beijing using
Tool `t-yf0ogv124gn3yxdk61mj`, including byte and SHA-256 verification of a 73-byte
file. Both test instances were confirmed deleted; the pre-existing session was
preserved. The first run exposed an SDK `0.8.7` HTTP error without `error_code`.
Deletion now extracts the precise error code from the cause's JSON envelope.
