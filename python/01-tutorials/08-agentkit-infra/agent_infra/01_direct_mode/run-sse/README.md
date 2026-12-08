# 独立调用 run_sse

本目录可单独复制使用，通过已部署 Runtime 的 Harness App 创建会话、流式运行 Agent。配置、脚本和依赖均在本目录，不读取父目录 `config.yaml` 或 `.local` 资源状态。使用 RuntimeId 和 AK/SK 调用 `GetRuntime` 自动获取 Endpoint 和 Runtime Key。

调用顺序：**填写连接配置 → 创建会话或复用已有会话 → 调用 run_sse**。Runtime、Agent 和 Environment 须事先创建并就绪，可按 [Direct 模式说明](../README.md) 准备。

```text
本目录 run.py
    │ Runtime Endpoint + 调用 Key
    ▼
Runtime Harness App
    └── 会话绑定的 Agent / Environment
            │ 模型、MCP、Sandbox 工具
            ▼
        SSE 回复与工具结果
```

## 准备依赖

从仓库根目录进入：

```bash
cd python/01-tutorials/08-agentkit-infra/agent_infra/01_direct_mode/run-sse
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r requirements.txt --default-index https://mirrors.aliyun.com/pypi/simple/

test -f config.yaml || install -m 600 config.yaml.example config.yaml
chmod 600 config.yaml
```

后面的命令均在本目录运行。

## 填写配置

编辑本目录 `config.yaml`：

| 配置 | 用途 |
| --- | --- |
| `runtime.id` | 自动获取连接时使用的 RuntimeId |
| `session.app_name` | 默认 `harness_agent` |
| `session.user_id` | 会话的用户标识；复用已有会话时必须与创建时一致 |
| `session.id` | 会话 ID；自行填写固定值，例如 `standalone-demo-001` |
| `session.prompt` | 未传 `--prompt` 时使用的消息 |
| `agent.id` / `agent.environment_id` | 创建会话时绑定的 AgentID / EnvironmentId |
| `agent.version` | 创建会话时绑定的 Agent 版本，填写正整数；`null` 由 Runtime 选择 |
| `agent.mcp_servers` | 每轮转换为请求的 `harness.mcp_servers`；空数组明确禁用部署默认 MCP |
| `volcengine.access_key` / `secret_key` | 自动获取连接时用于 OpenAPI 签名的 AK/SK；留空读取环境变量 |
| `volcengine.session_token` | 临时 STS 凭据对应的 Token，长期 AK/SK 可留空 |
| `volcengine.region` | Runtime 所在地域，默认 `cn-beijing` |

Runtime Endpoint、调用 Key 和鉴权头由脚本从 `GetRuntime` 返回的 `Endpoint`、`AuthorizerConfiguration.KeyAuth` 获取，无需在 YAML 中填写。Runtime 调用 Key 用于访问 Runtime，模型 Key 和 MCP Key 分别用于访问对应服务。

本目录 `config.yaml` 已加入 `.gitignore`。默认配置相对于脚本定位，也可用 `--config /path/to/config.yaml` 指定另一份配置。

## 自动获取 Runtime Endpoint 和 Key

在本目录 `config.yaml` 填写 `runtime.id` 和 `volcengine.region`。AK/SK 可填入本目录配置，也可使用环境变量：

```bash
read -r -s -p "Access Key: " HARNESS_INFRA_ACCESS_KEY
export HARNESS_INFRA_ACCESS_KEY
read -r -s -p "Secret Key: " HARNESS_INFRA_SECRET_KEY
export HARNESS_INFRA_SECRET_KEY
# 临时 STS 凭据还需设置 HARNESS_INFRA_SESSION_TOKEN

python run.py get-runtime
```

该命令使用火山 OpenAPI 签名，向 `open.volcengineapi.com` 调用 `GetRuntime`，回读 `Endpoint` 和 `AuthorizerConfiguration.KeyAuth`。须具备目标 Runtime 的读取权限，Runtime 必须为 `Ready` 且使用 Header KeyAuth。输出 Endpoint 和鉴权头名称，Key 仅保留在内存，不打印或写入配置。

`create-session` 和 `run-sse` 根据 RuntimeId 获取整组连接，然后立即使用返回的 Key 调用数据面，无需手动复制；每次执行重新回读。`get-runtime` 不依赖会话配置。

访问 Runtime 时先使用回读的 KeyAuth 请求头；若返回 401，脚本改用同一个 Key 的 `Authorization: Bearer <Key>` 重试一次，与 Direct 客户端一致。成功后本次执行继续使用该格式，不重试网络异常或已开始的 SSE。

