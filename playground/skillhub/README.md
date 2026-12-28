# SkillHub 企业技能中心样板间

## 概述

用一个 Web 应用管理团队技能，再通过 CLI 把指定版本安装到 Agent。默认使用演示数据，无需火山引擎账号。接入 AgentKit 后，可以管理自己账号下的私有技能和技能空间。

## 核心功能

| 入口 | 可以体验的操作 |
| --- | --- |
| 技能广场 | 搜索公开技能，查看 SKILL.md，收藏或导入私有库 |
| 私有技能 | 编写或导入技能，切换版本，查看质量检查和安全扫描报告 |
| 技能空间 | 选择技能版本，核对发布变更，逐项查看发布结果 |
| CLI | 按名称检索，查看指定版本，校验并安装技能包 |

## Agent 能力

[配套 Agent Skill](skills/skillhub/SKILL.md) 指导 Agent 通过 CLI 搜索、查看和安装技能。Web 和 CLI 共用同一个 Node.js 服务，云凭据由服务端管理。

```mermaid
flowchart LR
  Web[Web 管理界面] --> API[SkillHub 服务]
  Agent --> CLI --> API
  API --> FindSkill[FindSkill 公共广场]
  API -->|演示模式| Local[内存中的私有技能和空间]
  API -->|云端模式| Cloud[AgentKit 私有技能和空间]
```

## 目录结构说明

```text
src/              React 管理界面
server/           Node.js 服务、演示数据和 AgentKit 客户端
bin/skillhub.mjs  CLI 入口
lib/              技能包校验、解压与版本处理
skills/skillhub/  配套 Agent Skill
tests/            自动化测试
```

## 本地运行

准备 Node.js 22 或更高版本和 npm，在仓库根目录执行以下命令。

```bash
cd playground/skillhub
npm ci
npm run build
npm start
```

打开 [本地技能中心](http://127.0.0.1:4173)。在「私有技能」中搜索 `release-notes-writer`，打开详情并切换到 v2，查看技能说明和检查报告。

演示模式下，私有技能和空间的变更只保存在内存里，重启后重置。技能广场会把搜索词发送到公共 FindSkill 服务，请勿输入敏感信息。服务不可达时会显示内置样例。

在同一目录打开第二个终端，试用 CLI。

```bash
node bin/skillhub.mjs search release --source private
node bin/skillhub.mjs show mock-release-notes --version v2
node bin/skillhub.mjs install mock-release-notes --version v2 --dir ./demo-skills
```

安装前请核对技能来源和文件内容。要让 Agent 调用 CLI，可在此目录运行 `npm link`，然后将 `skills/skillhub/` 复制到宿主的技能目录。

## AgentKit 部署

本示例可独立运行，接入云端时由 Node.js 服务调用 [AgentKit OpenAPI](https://api.volcengine.com/api-docs/view/overview?serviceCode=agentkit&version=2025-10-30)。先停止本地演示服务，通过服务端环境变量注入专用 IAM 身份的凭据，再以只读模式启动。

```bash
SKILLHUB_MODE=readonly npm start
```

| 环境变量 | 用途 |
| --- | --- |
| `SKILLHUB_ACCESS_KEY`、`SKILLHUB_SECRET_KEY` | 云端模式使用的访问密钥，使用临时凭据时同时设置 `SKILLHUB_SESSION_TOKEN` |
| `SKILLHUB_ROLE_TRN` | 可选，设置后使用上述身份调用 AssumeRole |
| `SKILLHUB_REGION`、`SKILLHUB_ENDPOINT` | 默认使用 `cn-beijing` 和 `https://agentkit.cn-beijing.volcengineapi.com`，切换地域时同步调整 |
| `SKILLHUB_MODE` | 默认 `mock`。云端 `readonly` 禁止写入和私有包下载，`preview` 和 `admin` 均会写入真实资源 |
| `HOST`、`PORT` | 默认监听 `127.0.0.1:4173` |

**共享部署前请先接入企业身份认证和权限控制。** [认证示例](server/auth.mjs) 按进程配置分配角色，所有访问者共用服务端云身份。`x-skillhub-user` 仅用于展示，不能用来验证身份。请勿将带云凭据的示例服务直接暴露在公网。

## 示例提示词

配置好 CLI 和配套 Skill 后，可以向 Agent 提问。

> 帮我在私有库里找到 release-notes-writer，查看 v2 的技能说明和检查报告，先不要安装。

## 效果展示

在演示模式下，搜索结果显示最新版本 v3。指定 v2 安装后，打开 `demo-skills/release-notes-writer/SKILL.md` 即可核对版本。

```text
release-notes-writer  (mock-release-notes)
版本: v2  来源: private  状态: running
描述: 根据提交记录与需求清单生成分组清晰的发布说明。
质量检查: 通过
安全扫描: succeeded
```

## 常见问题

**配置凭据后为何仍显示演示数据？** 默认模式固定为 `mock`。显式设置 `SKILLHUB_MODE=readonly` 并重启服务，再核对地域和权限。

**如何调试前端？** 保持服务运行，在另一个终端执行 `npm run dev`。Vite 默认把 API 请求转发到本机 4173 端口。

**如何验证改动？** 在样例目录依次运行 `npm test`、`npx tsc --noEmit` 和 `npm run build`。

## 代码许可

本示例遵循仓库的 [Apache License 2.0](../../LICENSE)。配套 Agent Skill 的许可见其 [SKILL.md](skills/skillhub/SKILL.md)。
