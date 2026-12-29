# AgentKit Infra：Direct、Queue SelfHosted 与 Queue Cloud

## 概述

三个案例都从创建控制面资源开始，最终在同一 Session 中完成流式对话。选择模式时，要看 **Session 保存在哪里、工具由谁调度**。`Cloud` 是 Environment 的类型，不能单凭它判断数据面走哪条链路。

`agent_infra/` 是可单独复制运行的完整项目。配置、签名客户端、IAM、资源工作流、Dispatcher 和流式客户端均在 `common/`，所有 Python 导入都在项目内完成。第三方依赖通过 `requirements.txt` 安装；本地无需其他教程目录或额外 Python SDK。运行仍需可访问的 AgentKit、IAM、APIG 和模型服务，以及相应账号权限。

| 模式 | Environment | 会话和对话入口 | 沙箱调度 |
| --- | --- | --- | --- |
| [01 Direct](01_direct_mode/README.md) | `Cloud` | Runtime Endpoint + Runtime Key；Session 绑定 Harness / Environment，执行 `/run_sse` | Harness App 按 ToolId 直接创建或复用云沙箱 |
| [02 Queue SelfHosted](02_queue_selfhost_mode/README.md) | `SelfHosted` | APIG BaseUrl + Environment API Key；创建 Session、提交消息并订阅事件 | 自托管 Dispatcher 消费 Work，启动或复用工具实例 |
| [03 Direct MPA](03_direct_mpa_mode/README.md) | `Cloud` | 独享 RuntimeGateway + Main Runtime Endpoint；支持 `create-mpa` 一键与 7 个子步骤（含 OpenViking） | Main Runtime 通过 ToolId / APIG 调度云端 Codex Worker |
| [03 Queue Cloud（进阶）](advanced/03_queue_cloud_mode/README.md) | `Cloud` | APIG BaseUrl + Environment API Key；创建 Session、提交消息并订阅事件 | 平台托管 Dispatcher 消费 Work，调度云沙箱 |

### 01 Direct

本例介绍手脑分离的 Direct 模式：Agent 在 Runtime 的 Harness App 中思考和编排，通过远程调用让 Sandbox 执行文件读写和命令；需要访问业务内网时，由 Sandbox 接入业务 VPC。操作主线为 `CreateRuntimeTemplate → CreateAgent（绑定 RuntimeId / EnvironmentId）→ 创建 Session → /run_sse`，完整步骤见 [Direct 教程](01_direct_mode/README.md)。

控制面统一使用 AgentKit 的 Agent 接口：创建返回 `AgentID` / `AgentVersion`，清理调用 `ArchiveAgent`。YAML 顶层使用 `agent`。Direct 的 Harness App 使用 `agentId` / `agentVersion` 绑定字段。工作负载身份与 TIP 能力取决于后端部署版本和配置。

```mermaid
flowchart LR
    U["终端 / 应用"] <-->|"Runtime Endpoint / Key"| S
    subgraph APP["AgentKit Runtime · Harness App"]
        S["Session"] <--> L["Agent Loop"]
    end
    subgraph CLOUD["Cloud Environment · 执行侧"]
        B["Sandbox<br/>工具执行"]
    end
    L <-->|"ToolId · 调用 / 结果"| B
    B -->|"配置网络接入后"| V["业务 VPC"]
    classDef node fill:#eee9ff,stroke:#9b7bff,color:#292535
    class U,S,L,B,V node
    style APP fill:#fffde7,stroke:#b49aff
    style CLOUD fill:#fffde7,stroke:#b49aff
```

### 02 Queue SelfHosted

AgentKit 会话服务保存 Session 与事件；自托管 Dispatcher 领取工具 Work，由客户侧 Sandbox 执行。

