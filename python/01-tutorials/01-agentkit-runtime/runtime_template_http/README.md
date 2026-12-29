# 火山引擎 Runtime 快速创建与生命周期 HTTP 示例

使用 `--project-name <name>`、`HARNESS_INFRA_PROJECT_NAME`（兼容
`AGENTKIT_PROJECT_NAME`）或 YAML 顶层 `project_name`，按此顺序优先。
`CreateRuntimeTemplate` 和 `ListRuntimes` 在签名前发送 `ProjectName`；
创建省略为 `default`，列表省略查询账号范围，分页保持相同项目。
Get/Update/Delete 按 `RuntimeId` 定位，不发送项目或 Workspace 选择器。
状态记录创建项目与签名入口，不改变 YAML 的列表筛选配置。
`--min-replicas 0` 或 YAML 中 `min_replicas: 0` 允许缩容至零。

存储可通过 `--session-store-id`、`AGENTKIT_SESSION_STORE_ID` 或
`runtime_template.session_store_id` 引用已 Ready 的 SessionStore，
也可提供数据库环境变量。该引用与 `DATABASE_POSTGRESQL_*` /
`DATABASE_MYSQL_*` 环境变量互斥；两种来源都省略时创建失败。

[BytePlus English](README_en.md)

本示例通过火山引擎 TOP HTTP 接口完成 Runtime 快速创建与生命周期，不依赖
AgentKit SDK：

1. `CreateRuntimeTemplate`
2. `GetRuntime`
3. `ListRuntimes`
4. `UpdateRuntime`
5. `DeleteRuntime`

旧脚本文件名保留兼容。`CreateRuntimeTemplate` 现在只返回 `RuntimeId`，
原四个 RuntimeTemplate 查询、列表、更新、删除 Action 已下线。

请求使用 API Version `2025-10-30`，发送至
`https://open.volcengineapi.com`。接口字段和边界来自 `akx` 仓库
`origin/master:docs/harness-infra/api/runtime-template-api.md`。

## 1. 安装依赖

```bash
cd python/01-tutorials/01-agentkit-runtime/runtime_template_http
uv venv --allow-existing
uv pip install -r requirements.txt \
  --index-url https://mirrors.aliyun.com/pypi/simple/
source .venv/bin/activate
```

## 2. 创建配置文件

```bash
cp -n config.yaml.example config.yaml
chmod 600 config.yaml
```

填写 `config.yaml` 中的火山引擎 AK/SK、Region 和 `runtime_template` 创建规格。
脚本默认从自身目录读取配置，不受启动目录影响；也可使用 `--config <path>`
或 `AGENTKIT_RUNTIME_TEMPLATE_CONFIG` 指定其他文件。

`runtime_template.name_prefix` 会自动追加 UTC 时间和随机后缀，避免复用已删除的
模板名称。CLI 参数可显式覆盖对应 YAML 字段。

配置中的 `role_name` 为空时，示例会复用账号中的
`AgentKitDefaultRuntimeAccess` 角色；角色不存在时自动创建，并附加同名系统
策略。显式角色必须已存在，示例不会修改其信任策略或权限。使用 STS 临时 AK/SK
时，还需提供同一次签发的 `volcengine.session_token`；长期 AK/SK 可留空。非空的
YAML 值优先，留空时读取 `VOLCENGINE_AGENTKIT_SESSION_TOKEN` 或
`VOLCENGINE_SESSION_TOKEN`。

## 3. 预览创建请求

`--dry-run` 不读取凭据、不访问网络，也不更新配置中的运行时状态：

```bash
python 01_create_runtime_template.py --dry-run --json
```

## 4. 创建并等待 Ready

```bash
python 01_create_runtime_template.py --wait
```

`image_url: null` 且 `runtime: {}` 时使用服务端默认镜像、端口和启动命令。
只有镜像真实存在且当前账号可拉取时才配置 `image_url`。

`Envs` 会由服务明文保存，只能放普通配置，禁止写入 API
Key、Token 或密码。

创建受理后立即将 `RuntimeId` 写入 `runtime_template.id`；此时响应没有状态，
`status` 留空。`--wait` 使用 `GetRuntime` 等待 Ready，再保存实际状态。
配置节点名 `runtime_template` 保留兼容，后续命令自动读取其中的 Runtime ID。

## 5. 查询和分页

```bash
python 02_get_runtime_template.py
python 03_list_runtime_templates.py --max-results 1 --all
```

只查询单页时，响应中的 `NextToken` 可继续传给
`--next-token '<previous-next-token>'`。

## 6. 更新 Description 和 Tags

```bash
python 04_update_runtime_template.py \
  --description '更新后的描述' \
  --meta '{"purpose":"review"}' \
  --wait
```

脚本调用 `UpdateRuntime`，`--meta` 转换为 `Tags: [{"Key": ..., "Value": ...}]`，
只发送 `RuntimeId` 和选择的 `Description` / `Tags`，不发送 `UpdateMask`、
`Meta`、`ClientToken`。更新受理后通过 `GetRuntime` 回读状态。

清空描述和元数据可执行：

```bash
python 04_update_runtime_template.py \
  --clear-description \
  --clear-meta
```

## 7. 删除并验证

删除前清理引用该 Runtime 的 Session 和其他工作负载：

```bash
python 05_delete_runtime_template.py \
  --reason '教程资源清理' \
  --wait
```

`--wait` 会持续调用 Get，直到服务返回 `404 ResourceNotFound`；确认删除后，
脚本自动清空 `config.yaml` 中的 `id/status/endpoint`。未使用 `--wait` 时保留
状态，以便继续查询；删除请求仅发送 `RuntimeId`，`--reason` 仅作本地兼容参数。

## 幂等重试

只有 `CreateRuntimeTemplate` 使用 `ClientToken`，结果不明确时复用原 token
和完全相同的参数。`UpdateRuntime` / `DeleteRuntime` 不支持该字段，不自动重放
写请求；先查询状态再决定是否重试。读请求允许有限重试。

## 状态、安全和测试

运行时只将签名入口、RuntimeId 和 Status 写回 `config.yaml`，不保存
响应中的 `Envs` 或完整请求体，配置权限固定为 `0600`。可用
`AGENTKIT_RUNTIME_ID` 或 `--runtime-id` 显式选择 Runtime。
原 `--runtime-template-id` 参数名仍可使用，但值必须是 RuntimeId。

```bash
uv run --with-requirements requirements.txt \
  python -m unittest discover -s tests -v
```

| 环境变量 | 默认值 | 用途 |
| --- | --- | --- |
| `AGENTKIT_RUNTIME_TEMPLATE_CONFIG` | `./config.yaml` | YAML 配置路径 |
| `AGENTKIT_HTTP_TIMEOUT_SECONDS` | `30` | 单次 HTTP 超时 |
| `AGENTKIT_HTTP_ATTEMPTS` | `3` | 网络错误、429、503 最大尝试次数 |
| `AGENTKIT_POLL_INTERVAL_SECONDS` | `5` | 轮询间隔 |
| `AGENTKIT_POLL_TIMEOUT_SECONDS` | `900` | 轮询总超时 |

详细契约见 [doc/runtime_template_contract.md](doc/runtime_template_contract.md)。
