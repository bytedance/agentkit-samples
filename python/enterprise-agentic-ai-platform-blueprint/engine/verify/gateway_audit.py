"""Read and correlate a Runtime Gateway KeyAuth denial with its TLS access log."""

import json
import os
import re
import time
from urllib.parse import urlsplit


def read_runtime_gateway(cloud, region, gateway_id, *, require_logs=True, scenario):
    from engine.provision.cloud import request_id
    from engine.errors import require

    require(
        isinstance(gateway_id, str) and re.fullmatch(r"g-[A-Za-z0-9]+", gateway_id),
        f"{scenario}_EXCLUSIVE_RUNTIME_GATEWAY_ID_INVALID",
    )
    response, status, headers = cloud.agent(
        "GetGatewayInstance", {"GatewayInstanceId": gateway_id}
    )
    gateway = response.get("GatewayInstance", response)
    log = gateway.get("LogSpec") or {}
    receipt = request_id(headers)
    require(
        status == 200
        and receipt
        and gateway.get("GatewayInstanceId") == gateway_id
        and gateway.get("Type") == "Exclusive"
        and gateway.get("Region") == region
        and gateway.get("Status") == "Running"
        and gateway.get("EnablePublicNetwork") is True
        and "RuntimeGateway" in (gateway.get("GatewayInstanceTypes") or []),
        f"{scenario}_EXCLUSIVE_RUNTIME_GATEWAY_NOT_READY",
    )
    require(
        not require_logs
        or (
            gateway.get("ApigGatewayId")
            and log.get("Enable") is True
            and log.get("TopicId")
        ),
        f"{scenario}_RUNTIME_GATEWAY_LOGS_REQUIRED",
    )
    return gateway, receipt


def match_denial_audit(
    events, apig_gateway_id, endpoint, headers, status, *, gateway_instance_id=None
):
    if not isinstance(apig_gateway_id, str) or not apig_gateway_id or status != 401:
        return None
    target = urlsplit(endpoint.rstrip("/") + "/invoke")
    expected_ids = {
        "gateway_id": apig_gateway_id,
        "gateway_instance_id": gateway_instance_id,
    }

    def same_gateway(row):
        actual = {
            key: row[key] for key in expected_ids if row.get(key) not in (None, "", "-")
        }
        return bool(actual) and all(
            expected_ids[key] == value for key, value in actual.items()
        )

    matches = [
        row
        for row in events
        if isinstance(row, dict)
        and same_gateway(row)
        and row.get("user_agent") == headers["User-Agent"]
        and row.get("trace_id") == headers["traceparent"]
        and row.get("authority") == target.netloc
        and row.get("path") == target.path
        and row.get("method") == "POST"
        and str(row.get("response_code")) == str(status)
        and row.get("response_code_details") == "key_auth:missing_key"
    ]
    if len(matches) != 1:
        return None
    audit_id = matches[0].get("request_id")
    return (
        audit_id
        if isinstance(audit_id, str)
        and re.fullmatch(r"[A-Za-z0-9_.-]{6,128}", audit_id)
        else None
    )


def read_denial_audit(gateway, region, endpoint, probes, status, *, scenario):
    log = gateway.get("LogSpec") or {}
    topic = log.get("TopicId")
    if log.get("Enable") is not True or not isinstance(topic, str) or not topic:
        return {
            "status": "blocked",
            "code": f"{scenario}_RUNTIME_GATEWAY_LOGS_REQUIRED",
        }
    if status != 401 or not probes:
        return {"status": "blocked", "code": f"{scenario}_DENIAL_LAYER_MISMATCH"}
    query_ids = []
    headers, started_ms, ended_ms = probes[-1]
    probe = {
        "gateway_instance_id": gateway.get("GatewayInstanceId"),
        "apig_gateway_id": gateway.get("ApigGatewayId"),
        "client_traceparent": headers["traceparent"],
        "client_user_agent": headers["User-Agent"],
        "probe_started_ms": started_ms,
        "probe_ended_ms": ended_ms,
    }
    try:
        from volcengine.tls.TLSService import TLSService
        from volcengine.tls.tls_requests import SearchLogsRequest

        client = TLSService(
            f"tls-{region}.volces.com",
            os.environ["VOLCENGINE_ACCESS_KEY"],
            os.environ["VOLCENGINE_SECRET_KEY"],
            region,
            os.getenv("VOLCENGINE_SESSION_TOKEN"),
            timeout=12,
        )
        for attempt in range(5):
            response = client.search_logs(
                SearchLogsRequest(
                    topic_id=topic,
                    query=json.dumps(headers["User-Agent"]),
                    start_time=started_ms - 2000,
                    end_time=ended_ms + 5000,
                    limit=25,
                )
            )
            query_ids.append(response.get_request_id())
            result = response.get_search_result()
            if (
                query_ids[-1]
                and result.get_result_status() == "complete"
                and result.get_list_over() is True
            ):
                audit_id = match_denial_audit(
                    result.get_logs() or [],
                    gateway.get("ApigGatewayId"),
                    endpoint,
                    headers,
                    status,
                    gateway_instance_id=gateway.get("GatewayInstanceId"),
                )
                if audit_id:
                    return {
                        "status": "passed",
                        "source": "TLS.SearchLogs",
                        "audit_id": audit_id,
                        **probe,
                        "query_request_ids": [rid for rid in query_ids if rid],
                    }
            if attempt < 4:
                time.sleep(3)
    except Exception:
        return {
            "status": "blocked",
            "code": f"{scenario}_GATEWAY_AUDIT_QUERY_FAILED",
            **probe,
            "query_request_ids": [rid for rid in query_ids if rid],
        }
    return {
        "status": "blocked",
        "code": f"{scenario}_GATEWAY_AUDIT_CORRELATION_INCOMPLETE",
        **probe,
        "query_request_ids": [rid for rid in query_ids if rid],
    }
