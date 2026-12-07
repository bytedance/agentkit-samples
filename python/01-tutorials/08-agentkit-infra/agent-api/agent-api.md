# Agent API 字段参考

本文展开 AgentKit `CreateAgent`、`UpdateAgent` 和 Agent 响应中的嵌套 JSON，补充 API Explorer 未展开的 `Model`、`Tools`、`McpServers`、`Skills`、`KnowledgeContexts` 等结构。控制面版本为 `2025-10-30`，默认地域为 `cn-beijing`。

字段接受、配置保存和执行器消费是不同层次。本文说明 AgentKit 公开接口的参数契约与运行要求；执行能力按 Direct Harness App 与 Managed Agent 执行路径分别说明。扩展 JSON 不存在覆盖所有执行器的封闭字段清单，未由控制面建模的子字段需按对应执行器协议提供。

## 调用约定

```http
POST https://open.volcengineapi.com/?Action=CreateAgent&Version=2025-10-30
Content-Type: application/json
Authorization: HMAC-SHA256 ...
```

控制面按 `agentkit` 服务和目标地域签名，使用 AK/SK 或 AK/SK + STS Token。数据面使用 GetRuntime 返回的 Endpoint 和 Header KeyAuth，两种鉴权不能互换。`CreateAgent` 返回 Agent 定义；运行地址与 Runtime Key 从 `GetRuntime` 获取。

```mermaid
flowchart LR
    A[Agent 配置] --> B[控制面保存与版本化]
    B --> C[会话固定 Agent 版本]
    C --> D[Runtime 加载配置并执行]
    D --> E[模型和工具结果]
```

### 键名与动态 JSON

| 层级 | 规则 |
| --- | --- |
| 控制面顶层 | 使用契约中的 PascalCase；`AgentID`、`RuntimeId`、`EnvironmentId` 的大小写须按原样填写。 |
| Model / Tools / McpServers / Skills 的结构键 | 服务端通常归一为 snake_case 保存，响应转回 PascalCase。字符串值不改写。示例统一使用 PascalCase。 |
| Tools[].InputSchema 内部 | 整体原样保留。必须使用标准 JSON Schema 关键字；业务属性名不改写。 |
| Headers / Metadata / Payload 等自由对象内部 | 自定义键名原样保留；HTTP Header 名称不改写。 |
| KnowledgeContexts | 本文使用经校验的 snake_case 结构；`credential_ref` 内固定为 `type`、`Name`、`PoolName`。不要机械递归改写 provider 字段。 |

Tools、Skills 同一对象内归一后重名的结构键会被拒绝，例如同时传 `InputSchema` 和 `input_schema`。McpServers 同类冲突存在保留其中一个值的规则，应避免混用别名。

## CreateAgent

### 请求参数

| 字段 | 类型 | 必填 / 默认 | 说明 |
| --- | --- | --- | --- |
| Name | string | 是 | 去首尾空白后 1～256 个 Unicode 字符。 |
| Description | string / null | 否 | 最多 2048 个 Unicode 字符。 |
| Model | string / object | 否 | 非空模型 ID，或含非空 Id 的对象；显式 null 被拒绝。本项目为可调用示例，要求填写对象。 |
| AgentLoop | string | 否 / adk | `adk`、`codex`、`dsh`、`piagent`；保存选择不代表 Runtime 镜像支持该实现。 |
| System | string / null | 否 | 系统提示词，最多 100000 个 Unicode 字符。 |
| Tools | object[] / null | 否 / [] | 最多 128 项，按数组元素个数计数，子字段见下文。 |
| McpServers | object[] / null | 否 / [] | 最多 20 项，平台服务引用与 URL 定义分开描述。 |
| Skills | object[] / null | 否 / [] | 最多 20 项，技能引用或执行器扩展包定义。 |
| KnowledgeContexts | object[] / null | 否 / [] | 当前最多一个 OpenViking knowledge Context。 |
| MultiAgent | object / null | 否 / null | 固定子 Agent 委派清单；当前最多 8 项。 |
| Metadata | object / null | 否 / {} | 最多 16 对自定义字符串键值；键最多 64 字符，值最多 512 字符。 |
| Type | string | 否 / shared-runtime | `shared-runtime` 或 `dedicated-runtime`；创建后固定。 |
| Payload | JSON | 否 | 自定义 JSON，可为对象、数组、字符串、数字、布尔或 null。 |
| RuntimeId | string / null | 否 | 绑定既有 Runtime。shared-runtime 之间可共享；任一方 dedicated-runtime 时同账号只能有一个未删除的 Agent 绑定该 Runtime。 |
| EnvironmentId | string | 否 | 保存默认 Environment；必须为同账号可访问、未归档的环境。 |
| ClientToken | string / null | 否 | 幂等令牌，非空值为 1～64 个无空格的可打印 ASCII 字符；按账号和 Action 隔离，窗口 24 小时。 |
| ProjectName | string | 否 / default | 资源归属项目；去首尾空白，省略或空值使用 default。 |

