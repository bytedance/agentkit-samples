# Direct MPA 已有专享网关的最小权限策略

Main Runtime 和 Worker 共用执行角色。该角色需要 [19 项自定义执行权限](runtime-policy.exclusive.json) 和系统策略 `APMPlusServerDataExportRolePolicy`。适用于已经就绪的独享网关、显式模型 API Key、空的 AgentKit SkillSpace、默认的 Worker Session 生命周期，以及启动后的 OpenViking 使用和飞书绑定。策略基于源码和共享角色审计记录，独立角色的云端验收待执行。

## 部署身份与运行时身份

部署脚本用 `config.yaml` 或 TSP 提供的凭证调用控制面。Main Runtime 启动后用自己的 IAM 角色访问 AgentKit。模型、PG、Worker 网关和 OpenViking 数据面采用各自的凭证。

用于部署的 IAM 身份可按 [部署 AK/SK 权限说明](deploy-credentials.md) 授权。

| 步骤 | 部署身份或运行时身份 | 调用与前置条件 |
| --- | --- | --- |
| 网关预检 | 部署身份 | `sts:GetCallerIdentity`、`ListGatewayInstances`、`ListEndpoints`。校验独享 Runtime 网关及其网络配置。 |
| 准备 Endpoint | 部署身份 | `ListEndpoints` 和回读 Endpoint。账号没有 Endpoint 时，`create-route` 还会调用 AgentKit `CreateRoute`。 |
| 部署资源 | 部署身份 | 初始化 PG、Worker Environment、Tool、Worker API Key、Agent 和 SkillSpace。使用显式模型 Key 可跳过脚本签发 Ark Key。 |
| 发布 Runtime | 部署身份 | `iam:GetRole` 读专用角色，AgentKit `CreateRuntimeTemplate` 绑定该角色，随后 `GetRuntime`、`UpdateRuntime`、按需 `ReleaseRuntime` 和 `tag:TagResources`。部署账号需有使用指定角色创建 Runtime 的权限。 |
| OpenViking 建库 | 部署身份 | 创建库、轮询 `READY` 并取得默认用户的数据面 Key。 |
| APMPlus | 执行角色 | 自定义策略中的 `apmplus_server:GetAppKey` 用于读取 AppKey。另行绑定系统策略 `APMPlusServerDataExportRolePolicy`，授予监控数据上报等权限。 |
| 自身检查与调度 | Main Runtime | `agentkit:GetRuntime` 回读自身项目、网关和 KeyAuth，`agentkit:ListRuntimeInstances` 检查调度器归属。 |
| AKX Agent 配置 | Main Runtime | `agentkit:ListAgents` 验证项目内 Active Agent，`agentkit:GetAgent` 按 ID 和版本读取 Payload。 |
| Cloud Worker | Main Runtime 或使用该凭证的 Worker | `agentkit:CreateSession`、`GetSession`、`ListSessions`、`DeleteSession` 支撑会话创建、复用和清理。`PauseSession`、`ResumeSession`、`SetSessionTtl`、`CreateSessionSnapshot` 支撑默认开启的生命周期管理。`ListSkillsBySpaceId` 用于查询 SkillSpace。 |
| OpenViking 首次访问 | Main Runtime | `vikingdb:RegisterOpenVikingUser` 和 `vikingdb:AccessOpenVikingApiKey` 注册会话用户并取得其 Key。配置了 `OPENVIKING_RESOURCE_ID` 后按用户取 Key，知识库读写走该用户的数据面 Key。 |
| 飞书扫码绑定 | Main Runtime | `agentkit:GetIMChannelGatewayStatus` 确认 IM 就绪，`agentkit:GetRuntimeIMChannelConfig` 读取当前绑定和网关配置，`agentkit:BindRuntimeIMChannel` 提交原生绑定。回信使用 IM 网关自身的凭证。 |
| 飞书绑定前检查与回验 | 部署身份 | 扫码前调用 `agentkit:GetIMChannelGatewayStatus`，确认 Runtime 所用网关的 IM 通道为 `RUNNING`。扫码后调用 `agentkit:GetRuntimeIMChannelConfig` 回验绑定，Main 诊断接口使用 Runtime KeyAuth。 |

