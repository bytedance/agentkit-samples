# AX / Substrate SelfHosted 执行环境

## 概述

在已有 VKE 集群新建 Substrate 和 AX，并将集群内的 Dispatcher 接入 MA 的
SelfHosted Environment。MA 负责模型对话和工具队列，Dispatcher 通过 AX 创建
Actor，由 Substrate 提供实际工具执行实例。


这里有两个不同的 Environment ID：

| 对象 | 类型 | 用途 |
| --- | --- | --- |
| 本示例 `create-substrate` 创建的环境 | `VKE-AX` | 安装 Substrate / AX，绑定目标 VKE 集群 |
| MA Queue 示例 `create-environment` 创建的环境 | `SelfHosted` | Agent / Session 的工具队列，Dispatcher 轮询的目标 |

`AGENTKIT_ENVIRONMENT_ID` 填第二个 ID。MA Agent 和 Session 沿用这个
SelfHosted ID，通过 Dispatcher 使用新建的 Substrate，不修改 MA 环境类型。

## 核心功能

- 通过 AKX `CreateEnvironment(Config.Type=VKE-AX)` 安装物理执行后端，等待 Active。
- 从 MA 本轮私有状态导出三项连接变量，校验 Key ID，密钥文件权限为 `0600`。
- 在目标 VKE `ax-system` 部署单副本 OMA Dispatcher，用 Secret 注入 Environment Key。
- 在同一个 MA Session 连续执行两轮 bash，校验真实结果及文件复用。
- 保留创建 token 和资源 ID，支持安装等待超时、部分部署后的重跑与清理。

## Agent 能力

模型 Runtime、Agent 配置、Skills 和 MCP 仍由
[Queue SelfHosted 示例](../../agent_infra/02_queue_selfhost_mode/README.md) 管理。
本示例提供 `/workspace` 工具执行环境，不把模型地址或模型 Runtime secret 当作
Dispatcher 的连接信息。工具 Worker 镜像必须包含 ant，Dispatcher 必须支持
`MANAGED_AGENT_API_MODE=oma` 和 `SANDBOX_PROVIDER=vke-ax`。

## 目录结构说明

| 文件 | 用途 |
| --- | --- |
| `config.yaml.example` | VKE 集群、快照和 Dispatcher 镜像配置 |
| `run.py` | 创建、连接、部署、工具验证和清理入口 |
| `test_sample.py` | 无网络的协议、密钥和状态恢复测试 |
| `.local/substrate.json` | Substrate ID、token 和 Dispatcher 记录；不保存 Environment Key |
| `.local/ma.env` | 私有连接变量文件；不提交到 Git |

## 本地运行

从仓库根目录执行，后续命令均在本示例目录运行：

```bash
cd python/01-tutorials/08-agentkit-infra/self_host/ax-substrate
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r ../../agent_infra/requirements.txt \
  --default-index https://mirrors.aliyun.com/pypi/simple/
test -f config.yaml || install -m 600 config.yaml.example config.yaml
test -f ../../agent_infra/config.yaml ||
  install -m 600 ../../agent_infra/config.yaml.example ../../agent_infra/config.yaml
```

在 `../../agent_infra/config.yaml` 配置账号 AK/SK、地域和 MA 模型；也可将账号字段
留空，通过 `HARNESS_INFRA_ACCESS_KEY`、`HARNESS_INFRA_SECRET_KEY` 提供。
STS 临时凭据同时提供 `HARNESS_INFRA_SESSION_TOKEN`。控制面地址支持
`HARNESS_INFRA_CONTROL_HOST` / `HARNESS_INFRA_CONTROL_SCHEME`，使用已上线
VKE-AX / Rider 能力的入口。模型 `apiKeyName` 是方舟 Key 名称。

在本目录 `config.yaml` 填写 `substrate.vke_cluster_id` 和 `dispatcher.context`。
导入该集群的 VKE kubeconfig；本示例要求 context 引用的 cluster 名等于实际
VKE Cluster ID，并在部署前核对，避免使用当前默认 context。

前置条件：

- 同账号、同地域且尚未绑定未删除 Environment 的可用 VKE 集群；本示例不创建集群。
- 集群满足 Substrate 节点要求，并支持 `clustertrustbundles` 和
  `podcertificaterequests` 证书 API。AKX 安装过程负责配置并等待所需组件。
- 控制面已启用 Rider，部署身份具有 VKE 安装权限，内置 CR / Identity 角色可用。
- 本机安装 `kubectl`，指定 context 有 `ax-system` 中 Secret / Deployment 的
  get、create、replace、delete 权限，以及服务和证书 API 查询权限。
- Dispatcher Pod 可访问 MA 的 APIG Endpoint，节点可拉取所配置镜像。
  默认镜像来自北京区 AKX DML，其他地域或私有仓库需配置实际可拉取的镜像。