不在公开创建契约中的顶层字段会被拒绝，包括 `WorkspaceId`、`RuntimeTemplateId`、`AdditionalFields`。`RuntimeId` 和 `EnvironmentId` 属于独立字段，不应写到 Metadata 代替绑定。

### Model

| 字段 | 类型 | 约束 / 默认 | 归属与作用 |
| --- | --- | --- | --- |
| Id | string | 对象中必填，非空 | 模型标识，必须能由目标模型服务调用。 |
| Effort | string / object / null | low、medium、high、xhigh、max | 字符串或 `{ "Type": "high" }`；对象只允许 Type。响应归一为对象或 null。实际推理参数由执行器适配。 |
| Speed | string | standard / fast；默认 standard | 控制面接受并保存，执行器是否消费须单独确认。 |
| InferenceGeo | string / null | us / global / null；默认 null | 推理地域偏好，不等同于控制面签名地域。 |
| CompactThreshold | integer | 1～9007199254740991；不能为 null | 上下文压缩 token 阈值。省略由执行器环境配置决定；AgentKit ADK Chat 原生压缩默认值为 192000。 |
| Provider | string | 执行器扩展 | Direct 快照映射为 model_provider；缺省使用 openai。不是 API Key 引用。 |
| BaseUrl | string | 执行器扩展，HTTP 服务地址 | Direct 快照映射为 model_api_base，例如方舟 `/api/v3`。 |
| ApiKey | string | 执行器扩展 | Direct 快照映射为 model_api_key。内联值随配置保存，GetAgent 可能返回原值。 |
| 其他子字段 | JSON | 非封闭扩展 | 控制面保留不代表执行器消费。参考 Direct 快照没有映射 Model.ApiKeyName、Speed、InferenceGeo、CompactThreshold 的依据。 |

```json
{
  "Id": "example-model",
  "Provider": "openai",
  "BaseUrl": "https://ark.cn-beijing.volces.com/api/v3",
  "ApiKey": "<MODEL_API_KEY>",
  "Effort": {"Type": "high"},
  "Speed": "standard",
  "InferenceGeo": null,
  "CompactThreshold": 192000
}
```

`Model` 只写入 Agent；Runtime 使用会话固定的 Agent 配置发起模型调用。控制面保存配置不代表它代替 Runtime 调用模型。

### Tools

控制面主要校验数量与键名冲突，并不按 Type 完整校验工具结构。下面列出约定结构，不能把它理解为每个 Runtime 都已实现全部类型。

| Type | 用途 | 主要字段 |
| --- | --- | --- |
| agent_toolset_20260401 | 内置工具集 | Type、DefaultConfig、Configs。 |
| mcp_toolset | 指定 MCP 服务中的工具 | Type、McpServerName、DefaultConfig、Configs。 |
| custom | 客户端执行的自定义工具 | Type、Name、Description、InputSchema。 |

