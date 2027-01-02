"""Compare the same read-only MCP request on a local service or an authorized gateway."""

import argparse
import asyncio
import json
import logging
import os
import socket
import sys
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

sys.path.insert(1, str(Path(__file__).resolve().parents[3]))
from engine.provision.identity_credentials import (
    IdentityKeyUnavailable,
    managed_api_key,
)
from engine.verify.mcp_probe import http_status, session, tool_reply


FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "probe.json"


def managed_gateway_key(provider_name: str) -> str:
    try:
        region, workload_pool, workload, credential_pool = (
            os.environ[name].strip()
            for name in (
                "AGENTKIT_REGION",
                "AGENTKIT_WORKLOAD_POOL",
                "AGENTKIT_WORKLOAD",
                "AGENTKIT_POOL",
            )
        )
        if not all((region, workload_pool, workload, credential_pool)):
            raise ValueError

    except (KeyError, ValueError):
        raise IdentityKeyUnavailable("identity_config") from None
    key, _ = managed_api_key(
        region, workload_pool, workload, credential_pool, provider_name
    )
    return key


def check(name: str, status: str, **evidence) -> dict:
    return {"check": name, "status": status, **evidence}


def error_category(error: BaseException) -> str:
    """Classify nested SDK failures without persisting exception text or URLs."""
    pending, seen, categories = [error], set(), set()
    while pending and len(seen) < 64:
        item = pending.pop()
        if id(item) in seen:
            continue
        seen.add(id(item))
        if isinstance(item, BaseExceptionGroup):
            pending.extend(item.exceptions)
        if item.__cause__ is not None:
            pending.append(item.__cause__)
        elif item.__context__ is not None:
            pending.append(item.__context__)
        for kind, category in (
            (socket.gaierror, "dns"),
            (httpx.HTTPStatusError, "http"),
            (httpx.TimeoutException, "timeout"),
            (TimeoutError, "timeout"),
            (httpx.ConnectError, "connection"),
            (httpx.ProtocolError, "protocol"),
            (ValueError, "invalid_result"),
        ):
            if isinstance(item, kind):
                categories.add(category)
                break
    if "dns" in categories:
        return "dns"
    return next(iter(categories)) if len(categories) == 1 else "unknown"


def https_endpoint(url_var: str) -> str:
    url = os.getenv(url_var, "")
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Set an HTTPS endpoint")
    return url


def gateway_inputs() -> tuple[str, str, str]:
    url = https_endpoint("MCP_SERVICE_URL")
    provider = os.getenv("AGENTKIT_GATEWAY_API_KEY_PROVIDER")
    if provider is not None:
        if not provider.strip():
            raise IdentityKeyUnavailable("identity_config")
        token = managed_gateway_key(provider.strip())
    else:
        token = os.getenv("MCP_SERVICE_API_KEY", "")
    if not token:
        raise ValueError("Set the Gateway caller credential")
    return url, token, os.getenv("MCP_GATEWAY_TOOL_NAME", "lookup_order")


async def invoke(
    url, token, tool_name, arguments, expected_tools, expected_answer, mode
):
    probe_id = str(uuid4())
    results = []
    stage = "initialize"
    try:
        from gateway_http import async_transport

        async with session(url, token, transport=async_transport()) as client:
            await client.initialize()
            if mode == "missing_token":
                results.append(check(mode, "fail", stage=stage, probe_id=probe_id))
                return results
            stage = "tools_list"
            discovered = await client.list_tools()
            if discovered.nextCursor:
                return [
                    check(
                        "tool_discovery",
                        "blocked",
                        reason="Expected a single page of sample tools",
                    )
                ]
            if mode == "allow":
                names = sorted(tool.name for tool in discovered.tools)
                results.append(
                    check(
                        "tool_discovery",
                        "pass" if names == sorted(expected_tools) else "fail",
                    )
                )
            stage = "tools_call"
            reply = await client.call_tool(
                tool_name, {**arguments, "probe_id": probe_id}
            )
            if mode == "restricted":
                status = "blocked" if reply.isError else "fail"
                results.append(check(mode, status, stage=stage, probe_id=probe_id))
                return results
            payload = tool_reply(reply)
            status = (
                "pass" if not reply.isError and payload == expected_answer else "fail"
            )
            results.append(check("allowed_call", status, probe_id=probe_id))
    except Exception as error:
        status = http_status(error)
        refused = status in {401, 403}
        if mode == "missing_token":
            verdict = "pass" if refused and stage == "initialize" else "blocked"
        elif mode == "restricted":
            verdict = "pass" if status == 403 and stage == "tools_call" else "blocked"
        else:
            verdict = "fail"
        results.append(
            check(
                mode,
                verdict,
                stage=stage,
                http_status=status,
                probe_id=probe_id,
                error_category=error_category(error),
            )
        )
    return results


async def probe(target: str) -> dict:
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    url = f"http://127.0.0.1:{int(os.getenv('MCP_LOCAL_PORT', '8086'))}/mcp"
    token = os.getenv("MCP_BACKEND_API_KEY", "")
    name = "lookup_order"
    expected_tools = fixture["direct_tools"]
    results = []
    try:
        if target == "gateway":
            url, token, name = await asyncio.to_thread(gateway_inputs)
            expected_tools = [name]
        elif target == "validation_backend":
            url = https_endpoint("MCP_BACKEND_URL")
            if not token:
                raise ValueError("Set the backend credential")
    except IdentityKeyUnavailable as error:
        return {
            "target": target,
            "checks": [check("credential_binding", "blocked", stage=str(error))],
        }
    except ValueError:
        return {
            "target": target,
            "checks": [
                check(
                    "connection_input",
                    "blocked",
                    reason="Set an HTTPS endpoint and its key in the environment",
                )
            ],
        }

    # Bound each protocol run as well as its individual HTTP operations.
    async def run(key, mode):
        try:
            async with asyncio.timeout(25):
                return await invoke(
                    url,
                    key,
                    name,
                    fixture["request"],
                    expected_tools,
                    fixture["result"],
                    mode,
                )
        except TimeoutError:
            return [check(mode, "blocked", reason="Probe timed out")]

    results.extend(await run(token, "allow"))
    if token:
        results.extend(await run("", "missing_token"))
    if target == "gateway":
        restricted = os.getenv("MCP_RESTRICTED_API_KEY", "")
        if restricted and restricted != token:
            results.extend(await run(restricted, "restricted"))
        else:
            results.append(
                check(
                    "restricted",
                    "blocked",
                    reason="Provide a distinct authenticated identity without tool access",
                )
            )
        results.append(
            check(
                "audit_and_backend",
                "blocked",
                reason="Correlate gateway audit and backend records in the validation environment",
            )
        )
    return {"target": target, "checks": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.set_defaults(target="local_backend")
    targets = parser.add_mutually_exclusive_group()
    targets.add_argument(
        "--gateway",
        dest="target",
        action="store_const",
        const="gateway",
        help="Use the configured AgentKit Gateway endpoint",
    )
    targets.add_argument(
        "--backend",
        dest="target",
        action="store_const",
        const="validation_backend",
        help="Use the approved HTTPS validation backend directly",
    )
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    report = asyncio.run(probe(args.target))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    statuses = {entry["status"] for entry in report["checks"]}
    raise SystemExit(1 if "fail" in statuses else 2 if "blocked" in statuses else 0)
