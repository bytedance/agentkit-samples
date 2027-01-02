# Agent Infra Blueprints

在非生产 AgentKit 环境交付可调用的 Agent 应用。样例用 Terraform 准备模型路由和构建依赖，在云端构建镜像并创建 Runtime，再用真实请求验证入口、业务输出和清理结果。

## 选择样例

| 场景 | 适合什么需求 | 怎么判断部署有效 |
|---|---|---|
| [S01 基础新建](samples/launch-new-basic/README.md) | 从最小应用模板发布一个 Agent，验证入站鉴权和模型接入 | Runtime 就绪；授权调用返回预期结果；匿名调用被拒绝；按要求核对 Trace |
| [S02 默认订单 Demo](samples/launch-existing-basic/README.md) | 用仓库提供的源码交付订单查询 Agent，无需准备原服务 | 核对[五组订单用例](samples/launch-existing-basic/fixtures/requests.yaml)、业务输出和 `lookup_order` 的工具结果 |
| [S03 固定订单 Demo](samples/launch-new-tool-mcp/README.md) | 新建 MCP 查单链路，可选复用模型路由 | 授权查单返回预期订单，未授权请求被拒绝 |
| [S04 OpenViking FAQ（预览）](samples/launch-new-knowledge-qa/README.md) | 引用已有 FAQ 做员工答疑 | 核对出处、转人工、跨 Runtime 续读和用户隔离 |

S02 默认范围是仓库自带的订单应用；不包含客户镜像迁入、生产流量切换或回退验收。已选样例的详细运行步骤、Provision 用户流程、资源 API 序列图和 OpenAPI 清单都在样例首页。

## 从预检到部署

准备 Python 3.12 或更高版本，以及开通 AgentKit、方舟模型、CR、TOS 和 CodePipeline 的非生产账号。用私有执行环境注入 AK/SK，临时凭据另需 Session Token。选定账号与地域后，在仓库根目录运行：

```bash
CASE=s01                       # 运行订单 Demo 时改为 s02
REGION=cn-beijing
RUN_DIR="$(mktemp -d "${TMPDIR:-/tmp}/agentkit-delivery.XXXXXX")"
python3 deploy.py "$CASE" --dependencies
python3 deploy.py "$CASE" --doctor --region "$REGION"
python3 deploy.py "$CASE" --mode preflight --region "$REGION" --run-dir "$RUN_DIR"
```

预检只读核对配额、构建条件及引用资源。新目录默认创建所需依赖；需要复用已有模型网关、角色、CR、TOS 或流水线时，按[交付指南](docs/customer-deployment.md)显式指定，并在部署时沿用同一组引用。核对预检草稿后，按[范围授权](docs/development-test-authorization.md)确认期限、限额和变更范围，再执行样例首页中的部署命令。资源写入由 Terraform 执行；镜像在云端构建，不需要本机 Docker。

## 验收和清理

1. 从私有运行目录的 `deployment.json` 和 `delivery-report.v1.json` 检查 Runtime 就绪、授权请求和匿名拒绝。启用 Trace 验收时，使用同一请求的 Trace ID 查证。
2. 对照样例预期，确认实际业务返回和完整 Terraform 计划是否为零变更。在原账号、地域和运行目录执行 `--mode verify` 复验，完整命令见样例首页。
3. 不再使用环境时，先按[清理指南](docs/customer-deployment.md#清理)预览销毁。只删除本轮创建且获准删除的资源，保留引用资源；核对 `destroy-receipt.json` 和平台独立读回。失败后保留首次回执及运行目录，核对实际状态后再生成新计划。

这是非生产预览。目标模型的临时 Key 可能保存在私有 Terraform 计划和 State 中，不要上传这些文件。预算是授权上限，调用和 Token 用量不能替代账单证据。

## 仓库里有什么

| 目录或文件 | 内容 |
|---|---|
| [样例](samples/) | S01、S02、S03 和 S04 的运行入口、业务用例和 Terraform 根 |
| [共享模块](modules/) | 模型依赖、构建依赖和云构建配置 |
| [交付引擎](engine/) | 本地预检、Terraform 编排、镜像检查、验收和报告 |
| [验收契约](blueprints/launch/) | 样例输入及默认验收断言 |
| [地域矩阵](modules/region-support.json) | 候选支持范围与已记录的地域状态 |

候选生成器在同步仓写入 `candidate-manifest.json`，记录投影文件的摘要和 Terraform 根。