`agent_toolset_20260401` / `mcp_toolset` 共用的配置：

| 字段 | 类型 | 必填 / 默认 | 说明 |
| --- | --- | --- | --- |
| Type | string | 是 | 类型判别值。 |
| McpServerName | string | mcp_toolset 必填 | 匹配 McpServers[].Name，1～255 字符。平台 McpServiceId 快照路径并不使用这套工具过滤协议。 |
| DefaultConfig | object / null | 否 | 工具集默认配置。 |
| DefaultConfig.Enabled | boolean | 否 / true | 默认启用状态，单项 Configs 可覆盖。Direct 中 web_fetch/web_search 仍须显式启用。 |
| DefaultConfig.PermissionPolicy | object / null | 否 | 权限策略，执行器消费。 |
| Configs | object[] | 否 | 每个工具的覆盖配置。 |
| Configs[].Name | string | 是 | 内置工具名或 MCP 工具名。 |
| Configs[].Type | string | 内置工具可选 | 内置工具名的冗余副本，应与 Name 一致；MCP 单项无需此字段。 |
| Configs[].Enabled | boolean | 否 | 覆盖默认状态。 |
| Configs[].PermissionPolicy | object / null | 否 | 覆盖默认权限策略。 |

内置工具名：`bash`、`edit`、`read`、`write`、`glob`、`grep`、`web_fetch`、`web_search`。有 Skill 时应保留可用的 `read`。Direct 快照只把已启用的内置工具转为工具名列表。

Web 工具可选字段：

| 字段 | 类型 | 适用工具 | 说明 |
| --- | --- | --- | --- |
| AllowedDomains | string[] | web_fetch / web_search | 最多 64 项，不能为空，与 BlockedDomains 互斥；匹配域名和子域。 |
| BlockedDomains | string[] | web_fetch / web_search | 拒绝列表，约束同上。 |
| MaxContentTokens | integer | web_fetch | 单次正文注入 token 上限。 |
| UserLocation | object | web_search | Type=approximate；可选 City、Country、Region、Timezone，均为字符串。Country 使用大写双字母国家代码。 |
| UrlSources | object | web_fetch | 执行器的来源策略扩展；控制面不展开校验，具体键由所选 loop 定义。 |

web_fetch 域名使用纯主机名；web_search 可带路径后缀。Direct 快照当前仅选择工具名，未转发上述单工具策略，不能用保存结果断言这些策略已生效。

`PermissionPolicy`：

| 字段 | 类型 | 值 | 说明 |
| --- | --- | --- | --- |
| Type | string | always_allow / always_ask / auto | 自动放行 / 每次询问 / 执行器按风险判断。可省略或整个对象为 null，没有统一默认值。 |

`custom`：

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| Type | string | 是 | custom。 |
| Name | string | 是 | 1～128 字符，字母、数字、下划线或连字符。 |
| Description | string | 是 | 模型可读的工具用途。 |
| InputSchema | object | 是 | 标准 JSON Schema，根 type=object；内部键保持原样。 |

```json
[
  {
    "Type": "agent_toolset_20260401",
    "DefaultConfig": {"Enabled": true},
    "Configs": [{"Name": "read", "Enabled": true}]
  },
  {
    "Type": "mcp_toolset",
    "McpServerName": "catalog",
    "DefaultConfig": {"Enabled": true},
    "Configs": [{"Name": "search", "Enabled": true}]
  },
  {
    "Type": "custom",
    "Name": "lookup_ticket",
    "Description": "查询工单",
    "InputSchema": {
      "type": "object",
      "properties": {"TicketId": {"type": "string"}},
      "required": ["TicketId"]
    }
  }
]
```

自定义工具协议约定为 `agent.custom_tool_use` 与 `user.custom_tool_result`。本项目只读取 Runtime ADK SSE，不实现该事件回传协议，参考 Direct 快照也没有加载 custom 的分支。

### McpServers

