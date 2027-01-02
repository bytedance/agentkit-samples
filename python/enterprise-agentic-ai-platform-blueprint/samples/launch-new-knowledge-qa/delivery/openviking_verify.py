"""Focused S04 acceptance after the approved employee has signed in."""

import json
import re
import time
from uuid import UUID, uuid4

import httpx

from engine.provision.cloud import trusted_url
from hosted_verify import list_trace_spans, receipt, require
from openviking_client import descendant


def wait_for_memory(recall, attempts=12, delay=5):
    """Wait for asynchronous OpenViking extraction to become searchable."""
    for _ in range(attempts):
        if uri := recall("recall_after"):
            return uri
        time.sleep(delay)
    raise RuntimeError("S04_OV_MEMORY_NOT_RECALLED")


def ready_runtimes(cloud, expected):
    """Check the two published Runtime bindings before opening the employee login."""
    cloud.account()
    endpoints, runtimes = {}, {}
    require(set(expected["runtimes"]) == {"writer", "reader"}, "S04_OV_RUNTIME_COUNT")
    settings, identity = expected["openviking"], expected["identity"]
    for name, target in expected["runtimes"].items():
        row, status, headers = cloud.agent("GetRuntime", {"RuntimeId": target["id"]})
        authorizer = (row.get("AuthorizerConfiguration") or {}).get(
            "CustomJwtAuthorizer"
        ) or {}
        require(
            status == 200
            and row.get("RuntimeId") == target["id"]
            and row.get("Status") == "Ready"
            and row.get("CurrentVersionType") == "Formal"
            and row.get("ArtifactUrl") == expected["image_tag"]
            and row.get("SessionStoreId") == expected["session_store_id"]
            and row.get("RoleName") == expected["role_name"]
            and not row.get("KnowledgeId")
            and authorizer.get("DiscoveryUrl") == identity["discovery"]
            and authorizer.get("AllowedClients") == [identity["client_id"]],
            "S04_OV_RUNTIME_BINDING",
        )
        raw_env = row.get("Envs") or []
        env = {
            item["Key"]: item["Value"]
            for item in (json.loads(raw_env) if isinstance(raw_env, str) else raw_env)
        }
        require(
            env.get("S04_KNOWLEDGE_BACKEND") == "openviking"
            and env.get("S04_ALLOWED_SUBJECT") == identity["allowed_subject"]
            and env.get("S04_OIDC_CLIENT") == identity["client_id"]
            and all(
                env.get("S04_OPENVIKING_" + k.upper()) == v for k, v in settings.items()
            ),
            "S04_OV_RUNTIME_CONFIGURATION",
        )
        endpoints[name] = trusted_url(row["Endpoint"])
        require(
            endpoints[name] == trusted_url(target["endpoint"]),
            "S04_OV_RUNTIME_ENDPOINT",
        )
        runtimes[name] = {
            "id": target["id"],
            "version": row.get("CurrentVersionNumber"),
            "receipt": receipt(headers),
        }
    require(
        endpoints["writer"] != endpoints["reader"], "S04_OV_DISTINCT_RUNTIMES_REQUIRED"
    )
    return endpoints, runtimes


