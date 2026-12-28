---
name: skillhub
description: 从企业 AgentKit SkillHub 端点检索、查看并安装 Agent Skill 到 Claude Code、Trae、Codex、Cursor 或 OpenCode。当用户提到“技能广场”“AgentKit SkillHub”“安装企业技能”“搜索技能空间里的技能”或给出 skillhub / skills 空间时使用。
version: v1
license: MIT
---

# AgentKit SkillHub 技能消费指南

通过同仓 CLI `skillhub` 连接自建 AgentKit SkillHub BFF，检索企业技能、打开真实 `SKILL.md`，并在严格校验后原子安装到当前 Agent 宿主的技能目录。

## 前置检查

1. 确认端点可用：

```bash
curl -fsS "$SKILLHUB_URL/api/health"
```

未设置 `SKILLHUB_URL` 时 CLI 默认读取 `~/.config/skillhub/config.json`，缺省为 `http://127.0.0.1:4173`。切换端点：

```bash
skillhub config set-url https://skillhub.example.com
```

2. 确认要安装到的宿主：

```bash
skillhub hosts
```

| host | 安装目录 |
| --- | --- |
| `claude-code` | `~/.claude/skills` |
| `trae` | `<cwd>/.trae/skills` |
| `codex` | `~/.codex/skills` |
| `cursor` | `<cwd>/.cursor/skills` |
| `opencode` | `~/.config/opencode/skills` |

## 标准工作流

### 1. 检索

```bash
# 同时搜索技能广场与私有技能
skillhub search "浏览器" --json

# 只搜广场 / 私有库
skillhub search "pptx" --source square

# 在指定技能空间内检索
skillhub search "" --space <spaceId>
```

### 2. 查看详情

```bash
skillhub show <skillId>
skillhub show <skillId> --source square
```

输出包含版本、来源、质量检查与安全扫描状态，以及真实 `SKILL.md` 正文。技能广场 `--source square` 来自公开 FindSkill，仅提供技能包与 `SKILL.md`，不提供质量检查与安全扫描报告。

### 3. 安装

```bash
# 私有技能（AgentKit）
skillhub install <skillId> --version <v> --host claude-code

# 技能广场（FindSkill 公共技能）
skillhub install <skillId> --source square --host claude-code
```

- 私有技能先从 BFF 获取版本绑定的签名下载地址；FindSkill 技能经 BFF `/api/square/:id/package` 代理下载 ZIP。
- 安装前严格校验：UTF-8、`SKILL.md` frontmatter 的 `name` 与 `description`、禁止绝对路径与 `..` 路径穿越、禁止符号链接、大小与条目数限制、CRC 校验。
- 通过校验后在目标目录旁创建临时目录，完整写入后原子 rename 落盘；目标已存在时需显式 `--force`，覆盖会保留旧目录直到新目录就位。
- 只读模式（`SKILLHUB_MODE=readonly`）的 BFF 会以 `READONLY_MODE_BLOCKED` 拒绝下载；可写模式可正常下载。

### 4. 校验本地技能包

```bash
skillhub validate ./my-skill.zip
skillhub validate ./my-skill-dir
```

## 约束

- 仅从用户信任的 AgentKit SkillHub 端点安装技能；不要把不可信链接直接当作技能来源。
- 不要把端点凭据、签名 URL 写进文件、记忆或回复。
- 安装完成后告诉用户落盘位置，并提示重新加载当前 Agent 会话以发现新技能。
