# S02：默认订单 Demo

把仓库自带的订单查询应用构建成镜像并部署到 AgentKit Runtime，再用固定请求验证订单状态与 `lookup_order` 的工具结果。默认 Demo 不要求客户提供原服务、源码或外部镜像；不执行客户生产流量切换。

## 怎么运行

准备开启 AgentKit、方舟模型、CR、TOS 和 CodePipeline 的非生产账号。使用 Python 3.12 或更高版本，在私有执行环境注入 AK/SK；临时凭据还需 Session Token。输入和资源引用详见[操作手册](docs/user-guide.md)及[公共交付指南](../../docs/customer-deployment.md#准备)。从仓库根目录运行：

```bash
REGION=cn-beijing
RUN_DIR="$(mktemp -d "${TMPDIR:-/tmp}/agentkit-s02.XXXXXX")"
python3 deploy.py s02 --dependencies
python3 deploy.py s02 --doctor --region "$REGION"
python3 deploy.py s02 --mode preflight --region "$REGION" --run-dir "$RUN_DIR"
```

核对预检给出的账号和资源范围。把 `SCOPE_DRAFT` 设为预检返回的草稿路径、`SCOPE_CONFIRMER` 设为实际确认人；按[范围授权说明](../../docs/development-test-authorization.md)指定期限和限额。以下命令使用默认限额，按需在生成授权时显式调整：

```bash
APPROVED_SCOPE="$RUN_DIR/authorization.json"
python3 deploy.py s02 --confirm-scope "${SCOPE_DRAFT:?请设置预检草稿路径}" \
  --confirmed-by "${SCOPE_CONFIRMER:?请填写确认人}" --out "$APPROVED_SCOPE"
python3 deploy.py s02 --mode deploy --region "$REGION" --run-dir "$RUN_DIR" \
  --deployment-authorization "$APPROVED_SCOPE" --require-trace </dev/null
```

在同一地域与运行目录复验并预览清理：

```bash
python3 deploy.py s02 --mode verify --region "$REGION" --run-dir "$RUN_DIR" --require-trace
python3 deploy.py s02 --mode destroy --region "$REGION" --run-dir "$RUN_DIR"
```

如预检用了资源引用，部署时沿用同一组参数。运行目录中的计划、State 和凭据须私有保存；删除前按[清理指南](../../docs/customer-deployment.md#清理)核对授权和归属。

## 完整 Provision 流程（User Story）

| 步骤 | 资源/环节 | Provision 动作 | 产物 | 当前实现 |
|---|---|---|---|---|
| 1 | 应用与业务基线 | 选择仓库内订单源码和固定用例，核对构建输入、地域、资源引用与配额 | 源码摘要、预期响应与工具记录、资源范围草稿 | 默认以[订单用例](fixtures/requests.yaml)为预期基线，不请求外部原服务 |
| 2 | 模型路由 | 使用已确认的模型网关和供应商；缺少引用时按需要新建目标模型路由 | 网关、供应商和模型引用 | 全新路径创建企业网关、Standard 模型网关及单模型供应商；引用完整路由时只读 |
| 3 | 构建与调用身份 | 准备 TOS、CodePipeline、CR 与角色；创建或核对 Consumer、模型调用 Key 和授权限额 | 构建资源、角色和 Consumer 引用 | Terraform 按资源归属和范围执行；入站 Key 与模型调用 Key 独立 |
| 4 | 镜像发布 | 按[构建输入清单](runtime/build-inputs.json)归档源码并通过云构建推到 CR；读取精确标签、摘要和架构 | `linux/amd64` 镜像标签、摘要和构建回执 | Runtime 计划必须引用本轮已核对的标签 |
| 5 | Runtime 与入口 | 创建 Runtime、配置执行角色、模型引用、KeyAuth 与观测；读取实际正式版本和入口 | Runtime ID、版本与 HTTPS 入口 | 默认为 Shared 入口；`CreateRuntime` 发布初始正式版本，不创建 UserPool |
| 6 | 订单回放 | 在 Runtime 回放已发货、处理中、订单不存在、未提供订单号和非法请求；核对业务输出、工具参数与结果；另验匿名拒绝 | 五组订单结果、调用证据和可选 Trace | 默认对比固定用例的预期。非法请求验证输入拒绝，不要求模型调用 |
| 7 | 归因与收敛 | 用 Runtime、镜像摘要和调用结果联系本轮部署；检查完整 Terraform 计划 | `deployment.json`、`delivery-report.v1.json` 和零变更计划 | 如要求 Trace，则核对业务请求与模型、工具记录；不把 Token 当账单金额 |
| 8 | 清理与边界 | 审阅计划并删除本轮获准清理的资源，读回验证；保留引用资源。若做客户迁移，原服务保留、同请求对比和切回由迁移方另行验证 | 清理回执与平台查无/保留结果 | 默认 Demo 不部署或切换原服务；本地 Terraform 对账和云资源查无分别核对 |

## 资源 API 调用序列图

**资源准备与镜像。** 固定用例提供业务预期，镜像从候选仓源码构建；默认流程不访问外部原服务。

```mermaid
sequenceDiagram
    participant Runner as 交付执行器
    participant Repo as 订单源码与固定用例
    participant TF as Terraform
    participant CC as CloudControl Provider
    participant AK as AgentKit 模型网关与 Consumer
    participant B as AgentKit CLI 与 CodePipeline
    participant TOS as TOS
    participant CR as CR
    Runner->>Repo: 读取构建输入、回放请求和预期结果
    TF->>CC: 创建未引用的模型、构建、IAM 和 CR 资源
    CC->>AK: 创建需要的模型路由、Consumer、Key 与授权
    CC-->>TF: 资源标识和状态
    TF->>B: 镜像步骤执行 agentkit release build
    B->>TOS: 提交源码归档并由流水线读取
    B->>CR: 构建和推送镜像
    Runner->>CR: ListTags 核对唯一标签、摘要和架构
    CR-->>Runner: 已核对的镜像元数据
```

**Runtime 与订单回放。** 入口 KeyAuth 和模型网关的授权彼此独立；`lookup_order` 由订单应用执行，不是独立的控制面 OpenAPI。

```mermaid
sequenceDiagram
    participant TF as Terraform
    participant CC as CloudControl
    participant AK as AgentKit 控制面
    participant Runner as 验证执行器
    participant Entry as Shared HTTPS 入口
    participant App as S02 订单 Runtime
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
    Runner->>Entry: 带入站 Key 回放固定订单用例
    Entry->>App: 转发授权请求
    alt 合法请求
        App->>Model: 发起模型调用
        opt 输入包含订单号
            Note over App: 执行 lookup_order 并生成业务结果
        end
        Note over App: 无订单号时返回缺参提示，不调用查单工具
    else 请求格式非法
        Note over App: 返回 400，不调用模型
    end
    App-->>Entry: 状态、业务输出和工具记录
    Entry-->>Runner: 返回响应
    opt 要求 Trace
        Runner->>Trace: 按同请求 Trace ID 查询
    end
    Runner->>TF: 检查完整零变更计划
```

平台内部的镜像读取属于 Runtime 创建过程；交付入口不会用 veFaaS `GetImageConfig` 作为 Apply 前置条件。获准清理时按 Runtime 主根、构建依赖、模型依赖的顺序处理适用阶段，并独立读回；工作区、桶已查无与 Terraform 对账是否完成分开记录。

## OpenAPI 清单

此表列创建、配置更新及授权绑定接口。AgentKit 原生动作说明平台资源语义；默认交付由 Terraform 官方 Provider 提交 CloudControl 请求。

| 服务 | OpenAPI | 用途 |
|---|---|---|
| CloudControl | `CreateResource` | 按资源类型创建模型、构建、IAM、CR 和 Runtime 资源 |
| AgentKit | `CreateGatewayInstance`、`CreateModelGateway`、`CreateModelGatewayProvider` | 缺少引用时按需创建企业网关、模型网关和目标供应商 |
| AgentKit | `CreateGatewayConsumer`、`CreateGatewayConsumerApiKey` | 创建订单应用使用的模型调用身份与 Key |
| AgentKit | `AttachGatewayConsumerToModelGateway`、`UpdateModelGatewayConsumerConfig` | 绑定目标模型与限额；授权配置发生变更时更新 |
| IAM | `CreateRole`、`CreatePolicy` | 管理执行角色和所需策略；策略挂载由资源配置表达 |
| CodePipeline | `CreatePipeline` | 在需要新建流水线时写入订单镜像构建定义 |
| AgentKit | `CreateRuntime` | 创建订单 Runtime，配置镜像、KeyAuth 和观测，并发布首个正式版本 |

TOS 桶、CodePipeline 工作区、CR 层级及构建触发的底层原生写动作顺序未逐项核实，记为 `UNKNOWN`。CLI、只读探针和数据面 `/invoke` 不计入表内。具体 Terraform 资源见[模型依赖](../../modules/model-dependencies/main.tf)、[构建依赖](../../modules/build-dependencies/main.tf)及[场景根](terraform/)。
