# AX / Substrate 线上验证记录

验证日期：2026-12-31。结论：环境创建和 MA 数据面鉴权通过，端到端工具执行被阻塞。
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
services "ax-server" is forbidden: User "84698926-kdcqrv9s0bgqsko3i7o70"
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
