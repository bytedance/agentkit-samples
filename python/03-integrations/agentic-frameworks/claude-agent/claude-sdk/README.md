# Claude Agent SDK 托管到 AgentKit Runtime 脚手架

## 概述

本项目参考 AWS 的 [Claude Agent SDK on AgentCore Runtime](https://github.com/awslabs/agentcore-samples/tree/main/03-integrations/agentic-frameworks/claude-agent/claude-sdk)，保留 Python Claude Agent SDK 的原生执行方式，将 AWS 的 Bedrock 凭据和 AgentCore 适配层替换为 FastAPI 与 AgentKit Runtime。

每次调用都会启动一个独立的 Claude CLI 子进程，使用独立的临时工作目录和配置目录。默认禁用工具、MCP、主机设置和自动记忆，只执行一轮文本生成。它是可二次开发的托管脚手架，不是默认开放 Shell 或文件写入能力的编程沙箱。

## 核心功能

- `POST /invoke` 接收 `{"prompt":"..."}`，返回 `{"response":"..."}`。
- 每次请求使用独立工作区，结束后自动清理，不共享 Claude 会话文件。
- 默认禁用工具、MCP、用户/项目设置和自动记忆，限制一轮执行。
- 提供请求超时、输入长度限制、配置检查和面向调用方的错误脱敏。
- 提供不调用真实模型的离线测试、自定义 Dockerfile 和 AgentKit 发布配置。
- 支持本地修改调试、云端调用、实例日志查看和版本回滚。

## Agent 能力

- **Claude Agent SDK**：负责模型调用和 Agent 执行循环；Python SDK 自带对应版本的 Claude CLI。
- **AgentKit Runtime**：负责容器托管、弹性伸缩、网关鉴权、版本发布和日志观测。
- **FastAPI**：提供 `/invoke` 业务接口和 `/ping` 健康检查接口。
- **模型**：默认 `claude-opus-5-5`，可通过 `ANTHROPIC_MODEL` 修改。

默认安全边界由 `agent.py` 中的 `options()` 定义。系统提示词不是授权边界；开放工具前必须同时评估文件系统、网络和凭据泄露风险。

## 目录结构说明

```text
claude-sdk/
├── .agentkit/
│   ├── .gitignore          # 排除发布产物
│   └── agentkit.yaml       # AgentKit 资源、环境和鉴权配置
├── tests/
│   └── test_agent.py       # 离线配置及 HTTP 契约测试
├── .dockerignore           # 防止密钥和本地产物进入构建上下文
├── .env.example            # 环境变量示例，不包含真实凭据
├── .gitignore              # 排除 .env、虚拟环境和发布产物
├── Dockerfile              # AgentKit Runtime 容器构建文件
├── LICENSE                 # Apache 2.0
├── README.md               # 中文说明
├── README_en.md            # 英文说明
├── agent.py                # Claude Agent SDK 与 FastAPI 入口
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
| `SYSTEM_PROMPT` | 简洁文本回答 | Agent 的系统提示词 |
| `REQUEST_TIMEOUT_SECONDS` | `120` | 单次请求超时，范围为 `(0, 600]` 秒 |

> **协议限制**：AgentKit 模型服务文档中的 `MODEL_AGENT_API_BASE` 调用示例使用 OpenAI 兼容协议，不能直接作为本项目的 `ANTHROPIC_BASE_URL`。只有确认端点支持 Claude Code/Anthropic Messages API 后才能使用，不能用 OpenAI 的 `/v1/chat/completions` 地址替代。

`.env` 已被 `.gitignore` 和 `.dockerignore` 排除。不要把真实密钥写入 `agent.py`、Dockerfile、YAML 或 README。

### 调试方法

先运行不依赖模型凭据的离线测试：

```bash
python -m unittest discover -s tests -v
```

启动本地服务，程序会读取当前目录的 `.env`，但已存在的 shell 环境变量优先：

```bash
python agent.py
```

另开终端检查服务和真实模型调用：

```bash
curl -sS http://127.0.0.1:8000/ping

curl -sS http://127.0.0.1:8000/invoke \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"Explain rainbows in one sentence."}'
```

修改 Agent 行为时，优先编辑 `agent.py` 中的 `options()`：

- 修改 `system_prompt` 调整行为。
- 修改 `model`、`max_turns` 或超时控制执行边界。
- 默认 `tools=[]` 是真正限制可用工具集合；`allowed_tools` 只负责自动批准，不能单独充当工具白名单。
- 如需文件、Shell、MCP 或多轮会话能力，需要显式修改配置并补充隔离、持久化及安全测试，不能只删除一行限制。

也可以在与云端一致的容器中调试：

```bash
docker build -t claude-agent-sdk:local .
docker run --rm --env-file .env -p 127.0.0.1:8000:8000 claude-agent-sdk:local
```

## AgentKit 部署

### 1. 检查 CLI 与云账号

本样例使用 AgentKit CLI `1.0.0` 的 `release` 流程：

```bash
agentkit --version
agentkit --provider volcengine whoami
```

未登录时可根据组织要求使用 `agentkit --provider volcengine login --console`，或通过受保护的环境变量提供云管理凭据。云管理凭据与模型 API Key 是两套独立凭据。

默认配置为火山引擎 `cn-beijing`、`default` 项目、Runtime 名称 `claude-agent-sdk`。部署前可在 `.agentkit/agentkit.yaml` 中修改这些值。

### 2. 配置 Runtime 环境变量

AgentKit CLI 发布时会读取 `.env`，并将 `.agentkit/agentkit.yaml` 中的变量引用解析后注入 Runtime。仓库只保存 `${ANTHROPIC_API_KEY}` 等形式的引用，不保存真实密钥。

发布配置同时支持 API Key、Bearer Token 和自定义 Base URL，无需因为认证方式修改 YAML。直连 Anthropic 时只需填写 API Key；使用兼容网关时，按网关要求填写 Token 和 Base URL，并将 API Key 留空。若网关在外层注入模型凭据，可以只配置 Base URL。应用会拒绝三者都为空的请求，避免把配置缺失误报成上游模型故障。

### 3. 构建并发布

分步执行便于定位构建和发布问题：

```bash
agentkit release build
agentkit release apply
agentkit runtime show claude-agent-sdk --region cn-beijing
```

也可以使用 `agentkit release` 一次完成构建和发布。根目录 Dockerfile 优先于 CLI 生成的 Dockerfile，应用监听 `0.0.0.0:8000`，Runtime 使用 `key_auth` 网关鉴权。

> **敏感信息提醒**：AgentKit CLI 1.0.0 的 `runtime show` 会显示环境变量值，包括模型 Token。不要把其输出直接粘贴到工单、群聊或公开日志；共享前必须脱敏。

### 4. 调用与排障

```bash
agentkit invoke run "Explain rainbows in one sentence." \
  --runtime-id claude-agent-sdk

agentkit runtime logs claude-agent-sdk --region cn-beijing --limit 200
agentkit runtime versions claude-agent-sdk --region cn-beijing
```

需要查看原始响应时，在 `invoke run` 后增加 `--raw`。业务调用成功才代表模型链路可用；仅构建成功或 Runtime Ready 不能证明模型配置正确。

修改代码后重新执行 `agentkit release build` 和 `agentkit release apply`。仅修改 `.env` 中的模型配置时，重新执行 `agentkit release apply` 即可更新 Runtime 配置。回滚到历史版本：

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

接口响应结构如下，实际回答文本由模型生成：

```json
{
  "response": "彩虹是阳光在雨滴中发生折射、反射和色散后形成的彩色圆弧。"
}
```

离线测试覆盖工具禁用、CLI 参数转换、输入边界、隔离目录清理、并发上限、配置缺失、超时和错误脱敏：

```text
Ran 11 tests
OK
```

## 常见问题

### 为什么返回 `Not logged in` 或 `Invalid API key`？

检查 `.env` 是否位于当前目录、变量是否传入 Runtime，以及 API Key、Base URL 和模型名称是否属于同一套接入方式。不要复用个人 Claude 订阅的 OAuth 登录状态作为产品凭据。

### 为什么模型网关返回 404 或协议错误？

确认网关实现的是 Anthropic Messages API，而不是仅支持 OpenAI Chat Completions。`ANTHROPIC_BASE_URL` 应填写供应商为 Claude Code/Anthropic SDK 提供的地址，不要拼接具体的 `/v1/messages` 路径。

### 为什么调用方看不到上游详细错误？

这是脚手架的默认脱敏行为，避免提示词、密钥或供应商响应泄露给调用方。请通过本地控制台或 `agentkit runtime logs` 排障；日志仍应按业务数据规范保护。

### 是否支持多轮会话？

当前与 AWS 参考样例一致，每次请求都是独立单轮调用，不保留会话。多轮场景需要另行设计 `ClaudeSDKClient` 或 SessionStore 与持久化存储的映射，不能依赖临时目录。

### 如何开放工具？

在 `options()` 中同时调整 `tools`、权限模式和工作区策略，并重新评估容器用户、网络出口、并发和凭据隔离。系统提示词不能代替授权控制。

## 代码许可

本工程遵循 Apache 2.0 License。
