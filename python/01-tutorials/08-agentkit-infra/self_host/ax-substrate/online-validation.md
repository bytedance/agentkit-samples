# AX / Substrate 线上验证记录

## 管理员手动安装：当前验收

验证日期：2026-12-31。已按用户授权改为在 zyp-test 集群
`cdcqs8hp0rllvg6duj8jg` 使用管理员身份安装 PostgreSQL、RustFS、Substrate 和 AX。
MA 保持 SelfHosted，管理 Agent、Session、Work；Dispatcher 接入队列，AX / Substrate 执行工具。
组件初始化 Job 完成，Dispatcher Running/Ready，Workspace `default/harness-infra` Ready。
Substrate 和三个 AX Worker 已迁移到 Ubuntu 24.04 节点 172.31.59.199、200、201，
实际内核 `6.8.0-138-generic`；运行组件限定 `ax.sample/kernel-compatible=true`。

MA Environment `e-yf2uidkydc40onq7cr87` Active；Runtime
`r-yf2umqxypsmh41jiys41` Ready，Agent `a-yf2umy07i840onq7cwmf` Active，
Session `sesn-yf2umzzugw32r9mg9phv` 已创建。下面历史记录中的“未创建 Agent 和 Session”
及集群 RBAC 限制仅对应之前的 managed 安装尝试。

同一 Session 两轮真实工具验收已通过，最终 Session idle：

| 轮次 | 行为 | matching tool_use_id | tool_result | idle/end_turn |
| --- | --- | --- | --- | --- |
| 1 | 写入并读取文件 | call_7ftyxirccwuhm6f3a7zcwi3i | sequence=45，is_error=false | sequence=48 |
| 2 | 仅读取同一文件 | call_pc1o7rfsrfi0rkm1ac2289he | sequence=53，is_error=false | sequence=57 |

两次真实输出均为 `SUBSTRATE_OK_a9e7e73afefe400a882d9fb854230486`，
文件 `/workspace/SUBSTRATE_OK_a9e7e73afefe400a882d9fb854230486.txt`。
结果时间 2026-12-31 12:55:08、12:55:25（UTC+8）。
Task UID `698b17e7-2c00-41e4-83da-03b0cf6084c9`，Actor UID
`fbcfc061-e820-4ff0-977c-ebb7f6359b42`，模板 `ax-d4d947dea203c9eb`。
GetTask 回读运行镜像
`temp-cr-images-cn-beijing.cr.volces.com/zyp-test/agentkit-selfhostsandbox@sha256:08bd784ea1c2967d3fa3bf808b914510078eea1eed8b27178dad629642358d67`。
镜像 148390597 bytes、7 层、linux/amd64、ant 1.32.0，包含基础 bash/Python/文件工具，
补齐 `/usr/bin/python3`、gem UID/GID 1000、可写用户目录；不包含浏览器、桌面、多版本 Node、预装 Skills。

修复已实证的两个问题：Linux 5.15 不支持 Substrate 所需 OverlayFS lowerdir+；
初版基础镜像缺少 Dispatcher 固定使用的 Python 路径和降权用户。
旧失败轮次已中断并回读 idle，旧 Task 通过 AX DeleteTask / Terminate 正式回收。
atelet 的私有仓库凭据插件保留，临时旧节点清理覆盖已撤销。

详细安装限制、运行镜像和资源记录见本机报告
`/home/zhuyuanpeng/project/ax-substrate-manual-validation.md`。
本次在 STG MA 控制面及真实 VKE / APIG 上验收。17 项离线测试、Ruff、镜像构建及
隔离 Python 降权后执行 ant 通过，git diff --check 通过。未提交或推送 Git。
最终 Substrate / Worker 使用兼容内核与证书就绪双选择器；原五个节点及存储保留。
底座、节点、SessionStore、Runtime 和 MA 环境可能继续计费。

## 历史：managed 安装尝试

以下为切换管理员手动安装之前的记录。验证日期：2026-12-31。
当时结论：环境创建和 MA 数据面鉴权通过，端到端工具执行被阻塞。
本次调用 STG 控制面及真实 VKE / APIG 资源，未验证生产控制面。

## 已通过的调用

| 项目 | 结果 |
| --- | --- |
| STG ListEndpoints / ListEnvironments | HTTP 200 |
| VKE ListClusters / CreateKubeconfig / ListKubeconfigs | HTTP 200 |
| CreateEnvironment，Type=VKE-AX | 创建成功，GetEnvironment 为 Active |
| Substrate 安装流程 | AxProgress 为 Ready，14/14，100% |
| MA CreateEnvironment，Type=SelfHosted | 创建成功，Active |
| CreateSessionStore | 创建成功，Ready，SERVERLESS_PG |
| CreateAPIKey | 创建成功，密钥仅写入私有 0600 文件 |
| APIG GET /v1/sessions | 使用本轮 Environment Key 鉴权成功，返回 Session 列表 |
| export-ma-env | 生成私有 .local/ma.env，未输出 Key |

