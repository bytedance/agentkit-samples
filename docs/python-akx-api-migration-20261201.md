# Python 案例对齐最新 AKX 接口

## 代码基线

| 仓库 | 当前分支 | 远端主线 Commit |
| --- | --- | --- |
| akx | master | 0aaf4e92e1eb7424c33bee23b53ba8618084f54e |
| volcengine-agentkit-samples | main | d17c58ee4bcfee477e2829f15d7eda45f7a940ce |

AKX 从本地功能分支切换到 master 并快进，原功能分支保留。
samples 远端 main 没有新增提交，本轮在上一轮未提交接口迁移上继续更新。
未提交或推送本轮代码，未部署或修改云端配置。

原工作树备份：
`/Users/bytedance/project/local-scripts/backups/samples-before-akx-update-20261201-000522.tar.gz`。
原 stash `samples-before-akx-api-update-20261128` 保留。

## 本轮接口变化

以 AKX `message.proto`、服务层和 `docs/harness-infra/api/top-registration.json`
的实际字段为依据，不仅按 Action 名称推断范围。

| 范围 | 最新契约与 samples 更新 |
| --- | --- |
| Harness/Agent、Environment、EnvironmentResource、MemoryStore、Deployment | 支持项目的创建和列表在签名前固定 ProjectName；创建省略为 default，列表省略查询账号范围 |
| 按 ID 操作及版本列表 | Get/Update/Delete/Archive/Pause/Unpause/Run、ListHarnessVersions/ListAgentVersions 不发送项目或 Workspace 选择器 |
| Session | 创建和列表使用 project_name；API Key 仍限定环境范围，删除按账号与 Session ID |
| Runtime | CreateRuntimeTemplate/ListRuntimes 使用项目；Get/Update/Delete 使用 RuntimeId；支持 MinReplicas=0 |
| 客户端与配置 | 三个 TOP 客户端、独立 CreateHarness 入口、共享配置、状态范围、CLI、中文及英文 README 同步更新 |
| Harness Console | 项目过滤、Session 预设与列表同步；不依赖响应中的 WorkspaceId |
| 自托管后端 | 移除对 GetEnvironment 返回 WorkspaceId 的强制检查，继续验证环境状态及 Key 绑定 |
| Devbox / Direct Harness App | Devbox 保留原契约；Direct 的 workspaceId/harnessId/environmentId 绑定仍需要显式的已有 Workspace，不从公开 AKX 响应推断 |
| SessionStore / Tool | 保留各自的 AppO 项目参数，不与 AKX 项目配置强制合并 |

项目参数使用 `HARNESS_INFRA_PROJECT_NAME`（兼容 `AGENTKIT_PROJECT_NAME`）
或 YAML `project_name`。Runtime 和 EnvironmentResource CLI 使用 `--project-name`。
旧 Workspace 配置不映射为项目名称，不再发送给普通公开 AKX 接口。
分页须保持相同项目与过滤条件；更新不会改变资源已有归属。

Runtime 状态记录创建项目，不将 default 自动写成列表筛选条件，也不以
查询时传入的项目改写已有创建归属。存储可引用 SessionStore 或使用数据库
环境变量，两种来源互斥；两者都省略时创建失败。

旧 Harness Action 当前仍受支持，但上游已标为弃用。本轮保留既有教程入口，
文档提示新接入使用 Agent Action。上一轮 Runtime 生命周期、网络参数、
Deployment AgentID/AgentVersion、Endpoint/Harness 删除等迁移继续保留。

## 验证

全部使用本地 HTTP 服务或模拟传输，无真实云端资源操作。

| 范围 | 通过数 |
| --- | --- |
| Runtime 快速创建、生命周期、项目分页及零副本 | 31 |
| EnvironmentResource HTTP | 17 |
| Resource / Session / Deployment / 项目选择 | 53 |
| Harness Console HTTP 与项目过滤 | 21 |
| Console 清理流程（Node） | 9 |
| Deployment Cloud 请求契约 | 3 |
| 自托管后端恢复与凭据绑定 | 18 |
| 总计 | 152 |

另以最新 TOP 注册材料逐项验证三个客户端：156 次公开 Action 传输检查通过，
核对 ProjectName 支持集合、旧字段移除、调用者对象不变及实际正文哈希。
独立 CreateHarness 入口也通过字段检查。
验证脚本在仓库外：
`/Users/bytedance/project/local-scripts/check-akx-samples-project-contract.py`。