```mermaid
flowchart LR
    U["终端 / 应用"] <-->|"APIG / Key"| S
    subgraph PLATFORM["AgentKit · 会话与编排"]
        S["Session"] <--> L["Agent Loop<br/>模型 Runtime"]
        L <--> E["Session Events"]
        S -. environment_id .-> Q["SelfHosted Environment<br/>Work Queue"]
    end
    subgraph SELF["客户侧 · 自托管执行"]
        D["Dispatcher"] --> W["Sandbox<br/>Worker / 工具"]
    end
    Q <-->|"领取 / 确认 / 续租"| D
    E <-->|"工具调用 / 结果"| W
    classDef node fill:#eee9ff,stroke:#9b7bff,color:#292535
    class U,S,L,E,Q,D,W node
    style PLATFORM fill:#fffde7,stroke:#b49aff
    style SELF fill:#fffde7,stroke:#b49aff
```

队列模式的模型 Runtime 是独立部署的 AgentKit Runtime，画在编排区域内表示逻辑关系。实线表示调用或事件交互，虚线表示 Session 对 Environment 的关联。

## 核心功能

1. `CreateRoute`：复用账号已有的就绪 Endpoint；没有 Endpoint 时创建。Cloud Environment 创建专属沙箱依赖账号 Endpoint，Direct 也须先完成这一步；Direct 后续对话使用 Runtime 自己的 Endpoint。
2. `CreateEnvironment`：根据模式创建 Cloud 或 SelfHosted。Cloud 等待自动创建的 Sandbox Ready；SelfHosted 只登记环境。
3. `CreateRuntimeTemplate`：先准备 SessionStore 和执行角色。模板接口返回 `RuntimeId` 后，用 `GetRuntime` 等待 Ready。
4. `CreateAgent`：三个模式均在 Runtime Ready、Environment Active 后创建，同时传入 `RuntimeId` 和 `EnvironmentId` 并核验绑定；Direct 使用 Payload，两个队列模式使用 akx 独立执行字段。
5. `CreateSession`：Direct 在 Harness App 创建，通过顶层字段 `agentId`、`environmentId` 和已记录的 `agentVersion` 绑定 Agent 版本和 Environment；队列模式先创建 Environment API Key，再通过 APIG 创建。
6. `run-sse`：Direct 请求 `/run_sse`；队列模式把用户消息提交到 `/events`，再按回执的序号订阅 `/events/stream`，避免把历史回复误认成本轮输出。

## Agent 能力

三个案例均展示连续对话，可用内置沙箱工具完成一个简单检查。工具配置保存在 Harness 中；Direct 的文件和命令工具需按该模式教程开启 `DefaultConfig.Enabled`。

模型、Skill、MCP 等能力在 `config.yaml` 的 `agent` 下配置。Direct 通过 CreateAgent / UpdateAgent 的 `Payload` 保存；两个队列模式通过独立的 `Model`、`System`、`Tools`、`Skills`、`McpServers`、`KnowledgeContexts` 保存，不发送 Payload。`run-sse` 发送会话信息和用户消息，能力从会话绑定的 Agent 版本加载。以下外部 ZIP 示例适用于 Direct；队列应使用已注册的 Skill 引用或空数组。

```yaml
agent:
  version: v1
  systemPrompt: "按用户要求调用已配置工具，并基于真实工具结果简洁回答。"
  soul: ""
  model:
    - model: doubao-seed-2-1-turbo-260628
      modelBaseUrl: https://ark.cn-beijing.volces.com/api/v3
      apiKey: "${MODEL_API_KEY}"
      apiKeyName: ""
  skills:
    - type: external_skill_package
      source: public_url
      url: "https://api.skillhub.cn/api/v1/download?slug=%40ake%2Fdev-god"
      version: v1
  mcpServers:
    - name: docs
      url: https://your-mcp-host/mcp
      protocol: streamable_http
      headers:
        Authorization: "Bearer ${DOCS_MCP_API_KEY}"
    - name: deepwiki
      url: https://mcp.deepwiki.com/mcp
  knowledge: []
  tools: []
  webSearch: true
  agent_loop: adk
  model_project_name: default
```

`model` 是对象数组。Direct 将所有条目传入 `Payload.model`；队列将第一个模型映射为 `Model.Id / BaseUrl`，在创建 Session 时通过 `apiKeyName` 关联方舟命名 Key，不发送模型明文 apiKey。`agent_loop` 是创建 Agent 的顶层 `AgentLoop`；`model_project_name` 是本地 Ark SDK 项目配置。

