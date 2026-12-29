# 01 Direct模式：Harness App 直连

Direct 模式采用手脑分离架构：Agent 在 AgentKit Runtime 中完成模型推理和任务编排，通过远程调用让 Sandbox 执行文件读写、命令等操作，再根据工具结果继续对话。Sandbox 接通业务 VPC 后，可访问内网服务和数据。

本例采用 Direct 调用方式，客户端直接访问 Runtime 的 Harness App。操作顺序为：**准备配置 → 创建资源 → 运行 Direct 模式 → 清理资源**。

```text
调用者
    │ 创建会话、调用 /run_sse
    ▼
AgentKit Runtime(VPC)
    └── Agent / Harness：模型推理、任务编排
      │ 远程工具调用      ▲ 执行结果返回
      ▼                 │
        Cloud Sandbox(VPC)
                  │
                  ▼
      业务 VPC：业务服务、数据
```

## 进入项目并配置 uv

从仓库根目录执行。后面的命令均在 `01_direct_mode/` 中运行：

```bash
cd python/01-tutorials/08-agentkit-infra/agent_infra/01_direct_mode
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r ../requirements.txt --default-index https://mirrors.aliyun.com/pypi/simple/

test -f ../config.yaml ||
  install -m 600 ../config.yaml.example ../config.yaml
```

编辑 `agent_infra/` 下的 `../config.yaml`：

