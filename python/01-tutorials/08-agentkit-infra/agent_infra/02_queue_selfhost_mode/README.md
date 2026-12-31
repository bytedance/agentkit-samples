# 02 Queue SelfHosted：自托管 Dispatcher

会话和对话通过 APIG 访问 AgentKit 会话服务；工具 Work 由自托管 Dispatcher 消费。后端通过 `CreateTool` 和 `CreateRuntime` 部署，使用 OMA 轮询与 `x-api-key` 鉴权，实现位于 `../common/dispatcher.py`。

## 进入项目并配置 uv

从仓库根目录执行。后面的命令均在 `02_queue_selfhost_mode/` 中运行：

```bash
cd python/01-tutorials/08-agentkit-infra/agent_infra/02_queue_selfhost_mode
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r ../requirements.txt --default-index https://mirrors.aliyun.com/pypi/simple/

test -f ../config.yaml ||
  install -m 600 ../config.yaml.example ../config.yaml
```

编辑 `agent_infra/` 下的 `../config.yaml`，填写账号 AK/SK、地域、模型 ID、模型地址及 `agent.model[0].apiKeyName`（方舟 Key 名称）。模型地址和凭据写入 Agent，不注入 Runtime。使用环境变量提供 AK/SK 时，将 YAML 中的对应字段留空。Dispatcher 的连接信息由脚本从本轮运行状态提供。

## 逐步创建资源

按顺序执行以下命令。每步都可加 `--dry-run` 查看计划。实际执行会创建计费资源。

### 1. CreateRoute

```bash
python run.py create-route
```

为后续 APIG 会话准备 Endpoint。已有 Ready Endpoint 时复用；有多个时设置 `route.endpoint_id`，没有时设置 `route.apig_gateway_id` 后创建。

### 2. CreateEnvironment（SelfHosted）

```bash
python run.py create-environment
```

创建 `Config.Type=SelfHosted` 的 Environment，等待 `Active`。工具 Sandbox 由后续部署的 Dispatcher 按需启动。

### 3. CreateSessionStore

```bash
python run.py create-session-store
```

创建 `SERVERLESS_PG` 类型的 SessionStore，等待 `Ready` 并记录 `SessionStoreId`。

### 4. CreateRuntimeTemplate

```bash
python run.py create-runtime-template
```

准备 IAM 执行角色，用 `SessionStoreId` 创建模型 Runtime，再用 `GetRuntime` 等待 `Ready`。

### 5. CreateAgent

```bash
python run.py create-agent
```

确认 Environment 为 `Active`、Runtime 为 `Ready`，在 `CreateAgent` 中传入本轮 `RuntimeId` 和 `EnvironmentId`。队列使用 akx 的独立 `Model`、`System`、`Tools`、`Skills`、`McpServers`、`KnowledgeContexts` 字段，不发送 `Payload`。`update-agent` 使用相同字段；模型、Skill 和 MCP 不通过 Runtime 环境变量配置。核验服务端绑定后记录 `AgentID` 和 `AgentVersion`。

模型取 `agent.model[0]`，映射为 `Model.Id / BaseUrl`；方舟 `apiKeyName` 在创建 Session 时关联。`systemPrompt` 与 `soul` 合并为 `System`。MCP 定义映射为 `Type: url`，并为缺少工具集的服务添加对应 `mcp_toolset`；显式工具策略保持原值。`webSearch` 开启时补充缺少的 `web_search` 工具。

Skills 必须使用已注册的 `custom / anthropic` 引用；外部 ZIP 不能直接用于队列。先注册后填写，例如 `type: custom`、`skillId: ss-example.s-example`、`version: v1`，或清空 `skills`。不兼容的外部包会在提交 CreateAgent 前报错。旧轮次仅有 Payload 时，调整配置后执行 `update-agent`，并创建新 Session 使用新版本。

注册外部 ZIP 时，先将包解压到包含 `SKILL.md` 的本地目录，再使用 AgentKit CLI 上传到同账号的技能空间：

