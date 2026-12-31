# S01：基础新建

从最小应用模板创建托管 Runtime。按[公共流程](../../../docs/customer-deployment.md)准备目标环境并将 `CASE` 设为 `s01`。

- 首次运行默认新建模型路由、角色和构建依赖；已有资源仅按明确传入的引用核对。
- [配置示例](../delivery/config.example.json)仅说明字段。默认入口无需复制此文件；若使用私有配置，必须替换占位值并补齐真实引用，不能传秘密值。
- 检查 `deployment.json`、`acceptance.json` 与 `delivery-report.v1.json` 中的授权模型调用、匿名拒绝及 Trace。Trace 查询缺证时应保留相应阻断。
- 退场先预览 `--mode destroy`；共享依赖是否纳入遵循[清理边界](../../../docs/customer-deployment.md#清理)。