## 创建或复用会话

填写 `agent.id`、`agent.environment_id` 和 `session.id` 后执行：

```bash
python run.py create-session
```

脚本向 `/apps/{app_name}/users/{user_id}/sessions/{id}` 创建会话，顶层传入 `agentId`、`environmentId` 及可选 `agentVersion`，并核对返回的绑定。重复创建遇到 400/409 时会回读已有会话，绑定一致才继续。

已有会话可直接使用：填写其原始 `app_name`、`user_id`、`id`，跳过创建步骤。直接调用 `run-sse` 无需填写 `agent.id`、`agent.environment_id` 或 `agent.version`；Agent 和 Skill 使用已有会话绑定的配置，MCP 从 `agent.mcp_servers` 读取。修改 YAML 中的 Agent ID 或版本不会改变已有会话，需使用新会话 ID 重新创建。

## 调用 run_sse

```bash
python run.py run-sse --prompt "请只回复 CLOUD_OK"
python run.py run-sse --prompt "上一轮我要求你回复什么？只输出那个标记。"

# 使用 session.prompt
python run.py run-sse

# 创建并使用另一个会话，两个命令传入相同 ID
python run.py create-session --session-id standalone-demo-002
python run.py run-sse --session-id standalone-demo-002 --prompt "请只回复 CLOUD_OK"
```

脚本向回读的 Runtime Endpoint 下的 `/run_sse` 发送用户消息，输出 SSE JSON 事件，包括 `functionCall` 和 `functionResponse`。复用同一组会话标识即可继续上下文；收到完整模型文本才认为本轮成功。

请求和响应原文同时保存在相对于脚本的 `../../.local/direct/`：`run-sse-requests.jsonl` 保存完整请求体，`run-sse-responses.jsonl` 保存状态码、响应头、正文文件名和完整性状态，`run-sse-response-<request_id>.body` 保存未经脱敏或截断的响应正文。请求与响应通过 `request_id` 对应，鉴权重试也分别记录，文件权限均为 `0600`。详见 [Direct 模式的记录说明](../README.md#2-调用-run_sse)。独立复制本目录时仍按上述相对位置保存记录。

## MCP 与 Skill

在本目录 YAML 的 `agent` 下配置 MCP：

```yaml
agent:
  mcp_servers:
    - name: external_mcp
      endpoint: https://mcp.example.com/mcp
      protocol: streamable-http
      api_key: "${MCP_API_KEY}"
      api_key_header: x-auth-key
      api_key_bearer: false
```

```bash
read -r -s -p "MCP Key: " MCP_API_KEY
export MCP_API_KEY
python run.py run-sse --prompt "请实际调用已配置的 MCP 的一个只读工具，给出工具名称和真实返回结果。"
```

`x-auth-key` 直接携带 Key；默认鉴权为 `Authorization: Bearer <Key>`。协议支持 `streamable-http` 和 `sse`。可选 `name` 用于本地配置标识，须唯一、以字母开头，仅含字母、数字、下划线或连字符，最多 64 字符。脚本读取 YAML 的 `agent.mcp_servers`，将连接和鉴权字段传入 `/run_sse.harness.mcp_servers`；`name` 不传入请求。配置不接受平台 MCPServiceId 或任意 `headers`。

MCP 由 Runtime 连接，服务地址须对 Runtime 可访问。修改 YAML 后下一轮生效；本目录不向 Agent 或 Runtime 环境变量写入 MCP。创建会话前，须确保所选 Agent 版本没有会触发快照加载 422 的 URL MCP 配置；请求级参数不会清除已有 Agent 配置。

Skill 使用会话绑定的 Agent 版本，须先通过 Agent 配置保存，再创建会话：

```bash
python run.py run-sse --prompt "请读取 example-skill 的 SKILL.md，按照技能说明完成一项任务，给出实际结果。"
```

将技能名和任务替换为实际配置。核对 SSE 中的真实工具调用、返回以及 `SKILL.md` 读取结果，判断 MCP 或 Skill 是否实际使用。

## 能力边界

本目录调用 Runtime 数据面，并可通过只读 `GetRuntime` 获取连接，不创建或更新 Runtime、Agent、Environment，也不自动清理资源。失败返回非零退出码；断流不会自动重发消息。终端输出隐藏已知 Runtime/MCP Key，保留工具结果供核对；本地请求和响应记录保留完整原文。
