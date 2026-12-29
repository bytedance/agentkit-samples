# AgentKit SkillHub

[English](README.md) | 简体中文

以 AgentKit SkillHub 样板间的代码为模板，快速对接 AgentKit 技能中心的原子能力，搭建团队自己的 SkillHub。项目包含前端、后端和 CLI。

## 快速体验

[打开在线演示站点（Mock模式）](https://sropm4nvmds1gv937lv08.apigateway-cn-beijing.volceapi.com/)

![技能广场中的搜索栏和技能卡片](docs/screenshot.png)

### 本地运行

安装 Node.js 22 或更高版本和 npm，在本 README 所在目录运行以下命令。

```bash
npm ci
npm run build
npm start
```

打开 <http://127.0.0.1:4173/> 即可体验 Mock 模式。开发前端时，保持服务运行，在另一个终端执行 `npm run dev`，然后打开 <http://127.0.0.1:5173/>。

## 功能

- **技能广场**支持按关键词搜索、预览 `SKILL.md`、下载技能包或导入私有库。
- **私有技能**支持直接编写技能说明、上传 ZIP 文件或从 TOS 地址导入。编辑后会生成新版本，可按版本查看源码、质量检查和安全扫描报告。
- **技能空间**可以按项目组织技能，为不同空间选择不同版本。移除技能或删除空间后，私有库仍保留原技能。删除私有技能会删除它的全部版本，并从所有空间移除该技能。
- **我的收藏**汇集常用技能，可按技能广场或私有库筛选。
- **命令行工具**可以搜索、校验和安装技能，支持 Claude Code、Trae、Codex、Cursor 和 OpenCode。

## 架构

```mermaid
flowchart LR
    Web["Web 界面"] --> API["Node.js 服务（BFF）"]
    CLI["CLI / Agent Skill"] --> API
    API -->|技能广场| FindSkill["FindSkill"]
    API -->|Mock 模式| Mock["会话数据（内存）"]
    API -->|云端模式| Cloud["AgentKit OpenAPI"]
```

## 运行模式

| `SKILLHUB_MODE` | 私有技能和技能空间 |
| --- | --- |
| `mock`（默认） | 在内存中读写示例数据，无需云凭证 |
| `readonly` | 只读访问云端数据，写请求返回 `403 READONLY_MODE_BLOCKED` |
| `preview` | 读写真实云端数据，包括发布和删除 |
| `admin` | 与 `preview` 的读写权限相同，角色标识为 `admin` |

> **云端访问安全**
>
> 服务端通过 `SKILLHUB_MODE` 统一设置访问权限。示例中的 `x-skillhub-user` 仅用于显示用户名，未经身份验证。对外提供云端访问前，请在网关或 [server/auth.mjs](server/auth.mjs) 中接入身份认证和授权。

### Mock 会话

同一浏览器的普通标签页共享私有技能和空间。要体验另一个会话，请打开无痕窗口。Mock 模式下的收藏仅保存在当前标签页，云端模式下的收藏保存在当前浏览器。

API 客户端需要保存并回传 `skillhub_mock` Cookie。CLI 使用独立会话，只能看到内置的私有技能示例。

## 云端凭证

在服务端配置访问密钥或通过 STS 获取临时凭证。

| `SKILLHUB_CREDENTIAL_MODE` | 触发条件 | 说明 |
| --- | --- | --- |
| `static` | 默认（非 Mock 模式） | 使用 `SKILLHUB_ACCESS_KEY`、`SKILLHUB_SECRET_KEY`，可选 `SKILLHUB_SESSION_TOKEN` |
| `assume-role` | `SKILLHUB_ROLE_TRN` 已设置或显式指定 | 使用 AK/SK 调用 STS `AssumeRole` 获取临时凭证，自动续期 |

先在服务端设置 `SKILLHUB_ACCESS_KEY` 和 `SKILLHUB_SECRET_KEY`，再以只读模式启动。请勿将密钥提交到仓库。

```bash
SKILLHUB_MODE=readonly npm start
```

更多配置见 [.env.example](.env.example)。

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `SKILLHUB_MODE` | `mock` | `mock` / `readonly` / `preview` / `admin` |
| `HOST` | `127.0.0.1` | 监听地址 |
| `PORT` | `4173` | 监听端口 |
| `SKILLHUB_REGION` | `cn-beijing` | 云区域 |
| `SKILLHUB_SERVICE` | `agentkit` | 云服务名 |
| `SKILLHUB_ENDPOINT` | `https://agentkit.cn-beijing.volcengineapi.com` | OpenAPI Endpoint |
| `SKILLHUB_API_VERSION` | `2025-10-30` | OpenAPI 版本 |
| `SKILLHUB_FINDSKILL_BASE_URL` | `https://skills.volces.com` | 公共 FindSkill 接口地址 |
| `SKILLHUB_DIST` | `dist` | 前端静态产物目录 |
| `SKILLHUB_ROLE_TRN` | — | AssumeRole 的 Role TRN |
| `SKILLHUB_ROLE_SESSION_NAME` | `agentkit-skillhub-sample` | AssumeRole 会话名 |

服务端在内存中保存云凭证。`/api/meta` 返回的账号和角色信息已脱敏。

## 部署说明

运行 `npm ci` 和 `npm run build` 构建前端，再用 `npm start` 启动服务。默认监听 `127.0.0.1:4173` 并托管 `dist/`。部署到容器或云函数时，按平台要求设置 `HOST` 和 `PORT`。

- 公开演示请使用 `SKILLHUB_MODE=mock`。每个进程最多保留 128 个会话，达到上限时会清理最久未使用的会话。多实例部署需开启会话保持。
- 云端部署请启用 HTTPS，并在网关或服务端校验用户身份和访问权限。

## CLI

启动本地服务后，在另一个终端搜索私有技能。也可以通过[配套的 Agent Skill](skills/skillhub/SKILL.md) 让智能体调用 CLI。

```bash
node bin/skillhub.mjs search --source private --limit 5
```

如需直接使用下表中的 `skillhub` 命令，请先运行 `npm link`。

| 命令 | 作用 |
| --- | --- |
| `skillhub search [query] [--source all\|square\|private] [--space <id>] [--limit N] [--json]` | 检索广场 / 私有库 / 指定空间 |
| `skillhub show <skillId> [--version <v>] [--source square\|private] [--json]` | 查看版本、质检/安全状态与 `SKILL.md` |
| `skillhub install <skillId> [--version <v>] [--source square\|private] [--host claude-code] [--dir <path>] [--as <name>] [--force] [--json]` | 下载、校验并安装技能 |
| `skillhub validate <zip\|dir> [--json]` | 本地严格校验技能包 |
| `skillhub hosts` | 打印各宿主安装目录 |
| `skillhub config set-url <url>` | 写入 `~/.config/skillhub/config.json` |

默认读取 `SKILLHUB_URL` 或 `~/.config/skillhub/config.json`，缺省为 `http://127.0.0.1:4173`。

### 安装校验

- ZIP 包支持 store 和 deflate，最多 2,000 个条目，单个文件上限为 20 MB，解压后总大小上限为 50 MB。CLI 会校验 CRC32，拒绝加密包、ZIP64、危险路径、重复条目和符号链接。
- 将 `SKILL.md` 放在包根目录或唯一的顶层目录中。使用 UTF-8 编码，在 frontmatter 中填写有效的 `name` 和非空的 `description`，正文至少 20 个字符。
- CLI 先将文件写入临时目录，全部写入成功后再替换目标目录。

## BFF API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `GET` | `/api/health` | 健康检查与当前模式 |
| `GET` | `/api/meta` | 模式、角色、凭证模式与统计 |
| `GET` | `/api/square` | 广场技能列表（分页/搜索） |
| `GET` | `/api/square/:id` | 广场技能详情 |
| `GET` | `/api/square/:id/package` | 广场技能包下载 |
| `GET` | `/api/skills` | 私有技能列表 |
| `GET` | `/api/skills/:id` | 私有技能详情（版本、质检、安全报告） |
| `GET` | `/api/spaces` | 技能空间列表 |
| `GET` | `/api/spaces/:id` | 技能空间详情 |
| `POST` | `/api/spaces` | 创建空间，必填 `name`，可选 `description`、`projectName` |
| `DELETE` | `/api/spaces/:id` | 删除空间及其发布关系 |
| `DELETE` | `/api/spaces/:spaceId/skills/:skillId?expected_version=v1` | 核对当前绑定版本后移除技能 |
| `DELETE` | `/api/skills/:id` | 删除私有技能的全部版本及空间绑定 |
| `POST` | `/api/skills` | 创建技能 / 导入技能包 |
| `POST` | `/api/skills/:id/versions` | 编辑生成新版本 |
| `POST` | `/api/publish` | 发布技能到空间 |
| `POST` | `/api/skills/:id/security/retry` | 重试安全扫描 |
| `GET` | `/api/download/:id/:version` | 获取下载地址 |

## 测试

```bash
npm test
npm run typecheck
npm run lint
npm run format
npm run build
```

测试覆盖 ZIP 解析与路径安全、UTF-8 / frontmatter 校验、原子安装、CLI 各子命令、配置默认值与模式校验、Mock 会话隔离与数据读写、安全报告清洗与版本确认逻辑。

## 项目结构

```text
server/            BFF（Node 内置 http）、OpenAPI 客户端、凭证、鉴权与配置
src/               React + TypeScript + Vite 前端
lib/               技能包与版本处理
bin/skillhub.mjs   配套 CLI
skills/skillhub/   内置 Agent Skill
tests/             node:test 测试
docs/              架构图与截图
.github/workflows/ CI
```

## 参与贡献

[贡献指南](CONTRIBUTING.md) · [行为准则](CODE_OF_CONDUCT.md) · [安全政策](SECURITY.md) · [贡献者许可协议](CLA.md) · [MIT 许可证](LICENSE)
