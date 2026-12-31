# S01：基础新建

从最小应用模板构建镜像并发布到 AgentKit Runtime。部署完成后，用入站 Key 调用 HTTPS 入口，验证 Agent 能通过模型网关回答请求，并核对同一入口对匿名请求的拒绝。

## 怎么运行

准备已开通 AgentKit、方舟模型、CR、TOS 和 CodePipeline 的非生产账号。使用 Python 3.12 或更高版本，并在私有执行环境注入 AK/SK；临时凭据还需 Session Token。版本、配额和资源引用详见[操作手册](docs/user-guide.md)及[公共交付指南](../../docs/customer-deployment.md#准备)。从仓库根目录运行：

```bash
REGION=cn-beijing
RUN_DIR="$(mktemp -d "${TMPDIR:-/tmp}/agentkit-s01.XXXXXX")"
python3 deploy.py s01 --dependencies
python3 deploy.py s01 --doctor --region "$REGION"
python3 deploy.py s01 --mode preflight --region "$REGION" --run-dir "$RUN_DIR"
```

核对预检给出的账号和资源范围。把 `SCOPE_DRAFT` 设为预检返回的草稿路径、`SCOPE_CONFIRMER` 设为实际确认人；按[范围授权说明](../../docs/development-test-authorization.md)指定期限和限额。以下命令使用默认限额，按需在生成授权时显式调整：

```bash
APPROVED_SCOPE="$RUN_DIR/authorization.json"
python3 deploy.py s01 --confirm-scope "${SCOPE_DRAFT:?请设置预检草稿路径}" \
  --confirmed-by "${SCOPE_CONFIRMER:?请填写确认人}" --out "$APPROVED_SCOPE"
python3 deploy.py s01 --mode deploy --region "$REGION" --run-dir "$RUN_DIR" \
  --deployment-authorization "$APPROVED_SCOPE" --require-trace </dev/null
```

在同一地域与运行目录复验并预览清理：

```bash
python3 deploy.py s01 --mode verify --region "$REGION" --run-dir "$RUN_DIR" --require-trace
python3 deploy.py s01 --mode destroy --region "$REGION" --run-dir "$RUN_DIR"
```

如预检用了资源引用，部署时沿用同一组参数。运行目录中的计划、State 和凭据须私有保存；删除前按[清理指南](../../docs/customer-deployment.md#清理)核对授权和归属。

## 完整 Provision 流程（User Story）

| 步骤 | 资源/环节 | Provision 动作 | 产物 | 当前实现 |
|---|---|---|---|---|
| 1 | 应用和输入 | 选用仓库自带模板，指定地域与私有运行目录；只读预检服务、配额、资源归属和引用 | 资源范围草稿、生成计划所需输入 | 缺省新建所需依赖；已有依赖须显式引用并通过核对 |
| 2 | 模型路由 | 创建或引用模型网关；缺少供应商时，为目标方舟模型配置一个供应商 | 网关、供应商和目标模型引用 | 全新路径创建企业网关、Standard 模型网关及单模型供应商；引用完整路由时只读 |
| 3 | 构建与调用身份 | 创建或引用 TOS、CodePipeline、CR 层级和 Runtime 执行角色；配置 Consumer、模型调用 Key 及模型授权和限额 | 构建资源、角色、Consumer 和授权引用 | Terraform 按资源归属和范围执行；Runtime 用执行角色读取模型调用 Key |
| 4 | 构建镜像 | Terraform 镜像步骤执行 AgentKit CLI 云构建；CodePipeline 从 TOS 取源码并将镜像推到 CR；读取 CR 核对唯一标签、摘要和 `linux/amd64` | 镜像标签、摘要和构建回执 | Runtime 计划必须引用本轮已核对的标签 |
| 5 | Runtime 与入口 | 用已核对的镜像、执行角色和模型引用创建 Runtime，开启观测和入站 KeyAuth | Runtime ID、正式版本和 HTTPS 入口 | 默认使用 Shared 入口；首次正式版本由 `CreateRuntime` 发布，不单独创建 UserPool |
| 6 | 业务验收与归因 | 核对 Runtime 就绪、健康检查、授权模型调用和匿名拒绝；按要求查询同请求 Trace，并检查完整计划 | `deployment.json`、`delivery-report.v1.json`、调用和计划证据 | 用资源标识与调用证据关联本轮交付；请求与 Token 不代表账单金额 |
| 7 | 清理 | 预览销毁计划；获准后只删除本轮创建的资源，再独立读回；保留引用资源 | `destroy-receipt.json`、查无和保留结果 | 构建、模型共享依赖默认保留；获准清理时用 `--include-dependencies` |

## 资源 API 调用序列图

**依赖准备与镜像。** Terraform 管理云资源，构建由 Terraform 的镜像步骤触发。CR 读回为只读，不通过临时创建 Runtime 来校验镜像。

```mermaid
sequenceDiagram
    participant TF as Terraform
    participant CC as CloudControl Provider
    participant AK as AgentKit 模型网关与 Consumer
    participant B as AgentKit CLI 与 CodePipeline
    participant TOS as TOS
    participant CR as CR
    participant Runner as 交付执行器
    TF->>CC: 创建未引用的模型、构建、IAM 和 CR 资源
    CC->>AK: 创建需要的模型路由、Consumer、Key 与授权
    CC-->>TF: 资源标识和状态
    TF->>B: 镜像步骤执行 agentkit release build
    B->>TOS: 提交构建归档并由流水线读取
    B->>CR: 构建并推送镜像
    Runner->>CR: ListTags 核对唯一标签、摘要和架构
    CR-->>Runner: 标签、摘要和平台
```

**Runtime 创建与调用。** 入站 KeyAuth 验证调用者；模型网关的 Consumer Key 供 Runtime 出站调用。它们是两套凭据。

```mermaid
sequenceDiagram
    participant TF as Terraform
    participant CC as CloudControl
    participant AK as AgentKit 控制面
    participant Runner as 交付与验证执行器
    participant Entry as Shared HTTPS 入口
    participant App as S01 Runtime
    participant Model as 模型网关
    participant Trace as APMPlus
    TF->>CC: 保存计划只引用已验证的镜像标签
    CC->>AK: CreateRuntime
    Note over AK,App: 平台加载镜像并发布首个正式版本
    opt Runtime 容器启动
        App->>AK: GetGatewayConsumerApiKey，使用执行角色
    end
    Runner->>AK: GetRuntime 核对就绪、入口和配置
    Runner->>Entry: POST /invoke 不带 Key
    Entry-->>Runner: 401
    Runner->>Entry: 带入站 Key 检查 GET /health 和 POST /invoke
    Entry->>App: 转发授权请求
    opt 业务请求
        App->>Model: 发起模型调用
    end
    App-->>Entry: 健康状态或业务结果
    Entry-->>Runner: 返回响应
    opt 要求 Trace
        Runner->>Trace: 按同请求 Trace ID 查询
    end
    Runner->>TF: 检查完整零变更计划
```

平台内部的镜像读取属于 Runtime 创建过程；交付入口不会用 veFaaS `GetImageConfig` 作为 Apply 前置条件。失败时按[公共交付指南](../../docs/customer-deployment.md)保留回执并核对资源状态。

## OpenAPI 清单

此表列创建、配置更新及授权绑定接口。AgentKit 原生动作说明平台资源语义；默认交付由 Terraform 官方 Provider 提交 CloudControl 请求，客户无需手工调用这些写接口。

| 服务 | OpenAPI | 用途 |
|---|---|---|
| CloudControl | `CreateResource` | 按资源类型创建模型、构建、IAM、CR 和 Runtime 资源 |
| AgentKit | `CreateGatewayInstance`、`CreateModelGateway`、`CreateModelGatewayProvider` | 缺少引用时按需创建企业网关、模型网关和目标供应商 |
| AgentKit | `CreateGatewayConsumer`、`CreateGatewayConsumerApiKey` | 创建模型调用身份与对应 Key |
| AgentKit | `AttachGatewayConsumerToModelGateway`、`UpdateModelGatewayConsumerConfig` | 绑定目标模型与限额；授权配置发生变更时更新 |
| IAM | `CreateRole`、`CreatePolicy` | 管理执行角色和所需策略；策略挂载由资源配置表达 |
| CodePipeline | `CreatePipeline` | 在需要新建流水线时写入构建定义 |
| AgentKit | `CreateRuntime` | 使用已校验的镜像配置 Runtime、KeyAuth 和观测，并发布首个正式版本 |

TOS 桶、CodePipeline 工作区、CR 层级及构建触发的底层原生写动作顺序未逐项核实，记为 `UNKNOWN`。`agentkit release build` 是 CLI，`ListTags`、`GetRuntime` 和 Trace 查询是读操作，应用的 `POST /invoke` 是数据面请求。具体 Terraform 资源见[模型依赖](../../modules/model-dependencies/main.tf)、[构建依赖](../../modules/build-dependencies/main.tf)及[场景根](terraform/)。