仓库入口见 [Direct MPA 部署步骤](README.md#方式-b按子步骤逐步执行)。

## 选择执行角色

默认共享角色为 `IDRoleForArkClawShareAgent`。可通过 `--runtime-role-name` 或 `mpa.runtime_role_name` 指定角色。

| 场景 | 脚本行为 |
| --- | --- |
| 未指定角色，默认共享角色不存在 | 自动创建，信任 `vefaas` 和 `apig`，绑定包含 [19 项权限](runtime-policy.exclusive.json) 的自定义策略 `VeADKMPARuntimeExclusiveAccessV1` 和系统策略 `APMPlusServerDataExportRolePolicy`。 |
| 未指定角色，默认共享角色已存在 | 直接复用，不校验策略内容，不修改权限。 |
| 显式指定角色，包括同名默认角色 | 只读复用，不修改权限。指定的角色必须已存在。 |

复用时只通过 `iam:GetRole` 检查账号和信任关系。旧角色缺少 `apmplus_server:GetAppKey` 或 APM 导出权限时，脚本不会自动补齐，需要角色所有者授权。新建默认角色所需的部署权限见 [部署 AK/SK 说明](deploy-credentials.md#按需追加)。

## 配置独立执行角色

1. 在 IAM 新建普通服务角色，例如 `DirectMpaMainRuntime`。沿用 Direct MPA 已验证的信任主体 `vefaas` 和 `apig`。

   ```json
   {
     "Statement": [
       {
         "Effect": "Allow",
         "Action": ["sts:AssumeRole"],
         "Principal": {"Service": ["vefaas", "apig"]}
       }
     ]
   }
   ```

2. 用 [策略 JSON](runtime-policy.exclusive.json) 新建自定义策略并绑定到角色，然后另行绑定系统策略 `APMPlusServerDataExportRolePolicy`。使用旧版自定义策略时，请确保补齐 `apmplus_server:GetAppKey`。将网关、Runtime、Agent 和 Worker Tool 放在同一专用 AgentKit 项目。自动创建的 SkillSpace 固定在 `default`，使用专用项目时应事先创建同项目的 SkillSpace 并通过 `mpa.skill_space_id` 复用。将 OpenViking 的两个动作授权到库所在项目。用 API 时调用 `AttachPolicyInProject` 并将 `PrincipalType` 设为 `Role`。`Resource: ["*"]` 表示语句匹配的资源，IAM 项目授权进一步限制生效范围。每个 Action 与项目绑定的兼容性需要逐项验收。[项目内绑定 IAM 策略](https://docs.volcengine.com/docs/IAM/AttachPolicyInProject-Bindingpolicieswithinaproject?lang=zh)
3. 在部署目录的 `config.yaml` 中配置同一项目和已建好的网关。将 `agent.model[0].apiKey` 指向当前 shell 中的 `ARK_API_KEY` 环境变量，将 `apiKeyName` 留空。将示例的 `agent.tools`、`agent.skills` 和 `agent.mcpServers` 设为 `[]`，再在当前 shell 加载 Ark Key 和 TSP 临时凭证。

   ```yaml
   project_name: your-agentkit-project
   mpa:
     exclusive_gateway_id: g-your-gateway
     runtime_role_name: DirectMpaMainRuntime
     skill_space_id: ss-your-skill-space
     openviking:
       enabled: true
   ```

4. 从 `agent_infra/` 执行以下命令。也可在 `preflight`、`create-mpa` 或 `create-runtime-template` 传 `--runtime-role-name DirectMpaMainRuntime`。脚本只读检查指定角色的账号和信任关系，创建后回读 Runtime 绑定的角色名称。续跑会复用本轮角色记录。

   ```bash
   python 03_direct_mpa_mode/run.py preflight --json
   python 03_direct_mpa_mode/run.py create-mpa --bind-feishu --skip-verify
   python 03_direct_mpa_mode/run.py run-sse --prompt '手冲咖啡太酸，如何调整研磨度和水温？'
   python 03_direct_mpa_mode/run.py verify-worker --json
   ```

5. 核对 Runtime 为 `Ready`，`GetRuntime.RoleName` 为专用角色，咖啡问答收到 `final`，Worker 实际命令回执包含 `9193` 和 `Linux`。扫码绑定并确认飞书收发，再用首次访问的用户验证 OpenViking 注册和知识库读写。在 Main 服务名下查询本次任务的 Main Trace 和 `codex.worker.turn`，单独核验监控指标。Session 生命周期、跨项目访问拒绝和其他低频操作要独立验收。若有 `AccessDenied`，按请求 ID 查审计记录里的身份、Action 和项目后再调整。

## 可选能力的追加权限

[可选权限文件](runtime-policy.optional.json) 包含三个独立的授权语句。角色所有者可保留所需语句，在 IAM 创建自定义策略并手动绑定到执行角色。03 脚本不会读取或自动绑定该文件，无需修改 `config.yaml`。

| 用途 | 权限 |
| --- | --- |
| 查询托管 MCP 服务 | `agentkit:GetMCPService`、`agentkit:ListMCPServices` |
| 查询 Skill 空间和版本 | `agentkit:GetSkillSpace`、`agentkit:ListSkillsBySkillSpace`、`agentkit:GetSkillVersion` |
| 下载平台桶中的 Skill 包 | `tos:GetObject`，仅限 `trn:tos:::agentkit-platform-*/*` |

安装 Skill 时按实际下载路径选择后两条语句。若使用其他私有桶，请将对象范围限定到实际桶和路径。公共 URL 下载无需 TOS 授权。`agentkit:ListSkillsBySpaceId` 仍包含在基础策略中。

- **Ark Key 管理**由部署身份承担。模型按名称查 Key 和运行时刷新 Key 需要另外评估权限。

## 核对依据

在已有共享角色上，用 CloudTrail 按角色名查询截至北京时间 2026-12-09 15:15 的 24 小时记录。前 500 条中可见 Runtime 和 Agent 读取、Worker Session 创建、读取、列表、删除及 SkillSpace 查询。查询仍有后续分页，且共享角色可能服务多个 Runtime。源码补齐了低频的暂停、恢复、续期和快照依赖。云端策略收敛需使用专用角色完成第 5 步的正向调用与越权拒绝验证。[火山引擎操作审计](https://docs.volcengine.com/docs/Operationsaudit/Productfeatures-15?lang=zh)