**平台服务引用，适用于参考 Direct 快照：**

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| McpServiceId | string | 是 | 已有平台 MCP Service ID；Runtime 调用 GetMCPService 解析连接和鉴权。 |

```json
[{"McpServiceId": "mcp-example"}]
```

Runtime 根据服务返回的 `NetworkConfigurations[].Endpoint`、`Path` 和 `InboundAuthorizerConfiguration` 生成连接参数，支持 Header API Key 或无鉴权。调用者保存服务 ID；解析和实际连接由 Runtime 执行。Agent 嵌套字段使用 `McpServiceId`，GetMCPService Action 的顶层参数仍为 `MCPServiceId`。

**URL 定义，属于另一套快照协议：**

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| Name | string | 是 | MCP 逻辑名，对应 Tools[].McpServerName。 |
| Type | string | 是 | url。 |
| Url | string | 是 | MCP HTTP(S) 服务地址。 |
| Headers | object | 可选扩展 | 自定义 Header 名和值。控制面可保存；是否使用取决于执行器。 |
| Authorization | object | 执行器相关 | Managed MCP 实现拒绝内联 authorization，要求 Session 关联凭据。不能当通用鉴权结构使用。 |

```json
[
  {
    "Name": "catalog",
    "Type": "url",
    "Url": "https://mcp.example.com/mcp",
    "Headers": {"x-auth-key": "<MCP_API_KEY>"}
  }
]
```

本示例适用的 Direct Runtime 按不区分大小写的键名读取 McpServiceId；URL 定义缺少该字段时可能触发 422 `mcp_service_ids must be a list of non-empty strings`。Managed Agent 支持 URL 连接，但上述 Headers 不属于通用鉴权承诺，应通过 Session credential_keys 关联凭据。

`/run_sse` 的 `harness.mcp_servers` 使用 `endpoint`、`protocol`、`api_key`、`api_key_header`、`api_key_bearer` 等请求级字段，不能与 Agent 的 URL 定义混用。本项目不将 Agent 配置自动移到请求级，也不更改 Runtime 配置。

### Skills

| Type | 字段 | 类型 | 约束 |
| --- | --- | --- | --- |
| custom | SkillId | string | 平台技能 ID；完整引用为技能空间 ID/技能 ID。 |
| custom | Version | string | 完整引用创建/更新时必填，不能空或 latest；裸 ID 可在控制面 Session 创建时解析并固定版本。 |
| anthropic | SkillId | string | 官方技能标识，例如 xlsx。控制面透传，参考 Direct 不支持该类型。 |
| anthropic | Version | string | 由对应执行器解释。 |
| external_skill_package | Source | string | public_url。Direct 扩展，不属于 custom 平台技能引用。 |
| external_skill_package | Url | string | 可直接下载的 HTTPS ZIP 地址；不得含 URL 用户名/密码或 fragment，禁止元数据地址。 |

```json
[
  {"Type": "custom", "SkillId": "ss-example/s-example", "Version": "version-example"},
  {
    "Type": "external_skill_package",
    "Source": "public_url",
    "Url": "https://skills.example.com/assistant.zip"
  }
]
```

ZIP 中应包含 `SKILL.md` 及相关文件。Direct Runtime 支持外部包下载，不支持自定义下载 Header。custom 技能要求完整的平台技能 ID；是否按指定 Version 下载，需要核对 Runtime 的版本支持。裸 ID 的 Session 解析与版本固定属于 AgentKit 控制面 Session 路径，不等同于本项目的 Runtime ADK 会话创建。

### KnowledgeContexts

这不是知识库 ID 数组，也不是 Session 长期记忆配置。它保存 OpenViking Context 的 knowledge 绑定。