本示例创建云端资源，可能计费。`--dry-run` 不访问网络、不调用 kubectl、不写状态。

```bash
python run.py create-substrate --dry-run
python run.py deploy --dry-run
python -m unittest discover -s . -p 'test_sample.py' -v
```

## AgentKit 部署

### 1. 新建 Substrate / AX

```bash
python run.py create-substrate
python run.py status-substrate
```

请求使用 `Config.Type=VKE-AX`、真实 `VkeClusterId`，默认 `SnapshotStorageType=RustFS`。
AKX 安装 PostgreSQL、RustFS、Substrate、Identity 和 AX。选择 TOS 快照时填写
`snapshot_tos_config` 原生字段，桶、角色和集群 IRSA 必须可用；产物存储可另行
配置 `artifact_storage`。不将快照桶与产物桶混为一谈。

`AttachApig=false`：Dispatcher 在同集群直接访问 AX Server 和 Guest Proxy，
无需为 AX 额外挂网关。也不启用原生 `Config.Dispatcher.Enabled`，因为原生流程
会绑定这个 VKE-AX Environment；本示例要绑定独立的 MA SelfHosted Environment。

创建 ID 一经返回立即保存，等待超时后重跑相同命令继续查询。观察
`Status=Active`、`AxProgress` 和 `RiderFlowId`。配置变化须使用新的 `--state`；
一个集群不能同时绑定两个未删除的 VKE-AX Environment。

### 2. 准备 MA SelfHosted 队列

以下在本目录执行，通过子 shell 调用 Queue 示例：

```bash
(
  cd ../../agent_infra/02_queue_selfhost_mode
  python run.py create-route
  python run.py create-environment
  python run.py create-session-store
  python run.py create-runtime-template
  python run.py create-agent
  python run.py create-api-key
)
```

按 Queue README 配置可用的模型 Runtime 镜像和模型 Key Name。
该入口强制创建 `SelfHosted`，不要求改成 `VKE-AX`。已有本轮资源时可从下一步继续。
本流程使用 Substrate Dispatcher，因此跳过 Queue 示例的 `python run.py dispatcher`。
同一 MA 环境只运行一个 Dispatcher，避免已有后端领取任务。

### 3. 提供 MA 三项连接信息

```bash
python run.py export-ma-env
source .local/ma.env
```

此命令读取 `../../agent_infra/.local/queue-selfhost/resources.json` 和
`environment-key.json`，生成私有 shell 文件，不向终端输出 Key。
也可在自己的 shell / Secret 管理工具中提供：

```bash
export AGENTKIT_ENVIRONMENT_ID='<MA SelfHosted Environment ID>'
export AGENTKIT_ENVIRONMENT_BASE_URL='<MA create-route 返回的 APIG Endpoint 地址>'
export AGENTKIT_ENVIRONMENT_KEY='<MA create-api-key 签发的 Environment API Key>'
```

| 变量 | 来源 |
| --- | --- |
| `AGENTKIT_ENVIRONMENT_ID` | Queue `create-environment` 返回的 SelfHosted ID |
| `AGENTKIT_ENVIRONMENT_BASE_URL` | Queue `create-route` 的 APIG Endpoint，保留地址路径前缀 |
| `AGENTKIT_ENVIRONMENT_KEY` | Queue `create-api-key` 签发，私有 `environment-key.json` 的 `value` |

不能填写 `https://ark.cn-beijing.volces.com/api/v3`，它是模型地址。
Environment Key 不是模型 Runtime 的 secret，也不是 AX 网关 Key。
三项必须属于同一 MA 运行轮次。自定义 Queue 状态路径用 `--queue-state-dir` 指定。

### 4. 部署 Dispatcher

```bash
python run.py deploy
```

部署前查询 MA 环境为 `Active / SelfHosted`，用 Environment Key 查询该环境
Session 列表，再确认 Substrate 为 `Active / VKE-AX` 和 kubectl context 匹配。
将 Secret 与 Deployment 创建在 `ax-system`，已有同标签对象以 replace 更新。
Key 只通过 stdin 发送给 kubectl，不作为命令行参数或 last-applied 注解保存。
部署等待当前版本 rollout；重部署采用 `Recreate`，有短暂中断。

镜像兼容映射沿用 AKX `ax_dispatcher.go`：

| 配置 | Dispatcher 实际变量 |
| --- | --- |
| MA Environment ID | `AGENTKIT_ENVIRONMENT_ID`、`ANTHROPIC_ENVIRONMENT_ID` |
| MA APIG Endpoint | `AGENTKIT_ENVIRONMENT_BASE_URL`、`ANTHROPIC_BASE_URL` |
| Environment API Key | Secret 引用到 `AGENTKIT_ENVIRONMENT_KEY`、`ANTHROPIC_ENVIRONMENT_KEY` |
| 队列协议 | `MANAGED_AGENT_API_MODE=oma`、`MANAGED_AGENT_AUTH_HEADER=x-api-key` |
| 执行后端 | `SANDBOX_PROVIDER=vke-ax`、`AX_IMAGE=<ant worker 镜像>` |
| AX / Guest | `http://ax-server.ax-system.svc:8080`、`https://atenet-guest-proxy.ate-system.svc:443` |