Direct 的 `skills` 支持外部包，其下载地址需无需额外鉴权且使用 HTTPS，可带查询参数和重定向。队列只支持已注册引用：`type: custom`、`skillId`、固定 `version`，或 `type: anthropic`、`skillId`。外部包需先注册，直接用于队列会在提交前报错。

`mcpServers` 保留服务 `name`、`url`、`headers`、`protocol`；协议支持 `streamable_http`（缺省）及 `sse`。鉴权头按目标服务填写，例如 `Authorization: "Bearer ${DOCS_MCP_API_KEY}"` 或 `x-auth-key: "${MCP_API_KEY}"`。环境变量引用在创建或更新 Agent 的本地命令中解析。MCP 连接及 Skill 下载由 Runtime 执行，需能访问对应地址。

Direct 将 `version`、`systemPrompt`、`soul`、`knowledge`、`tools`、`webSearch` 写入 Payload。队列将 `systemPrompt / soul` 合并为 `System`，将 `tools` 转为 `Tools`，将符合 akx OpenViking 契约的 `knowledge` 转为 `KnowledgeContexts`；`webSearch` 开启时补齐缺少的搜索工具，版本由服务端管理。修改后执行 `update-agent` 并创建新 Session；已有会话仍使用原 Agent 快照。清空 `mcpServers` 或 `skills` 数组通过更新 Agent 保存。

Direct 的 `agent.model[0].apiKey` 随 Agent 创建或更新写入；队列使用命名 Key 关联。`runtime_template.envs.MODEL_API_KEY` 随 Runtime 创建或更新写入。MCP 和 Skill 不生成 Runtime 环境变量。更新 Agent 不修改 Runtime 镜像、环境变量或资源规格。

`runtime_template.network` 会转换为 `CreateRuntimeTemplate.NetworkConfiguration`。
缺省或 `use_private_network: false` 使用公网，不发送 VPC 字段。
设置 `use_private_network: true` 时，必须填写真实的 `vpc_id` 和 `subnet_id`；
`security_group_ids` 可省略或填写安全组 ID 列表。占位值、无效类型和未知网络字段会在请求前报错。
私网模式默认关闭公网；如需同时启用两种网络，可设置 `use_public_network: true`。
两个开关不能同时为 `false`。网络配置只作用于 `create-runtime-template` 创建的 Runtime，
不会自动设置 SessionStore、Environment 或 Queue SelfHosted 的 Dispatcher 网络。

```yaml
runtime_template:
  network:
    use_private_network: true
    # use_public_network: true # 需要同时启用公网时填写
    vpc_id: vpc-real-id
    subnet_id: subnet-real-id
    security_group_ids: []
```

`subnet_id` 会发送为 `VpcConfiguration.SubnetIds: [subnet_id]`。
私网 Runtime 对外部模型或 MCP 的访问取决于实际网络出口配置。

