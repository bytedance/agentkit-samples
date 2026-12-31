# AX / Substrate SelfHosted 执行环境

## 概述

在已有 VKE 集群新建 Substrate 和 AX，并将集群内的 Dispatcher 接入 MA 的
SelfHosted Environment。MA 负责 Agent、Session、Work 和模型对话，Dispatcher 通过 AX 创建
Actor，由 Substrate 提供实际工具执行实例。


默认使用管理员身份手动安装，不创建用于安装底座的 VKE-AX Environment：

| 对象 | 类型 | 用途 |
| --- | --- | --- |
| 本示例 `create-substrate` 安装的底座 | VKE 市场 Chart | 管理员安装 PostgreSQL、RustFS、Substrate、AX |
| MA Queue 示例 `create-environment` 创建的环境 | `SelfHosted` | Agent / Session 的工具队列，Dispatcher 轮询的目标 |

`AGENTKIT_ENVIRONMENT_ID` 填 MA SelfHosted ID。MA Agent 和 Session 沿用这个
SelfHosted ID，通过 Dispatcher 使用新建的 Substrate，不修改 MA 环境类型。

## 核心功能

- 以用户身份调用 VKE 市场 API 安装固定版本的执行底座，回读 Pod 和初始化 Job。
- 通过签名的 `ForwardKubernetesApi` 访问私网集群，无需开放 API Server 公网。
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

Worker 镜像还需满足目标节点的 OverlayFS 挂载限制。本次原镜像
`sha256:83022b2eaa8ecadaace3940882e1c3ef4c75c8c3433895397e0b4a7b57c47508`
有 87 层，镜像已拉取完成但 Actor 启动报
`Legacy: Cumulative options too large`。遇到该错误，应基于固定源 digest 合并镜像层，
保留文件系统以及 Env、WorkingDir、User、Entrypoint、Cmd；先检查镜像未声明 Volumes，
避免 `docker export` 丢失卷内内容。核对输出仅一层、运行 `ant --version`，
推送到节点可访问的仓库，再把 `dispatcher.worker_image` 固定到新仓库 digest。
记录源 digest、输出 digest、架构、层数、转换方法与 Docker 版本，便于复现。
新 Dispatcher 配置只影响新建 Task；先结束失败的 MA 轮次并删除本轮旧 AX Task，
再运行 `verify`，不能把已创建 Task 的镜像视为自动更新。

默认配置使用约 148 MB 的基础工具镜像，包含 ant 1.32.0、bash、Python 和文件工具。
Dispatcher 的启动脚本固定调用 `/usr/bin/python3`，并以 `gem` 用户运行 ant；
镜像须提供该路径、UID/GID 1000 用户、可写 home 和 `USER_UID` / `USER_GID`。
它不包含完整 AIO 镜像中的浏览器、桌面、Node 多版本和预装 Skills；这些能力需选择
相应 Worker 镜像并单独验证。参考 `Dockerfile.worker.example` 从固定源镜像提取 ant，
构建时使用 `--platform linux/amd64`，推送后将 `dispatcher.worker_image` 改为实际 digest。
本次实际构建从上述单层转换镜像提取同一 ant，构建记录同时保留原始和转换 digest。

