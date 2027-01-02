# S04：用 OpenViking 为员工答疑

这个样例在北京非生产环境部署两个 AgentKit Shared Runtime。同一 UserPool 的两名测试用户通过本轮创建的 Client 登录，验证 FAQ 有来源、无匹配转人工、同一身份跨 Runtime 续读，以及另一身份无法续读。本候选仅支持引用已有的 OpenViking FAQ 和固定版本 KMS Secret；不创建语料库或导入文档，不验证文档级权限，长期记忆入口关闭。

## 怎么运行

需要准备同池两名已确认测试用户、兼容的已有 FAQ（见[合成示例](runtime/fixtures/faq.json)）、专用 OpenViking 数据身份和固定 Secret 版本。账号通过云凭据识别。具体输入、命令、报告与清理见[部署指南](docs/user-guide.md)和[配置示例](customer-config.example.json)。

已在北京非生产环境验证 Shared 引用路径：FAQ 回答附带出处，未匹配的问题转人工；同一用户可以跨 Runtime 继续会话，其他用户无法读取该会话，匿名调用会被拒绝。部署后 Terraform 计划无变更，清理保留了引用资源。

Runtime 源码和镜像构建输入在 `runtime/`，部署、登录、验收和清理在 `delivery/`。从仓库根运行 `python3 deploy.py s04`，需要直接检查 Terraform 时使用 `terraform/customer/`。

## 完整 Provision 流程（User Story）

```mermaid
flowchart LR
  C[准备私有配置和引用] --> P[预检与保存计划]
  P --> A[确认资源授权]
  A --> T[Terraform 部署双 Runtime]
  T --> V[两名用户登录并验证]
  V --> R[私有报告与按回执清理]
```

## 资源 API 调用序列图

```mermaid
sequenceDiagram
  participant D as 部署 CLI
  participant F as Terraform
  participant V as 火山控制面
  participant B as 云构建
  participant U as UserPool
  participant R as Writer 和 Reader
  participant K as KMS 与 OpenViking
  D->>V: 只读核对账号、引用和构建依赖
  D->>F: 保存并校验计划，授权后执行
  F->>V: 创建 Client、依赖和 Runtime
  F->>B: 云端构建并读取镜像摘要
  D->>U: A/B 分别完成 OIDC 登录
  D->>R: 调用、跨 Runtime 续读和隔离检查
  R->>K: 读取固定 Secret 版本并检索 FAQ
  D->>V: 查询同请求的 Trace
```

## OpenAPI 清单

| 阶段 | 接口或资源 | 用途 |
|---|---|---|
| 预检 | STS `GetCallerIdentity`；`GetUserPool`、`GetUser`；KMS `DescribeSecret`、`DescribeSecretVersions`、`GetSecretValue`；OpenViking `ListOpenVikingUser` | 核对账号、用户、引用状态及固定版本凭据格式 |
| 部署 | [`volcenginecc_id_user_pool_client`、`volcenginecc_iam_*`](terraform/customer/main.tf)；[`volcenginecc_agentkit_runtime`、`volcenginecc_cr_repository`](terraform/customer/runtime.tf) | 对已授权资源使用官方 Terraform Provider |
| 云构建 | [构建根配置](terraform/customer/cloud-image.tf)；CodePipeline、CR、TOS | 解析已有构建流水线，发布并核对镜像 |
| 运行 | OIDC discovery / 授权 / token；Runtime `POST /invoke`；KMS `GetSecretValue`；OpenViking `POST /search/find` | 建立测试用户身份、读取固定版本和带来源答疑 |
| 验收 | APMPlus `ListSpan`；Terraform 完整 Plan | 同请求 Trace 以及资源收敛核对 |
