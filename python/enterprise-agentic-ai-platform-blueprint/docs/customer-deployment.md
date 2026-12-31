# 部署、验收与清理

## 准备

- 在目标账号和地域开通 AgentKit、镜像仓库、对象存储和云构建服务，并核对配额。优先使用非生产账号；默认地域为 `cn-beijing`。
- 使用 Python 3.12 或更高版本。入口安装并校验指定的 Terraform、官方 `volcenginecc` Provider 和 AgentKit CLI，无需本机 Docker 参与云构建。
- 由获准的执行环境私有注入 `VOLCENGINE_ACCESS_KEY`、`VOLCENGINE_SECRET_KEY`，临时凭据另加 `VOLCENGINE_SESSION_TOKEN`。不要把值写到仓库、命令行、配置样例或报告。
- 目标账号须先开通方舟模型。首次运行时，Terraform 创建未指定引用的资源。新建供应商时，入口在非生产范围授权后取得目标模型的临时 Key，有效期不超过两小时且受授权剩余时间限制。按运行目录 `model-dependencies/references.json` 的到期时间完成业务复验；入口不会自动续期。Key 可能出现在私有 Terraform 计划和 State。把运行目录保存在受控执行环境中，限制访问，不上传计划或 State。

如需引用已有资源，预检与部署传同一组参数：`--gateway-id`（不传 `--model-provider-id` 时只新建供应商）、`--role-name`、`--registry`（未指定 `--namespace` 时新建命名空间）、`--tos-bucket`（桶名）、`--cp-workspace-id`（未指定 `--cp-pipeline-id` 时新建流水线）。指定供应商、命名空间或流水线时必须同时指定各自父级。引用不存在、不可用或无权查看时会阻断。预检草稿确认后，变更引用须重新预检和确认授权。续跑沿用原私有运行目录；要验证全新资源，请使用新目录且不传资源引用。

## 预检与部署

以下示例以 S01 为例。S02 将 `CASE` 设为 `s02`，并选择独立运行目录。

```bash
CASE=s01
REGION=cn-beijing
RUN_DIR="$HOME/.local/share/agent-infra-review/$CASE"
mkdir -p -m 700 "$RUN_DIR"
python3 deploy.py "$CASE" --dependencies
python3 deploy.py "$CASE" --doctor --region "$REGION"
python3 deploy.py "$CASE" --mode preflight --region "$REGION" --run-dir "$RUN_DIR"
```

根据预检复核账号、所有权及创建范围。草稿只列后续预计的 Terraform 地址，实际资源和计划会在 Apply 前逐阶段复核。把 `SCOPE_DRAFT` 指向预检输出的草稿路径，按[客户范围授权文件](development-test-authorization.md#客户范围授权文件)确认限额，再关闭标准输入部署：

```bash
APPROVED_SCOPE="$RUN_DIR/authorization.json"
python3 deploy.py "$CASE" --confirm-scope "$SCOPE_DRAFT" \
  --confirmed-by "$SCOPE_CONFIRMER" --out "$APPROVED_SCOPE"
python3 deploy.py "$CASE" --mode deploy --region "$REGION" \
  --run-dir "$RUN_DIR" --deployment-authorization "$APPROVED_SCOPE" \
  --require-trace </dev/null
```

`SCOPE_CONFIRMER` 填实际确认人。`APPROVED_SCOPE` 是脚本生成的仓库外私有授权文件，默认不包含删除许可。默认 S02 使用仓库自带订单 Demo，无需提供外部镜像、源码或原服务地址。

S01 和 S02 默认 Demo 云构建后，在 CR 校验准确标签、构建摘要和 `linux/amd64`，核对 Runtime 保存计划引用同一标签，再由 Terraform 创建 AgentKit Runtime。交付入口不以 veFaaS 镜像配置读回作为 Apply 前置条件。

## 确认交付

读取运行目录内的 `deployment.json` 和 `delivery-report.v1.json`。运行 `--mode verify` 并指定原地域、原运行目录，核对授权调用成功、同入口匿名调用被拒绝，以及 Trace 与调用对应。超时或 5xx 不能算拒绝通过。S01、S02 的场景级成功标志分别见[新建指南](../samples/launch-new-basic/docs/user-guide.md)和[订单 Demo 指南](../samples/launch-existing-basic/docs/user-guide.md)。

若本轮创建的路由凭据到期或读回回执不完整，部署和复验会阻断。保留原运行目录和创建证据，核对资源状态后处理；入口不会把该路由改成借用，也不会替换其 Key。

## 清理

先在原地域和运行目录执行 `--mode destroy`，不附删除授权，审阅生成的保存计划和资源所有权。已引用的模型路由、角色及构建资源应留存。只有对本次创建的资源具备删除授权时才执行清理。结束后核对 `destroy-receipt.json` 与独立读回结果；若仍有残留或读回不完整，保留私有运行目录，按未关闭处理。

S01、S02 的共享依赖默认保留。确认没有其他使用方后，预览和执行时均可加 `--include-dependencies` 纳入本轮创建且获准删除的共享依赖。S02 需要原运行目录和匹配的创建回执，先清理 Runtime 等主根资源并读回，再清理构建和模型依赖。借用资源保留；构建历史和 TOS 源码对象不单独清除。S02 的非生产测试确认构建资源查无，首次构建根销毁仍出现 Provider 未退出。遇到这种情况，保留原回执，独立核对云端资源后生成新计划，避免重放旧计划。完整空账号清理验收尚未通过。

如果部署在创建依赖后、写入 `profile.json` 前停止，仍可在原账号、地域和运行目录执行 `--mode destroy --include-dependencies` 审阅依赖清理。此入口只接受已完成创建且能核对所有权的根；没有创建回执或结果不明时保留现场并阻断。
