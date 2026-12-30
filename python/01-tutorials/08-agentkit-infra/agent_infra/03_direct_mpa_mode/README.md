# 03 Direct MPA 模式：独享网关 + Main Runtime + Cloud Worker

本例演示如何在已有 AgentKit **独享 Runtime 网关（Exclusive Gateway）** 上一键或分步部署一套完整隔离的 MPA（Managed Personal Agent）：

- **Main Runtime**：通过 `CreateRuntimeTemplate` 部署 `mpa_agent`，并按平台限制自动完成二阶段 `UpdateRuntime(ReleaseEnable=True)` 全量环境变量发布与标签配置。
- **Cloud Worker Sandbox**：通过 `CreateEnvironment(Type=Cloud)` + `UpdateTool(Port=8000)` + `CreateAPIKey` 为 Main 提供远程执行沙箱。
- **Agent 与 SkillSpace**：`CreateAgent` / `UpdateAgent` 完整复用 `config.yaml` 中 `agent:` 配置作为 `Payload`（透传 `version`、`systemPrompt`、`soul`、`model`、`tools`、`mcpServers`、`skills`、`knowledge`、`webSearch`），并支持 `CreateSkillSpace` 管理技能空间及通过 `update-agent` 增量同步；**模型 Key 优先复用 `config.yaml` 显式配置**，留空时自动签发 Ark Key。
- **OpenViking 记忆/知识库（默认开启，可关闭）**：在 `cn-beijing` 自动调用 `vikingdb:CreateOpenVikingCollection` 建库并轮询至 `READY`，获取数据面 API Key 后注入 Main Runtime（`OPENVIKING_ENABLED=true`）；支持通过 `mpa.openviking.enabled: false` 或 `--disable-openviking` 关闭，且 `cleanup` 时按保留资源策略不自动删除。
- **独立数据库**：创建专属 AgentKit Session Store，Main Runtime 使用平台注入的 PostgreSQL 配置连接。
- **默认不绑定飞书**：`create-mpa` 默认跳过飞书扫码绑定，可通过 `--bind-feishu` 或单独执行 `bind-feishu` 按需开启。

```mermaid
flowchart LR
    U["用户 / CLI / 飞书(可选)"] <-->|"Main Endpoint / Key"| M["MPA Main Runtime<br/>(CreateRuntimeTemplate)"]
    M <-->|"PostgreSQL TLS"| PG["AgentKit Session Store"]
    M <-->|"OpenViking API (可选)"| OV["OpenViking 知识库<br/>(vikingdb)"]
    M <-->|"APIG BaseUrl + Worker Key"| W["Cloud Worker Sandbox<br/>(CreateEnvironment + Tool 8000)"]
    G["独享 RuntimeGateway (已就绪)"] -.->|"VPC / 子网"| M
```

## API 参考

部署后，可在浏览器中打开 [MPA 会话与飞书绑定接口文档](api-reference/mpa-api.html) 查看调用示例，或将 [OpenAPI 规范](api-reference/swagger.json) 导入 API 调试工具。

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
5. 留空 `mpa.runtime_role_name` 时，脚本仅在默认共享角色 `IDRoleForArkClawShareAgent` 不存在时创建它，并绑定 [19 项执行权限](runtime-policy.exclusive.json) 和系统策略 `APMPlusServerDataExportRolePolicy`。已有角色和显式指定的角色均直接复用，不校验或修改策略。如需查询托管 MCP 或安装 Skill，请由角色所有者按需手动绑定[可选权限](runtime-policy.optional.json)。[授权与验收步骤](least-privilege.md)

进入本目录执行后续命令：

```bash
cd python/01-tutorials/08-agentkit-infra/agent_infra/03_direct_mpa_mode
```

## 仅开启私网入口（可选）

默认同时开启公网和私网入口。新部署可在 `config.yaml` 的 `mpa` 下设置 `private_only: true`，也可按下面的示例给两个脚本都传 `--private-only`。此选项适用于专属网关、Main Runtime 和 Worker，不改变出站网络或账号级 Endpoint。