| 字段 | 类型 | 必填 / 默认 | 说明 |
| --- | --- | --- | --- |
| type | string | 是 | openviking_context。 |
| usage | string | 是 | knowledge；memory 不能写到这里。 |
| context_id | string | 是 | 以 ov- 开头的合法 Context 标识。 |
| path | string | 否 / resources | 只允许 resources。 |
| resource_scope | object | 否 / root | 检索范围。 |
| resource_scope.mode | string | 提供对象时必填 | root 或 alias。 |
| resource_scope.alias | string | alias 模式必填 | 合法单路径段，最多 128 字节，不允许 `.`、`..` 或路径分隔符。 |
| alias | string | 否 | 未提供 resource_scope 时可用作 alias 范围快捷字段；建议使用 resource_scope。 |
| credential_ref | object | 是 | Identity API Key provider 引用；不保存真实 Key。 |
| credential_ref.type | string | 是 | identity_api_key_provider。 |
| credential_ref.Name | string | 是 | provider 名称，按平台引用格式校验。 |
| credential_ref.PoolName | string | 是 | provider pool 名称，按平台引用格式校验。 |
| description | string | 否 | 去空白后最多 2048 字节。 |
| retrieval_policy | object / null | 否 | 非敏感检索配置；例如 top_k。控制面没有封闭子字段 schema。 |
| resolved | 结构化 JSON / null | 否 | 非敏感解析快照；不能携带 Key、AK/SK、Token、Cookie、CSRF 等。 |
| target_uri | — | 禁止 | URI 由执行侧根据 context_id 和范围生成，调用方不直接指定。 |

```json
[
  {
    "type": "openviking_context",
    "usage": "knowledge",
    "context_id": "ov-example",
    "path": "resources",
    "resource_scope": {"mode": "alias", "alias": "docs"},
    "credential_ref": {
      "type": "identity_api_key_provider",
      "Name": "knowledge-provider",
      "PoolName": "default"
    },
    "description": "参考资料",
    "retrieval_policy": {"top_k": 5}
  }
]
```

控制面规范化并保存绑定；Managed Agent 将其用于 OpenViking 知识检索。本示例适用的 Direct Runtime 尚未加载 KnowledgeContexts，因此创建/回读成功能证明配置保存，不能证明检索已执行。

### MultiAgent

| 字段 | 类型 | 必填 | 约束 |
| --- | --- | --- | --- |
| Subagents | object[] | 对象中必填 | 1～8 项；主 AgentLoop 必须为 adk。 |
| Subagents[].Name | string | 是 | 唯一，匹配 `[A-Za-z][A-Za-z0-9_-]{0,63}`。 |
| Subagents[].Agent | object | 是 | 固定版本的子 Agent 引用。 |
| Subagents[].Agent.Type | string | 是 | agent。 |
| Subagents[].Agent.Id | string | 是 | 同账号可访问的子 Agent ID，不能引用自己。 |
| Subagents[].Agent.Version | integer | 是 | 正整数，版本须存在；子 Agent 不能再次配置委派。 |

```json
{
  "Subagents": [
    {"Name": "researcher", "Agent": {"Type": "agent", "Id": "agent_child", "Version": 2}}
  ]
}
```

MultiAgent=null 表示关闭。Primary Thread / Child Thread 的调度属于对应执行器；参考 Direct 快照没有转发此字段。

## Agent 响应对象

CreateAgent、GetAgent、UpdateAgent、ArchiveAgent 和列表元素共用此对象：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| AgentID | string | 服务生成的 Agent 标识；不是会话 ID。 |
| AgentVersion | integer | 创建为 1，成功更新递增。 |
| Name / Description / Type / AgentLoop / System | 对应请求类型 | 已保存的名称、描述、资源类型、loop 与提示词。 |
| Model | object / null | 保存的模型及归一化后的默认字段；未配置模型时可能为空。 |
| Tools / McpServers / Skills / KnowledgeContexts | array | 保存的配置，无配置时为 []。 |
| MultiAgent | object / null | 保存的委派配置。 |
| Metadata | object | 自定义元数据及服务端系统标签。`sys:agentkit:runtimeid` 是只读绑定标签。 |
| Payload | JSON | 已保存的自定义数据。 |
| RuntimeId / EnvironmentId | string | 保存的绑定，未配置时可省略。 |
| Status | string | Active 或 Archived。 |
| CreatedAt / UpdatedAt | string | UTC RFC3339 时间。 |
| ArchivedAt | string / null | 首次归档时间，未归档为 null。 |
| WorkspaceId | string | 可选响应字段，当前契约可返回空字符串；不是可写创建参数。 |
| RuntimeTemplateId | string | 可选只读字段；当前创建/更新契约不接受它。 |
| AdditionalFields | object | 可选只读扩展；不能写回创建或更新请求。 |

