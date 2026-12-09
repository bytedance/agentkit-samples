# 03 Direct MPA 模式：独享网关 + Main Runtime + Cloud Worker

本例演示如何在已有 AgentKit **独享 Runtime 网关（Exclusive Gateway）** 上一键或分步部署一套完整隔离的 MPA（Managed Personal Agent）：

- **Main Runtime**：通过 `CreateRuntimeTemplate` 部署 `mpa_agent`，并按平台限制自动完成二阶段 `UpdateRuntime(ReleaseEnable=True)` 全量环境变量发布与标签配置。
- **Cloud Worker Sandbox**：通过 `CreateEnvironment(Type=Cloud)` + `UpdateTool(Port=8000)` + `CreateAPIKey` 为 Main 提供远程执行沙箱。
- **Agent 与 SkillSpace**：`CreateAgent` / `UpdateAgent` 完整复用 `config.yaml` 中 `agent:` 配置作为 `Payload`（透传 `version`、`systemPrompt`、`soul`、`model`、`tools`、`mcpServers`、`skills`、`knowledge`、`webSearch`），并支持 `CreateSkillSpace` 管理技能空间及通过 `update-agent` 增量同步；**模型 Key 优先复用 `config.yaml` 显式配置**，留空时自动签发 Ark Key。
- **OpenViking 记忆/知识库（默认开启，可关闭）**：在 `cn-beijing` 自动调用 `vikingdb:CreateOpenVikingCollection` 建库并轮询至 `READY`，获取数据面 API Key 后注入 Main Runtime（`OPENVIKING_ENABLED=true`）；支持通过 `mpa.openviking.enabled: false` 或 `--disable-openviking` 关闭，且 `cleanup` 时按保留资源策略不自动删除。
- **独立数据库**：通过 AIDAP Serverless PG 创建专属工作区与 `aidb` 数据库并完成 TLS 探活。
- **默认不绑定飞书**：`create-mpa` 默认跳过飞书扫码绑定，可通过 `--bind-feishu` 或单独执行 `bind-feishu` 按需开启。

```mermaid
flowchart LR
    U["用户 / CLI / 飞书(可选)"] <-->|"Main Endpoint / Key"| M["MPA Main Runtime<br/>(CreateRuntimeTemplate)"]
    M <-->|"PG TLS (aidb)"| PG["AIDAP Serverless PG"]
    M <-->|"OpenViking API (可选)"| OV["OpenViking 知识库<br/>(vikingdb)"]
    M <-->|"APIG BaseUrl + Worker Key"| W["Cloud Worker Sandbox<br/>(CreateEnvironment + Tool 8000)"]
    G["独享 RuntimeGateway (已就绪)"] -.->|"VPC / 子网"| M
```

## 准备工作

复用 `agent_infra/` 共享虚拟环境与 `config.yaml`（**无需额外安装云 SDK 或 psycopg2**）：

```bash
cd python/01-tutorials/08-agentkit-infra/agent_infra
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r requirements.txt --default-index https://mirrors.aliyun.com/pypi/simple/

test -f config.yaml || install -m 600 config.yaml.example config.yaml
```

在 `config.yaml` 中：
1. 填写 `volcengine.access_key` / `secret_key`（或通过 `HARNESS_INFRA_ACCESS_KEY` / `HARNESS_INFRA_SECRET_KEY` 传入）。
2. （可选）在 `agent.model[0].apiKey` 或 `runtime_template.envs.MODEL_API_KEY`（支持 `${ENV_VAR}`）填写显式模型 Key；留空则自动通过 Ark API 创建并探测。
3. （可选）如果账号下有多个可用独享网关，填写 `mpa.exclusive_gateway_id`（只有 1 个可用网关时会自动发现）。
4. （可选）如需复用账号下已有的 Active Agent 或 SkillSpace，可在 `mpa.agent_id` / `mpa.skill_space_id` 填写，或运行命令时直接传入 `--agent-id` / `--skill-space-id`。
5. 默认角色 `IDRoleForArkClawShareAgent` 使用 [18 项最小权限策略](runtime-policy.exclusive.json)。使用已有独立执行角色时，在 `mpa.runtime_role_name` 填写角色名称。[授权与验收步骤](least-privilege.md)

进入本目录执行后续命令：

```bash
cd python/01-tutorials/08-agentkit-infra/agent_infra/03_direct_mpa_mode
```

## 方式 A：一键创建与验收（推荐）

所有命令支持 `--dry-run` 预览、支持**中断后原命令安全续跑**（状态保存在 `../.local/direct-mpa/`）：

```bash
# 预览全流程计划
python run.py create-mpa --dry-run

# 一键创建全套资源并验收 Worker（默认开启 OpenViking、不绑定飞书）
python run.py create-mpa

# 如需复用已有 Active Agent / SkillSpace（跳过 CreateAgent / CreateSkillSpace）：
python run.py create-mpa --agent-id <YOUR_AGENT_ID> --skill-space-id <YOUR_SKILL_SPACE_ID>

# 如需关闭 OpenViking 自动建库：
python run.py create-mpa --disable-openviking

# 如需在同一次部署中直接扫码绑定飞书：
python run.py create-mpa --bind-feishu
```