```bash
# 新建网关并等待 IM 就绪。先确保配置中的 mpa.exclusive_gateway_id 为空
python create_gateway.py --private-only

# 将上一步返回的 GatewayInstanceId 填入 mpa.exclusive_gateway_id，或用命令行指定
python run.py preflight --private-only --exclusive-gateway-id g-xxx
python run.py create-mpa --private-only --exclusive-gateway-id g-xxx
```

- 新建网关可加 `--vpc-id vpc-xxx`。未指定时优先复用已有网络，缺少可用网络时创建 VPC 和子网。已有仅私网网关可用 `python create_gateway.py --private-only --exclusive-gateway-id g-xxx` 按需开通 IM。脚本会拒绝入口模式不匹配的网关，不会修改其网络。
- 分步部署时给 `create-route` 传 `--private-only`，后续步骤沿用已记录的入口模式。Main 与 Worker 需要通过私网双向访问。使用独立 VPC 时，请先检查路由、安全组和 DNS。
- 默认会从执行机访问 Main 的私网 `/health` 并验收 Worker。执行机无法访问该 VPC 时，可给 `create-mpa` 加 `--skip-verify` 跳过这两项检查，稍后在能访问私网的环境中用同一份部署状态运行 `python run.py verify-worker`。飞书绑定、解绑和对话命令也需要执行机能访问私网。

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
| 预检 | `python run.py preflight` | 只读检查账号身份、独享网关、入口模式及 VPC/子网，探测 Endpoint 读取权限 |
| 1 | `python run.py create-route` | 选定独享网关并复用/创建 Account Endpoint（`CreateRoute`） |
| 2 | `python run.py create-database` | 创建本轮专属 AgentKit `SERVERLESS_PG` Session Store 并等待 Ready |
| 3 | `python run.py create-environment` | 锁定 Worker 镜像，按选定的入口模式创建 Cloud Environment。新模板绑定 Main 执行角色，回读确认后配置 Tool 8000 并签发 Worker API Key |
| 4 | `python run.py bootstrap-runtime` | 准备执行角色，调用 `CreateRuntimeTemplate`，回读并保存本轮 Main `RuntimeId` |
| 5 | `python run.py create-agent` | 准备模型 Key，将本轮 `RuntimeId` 和 Worker `EnvironmentId` 随 Agent Payload 一起提交，然后准备 SkillSpace。模型未显式配置 `apiKey` 或 `apiKeyName` 时，将自动签发的 Ark Key 写入首个模型。可用 `--agent-id` 与 `--skill-space-id` 只读复用已有资源 |
| 5b | `python run.py update-agent` | （可选）对比并更新本轮自建 Agent 的完整 Payload，沿用本轮自动签发的 Ark Key，显式配置优先 |
| 6 | `python run.py create-openviking` | （默认开启）调用 `vikingdb:CreateOpenVikingCollection` 建库并获取数据面 API Key（可用 `--disable-openviking` 跳过） |
| 7 | `python run.py create-runtime-template` | 对同一个 Main Runtime 调用 `UpdateRuntime`，发布 Agent、SkillSpace 和完整环境变量，再检查 `/health` |
| 8 | `python run.py bind-feishu` | （可选）确认网关 IM 通道 `RUNNING` 后生成二维码。部署身份未读到原生绑定记录时，同一 App 的 Main 路由诊断通过即可完成回验 |

新建 Worker 直接设置 `Config.AgentKit.ApmplusEnable=false`，由 Main Runtime 下发 OTLP 直连配置。Main 的 APM 保持开启，可在 Main 服务名下查询 `codex.worker.turn`。

### 绑定多个飞书 Bot（可选）

同一个 Main Runtime 可以绑定多个飞书 Bot，每个 Bot 单独选择绑定类型。新绑定默认共享（`shared`）。选择私有（`private`）后，扫码人可在私聊中授权个人飞书身份。部署时也可以使用 `python run.py create-mpa --bind-feishu --binding-type private`。

```bash
python run.py bind-feishu                               # 首次绑定共享 Bot
python run.py bind-feishu --new --binding-type private  # 追加私有 Bot
python run.py bind-feishu --new                         # 再追加共享 Bot
python run.py status                                    # 查看本轮绑定记录
```