成功响应为 `{"ResponseMetadata": {...}, "Result": {...}}`。ResponseMetadata 包含 RequestId、Action、Version、Service、Region；失败时包含 Error={Code,Message}，通常没有 Result。不要把完整 GetAgent/GetRuntime 响应直接记录到日志，因为其中可能包含内联 Key。

### 响应示例

以下为协议示例，不代表资源已实际创建。嵌套字段与请求采用同一结构，响应会补充版本、状态和时间。

```json
{
  "ResponseMetadata": {
    "RequestId": "req_example",
    "Action": "CreateAgent",
    "Version": "2025-10-30",
    "Service": "ma",
    "Region": "cn-beijing"
  },
  "Result": {
    "AgentID": "agent_example",
    "AgentVersion": 1,
    "Name": "agent-api-demo",
    "Description": "Agent API 示例",
    "Type": "shared-runtime",
    "AgentLoop": "adk",
    "System": "请用中文回答。",
    "Model": {
      "Id": "example-model",
      "Provider": "openai",
      "BaseUrl": "https://ark.cn-beijing.volces.com/api/v3",
      "ApiKey": "<MODEL_API_KEY>",
      "Effort": null,
      "Speed": "standard",
      "InferenceGeo": null
    },
    "Tools": [{"Type": "agent_toolset_20260401"}],
    "McpServers": [{"McpServiceId": "mcp-example"}],
    "Skills": [{
      "Type": "external_skill_package",
      "Source": "public_url",
      "Url": "https://skills.example.com/assistant.zip"
    }],
    "KnowledgeContexts": [{
      "Type": "openviking_context",
      "Usage": "knowledge",
      "ContextId": "ov-example",
      "Path": "resources",
      "ResourceScope": {"Mode": "root"},
      "CredentialRef": {
        "type": "identity_api_key_provider",
        "Name": "knowledge-provider",
        "PoolName": "default"
      }
    }],
    "MultiAgent": null,
    "RuntimeId": "r-example",
    "EnvironmentId": "env_example",
    "Metadata": {"source": "agent-api-example"},
    "Payload": {"purpose": "assistant"},
    "Status": "Active",
    "CreatedAt": "2026-10-12T08:00:00Z",
    "UpdatedAt": "2026-10-12T08:00:00Z",
    "ArchivedAt": null
  }
}
```

## 完整创建示例

下列示例包含全部五类嵌套结构。标识和凭据均为占位值，须替换为真实可访问资源；不需要的资源数组可设为 []。

```json
{
  "Name": "agent-api-demo",
  "Description": "Agent API 示例",
  "Type": "shared-runtime",
  "ProjectName": "default",
  "AgentLoop": "adk",
  "RuntimeId": "r-example",
  "EnvironmentId": "env_example",
  "Model": {
    "Id": "example-model",
    "Provider": "openai",
    "BaseUrl": "https://ark.cn-beijing.volces.com/api/v3",
    "ApiKey": "<MODEL_API_KEY>",
    "Effort": null,
    "Speed": "standard",
    "InferenceGeo": null,
    "CompactThreshold": 192000
  },
  "System": "使用可用工具和知识回答问题，不虚构执行结果。",
  "Tools": [
    {
      "Type": "agent_toolset_20260401",
      "DefaultConfig": {"Enabled": true},
      "Configs": [{"Name": "read", "Enabled": true}]
    }
  ],
  "McpServers": [{"McpServiceId": "mcp-example"}],
  "Skills": [
    {
      "Type": "external_skill_package",
      "Source": "public_url",
      "Url": "https://skills.example.com/assistant.zip"
    }
  ],
  "KnowledgeContexts": [
    {
      "type": "openviking_context",
      "usage": "knowledge",
      "context_id": "ov-example",
      "path": "resources",
      "resource_scope": {"mode": "root"},
      "credential_ref": {
        "type": "identity_api_key_provider",
        "Name": "knowledge-provider",
        "PoolName": "default"
      }
    }
  ],
  "MultiAgent": null,
  "Metadata": {"source": "agent-api-example"},
  "Payload": {"purpose": "assistant"},
  "ClientToken": "agent-create-example-001"
}
```

