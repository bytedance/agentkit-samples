# Claude Agent SDK 托管到 AgentKit Runtime 脚手架

## 概述

本项目参考 AWS 的 [Claude Agent SDK on AgentCore Runtime](https://github.com/awslabs/agentcore-samples/tree/main/03-integrations/agentic-frameworks/claude-agent/claude-sdk)，保留 Python Claude Agent SDK 的原生执行方式，并使用 **`agentkit-sdk-python` 的 `AgentkitAgentServerApp`** 托管到 AgentKit Runtime。

项目通过自定义 ADK `BaseAgent` 的 `_run_async_impl()` 调用 Claude Agent SDK，由 AgentKit SDK 负责 HTTP、会话和事件协议。业务代码不会直接创建 FastAPI 应用，也不需要用 VeADK Agent 或模型替换 Claude Agent SDK。

每次 Agent 调用都会启动独立的 Claude CLI 子进程，使用独立临时工作目录和配置目录。默认禁用工具、MCP、主机设置和自动记忆，只执行一轮文本生成。它是可二次开发的托管脚手架，不是默认开放 Shell 或文件写入能力的编程沙箱。

### AWS 对照与 AgentKit 增强

| AWS 参考样例 | 本脚手架 | 状态 |
| --- | --- | --- |
| 请求级临时工作区 | 独立工作区并在结束后清理 | 已对齐 |
| 隔离 Claude CLI 配置 | 请求级 `CLAUDE_CONFIG_DIR`，并禁用自动记忆 | 已对齐 |
| 禁用工具、MCP、子 Agent | 空工具/MCP、单轮执行 | 已对齐 |
| 两分钟超时 | 默认 120 秒，可通过环境变量调整 | 已增强 |
| 输入校验与错误脱敏 | 保留，并增加模型并发上限 | 已增强 |
| 非 root Linux 容器 | 非 root AgentKit Python 3.12 容器 | 已对齐 |
| 离线测试 | 13 个执行及 Agent Server 协议测试 | 已增强 |
| CloudFormation Runtime 模板 | AgentKit YAML、云构建、发布和版本回滚 | 已对齐 |
| Bedrock IAM Role 免模型密钥 | 使用模型 Key/Token，或由兼容代理在外层注入凭据 | **接入差异，非等价 IAM 替代** |
| 固定 `{"response":...}` JSON | AgentKit 标准 ADK Event/SSE、`/run` 和会话协议 | **协议差异** |

AgentKit 还额外提供网关鉴权、弹性伸缩、实例日志和版本管理。A2A、自定义 JWT、长期记忆、知识库、MCP、私网和 APMPlus 属于按需扩展项；当前样例未配置这些资源时，不代表它们已经启用。默认会话存储为内存实现，不能当作持久记忆。

## 核心功能

- `AgentkitAgentServerApp(agent=root_agent)` 提供标准 Agent Server 托管入口。
- `POST /invoke` 接收 `{"prompt":"..."}`，通过 SSE 返回序列化 ADK Event。
- 支持 `GET /list-apps`、会话创建和 `POST /run` 等 AgentKit/ADK 协议。
- 每次 Claude 调用使用独立工作区，结束后自动清理，不共享 Claude CLI 配置。
- 默认禁用工具、MCP、用户/项目设置和自动记忆，限制一轮执行。
- 提供总超时、输入长度限制、并发上限、配置检查和错误脱敏。
- 提供离线测试、自定义 Dockerfile、AgentKit 发布配置及云端调试说明。

## Agent 能力

- **Claude Agent SDK**：负责模型调用和 Agent 执行循环；Python SDK 自带对应版本的 Claude CLI。
- **自定义 ADK BaseAgent**：把当前用户消息交给 Claude，并把最终文本包装成 ADK Event。
- **AgentkitAgentServerApp**：负责应用发现、会话、SSE、`/run` 及 Runtime 服务启动。
- **AgentKit Runtime**：负责容器托管、弹性伸缩、网关鉴权、版本发布和日志观测。
- **模型**：默认 `claude-opus-5-5`，可通过 `ANTHROPIC_MODEL` 修改。

默认安全边界由 `agent.py` 中的 `options()` 定义。系统提示词不是授权边界；开放工具前必须同时评估文件系统、网络和凭据泄露风险。

## 目录结构说明

```text
claude-sdk/
├── .agentkit/
│   ├── .gitignore          # 排除发布产物
│   └── agentkit.yaml       # AgentKit 资源、环境和鉴权配置
├── tests/
│   └── test_agent.py       # 离线执行及 Agent Server 协议测试
├── .dockerignore           # 防止密钥和本地产物进入构建上下文
├── .env.example            # 环境变量示例，不包含真实凭据
├── .gitignore              # 排除 .env、虚拟环境和发布产物
├── Dockerfile              # AgentKit Runtime 容器构建文件
├── LICENSE                 # Apache 2.0
├── README.md               # 中文说明
├── README_en.md            # 英文说明
├── agent.py                # Claude Agent、BaseAgent 与 AgentKit 服务入口
├── dataset.json            # 示例问答数据
├── project.yaml            # Sample 元数据
├── requirements-dev.txt    # 本地测试依赖
└── requirements.txt        # Runtime 依赖
```

## 本地运行

### 前置准备

1. Python 3.12 或更高版本。
2. 一个 Anthropic API Key，或真正兼容 Anthropic Messages API 的模型网关。
3. 如需部署，准备 AgentKit CLI、火山引擎账号及 Runtime 构建所需权限。
4. 如需验证容器，安装 Docker。

真实模型调用会产生费用。离线单元测试不会启动模型进程，也不会消耗模型额度。

### 依赖安装

进入本目录后创建虚拟环境：

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-dev.txt
```

也可以使用 `uv`：

```bash
uv venv --python 3.12 .venv
source .venv/bin/activate
uv pip install -r requirements-dev.txt
```

核心版本为 `agentkit-sdk-python==0.9.5`、`google-adk==2.7.0` 和 `claude-agent-sdk==0.2.187`。

### 环境准备

```bash
cp .env.example .env
```

编辑 `.env`，至少配置一种模型接入方式：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `ANTHROPIC_API_KEY` | 无 | 直连 Anthropic 时使用；也可由兼容网关使用该请求头 |
| `ANTHROPIC_AUTH_TOKEN` | 无 | 使用 Bearer Token 的兼容网关可选；不要与 API Key 混用 |
| `ANTHROPIC_BASE_URL` | Anthropic 官方地址 | Anthropic 兼容网关地址；可配合网关注入凭据使用 |
| `ANTHROPIC_MODEL` | `claude-opus-5-5` | 模型或网关可调用的模型名称 |
| `SYSTEM_PROMPT` | 简洁文本回答 | Claude Agent 的系统提示词 |
| `REQUEST_TIMEOUT_SECONDS` | `120` | 单次 Claude 调用超时，范围为 `(0, 600]` 秒，包含排队时间 |

> **协议限制**：AgentKit 模型服务文档中的 `MODEL_AGENT_API_BASE` 调用示例使用 OpenAI 兼容协议，不能直接作为本项目的 `ANTHROPIC_BASE_URL`。只有确认端点支持 Claude Code/Anthropic Messages API 后才能使用，不能用 OpenAI 的 `/v1/chat/completions` 地址替代。

`.env` 已被 `.gitignore` 和 `.dockerignore` 排除。不要把真实密钥写入源码、Dockerfile、YAML 或 README。

### 调试方法

先运行不依赖模型凭据的离线测试：

```bash
python -m unittest discover -s tests -v
```

启动由 `AgentkitAgentServerApp` 管理的本地服务：

```bash
python agent.py
```

另开终端验证应用发现和真实 `/invoke` 调用：

```bash
curl -sS http://127.0.0.1:8000/list-apps

curl -N -sS http://127.0.0.1:8000/invoke \
  -H 'Content-Type: application/json' \
  -H 'user_id: local-user' \
  -H 'session_id: local-invoke-session' \
  -d '{"prompt":"Explain rainbows in one sentence."}'
```

`/invoke` 返回 `text/event-stream`。每个 `data:` 帧是一个序列化 ADK Event，最终文本位于 `content.parts[].text`，不是自定义 `{"response":...}` JSON。

验证标准会话和 `/run` 协议：

```bash
curl -sS -X POST \
  http://127.0.0.1:8000/apps/claude_agent/users/local-user/sessions/local-run-session \
  -H 'Content-Type: application/json' \
  -d '{}'

curl -sS -X POST http://127.0.0.1:8000/run \
  -H 'Content-Type: application/json' \
  -d '{
    "app_name": "claude_agent",
    "user_id": "local-user",
    "session_id": "local-run-session",
    "new_message": {"role":"user", "parts":[{"text":"Explain rainbows in one sentence."}]},
    "streaming": false
  }'
