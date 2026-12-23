# 命令速查（byted-supabase-cli）

本 Skill 通过 `byted-supabase-cli` 执行操作。下表按用户场景列出当前命令、关键参数和作用范围；完整参数以对应命令的 `--help` 为准。

## 目录

- [鉴权](#鉴权优先-cli-配置--登录)
- [目标定位规则](#目标定位规则)
- [工作区与分支动作](#工作区与分支动作)
- [算力配置与运行分支规格](#算力配置与运行分支规格)
- [Sandbox](#sandbox隔离执行)
- [数据库动作](#数据库动作)
- [Edge Functions](#edge-functions-动作)
- [Storage](#storage-动作)
- [Pages](#pages-动作)

## 鉴权（优先 CLI 配置 / 登录）

| 场景 | 命令 / 配置 | 说明 |
| --- | --- | --- |
| 火山账号登录 | `byted-supabase-cli login --region <region>` | OAuth 登录；地域使用用户选择的值，不自动替用户决定 |
| 配置 AK/SK | `byted-supabase-cli configure set --access-key <AK> --secret-key <SK>` | 保存到 `~/.volcengine/config.json`，凭据不回显或写入仓库 |
| 查询 / 切换 profile | `byted-supabase-cli configure list`；`configure get`；`configure profile <name>` | 复用已有配置，管理命令也可用全局 `--profile <name>` |
| Headless / CI 凭据 | `VOLCENGINE_ACCESS_KEY`、`VOLCENGINE_SECRET_KEY`、可选 `VOLCENGINE_SESSION_TOKEN` | 环境变量方式，不把凭据作为示例实值 |
| 已登录时使用 PAT | 设置 `SUPABASE_PAT=<pat>` | PAT 以 `sbp_` 开头；只替换分支数据面凭据，不替代管理 API 鉴权 |
| 只有分支 URL 和 PAT | `byted-supabase-cli link --supabase-url <url> --personal-access-token <pat>` | 分支 URL 模式；不能使用 workspace 管理命令 |
| 选择 API 地域 | 全局 `--region <region>`，或 `VOLCENGINE_REGION` / profile | 后续 API 的地域可从配置解析；不确定参数时先执行对应 `--help` |

在线参考：[新功能发布记录](https://www.volcengine.com/docs/87275/2105759?lang=zh)、[API 列表](https://www.volcengine.com/docs/87275/2105871?lang=zh)。

## 目标定位规则

| 目标 / 参数 | 使用方式 | 规则 |
| --- | --- | --- |
| Workspace | `--workspace-id <workspace-id>`，别名 `--project-ref` | 当前算力命令必须明确 workspace；两种标志一起传时必须相同 |
| 分支 | `--branch-id <branch-id>` | 普通数据面命令可解析默认分支；`branches compute ... get/resize` 必须明确传入，不隐式选默认分支 |
| 初始配置 | `projects settings default-compute ... get/set` | 只操作 workspace 默认/初始值，不接受 branch / compute 选择参数 |
| 分支运行规格 | `branches compute supabase/database get/resize` | 每种服务只有一个 compute，CLI 内部解析 ID；缺失或多个匹配直接报错 |
| 绑定数据面目标 | `byted-supabase-cli link --workspace-id <workspace-id> --region <region>` | 数据面命令可使用已 link 目标；显式 workspace 仍优先，冲突参数遵循各命令校验 |
| 管理 API 输出 | `-o json` | 便于读取结构化结果；算力输出由统一编码器处理 |
| 确认写操作 | `--yes` | 非交互的 set/resize 等写操作需要确认；破坏性动作核对目标和影响 |
| 列表分页 | `--limit 10 --offset <offset>` | projects list、branches list、projects operations 默认页大小 10，范围 1–100；projects/branches list 可用 `--limit 0` 取全量 |
| 其他列表 | endpoints list、functions list、storage buckets list | 这些命令不使用上面的分页参数 |

## 工作区与分支动作

### Workspace 操作

| 用户场景 | 当前 CLI 命令 | 行为 / 关键参数 |
| --- | --- | --- |
| 列出 workspace | `byted-supabase-cli projects list --limit 10 --offset 0 -o json` | 可分页；不带 workspace-id 时不是单项目详情 |
| 查询 workspace 详情 | `byted-supabase-cli projects list --workspace-id <ws> --detail -o json` | 显式传入 workspace ID 即查询单条详情，`--detail` 可选。算力字段表示默认配置 |
| 查询项目概览 | `byted-supabase-cli projects overview --workspace-id <ws> -o json` | 当前实现同样查询项目详情 |
| 创建 workspace | `byted-supabase-cli projects create <name> --suspend-timeout-seconds <秒> [--volc-project-name <project>] -o json` | 先展示计费链接，再执行。未指定休眠时间时传 `3600`。创建成功后转述 `BillingNotice`，如有 `AutoSuspendBillingNotice` 也一并转述 |
| 修改名称 | `byted-supabase-cli projects settings rename --workspace-id <ws> --name <name> --yes` | 使用 settings 下的 rename，不使用旧的 projects rename 位置参数形式 |
| 修改历史保留时间 | `byted-supabase-cli projects settings retention --workspace-id <ws> --history-retention-hours <hours> --yes` | Workspace 配置 |
| 设置删除保护 | `byted-supabase-cli projects settings deletion-protection --workspace-id <ws> --enable --yes` | 关闭使用 `--disable` |
| 修改网络配置 | `byted-supabase-cli projects settings network --workspace-id <ws> --vpc-id <vpc> --subnet-id <subnet> [--branch-id <br>] [--internet-protocol IPv4]` | 网络协议可为 IPv4 或 DualStack，先核对网络目标 |
| 修改私有 DNS | `byted-supabase-cli projects settings private-dns --workspace-id <ws> --enabled=<true或false>` | 配置私有 DNS 可见性 |
| 添加标签 | `byted-supabase-cli projects create-tags --workspace-id <ws> --tag <key=value>` | `--tag` 可重复；按实际提示确认 |
| 删除标签 | `byted-supabase-cli projects delete-tags --workspace-id <ws> --key <key>` | 支持多个 tag key |
| 立即休眠 | `byted-supabase-cli projects sleep --workspace-id <ws> --yes` | SuspendWorkspace；别名 suspend；不修改 CU 范围 |
| 唤醒 workspace | `byted-supabase-cli projects wake --workspace-id <ws> --yes` | 必要时查询 endpoint 并访问 Supabase，触发唤醒 |
| 停止整个 workspace | `byted-supabase-cli projects stop --workspace-id <ws> --yes` | 所有分支业务停止，不会靠业务流量恢复；先复述影响并取得明确确认 |
| 恢复整个 workspace | `byted-supabase-cli projects start --workspace-id <ws> --yes` | StartWorkspace；不是分支重启或普通休眠唤醒 |
| 删除 workspace | `byted-supabase-cli projects delete --workspace-id <ws> --yes` | 不可逆资源删除；核对目标和确认 |
| 查询访问端点 | `byted-supabase-cli endpoints list --workspace-id <ws> [--branch-id <br>] -o json` | 返回所选分支的地址 |
| 查询连接串 | `byted-supabase-cli db connection-string --workspace-id <ws> [--branch-id <br>]` | PostgreSQL 连接信息 |
| 查询 API Keys | `byted-supabase-cli projects api-keys --workspace-id <ws> [--branch-id <br>] -o json` | 不将服务端密钥提供给前端 |
| 查询操作记录 | `byted-supabase-cli projects operations --workspace-id <ws> --limit 10 --offset 0 -o json` | 可按 branch/compute/action/status 过滤，完整参数见 --help |

### Branch 操作

| 用户场景 | 当前 CLI 命令 | 行为 / 关键参数 |
| --- | --- | --- |
| 列出分支 | `byted-supabase-cli branches list --workspace-id <ws> --limit 10 --offset 0 -o json` | 可用 `--search`、`--parent-id`；`--limit 0` 取全量 |
| 查询分支详情 | `byted-supabase-cli branches get <br> --workspace-id <ws> -o json` | 分支状态和元数据 |
| 查询默认分支 | `byted-supabase-cli branches get-default --workspace-id <ws> -o json` | 从分支列表选择 Default=true |
| 设置默认分支 | `byted-supabase-cli branches set-default <br> --workspace-id <ws> --yes` | 影响普通命令省略 branch-id 时的目标，不修改 CU |
| 创建分支 | `byted-supabase-cli branches create <name> --workspace-id <ws> [--parent-id <br>] [--parent-time <RFC3339>]` | 不提供创建时的 min-cu/max-cu 标志 |
| 修改分支名称 | `byted-supabase-cli branches update <br> --workspace-id <ws> --name <name>` | 只修改分支元数据 |
| 重启整个分支 | `byted-supabase-cli branches restart <br> --workspace-id <ws> --yes` | Supabase 和 Database 都会重启，没有 compute 选择参数 |
| 查询恢复窗口 | `byted-supabase-cli branches restore-window <br> --workspace-id <ws>` | 查询可恢复时间范围 |
| 查询可恢复分支 | `byted-supabase-cli branches restorable --workspace-id <ws> --restore-time <RFC3339>` | 可选 search 和分页 |
| 恢复分支 | `byted-supabase-cli branches restore <br> --workspace-id <ws> --restore-time <RFC3339> [--source-branch-id <br>]` | 数据恢复动作，不是 CU 调整 |
| 修改 Studio 登录信息 | `byted-supabase-cli branches update-studio-login <br> --workspace-id <ws> --username <name> --password <password>` | 凭据不回显、不写入日志或仓库 |
| 删除分支 | `byted-supabase-cli branches delete <br> --workspace-id <ws> --yes` | 核对分支和删除影响 |

### 创建时的自动休眠超时

- Skill 创建 workspace 时显式传入 `--suspend-timeout-seconds`。用户未指定时传 `3600`（空闲 1 小时后休眠，再次访问时自动唤醒）。传 `-1` 关闭自动休眠，或传 `300`–`604800` 秒（5 分钟–7 天）指定空闲超时。
- 直接使用 CLI 并省略该参数时，CLI 仅为个人版或企业版 Agent Plan 的 Small / Medium 套餐传入 `3600` 秒。普通项目、Agent Plan Large / Max 或套餐规格查询失败时，由平台决定休眠超时。

### Agent Plan 创建参数

| 场景 | 命令 / 参数 | 规则 |
| --- | --- | --- |
| 普通用户创建 | `projects create <name> --suspend-timeout-seconds <秒>` | 不主动建议或启用 Agent Plan |
| 个人 Agent Plan | `projects create <name> --is-agent-plan --suspend-timeout-seconds <秒>` | 仅在用户明确要求渠道场景时使用 |
| 企业 Agent Plan | `projects create <name> --agent-plan-seat-id <seat-id> --suspend-timeout-seconds <秒>` | 自动隐含 is-agent-plan=true |
| 创建后核对 | `projects list --workspace-id <ws> --detail -o json` | 读取 is_agent_plan/is_agent_plan_instance/agent_plan_seat_id；只能在创建时设置 |
| 已删除参数 | 无当前命令 | 不使用 --agent-plan-api-key、ARK_AGENT_PLAN_API_KEY 或已删除的输出字段 |

## 算力配置与运行分支规格

### 设置与查询命令

| 用户场景 | 当前 CLI 命令 | 主要 OpenAPI | 实际对象 |
| --- | --- | --- | --- |
| 查询 Supabase 默认/初始配置 | `byted-supabase-cli projects settings default-compute supabase get --workspace-id <ws> -o json` | DescribeWorkspaceDetail | 仅输出 Workspace.BaasComputeSettings 对象 |
| 设置 Supabase 默认/初始配置 | `byted-supabase-cli projects settings default-compute supabase set --workspace-id <ws> --min-cu <min> --max-cu <max> --yes -o json` | ModifyComputeSettings | 返回 ModifyComputeSettings 的 Result；只改 workspace 默认值，不调整已有分支 |
| 查询 Database 默认/初始配置 | `byted-supabase-cli projects settings default-compute database get --workspace-id <ws> -o json` | DescribeWorkspaceDetail | 仅输出 Workspace.ComputeSettings 对象 |
| 设置 Database 默认/初始配置 | `byted-supabase-cli projects settings default-compute database set --workspace-id <ws> --min-cu <min> --max-cu <max> --yes -o json` | ModifyComputeSettings | 返回 ModifyComputeSettings 的 Result；同一 Supabase workspace 所关联的 Database 服务默认配置 |
| 查询分支 Supabase 算力 | `byted-supabase-cli branches compute supabase get --workspace-id <ws> --branch-id <br> -o json` | DescribeComputes（唯一查询接口） | 所选分支唯一的 Supabase compute |
| 调整分支 Supabase 算力 | `byted-supabase-cli branches compute supabase resize --workspace-id <ws> --branch-id <br> --min-cu <min> --max-cu <max> --yes -o json` | ModifyComputeSpec；另用 get 查询 | 所选分支的 Supabase 服务 compute |
| 查询分支 Database 算力 | `byted-supabase-cli branches compute database get --workspace-id <ws> --branch-id <br> -o json` | DescribeComputes（唯一查询接口） | 所选分支唯一的数据库 compute |
| 调整分支 Database 算力 | `byted-supabase-cli branches compute database resize --workspace-id <ws> --branch-id <br> --min-cu <min> --max-cu <max> --yes -o json` | ModifyComputeSpec；另用 get 查询 | 所选分支的数据库 compute |
| 预览默认或分支修改 | 对上面的 `set/resize` 使用 `--dry-run` | 只读解析目标 | 仍须传两项 CU，可以省略 `--yes`。Preview 的 before/requested 展示当前值和请求值 |
| 修改默认自动休眠时间 | `byted-supabase-cli projects settings default-compute supabase set --workspace-id <ws> --min-cu <min> --max-cu <max> --suspend-timeout-seconds <seconds> --yes` | ModifyComputeSettings | 提交 Supabase 默认 CU 和休眠配置。只调整休眠时，沿用同一服务 `get` 返回的 CU |
| 核对两组默认值 | `byted-supabase-cli projects list --workspace-id <ws> --detail -o json` | DescribeWorkspaceDetail | 明确的 supabase_default_compute_settings、database_default_compute_settings |

### 参数、结果与行为规则

| 项目 | 规则 |
| --- | --- |
| 默认与运行规格 | 默认配置属于 workspace，不接收 branch；运行规格必须明确 workspace + branch + 服务 |
| 服务和 ComputeId | 当前产品每个分支每种服务只有一个 compute；ID 内部解析。缺失或多个匹配直接报错，没有 --compute-id 输入 |
| get 的接口 | 默认 get 调用 DescribeWorkspaceDetail 并输出对应服务的配置对象；分支 get 只调用 DescribeComputes，校验唯一服务 compute 后原样返回官方 response（Computes、Total）；不额外调用 DescribeComputeDetail |
| resize 的 payload | ProjectName 从 workspace detail 获取，携带 WorkspaceId、解析出的 ComputeId、两个 CU 参数；保留 ProjectName，不由用户猜测 ID |
| CU 合法值 | 0.25、0.5 或 1–32 的整数；Supabase min 至少 0.5，Database 至少 0.25；max 不小于 min 且最多为 min 的 8 倍 |
| 休眠时间 | Supabase 默认 `set` 可传 `-1` 关闭自动休眠，或传 `300`–`604800` 秒设置空闲时长。CLI 也接受并发送显式的 `0`。仅修改 CU 时省略该参数。Database 默认 `set` 也接受该参数，服务端可按权限拒绝。分支 `resize` 无此参数 |
| 修改后核验 | set/resize 不自动回查，输出对应修改接口的 Result。修改后另用同一目标 get：初始配置读取 DescribeWorkspaceDetail，分支规格读取 DescribeComputes；核对范围及服务状态。不能用 projects list 的默认值验证分支扩容 |
| 查询输出 | 默认 get 直接输出目标服务配置对象，CU 字段位于 JSON 顶层；分支 get 保留 DescribeComputes 响应结构 |
| 写操作输出 | set 输出 ModifyComputeSettings 的 Result（WorkspaceId、Workspace），resize 输出 ModifyComputeSpec 的 Result（WorkspaceId、ComputeId、Compute）。嵌套资源沿用官方 SDK 模型，资源为 null 时在 JSON 中保留 null。外层请求元数据留在 SDK 层 |
| 预览输出 | 仅 --dry-run 返回本地 Preview，包含 scope、目标、API、before/requested、dry_run=true；不调用修改接口 |
| 异步修改 | 官方修改接口成功不等于扩缩容完成；用 get 确认范围生效、服务恢复 Active。未生效时继续只读查询，不盲目重复写入 |
| 修改响应中的资源 ID | Database 修改响应的内层 Compute.WorkspaceId/BranchId 可能不同于输入的 Supabase 范围；CLI 保留内外层资源 ID；用原 WorkspaceId + BranchId + Database get 核对同一 ComputeId 和 CU |
| JSON 缺失配置 | 两个 Go 配置字段均为指针，API 未返回时保留 nil；查询该服务明确报错，不使用另一组配置代替 |
| 整分支重启 | branches restart 同时重启 Supabase 和 Database，不调整 CU；不使用 stop/start 模拟普通重启 |
| 已删除入口 | projects defaults compute、projects settings compute、顶层 computes、服务级 list/restart、通用 CU 别名均已删除，不作为可执行示例 |

## Sandbox（隔离执行）

| 用户场景 | 当前 CLI 命令 | 规则 |
| --- | --- | --- |
| 列出模板 | `byted-supabase-cli templates list --workspace-id <ws> --branch-id <br> -o json` | 使用返回的平台模板 |
| 创建 Sandbox | `byted-supabase-cli sandbox create --workspace-id <ws> --branch-id <br> --template-name <template> --detach -o json` | 生命周期最长 24 小时 |
| 连接 Sandbox | `byted-supabase-cli sandbox connect --help` | 按实际参数连接已创建的 sandbox |
| 执行命令 | `byted-supabase-cli sandbox exec --help` | 核对 sandbox 目标、命令与执行结果 |
| 回收 Sandbox | `byted-supabase-cli sandbox kill --help` | 执行结束后回收；完整用法见 sandbox-guide |
| 暂停 / 恢复 | 无 | 不支持 sandbox pause/resume |
| 创建 / 上传自定义模板 | 无对应 CLI / SDK 能力 | 额外依赖在 Sandbox 运行期间安装 |
| 持久化数据 | Storage 或其他外部持久化介质 | Sandbox 到期或回收后必须重新创建并恢复数据 |

## 数据库动作

| 用户场景 | 当前 CLI 命令 | 说明 |
| --- | --- | --- |
| 执行 SQL | `byted-supabase-cli db query "<sql>" --workspace-id <ws> [--branch-id <br>]` | 数据面查询；按所选分支执行 |
| 执行 SQL 文件 | `byted-supabase-cli db query -f change.sql --workspace-id <ws> [--branch-id <br>]` | 可以应用即时 schema 变更 |
| 输出格式 | `db query ... -o json` | 默认 JSON；SQL 查询还支持 table/csv 格式 |
| 生成类型 | `byted-supabase-cli gen types --lang typescript --workspace-id <ws> [-s public]` | --lang 还支持 go/swift，输出可重定向到类型文件 |
| 查看用户表 | `byted-supabase-cli db query "SELECT table_schema, table_name FROM information_schema.tables WHERE table_schema NOT IN ('pg_catalog','information_schema') ORDER BY 1,2;" --workspace-id <ws>` | 或使用 inspect db table-stats |
| 查看已安装扩展 | `byted-supabase-cli db query "SELECT name, default_version, installed_version FROM pg_available_extensions WHERE installed_version IS NOT NULL ORDER BY name;" --workspace-id <ws>` | SQL 等价实现 |
| 查看迁移历史 | `byted-supabase-cli db query "SELECT version, name FROM supabase_migrations.schema_migrations ORDER BY version;" --workspace-id <ws>` | 仅在迁移历史表已存在时使用 |
| 声明式 Schema 管理 | `byted-supabase-cli db schema declarative --help` | 维护期望 schema 文件，由 CLI 计算并应用差异 |
| 安全 / 性能建议 | `byted-supabase-cli db advisors --workspace-id <ws>` | 修改 schema 后按需要巡检 |
| 数据库统计 / 排障 | `byted-supabase-cli inspect db <subcmd> --workspace-id <ws>` | 例如 table-stats、index-stats、bloat、long-running-queries |

## Edge Functions 动作

| 用户场景 | 当前 CLI 命令 | 说明 |
| --- | --- | --- |
| 列出函数 | `byted-supabase-cli functions list --workspace-id <ws> [--branch-id <br>] -o json` | 所选分支的函数 |
| 新建本地函数 | `byted-supabase-cli functions new <name>` | 生成 supabase/functions/<name>，随后编辑源码 |
| 部署函数 | `byted-supabase-cli functions deploy <name> --workspace-id <ws> [--branch-id <br>]` | 从本地函数目录部署，不使用单文件/内联代码 |
| 下载函数源码 | `byted-supabase-cli functions download <name> --workspace-id <ws>` | 下载到本地 |
| 删除函数 | `byted-supabase-cli functions delete <name> --workspace-id <ws>` | 只删除远端资源，不自动移除本地目录 |

| 部署参数 | 说明 |
| --- | --- |
| --no-verify-jwt | 允许公开访问，例如 Webhook；按实际业务选择 |
| --runtime | auto、deno、native-node20/v1、python3.9、python3.10、python3.12，完整值以 --help 为准 |
| --import-map | 指定依赖导入映射文件 |

## Storage 动作

| 用户场景 | 当前 CLI 命令 | 参数 / 说明 |
| --- | --- | --- |
| 列出 bucket | `byted-supabase-cli storage buckets list --workspace-id <ws> -o json` | 所选分支 |
| 查询 bucket 配置 | `byted-supabase-cli storage buckets get <id> --workspace-id <ws> -o json` | 按 bucket 查询 |
| 创建 bucket | `byted-supabase-cli storage buckets create <id> --workspace-id <ws> [--public] [--file-size-limit <bytes>] [--allowed-mime-type <mime>]` | 可限制大小和 MIME |
| 修改 bucket | `byted-supabase-cli storage buckets update <id> --workspace-id <ws> [--public\|--private]` | public/private 二选一；可修改大小、MIME 等配置，见 --help |
| 删除 bucket | `byted-supabase-cli storage buckets delete <id> --workspace-id <ws>` | 核对删除目标 |
| 列出对象 | `byted-supabase-cli storage ls <path> --workspace-id <ws> [-r]` | 对象路径形如 ss:///bucket/path |
| 上传 / 下载 / 复制 | `byted-supabase-cli storage cp <src> <dst> --workspace-id <ws> [-r]` | src/dst 按本地路径或 Storage 路径指定 |
| 移动对象 | `byted-supabase-cli storage mv <src> <dst> --workspace-id <ws> [-r]` | 核对源和目标 |
| 删除对象 | `byted-supabase-cli storage rm <file> ... --workspace-id <ws> [-r]` | 核对对象范围，不误删目录 |

---

## Pages 动作

> IGA Pages 静态站点托管。**项目 / 上传 / 部署是账号级**（不绑 workspace）；**env-vars / binding / bind / unbind / sync 是 branch 级**（用 `--workspace-id`(别名 `--project-ref`) + `--branch-id` 定位，`--branch-id` 不传落到默认分支，`--workspace-id` 不传走已 link 的项目）。供应商目前仅 `upload_v2`。

| 动作 | CLI 命令 |
|---|---|
| 列出 Pages 项目 | `byted-supabase-cli pages list -o json`（过滤 `--name` / `--workspace-id` / `--branch-id`；分页 `--limit`(1-100，缺省 10) / `--offset`，`--offset` 须为 `--limit` 整数倍） |
| 上传站点产物 | `byted-supabase-cli pages upload <file>`（构建好的静态站点归档；返回 `ProjectDeployResourceID`，供 create / deploy 引用） |
| 创建 Pages 项目 | `byted-supabase-cli pages create <name> --resource-id <id>`（`--scope domestic`(默认)`/overseas/global`；`--provider upload_v2`(默认)；可选构建参数 `--framework` / `--root-dir` / `--output-dir` / `--build-cmd` / `--install-cmd` / `--nodejs-version`；`--no-deploy` 只建项目不发首个部署，但 `upload_v2` 仍需 `--resource-id`） |
| 发新部署 | `byted-supabase-cli pages deploy <pages-project-id> --resource-id <id>` |
| 部署历史 | `byted-supabase-cli pages deploy list <pages-project-id> -o json`（分页 `--limit`(1-100，缺省 10) / `--offset`） |
| 查看可注入的环境变量 | `byted-supabase-cli pages env-vars --workspace-id ws-... [--branch-id br-...]`（默认掩码，`--show-values` 显明文） |
| 查看分支绑定 + 取**预览域名** | `byted-supabase-cli pages binding --workspace-id ws-... [--branch-id br-...] -o json`（返回 `Binding`=绑定的 Pages 项目 + 已注入的 env 变量名；`PagesProject`=项目状态 / 最新部署 / **短效预览域名 `PreviewDomain`**） |
| 绑定 Pages 到分支（**接 Supabase 必做**） | `byted-supabase-cli pages bind <pages-project-id> --workspace-id ws-... [--branch-id br-...] [--framework-prefix NEXT_PUBLIC_] [--custom-prefix <p>]` |
| 解除绑定 | `byted-supabase-cli pages unbind --workspace-id ws-... [--branch-id br-...]` |
| 同步分支环境变量到已绑定的 Pages | `byted-supabase-cli pages sync --workspace-id ws-... [--branch-id br-...]`（未绑定会报错，先 `pages bind`） |
| 一键新建并部署 | `byted-supabase-cli pages fast create <name> --file-path <frontend> [--functions-init <backend>] [--migrations-init <sql-dir>]` |

### Pages 集成与返回值规则

| 场景 / 参数 | 执行规则 |
| --- | --- |
| 已有 Supabase 后端的标准链路 | pages upload → pages create --no-deploy → pages bind 到已有分支 → pages deploy；不新建 workspace |
| 必须绑定后端 | 前端需要 Supabase 时，在首次 deploy 前执行 pages bind，建立分支关联并注入环境变量 |
| --framework-prefix | 浏览器端环境变量前缀，例如 Next.js 的 NEXT_PUBLIC_、Vite 的 VITE_ |
| --custom-prefix | Pages 项目已绑定其他 Supabase 分支时，用于区分新绑定的变量名 |
| 获取可访问地址 | deploy 后执行 pages binding，读取 PagesProject.PreviewDomain；deploy 本身不返回访问 URL |
| 预览地址有效期 | 返回带 iga_token/iga_time 的短效一次性链接，拿到后及时使用；需要新地址时重新执行 binding，不缓存复用 |
| 列表里的基础域名 | pages list / deploy list 的不带 token PreviewDomain 不是可直接使用的预览链接 |
| 同步环境变量 | 已绑定后使用 pages sync；未绑定先执行 bind |

### 🚀 一键创建：`pages fast create`

Pages 部署有两种方式，请先根据是否已有 Supabase workspace 选择：

| 场景 | 推荐方式 | 是否新建 workspace |
| --- | --- | --- |
| 还没有 Supabase workspace，希望前端、数据库初始化和 Edge Functions 一次完成 | `pages fast create` | 是 |
| 已有 workspace / branch，只想把前端部署到现有后端 | `pages upload` → `pages create` → `pages bind` → `pages deploy` | 否 |

#### 方式一：一键创建新 workspace 并部署

适用于从零开始的项目。`pages fast create` 会固定新建一个 Supabase workspace，不能复用已有 workspace，也不接受 `--workspace-id`。

```bash
byted-supabase-cli pages fast create <project-name> \
  --file-path <前端目录或 zip> \
  [--volc-project-name <Volcengine ProjectName>] \
  [--migrations-init <SQL 目录>] \
  [--functions-init <backend 根目录>] \
  [--framework-prefix NEXT_PUBLIC_] \
  [--custom-prefix <p>]
```

完整流程会**阻塞到部署成功**：

```text
新建 Supabase workspace
→ 等待 workspace Running、默认 branch Ready
→ 获取该 branch 的 Service Role Key
→ 可选执行 migrations-init 下的 SQL
→ 可选部署 functions-init 下的 Edge Functions
→ 上传前端资源
→ 创建 Pages project
→ bind 到新 branch
→ 创建 deployment
→ 等待 DeploySuccess
→ 获取 PreviewDomain
```

| fast create 参数 / 行为 | 说明 |
| --- | --- |
| --file-path | 前端目录或 zip，目录会自动打包 |
| --volc-project-name | 可选新 workspace 所属 Volcengine ProjectName |
| --migrations-init | 按文件名顺序执行目录下 .sql，跳过隐藏文件和空文件 |
| --functions-init | 从 backend/functions/<slug> 部署各函数；参数传 backend 根目录 |
| --framework-prefix / --custom-prefix | 环境变量注入前缀，语义见上表 |
| 是否复用 workspace | 固定新建，不接受已有 workspace-id |
| 目录约定 | frontend/、backend/functions/<slug>/、migrations/ 分别用于前端、函数和 SQL |
| 执行时间和诊断 ID | 创建与部署可能耗时数分钟；保留输出的资源 ID，以便失败后接续 |

#### 方式二：部署到已有 workspace

如果已有 Supabase workspace / branch，只想部署前端，**不要使用 `pages fast create`**。请使用下面的原子流程：

```bash
# 1. 先在 Manager tree 选择已有 workspace
byted-supabase-cli link \
  --workspace-id <workspace-id> \
  --region <region> \
  --yes

# 2. 上传前端资源；返回 ProjectDeployResourceID
byted-supabase-cli pages upload <frontend-directory-or-zip> \
  --region <region>

# 3. 创建 Pages project，但暂不部署
byted-supabase-cli pages create <pages-project-name> \
  --resource-id <project-deploy-resource-id> \
  --no-deploy \
  --region <region>

# 4. 必须绑定到目标 branch
byted-supabase-cli pages bind <pages-project-id> \
  --workspace-id <workspace-id> \
  --branch-id <branch-id> \
  --framework-prefix <NEXT_PUBLIC_|VITE_> \
  --region <region>

# 5. 发起部署
byted-supabase-cli pages deploy <pages-project-id> \
  --resource-id <project-deploy-resource-id> \
  --region <region>

# 6. 查询部署直到 DeploySuccess
byted-supabase-cli pages deploy list <pages-project-id> \
  --limit 10 \
  --offset 0 \
  --region <region>

# 7. 部署成功后获取可访问的短效 PreviewDomain
byted-supabase-cli pages binding \
  --workspace-id <workspace-id> \
  --branch-id <branch-id> \
  -o json \
  --region <region>
```

| 已有 workspace 部署规则 | 说明 |
| --- | --- |
| Workspace 创建 | 不创建新的 Supabase workspace |
| 后端绑定 | 首次 deploy 前必须 bind，建立关联并注入该分支变量 |
| Migration / Functions | 前端部署流程不自动执行已有后端的 migration 或函数部署 |
| 环境变量更新 | 使用 pages sync 重推已绑定分支的环境变量 |
| 后端已经存在 | 使用上面的原子命令链，不使用固定新建 workspace 的 fast create |

#### 🎬 开箱即用的官方演示应用（filebox / 资料盒子）

官方提供一个 **Next.js + Supabase** 的「资料盒子」demo（上传 / 共享 / AI 问答，用到 Auth + Postgres + Storage + Edge Functions + AI-Gateway），可从 CDN 下载后一键拉起完整应用：

| 演示应用资源 | 内容 |
| --- | --- |
| 下载地址 | `https://lf3-static.bytednsdoc.com/obj/eden-cn/whkph/ljhwZthlaukjlkulzlp/nextjs-supabase-filebox.zip` |
| 解压目录 | nextjs-supabase-filebox/ |
| 前端 | frontend/，Next.js |
| 后端函数 | backend/functions/processing-worker/ |
| SQL 初始化 | migrations/ 下的 .sql 文件 |

```bash
# 1. 下载并解压 demo
curl -fsSL https://lf3-static.bytednsdoc.com/obj/eden-cn/whkph/ljhwZthlaukjlkulzlp/nextjs-supabase-filebox.zip -o filebox.zip && unzip -q filebox.zip
# 2. 一键部署：前端 + 新建 Supabase + 跑 migration + 部署 Edge Function + 绑定 + 部署
byted-supabase-cli pages fast create my-filebox \
  --file-path nextjs-supabase-filebox/frontend \
  --functions-init nextjs-supabase-filebox/backend \
  --migrations-init nextjs-supabase-filebox/migrations \
  --framework-prefix NEXT_PUBLIC_
```

> ⚠️ demo 内的迁移目录是 **`migrations/`（复数）**，按上面实际路径传 `--migrations-init`；`--framework-prefix NEXT_PUBLIC_` 是因为它是 Next.js 项目。该 demo 会**新建一个全新的 Supabase workspace**（fast create 的固定行为）。
