# AgentKit SkillHub 样板间

[English](README.md) | 简体中文

开源 AgentKit SkillHub 样板间：**Web 前端 + 轻量 BFF + 配套 CLI / 内置 Agent Skill**。界面采用黑白极简风格：白色画布、细线分隔、深色主按钮，所有前端组件均在仓内实现，不依赖内部 npm 源或内部组件库。

![AgentKit SkillHub 界面截图](docs/screenshot.png)

## 功能

- **技能广场**：对接公开的 FindSkill 接口（默认 `https://skills.volces.com`），支持分页搜索、查看 `SKILL.md`、下载并一键导入私有库；接口不可达时自动回退内置演示数据。
- **私有技能**：网格 / 列表切换，搜索、状态筛选、排序；支持编写说明、上传 ZIP、TOS 地址三种方式创建技能，编辑后生成新版本。删除私有技能会一并删除全部版本和空间绑定。
- **技能详情**：版本切换、说明 / 源码视图；私有技能展示质量检查与安全扫描报告；技能广场技能仅展示说明与接入方式。
- **技能空间**：可新建和删除空间，按「选择 → 核对变更 → 查看回执」发布技能。移除技能或删除空间后，原技能仍保留在技能库中。
- **我的收藏**：按广场 / 私有来源筛选。Mock 模式下收藏保存在当前标签页的 `sessionStorage`，云端模式使用 `localStorage`。
- **安全校验与原子安装**：CLI 内置 ZIP 解析、路径穿越 / 符号链接 / UTF-8 / frontmatter 校验，安装时原子落盘。

## 架构

![架构图](docs/architecture.svg)

```text
Browser (React + Vite) ──┐
                         ├──▶ BFF (Node.js http) ──┬──▶ Mock Store (default, in-memory)
CLI + Agent Skill ───────┘                        ├──▶ FindSkill (public API, optional)
                                                   └──▶ AgentKit OpenAPI (explicit opt-in)
```

- BFF 默认以 **Mock 模式**运行，只监听 `127.0.0.1`，无需云凭证。
- Mock 私有技能和空间按浏览器会话隔离。同一浏览器的普通标签页共享数据，可用无痕窗口体验另一份数据。API 客户端需保留并回传 `skillhub_mock` Cookie，CLI 的私有库只显示内置样例。
- 每个进程最多保留 128 个会话，超出时淘汰最久未使用的会话。闲置 30 分钟或重启进程后，数据重置。多实例部署需开启会话保持。
- 真实云端读写必须通过 `SKILLHUB_MODE`、凭证和显式的监听地址开启。生产部署前请在 `server/auth.mjs` 接入企业 SSO / OIDC / 网关鉴权。

## 快速体验