## 更新、版本与生命周期

`UpdateAgent` 必填 `AgentID`；可写字段为 Name、Description、Model、System、Tools、McpServers、Skills、KnowledgeContexts、MultiAgent、Metadata、Payload、EnvironmentId、AgentVersion、ClientToken。不能修改 Type、AgentLoop、RuntimeId，也不接受 RuntimeTemplateId。

省略保留原值；数组配置整体替换，空数组用于清空。Description/System 可用 null 清空；Model 不能为 null。Metadata 按键合并。相同 Model.Id 的对象更新若省略 Effort，可保留原 Effort，其他模型字段不自动继承。AgentVersion 为预期当前版本，不匹配返回 RevisionConflict。

```json
{
  "AgentID": "agent_example",
  "AgentVersion": 1,
  "System": "请用中文回答。",
  "McpServers": [],
  "Skills": [],
  "KnowledgeContexts": [],
  "ClientToken": "agent-update-example-001"
}
```

成功更新生成下一版本，即使参数相同或补丁为空。GetAgent 传 AgentVersion>0 读取历史版本，省略或非正数读取当前对象。已有会话固定创建时的配置；更新后新建会话才能按新版本执行。

ArchiveAgent 必填 AgentID，可选 ClientToken；Active → Archived 为终态，不增加版本，重复归档保留首次时间。DeleteAgent 必填 AgentID，可选 ClientToken，删除后当前对象与版本入口不可见，已有会话快照保留。归档不释放 dedicated-runtime 绑定，删除可释放。

ListAgents 使用 MaxResults、NextToken，可按 RuntimeId、Status、ProjectName 等筛选；ListAgentVersions 必填 AgentID。MaxResults 默认 100，有效范围 1～100；下一页使用原样 NextToken，末页为 null。列表与版本查询的完整筛选参数见 AgentKit 官方 API Explorer。

## 创建对话与调用

本项目使用 Runtime 的 ADK 会话接口，不调用 AgentKit 控制面的 CreateAgentSession。

```http
POST {RuntimeEndpoint}/apps/harness_agent/users/{user_id}/sessions/{session_id}
```

```json
{
  "agentId": "agent_example",
  "environmentId": "env_example",
  "agentVersion": 1
}
```

agentId 必填；参考 Runtime 契约允许 environmentId 省略，但本示例明确提供给定的 Environment，并要求 Cloud 环境绑定 ToolId。agentVersion 可选，本项目固定为创建/回读的正整数版本。会话响应 state 应包含匹配的绑定字段。

```http
POST {RuntimeEndpoint}/run_sse
Accept: text/event-stream
```

```json
{
  "app_name": "harness_agent",
  "user_id": "agent-api-user",
  "session_id": "conversation-001",
  "new_message": {"role": "user", "parts": [{"text": "你好"}]},
  "streaming": true
}
```

请求不再重复提交 Model、Tools、McpServers、Skills、KnowledgeContexts，也不传 harness 覆盖。同一个 Runtime Endpoint 可以承载多个 Agent；会话创建绑定 Agent，调用按 app_name + user_id + session_id 定位该绑定。