## 方式 B：按子步骤逐步执行

| 步骤 | 命令 | 说明 |
|---|---|---|
| 预检 | `python run.py preflight` | 只读检查账号身份、独享网关、公私网及 VPC/子网，探测 Endpoint 读取权限 |
| 1 | `python run.py create-route` | 选定独享网关并复用/创建 Account Endpoint（`CreateRoute`） |
| 2 | `python run.py create-database` | 创建 AIDAP Serverless PG (`aidb`) 并执行 TLS 探活 |
| 3 | `python run.py create-environment` | 锁定 Worker 镜像、创建 Cloud Environment、配置 Tool 8000 并签发 Worker API Key |
| 4 | `python run.py create-agent` | 准备模型 Key，按 `config.yaml` 创建 Agent 与 SkillSpace。模型未显式配置 `apiKey` 或 `apiKeyName` 时，将本轮自动签发的 Ark Key 写入自建 Agent Payload 的首个模型。可用 `--agent-id` 与 `--skill-space-id` 只读复用已有资源 |
| 4b | `python run.py update-agent` | （可选）对比并更新本轮自建 Agent 的完整 Payload，沿用本轮自动签发的 Ark Key，显式配置优先 |
| 5 | `python run.py create-openviking` | （默认开启）调用 `vikingdb:CreateOpenVikingCollection` 建库并获取数据面 API Key（可用 `--disable-openviking` 跳过；若跳过步骤 4 可直接传 `--agent-id`） |
| 6 | `python run.py create-runtime-template` | 准备共享角色或校验指定角色，调用 `CreateRuntimeTemplate` 并完成二阶段 `UpdateRuntime` 发布与 `/health` 检查（若跳过步骤 4 可直接传 `--agent-id` / `--skill-space-id`） |
| 7 | `python run.py bind-feishu` | （可选）确认网关 IM 通道 `RUNNING` 后生成二维码。部署身份未读到原生绑定记录时，同一 App 的 Main 路由诊断通过即可完成回验 |

也可以完全跳过步骤 4（`create-agent`），直接把已有 `--agent-id` / `--skill-space-id` 注入步骤 5 和步骤 6（或配置到 `config.yaml` 的 `mpa.agent_id` / `mpa.skill_space_id`）：

```bash
python run.py create-openviking --agent-id <YOUR_AGENT_ID>
python run.py create-runtime-template --agent-id <YOUR_AGENT_ID> --skill-space-id <YOUR_SKILL_SPACE_ID>
```

## 验收、对话与查看状态

```bash
# 验证 Main -> Worker 命令执行（317 * 29 与 uname -s）
python run.py verify-worker

# 查看当前部署资源状态
python run.py status

# 在 Main 上自动建立/复用会话并流式对话
python run.py run-sse --prompt "请帮我在沙箱执行 uname -s 并返回结果"
```

## 关于 `CreateRuntimeTemplate` 两阶段环境变量发布

`CreateRuntimeTemplate` 会拒绝 `MA_*`、`ANTHROPIC_*`、`AGENTKIT_*`、`VOLCENGINE_*`、`X_TOP_*` 前缀以及 `PORT`、`PROJECT_NAME` 等保留环境变量，因此步骤 5 内部采用两阶段安全收敛：

1. **阶段一（`CreateRuntimeTemplate`）**：使用 `ImageUrl`、`Resources`（`CpuMilli`/`MemoryMiB`/`MinReplicas`/`MaxReplicas`）、字典格式 `Envs`（自动过滤保留字段并补充 `DATABASE_POSTGRESQL_HOST`、`MPA_HARNESS_ID`、`MPA_AKX_DEFAULT_AGENT_ID`），对齐独享网关所属项目与全部子网创建 Main Runtime。
2. **阶段二（`UpdateRuntime` + `ReleaseEnable=True`）**：读取平台分配的公网地址与 `KeyAuth.ApiKey`，补齐 `AGENTKIT_RUNTIME_ID`、`ANTHROPIC_*`、`CODEX_WORKER_MCP_PUBLIC_URL`、`A2A_PUBLIC_URL` 并开启 `MPA_META_STARTUP_ENABLED=true`，打上 Studio 发现标签并验证 `/health` 就绪。

创建 Main Runtime 时通过 `EnableSharedInternetAccess: true` 开启平台共享公网出口，用于连接 AIDAP PostgreSQL 的公网地址。

续跑或按名称恢复本轮 Main Runtime 时，使用云端已有镜像，通过 Runtime ID、IAM 角色、部署身份标记和专享网关核对资源归属。

## 清理资源

```bash
python run.py cleanup --dry-run
python run.py cleanup
```

`cleanup` 按逆依赖顺序安全回收本轮新建的：可选飞书绑定、Main Runtime、Worker API Key、Worker Sessions/Environment、本轮自建的 Agent（`ArchiveAgent`）、自建 SkillSpace 和 AIDAP PG Workspace；**显式保留**独享网关、Account Endpoint、共享 IAM 角色 `IDRoleForArkClawShareAgent`、OpenViking 知识库以及通过 `--agent-id` / `--skill-space-id` 或 `config.yaml` 复用的外部资源（不归档、不删除）。