每次追加请扫码授权不同的飞书应用。扫码中断后重新执行命令会继续当前绑定，沿用原类型。绑定成功后，普通 `bind-feishu` 复验最近一次绑定，不改变已有 Bot 的类型。`cleanup` 会逐个尝试解绑。私有 Bot 的原生解绑需要 Main Runtime 角色具备 `agentkit:DeleteRuntimeIMChannel` 权限。

### 指定 Worker 网络（可选）

Worker 沙箱的出口安全组与 Main Runtime 分开配置。在首次执行 `create-mpa` 或 `create-environment` 前，在 `config.yaml` 中设置 `environment.network.security_group_ids`。只填安全组时，Worker 使用专享网关的 VPC 和全部子网。

```yaml
environment:
  network:
    security_group_ids: ["sg-xxx"]
```

如需指定 Worker 的 VPC 和子网，可同时填写以下字段。

```yaml
environment:
  network:
    security_group_ids: ["sg-xxx"]
    vpc_id: "vpc-xxx"
    subnet_ids:
      - "subnet-xxx"
      - "subnet-yyy"
```

- 最多指定一个可用安全组，须属于 Worker 实际使用的 VPC。省略或填写 `[]` 时，03 不发送 `SecurityGroupIds`，由平台托管。若希望 Main 和 Worker 使用同一个安全组，在两个网络配置中分别填写同一 ID，且两者须使用同一 VPC。
- 指定的安全组作用于沙箱出向流量，私网入口仍由平台管理。03 在创建和续跑时通过 `GetEnvironment.Config.AgentKit.Networking.VpcConfiguration` 检查指定的安全组；回读缺失或不一致时报错。
- 单个子网也可写成 `subnet_id: "subnet-xxx"`。与 `subnet_ids` 二选一，子网须属于所填 VPC。只填 VPC 或只填子网会在创建前报错。
- 03 填齐 VPC 和子网即生效，无需设置 `use_private_network`。Worker 默认同时开启公私网入口，两种模式均关闭共享公网出口。访问外部服务时，请确认所选子网有相应的出口路由。
- Worker 网络独立于 `runtime_template.network`。续跑按首次创建记录核验，旧记录默认按专享网关网络核验。修改 YAML 不会切换已有 Worker 的网络，切换网络或安全组需新建 Worker Environment。

### 复用 Agent 和 SkillSpace

也可以跳过步骤 5（`create-agent`），在步骤 6 和步骤 7 复用已有 Agent 和 SkillSpace，或在 `config.yaml` 中配置 `mpa.agent_id` 和 `mpa.skill_space_id`：

```bash
python run.py create-openviking --agent-id <YOUR_AGENT_ID>
python run.py create-runtime-template --agent-id <YOUR_AGENT_ID> --skill-space-id <YOUR_SKILL_SPACE_ID>
```

## 验收、对话与查看状态

`create-mpa` 的默认 Worker 验收和单独的 `verify-worker` 遇到 `main_runtime_cancelled` 或 `RequestTimeout.CreatePrivateImageSession` 时，会尝试清理本次验收会话，等待 5 秒，再用新会话执行一次固定验收命令。两种错误合计最多重试一次，不重复创建部署资源，不重放用户对话。第二次失败会直接报错。

验收期间，脚本还会检查当前会话、当前轮次的 `sandbox.retry` 记录，以识别尚未出现在终态事件里的私有镜像创建超时。若 Main 不提供该诊断接口，脚本仍按原方式轮询事件。普通等待超时、权限错误和非零命令退出码不触发重试。

```bash
# 验证 Main -> Worker 命令执行（317 * 29 与 uname -s）
python run.py verify-worker

# 查看当前部署资源状态
python run.py status

# 在 Main 上自动建立/复用会话并流式对话
python run.py run-sse --prompt "请帮我在沙箱执行 uname -s 并返回结果"
```

## 关于 `CreateRuntimeTemplate` 两阶段环境变量发布

`CreateRuntimeTemplate` 会拒绝 `MA_*`、`ANTHROPIC_*`、`AGENTKIT_*`、`VOLCENGINE_*`、`X_TOP_*` 前缀以及 `PORT`、`PROJECT_NAME` 等保留环境变量。Direct MPA 在创建 Agent 前后分两次提交 Runtime 配置。