def verify(
    cloud,
    expected,
    token,
    checkpoint,
    *,
    expires_at=None,
    denied_token=None,
    verify_memory=True,
    evidence_directory=None,
):
    """The caller supplies a fresh verified OIDC token in memory and a private checkpoint."""

    def inside_window():
        require(
            expires_at is None or time.time() < expires_at,
            "S04_OV_ACCEPTANCE_WINDOW_EXPIRED",
        )

    inside_window()
    require(isinstance(token, str) and bool(token), "S04_OV_LOGIN_REQUIRED")
    require(
        denied_token is None
        or isinstance(denied_token, str)
        and 0 < len(denied_token)
        and denied_token != token,
        "S04_OV_DISTINCT_SUBJECT_TOKENS_REQUIRED",
    )
    endpoints, runtimes = ready_runtimes(cloud, expected)
    result = {
        "schemaVersion": "s04-openviking-evidence/v1",
        "status": "partial",
        "runtimes": runtimes,
        "requests": [],
    }
    checkpoint(result)
    settings = expected["openviking"]
    with httpx.Client(
        timeout=httpx.Timeout(120, connect=10), trust_env=False, follow_redirects=False
    ) as http:

        def invoke(node, label, payload, codes, bearer=token):
            inside_window()
            trace = uuid4().hex
            started = int(time.time())
            headers = {"traceparent": f"00-{trace}-{uuid4().hex[:16]}-01"}
            if bearer is not None:
                headers["Authorization"] = "Bearer " + bearer
            out = http.post(endpoints[node] + "/invoke", headers=headers, json=payload)
            entry = {
                "step": label,
                "runtime": node,
                "status": out.status_code,
                "request_id": receipt(out.headers, required=False),
                "trace_id": trace,
                "started_at": started,
            }
            result["requests"].append(entry)
            checkpoint(result)
            require(out.status_code in codes, "S04_OV_" + label.upper() + "_HTTP")
            if bearer is None:
                return {}
            body = out.json()
            require(body.get("trace_id") == trace, "S04_OV_TRACE_MISMATCH")
            for field in (
                "openviking_receipt",
                "openviking_receipts",
                "openviking_commit_trace",
            ):
                if field in body:
                    entry[field] = body[field]
            checkpoint(result)
            return body

        if evidence_directory is None:
            invoke(
                "writer",
                "anonymous",
                {"op": "recall", "input": "报表主题偏好"},
                {401, 403},
                None,
            )
        else:
            from engine.verify import security_probe as security

            writer = expected["runtimes"]["writer"]["id"]
            identity = security.target(
                "s04",
                writer,
                endpoints["writer"],
                version=runtimes["writer"]["version"],
            )
            denied = security.check(
                lambda: security.httpx_response(http, endpoints["writer"] + "/invoke"),
                evidence_directory,
                identity,
                secrets=(token, denied_token),
            )
            result["requests"].append(
                {
                    "step": "anonymous",
                    "runtime": "writer",
                    "status": denied["http"],
                    "request_id": denied["request_id"],
                    "started_at": int(time.time()),
                }
            )
            checkpoint(result)
        faq = invoke(
            "writer", "faq", {"op": "create", "input": "报销最晚什么时候提交？"}, {200}
        )
        answer = faq.get("output") or {}
        source = answer.get("source") or {}
        require(
            faq.get("knowledge_backend") == "openviking"
            and answer.get("status") == "answered"
            and source.get("id") == "expense-deadline"
            and "30 个自然日" in answer.get("answer", "")
            and descendant(source.get("uri"), settings["knowledge_uri"]),
            "S04_OV_KNOWLEDGE_NOT_VERIFIED",
        )
        result["knowledge_source"] = source["uri"]
        result["knowledge_source_id"] = source["id"]
        session_id = str(UUID(faq["session_id"]))
        restored = invoke(
            "reader", "session_read", {"op": "read", "session_id": session_id}, {200}
        )
        require(
            restored.get("session_id") == session_id
            and restored.get("marker") == faq["marker"]
            and restored.get("boot") != faq["boot"],
            "S04_OV_SESSION_STORE_READBACK",
        )
        if denied_token is not None:
            denied = invoke(
                "reader",
                "denied",
                {"op": "read", "session_id": session_id},
                {403},
                denied_token,
            )
            require(denied.get("error") == "forbidden", "S04_OV_WRONG_DENY_SOURCE")
            missing = invoke(
                "reader", "missing", {"op": "read", "session_id": str(uuid4())}, {404}
            )
            require(
                missing.get("error") == "session_not_found",
                "S04_OV_MISSING_SESSION_RESPONSE",
            )
        unknown = invoke(
            "writer",
            "unknown",
            {"op": "create", "input": "请用诗歌描述宇宙的边缘"},
            {200},
        )
        require(
            unknown.get("output", {}).get("status") == "needs_human"
            and unknown["output"].get("source") is None
            and "session_id" not in unknown,
            "S04_OV_UNKNOWN_ANSWER",
        )
        result["requests"][-1]["needs_human_without_source"] = True
        checkpoint(result)

        def memory():
            marker = "S04P" + uuid4().hex[:8].upper()
            query = "我喜欢的每周报表主题颜色和标识：" + marker

            def recall(label):
                replied = invoke(
                    "reader", label, {"op": "recall", "input": query}, {200}
                )
                rows = replied.get("memories")
                require(
                    isinstance(rows, list)
                    and all(
                        isinstance(row, dict)
                        and descendant(
                            row.get("uri"),
                            f"viking://user/{settings['user_id']}/memories",
                        )
                        and isinstance(row.get("content"), str)
                        for row in rows
                    ),
                    "S04_OV_MEMORY_SCOPE",
                )
                return next(
                    (
                        row["uri"]
                        for row in rows
                        if re.search(
                            rf"(?<![A-Z0-9]){marker}(?![A-Z0-9])",
                            row["content"],
                            re.IGNORECASE,
                        )
                        and "紫" in row["content"]
                    ),
                    None,
                )

            require(recall("recall_before") is None, "S04_OV_MEMORY_ALREADY_EXISTS")
            submitted = invoke(
                "writer",
                "remember",
                {
                    "op": "remember",
                    "input": f"请记住我的固定偏好：每周报表主题一律使用紫色，偏好标识是 {marker}。",
                },
                {202},
            )
            require(
                submitted.get("status") == "accepted" and submitted.get("task_id"),
                "S04_OV_COMMIT_NOT_ACCEPTED",
            )
            result["memory_task_id"] = submitted["task_id"]
            checkpoint(result)
            for _ in range(18):
                task = invoke(
                    "reader",
                    "memory_status",
                    {"op": "memory_status", "task_id": submitted["task_id"]},
                    {200},
                )
                if task.get("status") in {"completed", "failed"}:
                    break
                time.sleep(4)
            require(
                task.get("status") == "completed"
                and task.get("memories_extracted", 0) > 0,
                "S04_OV_MEMORY_NOT_EXTRACTED",
            )
            result["memories_extracted"] = task["memories_extracted"]
            checkpoint(result)
            result["memory_source"] = wait_for_memory(recall)
            checkpoint(result)

        if verify_memory:
            memory()

    trace_steps = [("faq", "s04.knowledge.retrieve")]
    if verify_memory:
        trace_steps += [
            ("remember", "s04.memory.remember"),
            ("recall_after", "s04.memory.recall"),
        ]
    if denied_token is not None:
        trace_steps += [
            ("session_read", "s04.session.read"),
            ("denied", "s04.auth"),
            ("unknown", "s04.auth"),
        ]
    for step, span_name in trace_steps:
        request = next(
            row for row in reversed(result["requests"]) if row["step"] == step
        )
        runtime = result["runtimes"][request["runtime"]]["id"]
        upstream = request.get("openviking_receipt")
        for _ in range(15):
            spans, headers = list_trace_spans(
                cloud, request["trace_id"], request["started_at"]
            )
            app = {
                s["OperationName"]: s
                for s in spans
                if s.get("TraceId") == request["trace_id"]
                and (s.get("ServiceName") or "").startswith(runtime + ".")
            }
            root, span = app.get("s04.invoke"), app.get(span_name)
            if root and span and span.get("ParentSpanId") == root["SpanId"]:
                tags = span.get("Tags") or {}
                if upstream and tags.get("s04.openviking.receipt") != upstream:
                    continue
                if step == "remember":
                    if any(
                        value and tags.get(f"s04.openviking.{name}.receipt") != value
                        for name, value in request["openviking_receipts"].items()
                    ):
                        continue
                request["list_span_receipt"] = receipt(headers)
                checkpoint(result)
                break
            time.sleep(3)
        else:
            raise RuntimeError("S04_OV_TRACE_NOT_CORRELATED")
    result["status"] = "passed"
    checkpoint(result)
    return result
