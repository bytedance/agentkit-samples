# S04 v2 部署、验收和清理

从仓库根目录运行命令。本预览仅适用于 `cn-beijing` 的非生产 AgentKit 账号。使用 Python 3.12，允许工具下载和云端构建。Terraform 固定安装 1.11.4，VolcengineCC 固定为官方 Registry `0.0.84`；锁定 `hashicorp/external` 为 `2.3.5`。

## 部署入参

| 必要输入 | 在哪里填写 | 缺省行为 |
|---|---|---|
| 部署名与账号 | `name` 形如 `s04-team-demo`；私有环境注入 `VOLCENGINE_ACCESS_KEY`、`VOLCENGINE_SECRET_KEY`，临时凭据另带 `VOLCENGINE_SESSION_TOKEN` | 默认北京，凭据自动识别账号；指定预期账号时必须一致 |
| 同一用户池及两名确认用户 | `references.identity` 的三个 UUID；私有环境注入 `S04_LOGIN_A_PASSWORD`、`S04_LOGIN_B_PASSWORD` | 缺项阻断；用户名和本轮 Client Secret 由入口只读取得 |
| 既有 FAQ 语料 | `openviking.collection_id`、`space_id`、`user_id`、`agent_id`、`knowledge_uri` | 缺项阻断；由语料所有者事先导入并核对内容与[合成 FAQ](../runtime/fixtures/faq.json)相符 |
| 固定 KMS 版本 | `openviking.key_secret_name`、`key_version_id` | 缺项阻断；只输入引用，运行身份需有对应 `kms:GetSecretValue` 权限 |
| 网络和会话库 | `references.network.vpc_id`、`subnet_id`、`references.session_store_id` | 默认部署缺项阻断；可先用 `--mode plan` 预览，再在创建授权覆盖时加 `--allow-create-foundation` |
| 云构建及 Runtime 角色 | 可在 `references` 填 `runtime_role`、`registry`、`namespace` | 入口只读发现可用构建流水线；其他依赖按计划决定创建或引用，核对范围后再批准 |
| 创建与清理授权 | [范围授权](../../../docs/development-test-authorization.md)私有文件，或保存计划的精确审批摘要 | 缺少可用的创建授权时停在计划；删除须有对应的运行回执和授权 |

先把[配置示例](../customer-config.example.json)复制到仓库之外，以 `0600` 权限保存并替换占位值。凭据仅通过私有环境注入；配置、State、保存计划、回执和登录凭据都留在私有工作目录。

引用固定版本时，部署身份须获准对该 Secret 执行 `kms:GetSecretValue`。预检在内存中核对版本和直接文本 Key 格式；不会保存密钥值。`S04_OV_KMS_KEY_FORMAT` 表示该版本需要换成兼容引用。

```bash
RUN_DIR="$(mktemp -d "${TMPDIR:-/tmp}/agentkit-s04.XXXXXX")"
CONFIG="$HOME/.agent-infra/s04/config.json"
AUTH="$HOME/.agent-infra/s04/authorization.json"
chmod 600 "$CONFIG"

python3 deploy.py s04 --config "$CONFIG" --run-dir "$RUN_DIR" --mode preflight
python3 deploy.py s04 --config "$CONFIG" --run-dir "$RUN_DIR" --mode plan
# 按计划及授权实际范围确认后执行：
python3 deploy.py s04 --config "$CONFIG" --run-dir "$RUN_DIR" \
  --deployment-authorization "$AUTH" --mode deploy
```

部署使用自动浏览器登录。保存计划不会 Apply；现有网络或会话库缺失的场景须在部署命令显式允许创建。如果预检找不到合格的云构建依赖，参考具体错误并由资源所有者提供合格引用。

检查私有 `delivery-report.json` 和 `delivery-report.v1.json`：验证器应记录 FAQ 答案与 OpenViking 来源、未命中转人工、同一 A 身份在 Writer 和 Reader 上续读、B 身份及匿名请求拒绝、同请求 Trace，以及完整非定向 Plan 的零变更结果。未取得的证据不能判通过。复验沿用原配置和运行目录：

```bash
python3 deploy.py s04 --config "$CONFIG" --run-dir "$RUN_DIR" --mode verify
```

清理先预览，核对保留与删除清单，将预览输出的 `approval_binding` 保存为 `DESTROY_APPROVAL`。执行前会核对所有阶段的删除地址和资源 ID，每个阶段实际执行前还会重查。若发现变化，停止后续删除并保留已完成阶段的回执；重新预览并确认再继续。若已有包含删除权限的有效范围授权，仅在决定执行删除时传入；本轮创建的构建桶默认保留。启用 `--include-dependencies` 时，预览与执行必须都带此选项。

本轮 Client 与依赖它的两个 Runtime 在同一删除计划内。精确读回本轮 Client 返回 `404 NotFound` 即记为查无。

```bash
python3 deploy.py s04 --run-dir "$RUN_DIR" --mode destroy
python3 deploy.py s04 --run-dir "$RUN_DIR" --mode destroy \
  --yes --plan-approval "$DESTROY_APPROVAL"
```

核对销毁回执与独立读回；引用的 OpenViking、Secret 和 UserPool 保留。若仍有平台托管网卡或自动安全组占用子网/VPC，保持未清理结论，查明实际释放后生成新计划。失败计划不可重放。