1. `bootstrap-runtime` 在独享网关所属项目创建 Main Runtime，只提交创建所需配置。保存 `RuntimeId` 后，`create-agent` 显式传入这个 ID，AKX 无需从项目的 Workspace 推导默认 Runtime。
2. `create-runtime-template` 对同一个 Runtime 执行 `UpdateRuntime(ReleaseEnable=True)`，写入 Agent ID、SkillSpace ID、Worker 连接信息和完整环境变量，然后检查 `/health`。

Main Runtime 入口使用步骤 1 回读的专享网关 VPC 和全部子网。Main Runtime 出口默认沿用该网络。在首次执行 `create-mpa` 或 `bootstrap-runtime` 前，可在 `config.yaml` 的 `runtime_template.network` 下指定一个可用的安全组。安全组必须属于实际出口 VPC，只绑定 Main Runtime 函数，不改变网关入口或 Worker 的网络。

如果沿用专享网关的 VPC 和子网，只需填写安全组 ID。

```yaml
runtime_template:
  network:
    security_group_ids: ["sg-替换为实际ID"]
```

如果需要独立的出口 VPC，同时填写 VPC 和子网。

```yaml
runtime_template:
  network:
    vpc_id: "vpc-替换为实际ID"
    subnet_ids:
      - "subnet-替换为实际ID"
    security_group_ids: ["sg-替换为实际ID"]
```

- 03 同时填入 `vpc_id` 和子网就会使用自定义出口，即使示例中的 `use_private_network` 保持 `false`。单子网可用 `subnet_id`，与 `subnet_ids` 二选一。请确保出口能访问私网 Session Store。
- VPC 和子网只填一项会在创建前报错。两项都留空时，脚本沿用专享网关的 VPC 和全部子网。
- 省略 `security_group_ids` 或填写 `[]` 时，脚本不发送 `SecurityGroupIds`，由平台托管安全组。VPC、子网和安全组都留空时，脚本省略整个 `EgressNetworkConfiguration`。
- 创建后，脚本通过 `GetRuntime.EgressNetworkConfiguration` 核验指定的出口网络和安全组。续跑按首次创建记录核验，修改 YAML 不会切换已有 Runtime 的出口或安全组。

步骤 2 使用同一专享网关的 VPC 和第一个子网创建私网 Session Store。账号需已授权 AIDAP 服务关联角色 `ServiceRoleForAIDAP`。新建 Main Runtime 和 Worker 时均设置 `EnableSharedInternetAccess: false`。Main Runtime 创建时绑定 `SessionStoreId`，平台注入 `DATABASE_POSTGRESQL_*`。新部署需选择支持这组变量的 MPA 镜像，可通过 `--main-image` 或 `mpa.main_image` 指定。

续跑或按名称恢复本轮 Main Runtime 时，使用云端已有镜像，通过 Runtime ID、IAM 角色、部署身份标记和专享网关核对资源归属。

## 清理资源

```bash
python run.py cleanup --dry-run
python run.py cleanup
```

`cleanup` 按逆依赖顺序安全回收本轮新建的：可选飞书绑定、Main Runtime、Worker API Key、Worker Sessions/Environment、本轮自建的 Agent（`ArchiveAgent`）、自建 SkillSpace 和 Session Store（已有 AIDAP 部署按原记录回收工作区）；**显式保留**独享网关、Account Endpoint、共享 IAM 角色 `IDRoleForArkClawShareAgent`、OpenViking 知识库以及通过 `--agent-id` / `--skill-space-id` 或 `config.yaml` 复用的外部资源（不归档、不删除）。

单个清理步骤失败或超时，脚本会提示操作和错误，并继续尝试其他资源。若 Worker 会话列表读取失败，或有会话删除失败，保留 Worker Environment 和 Tool 供重试。Main Runtime 尚未确认删除时，保留 Session Store 供重试。存在未完成的资源时，保留本地部署记录，由下一次 `cleanup` 跳过已清理的资源并重试。飞书解绑失败时，会提示在飞书侧确认并继续删除 Runtime。
