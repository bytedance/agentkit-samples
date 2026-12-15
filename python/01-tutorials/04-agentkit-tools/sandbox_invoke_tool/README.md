# 沙箱 InvokeTool 数据面替换示例

提供可直接导入的公共方法 `InvokeTool`，保留客户原来的
`ToolId`、`SessionId`、`OperationType`、`OperationPayload` 调用结构。
每次通过 AgentKit SDK `GetSession` 获取最新 Endpoint，再将操作映射为沙箱 HTTP JSON 请求，
不再调用网关的 `InvokeTool` Action，也不依赖 VeADK 或 Skill。

英文说明见 [README_en.md](README_en.md)。

## 操作与底层接口的完整映射

| OperationType | SDK 方法 | 底层 Method / Path | OperationPayload 主要字段 |
| --- | --- | --- | --- |
| RunCode | Jupyter.ExecuteCode | POST /v1/jupyter/execute | code、timeout、kernel_name、session_id、cwd |
| CreateShellSession | Shell.CreateSession | POST /v1/shell/sessions/create | id、exec_dir、no_change_timeout、preserve_symlinks |
| ExecShell | Shell.ExecCommand | POST /v1/shell/exec | command、id、exec_dir、async_mode、timeout、hard_timeout |
| ViewShell | Shell.View | POST /v1/shell/view | id |
| ExecBash | Bash.Exec | POST /v1/bash/exec | command、session_id、exec_dir、env、async_mode、timeout、hard_timeout |

“SDK 方法”列说明各操作对应的沙箱 SDK 能力；本实现不调用这些 SDK 方法，
而是按同一映射直接发送 HTTP 请求。映射定义在 `invoke_tool.py` 的只读 `OPERATIONS` 表中。
主要字段不是白名单，额外 JSON 字段原样转发，是否支持由目标实例契约决定。

```text
InvokeTool(ToolId, SessionId, OperationType, OperationPayload)
  → 校验操作、JSON 请求体和 HTTP 超时
  → GetSession(ToolId, SessionId)
  → 校验返回实例 ID 一致且状态为 Ready
  → 保留 Endpoint 查询参数，替换为操作对应路径
  → POST JSON，校验 HTTP、success 和执行错误
  → {"SessionId": 实例 ID, "Result": 数据面响应的 JSON 字符串}
```

## 前置条件与配置

- Python 3.10+。
- 已有沙箱模板和处于 `Ready` 状态的实例，以及 `GetSession` 权限。
- 模板镜像支持本例对应的 Jupyter、Shell、Bash 接口；RunCode 还需要所选内核。
- 本机能访问 AgentKit 控制面和实例 Endpoint。

本示例不创建、恢复或删除沙箱实例。`CreateShellSession` 只是在已有实例内部创建 Shell 会话，
不是 AgentKit `CreateSession`。实例生命周期继续由客户管理；需要创建实例时可参考
[sandbox_lifecycle](../sandbox_lifecycle/README.md) 或
[sandbox_runcode](../sandbox_runcode/README.md)。

在仓库根目录执行：

```bash
cd python/01-tutorials/04-agentkit-tools/sandbox_invoke_tool
uv venv --python 3.12
source .venv/bin/activate
uv pip install -r requirements.txt

export AGENTKIT_CLOUD_PROVIDER=volcengine
export VOLCENGINE_AGENTKIT_REGION=cn-beijing
export AGENTKIT_TOOL_ID="<existing-template-id>"
export AGENTKIT_SESSION_ID="<existing-instance-id>"
```

控制面凭据通过密钥管理或受保护的环境配置注入 `VOLCENGINE_ACCESS_KEY`、
`VOLCENGINE_SECRET_KEY`；使用 STS 时还需 `VOLCENGINE_SESSION_TOKEN`。
不在代码、命令行字面量或文档中填写真实凭据。`.env.example` 只列配置项，脚本不自动加载它。
使用 BytePlus 时选择 `AGENTKIT_CLOUD_PROVIDER=byteplus`，
通过对应的 `BYTEPLUS_ACCESS_KEY`、`BYTEPLUS_SECRET_KEY`、`BYTEPLUS_SESSION_TOKEN`
和 `BYTEPLUS_AGENTKIT_REGION` 配置账号与地域；先确认目标镜像提供同一接口契约。

## 其他场景直接调用公共 InvokeTool 方法

将 `invoke_tool.py` 复制到客户应用的可导入目录即可：

```python
import json

from invoke_tool import InvokeTool

response = InvokeTool(
    ToolId=tool_id,
    SessionId=instance_id,
    OperationType="RunCode",
    OperationPayload=json.dumps(
        {
            "code": "print(sum([1, 2, 3]))",
            "timeout": 60,
            "kernel_name": "python3",
            "session_id": "customer-kernel",
            "cwd": "/tmp",
        },
        ensure_ascii=False,
    ),
    client=existing_agentkit_client,
)

result = json.loads(response["Result"])
outputs = result["data"]["outputs"]
```

也可以复制整个 `sandbox_invoke_tool` 目录作为应用包，
通过 `from sandbox_invoke_tool import InvokeTool` 导入。

公共签名：

```python
def InvokeTool(
    ToolId: str,
    SessionId: str,
    OperationType: str,
    OperationPayload: str | dict,
    *,
    client=None,
    http_timeout: int | None = None,
) -> dict:
    ...
```

- `OperationPayload` 支持原来的 JSON 字符串，也支持 `dict`；最终发送 JSON 对象，避免双重编码。
- `client` 可复用已有 `AgentkitToolsClient`；省略时依据 SDK 环境配置创建控制面客户端。
- 返回值为普通 `dict`，兼容 `SessionId`、`Result` 两个字段，不是 SDK 模型对象。
  原代码使用 `response.result` 或其他响应元数据时，需在客户适配层调整。
