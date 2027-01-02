"""S03 model-triggered order lookup through the managed MCP toolset."""

import hashlib
import hmac
import json
import logging
import os
import re
import time
from functools import lru_cache
from pathlib import Path
from uuid import UUID, uuid4

logging.disable(logging.CRITICAL)

from agentkit.apps import AgentkitSimpleApp  # noqa: E402
from agentkit.apps.simple_app.telemetry import Telemetry  # noqa: E402
from agentkit.apps.simple_app import simple_app_handlers  # noqa: E402


class MetadataTelemetry(Telemetry):
    def trace_agent(self, func, span, payload, headers):
        super().trace_agent(func, span, {"operation": "s03-lookup"}, {})

    def trace_agent_finish(self, func_result, exception):
        try:
            status = json.loads(func_result).get("status")
        except (ValueError, TypeError, AttributeError):
            status = None
        super().trace_agent_finish(
            json.dumps({"operation": "s03-lookup", "status": status}),
            RuntimeError("S03_INVOCATION_FAILED") if exception else None,
        )


simple_app_handlers.telemetry = MetadataTelemetry()
app = AgentkitSimpleApp()

ORDER_TOOL = "sample-order-tools_lookup_order"
DEMO_ORDER = "DEMO-1001"
ORDER_ID = re.compile(r"(?<![\w-])DEMO-[0-9]{4}(?![\w-])", re.IGNORECASE | re.ASCII)
ORDER_LOOKUP = re.compile(
    r"查询|查[一查下]|查\s*DEMO-|发货|物流|配送|状态|出库|寄出|送达|到货|"
    r"shipping|tracking|status",
    re.IGNORECASE,
)
ORDER_WRITE = re.compile(
    r"改|取消|退[款货]|删除|下单|更新|撤销|重[寄发]|确认收货|change|update|cancel|refund",
    re.IGNORECASE,
)
SESSION_TTL_SECONDS = 15 * 60
MAX_SESSIONS = 128
sessions: dict[str, tuple[str, str, float]] = {}


@lru_cache(maxsize=1)
def tracing():
    from veadk.tracing.telemetry.exporters.apmplus_exporter import APMPlusExporter
    from veadk.tracing.telemetry.opentelemetry_tracer import OpentelemetryTracer

    return OpentelemetryTracer(exporters=[APMPlusExporter()])


def normalize_tool_response(response):
    """Accept the same bounded JSON text representation as the MCP probe."""
    if not isinstance(response, dict) or response.get("isError") is not False:
        return response
    if response.get("structuredContent") is not None:
        return response
    blocks = response.get("content")
    if (
        not isinstance(blocks, list)
        or len(blocks) != 1
        or not isinstance(blocks[0], dict)
        or blocks[0].get("type") != "text"
        or not isinstance(blocks[0].get("text"), str)
        or len(blocks[0]["text"].encode()) > 8192
    ):
        return response
    try:
        payload = json.loads(blocks[0]["text"])
    except (ValueError, RecursionError):
        return response
    if not isinstance(payload, dict):
        return response
    return {**response, "structuredContent": payload}


def validate_lookup(calls, arguments, results, answer, expected_args, allowed_statuses):
    """Accept only one correlated lookup of the requested order."""
    if (
        calls != [ORDER_TOOL]
        or arguments != [expected_args]
        or len(results) != 1
        or results[0].get("name") != ORDER_TOOL
        or not isinstance(answer, str)
        or not answer.strip()
    ):
        raise RuntimeError("S03_TOOL_RESULT_MISSING")
    response = normalize_tool_response(results[0].get("response"))
    if not isinstance(response, dict) or response.get("isError") is not False:
        raise RuntimeError("S03_TOOL_RESULT_MISSING")
    content = response.get("structuredContent")
    if (
        not isinstance(content, dict)
        or content.get("order_id") != expected_args["order_id"]
        or content.get("status") not in allowed_statuses
    ):
        raise RuntimeError("S03_TOOL_RESULT_MISSING")


