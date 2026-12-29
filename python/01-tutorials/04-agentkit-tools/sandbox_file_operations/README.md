# 沙箱文件操作示例

通过 AgentKit SDK 创建沙箱实例（Session），再使用 `requests` 直接调用实例的
`/v1/file/*` 数据面接口，完成建目录、上传、查询、读取、下载和清理。
每个操作都有独立的编号脚本，沿用同目录其他沙箱示例的 ToolId、SessionId 和本地状态文件约定。

英文说明见 [README_en.md](README_en.md)。

## 前置条件

- Python 3.10+。
- 已有 AgentKit 沙箱模板（Tool），其镜像支持 `/v1/file/*`，例如提供该接口的 AIO 沙箱。
- 具有 `CreateSession`、`GetSession`、`DeleteSession` 权限的账号凭据。
- 本机能够访问 AgentKit 控制面，以及 `GetSession.Endpoint` 返回的公网数据面地址。

Tool 是可复用的模板，Session 是实际运行实例。创建脚本使用已有 ToolId 创建 Session，
默认生命周期为 8 小时，等待其就绪并返回 Endpoint 后结束。

## 安装与配置

在仓库根目录执行：

```bash
cd python/01-tutorials/04-agentkit-tools/sandbox_file_operations
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r requirements.txt

export AGENTKIT_CLOUD_PROVIDER=volcengine
export VOLCENGINE_ACCESS_KEY="<your-access-key>"
export VOLCENGINE_SECRET_KEY="<your-secret-key>"
# 使用 STS 临时凭证时设置（可选）
export VOLCENGINE_SESSION_TOKEN=<Your Session Token>
export VOLCENGINE_AGENTKIT_REGION=cn-beijing
export AGENTKIT_TOOL_ID="<your-sandbox-template-id>"
```

`.env.example` 仅列出配置项；脚本不会自动加载 `.env`。STS 临时凭据还需设置
`VOLCENGINE_SESSION_TOKEN`。控制面凭据和站点解析由 SDK 负责。

BytePlus 配置方式与其他沙箱 SDK 示例相同：

```bash
export AGENTKIT_CLOUD_PROVIDER=byteplus
export BYTEPLUS_ACCESS_KEY="<your-access-key>"
export BYTEPLUS_SECRET_KEY="<your-secret-key>"
# 使用 STS 临时凭证时设置（可选）
export BYTEPLUS_SESSION_TOKEN=<Your Session Token>
export BYTEPLUS_AGENTKIT_REGION=ap-southeast-1
export AGENTKIT_TOOL_ID="<your-byteplus-sandbox-template-id>"
```

使用与账号、站点、地域匹配的 Tool；其 Session Endpoint 必须支持本文的文件接口。

## 运行顺序

下列命令均在本示例目录执行。示例自带 UTF-8 文件 `assets/hello.txt`。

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

默认远程目录为 `/tmp/agentkit-file-demo`，远程文件为该目录下的 `hello.txt`，
下载保存到本示例的 `downloads/hello.txt`。上传前请先创建目标父目录。
`cmp` 无输出且退出码为 0 表示本地原文件与下载文件一致；下载脚本同时输出字节数和 SHA-256。

| 脚本 | 接口 | 行为 |
| --- | --- | --- |
| `01_create_session.py` | `CreateSession` / `GetSession` | 创建实例，保存 ID，等待就绪和公网 Endpoint。 |
| `02_mkdir.py` | `POST /v1/file/mkdir` | 创建目录，传入 `parents: true`。 |
| `03_upload_file.py` | `POST /v1/file/upload` | multipart 上传本地文件，字段为 `file`、`path`。 |
| `04_query_files.py` | `POST /v1/file/list`、`POST /v1/file/stat` | 列出目录，再查询目标文件的大小、权限等详情。 |
| `05_read_file.py` | `POST /v1/file/read` | 用 JSON 读取文本内容，请求字段为 `file`。 |
| `06_download_file.py` | `GET /v1/file/download?path=...` | 流式下载二进制文件，完成后替换目标文件。 |
| `07_delete_file.py` | `POST /v1/file/delete` | 删除文件或空目录；`--recursive` 可删除非空目录。 |
| `08_delete_session.py` | `DeleteSession` / `GetSession` | 提交删除并等待 Deleted 或明确的资源不存在错误。 |

所有脚本支持 `--help`。文件脚本每次先调用 `GetSession`，检查实例就绪并取得当前 Endpoint；
不会从本地状态读取过期的数据面凭据。

## 自定义文件操作

```bash
python 02_mkdir.py --path /tmp/my-files
python 03_upload_file.py --local-file ./report.pdf --remote-path /tmp/my-files/report.pdf
python 04_query_files.py --path /tmp/my-files --file /tmp/my-files/report.pdf --recursive
python 06_download_file.py --remote-path /tmp/my-files/report.pdf --local-file ./downloads/report.pdf
python 07_delete_file.py --path /tmp/my-files/report.pdf
```