```

若本机代理导致 localhost 返回非应用生成的 403，可在 curl 中增加 `--noproxy '*'` 后再判断应用状态。

修改 Agent 行为时：

- 编辑 `options()` 调整 Claude 的 `system_prompt`、模型和执行边界。
- 编辑 `ClaudeAgent._run_async_impl()` 调整 ADK 上下文与 Claude 之间的转换。
- 默认 `tools=[]` 是真正限制工具集合；`allowed_tools` 只负责自动批准，不能单独充当白名单。
- 如需文件、Shell、MCP 或 Claude 原生多轮会话，需要显式补充隔离、持久化及安全测试，不能只删除一行限制。

## AgentKit 部署

### 1. 检查 CLI 与云账号

本样例使用 AgentKit CLI `1.0.0` 的 `release` 流程：

```bash
agentkit --version
agentkit --provider volcengine whoami
```

未登录时可使用 `agentkit --provider volcengine login --console`，或通过受保护的环境变量提供云管理凭据。云管理凭据与模型 API Key 是两套独立凭据。

默认配置为火山引擎 `cn-beijing`、`default` 项目、Runtime 名称 `claude-agent-sdk`。部署前可在 `.agentkit/agentkit.yaml` 中修改这些值。

### 2. 配置 Runtime 环境变量

AgentKit CLI 发布时读取 `.env`，并将 `.agentkit/agentkit.yaml` 中的变量引用解析后注入 Runtime。仓库只保存变量引用，不保存真实密钥。

发布配置同时支持 API Key、Bearer Token 和自定义 Base URL，无需因为认证方式修改 YAML。直连 Anthropic 时只需填写 API Key；使用兼容网关时，按网关要求填写 Token 和 Base URL，并将 API Key 留空。若网关在外层注入模型凭据，可以只配置 Base URL。应用会拒绝三者都为空的 Claude 调用。

### 3. 构建并发布

分步执行便于定位构建和发布问题：

```bash
agentkit release build
agentkit release apply
agentkit runtime versions claude-agent-sdk --region cn-beijing
```

也可以使用 `agentkit release` 一次完成构建和发布。根目录 Dockerfile 优先于 CLI 生成的 Dockerfile，`agent_server_app.run()` 监听 `0.0.0.0:8000`，Runtime 使用 `key_auth` 网关鉴权。

> **敏感信息提醒**：AgentKit CLI 1.0.0 的 `runtime show` 会显示环境变量值，包括模型 Token。不要把其输出直接粘贴到工单、群聊或公开日志；共享前必须脱敏。需要查看状态时优先使用不展示环境变量的列表或版本命令。

### 4. 云端调用与排障

```bash
agentkit invoke run "Explain rainbows in one sentence." \
  --runtime-id claude-agent-sdk