安装状态由控制面回读确认；当前身份无法读取目标集群的组件，尚未独立确认 Pod 和 Actor 状态。
Key 验证直接调用 Queue 示例的 create_environment_api_key 函数，并保存为相同的状态格式。
Queue 的 create-api-key CLI 要求先创建 Agent，本次因 Runtime 失败没有满足该前置条件。

## 本轮资源

| 对象 | ID / 地址 |
| --- | --- |
| 控制面 | https://agentkit-stg.cn-beijing.volcengineapi.com，Service=agentkit_stg |
| VKE Cluster | cdcb9oc652b30uvq7tbt0，ak-g3i-330-1207-194329 |
| Substrate Environment | e-yf2uiba2v440onq7cwf7 |
| Rider Flow | f-yf2uibeakg40onq7cctc |
| MA SelfHosted Environment | e-yf2uidkydc40onq7cr87 |
| SessionStore | ss-yf2uiea8lcmh41jiz4m5 |
| 复用 Endpoint | ep_db9n70t2ap7lsdohn010 |
| MA APIG 地址 | https://sbm0r0tmne48sj0etg6c0.apigateway-cn-beijing.volceapi.com |

Substrate GetEnvironment 回读 RequestId：202612311040473FC97AAC1E6883ED8D30。

## 阻塞与失败证据

目标集群的公网 API 可达，但 Kubernetes RBAC 明确拒绝当前用户：

```text
services "ax-server" is forbidden: User "<cluster-user>"
cannot get resource "services" in API group "" in the namespace "ax-system"
```

auth can-i create deployments -n ax-system 和 get services 均返回 no。
run.py deploy 已通过 MA 环境、Key 和 Substrate 状态校验，在读取 ax-server Service 时失败，
未创建本示例 Dispatcher Deployment 或 Secret。集群的私网 API 从当前机器连接超时，
公网 kubeconfig 仅签发一小时，需要在恢复测试时重新获取。
VKE GetRelease 也因当前账号不能读取 ate-system Secret 返回 ParamErr，
RequestId 为 202612311035000AB2932B063C10AF7925。

模型 Runtime 两次创建后均为 Error：

| Runtime | 镜像 | 结果 |
| --- | --- | --- |
| r-yf2uifufb4mh41jizlx6 | enterprise-cn-beijing.cr.volces.com/vefaas-public/veadk-harness-runtime:0.9.2 | 默认镜像，Error |
| r-yf2uij1lvkmh41jiz19q | enterprise-cn-beijing.cr.volces.com/vefaas-public/veadk-harness-runtime:0.8.5 | 同账号已有 Ready Runtime 使用的镜像，新建仍为 Error |

平台未提供 StatusMessage 或 FailedLogFileUrl，不能据此认定是镜像问题。
第一次 Runtime 的 UpdateRuntime 返回 InvalidResource.NotFound，RequestId 为
202612311039352773A7F452AE4DB8131C；两个失败 Runtime 已分别提交 DeleteRuntime 并返回 HTTP 200。
随后两者 GetRuntime 均返回 404 InvalidAgentKitRuntime.NotFound，确认回收完成。
第二次 Runtime 最后失败回读 RequestId 为 20261231104047B1BD4C3FFCA195045F26。

未创建 Agent 和 Session，未运行两轮 bash 文件写读验证，不能声明完整执行环境已可用。
Dispatcher 和 Worker 的 digest 为样例配置值，本轮没有启动对应 Pod，不能作为运行镜像证明。

## 保留资源与恢复步骤

保留 Substrate 和 MA Environment、SessionStore、Environment Key，便于补齐权限后继续。
VKE 集群及 Endpoint 为复用资源，没有新建集群或网关；Substrate Chart、存储及 SessionStore
可能持续计费。清理方法见本示例及 Queue README，不应删除其他人的集群或 Endpoint。

本地 config.yaml、.local/substrate.json、MA 根配置和 Queue 私有状态均保留且忽略 Git。
环境密钥位于本示例 .local/ma.env 和 ../../agent_infra/.local/queue-selfhost/environment-key.json。
不要将这些文件复制到团队资料或提交到 Git。

恢复测试需要：

1. 由集群管理员通过 VKE 授权当前账号读取 AX / ATE Service，并在 ax-system 管理
   Dispatcher Secret、Deployment 和查询 rollout；取得有权限且未过期的 kubeconfig。
2. 结合平台日志排查 Runtime 创建失败。失败 Runtime 删除完成后更新 Queue 私有状态，
   为新的创建请求使用新 token 和名称，保留失败记录。
3. 创建 Ready Runtime、Agent、Session，再使用现有 MA Key 导出连接信息。
4. 设置 KUBECONFIG 并执行 run.py deploy、run.py verify；以两轮真实 tool_result 和文件复用为验收依据。
