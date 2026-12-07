"""Direct 模式按依赖顺序单独回收本轮资源。"""

from .clients import HarnessInfraError
from .state import report_resource, save_state, update_resource, wait_until
from .workflow import _delete_top_and_wait_not_found, _not_found

DELETE_COMMANDS = {
    "delete-agent": "harness",
    "delete-runtime-template": "runtime",
    "delete-session-store": "session_store",
    "delete-environment": "environment",
}
TERMINAL_STATUSES = {"deleted", "Deleted", "Archived", "not_found"}


def _active(state, key):
    """按本轮记录判断资源是否仍需回收，未知状态也按存活处理。"""
    resource = state["resources"].get(key) or {}
    return bool(resource.get("id")) and resource.get("status") not in TERMINAL_STATUSES


def _check_dependencies(state, key):
    """在任何删除请求前检查本轮引用，并给出具体的前置命令。"""
    session = state.get("direct_session") or {}
    if key != "session_store" and session and not session.get("deleted"):
        raise RuntimeError("本轮 Direct 会话尚未删除，请先执行 delete-session")
    dependencies = {
        "harness": (),
        "runtime": ("harness", "deployment"),
        "session_store": ("runtime",),
        "environment": ("harness", "runtime", "deployment", "api_key", "session"),
    }
    commands = {
        "harness": "delete-agent",
        "runtime": "delete-runtime-template",
        "deployment": "cleanup",
        "api_key": "cleanup",
        "session": "cleanup",
    }
    for dependent in dependencies[key]:
        if _active(state, dependent):
            raise RuntimeError(
                f"本轮 {dependent} 尚未回收，请先执行 {commands[dependent]}"
            )


def _delete_sandbox(client, state):
    """删除 Environment 自带的 Cloud Sandbox，确认终态后保存中间进度。"""
    if not _active(state, "environment_resource"):
        return
    resource = state["resources"]["environment_resource"]
    if resource.get("owned") is False:
        raise RuntimeError("Cloud Sandbox 为复用资源，不能通过本轮命令删除")
    try:
        client.call(
            "DeleteEnvironmentResource",
            {
                "ResourceId": resource["id"],
                "ClientToken": state["tokens"]["resource_delete"],
            },
        )
    except HarnessInfraError as exc:
        if not _not_found(exc):
            raise

    def read():
        """回读 Sandbox；不存在也表示删除完成。"""
        try:
            return client.call("GetEnvironmentResource", {"ResourceId": resource["id"]})
        except HarnessInfraError as exc:
            if not _not_found(exc):
                raise
            return {"Status": "Deleted"}

    deleted = wait_until(
        read,
        lambda value: value.get("Status") == "Deleted",
        lambda value: (
            str(value)
            if value.get("Status") in {"Failed", "DeleteFailed"}
            or value.get("ErrorCode")
            else None
        ),
        description="Cloud Sandbox Deleted",
        report_result=False,
    )
    update_resource(
        state,
        "environment_resource",
        {"status": "Deleted", "revision": deleted.get("Revision")},
    )


def delete_resource(client, state, command):
    """删除已登记资源；依赖未回收则拒绝，失败保留状态，成功记录终态。

    输入：已校验控制面范围的本轮状态与单独删除命令。
    行为：Environment 同时回收其 Sandbox；Agent 使用 ArchiveAgent 归档。
    """
    key = DELETE_COMMANDS[command]
    if not _active(state, key):
        report_resource(state, key, result="不存在或已回收，跳过")
        return
    resource = state["resources"][key]
    if resource.get("owned") is False:
        raise RuntimeError(f"{key} 为复用资源，不能通过本轮命令删除")
    _check_dependencies(state, key)
    tokens = state["tokens"]
    if key == "harness":
        try:
            result = client.call(
                "ArchiveAgent",
                {"AgentID": resource["id"], "ClientToken": tokens["harness_archive"]},
            )
        except HarnessInfraError as exc:
            if not _not_found(exc):
                raise
            status = "not_found"
        else:

            def read_agent():
                """回读 Agent，等待归档完成并兼容已不存在的资源。"""
                try:
                    return client.call("GetAgent", {"AgentID": resource["id"]})
                except HarnessInfraError as exc:
                    if not _not_found(exc):
                        raise
                    return {"Status": "not_found"}

            if result.get("Status") not in {"Archived", "not_found"}:
                result = wait_until(
                    read_agent,
                    lambda value: value.get("Status") in {"Archived", "not_found"},
                    lambda value: str(value) if value.get("ErrorCode") else None,
                    description="Agent Archived",
                    report_result=False,
                )
            status = result["Status"]
    else:
        if key == "environment":
            _delete_sandbox(client, state)
        action, field, token = {
            "runtime": ("Runtime", "RuntimeId", "runtime_delete"),
            "session_store": ("SessionStore", "SessionStoreId", None),
            "environment": ("Environment", "EnvironmentId", "environment_delete"),
        }[key]
        body = {field: resource["id"]}
        if token:
            body["ClientToken"] = tokens[token]
        _delete_top_and_wait_not_found(
            client,
            delete_action=f"Delete{action}",
            delete_body=body,
            get_action=f"Get{action}",
            get_body={field: resource["id"]},
            description=action,
            json_output=False,
        )
        status = "deleted"
    update_resource(state, key, {"status": status})
    state["status"] = "resource_deleted"
    save_state(state)
    report_resource(state, key, result="已归档" if key == "harness" else "已删除")
