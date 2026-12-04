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

- `volcengine`：填写账号 AK/SK 和地域。AK/SK 留空时读取 `HARNESS_INFRA_ACCESS_KEY`、`HARNESS_INFRA_SECRET_KEY`。
- `project_name`：公开 AKX 创建和列表的项目名称，创建省略为 `default`。
- `workspace_id`：兼容已有本地状态的可选字段；当前 Direct 会话绑定不再传 Workspace。
- `agent.model`：填写方舟模型 ID、模型地址及可选凭据，写入 CreateAgent.Model。
- `agent.agent_loop`：使用 `adk`；`agent.system_prompt` 填写 Agent 的系统提示词。
- `runtime_template`：填写 Runtime 镜像、执行角色和规格；`environment.resources` 配置 Cloud Sandbox 的 CPU 和内存规格。
- `environment.apig_gateway_id`：账号没有 Endpoint 时填写，用于 `CreateRoute`；已有多个 Endpoint 时，用 `environment.endpoint_id` 指定要复用的就绪 Endpoint。
模型、MCP、Skill 都在 `agent` 下配置，见[共享配置说明](../README.md#agent-能力)。模型地址、Key 名称和 Key 只写入 Agent，不注入 Runtime；显式 Key 可配置为 `agent.model.api_key: "${MODEL_API_KEY}"`。外部 Skill 写入 Agent；远程 MCP 和 Hub/Space 引用同时作为 Runtime 部署默认值及每轮 `/run_sse` 的能力配置传入，避免会话快照覆盖部署默认值。执行器消费这些配置的能力需与实际 Runtime 镜像版本匹配。

`agent.mcp_servers` 支持远程 `streamable-http` / `sse`，可选 API Key、自定义鉴权头和 Bearer 开关。`agent.skills` 接受 Hub/Space 字符串引用和 `external_skill_package` 对象。Runtime 必须支持 Agent 快照中的外部 Skill、`/run_sse` 能力覆盖及 MCP 自定义鉴权头；旧镜像可能不支持，平台默认镜像也需以实际部署版本和调用结果确认。

## 逐步创建资源

将 `agent.tools` 中 `agent_toolset_20260401` 的 `DefaultConfig.Enabled` 改为 `true`，开启文件和命令工具，保留模板中的其他工具配置：

```yaml
DefaultConfig:
  Enabled: true
  PermissionPolicy:
    Type: "always_allow"
```

Runtime 镜像需提供 Harness App，支持 `agentId`、`environmentId` 和 `agentVersion` 会话绑定，并通过 Runtime KeyAuth 调用。省略 `runtime_template.image_url` 使用平台当前启用的默认镜像；2026-12-02 PROD 北京回读为 `harness-runtime:0.6.6`，不代表所有环境的最新发布版本。旧版 `workspaceId` / `harnessId` 绑定协议不适用本例。Cloud Sandbox 需支持 AIO Sandbox 接口；Runtime 执行角色需具备模型调用、读取 Agent / Environment 配置和管理工具实例的权限。

本例暂不透传 `environment.network` 和 `runtime_template.network`。如需访问业务 VPC，须在平台完成对应 Sandbox 的网络接入和访问权限配置。

## 创建资源

按顺序执行以下五步。每步都可加 `--dry-run` 查看计划，不读取配置、不访问网络。实际执行会创建计费资源。

### 1. CreateRoute

```bash
python run.py create-route
```

已有 Endpoint 时复用；有多个时设置 `environment.endpoint_id`，没有时设置 `environment.apig_gateway_id` 后调用 `CreateRoute`。Cloud Sandbox 创建依赖就绪 Endpoint，需要先完成这一步；Direct 会话使用 Runtime 自己的 Endpoint。

### 2. CreateEnvironment（Cloud）

```bash
python run.py create-environment
```

创建 Cloud Environment，等待 Environment 为 `Active`、Sandbox 为 `Ready`，保存 Sandbox 的 `ToolId`。

`run.py` 发送 `Config.Type=Cloud` 的环境创建命令。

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

脚本自动从本轮状态读取两个 ID，无需在配置中手动填写。Runtime 必须为 `Ready`，Environment 必须为 `Active`。重复执行会通过 `GetAgent` 核验已有绑定；旧流程创建的未绑定 Agent 需在 `cleanup` 后按新顺序重建。

五步完成后，继续下一节。资源 ID 保存在 `../.local/direct/resources.json`；Runtime 的 Endpoint 和调用凭证由脚本读取，无需手动复制。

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

### 3. 更新 Agent

修改 `../config.yaml` 中的 `agent` 部分后执行：

```bash
python run.py update-agent
# 仅预览更新流程，不访问网络
python run.py update-agent --dry-run
```

命令从 `../.local/direct/resources.json` 读取当前 `AgentID`，按 YAML 更新模型、系统提示词、工具和外部 Skill；外部 Skill 空列表会清空 Agent 的 Skills。模型地址和凭据只写入 Agent。远程 URL MCP 与 Hub/Space 字符串引用由后续 `run-sse` 读取 YAML 后传入，不作为控制面资源 ID 提交，Agent 的 McpServers 传空列表。脚本先通过 `GetAgent` 获取当前版本，再携带 `AgentVersion` 调用 `UpdateAgent`，成功后保存新版本。

`agent_loop` 仅支持创建时设置，修改它会在更新前报错。`model.provider` 和 `model.project_name` 沿用现有配置用途，不作为 UpdateAgent 字段提交。此命令不修改 Runtime 的环境变量；本示例每轮传入 MCP 和 Hub/Space 配置，修改这两项后可直接执行 `run-sse`，无需重建 Runtime。

已有会话保留创建时绑定的 Agent 版本；更新后，新建会话使用保存的新版本。建议在 `create-agent` 之后、`create-session` 之前执行更新。已创建会话时，重复执行 `create-session` 不会切换版本。

### 4. 验证远程工具执行

```bash
# 在远端沙箱执行命令
python run.py run-sse --prompt '请在沙箱中执行 echo CLOUD_SANDBOX_OK，只回复真实命令输出。'

# 在远端沙箱写入并读取文件
python run.py run-sse --prompt '请在沙箱的 /tmp/cloud-demo.txt 写入 CLOUD_FILE_OK，然后读取该文件，只回复读取到的内容。'
```

检查 SSE 中的 `functionCall` 和 `functionResponse`，确认工具执行成功，且工具结果包含对应的 `CLOUD_SANDBOX_OK` 或 `CLOUD_FILE_OK`。这些操作发生在远端 Sandbox，验证时以工具返回结果为准。

完成业务 VPC 网络接入后，可继续发送“请在沙箱中访问 `<业务服务健康检查地址>`，返回实际状态码和响应内容”，检查内网访问。

## MCP 与 Skill 使用

在共享 YAML 的 `agent` 下配置外部服务，例如：

```yaml
mcp_servers:
  - name: external_mcp
    endpoint: https://mcp.example.com/mcp
    protocol: streamable-http
    api_key: "${MCP_API_KEY}"
    api_key_header: x-auth-key
    api_key_bearer: false
skills:
  - Type: external_skill_package
    Source: public_url
    Url: "https://skills.example.com/example-skill.zip"
```

`x-auth-key` 会直接携带 Key，不添加 `Bearer`。省略鉴权头配置时，默认使用 `Authorization: Bearer <Key>`；`api_key_bearer` 仅对 `Authorization` 头控制 Bearer 前缀。通过环境变量提供真实 Key：

```bash
read -r -s -p "External MCP Key: " MCP_API_KEY
export MCP_API_KEY
```

外部 Skill 地址必须无需额外鉴权、使用 HTTPS，下载结果必须是包含有效 `SKILL.md` 的 ZIP 包；Runtime 支持跟随下载重定向，不支持为 Skill 配置自定义鉴权头。Runtime 必须能访问 MCP 和 Skill 下载服务。示例只校验配置格式，下载、解包和加载由 Runtime 执行。

创建 Agent 前填写 Skill；已有 Agent 可执行 `update-agent` 更新外部 Skill，新会话才使用新版本。具体配置说明见[共享使用说明](../README.md#mcp-与-skill-验证命令)。资源和会话就绪后，在本目录执行：

```bash
python run.py run-sse --prompt "请实际调用已配置的 docs MCP 的一个只读工具，给出工具名称和真实返回结果。"
python run.py run-sse --prompt "请加载并遵循 your-skill-hub-slug 技能，完成该技能支持的一项任务，说明你读取的技能说明和实际执行结果。"
# 使用上面的外部配置时
python run.py run-sse --prompt "请实际调用已配置的 external_mcp 的一个只读工具，给出工具名称和真实返回结果。"
python run.py run-sse --prompt "请读取 example-skill 的 SKILL.md，并依照技能说明完成一项只读查询，给出实际结果。"
```

替换服务名、技能名及任务描述为实际配置。核对 SSE 中的工具调用与结果，通过 Runtime 日志或实际读取的技能文件确认 Skill 加载成功。MCP 和 Hub/Space 配置修改后下一轮调用生效；外部 Skill 按 Agent 版本绑定，更新后需新会话。要切换 Runtime 镜像或部署默认值，先清理再重新创建整组资源。

## 清理资源

```bash
python run.py cleanup --dry-run
python run.py cleanup
```

脚本按依赖顺序删除 Session、Runtime、SessionStore、Cloud Sandbox 和 Environment，并归档 Harness。共享 Route 和 IAM 角色保留。

创建或清理中断后，保留 `../.local/direct/resources.json`，修复问题后重新执行清理命令。
