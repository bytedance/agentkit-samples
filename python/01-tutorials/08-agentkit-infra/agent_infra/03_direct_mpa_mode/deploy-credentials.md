# Direct MPA 部署 AK/SK 最小权限

[部署策略模板](deploy-policy.exclusive.json) 授权给签名调用部署脚本的 IAM 身份，覆盖专享网关及网络准备、Direct MPA 部署、OpenViking 自动建库和飞书扫码绑定。部署使用已有 Account Endpoint、已有 Main 执行角色和显式 Ark Key。Main 执行角色需要 [运行时自定义策略](runtime-policy.exclusive.json) 和系统策略 `APMPlusServerDataExportRolePolicy`。

## 授权范围

模板各段的 `Resource` 均为 `["*"]`。以模板各段为授权单位，按下表选择作用域。支持项目授权的动作可以通过 IAM 项目限制生效范围。[项目内绑定 IAM 策略](https://docs.volcengine.com/docs/IAM/AttachPolicyInProject-Bindingpolicieswithinaproject?lang=zh)

| 模板中的权限 | 用途与授权范围 |
| --- | --- |
| 部署身份确认 | `sts:GetCallerIdentity` 确认当前凭证所属账号。 |
| 网关与 Endpoint 查询 | `ListGatewayInstances` 按 ID 查询已有网关，或按本轮名称查找可续跑的实例。`ListEndpoints` 查询账号级 Endpoint。 |
| 专享网关和 IM 准备 | 新建专享网关时用 `GetAvailabilityZones` 查询可用区，调用 `CreateGatewayInstance` 后通过 `GetGatewayInstance` 等待 `Running`。需要开通 IM 时使用 `CreateIMChannelGateway` 和 `GetIMChannelGatewayStatus`。 |
| VPC 和子网准备 | `vpc:DescribeVpcs` 和 `vpc:DescribeSubnets` 用于选择网络和轮询资源状态。未指定 VPC 且无合适的现有 VPC 时调用 `vpc:CreateVpc`。可用区缺少子网时调用 `vpc:CreateSubnet`。 |
| AgentKit 部署 | 创建并配置 Worker Environment、Tool、Worker API Key、Agent 和 Main Runtime。按网关和 Runtime 的部署项目授权。保留用于续跑的 `ListEnvironments`、`ListRuntimes`、`ReleaseRuntime` 以及同步配置的 `UpdateAgent`。 |
| SkillSpace | 自动创建时，`CreateSkillSpace` 固定传 `ProjectName=default`，`ListSkillSpaces` 按名称查询。要在独立项目里使用 SkillSpace，预先建好并填写 `mpa.skill_space_id`，然后将整组替换为 `agentkit:GetSkillSpace`，授权到该 SkillSpace 所在项目。 |
| AgentKit Session Store | 在与 Main Runtime 相同的项目创建 `SERVERLESS_PG`，使用 `ListSessionStores` 对账、`GetSessionStore` 轮询与 `DeleteSessionStore` 回收。历史部署的 AIDAP 续跑和回收使用原授权。 |
| IAM 角色查询 | 脚本通过 `iam:GetRole` 检查所选 Main Runtime 执行角色的账号和信任关系。该权限可作用于授权范围内的所有角色。[IAM 资源格式](https://docs.volcengine.com/docs/IAM/Resources?lang=zh) |
| Runtime 标签 | 脚本通过 Tag 服务给新 Runtime 打标签。部署审计中可见 `tag:TagResources` 和 `agentkit:TagResources`。两项可作用于各 API 在授权范围内支持的所有资源。需用部署身份确认两层授权。[资源标签 API](https://docs.volcengine.com/docs/resource_management/TagResources-Tagresources?lang=zh) |
| OpenViking 建库 | 在北京区用 `vikingdb:CreateOpenVikingCollection` 创建库，`vikingdb:GetOpenVikingCollection` 轮询至 `READY`，`vikingdb:AccessOpenVikingApiKey` 取得默认用户数据面 Key。脚本将库建到 `project_name` 指定的项目。用这组动作在该项目授权并验收生效范围。[OpenViking 建库 API](https://docs.volcengine.com/docs/vector_database_vikingdb/CreateOpenVikingCollection-CreateLibraries?lang=zh) |
| 飞书绑定前检查与回验 | 部署脚本在扫码前调用 `agentkit:GetIMChannelGatewayStatus`，确认 Runtime 所用网关的 IM 通道为 `RUNNING`。扫码流程使用 Runtime KeyAuth，Main 使用执行角色提交原生绑定。脚本通过 Main 路由诊断回验同一 App，并尝试以部署 AK/SK 读取 `agentkit:GetRuntimeIMChannelConfig` 的原生记录。 |

平台为 AgentKit 和 AIDAP 开通服务及所需服务关联角色属于账号准备工作。若 `CreateRuntimeTemplate` 返回角色授权错误，按返回的具体权限与资源定位平台的角色使用校验。

## 在现有网关上部署

Direct MPA 样例从已就绪的专享网关开始。新建网关时，先准备网关和 VPC。启用飞书时，在扫码前开通网关的 IM 通道并等到 `RUNNING`。

1. 先配置 [Main Runtime 执行角色](least-privilege.md)。`project_name` 与网关项目一致，填写 `mpa.exclusive_gateway_id`、`mpa.runtime_role_name` 和已有的 `route.endpoint_id`，设置 `mpa.openviking.enabled: true`。将 `agent.model[0].apiKey` 指向已加载的 Ark Key，`apiKeyName` 留空。用于建库的 Ark Key 还需能访问脚本配置的 VLM 和 Embedding 接入点。
2. 用专用 IAM 用户的 AK/SK 时，将 `config.yaml` 的 AK/SK 字段留空，在本次 shell 设置 `HARNESS_INFRA_ACCESS_KEY` 和 `HARNESS_INFRA_SECRET_KEY`。使用 TSP 临时凭证时，还需设置 `HARNESS_INFRA_SESSION_TOKEN`。三项须来自同一身份和同一次签发。
3. 在 `agent_infra/` 下用这套凭证先跑只读预检，再部署并验收。

   ```bash
   python 03_direct_mpa_mode/run.py preflight --json
   python 03_direct_mpa_mode/run.py create-mpa --bind-feishu --skip-verify
   python 03_direct_mpa_mode/run.py run-sse --prompt '手冲咖啡太酸，怎么调整研磨度？'
   python 03_direct_mpa_mode/run.py verify-worker --json
   ```

预检通过后，依次检查 OpenViking 库为 `READY`、Runtime 为 `Ready`、扫码返回 `BOUND` 且云端回验通过。用首次访问的飞书用户发一条消息，验证 Bot 回信、OpenViking 用户注册和实际知识库读写。权限错误按请求 ID 回查被拒的身份、Action、项目与资源。

## 按需追加

| 开启的部署步骤 | 额外动作 |
| --- | --- |
| 未指定角色且需新建默认共享角色 `IDRoleForArkClawShareAgent` | `iam:CreateRole`、`iam:GetPolicy`、`iam:CreatePolicy`、`iam:ListAttachedRolePolicies`、`iam:AttachRolePolicy`。仅新建时校验自定义策略并绑定两项策略。复用已有角色只需上文的 `iam:GetRole`。 |
| 账号还没有 Account Endpoint | AgentKit `CreateRoute`。仍复用已建好的专享网关。 |
| 脚本自动签发 Ark Key | `ark:CreateApiKey`、`ark:GetRawApiKey`。 |
| 回收本轮资源 | AgentKit `DeleteRuntime`、`DeleteAPIKey`、`ListSessions`、`DeleteSession`、`ArchiveAgent`、`DeleteEnvironment`、`DeleteTool`、`DeleteSkillSpace`、`GetSkillSpace`、`DeleteSessionStore` 和 `GetSessionStore`。历史 AIDAP 部署使用 AIDAP `DescribeWorkspaceDetail`、`DeleteWorkspace`，以及存在删除保护时的 `ModifyWorkspaceDeletionProtectionPolicy`。可临时将这组授予回收用身份。 |

## 证据与验证边界

2026-12-09 北京区 Direct MPA 部署的 CloudTrail 中，部署用户查询覆盖本轮创建时段，共读到 184 条事件且已读完分页。审计确认了已有网关预检、AIDAP 连接发现、AgentKit 资源创建和发布、标签写入，以及全部三个 OpenViking 建库动作。用原部署凭证实测 `GetRuntimeIMChannelConfig` 成功，测试 Runtime 的 Feishu 绑定数为 0。新增的网关、IM 和 VPC 创建动作按网关准备流程纳入策略，单独绑定此策略后仍需验收这些创建动作和所选项目授权范围。[火山引擎操作审计](https://docs.volcengine.com/docs/Operationsaudit/Productfeatures-15?lang=zh)
