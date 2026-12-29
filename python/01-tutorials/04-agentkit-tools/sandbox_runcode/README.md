# 沙箱 RunCode 数据面直连示例

通过 AgentKit SDK 创建或查询沙箱实例，再直接使用 `GetSession.Endpoint` 调用
`POST /v1/jupyter/execute` 执行 Python 代码。SDK 负责实例管理，`requests` 负责
RunCode HTTP 请求。示例结构与 [沙箱文件操作](../sandbox_file_operations/README.md) 一致。

英文说明见 [README_en.md](README_en.md)。

## 前置条件

- Python 3.10+。
- 已有沙箱模板（Tool），镜像提供 `/v1/jupyter/execute` 和所选 Jupyter 内核。
- 账号具备创建、查询、删除沙箱实例的权限。
- 本机可以访问 AgentKit 控制面及实例公网 Endpoint。

Python 默认内核为 `python3`。仅提供文件或浏览器功能的镜像可能没有代码解释器，
此时接口可能返回 503；需使用带 Jupyter 后端的沙箱镜像。

## 安装与配置

在仓库根目录执行：

```bash
cd python/01-tutorials/04-agentkit-tools/sandbox_runcode
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r requirements.txt

export AGENTKIT_CLOUD_PROVIDER=volcengine
export VOLCENGINE_ACCESS_KEY="<your-access-key>"
export VOLCENGINE_SECRET_KEY="<your-secret-key>"
# 使用 STS 临时凭证时设置（可选）
export VOLCENGINE_SESSION_TOKEN=<Your Session Token>
export VOLCENGINE_AGENTKIT_REGION=cn-beijing
export AGENTKIT_TOOL_ID="<your-sandbox-template-id>"
```

STS 临时凭据还需设置 `VOLCENGINE_SESSION_TOKEN`。`.env.example` 列出配置项，
脚本不会自动加载 `.env`。控制面凭据和站点由 SDK 解析。

BytePlus 使用 `AGENTKIT_CLOUD_PROVIDER=byteplus`、`BYTEPLUS_ACCESS_KEY`、
`BYTEPLUS_SECRET_KEY` 和 `BYTEPLUS_AGENTKIT_REGION=ap-southeast-1`；
使用属于该站点和地域、提供代码执行接口的沙箱模板。

## 运行顺序

在本示例目录执行：

```bash
python 01_create_session.py
python 02_run_code.py --code 'print(sum([1, 2, 3]))'
python 02_run_code.py --code-file assets/hello.py
python 03_delete_session.py
```

| 脚本 | 行为 |
| --- | --- |
| `01_create_session.py` | 创建默认 8 小时实例，保存实例 ID，等待 Ready 和公网 Endpoint。 |
| `02_run_code.py` | 查询当前实例，使用最新 Endpoint 直接执行代码，输出 HTTP 状态和 JSON 响应。 |
| `03_delete_session.py` | 提交删除，等待 Deleted 或明确的资源不存在错误。 |

所有脚本支持 `--help`。不传代码参数时执行内置 Hello 示例；
`--code` 和 `--code-file` 互斥，代码文件按 UTF-8 读取并作为字符串提交。

## 数据面请求

执行脚本每次调用 `GetSession`，校验返回 SessionId 和就绪状态，
将返回的 Endpoint 路径替换为 `/v1/jupyter/execute`，保留
`faasInstanceName`、`Authorization` 等路由和鉴权查询参数。

请求体直接使用 JSON：

```json
{
  "code": "print(sum([1, 2, 3]))",
  "timeout": 30,
  "kernel_name": "python3"
}
```

代码输出位于响应的 `data.outputs`，其中 stdout 通常是
`output_type: stream`、`name: stdout`、`text`。示例保留整个响应，
包括文本、表达式结果和错误 traceback 等字段；输出中的鉴权查询值自动脱敏。
结果字段以实例提供的 `/v1/docs` 为准。

接口返回 HTTP 200 仍可能表示 Python 执行失败。脚本检查 `success`、
`data.status`、`data.error` 和 `data.outputs` 中的错误输出，先打印响应，
再以非零退出码报告失败。HTTP 错误、非 JSON 或不完整响应也会报错。
代码请求不自动重试；网络超时后应先检查执行结果，避免重复执行有副作用的代码。

## 执行参数与内核上下文

