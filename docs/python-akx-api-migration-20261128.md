# Python 案例 AKX 接口更新

本文件保留 2026-11-28 的历史记录。最新项目选择契约及本轮验证见
[2026-12-01 迁移记录](python-akx-api-migration-20261201.md)。

## 代码基线

| 仓库 | 分支 | 远端 Commit |
| --- | --- | --- |
| akx | master | 02d528b15c5fcd328f02395907d6944322db02a7 |
| volcengine-agentkit-samples | main | d17c58ee4bcfee477e2829f15d7eda45f7a940ce |

samples 的原未提交内容已保存在 Git stash，名称为
`samples-before-akx-api-update-20261128`。远端主线已包含其中的主体功能；
少量差异为远端后续的 Direct 会话绑定、教程补充及格式调整。
本次接口改动保留在工作树中。

## 接口迁移

| 案例 | 更新 |
| --- | --- |
| runtime_template_http | CreateRuntimeTemplate 仅解析 RuntimeId；查询、列表、更新、删除使用 GetRuntime、ListRuntimes、UpdateRuntime、DeleteRuntime |
| self_hosted_sandbox_http | 创建网络参数映射到 Sandbox.AgentKit.Networking；移除已退役的网络更新掩码 |
| resource_to_chat_http | Deployment 使用 AgentID/AgentVersion；全部 Deployment/DeploymentRun 请求固定 WorkspaceId |
| agent_infra | 同步控制面 Workspace 接口集合，移除已下线的 Skill 管理接口 |
| deployment-cloud | 更新 Deployment 的 Agent 字段、Workspace 选择器及冲突校验 |
| harness_console | CreateRoute/DeleteEndpoint、DeleteHarness；Runtime 列表解析 AgentKitRuntimes，Session 绑定 runtime_id |

Harness 接口仍受当前 AKX 支持，返回 HarnessId/HarnessVersion；
Deployment 通过 AgentID/AgentVersion 引用同一对象，不混用请求字段。

Runtime 快速创建受理后先保存 ID，GetRuntime 回读状态。旧脚本文件名、
配置节点及 CLI 参数名保留兼容；历史 `rt_*` ID 必须换成实际 RuntimeId。
UpdateRuntime/ DeleteRuntime 不发送 ClientToken 或 UpdateMask；写请求不自动重放。

Endpoint 删除只发送 ApigGatewayId，由后端按可信账号选择唯一 Ready Endpoint；
控制台先验证所选目标与该对象一致。Harness 永久删除包含已归档对象。
清理流程按 Session → Runtime → SessionStore 排序；Runtime 未公开存储绑定时，
不能跳过未选择的 Runtime 直接删除其可能引用的 SessionStore。

## 验证范围

离线验证使用真实本地 HTTP 服务、模拟云端协议及 Node 清理流程测试。
测试覆盖字段、分页、签名、Workspace 冲突、异步删除、恢复和凭据脱敏。
本次未部署 AKX，未执行云端资源创建、删除或真实模型调用。

| 测试范围 | 通过数 |
| --- | --- |
| Runtime 快速创建与生命周期 | 30 |
| EnvironmentResource HTTP | 17 |
| Resource 到 Session / Deployment | 50 |
| Harness Console HTTP | 20 |
| Console 清理流程（Node） | 9 |
| Deployment Cloud 字段与签名 | 3 |
| 总计 | 129 |

Python 测试在各案例目录执行：

```bash
uv run --with requests --with pyyaml --python 3.12 \
  python -B -m unittest discover -s tests -v
```

Node 测试在 harness_console 目录执行：

```bash
node --test tests/cleanup.test.cjs
```

已通过变更文件的 Python/JavaScript 语法检查、退役 Action 调用扫描和
`git diff --check`。最终通过 SSH 核对远端，两个仓库 HEAD 与对应主线一致。

旧验证记录已标明为历史证据；本地协议回归通过不代表目标环境已发布这些接口。