Guest TLS 使用 `servicedns.podcert.ate.dev/identity` 的 ClusterTrustBundle，
投影到 `/var/run/ate-trust/ca.crt`；`AX_AUTH_VALUE` 留空，与上游同集群部署一致。
`environment.env_vars` 不自动注入 Worker；业务变量需执行后端单独支持。

### 5. 创建 Session 并验证

```bash
(cd ../../agent_infra/02_queue_selfhost_mode && python run.py create-session)
python run.py verify
```

`verify` 使用本轮已有 Session，随机生成标记，第一轮用 bash 写文件并读取，
第二轮只读取同一个文件。每轮必须收到完整回复和 `end_turn`，且
`user.tool_result.tool_use_id` 与 `agent.tool_use.id` 相同、
`is_error=false`、工具结果包含随机标记。仅模型复述标记或 rollout Ready 不算通过。

## 示例提示词

```bash
(
  cd ../../agent_infra/02_queue_selfhost_mode
  python run.py run-sse --prompt '用 bash 执行 echo SUBSTRATE_SANDBOX_OK，只回复真实命令输出。'
)
```

先验证一个 bash 工具，再验证 write、edit、read、grep、glob 等业务工具和 Skills。
不要将一次成功推断为所有工具链路均可用。

## 效果展示

成功时先输出 Substrate `Status=Active`，随后 `Dispatcher rollout ready`。
工具验收最后输出两条 `Round ... PASS`，以及
`PASS: real Substrate tool execution and same-session file reuse`。
第二轮读取成功表明这两轮复用了可访问同一文件的工具环境，不代表长期持久化；
Actor 的回收和文件持久性取决于 AX / Dispatcher 的生命周期与存储配置。

## 清理资源

```bash
python run.py cleanup-dispatcher --dry-run
python run.py cleanup-dispatcher
(cd ../../agent_infra/02_queue_selfhost_mode && python run.py cleanup --dry-run)
(cd ../../agent_infra/02_queue_selfhost_mode && python run.py cleanup)
python run.py delete-substrate --dry-run
python run.py delete-substrate
rm -f .local/ma.env
unset AGENTKIT_ENVIRONMENT_ID AGENTKIT_ENVIRONMENT_BASE_URL AGENTKIT_ENVIRONMENT_KEY
```

先完成工具任务并通过 AX 管理方式回收本次 Actor，再停止 Dispatcher。
`cleanup-dispatcher` 仅删除本状态登记的 Deployment 和 Secret；Queue cleanup
不认识 Substrate Actor。`delete-substrate` 回收 VKE-AX Environment 绑定并等待
GetEnvironment 返回不存在，**保留 VKE 集群、已安装 Chart 和存储**。
需要回收这些物理资源时，在确认没有其他用户或工作负载使用后通过 VKE / AX
单独管理。清理中断保留状态；撤销 Environment Key 后删除本机连接文件。

## 常见问题

| 现象 | 处理 |
| --- | --- |
| `AXRiderUnavailable` | 确认目标控制面已启用 Rider 并具备配套数据库和安装能力 |
| `VkeClusterAlreadyBound` | 换用未绑定集群，或先清理原环境；不能换 token 绕过集群绑定 |
| Substrate 等待超时 | 用 RiderFlowId 查失败阶段；保留状态重跑，不重新分配 token |
| 证书 API 不存在 / Pod 无 CA | 检查 VKE 证书能力、Substrate / Identity 和 ClusterTrustBundle，不关闭 TLS 校验 |
| context 不匹配 | 导入目标 VKE kubeconfig，确认 context 引用的 cluster 名等于 VkeClusterId |
| 镜像拉取失败 | 默认 Dispatcher 镜像在临时仓库；替换为该集群可拉取的同协议版本，Worker 包含 ant |
| Key / Endpoint 验证失败 | 重新导出同轮次的三项变量；不要使用 Ark 模型地址或 Runtime secret |
| 对话可用，工具无结果 | 确认同一环境只有本 Dispatcher、Pod 可访问 MA、AX 和 Guest Proxy；检查 Pod 事件与脱敏日志 |
| 第二轮文件不存在 | 检查 Actor 生命周期及是否被其他 Dispatcher 领取，持久化需求配置产物存储 |

## 代码许可

本工程遵循仓库的 [Apache 2.0 License](../../../../../LICENSE)。