若 Worker 镜像位于私有仓库，必须为 atelet 配置 Kubernetes 镜像凭据插件：
`--image-credential-provider-config=<CredentialProviderConfig 文件>` 和
`--image-credential-provider-bin-dir=<插件目录>`。配置中用 `matchImages` 限定目标仓库，
插件通过只读 Secret 获取凭据并返回 `credentialprovider.kubelet.k8s.io/v1` 的
`CredentialProviderResponse`。配置、插件文件和 Secret 必须挂载到每个 atelet；
等待 DaemonSet 全部 Ready 后再验收。仅给 Dispatcher 或 WorkerPool 添加
`imagePullSecrets` 不能满足 atelet 直接拉取 Actor 镜像的需求。
本次测试仓库 `temp-cr-images-cn-beijing.cr.volces.com/zyp-test` 拒绝匿名拉取，
已为本轮 atelet 部署 Secret 和插件；复用本示例镜像时须提供自己的可用仓库凭据。
参考 [Substrate 私有镜像拉取说明](https://docs.nvidia.com/dynamo/zh-CN/dev/kubernetes/agent-sandboxes/install-substrate#configure-image-pull-authentication)。

## 目录结构说明

| 文件 | 用途 |
| --- | --- |
| `config.yaml.example` | VKE 集群、快照和 Dispatcher 镜像配置 |
| `run.py` | 创建、连接、部署、工具验证和清理入口 |
| `manual_backend.py` | 用户身份的市场安装和 Kubernetes API 转发 |
| `workspace.yaml.example` | Dispatcher 使用的 AX Workspace；提交给 AX API |
| `Dockerfile.worker.example` | ant / bash / Python 基础工具镜像的构建示例 |
| `test_sample.py` | 无网络的协议、密钥和状态恢复测试 |
| `.local/substrate.json` | 集群、安装意图、资源所有权和 Dispatcher 记录；不保存 Environment Key |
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
`HARNESS_INFRA_CONTROL_HOST` / `HARNESS_INFRA_CONTROL_SCHEME` 和
`HARNESS_INFRA_SERVICE`。模型 `apiKeyName` 是方舟 Key 名称。

在本目录 `config.yaml` 填写 `substrate.vke_cluster_id`，默认
`substrate.mode=manual`、`dispatcher.transport=forward`。改用 `kubectl` 传输时，
将 transport 设置为 `kubectl` 并填写准确的 `dispatcher.context`，该 context 的
cluster 名必须等于 VKE Cluster ID。

前置条件：

- 同账号、同地域的专用 VKE 测试集群，Kubernetes 1.36–1.38、Linux amd64 ECS 节点。
  Substrate 的 OverlayFS `lowerdir+` 要求 Linux 6.7+ 或 6.6.23+，仅满足 Kubernetes
  版本不够。VKE veLinux 2.0 的本轮实际内核为 5.15.120，镜像拉取完成后仍在
  `while creating overlay superblock` 失败；需选择兼容 OS 并回读新节点内核。
  本轮采用 Ubuntu 24.04，三个新节点实测 `6.8.0-138-generic`。给兼容节点添加
  `ax.sample/kernel-compatible=true` 与 `ate.dev/certificate-ready=true`，并将
  ate-system Deployment / DaemonSet 和 AX WorkerPool 的 nodeSelector 指向这些节点。
  迁移前先通过 AX DeleteTask 回收旧节点上的失败 Task；旧 atelet 必须保留到
  Terminate 完成，否则会因找不到原节点 atelet 而无法清理 Actor。
- 管理员在 API Server 和每个 kubelet 开启 `ClusterTrustBundle`、
  `ClusterTrustBundleProjection`、`PodCertificateRequest`，API Server 开启
  `certificates.k8s.io/v1beta1=true`。节点池配置更新只影响新节点，已有节点需同步更新。
- 使用用户管理员凭据，具有市场安装和集群级资源权限，不依赖 AgentKit 后台的安装角色。
- 配置可用的 `vke-agent-identity`，开启 SubstrateProvider；安装其证书组件需先安装 Substrate。
  检查 Identity 的实际 CPU request 能放入节点可分配容量。手动安装流程等待该组件就绪。
- 节点有足够 CPU、内存、Pod 和 ENI IP 容量。默认两个 Worker，各请求 1 核、2 GiB；
  2 核节点的可分配 CPU 通常低于 2 核，不能调度请求 2 核的组件。
  每个 Worker 上限 1500m，业务 Actor 默认需要 1000m；自动 golden snapshot
  也需要 Actor 容量，因此需要另一个 Worker。仅一个 Worker 时可能报告
  `no worker has room for the actor`。升级或改副本数后回读 WorkerPool 与 Registered 状态。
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

默认按 `substrate.releases` 顺序安装 PostgreSQL 0.1.0、RustFS v1.0.3、
Substrate v1.0.1-vke.261210.2、AX 0.3.1-vke.261209。管理员也可先在 VKE
应用中心安装相同 Chart。脚本不自动接管已有同名 Release；应先审查并记录安装意图。
首次安装后配置 Identity，再重跑等待；状态保存集群 ID、版本、覆盖值和本轮所有权。
就绪判断检查部署、Pod 和 Job，发布状态为 deployed 不算执行底座已就绪。

快照默认使用 RustFS；自定义对象存储填写 Substrate Chart 的 `objectStore`，
与旧 managed 模式的 `snapshot_tos_config` 分开。Dispatcher 同集群访问 AX 和 Guest Proxy。
`mode=managed` 保留旧 AKX/Rider 路径，才会创建 VKE-AX Environment，需使用独立状态文件。

部署 Dispatcher 前，使用与已安装 AX 版本兼容的 AX CLI 创建 Workspace。
在能访问集群的管理员终端执行，`--context` 填实际授权的 Kubernetes context：

```bash
ax --context <authorized-context> -n ax-system -a default get workspace harness-infra -o yaml
# 仅在 GetWorkspace 返回 NotFound 时创建；其他错误先排查。
ax --context <authorized-context> -n ax-system -a default create -f workspace.yaml.example
ax --context <authorized-context> -n ax-system -a default get workspace harness-infra -o yaml
```

AX CLI 可通过 Kubernetes port-forward 连接；也可在标记为
`app.kubernetes.io/name=ax-client` 的集群内客户端运行，设置
`AX_SERVER=http://ax-server.ax-system.svc:8080`。Workspace 是 AX API 资源，
不能用 `kubectl apply` 创建。确认状态为 Ready；本示例不设 setup/profile，
Task 使用 Dispatcher 的固定 Worker 镜像。若更改 `dispatcher.atespace/workspace`，
同步修改此清单。缺少 Workspace 时 Dispatcher 会领取 Work 后在 CreateTask 失败。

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
Session 列表，再回读手动安装底座的实际就绪状态和目标集群。
将 Secret 与 Deployment 创建在 `ax-system`，已有同标签对象以 replace 更新。
Key 只发送到 Secret 创建/更新请求，不作为命令行参数或 last-applied 注解保存。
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

Dispatcher Pod 使用 `ax-client` 标签满足 AX HTTP NetworkPolicy。
Guest TLS 使用 `servicedns.podcert.ate.dev/identity` 的 live ClusterTrustBundle，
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

首次运行大镜像可能超过 Dispatcher / AX 的调用期限。出现
`while waiting for pull ... context canceled` 或 SSE 等待超时时，先查询该 Session
的状态和事件，再检查 atelet 镜像缓存及 AX Task；不能直接重发消息。
镜像 manifest 文件存在不代表解包已完成，应以 `Image pulled into layer cache`
日志和 Actor / Task Ready 为准。缓存完成后继续观察已提交轮次；若轮次最终失败，
先正常中断并确认 Session idle，再进行新的验证。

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

成功时先输出 `Manual Substrate/AX ready`，随后 `Dispatcher rollout ready`。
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
rm -f .local/ma.env
unset AGENTKIT_ENVIRONMENT_ID AGENTKIT_ENVIRONMENT_BASE_URL AGENTKIT_ENVIRONMENT_KEY
```

先完成工具任务并通过 AX 管理方式回收本次 Actor，再停止 Dispatcher。
`cleanup-dispatcher` 仅删除本状态登记的 Deployment 和 Secret；Queue cleanup
不认识 Substrate Actor。manual 模式拒绝 `delete-substrate` 自动卸载 Chart。
通过 VKE 应用中心审查并卸载本轮 AX、Substrate、RustFS、PostgreSQL，单独审查 PVC、
Identity 和节点容量的回收。managed 模式的 `delete-substrate` 仅回收 Environment 绑定，
**保留 VKE 集群、已安装 Chart 和存储**。
需要回收这些物理资源时，在确认没有其他用户或工作负载使用后通过 VKE / AX
单独管理。清理中断保留状态；撤销 Environment Key 后删除本机连接文件。

## 常见问题

| 现象 | 处理 |
| --- | --- |
| `AXRiderUnavailable` | 确认目标控制面已启用 Rider 并具备配套数据库和安装能力 |
| `VkeClusterAlreadyBound` | 换用未绑定集群，或先清理原环境；不能换 token 绕过集群绑定 |
| Substrate 等待超时 | manual 检查 Pod / Job / WorkerPool；managed 检查 RiderFlowId；保留状态重跑 |
| 原节点证书挂载 unimplemented | 将三项证书 feature gate 同步到已有 kubelet，不能只更新节点池配置 |
| 证书 API 不存在 / Pod 无 CA | 检查 VKE 证书能力、Substrate / Identity 和 ClusterTrustBundle，不关闭 TLS 校验 |
| context 不匹配 | 导入目标 VKE kubeconfig，确认 context 引用的 cluster 名等于 VkeClusterId |
| 镜像拉取失败 | 默认 Dispatcher 镜像在临时仓库；替换为该集群可拉取的同协议版本，Worker 包含 ant |
| Key / Endpoint 验证失败 | 重新导出同轮次的三项变量；不要使用 Ark 模型地址或 Runtime secret |
| 对话可用，工具无结果 | 确认同一环境只有本 Dispatcher、Pod 可访问 MA、AX 和 Guest Proxy；检查 Pod 事件与脱敏日志 |
| 第二轮文件不存在 | 检查 Actor 生命周期及是否被其他 Dispatcher 领取，持久化需求配置产物存储 |

## 代码许可

本工程遵循仓库的 [Apache 2.0 License](../../../../../LICENSE)。