async def lookup(probe_id, order_id=DEMO_ORDER, *, allowed_statuses=("shipped",)):
    try:
        from runtime_model_key import configure_model_key
        from runtime_mcp_key import configure_mcp_key
    except ModuleNotFoundError:
        from engine.runtime_model_key import configure_model_key
        from engine.runtime_mcp_key import configure_mcp_key
    configure_model_key()
    configure_mcp_key()
    from google.adk.agents import RunConfig
    from google.adk.tools.mcp_tool.mcp_session_manager import (
        StreamableHTTPConnectionParams,
    )
    from google.adk.tools.mcp_tool.mcp_toolset import McpToolset
    from google.genai import types
    from veadk import Agent, Runner

    expected_args = {"order_id": order_id, "probe_id": probe_id}
    called = False

    def allow_lookup(tool, args, tool_context):
        nonlocal called
        if tool.name != ORDER_TOOL or args != expected_args or called:
            raise RuntimeError("S03_TOOL_ARGUMENTS_INVALID")
        called = True

    toolset = McpToolset(
        connection_params=StreamableHTTPConnectionParams(
            url=os.environ["MCP_GATEWAY_URL"],
            headers={"Authorization": "Bearer " + os.environ["MCP_GATEWAY_API_KEY"]},
            timeout=30,
        ),
        tool_filter=[ORDER_TOOL],
    )
    agent = Agent(
        name="s03_order_lookup",
        tools=[toolset],
        instruction=f"Call {ORDER_TOOL} exactly once with the supplied order_id and probe_id. "
        "Summarize only the returned shipping status in Chinese.",
        before_tool_callback=allow_lookup,
        model_provider="openai",
        model_name=os.environ["MODEL_AGENT_NAME"],
        model_api_key=os.environ["MODEL_AGENT_API_KEY"],
        model_api_base=os.environ["MODEL_AGENT_API_BASE"],
        model_extra_config={"extra_body": {"thinking": {"type": "disabled"}}},
        tracers=[tracing()],
    )
    runner = Runner(agent=agent, app_name="s03_order_lookup")
    calls, arguments, results, usages, answer = [], [], [], [], ""
    try:
        session = await runner.session_service.create_session(
            app_name=runner.app_name, user_id=runner.user_id
        )
        async for event in runner.run_async(
            user_id=runner.user_id,
            session_id=session.id,
            new_message=types.Content(
                role="user",
                parts=[
                    types.Part(
                        text=f"查询订单 {order_id} 的发货状态。probe_id={probe_id}"
                    )
                ],
            ),
            run_config=RunConfig(max_llm_calls=3),
        ):
            if event.error_code:
                raise RuntimeError("S03_MODEL_FAILED")
            for call in event.get_function_calls():
                calls.append(call.name)
                arguments.append(call.args)
            results.extend(
                {
                    "name": result.name,
                    "response": normalize_tool_response(result.response),
                }
                for result in event.get_function_responses()
            )
            usage = getattr(event, "usage_metadata", None)
            if usage:
                usages.append(usage.model_dump(mode="json"))
            if event.is_final_response() and event.content:
                answer = "".join(
                    part.text
                    for part in event.content.parts or []
                    if part.text and not part.thought
                )
    finally:
        await runner.close()
    validate_lookup(calls, arguments, results, answer, expected_args, allowed_statuses)
    return {
        "called_tools": calls,
        "tool_results": results,
        "answer": answer,
        "model_usage": usages,
    }