```bash
python 02_run_code.py --code-file assets/hello.py --kernel-name python3 --timeout 60
python 02_run_code.py --kernel-session-id demo-kernel --code 'answer = 42'
python 02_run_code.py --kernel-session-id demo-kernel --code 'print(answer)'
```

`--kernel-session-id` 对应 Jupyter 请求体中的 `session_id`，用于在同一沙箱内复用
内核变量。它与控制面的沙箱实例 `SessionId`、逻辑 `UserSessionId` 是不同标识。
省略时由服务选择或创建 Jupyter 会话，响应通常包含内核会话 ID。
变量仅在该内核存续期间保留；重启内核或删除沙箱会丢失上下文。

## 复用已有实例与状态

已有沙箱可直接查询并执行：

```bash
export AGENTKIT_RUNCODE_STATE=/tmp/my-runcode-state.json
export AGENTKIT_TOOL_ID="<your-sandbox-template-id>"
export AGENTKIT_SESSION_ID="<SessionId>"
python 02_run_code.py --code 'print("existing sandbox")'
```

使用新的状态路径，或读取与该实例匹配的已有状态。环境变量中的 ToolId、SessionId
必须与状态一致。执行脚本只查询和运行代码，不写本地状态，也不自动创建或删除沙箱。

默认状态文件是脚本目录的 `.sandbox_runcode_state.json`，原子写入且权限为 `0600`，
仅保存模板 ID、实例 ID、状态和时间，不保存 Endpoint、凭据或代码执行结果。
默认状态文件已被仓库忽略，自定义路径需自行排除提交。

创建请求前保存 `create_requested`，响应返回后立即保存实例 ID。
创建响应丢失时，通过控制面 `ListSessions` 按状态中的 `user_session_id` 找回实例，
确认并清理后再创建。删除等待失败时保留状态，可再次执行删除脚本确认。

| 环境变量 | 默认值 / 用途 |
| --- | --- |
| `AGENTKIT_RUNCODE_STATE` | 脚本目录的 `.sandbox_runcode_state.json`；自定义相对路径基于工作目录。 |
| `AGENTKIT_TOOL_ID` | 模板 ID；兼容 `AGENTKIT_SANDBOX_TOOL_ID`，同时设置时必须一致。 |
| `AGENTKIT_SESSION_ID` | 已有实例 ID，否则读取状态的 `instance_id`。 |
| `AGENTKIT_SESSION_TTL_SECONDS` | `28800`，创建实例的 TTL。 |
| `AGENTKIT_USER_SESSION_ID` | 创建时的逻辑 ID；VeADK 工具配置后也按此 ID 查询实例，不配置则创建时生成唯一值。 |
| `AGENTKIT_WAIT_TIMEOUT_SECONDS` | `600`，创建和删除等待超时。 |
| `AGENTKIT_POLL_INTERVAL_SECONDS` | `5`，控制面查询间隔。 |
| `AGENTKIT_RUNCODE_CODE` | 未传 `--code` / `--code-file` 时的代码，默认 Hello 示例。 |
| `AGENTKIT_RUNCODE_KERNEL_NAME` | `python3`，可由 `--kernel-name` 覆盖。 |
| `AGENTKIT_RUNCODE_TIMEOUT_SECONDS` | `30`，可由 `--timeout` 覆盖。 |
| `AGENTKIT_RUNCODE_HTTP_TIMEOUT_SECONDS` | `max(60, 执行超时 + 15)`；显式值必须大于执行超时。 |
| `AGENTKIT_REGION` | 控制面地域，也支持相应站点的 `*_AGENTKIT_REGION`。 |

## VeADK 单工具接入

`veadk_agent.py` 只注册一个 `run_code` 工具，不加载 Skill。
`veadk_run_code.py` 复用本目录的控制面和 HTTP 客户端，返回 Jupyter 响应的 JSON 字符串：

- 配置 `AGENTKIT_USER_SESSION_ID` 时，先用 `ListSessions` 的 `UserSessionId`
  精确过滤并遍历分页；找到实例后用其 `SessionId` 调用 `GetSession`，不要求预先知道实例 ID。
  查无匹配则使用该逻辑 ID 创建实例。查询错误不当作不存在处理。