01/02 的 `environment.network` 使用相同的网络开关与 VPC 字段，写入
`CreateEnvironment.Config.AgentKit.Networking`，仅作用于 Cloud Environment 创建的 Sandbox/Tool。
默认使用公网，启用私网时必须填写真实的 VPC 和子网 ID，安全组可选；
私网默认关闭公网，可通过 `use_public_network: true` 同时开启公网。
SelfHosted 的网络由自托管部署配置。这组配置只在新建 Environment 时应用，
复用已有 Environment 不会更新其网络。配置示例见 [Direct 创建 Environment](01_direct_mode/README.md#2-createenvironmentcloud)。
`security_group_ids` 由 Environment 保存；当前 Tool 服务端实际使用平台托管安全组，
会覆盖调用方声明的安全组 ID。

[03 Direct MPA 的 Worker](03_direct_mpa_mode/README.md) 默认使用专享网关的 VPC 和全部子网。可在 `environment.network` 同时指定 `vpc_id` 和 `subnet_id` 或 `subnet_ids`，无需设置私网开关。

## 目录结构说明

```text
agent_infra/
├── 01_direct_mode/
├── 02_queue_selfhost_mode/
├── 03_direct_mpa_mode/
├── advanced/
│   └── 03_queue_cloud_mode/
└── common/                   # 共享编排和两类 SSE 客户端
```

## 本地运行

在 `agent_infra/` 下执行：

```bash
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r requirements.txt --default-index https://mirrors.aliyun.com/pypi/simple/
python 01_direct_mode/run.py create-route --dry-run
```

已有教程虚拟环境时跳过 `uv venv`。`--dry-run` 不读取配置、不访问网络，也不创建资源。

## AgentKit 部署

三个模式都读取 `agent_infra/config.yaml`。在 `agent_infra/` 目录下准备一次即可：

```bash
test -f config.yaml ||
  install -m 600 config.yaml.example config.yaml
```

填写账号凭据（或通过环境变量提供）、模型 ID 和模型地址。如果没有账号 Endpoint，填写 `route.apig_gateway_id`；有多个时指定 `route.endpoint_id`。AgentKit 公开接口的创建和列表操作使用顶层 `project_name`，创建省略为 `default`，列表省略查询账号范围；按 ID 操作和版本列表不传项目。Direct Harness App 使用 Agent 绑定协议。SessionStore 网络和执行角色按实际环境配置。队列模式在创建 Agent 前须填写 `agent.model[0].apiKeyName`，即方舟 Key 的名称。Direct 的显式 Key 使用 `agent.model[0].apiKey` 配置；模型地址和凭据均写入 Agent。`${变量名}` 在本地执行命令时解析，模型 Key 引用应在创建或更新 Agent 前设置；MCP Key 引用应在创建或更新 Agent 前设置。

顶层 `route` 描述 APIG Endpoint 的复用和创建参数。API 调用凭据留在 `volcengine`，Runtime、Environment、SessionStore 的规格和网络留在各自配置段。

- 长期凭证只需 `volcengine.access_key` 和 `volcengine.secret_key`，将 `volcengine.session_token` 留空，并确保未设置会话令牌环境变量。
- STS 临时凭证需提供同一次签发的 AK、SK 和 Token，分别填入 `volcengine.access_key`、`volcengine.secret_key`、`volcengine.session_token`。也可将三项留空，由 `HARNESS_INFRA_ACCESS_KEY`、`HARNESS_INFRA_SECRET_KEY`、`HARNESS_INFRA_SESSION_TOKEN` 提供。非空的 YAML 值优先。

实际运行会创建计费资源。三个样例只读取共享 YAML；各模式各自的 `.local/` 子目录只保存运行状态。队列模式首次签发的 Environment Key 保存于权限为 `0600` 的 `environment-key.json`，清理成功后移除。共享 YAML 和运行状态均不纳入版本管理。

### 三模式使用命令

以下命令均在 `agent_infra/` 目录下、已激活的虚拟环境中逐条执行；每步成功后再执行下一步。先填好共享 YAML，再选择所需模式。已有本轮资源时，可继续执行尚未完成的步骤。Direct 的更新方式见[更新 Agent](01_direct_mode/README.md#3-更新-agent)；需切换镜像或重建部署默认值时，先清理再按下面的顺序重建。

预览各模式的资源创建入口：

```bash
python 01_direct_mode/run.py create-environment --dry-run
python 02_queue_selfhost_mode/run.py create-environment --dry-run
python 03_direct_mpa_mode/run.py create-mpa --dry-run
python advanced/03_queue_cloud_mode/run.py create-environment --dry-run
```

`--dry-run` 只预览调用计划，不校验 YAML 或验证远程能力。

Direct Cloud：

```bash
python 01_direct_mode/run.py create-route
python 01_direct_mode/run.py create-environment
python 01_direct_mode/run.py create-session-store
python 01_direct_mode/run.py create-runtime-template
python 01_direct_mode/run.py create-agent
python 01_direct_mode/run.py create-session
python 01_direct_mode/run.py run-sse --prompt "请只回复 DIRECT_OK"
python 01_direct_mode/run.py run-sse --prompt "上一轮我要求你回复什么？只输出标记。"
```

Queue SelfHosted：

```bash
python 02_queue_selfhost_mode/run.py create-route
python 02_queue_selfhost_mode/run.py create-environment
python 02_queue_selfhost_mode/run.py create-session-store
python 02_queue_selfhost_mode/run.py create-runtime-template
python 02_queue_selfhost_mode/run.py create-agent
python 02_queue_selfhost_mode/run.py create-api-key
python 02_queue_selfhost_mode/run.py dispatcher
python 02_queue_selfhost_mode/run.py create-session
python 02_queue_selfhost_mode/run.py run-sse --prompt "请只回复 SELFHOST_OK"
python 02_queue_selfhost_mode/run.py run-sse --prompt "上一轮我要求你回复什么？只输出标记。"
```

Queue Cloud（须先开通平台托管队列能力）：

```bash
python advanced/03_queue_cloud_mode/run.py create-route
python advanced/03_queue_cloud_mode/run.py create-environment
python advanced/03_queue_cloud_mode/run.py create-session-store
python advanced/03_queue_cloud_mode/run.py create-runtime-template
python advanced/03_queue_cloud_mode/run.py create-agent
python advanced/03_queue_cloud_mode/run.py create-api-key
python advanced/03_queue_cloud_mode/run.py create-session
python advanced/03_queue_cloud_mode/run.py run-sse --prompt "请只回复 QUEUE_CLOUD_OK"
python advanced/03_queue_cloud_mode/run.py run-sse --prompt "上一轮我要求你回复什么？只输出标记。"
```

Direct MPA（独享 Runtime 网关 + Main Runtime + Worker + OpenViking + AIDAP PG，详见 [Direct MPA 教程](03_direct_mpa_mode/README.md)）：

```bash
# 方式 A：一键部署与验收（默认开启 OpenViking、不绑定飞书，支持中断续跑；可加 --disable-openviking 关闭）
python 03_direct_mpa_mode/run.py create-mpa

# 方式 B：按子步骤逐步创建
python 03_direct_mpa_mode/run.py create-route
python 03_direct_mpa_mode/run.py create-database
python 03_direct_mpa_mode/run.py create-environment
python 03_direct_mpa_mode/run.py bootstrap-runtime
python 03_direct_mpa_mode/run.py create-agent
python 03_direct_mpa_mode/run.py create-openviking
python 03_direct_mpa_mode/run.py create-runtime-template
python 03_direct_mpa_mode/run.py verify-worker
python 03_direct_mpa_mode/run.py run-sse --prompt "帮我在沙箱执行 uname -s"
```

### MCP 与 Skill 验证命令

Direct 提供单独的 Agent MCP 测试，资源就绪后可使用临时绑定会话，无需先创建正式会话：

```bash
python 01_direct_mode/run.py test-mcp --prompt "请实际调用 verify_local_header，challenge 为 LOCAL_MCP_CHECK，返回真实工具结果。"
```

命令创建绑定当前 Agent 版本和 Environment 的临时会话并自动清理，依据真实 MCP 调用与成功结果判定通过。MCP 来自已保存的 Agent Payload；修改 YAML 后需先执行 update-agent。详情见 [Direct MCP 测试](01_direct_mode/README.md#agent-mcp-测试)。

以下验证命令仅用于 01 Direct。先在 YAML 中填写实际的 `agent.mcpServers`，完成 Direct 资源和会话创建，再执行验证命令。下面使用共享配置示例中的 `docs` 服务；若服务名不同，替换提示词中的名称。根据该 MCP 实际提供的工具，补充查询参数。

```bash
python 01_direct_mode/run.py run-sse --prompt "请实际调用已配置的 docs MCP 的一个只读工具，给出工具名称和真实返回结果。"
```

本节以 Direct 验证为例。将有效平台 Skill 对象或外部 ZIP 对象填入 YAML，再创建 Agent 和会话。替换下面的技能名和任务描述：

```bash
python 01_direct_mode/run.py run-sse --prompt "请实际读取已配置技能的 SKILL.md，按照其中说明完成一项只读任务，给出真实结果。"
```

如果 Direct 的模型或 MCP Key 使用 YAML 中的环境变量引用，在创建 Agent / Runtime 前设置对应变量。例如配置了 `agent.model[0].apiKey: "${MODEL_API_KEY}"` 和 MCP 的 `headers.Authorization: "Bearer ${DOCS_MCP_API_KEY}"` 时，在 Bash 中执行：

```bash
read -r -s -p "Direct 模型 API Key: " MODEL_API_KEY
export MODEL_API_KEY
read -r -s -p "Direct MCP Key: " DOCS_MCP_API_KEY
export DOCS_MCP_API_KEY
```

没有配置环境变量引用时无需设置这些变量。验证时须核对 SSE 中的真实工具调用与结果；Skill 可通过加载日志或读取实际技能文件确认，加载工具的名称取决于镜像实现。模型口头声称“已调用”或“已加载”不能代替验证。

### 清理与配置重建

按实际使用的模式执行。SelfHosted 的 `cleanup` 会回收本轮登记的 OMA Dispatcher 和 Tool，并兼容回收旧 EnvironmentResource；未登记的旧后端按[该模式的清理说明](02_queue_selfhost_mode/README.md#清理资源)先回收：

```bash
python 01_direct_mode/run.py cleanup
python 02_queue_selfhost_mode/run.py cleanup
python 03_direct_mpa_mode/run.py cleanup
python advanced/03_queue_cloud_mode/run.py cleanup
```

完成清理后，编辑共享 `config.yaml`，重新执行所选模式的完整创建顺序。三个模式都支持 `update-agent` 更新模型、Skill 等 Agent 配置，并清空 Agent MCP；Direct MCP 使用每轮请求配置，Runtime 部署配置保持不变。

## 示例提示词

先发「请只回复 AGENT_INFRA_OK」，再用同一 Session 发「上一轮我要求你回复什么？只输出那个标记」。工具试跑请参考各模式的示例词。

## 效果展示

`create-session` 输出所属数据面的 SessionId。`run-sse` 逐条输出 JSON 事件：Direct 输出 ADK 事件；队列模式输出会话服务持久化的事件，并在收到本轮回复及 `end_turn` 后退出。验收沙箱时应核对工具调用和工具结果，不能只看模型回复。

## 进阶模式：03 Queue Cloud

[Queue Cloud 完整案例](advanced/03_queue_cloud_mode/README.md) 使用平台托管队列。会话链路与 SelfHosted 相同，Dispatcher 位于 AgentKit 会话与编排服务中，由平台负责领取 Work、调度 Sandbox 及异步回收。用户无需单独部署 Dispatcher，使用前须确认目标账号和地域已开通此能力。

```mermaid
flowchart LR
    U["终端 / 应用"] <-->|"APIG / Key"| S
    subgraph PLATFORM["AgentKit · 会话与编排"]
        S["Session"] <--> L["Agent Loop<br/>模型 Runtime"]
        L <--> E["Session Events"]
        S -. environment_id .-> Q["Cloud Environment<br/>Work Queue"]
        Q <-->|"领取 / 确认 / 续租"| D["托管 Dispatcher"]
    end
    subgraph CLOUD["云端 · 工具执行"]
        W["Cloud Sandbox<br/>Worker / 工具"]
    end
    D -->|"调度 / 回收"| W
    E <-->|"工具调用 / 结果"| W
    classDef node fill:#eee9ff,stroke:#9b7bff,color:#292535
    class U,S,L,E,Q,D,W node
    style PLATFORM fill:#fffde7,stroke:#b49aff
    style CLOUD fill:#fffde7,stroke:#b49aff
```

## 常见问题

- `/list-apps` 不包含 `harness_agent`：检查 Direct Runtime 镜像；通常是 Runtime 不兼容或选错了 Endpoint。
- 会话事件流没有工具结果：SelfHosted 检查自建 Dispatcher 和目标 EnvironmentId；Queue Cloud 检查平台 Dispatcher 是否已为账号开通。
- 事件流中断：先查看本轮事件及会话状态，再决定是否重发，避免重复执行。
- 结束后运行对应案例的 `cleanup`。Route 和 IAM 角色可能被其他样例共用，因此保留；SelfHosted 后端按本轮状态回收。

## 代码许可

本示例遵循 [Apache 2.0 License](../../../../LICENSE)。
