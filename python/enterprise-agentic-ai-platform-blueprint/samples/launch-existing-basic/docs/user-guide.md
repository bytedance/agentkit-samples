# S02：默认订单 Demo

从本仓自带订单应用构建镜像并部署到 AgentKit Runtime。按[公共流程](../../../docs/customer-deployment.md)准备目标环境并将 `CASE` 设为 `s02`。默认不需要原服务、客户源码或外部镜像，且不证明切流和回退。

- [配置示例](../delivery/config.example.json)只包含占位值。首次运行不需要复制此文件；未指定的场景资源将由 Terraform 创建。
- 业务验收使用[去标识的订单请求与预期](../fixtures/requests.yaml)。检查报告里的 `lookup_order` 调用及预期结果、匿名拒绝、Trace 和实际镜像摘要。
- [框架范围](../../../docs/s02-framework-support.json)绑定固定订单 Demo 的源码和镜像摘要。如果不匹配，框架证据保持阻断，不复用历史通过结论。
- 退场先预览 `--mode destroy`，保留引用资源。要纳入本轮创建且获准删除的构建及模型依赖，在原运行目录加 `--include-dependencies`，见[清理边界](../../../docs/customer-deployment.md#清理)。