- 未配置实例 ID，或 `GetSession` 明确返回实例不存在：自动 `CreateSession` 并等待就绪。
- 实例为 `Paused`：调用 `ResumeSession`，等待就绪后使用最新 `GetSession.Endpoint`。
- 实例已就绪且有 Endpoint：直接执行，不创建或恢复；其他过渡状态等待就绪。
- 权限、网络和终止状态等错误直接抛出，不误创建实例，也不重试代码执行。

按逻辑 ID 查询需要 `ListSessions` 权限，暂停实例自动恢复需要 `ResumeSession` 权限。

自动创建使用 `AGENTKIT_SESSION_TTL_SECONDS`（默认 `28800` 秒），实例 ID 保存到本地状态。
按逻辑 ID 找到的已有实例也保存到状态，供后续查询和删除脚本使用。
配置逻辑 ID 时每次执行都重新查询，不仅依赖本地缓存；查到多个不同实例、返回逻辑 ID
不一致、显式 `AGENTKIT_SESSION_ID` 与查询结果冲突时直接报错，不自动选择或创建。
切换逻辑 ID 需独立状态文件。不配置逻辑 ID 时，仍按实例 ID / 本地状态查询，
创建时自动生成逻辑 ID。逻辑 ID 不决定 Jupyter 内核 ID，也不是租户隔离机制。
配置的旧 `AGENTKIT_SESSION_ID` 不存在时，状态记录其替换关系；后续调用和删除脚本
复用新实例，无需修改进程环境。切换到其他实例仍需独立的状态文件。
创建结果未知时，配置逻辑 ID 的调用可通过查询找回唯一实例；未找到时阻止重复创建。
未配置逻辑 ID 时需按前文的 `ListSessions` 流程找回实例。
工具不自动删除实例，也不为并发首次创建提供锁；同一状态文件的首次调用应串行执行。

通过逻辑 ID 复用或创建：

```bash
export AGENTKIT_USER_SESSION_ID="customer-a-conversation-001"
export AGENTKIT_RUNCODE_STATE="/tmp/customer-a-conversation-001.json"
```

```bash
uv pip install -r requirements-veadk.txt
export MODEL_AGENT_API_KEY
python veadk_agent.py
```

启动前，通过终端的隐藏输入读取模型密钥，或由密钥管理系统注入
`MODEL_AGENT_API_KEY`。不要将密钥作为命令行字面量输入，也不要写入文档、代码或日志；
上面的 `export` 仅导出已安全设置的变量，不为它赋值。

也可以在现有客户 Agent 中替换 import：

```python
from veadk import Agent
from veadk_run_code import run_code

root_agent = Agent(
    name="sandbox_http_demo",
    instruction="Use run_code with language='python3' for Python calculations.",
    tools=[run_code],
)
```

支持客户调用中的 `code`、`language`、`tool_context`、`timeout`、`hard_timeout` 参数。
ADK 自动注入 `ToolContext`，不会将其暴露为模型参数。
本精简示例只支持 Python Jupyter 内核，不支持 Bash 或 VeADK 的 `exec_dir`、`env`、
`max_output_length` 参数。Python 使用 `timeout`；`hard_timeout` 仅作为兼容参数校验，
不会额外中止远端执行。HTTP 读取超时为执行超时加 30 秒。

同一 Agent、用户和 ADK 会话使用稳定的 Jupyter 内核会话 ID，方便多次计算复用变量。
这些会话仍共享配置的沙箱实例和文件系统；多租户需要分别配置对应的沙箱 SessionId。
并行调用同一内核的调度由服务处理，不保证调用顺序。
工具返回整个结果 JSON，执行失败直接抛错，不会将失败包装成成功输出。
Agent 使用完毕后显式运行 `python 03_delete_session.py` 清理实例。
本案例验证的依赖组合为 VeADK `1.1.14`、Google ADK `2.2.0` 和 AgentKit SDK `0.8.7`。

## 本地验证

```bash
uv pip install pytest ruff==0.11.12
python -m pytest -q tests
ruff check .
ruff format --check .
```

测试用本机 HTTP 服务验证数据面请求、鉴权查询保留、代码参数、HTTP 和代码执行错误，
并模拟控制面生命周期。不会创建云端实例。线上验证需要指定站点、环境、地域和沙箱模板。
安装 `requirements-veadk.txt` 后，测试还验证工具 schema 和返回值转换；
未安装 Google ADK 时，这部分测试会跳过。