- 参数校验失败抛 `ValueError`；HTTP/执行失败抛 `InvokeToolError`；
  SDK 的控制面异常原样传播。失败不返回伪成功结果。
- 方法不打印响应、Endpoint 或请求体；编号脚本直接打印返回的 `Result` JSON 字符串。

Shell 调用也使用同一个公共入口：

```python
from invoke_tool import InvokeTool

InvokeTool(
    ToolId=tool_id,
    SessionId=instance_id,
    OperationType="CreateShellSession",
    OperationPayload={"id": "customer-shell", "exec_dir": "/tmp"},
    client=existing_agentkit_client,
)

response = InvokeTool(
    ToolId=tool_id,
    SessionId=instance_id,
    OperationType="ExecShell",
    OperationPayload={
        "id": "customer-shell",
        "command": "pwd",
        "async_mode": False,
        "timeout": 60,
        "hard_timeout": 60,
    },
    client=existing_agentkit_client,
)
```

## 运行示例

以下命令在本示例目录执行，均使用上面配置的已有实例：

```bash
python 01_run_code.py
python 02_create_shell_session.py
python 03_exec_shell.py
python 04_view_shell.py
python 05_exec_bash.py
```

`02` 必须先于 `03`、`04`；三者使用相同的 `invoke-demo-shell`。
`01`、`05` 独立运行。固定内部会话 ID 仅用于教学，不要在不同客户或并发对话间共用。
重复创建同名 Shell 时按目标接口的实际返回处理，本例不会自动覆盖或重建。

`01`–`05` 直接 `from invoke_tool import InvokeTool`，从环境变量读取 ToolId / SessionId，
在脚本内显式传入操作和请求体，不经过共享包装，也不提供命令行参数。
修改对应脚本中的 `OperationPayload` 即可自定义该场景。

其他场景直接导入公共 `InvokeTool` 方法，传入操作和完整请求体。
自定义请求可能含凭据时使用受保护的文件或在业务进程中传入，不要写入示例源码。
Bash 的 `env` 是字符串到字符串的对象；它属于远端进程环境，不用于控制面认证。

## 会话、超时和错误语义

- `SessionId` 是 AgentKit 实例 ID；Shell 的 `id`、Jupyter/Bash 的 `session_id`
  是实例内部会话标识，也不是 `UserSessionId`。本例只按显式实例 ID 查询。
- RunCode 的 `cwd` 与 Shell/Bash 的 `exec_dir` 分别原样转发，不进行互相重命名。
  是否存在、是否有权限由沙箱判断。
- 同步 HTTP 超时默认 `max(60, max(timeout, hard_timeout) + 30)` 秒。
  自定义 `http_timeout` 必须大于同步请求携带的执行超时；未携带执行超时时需结合服务端默认值配置。
- `async_mode=true` 默认使用 60 秒 HTTP 超时，仅等待提交响应，不自动轮询。
  Shell 可后续调用 `ViewShell`；Bash 的异步查询不在本例五种映射范围内。
  返回 `running` 等中间状态不表示完成，业务方需根据镜像契约继续查询。
- `timeout`、`hard_timeout` 原样传给 Shell/Bash；是否强制终止由服务端实现决定，
  本地 HTTP 超时不代表远端已经停止。
- HTTP 2xx 还需 `success=true` 和对象类型的 `data`。执行错误状态、`data.error`、
  非零整数 `exit_code` 会报错；RunCode 还检查 `outputs` 错误项及执行状态。

## 安全与生产边界

Endpoint 仅接受受信任的 `GetSession` 返回值，不接受模型输入的任意 URL。
原样保留查询参数，包括数据面路由和鉴权，不手工缓存或替换 Authorization；
控制面 AK/SK 不作为数据面 Bearer Token。禁用重定向，不自动重试任何执行请求。
HTTP 请求失败会隐藏可能包含鉴权 URL 的原始异常，仍需客户自行保护 SDK 日志及应用日志。

超时或断网时远端可能已经开始执行，不盲目重放有副作用的代码或命令。
编号脚本直接输出远端 `Result`，不提供通用脱敏处理；不要执行输出凭据的示例代码或命令，
业务接入需按自身敏感字段策略控制输出和日志。
本示例不写本地状态、不保存 Endpoint、不自动清理资源，不修改进程环境；
多租户应用应传入各自的 SDK 客户端并隔离实例/内部会话，不通过每次改全局环境切换身份。

## 离线验证与真实验收

```bash
uv pip install pytest ruff==0.11.12
python -m pytest -q tests
ruff check .
ruff format --check .
```

测试覆盖公共导入、五种请求映射、JSON 字符串/对象、最新 Endpoint、
鉴权参数保留、HTTP/执行错误、不重试、不改变生命周期和所有脚本入口。
测试包含本机 HTTP 服务，不创建云端资源，不执行真实远端命令。

真实验收需由客户在具有对应接口的镜像上执行上面的五个脚本：
核对 RunCode 输出 `6`，Shell/Bash 输出及工作目录，ViewShell 的实际状态；
再通过自定义请求验证 Python 异常、非零退出码、异步 Shell 和不存在的实例。
通过实例提供的 `/v1/docs` 或 `/v1/openapi.json` 核对字段、默认值和返回结构，
保留 Endpoint 路由/鉴权参数且不要公开完整 URL。
本例的映射来自本次约定，离线测试不等于所有模板版本的线上兼容性证明。