agentkit runtime logs claude-agent-sdk --region cn-beijing --limit 50
agentkit runtime versions claude-agent-sdk --region cn-beijing
```

需要查看原始 SSE 事件时，在 `invoke run` 后增加 `--raw`。业务调用成功才代表模型链路可用；仅构建成功或 Runtime Ready 不能证明模型配置正确。

修改代码后重新执行 `agentkit release build` 和 `agentkit release apply`。仅修改 `.env` 中的模型配置时，重新执行 `agentkit release apply`。回滚到历史版本：

```bash
agentkit runtime release claude-agent-sdk --rev <版本号> --region cn-beijing
```

`agentkit runtime attach claude-agent-sdk` 可进入实例排障，但终端内的修改不会写回本地代码或镜像，持久修改仍需重新构建发布。

默认 `min_instance: 0` 允许缩容到零，可能产生冷启动；需要常驻实例时改为 `1`。AgentKit CLI 1.0.0 要求 Runtime `max_concurrency` 最低为 10，因此应用通过 `MODEL_CONCURRENCY_LIMIT = 2` 将活跃 Claude CLI 子进程限制为 2，多余请求排队且排队时间计入总超时。调整并发前应测量实际内存。

## 示例提示词

- 用一句话解释彩虹。
- 用三点说明为什么单元测试不应该调用真实模型。
- 将“请求之间不能共享临时文件”改写成一条工程规范。

## 效果展示

`/invoke` 的 SSE 数据帧包含标准 ADK Event。以下省略其他运行元数据：

```text
data: {"content":{"parts":[{"text":"ok"}],"role":"model"},"turnComplete":true,"author":"claude_agent"}
```

离线测试覆盖工具禁用、CLI 参数转换、输入边界、隔离目录清理、并发上限、配置缺失、超时、错误脱敏，以及真实 AgentKit `/list-apps` 和 `/invoke` SSE 协议：

```text
Ran 13 tests
OK
```

## 常见问题

### 为什么看到 `Not logged in` 或 `Invalid API key`？

检查 `.env` 是否位于当前目录、变量是否传入 Runtime，以及 API Key、Base URL 和模型名称是否属于同一套接入方式。不要复用个人 Claude 订阅的 OAuth 登录状态作为产品凭据。

### 为什么模型网关返回 404 或协议错误？

确认网关实现的是 Anthropic Messages API，而不是仅支持 OpenAI Chat Completions。`ANTHROPIC_BASE_URL` 应填写供应商为 Claude Code/Anthropic SDK 提供的地址，不要拼接具体的 `/v1/messages` 路径。

### 为什么没有自定义 HTTP 状态码和固定 JSON 响应？

HTTP、SSE、会话和事件序列化由 `AgentkitAgentServerApp` 统一负责。Claude 执行层只返回文本或抛出经过脱敏的错误，避免绕过 AgentKit 的标准协议。

### 是否支持多轮会话？

AgentKit 默认使用内存会话服务保存 ADK 会话和事件，实例重启后不保留。当前 Claude 调用仍是独立的单轮执行，不会恢复 Claude CLI 内部会话，也不会自动把 ADK 历史注入 Claude。需要完整多轮能力时，应另行设计历史映射或 SessionStore。

### 如何开放工具？

在 `options()` 中同时调整 `tools`、权限模式和工作区策略，并重新评估容器用户、网络出口、并发和凭据隔离。系统提示词不能代替授权控制。

## 代码许可

本工程遵循 Apache 2.0 License。