```bash
agentkit skills upload /absolute/path/to/skill --source agentkit \
  --skill-space-id ss-your-space --region cn-beijing --project default --json
```

这里必须显式指定 `--source agentkit`；CLI 上传默认源是 `ark_ma`。用上传返回的真实 Skill ID 和版本填写 `agent.skills`，不要把 ZIP URL 填入 `skillId`。已有空间使用点号引用 `ss-your-space.s-returned-id`，以实际返回的版本替换 `v1`。运行时会按固定版本读取元数据并下载 ZIP；AKX 的 `/v1/skills` 数据面只提供版本查询和下载，不提供包注册接口。上传由上游 `CreateSkill` 完成。

### 6. CreateAPIKey

```bash
python run.py create-api-key
```

为本轮 Endpoint 和 Environment 签发 Environment API Key。明文保存在本模式私有的 `../.local/queue-selfhost/environment-key.json`，供 Dispatcher 和 APIG 会话调用使用；`cleanup` 成功后移除。

## 启动 Dispatcher 并对话

```bash
python run.py dispatcher
python run.py create-session
python run.py run-sse --prompt "请只回复 SELFHOST_OK"
python run.py run-sse --prompt "上一轮我要求你回复什么？只输出标记。"
```

`dispatcher` 创建 Tool 和独立 Runtime，等待两者 `Ready`。Runtime 注入 `MANAGED_AGENT_API_MODE=oma`、`MANAGED_AGENT_AUTH_HEADER=x-api-key`，以及本轮 APIG 地址、Environment ID 和 Environment Key。可在 `self_host.agentkit_sandbox` 下配置镜像与规格；Tool/Runtime ID 和幂等 token 保存在本轮 `dispatcher.json`，`resources.json` 登记其路径。密钥不写入这两个状态文件。

工具镜像须支持 OMA，结果事件不得携带 `processed_at` 等服务端只读字段。资源 `Ready` 不代表工具链路可用。

`create-session` 通过 APIG 调用 `POST /v1/sessions`；`run-sse` 向 `/events` 提交消息，再按回执序号订阅 `/events/stream`。

使用 [AX / Substrate 后端](../../self_host/ax-substrate/README.md) 时，跳过本目录的
`python run.py dispatcher`，按该示例创建 Substrate 并部署集群内 Dispatcher。
本目录的 `create-environment` 仍创建 `SelfHosted`，Agent 和 Session 仍绑定这个 ID。
接入变量 `AGENTKIT_ENVIRONMENT_ID` 使用本轮 SelfHosted ID，
`AGENTKIT_ENVIRONMENT_BASE_URL` 使用 `create-route` 的 APIG Endpoint，
`AGENTKIT_ENVIRONMENT_KEY` 使用 `create-api-key` 保存的 Environment API Key。
模型地址 `https://ark.cn-beijing.volces.com/api/v3` 和模型 Runtime secret 不用于此连接。

要验证沙箱，发送「用 bash 执行 `echo SELFHOST_SANDBOX_OK`，只回复真实命令输出」。检查 `user.tool_result.tool_use_id` 与 `agent.tool_use.id` 相同、`is_error` 为 `false`，且工具结果包含 `SELFHOST_SANDBOX_OK`。如需验证 Dispatcher 是否复用工具实例，再发一轮工具请求。

## 清理资源

执行以下命令回收本轮资源：

```bash
python run.py cleanup --dry-run
python run.py cleanup
```

`cleanup` 先删除 APIG Session，再删除本轮拥有的 OMA Runtime 和 Tool，兼容回收旧轮次的 EnvironmentResource。后端回收完成后撤销 Environment API Key，再删除模型 Runtime、SessionStore 和 Environment，最后归档 Agent。复用的 Tool、Route 与 IAM 角色保留。创建或清理中断时，保留 `resources.json`、`dispatcher.json` 和本轮 Environment Key，修复后重跑。未在 `resources.json` 登记的旧版独立 Dispatcher 仍需按旧 `dispatcher.json` 手动回收。