Python 测试在对应案例目录执行：

```bash
uv run --with requests --with pyyaml --python 3.12 \
  python -B -m unittest discover -s tests -v
```

自托管后端额外需要 `--with rich`，使用
`unittest discover -p test_backend.py -v`。Node 使用
`node --test tests/cleanup.test.cjs`。

完整日志：`/tmp/samples-*-20261201-tests.log` 与
`/tmp/samples-top-contract-20261201.log`。
Python AST、JavaScript 语法、退役 Action 调用扫描与 `git diff --check` 通过。

首轮发现 Runtime 状态回填 default 改变列表范围，已改为只记录创建归属；
回归发现 Session 创建函数引用了不存在的客户端变量，已改用配置项目。
自托管测试首次缺少 rich，补齐依赖后通过。测试断言同时补齐 GET 无正文、
更新前回读以及未指定列表项目的边界。

本地协议验证不代表目标环境已发布最新 AKX/TOP 接口。本轮未执行真实模型
调用、云端资源创建或删除、网关变更、部署及端到端验收。

## 后续 PROD 北京调用验收

按用户要求，2026-12-01 后续直接调用 PROD 北京：TOP Service 为 `agentkit`，
没有操作 DevX、部署 AKX、修改网关/IAM 或直接写线上数据库。
上节“本轮未执行”仅描述最初离线验证阶段。

| 修改范围 | 线上结果 |
| --- | --- |
| Environment / Harness / Agent | 创建、读取、更新、版本分页、归档与永久删除通过 |
| ProjectName | default / ah-e2e 创建和过滤、跨项目隔离、按 ID 操作通过 |
| Runtime | RuntimeId-only、MinReplicas=0、Ready 回读、AgentKitRuntimes、更新与删除通过 |
| EnvironmentResource | 省略网络的创建、代次收敛、更新、37 页无重复遍历和删除通过；显式公开网络字段失败 |
| Deployment / Run | 幂等、更新、旧版本拒绝、暂停恢复、新执行、分页、过滤、未来 cron、Schedule 不可修改通过 |
| 模型 / 工具 / SSE | 两个 Cloud Session 各完成两轮，真实 Execute 调用与结果配对，第二轮取回上下文通过 |
| Session / Console 后端 / Key | APIG 生命周期、项目列表、事件读取、归档删除、Key 撤销与实际 Console 后端调用通过 |
| 清理 | 18 项本轮登记资源及 3 个 Session 均完成清理；Cloud 自动 Sandbox 为 Deleted；共享前置仍 Ready |

发现一项后端公开契约适配问题，尚未修复：
`Sandbox.AgentKit.Networking.EnablePublicNetwork=true` 返回
`400 InvalidRequest`（RequestId `20261201020219D86EDDA69272BC0A9C09`）。
同一环境省略 Networking 可成功创建；内层改 snake_case 被公开层以 UnknownField 拒绝。
最新本地 AKX `environment_openapi.go` 将 networking 字典整体保留，
`environment_config.go` 则读取 snake_case 子键，与线上拒绝现象一致。
按文档原请求合法，高置信度归属后端契约适配，不能归为用户网络配置错误。
线上 AKX 构建 SHA/Digest 未回读，具体线上版本与根因尚未完全闭合；
本轮没有修改 AKX 或把 samples 改成未声明的兼容参数。

零副本 Runtime 初次 `/list-apps` 曾返回 502，后续只读复测、两轮模型与工具均通过。
其他首次失败来自测试脚本参数、读取尝试次数及同环境唯一资源约束，已修正复测。
原始记录为 135 PASS、8 FAIL、1 NOT RUN，保留首次失败；此统计不是去重后的最终通过率。
Endpoint 网关创建/删除、私网、MemoryStore、Devbox、Direct Workspace、
浏览器 UI 和自托管完整执行链路未做生产验收。

完整报告及脱敏证据：
`/Users/bytedance/project/codex-env/artifacts/samples-prod-beijing-20261201/`，
包含 `report.md`、`evidence.json` 与 `provenance.json`。执行脚本保存在仓库外
`/Users/bytedance/project/local-scripts/samples-online-20261201/`。
