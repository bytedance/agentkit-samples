# AgentKit 代码工坊

欢迎来到 AgentKit 代码工坊（Samples）仓库！

AgentKit 是火山引擎推出的企业级 AI Agent 开发平台，为开发者提供完整的 Agent 构建、部署和运维解决方案。平台通过标准化的开发工具链和云原生基础设施，显著降低复杂智能体应用的开发部署门槛。

本代码库包含了一系列示例和教程，帮助您理解、实现和集成 AgentKit 的各项功能到您的应用中。

## ➤ 项目结构

AgentKit 代码工坊为让您快速上手 AgentKit 平台，提供了不同入门等级的示例和教程：

- **基础教程**：包含了简单的 Agent 示例，能够帮助您快速理解 AgentKit 的基本概念和使用方法
- **使用案例**：针对有一定经验的开发者，提供了较为复杂的 Agent 实现和定制化示例

## ➤ 前置准备

| **环境要求** | **说明** |
| -------- | -------- |
| Python 3.10+ | 确保您的开发环境中安装了 Python 3.10 或更高版本 |
| [`veadk-python`](https://pypi.org/project/veadk-python/) | 您需要安装 `veadk-python` 来执行代码 |
| [`agentkit-sdk-python`](https://pypi.org/project/agentkit-sdk-python/) | 您需要安装 `agentkit-sdk-python` 来与 AgentKit 平台进行交互 |
| Docker（可选） | 用于本地容器构建 |

## ➤ 解决方案列表

| 场景 | 适合什么需求 | 怎么判断部署有效 |
|---|---|---|
| [S01 基础新建](python/enterprise-agentic-ai-platform-blueprint/samples/launch-new-basic/README.md) | 从最小应用模板发布一个 Agent，验证入站鉴权和模型接入 | Runtime 就绪；授权调用返回预期结果；匿名调用被拒绝；按要求核对 Trace |
| [S02 默认订单 Demo](python/enterprise-agentic-ai-platform-blueprint/samples/launch-existing-basic/README.md) | 用仓库提供的源码交付订单查询 Agent，无需准备原服务 | 核对[五组订单用例](python/enterprise-agentic-ai-platform-blueprint/samples/launch-existing-basic/fixtures/requests.yaml)、业务输出和 `lookup_order` 的工具结果 |
| [S03 固定订单 Demo](python/enterprise-agentic-ai-platform-blueprint/samples/launch-new-tool-mcp/README.md) | 新建 MCP 查单链路，可选复用模型路由 | 授权查单返回预期订单，未授权请求被拒绝 |
| [S04 OpenViking FAQ（预览）](python/enterprise-agentic-ai-platform-blueprint/samples/launch-new-knowledge-qa/README.md) | 引用已有 FAQ 做员工答疑 | 核对出处、转人工、跨 Runtime 续读和用户隔离 |

## ➤ 样例列表

| **名称**                                                                                                                    | **难度** | **描述**                                                             |
|---------------------------------------------------------------------------------------------------------------------------| - |--------------------------------------------------------------------|
| [`hello_world`](https://github.com/bytedance/agentkit-samples/tree/main/python/01-tutorials/01-agentkit-runtime/hello_world)               | ![label](https://img.shields.io/badge/%E5%85%A5%E9%97%A8-E6E6FA) | 入门级对话智能体，展示如何创建一个具备短期记忆能力的基础 AI Agent                              |
| [`multi_agents`](https://github.com/bytedance/agentkit-samples/tree/main/python/01-tutorials/01-agentkit-runtime/multi_agents)             |  ![label](https://img.shields.io/badge/%E5%85%A5%E9%97%A8-E6E6FA) | 多智能体协作示例，展示如何通过层级结构和专业分工实现复杂任务的智能化处理                               |
| [`image_video_tools`](https://github.com/bytedance/agentkit-samples/tree/main/python/01-tutorials/01-agentkit-runtime/image_video_tools) | ![label](https://img.shields.io/badge/%E5%85%A5%E9%97%A8-E6E6FA) | 图片与视频生成智能体，展示多种 VeADK 内置工具能力                                       |
| [`mcp_simple`](https://github.com/bytedance/agentkit-samples/tree/main/python/01-tutorials/01-agentkit-runtime/mcp_simple)                 | ![label](https://img.shields.io/badge/%E5%85%A5%E9%97%A8-E6E6FA) | MCP 集成示例，通过 MCP 协议实现 Agent 调用火山引擎 TOS 对象存储服务                       |
| [`vikingdb_agent`](https://github.com/bytedance/agentkit-samples/tree/main/python/01-tutorials/06-agentkit-knowledge/viking_knowledge)               | ![label](https://img.shields.io/badge/%E5%85%A5%E9%97%A8-E6E6FA) | 基于火山引擎 VeADK 和 VikingDB 构建的 RAG（检索增强生成）示例，展示如何通过向量检索实现专业文档知识库的智能问答 |
| [`vikingmem_agent`](https://github.com/bytedance/agentkit-samples/tree/main/python/01-tutorials/05-agentkit-memory/viking_memory)             | ![label](https://img.shields.io/badge/%E5%85%A5%E9%97%A8-E6E6FA) | 基于火山引擎 VeADK 和 VikingDB 构建的记忆管理示例，展示如何实现智能体的短期记忆和长期记忆功能            |
| [`a2a_simple`](https://github.com/bytedance/agentkit-samples/tree/main/python/01-tutorials/01-agentkit-runtime/a2a_simple)                 | ![label](https://img.shields.io/badge/%E5%85%A5%E9%97%A8-E6E6FA) | 分布式多 Agents 示例，展示如何实现智能体之间的通信和协作                                   |
| [`call_hiagent` · Hi Agent 与 AgentKit 双向调用](python/01-tutorials/01-agentkit-runtime/call_hiagent/README.md) | ![label](https://img.shields.io/badge/%E6%99%AE%E9%80%9A-008000) | 从 AgentKit 通过 VeADK 或 A2A Client 调用 Hi Agent（支持 HTTP / JSON-RPC 入口），或通过 Hi Agent 的 MCP 工具、HTTP 插件调用 AgentKit 智能体。 |
| [`agent_callbacks`](https://github.com/bytedance/agentkit-samples/tree/main/python/01-tutorials/01-agentkit-runtime/callback)              | ![label](https://img.shields.io/badge/%E5%85%A5%E9%97%A8-E6E6FA) | Agent 运行时生命周期回调示例，展示 Agent 生命周期各阶段的回调函数和护栏功能                       |
| [`旅行规划助手`](https://github.com/bytedance/agentkit-samples/tree/main/python/workshop/beginner/travel_concierge)               | ![label](https://img.shields.io/badge/%E6%99%AE%E9%80%9A-008000) | 结合 Web 搜索工具和专业领域知识，自动规划完整的旅行行程                                     |
| [`餐厅智能点餐助手`](https://github.com/bytedance/agentkit-samples/tree/main/python/02-use-cases/restaurant_ordering)          | ![label](https://img.shields.io/badge/%E6%99%AE%E9%80%9A-008000) | 通过点餐智能体，实现复杂业务流程、异步工具调用、上下文管理和自定义插件等高级特性                           |
| [`实时语音聊天助手`](https://github.com/bytedance/agentkit-samples/tree/main/python/01-tutorials/01-agentkit-runtime/realtime_voice)                              | ![label](https://img.shields.io/badge/%E8%BF%9B%E9%98%B6-CD853F) | 实时语音聊天助手，它包含了Python服务端和用于用户交互的Web客户端                               |
| [`AI 编程助手`](https://github.com/bytedance/agentkit-samples/tree/main/python/02-use-cases/ai_coding)                              | ![label](https://img.shields.io/badge/%E8%BF%9B%E9%98%B6-CD853F) | AI 编程助手，帮助开发者编写和优化代码                                               |
| [`客户服务智能体`](https://github.com/bytedance/agentkit-samples/tree/main/python/02-use-cases/customer_support)                       | ![label](https://img.shields.io/badge/%E8%BF%9B%E9%98%B6-CD853F) | 提供自动的售后咨询和售前导购                                                     |
| [`视频生成智能体`](https://github.com/bytedance/agentkit-samples/tree/main/python/02-use-cases/video_gen)                              | ![label](https://img.shields.io/badge/%E8%BF%9B%E9%98%B6-CD853F) | 结合多种工具实现视频内容创作                                                     |
| [`门店巡检智能体`](https://github.com/bytedance/agentkit-samples/tree/main/python/02-use-cases/store_inspection_assistant)              | ![label](https://img.shields.io/badge/%E8%BF%9B%E9%98%B6-CD853F) | 基于多 Agents 协作的智能门店巡检系统                                              |
| [`数据分析智能体`](https://github.com/bytedance/agentkit-samples/tree/main/python/02-use-cases/data_analysis_with_datalake)            | ![label](https://img.shields.io/badge/%E4%B8%93%E5%AE%B6-CD5C5C) | 基于 LanceDB 构建的数据分析智能体                                              |
| [`EFS 代码工作区智能体`](https://github.com/bytedance/agentkit-samples/tree/main/python/01-tutorials/04-agentkit-tools/efs_code_workspace_agent)        | ![label](https://img.shields.io/badge/%E4%B8%93%E5%AE%B6-CD5C5C) | 基于 VeADK 和 AgentKit Sandbox EFS 构建跨沙箱实例共享的代码工作区示例 |
| [`沙箱文件操作`](python/01-tutorials/04-agentkit-tools/sandbox_file_operations/README.md) | ![label](https://img.shields.io/badge/%E5%85%A5%E9%97%A8-E6E6FA) | 创建沙箱实例，通过文件数据面 API 完成建目录、上传、查询、读取、下载和清理 |
| [`沙箱 RunCode 数据面直连`](python/01-tutorials/04-agentkit-tools/sandbox_runcode/README.md) | ![label](https://img.shields.io/badge/%E5%85%A5%E9%97%A8-E6E6FA) | 使用 GetSession 返回的 Endpoint 直接执行 Python 代码，支持内联代码、代码文件和 Jupyter 内核上下文复用 |
| [`沙箱 InvokeTool 数据面替换`](python/01-tutorials/04-agentkit-tools/sandbox_invoke_tool/README.md) | ![label](https://img.shields.io/badge/%E5%85%A5%E9%97%A8-E6E6FA) | 提供可复用的 InvokeTool 方法，通过 GetSession Endpoint 直接执行 RunCode、Shell 会话创建/执行/查询和 Bash |
| [`电商营销视频生成`](https://github.com/bytedance/agentkit-samples/tree/main/python/02-use-cases/ad_video_gen_a2a)                            | ![label](https://img.shields.io/badge/%E4%B8%93%E5%AE%B6-CD5C5C) | 基于A2A构建的多智能体电商营销视频生成示例，展示如何利用A2A以及图片、视频生成工具进行智能视频内容创作              |
| [`运行skills的智能体`](https://github.com/bytedance/agentkit-samples/tree/main/python/01-tutorials/04-agentkit-tools/skills_sandbox)                            | ![label](https://img.shields.io/badge/%E4%B8%93%E5%AE%B6-CD5C5C) | 基于 AgentKit & VeADK & sandbox 构建可以运行 skills 的智能体 |
| [`混合云企业智能客服`](https://github.com/bytedance/agentkit-samples/tree/main/python/02-use-cases/hybrid_cloud_customer_service) | ![label](https://img.shields.io/badge/%E4%B8%93%E5%AE%B6-CD5C5C) | 展示混合云部署、知识、记忆、工具、安全、可观测与多 Agent 协同的完整故事线 |
| [`AgentKit SkillHub 企业技能中心`](playground/skillhub/README.zh_CN.md) | ![label](https://img.shields.io/badge/%E8%BF%9B%E9%98%B6-CD853F) | 用 Web 和 CLI 管理、发布和安装团队技能。支持免凭据本地体验与接入 AgentKit 私有技能库（Node.js 22+） |

每个用例都包含完整的实现，并详细说明如何结合 AgentKit 组件构建应用。

## ➤ Agentic Frameworks 适配

AgentKit Runtime 原生支持主流智能体框架，已兼容 LangChain、LangGraph、Strands、Google ADK，以及基于 Bedrock AgentCore Runtime 构建的项目。无需重写现有业务逻辑，只需通过 agentkit migrate 生成 AgentKit Runtime 入口，即可完成运行与部署。

对于尚未适配、项目结构不固定的 Python 应用，以及低代码平台生成的 Workflow 项目，也可结合 AgentKit Migration命令与 AgentKit Codex Sandbox的能力，完成自动化迁移，并将您的项目转换为可部署的veadk项目。
查看示例：[`python/03-integrations/migration`](python/03-integrations/migration)。

## ➤ 贡献

欢迎您提交您的 Agent 到本仓库！详细的贡献指南请参考 [CONTRIBUTING.md](CONTRIBUTING.md)。

## ➤ 问题反馈

- **文档**: 查看 [AgentKit 官方文档](https://www.volcengine.com/docs/86681/1844823?lang=zh)
- **问题**: 在 GitHub Issues 中报告问题

## ➤ 相关资源

- [AgentKit 官方网站](https://www.volcengine.com/docs/86681/1844823?lang=zh)
- [AgentKit SDK/CLI文档](https://volcengine.github.io/agentkit-sdk-python/)
- [VeADK 官方文档](https://volcengine.github.io/veadk-python/)

## ➤ 许可证

本项目采用 [Apache 2.0 许可证](LICENSE) 开源。

---

*Happy AgentKit!*
