# Agent API 独立示例

给定已有的 Runtime ID 和 Environment ID，配置 Agent 的 `Model`、`Tools`、`McpServers`、`Skills`、`KnowledgeContexts`，创建 Agent、创建绑定会话并通过 `/run_sse` 对话。本目录可整体复制使用，不读取父目录代码、配置或状态。

```mermaid
flowchart LR
    A[配置 Agent] --> B[CreateAgent]
    B --> C[绑定会话]
    C --> D[Runtime 调用模型与工具]
    D --> E[SSE 返回结果]
```

## 准备配置

需要 Python 3.11+、`uv`、可调用 AgentKit 控制面的 AK/SK（或完整 STS 三件套）、Ready 的 Runtime，以及 Active 且绑定 ToolId 的 Cloud Environment。Runtime 须发布 `harness_agent` App，且其服务身份能读取该 Agent 和 Environment。Runtime、Environment 与凭据须属于可访问的同一账号及地域。

```bash
cd python/01-tutorials/08-agentkit-infra/agent-api
uv venv --python 3.11
source .venv/bin/activate
uv pip install --index-url https://mirrors.aliyun.com/pypi/simple -r requirements.txt
cp config.yaml.example config.yaml
```

在 `config.yaml` 填写已有资源和模型。控制面凭据可留空，从 `VOLCENGINE_ACCESS_KEY`、`VOLCENGINE_SECRET_KEY`、`VOLCENGINE_SESSION_TOKEN` 等环境变量获取；或填写完整 `${ENV_NAME}` 引用。`session_token` 是 STS 安全令牌，不是 Agent 会话 ID。

模板包含全部五类嵌套结构。完整配置需要设置模板引用的模型、平台 MCP 服务、公开 Skill ZIP 和 OpenViking Context/provider 环境变量；无需使用的 `McpServers`、`Skills`、`KnowledgeContexts` 可直接设为 `[]`。字段说明、完整 JSON 示例及各执行路径的支持范围见 [Agent 字段参考](agent-api.md)。

`Model.ApiKey` 和 MCP 内联鉴权值会随 Agent 配置保存，读取接口可能返回原值。不要提交真实配置。OpenViking 使用 `credential_ref` 指向 Identity provider，不填写明文 Key。

## 创建与调用

以下命令在已激活的虚拟环境中执行。每次打开新终端，先在本目录运行 `source .venv/bin/activate`。

```bash
# 仅检查配置，不发起请求。
python run.py validate

# 一次完成创建 Agent、创建会话、执行一轮对话。
python run.py run
```

也可逐步执行：

```bash
python run.py create-agent
python run.py get-agent
python run.py get-runtime
python run.py create-session
python run.py run-sse --prompt "请根据可用知识回答我的问题。"
```

复用已创建的 Agent，或创建另一个会话：

```bash
python run.py run --agent-id agent_example --session-id conversation-002
python run.py run-sse --agent-id agent_example --session-id conversation-002 --prompt "继续"
```

所有命令支持 `--config /path/to/config.yaml`。默认状态文件为配置旁的 `.agent-state.json`，仅保存 Agent ID、版本、资源 ID、地域、ClientToken 和请求摘要。Runtime Endpoint 与 Key 每次从 GetRuntime 回读，仅保留在内存。

重复执行 `create-agent` 或 `run` 时复用状态中的 Agent；创建失败后保留 ClientToken，可按同一请求重试。已有状态的配置发生变化时，程序拒绝自动创建第二个 Agent。需要创建另一个配置的 Agent 时使用 `--state another.state.json` 和新的 `--session-id`；不要删除状态来盲目重试不确定的创建结果。ClientToken 的服务端重放窗口为 24 小时。

SSE 输出保留模型文本、工具调用和工具返回事件，并隐藏已知凭据。连接中断、错误事件或未收到完整模型文本时返回非零退出码。模型回复成功本身不证明 MCP、Skill 或知识已实际使用，应结合对应调用与返回事件判断。

## 配置归属与执行边界

| 配置 | 保存位置 | 本示例的行为 |
| --- | --- | --- |
| Model / Tools / McpServers / Skills / KnowledgeContexts | Agent | 原样提交到 CreateAgent。 |
| Runtime ID / Environment ID | Agent 绑定与会话绑定 | 引用既有资源。 |
| Endpoint / Runtime Key | Runtime | GetRuntime 自动回读。 |
| 用户、会话 ID、消息 | Runtime 会话 / 本轮请求 | 按 App + user_id + session_id 定位。 |

本示例不发送 `harness` 配置覆盖。平台 MCP 服务使用 `McpServiceId`；URL 类型 MCP 的 Agent 快照加载在当前参考 Direct Runtime 实现中会触发 422，不能直接改填 URL 后期望对话成功。已有 `run-sse` 教程的请求级 MCP 方案是另一条调用路径。

控制面保存 `KnowledgeContexts`，但参考 Direct 快照实现尚未将它映射为知识检索配置；知识消费实现存在于 Managed Agent 执行路径，不能把两条路径的能力混为一谈。工具的权限策略、自定义工具回传、MultiAgent 等配置同样需要匹配执行器。详情见 [支持范围](agent-api.md#执行支持范围)。