`05_read_file.py` 用于文本；PDF、图片、压缩包等使用下载接口取得原始字节。
下载默认拒绝覆盖已有本地文件，可添加 `--overwrite`。传输过程中先写同目录临时文件，
失败时删除临时文件，成功后替换目标文件。

目录列表可能返回 `data.truncated: true`，表示服务器返回的列表不完整。脚本保留该字段，
不会将其解释为全部文件。

## 复用已有实例

已有实例无需运行创建脚本，可使用一个新的状态文件路径并指定 API 返回的 SessionId：

```bash
export AGENTKIT_FILE_STATE=/tmp/my-sandbox-file-state.json
export AGENTKIT_TOOL_ID="<your-sandbox-template-id>"
export AGENTKIT_SESSION_ID="<SessionId>"
python 04_query_files.py --path /tmp --file /tmp/existing.txt
```

`SessionId` 是实例 ID，区别于创建请求中的逻辑会话 `UserSessionId`。
脚本检查环境变量与已有状态中的 ToolId、SessionId 是否一致，避免切换实例后继续操作原实例记录。

## 配置与状态

| 环境变量 | 默认值 / 用途 |
| --- | --- |
| `AGENTKIT_TOOL_ID` | 沙箱模板 ID；兼容 `AGENTKIT_SANDBOX_TOOL_ID`，同时设置时必须一致。 |
| `AGENTKIT_SESSION_ID` | 复用已有实例时指定；否则读取状态文件中的 `instance_id`。 |
| `AGENTKIT_FILE_STATE` | 默认是脚本目录的 `.sandbox_file_state.json`；自定义路径相对当前工作目录。 |
| `AGENTKIT_SESSION_TTL_SECONDS` | `28800`，创建实例的生命周期。 |
| `AGENTKIT_USER_SESSION_ID` | 默认生成唯一的 `file-demo-*` 逻辑会话 ID。 |
| `AGENTKIT_WAIT_TIMEOUT_SECONDS` | `600`，创建与删除等待超时。 |
| `AGENTKIT_POLL_INTERVAL_SECONDS` | `5`，控制面查询间隔。 |
| `AGENTKIT_FILE_HTTP_TIMEOUT_SECONDS` | `60`，文件 HTTP 请求及下载读取超时。 |
| `VOLCENGINE_AGENTKIT_REGION` / `BYTEPLUS_AGENTKIT_REGION` | 覆盖 SDK 地域；也支持 `AGENTKIT_REGION`。 |

状态原子写入，权限为 `0600`，仅保存实例 ID、模板 ID、状态和时间等信息，不保存 Endpoint 或凭据。
默认状态文件和 `downloads/` 已由仓库忽略；自定义状态路径需自行排除提交。
切换站点、地域或模板时使用独立状态文件。

创建在发送请求前保存 `create_requested`，返回实例 ID 后立即保存，等待就绪失败仍可用同一 ID 继续查询。
如果创建响应丢失，应通过控制面 `ListSessions` 按状态文件中的 `user_session_id` 找回实例，
确认并清理后再创建，避免覆盖未清理记录。
删除等待超时保留 `delete_requested`；可再次执行删除脚本确认状态。

## 数据面鉴权与接口参考

文件客户端保留 Endpoint 中的 `faasInstanceName`、`Authorization` 等查询参数，
将路径替换为 `/v1/file/<操作>`，下载时追加 `path`。
文件请求使用实例 Endpoint 的数据面鉴权；控制面 AK/SK 由 SDK 用于管理 Session。
输出中的鉴权查询参数脱敏，HTTP 请求保持原始参数。

接口契约依据 AIO Sandbox Daemon `0.6.0` 的 `/v1/openapi.json`：
建目录、查询、读取、删除为 JSON；上传为 multipart；下载返回原始二进制。
可将实例 Endpoint 的路径替换为 `/v1/docs` 或 `/v1/openapi.json` 查看该实例提供的契约，
并保留它的路由和鉴权查询参数。本文不包含具体实例的鉴权链接。

## 本地验证

```bash
uv pip install pytest ruff==0.11.12
python -m pytest -q tests
ruff check .
ruff format --check .
```

测试使用本机 HTTP 服务验证文件协议、multipart 字段、二进制往返、鉴权参数保留、
HTTP 和业务错误、下载失败清理，并用 SDK 响应模型模拟实例生命周期。
本地测试不会创建云端实例；线上验证需准备自己的账号和沙箱模板。

2026-12-01 使用火山 PROD 北京 Tool `t-yf0ogv124gn3yxdk61mj` 完成创建、建目录、
上传、查询、读取、下载、字节与 SHA-256 校验、文件和目录删除、实例删除的实测。
73 字节测试文件往返一致，两次测试创建的实例均已确认不存在，测试前已有实例保留。
首轮发现 SDK `0.8.7` 在 HTTP 错误时未填充 `ApiError.error_code`，删除脚本现在从
异常原因中的完整 JSON 提取错误码，仅将明确的资源不存在错误视为删除完成。