- `volcengine`：填写账号 AK/SK 和地域。使用 STS 临时 AK/SK 时还需提供同一次签发的 `session_token`。凭证字段留空时可通过 `HARNESS_INFRA_ACCESS_KEY`、`HARNESS_INFRA_SECRET_KEY`、`HARNESS_INFRA_SESSION_TOKEN` 提供。
- `project_name`：AgentKit 公开接口创建和列表操作的项目名称，创建省略为 `default`。
- `agent.model`：模型对象数组，填写 model、modelBaseUrl、apiKey、apiKeyName，写入 CreateAgent.Payload.model。
- `agent.agent_loop`：使用 `adk`；`agent.systemPrompt` 填写 Agent 的系统提示词。
- `runtime_template`：填写 Runtime 镜像、执行角色和规格；`environment.resources` 配置 Cloud Sandbox 的 CPU 和内存规格。
- `route.apig_gateway_id`：账号没有 Endpoint 时填写，用于 `CreateRoute`；已有多个 Endpoint 时，用 `route.endpoint_id` 指定要复用的就绪 Endpoint。
模型、MCP、Skill 在 YAML 的 `agent` 下配置，见[共享配置说明](../README.md#agent-能力)。通过 CreateAgent / UpdateAgent 的 Payload 保存，并由会话绑定的 Agent 版本加载。`run-sse` 只发送会话信息和用户消息。模型 Key 可独立写入 Agent Payload 或 `runtime_template.envs.MODEL_API_KEY`。

`agent.mcpServers` 使用 name、url、headers、protocol 字段。`agent.skills` 使用小写字段，外部技能包支持 type、source、url、version；Runtime 负责下载和加载。

## 逐步创建资源

将 `agent.tools` 中 `agent_toolset_20260401` 的 `DefaultConfig.Enabled` 改为 `true`，开启文件和命令工具，保留模板中的其他工具配置：

```yaml
DefaultConfig:
  Enabled: true
  PermissionPolicy:
    Type: "always_allow"
```

Runtime 镜像需提供 Harness App，支持 `agentId`、`environmentId` 和 `agentVersion` 会话绑定，并通过 Runtime KeyAuth 调用。省略 `runtime_template.image_url` 使用平台当前启用的默认镜像。Cloud Sandbox 需支持 AIO Sandbox 接口；Runtime 执行角色需具备模型调用、读取 Agent / Environment 配置和管理工具实例的权限。

## 创建资源

按顺序执行以下五步。每步都可加 `--dry-run` 查看计划，不读取配置、不访问网络。实际执行会创建计费资源。

### 1. CreateRoute

```bash
python run.py create-route
```

此步骤准备账号的就绪 Endpoint，供 Cloud Environment 创建 Sandbox 时获取服务地址和凭据。已有 Endpoint 时复用；有多个时设置 `route.endpoint_id`，没有时设置 `route.apig_gateway_id` 后调用 `CreateRoute`。缺少账号 Endpoint 时，Cloud Environment 创建会返回 `409 EndpointRequired`，因此需要先完成这一步。Direct 会话使用 Runtime 自己的 Endpoint。

### 2. CreateEnvironment（Cloud）

```bash
python run.py create-environment
```

创建 Cloud Environment，等待 Environment 为 `Active`、Sandbox 为 `Ready`，保存 Sandbox 的 `ToolId`。

`run.py` 发送 `Config.Type=Cloud` 的环境创建命令。

`environment.network` 写入 `CreateEnvironment.Config.AgentKit.Networking`，
配置该 Environment 创建的 Sandbox/Tool 网络。默认使用公网；启用 VPC 时填写：

```yaml
environment:
  network:
    use_private_network: true
    vpc_id: "vpc-real-id"
    subnet_id: "subnet-real-id"
    security_group_ids: [] # 可选
    # use_public_network: true # 需要同时开启公网时填写
```

私网模式必须填写真实的 VPC 和子网 ID，`subnet_id` 转换为 `VpcConfiguration.SubnetIds: [subnet_id]`。
默认关闭公网，可用 `use_public_network: true` 显式开启；两个网络开关不能同时为 `false`。
这组配置与 `runtime_template.network` 独立。配置在新建 Environment 时应用；
已有状态中的 Environment 会复用，修改 YAML 后再次执行命令不会更新其网络。
`security_group_ids` 会发送并保存在 Environment 配置中，但当前 Tool 服务端会创建或复用
平台托管的 `agentkit-privatelink-sg`，覆盖执行配置中的安全组；不能据此保证自定义安全组按原 ID 生效。

### 3. CreateSessionStore

```bash
python run.py create-session-store
```

创建 `SERVERLESS_PG` 类型的 SessionStore，等待 `Ready`，保存 `SessionStoreId`。

### 4. CreateRuntimeTemplate

```bash
python run.py create-runtime-template
```

准备 IAM 执行角色，使用 `SessionStoreId` 和 Sandbox `ToolId` 创建 Runtime，再通过 `GetRuntime` 等待 `Ready`。

### 5. CreateAgent

```bash
python run.py create-agent
```

使用前面创建的 `RuntimeId` 和 `EnvironmentId` 创建 Agent，保存模型、系统提示词和工具配置，并核验返回的绑定。取得 `AgentID` 和 `AgentVersion`，供运行 Direct 模式时绑定会话。

脚本自动从本轮状态读取两个 ID，无需在配置中手动填写。Runtime 必须为 `Ready`，Environment 必须为 `Active`。重复执行会通过 `GetAgent` 核验已有绑定。

五步完成后，继续下一节。资源 ID 保存在 `../.local/direct/resources.json`；Runtime 的 Endpoint 和调用凭证由脚本读取，无需手动复制。

### 更新资源

修改 `../config.yaml` 后，按需要执行以下命令。脚本回读当前资源并比较配置，一致时保持不变；成功更新后保存本轮资源状态。

```bash
python run.py update-route
python run.py update-environment
python run.py update-session-store
python run.py update-runtime-template
python run.py update-agent
```

| 命令 | 支持范围 |
| --- | --- |
| `update-route` | 校验 Endpoint 选择与就绪状态；没有下游绑定时可切换入口，不修改 APIG 路由规则 |
| `update-environment` | 更新元数据、Sandbox CPU / 内存和环境变量，等待资源 Ready；Cloud 网络变更需重建 |
| `update-session-store` | 回查项目、VPC，并按本地创建记录校验子网；这些创建属性变化时提示创建新 SessionStore，并重建绑定它的 Runtime |
| `update-runtime-template` | 对已记录的 Runtime 调用 `UpdateRuntime`，更新并发布镜像、CPU / 内存、副本数和 YAML 声明的环境变量；网络、执行角色、SessionStore 绑定和启动声明变化需重建 |
| `update-agent` | 更新完整 Payload，包括模型、提示词、工具、Skill 和 MCP；配置一致时不新增版本 |

所有命令支持 `--dry-run` 预览。更新不隐式创建或删除资源，不会把原地更新不支持的字段当作成功。只有成功创建的资源才能更新；状态保存在 `../.local/direct/resources.json`。Runtime 自动注入的环境变量保留，移除 YAML 中本轮已记录的自定义环境变量会清除对应值。

`GetSessionStore` 不回读子网；本地记录缺少子网时，命令明确提示无法确认一致性。更新命令只处理上表中的字段。

`update-agent` 通过 GetAgent 回读当前 Payload 和版本，有变化时携带 AgentVersion 调用 UpdateAgent，成功后保存新版本。修改模型、Skill、MCP、提示词等能力均更新 Payload，并需创建绑定新版本的会话。`agent_loop` 仅支持创建时设置，`model_project_name` 为本地 SDK 项目配置。

网络变更应先完成 `cleanup`，再按照创建顺序重建。Runtime 与 SessionStore 的 VPC 必须一致。Agent 更新后，已有会话仍绑定原版本，使用新版本需删除原会话再创建。

## 运行 Direct 模式

### 1. 创建会话

```bash
python run.py create-session
```

向 Runtime 创建会话，将 `agentId`、`environmentId` 和已记录的 `agentVersion` 作为顶层字段传入。服务端加载对应版本的 Agent 和 Environment 配置，并绑定到当前 Session；示例回读响应的绑定字段后才将会话标记为就绪。

### 2. 调用 run_sse

```bash
python run.py run-sse --prompt "请只回复 CLOUD_OK"
python run.py run-sse --prompt "上一轮我要求你回复什么？只输出那个标记。"
```

两次调用向 Runtime 的 `/run_sse` 发送消息，复用同一 Session，流式返回 Agent 回复。两轮均应返回 `CLOUD_OK`，用于检查基础对话和上下文记忆。

所有 `/run_sse` 发送尝试（普通对话、`test-mcp` 和独立 `run-sse/run.py`）在发送前追加到 `../.local/direct/run-sse-requests.jsonl`。每行包含 UTC `timestamp`、`method`、`url` 和完整 `body`，完整保留会话标识和用户消息，不脱敏、不截断；HTTP 鉴权头不写入该文件。401 鉴权重试会另记一行，HTTP/网络失败的请求也保留。文件权限为 `0600`，并由 `.gitignore` 排除；记录写入失败时停止发送。

每次收到 `/run_sse` 响应后，`../.local/direct/run-sse-responses.jsonl` 记录开始和结束信息：UTC 时间、HTTP 状态码、全部响应头、正文文件名、字节数及 `complete` 标记。`request_id` 与请求日志中的同名字段对应，401 重试分别记录。正文逐块保存到同目录的 `run-sse-response-<request_id>.body`，保留 HTTP 解压后的完整原始字节，包括 SSE 注释、事件类型、工具调用/结果、错误帧、空行和 `[DONE]`，不脱敏、不截断；普通 HTTP 错误正文也保存。关闭响应时继续读取尚未消费的正文，断流则保留已收到的部分，并记录 `complete: false` 和错误原因。索引与正文权限均为 `0600`。无响应的网络失败不会生成正文。

调用失败时，终端显示 HTTP 状态、服务端错误消息，以及响应中提供的错误码和请求 ID；SSE 的 `error` 帧和 ADK 错误事件同样显示具体原因。Runtime、模型和 MCP 的已知密钥在输出前脱敏。若服务端只返回通用错误，需要结合对应 Runtime 的日志继续排查。

### 3. 验证远程工具执行

```bash
# 在远端沙箱执行命令
python run.py run-sse --prompt '请在沙箱中执行 echo CLOUD_SANDBOX_OK，只回复真实命令输出。'

# 在远端沙箱写入并读取文件
python run.py run-sse --prompt '请使用 WriteFile 在沙箱的 /workspace/cloud-demo.txt 写入 CLOUD_FILE_OK，再使用 ReadFile 读取该文件，只回复读取到的内容。'
```

检查 SSE 中的 `functionCall` 和 `functionResponse`，确认工具执行成功，且工具结果包含对应的 `CLOUD_SANDBOX_OK` 或 `CLOUD_FILE_OK`。这些操作发生在远端 Sandbox，验证时以工具返回结果为准。

原生文件工具的路径必须位于 `/workspace` 内；使用绝对路径 `/workspace/...`，避免写入 `/tmp` 时被路径校验拒绝。

完成业务 VPC 网络接入后，可继续发送“请在沙箱中访问 `<业务服务健康检查地址>`，返回实际状态码和响应内容”，检查内网访问。

## Agent MCP 测试

资源就绪且 Agent Payload 中已保存 MCP 后，可创建临时绑定会话测试，无需先创建正式会话：

```bash
python run.py test-mcp --prompt "请实际调用已配置 MCP 的一个只读工具，返回真实工具结果。"
```

命令绑定当前 Agent 版本和 Environment，回读并核验绑定，依据真实 MCP 调用和成功结果判断通过，结束后删除临时会话。修改 YAML 后须先执行 update-agent；正式会话和资源状态保持不变。

## MCP 与 Skill 使用

在共享 YAML 的 `agent` 下配置外部服务，例如：

```yaml
mcpServers:
  - name: external_mcp
    url: https://mcp.example.com/mcp
    protocol: streamable_http
    headers:
      x-auth-key: "${MCP_API_KEY}"
skills:
  - type: external_skill_package
    source: public_url
    url: "https://skills.example.com/example-skill.zip"
    version: v1
```

`headers` 按服务要求完整填写鉴权值，例如 x-auth-key 使用原始 Key，Authorization 使用 Bearer 前缀。通过环境变量提供真实 Key：

```bash
read -r -s -p "External MCP Key: " MCP_API_KEY
export MCP_API_KEY
```

外部 Skill 地址必须无需额外鉴权、使用 HTTPS，下载结果必须是包含有效 `SKILL.md` 的 ZIP 包；Runtime 支持跟随下载重定向，不支持为 Skill 配置自定义鉴权头。Runtime 必须能访问 MCP 和 Skill 下载服务。示例只校验配置格式，下载、解包和加载由 Runtime 执行。

Skill 和 MCP 均在创建或更新 Agent 时保存至 Payload。修改后执行 update-agent 并创建新版本会话，具体配置见[共享说明](../README.md#mcp-与-skill-验证命令)。资源和会话就绪后执行：

```bash
python run.py run-sse --prompt "请实际调用已配置的 docs MCP 的一个只读工具，给出工具名称和真实返回结果。"
python run.py run-sse --prompt "请加载并遵循 your-skill-hub-slug 技能，完成该技能支持的一项任务，说明你读取的技能说明和实际执行结果。"
# 使用上面的外部配置时
python run.py run-sse --prompt "请实际调用已配置的 external_mcp 的一个只读工具，给出工具名称和真实返回结果。"
python run.py run-sse --prompt "请读取 example-skill 的 SKILL.md，并依照技能说明完成一项只读查询，给出实际结果。"
```

替换工具名、技能名及任务描述为实际配置。核对 SSE 中真实工具调用及结果，读取实际 SKILL.md 确认 Skill 加载成功。Skill 和 MCP 均按 Agent 版本绑定，更新后需新会话；清空 MCP 通过 update-agent 保存。

## 清理资源

可单独删除本轮资源，按以下依赖顺序执行：

```bash
python run.py delete-session
python run.py delete-agent
python run.py delete-runtime-template
python run.py delete-session-store
python run.py delete-environment
```

`delete-agent` 调用 `ArchiveAgent` 归档 Agent；`delete-runtime-template` 删除本轮创建的 Runtime；`delete-environment` 先删除环境自带的 Cloud Sandbox，再删除 Environment。命令从 `../.local/direct/resources.json` 读取资源 ID，依赖未回收时提示具体的前置命令，不存在或已回收时跳过。每个命令均支持 `--dry-run`。

删除成功后保留 ID 并更新状态；失败时显示具体错误，可修复后重试。单独删除不自动重建资源，需重新创建整组资源时，先执行 `cleanup` 完成本轮回收，再从创建步骤开始。

也可一次回收本轮全部资源：

```bash
python run.py cleanup --dry-run
python run.py cleanup
```

脚本按依赖顺序删除 Session、Runtime、SessionStore、Cloud Sandbox 和 Environment，并归档 Agent。共享 Route 和 IAM 角色保留。

创建或清理中断后，保留 `../.local/direct/resources.json`，修复问题后重新执行清理命令。