[veFaaS 在线演示（Mock 模式）](https://sropm4nvmds1gv937lv08.apigateway-cn-beijing.volceapi.com/)。访客共享演示数据，请仅使用示例内容。

本地运行需要 Node.js ≥ 22 和 npm。所有依赖来自公共 npm 源。

```bash
npm install
npm run build
npm start
```

打开 <http://127.0.0.1:4173/>。默认即 Mock 演示模式：技能广场优先读取公开 FindSkill 接口（不可达时使用内置演示数据），私有技能与技能空间使用内置内存数据，所有写入仅保存在进程内存中。

开发模式（Vite 5173，`/api` 代理到 BFF 4173）：

```bash
npm start
npm run dev
```

## 运行模式

| `SKILLHUB_MODE` | 默认 | 说明 |
| --- | --- | --- |
| `mock` | ✅ | 纯 Mock 演示：不需要云凭证；广场请求公开 FindSkill 接口，失败时回退内置数据；私有数据与空间为内存状态 |
| `readonly` | | 只读云端数据；非白名单写接口返回 `403 READONLY_MODE_BLOCKED` |
| `preview` | | 显式开启云端读写（预览部署常用） |
| `admin` | | 与 `preview` 相同的云端读写能力，角色标识为 `admin` |

> **安全提示**：示例代码没有真实身份认证。`x-skillhub-user` 只是未经验证的展示名，不能用于授权；实际角色只由服务端 `SKILLHUB_MODE` 决定。请勿在未加鉴权网关的情况下把 `preview` / `admin` 暴露到公网或不可信网络。

## 云端凭证

支持的凭证模式只有公开 AK/SK 与 STS AssumeRole，不依赖任何内部命令行工具：

| `SKILLHUB_CREDENTIAL_MODE` | 触发条件 | 说明 |
| --- | --- | --- |
| `static` | 默认（非 Mock 模式） | 使用 `SKILLHUB_ACCESS_KEY`、`SKILLHUB_SECRET_KEY`，可选 `SKILLHUB_SESSION_TOKEN` |
| `assume-role` | `SKILLHUB_ROLE_TRN` 已设置或显式指定 | 使用 AK/SK 调用 STS `AssumeRole` 获取临时凭证，自动续期 |

示例（请替换为真实值，不要把密钥提交到仓库）：

```bash
SKILLHUB_MODE=readonly \
SKILLHUB_ACCESS_KEY=<ak> \
SKILLHUB_SECRET_KEY=<sk> \
SKILLHUB_REGION=cn-beijing \
npm start
```

完整变量见 [.env.example](.env.example)：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `SKILLHUB_MODE` | `mock` | `mock` / `readonly` / `preview` / `admin` |
| `HOST` | `127.0.0.1` | 监听地址；容器或云函数部署时按平台要求显式设置 |
| `PORT` | `4173` | 监听端口 |
| `SKILLHUB_REGION` | `cn-beijing` | 云区域 |
| `SKILLHUB_SERVICE` | `agentkit` | 云服务名 |
| `SKILLHUB_ENDPOINT` | `https://agentkit.cn-beijing.volcengineapi.com` | OpenAPI Endpoint |
| `SKILLHUB_API_VERSION` | `2025-10-30` | OpenAPI 版本 |
| `SKILLHUB_FINDSKILL_BASE_URL` | `https://skills.volces.com` | 公共 FindSkill 接口地址 |
| `SKILLHUB_DIST` | `dist` | 前端静态产物目录 |
| `SKILLHUB_ROLE_TRN` | — | AssumeRole 的 Role TRN |
| `SKILLHUB_ROLE_SESSION_NAME` | `agentkit-skillhub-sample` | AssumeRole 会话名 |

云凭证只保存在 BFF 进程内存中，不写入仓库、前端或日志；`/api/meta` 返回的账号/角色信息会做脱敏。

## 部署说明

1. 构建：`npm ci && npm run build`。
2. 运行：`npm start`。
3. 默认 Mock 模式仅监听 `127.0.0.1`，适合本地体验。需要对外提供服务时，推荐：
   - 使用 Nginx / Envoy 等反向代理终止 TLS，并在网关层接入企业 SSO / OIDC 鉴权；
   - 如需真实云端读写，显式设置 `SKILLHUB_MODE` 与凭证，并按平台要求设置 `HOST`（例如容器内 `HOST=0.0.0.0`）；
   - 仅用于公开展示时保持 `SKILLHUB_MODE=mock`，避免误触真实云端写入；
   - 静态产物可由 `SKILLHUB_DIST` 指向构建目录，BFF 会直接托管 `dist/`。
4. 本项目不包含真实认证实现。对外部署前务必补充 `server/auth.mjs` 或前置鉴权层。

## CLI

```bash
node bin/skillhub.mjs --help
# 或 npm link 后使用
skillhub --help
```

| 命令 | 作用 |
| --- | --- |
| `skillhub search [query] [--source all\|square\|private] [--space <id>] [--limit N] [--json]` | 检索广场 / 私有库 / 指定空间 |
| `skillhub show <skillId> [--version <v>] [--source square\|private] [--json]` | 查看版本、质检/安全状态与 `SKILL.md` |
| `skillhub install <skillId> [--version <v>] [--source square\|private] [--host claude-code] [--dir <path>] [--as <name>] [--force] [--json]` | 下载、校验并原子安装；`--source square` 走 FindSkill 代理 |
| `skillhub validate <zip\|dir> [--json]` | 本地严格校验技能包 |
| `skillhub hosts` | 打印各宿主安装目录 |
| `skillhub config set-url <url>` | 写入 `~/.config/skillhub/config.json` |

默认读取 `SKILLHUB_URL` 或 `~/.config/skillhub/config.json`，缺省为 `http://127.0.0.1:4173`。支持宿主：Claude Code、Trae、Codex、Cursor、OpenCode。

### 安装校验

- 内置 ZIP 解析（`lib/zip.mjs`，仅 `node:zlib`）：校验 EOCD / 中央目录 / 本地头、CRC32，仅支持 store/deflate，拒绝加密与 ZIP64，限制 2000 条目 / 单条 20MB / 总计 50MB。
- 路径安全：拒绝绝对路径、`..` / `.` 段、反斜杠、NUL、重复条目与 Unix 符号链接。
- 内容校验（`lib/skill.mjs`）：`SKILL.md` 必须存在（根目录或单一顶层目录），UTF-8 fatal 解码，frontmatter 必须包含合法 `name` 与非空 `description`，正文不少于 20 字符，文本文件禁止 NUL 与非法 UTF-8。
- 原子落盘：先在目标父目录创建临时目录，完整写入后 `rename`；覆盖已有目录时保留旧目录直至新目录就位，失败时清理临时目录。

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

写请求在 `readonly` 模式下会被服务端阻断；`preview` / `admin` 模式开放读写，请自行接入鉴权。

## 测试

```bash
npm test
npm run typecheck
npm run lint
npm run format
npm run build
```

测试覆盖 ZIP 解析与路径安全、UTF-8 / frontmatter 校验、原子安装、CLI 各子命令、配置默认值与模式校验、Mock 数据集读写闭环、安全报告清洗与版本确认逻辑。

## 项目结构

```text
server/            BFF（Node 内置 http）、OpenAPI 客户端、凭证、鉴权与配置
src/               React + TypeScript + Vite 前端（含本地 Select 组件）
lib/               CLI 复用库：zip.mjs / skill.mjs
bin/skillhub.mjs   配套 CLI
skills/skillhub/   内置 Agent Skill
tests/             node:test 测试
docs/              架构图与截图
.github/workflows/ CI
```

## 开源治理

- 许可证：[MIT](LICENSE)
- 贡献指南：[CONTRIBUTING.md](CONTRIBUTING.md)
- 行为准则：[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)
- 安全政策：[SECURITY.md](SECURITY.md)
- 贡献者许可协议：[CLA.md](CLA.md)（通过 ByteDance CLA Assistant 检查签署）
- 外部 CI：GitHub Actions 执行依赖安装、单测、类型检查、Lint、格式检查与构建。