async def conversation(message, session_id, headers):
    now = time.monotonic()
    authorization = headers.get("authorization") or headers.get("Authorization") or ""
    caller = hashlib.sha256(authorization.strip().encode()).hexdigest()
    for expired in [key for key, (_, _, expiry) in sessions.items() if expiry <= now]:
        del sessions[expired]

    prior_order = None
    if session_id is not None:
        entry = sessions.get(session_id)
        if entry is None or not hmac.compare_digest(entry[0], caller):
            return {
                "apiVersion": "s03/v1",
                "status": "blocked",
                "code": "S03_SESSION_INVALID",
            }
        prior_order = entry[1]

    order_ids = {match.group().upper() for match in ORDER_ID.finditer(message)}
    output = {"called_tools": [], "tool_results": []}
    if ORDER_WRITE.search(message) or not (order_ids or ORDER_LOOKUP.search(message)):
        output.update(
            outcome="out_of_scope",
            answer="这里只支持查询示例订单的发货状态，无法执行这项操作。",
        )
    elif len(order_ids) > 1 or (not order_ids and "DEMO-" in message.upper()):
        output.update(
            outcome="needs_order_id",
            answer="请提供一个有效的示例订单号，例如 DEMO-1001。",
        )
    else:
        order_id = next(iter(order_ids), prior_order)
        if order_id is None:
            output.update(outcome="needs_order_id", answer="请提供要查询的订单号。")
        else:
            if session_id is None:
                if len(sessions) >= MAX_SESSIONS:
                    del sessions[next(iter(sessions))]
                session_id = str(uuid4())
            # Save only the chosen order before any await so concurrent turns cannot
            # overwrite a newer explicit order when a lookup finishes late.
            sessions.pop(session_id, None)
            sessions[session_id] = (caller, order_id, now + SESSION_TTL_SECONDS)
            if not ORDER_LOOKUP.search(message):
                output.update(
                    outcome="order_selected",
                    answer=f"已记录订单 {order_id}。你可以继续问发货状态。",
                )
            else:
                # Keep free-form text out of model and tool tracing.
                output = await lookup(
                    str(uuid4()), order_id, allowed_statuses=("shipped", "not_found")
                )
                status = output["tool_results"][0]["response"]["structuredContent"][
                    "status"
                ]
                answer = (
                    f"订单 {order_id} 已发货。"
                    if status == "shipped"
                    else f"未查到订单 {order_id}。"
                )
                output.update(outcome=status, answer=answer)

    result = {"apiVersion": "s03/v1", "status": "passed", "output": output}
    if session_id is not None:
        result["session_id"] = session_id
    return result


@app.entrypoint
async def run(payload: dict, headers: dict) -> dict:
    if payload == {"agentinfra_probe": "authentication-v1"}:
        return {"agentinfra_probe": "authentication-v1", "status": "ok"}
    blocked = {"apiVersion": "s03/v1", "status": "blocked"}
    if not isinstance(payload, dict):
        return {**blocked, "code": "S03_INPUT_INVALID"}
    try:
        if payload.keys() == {"probe_id"}:
            identifier = str(UUID(payload["probe_id"]))
            message = None
        elif payload.keys() in ({"input"}, {"input", "session_id"}):
            message = payload["input"]
            if (
                not isinstance(message, str)
                or len(message) > 1000
                or not message.strip()
                or "\x00" in message
            ):
                return {**blocked, "code": "S03_INPUT_INVALID"}
            identifier = (
                str(UUID(payload["session_id"])) if "session_id" in payload else None
            )
        else:
            return {**blocked, "code": "S03_INPUT_INVALID"}
    except (ValueError, TypeError, AttributeError):
        return {**blocked, "code": "S03_INPUT_INVALID"}

    try:
        if message is not None:
            return await conversation(message.strip(), identifier, headers)
        result = await lookup(identifier)
        return {
            "apiVersion": "s03/v1",
            "status": "passed",
            "probe_id": identifier,
            "output": result,
            "application_sha256": hashlib.sha256(
                Path(__file__).read_bytes()
            ).hexdigest(),
        }
    except Exception:
        return {**blocked, "code": "S03_INVOCATION_FAILED"}


@app.ping
def ping():
    return "pong"


if __name__ == "__main__":
    tracing()
    app.run(host="0.0.0.0", port=8000)
