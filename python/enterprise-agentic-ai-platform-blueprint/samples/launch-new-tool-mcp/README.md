# S03 固定订单 Demo

在北京非生产账号中，用自带的合成订单验证 Agent → MCP Toolset → MCP Service → 订单后端。当前是待独立云验收的预览候选，使用 Shared 模式。客户自带后端、专属 MCP 网关、逐用户授权、凭据轮换不在本预览承诺内。

## 怎么运行

准备 Python 3.12、已开通 AgentKit／方舟／CR／TOS／CodePipeline 的非生产账号和可用配额。注入 AK/SK；临时身份还需 Session Token。入口使用固定官方 Provider `volcengine/volcenginecc v0.0.84`。客户无需提前准备模型路由、订单数据或已有 MCP 服务。

```bash
RUN_DIR="$(mktemp -d "${TMPDIR:-/tmp}/s03-order.XXXXXX")"
ARGS=(--region cn-beijing --run-dir "$RUN_DIR")
# 只在复用已有路由时，给 ARGS 同时加上下面两个参数：
# ARGS+=(--gateway-id "$MODEL_GATEWAY_ID" --model-provider-id "$MODEL_PROVIDER_ID")
python3 deploy.py s03 --dependencies
python3 deploy.py s03 --doctor "${ARGS[@]}"
python3 deploy.py s03 --mode preflight "${ARGS[@]}"
# 将预检给出的 scope_draft 路径赋给 SCOPE_DRAFT，核对范围与限额后一次确认。
SCOPE_FILE="$RUN_DIR/deployment-authorization.json"
python3 deploy.py s03 --confirm-scope "$SCOPE_DRAFT" --confirmed-by "<确认人>" \
  --include-destructive --out "$SCOPE_FILE"
python3 deploy.py s03 --mode deploy "${ARGS[@]}" --deployment-authorization "$SCOPE_FILE"
python3 deploy.py s03 --mode verify "${ARGS[@]}"
```

两个参数都不填，Terraform 计划新建企业网关、模型网关和供应商；预检只读盘点，报告 `pending-creation` 时，依赖实际路由的校验在创建后继续。部署需要一次覆盖这三项创建和清理的非生产授权，并用部署身份取得限时、限目标模型的方舟 Key。固定 Provider 的普通字段可能将该短期 Key 保存在受控的私有 Plan 和 State 中；本预览不声称通过正式只写要求。两个 ID 都填则只读核对同账号同地域的显式路由，缺一个或引用不可用就阻断，不会改为新建。共享构建父级由预检核对，也可按 `--dependencies` 显式指定。授权用法见[范围授权](../../docs/development-test-authorization.md)。

## 完整 Provision 流程（User Story）

| 步骤 | 用户看到的结果 |
|---|---|
| 预检 | 检查模型路由的创建条件或已有引用，以及镜像仓库父级、构建依赖和权限 |
| 部署 | Terraform 创建本轮资源，云端构建镜像，创建订单 MCP Service、仅暴露 `lookup_order` 的 Toolset 和 Agent Runtime |
| 验收 | Agent 查询 `DEMO-1001` 得到 `shipped`；缺或错 Key 被拒；检查 `deployment.json`、统一报告和完整 Plan 零变更 |
| 清理 | 核对删除计划的原创建 ID；Runtime 和消费者查无后，可清理本轮自建模型根 |

## 资源 API 调用序列图

```mermaid
sequenceDiagram
    participant TF as Terraform
    participant MCP as AgentKit MCP
    participant A as Agent Runtime
    participant V as 验收执行器
    TF->>MCP: CreateMCPService（自带订单后端镜像）
    TF->>MCP: CreateMCPToolset（lookup_order）
    TF->>A: CreateRuntime（引用模型和 Toolset）
    V->>A: 授权查询 DEMO-1001
    A->>MCP: 调用 lookup_order
    MCP-->>A: 订单状态 shipped
    A-->>V: 订单结果
```

## OpenAPI 清单

| 服务 | 调用及用途 |
|---|---|
| AgentKit MCP | `CreateMCPService`、`CreateMCPToolset`；`GetMCPService`、`GetMCPToolset` 用于读回 |
| AgentKit Runtime | `CreateRuntime` 创建 Agent；`GetRuntime` 读回就绪和入口 |

## 清理

```bash
python3 deploy.py s03 --mode destroy "${ARGS[@]}" --include-dependencies
# 核对删除和保留清单后，用包含 delete 的原范围授权执行。
python3 deploy.py s03 --mode destroy "${ARGS[@]}" --include-dependencies --deployment-authorization "$SCOPE_FILE"
```

`--include-dependencies` 只纳入本轮自建且具备创建 ID 的模型根；若主根从未初始化，也可用同一命令单独清理该模型根。复用的模型路由和共享构建根保留。旧目录缺少原始创建 ID 时，自动删除阻断。核对 `destroy-receipt.json` 的查无和引用保留。

`delivery-report.cold.v1.json` 保留同一候选的首次完整部署结论。单独执行 `verify`、续跑或缺任一冷部署回执时，本次报告的 E13 为缺证。缺 Trace、审计或清理证据时，以报告的实际状态为准。