## 错误与重试

| 类别 | 常见状态 / 错误 | 处理 |
| --- | --- | --- |
| 控制面鉴权 | 401 AuthenticationError / 403 PermissionDenied | 检查 AK/SK、STS 过期、账号权限和签名地域。 |
| 字段校验 | 400 `InvalidParameter.*` / `MissingParameter.*` | 按字段路径修正；保存成功不代表执行器支持。 |
| 资源访问 | 404 InvalidHarness.NotFound / ResourceNotFound.Environment | 检查账号、资源 ID、版本和归档状态。 |
| 版本冲突 | 409 RevisionConflict | 回读当前版本，确认修改后更新。 |
| Runtime 绑定冲突 | 409 Conflict.RuntimeId | 检查 dedicated-runtime 的独占绑定。 |
| 幂等冲突 / 结果不确定 | IdempotentParameterMismatch / OperationInProgress / ClientTokenExpired / IdempotencyResultUncertain | 不更换令牌盲目重试；先查询资源或联系支持。 |
| Runtime 会话加载 | 422 | 检查 Agent 快照类型、Cloud Environment、平台 MCP ID 和 Skill 支持范围。 |
| Runtime 服务身份 | 403 / 404 / 502 | 区分用户控制面凭据与 Runtime 自身读取 Agent/Environment 的服务凭据。 |
| SSE 或 MCP 连接 | error 事件、HTTP 400/403、连接中断 | 查 Runtime 请求和 MCP 端返回；完整模型文本不等于工具调用通过。 |

公开网关可能将具体业务错误映射为通用错误；保留 HTTP 状态、错误码和 RequestId，不记录凭据或完整服务端正文。CreateAgent/UpdateAgent 不应对未知结果自动重新创建资源。

## 执行支持范围

| 配置 | AgentKit 控制面 | Direct Harness App | Managed Agent 路径 |
| --- | --- | --- | --- |
| Model.Id / Provider / BaseUrl / ApiKey / Effort | 保存；核心字段校验 | 有快照映射 | 按模型适配器消费。 |
| Speed / InferenceGeo / CompactThreshold | 校验并保存 | 参考快照未映射 | 需按具体 loop 确认，压缩阈值在 ADK Chat 原生路径有实现。 |
| 内置 Tools 的启用选择 | 保存 | 支持八种工具的名称选择 | 按执行器支持。 |
| PermissionPolicy / Web 单项策略 | 主要透传 | 参考快照未转发 | 需核验对应策略实现。 |
| custom / mcp_toolset | 主要透传 | 参考快照不加载这两类 | 有自定义工具协议与 URL MCP toolset 适配，仍需匹配运行版本。 |
| McpServiceId 引用 | 透传 | GetMCPService 解析 | 不能据 Direct 路径推断。 |
| URL MCP | 透传 | 缺少平台 ID 会触发 422 | 有 URL 连接分支，凭据通过 Session 关联；Headers 示例非通用支持承诺。 |
| external_skill_package | 透传 | 支持 public_url ZIP | 需按执行器核验。 |
| custom Skill | 保存；控制面 Session 可固定版本 | 只识别完整平台 ID，未传递精确版本 | 有固定技能版本下载路径。 |
| KnowledgeContexts | 规范化并保存 | 参考快照未读取 | 有 OpenViking KnowledgeBase 映射。 |
| MultiAgent | 校验并保存 | 参考快照未转发 | 由多 Agent 调度路径消费。 |

执行支持范围取决于 Runtime 和接口版本。验收时应核对实际运行版本，并观察目标工具、Skill 加载或知识检索的调用和返回。

## 相关文档

- [官方 CreateAgent API Explorer](https://api.volcengine.com/api-explorer?action=CreateAgent&groupName=ExecutionPlane&serviceCode=agentkit&tab=1&version=2025-10-30)：顶层参数、响应与公开接口版本。
- [本项目使用说明](README.md)：配置、独立运行与状态文件。
