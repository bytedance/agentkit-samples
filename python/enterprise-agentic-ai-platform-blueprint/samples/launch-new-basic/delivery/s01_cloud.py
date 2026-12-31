"""S01 Runtime data-plane acceptance; shared read-only probes live in engine.provision.cloud."""

import base64
from contextlib import contextmanager
import json
from pathlib import Path
import re
import subprocess
import tempfile
import time
import uuid

import volcenginesdkapmplusserver as apm
import volcenginesdkcr as cr

from engine.provision.cloud import (
    Cloud as Cloud,
    TIMEOUT,
    cloud_call,
    request_id,
    trusted_url,
    verify_model_envs,
)
from engine.verify.data_plane import (
    S01_SMOKE_MARKER,
    S01_SMOKE_PROMPT,
    runtime_http as http,
    runtime_key,
    runtime_reply,
)
from engine.errors import Blocked, emit, require


def docker_ready(env):
    from engine.bootstrap import setup

    try:
        setup.engine(env)
    except setup.Blocked as exc:
        require(False, str(exc))
    result = subprocess.run(
        ["docker", "buildx", "version"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=30,
    )
    require(result.returncode == 0, "DOCKER_BUILDX_UNAVAILABLE")


def docker_context(env):
    def docker(*args):
        result = subprocess.run(
            ["docker", *args],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
        )
        require(result.returncode == 0, "DOCKER_CONTEXT_OR_BUILDX_UNAVAILABLE")
        return result.stdout.decode().strip()

    buildx = Path(
        docker(
            "info",
            "--format",
            '{{range .ClientInfo.Plugins}}{{if eq .Name "buildx"}}{{.Path}}{{end}}{{end}}',
        )
    )
    require(buildx.is_file(), "DOCKER_BUILDX_UNAVAILABLE")
    host = env.get("DOCKER_HOST") if not env.get("DOCKER_CONTEXT") else None
    host = host or docker(
        "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"
    )
    # Preserve named-context TLS material by using the original config for non-local engines.
    require(host.startswith(("unix://", "npipe://")), "LOCAL_DOCKER_ENGINE_REQUIRED")
    return host, buildx


@contextmanager
def docker_auth(image, cloud, tf, context):
    if not image:
        yield []
        return
    original = tf.env.copy()
    host, buildx = context
    token = cloud_call(
        "CR_TEMPORARY_AUTH",
        cloud.cr.get_authorization_token,
        cr.GetAuthorizationTokenRequest(
            registry=image["registry"], expires_at=int(time.time()) + 1800
        ),
        **TIMEOUT,
    )
    require(bool(token.username and token.token), "CR_TOKEN_EMPTY")
    registry_host = f"{image['registry']}-{cloud.config['region']}.cr.volces.com"
    auth = base64.b64encode(f"{token.username}:{token.token}".encode()).decode()
    with tempfile.TemporaryDirectory(prefix="s01-docker-") as tmp:
        root = Path(tmp)
        (root / "cli-plugins").mkdir()
        (root / "cli-plugins/docker-buildx").symlink_to(buildx)
        (root / "config.json").write_text(
            json.dumps({"auths": {registry_host: {"auth": auth}}})
        )
        tf.env.pop("DOCKER_CONTEXT", None)
        tf.env.pop("BUILDX_BUILDER", None)
        tf.env.update(DOCKER_HOST=host, DOCKER_CONFIG=tmp)
        try:
            yield [token.token, auth]
        finally:
            tf.env.clear()
            tf.env.update(original)


def readiness_http(endpoint, path, key=None, *, expected, attempts=1, prompt=None):
    """Wait only for temporary routing errors; an unauthorized success fails immediately."""
    require(type(attempts) is int and 1 <= attempts <= 11, "READINESS_ATTEMPTS_INVALID")
    for attempt in range(attempts):
        result = http(endpoint, path, key, prompt)
        status, req, _ = result
        emit(
            "runtime_readiness_probe",
            path=path,
            http=status,
            request_id=req,
            attempt=attempt + 1,
        )
        if (
            status in expected
            or status not in (404, 502, 503, 504)
            or attempt == attempts - 1
        ):
            return result
        time.sleep(3)


def model_result(raw):
    return runtime_reply(raw, S01_SMOKE_MARKER)


def verify(
    cloud,
    values,
    expected_model_key,
    *,
    require_trace=True,
    readiness_attempts=1,
    evidence_directory=None,
):
    rid = values["runtime_id"]
    require(
        isinstance(rid, str) and re.fullmatch(r"r-[A-Za-z0-9-]+", rid),
        "RUNTIME_ID_FORMAT",
    )
    obj, _, headers = cloud.agent("GetRuntime", {"RuntimeId": rid})
    require(
        obj["RuntimeId"] == rid
        and obj["Name"] == "s01-" + cloud.config["delivery_run"]
        and obj["RoleName"] == cloud.config["runtime_deployment"]["role_name"]
        and obj["ArtifactUrl"] == values["runtime_image_tag"]
        and obj["Status"] == "Ready"
        and obj["CurrentVersionType"] == "Formal"
        and obj["CurrentVersionNumber"] > 0
        and obj["ApmplusEnable"] is True,
        "RUNTIME_READBACK_MISMATCH",
    )
    gateway_id = cloud.config.get("runtime_gateway_id")
    if gateway_id:
        require(
            obj.get("GatewayMode") == "Exclusive"
            and obj.get("GatewayInstanceId") == gateway_id,
            "S01_RUNTIME_GATEWAY_READBACK_MISMATCH",
        )
    expected = {row["Key"]: row["Value"] for row in values["runtime_model_envs"]}
    actual = {row["Key"]: row["Value"] for row in obj.get("Envs") or []}
    reference = values.get("consumer_reference")
    consumer_key_binding = verify_model_envs(
        actual,
        expected,
        expected_model_key,
        reference=reference,
        region=cloud.config.get("region"),
        require_role_reference=reference is not None,
    )
    endpoint = trusted_url(obj["Endpoint"])
    require(
        endpoint == trusted_url(values["runtime_endpoint"])
        and any(
            row.get("NetworkType") == "public"
            and row.get("Endpoint", "").rstrip("/") == endpoint
            for row in obj.get("NetworkConfigurations") or []
        ),
        "RUNTIME_PUBLIC_ENDPOINT_MISMATCH",
    )
    key = runtime_key(obj)
    prompt = S01_SMOKE_PROMPT
    from engine.verify.data_plane import exchange
    from engine.verify import security_probe as security

    require(
        evidence_directory is not None, "AUTHENTICATION_EVIDENCE_DIRECTORY_REQUIRED"
    )
    ready_at = time.monotonic()
    probes = []

    def send():
        nonce = uuid.uuid4().hex
        headers = {
            **security.HEADERS,
            "User-Agent": f"agentinfra-s01-denial-{nonce}",
            "traceparent": f"00-{nonce}-{uuid.uuid4().hex[:16]}-01",
        }
        start = time.time_ns() // 1_000_000
        result = exchange(
            endpoint + "/invoke",
            data=security.BODY,
            headers=headers,
            read_error_body=True,
            return_headers=True,
            use_proxy=True,
        )
        probes.append((headers, start, time.time_ns() // 1_000_000))
        return result

    denial = security.check(
        send,
        evidence_directory,
        security.target("s01", rid, endpoint, version=obj["CurrentVersionNumber"]),
        secrets=(key, expected_model_key),
        ready_at=ready_at,
    )
    negative = denial["http"]
    health, health_id, _ = readiness_http(
        endpoint, "/health", key, expected=(200,), attempts=readiness_attempts
    )
    if health in (404, 405):
        health, health_id, _ = http(endpoint, "/ping", key)
    require(health == 200, "RUNTIME_HEALTH_FAILED")
    trace_id, started = uuid.uuid4().hex, int(time.time())
    status, invoke_id, body = http(endpoint, "/invoke", key, prompt, trace_id)
    require(status == 200 and invoke_id, "RUNTIME_INVOKE_FAILED")
    denial_audit = {"http": negative, "request_id": denial.get("request_id")}
    if gateway_id:
        try:
            from engine.verify.gateway_audit import (
                read_runtime_gateway,
                read_denial_audit,
            )

            gateway, gateway_request = read_runtime_gateway(
                cloud, cloud.config["region"], gateway_id, scenario="S01"
            )
            audit = read_denial_audit(
                gateway,
                cloud.config["region"],
                endpoint,
                probes,
                negative,
                scenario="S01",
            )
            audit["gateway_read_request_id"] = gateway_request
            denial_audit = {
                **audit,
                "http": negative,
                "request_id": denial.get("request_id"),
            }
        except Blocked as exc:
            denial_audit = {
                "http": negative,
                "request_id": denial.get("request_id"),
                "status": "blocked",
                "code": str(exc),
            }
    tokens = model_result(body)
    model = cloud.config["model_route"]["model_name"]
    evidence = dict(
        runtime_id=rid,
        runtime_version=obj["CurrentVersionNumber"],
        endpoint=endpoint,
        runtime_read_request_id=request_id(headers),
        health_http=health,
        health_request_id=health_id,
        no_credential_http=negative,
        denial=denial_audit,
        invoke_http=status,
        invoke_request_id=invoke_id,
        marker="S01_OK",
        model=model,
        total_tokens=tokens,
        trace_id=trace_id,
        consumer_key_binding=consumer_key_binding,
        accepted_at_unix=int(time.time()),
    )
    if not require_trace:
        return dict(
            evidence,
            trace_status="not-verified",
            trace_code="OPTIONAL_TRACE_NOT_REQUESTED",
        ), key
    trace_api = apm.APMPLUSSERVERApi(cloud.api)
    trace_req = apm.GetTraceDetailRequest(trace_id=trace_id, suggest_time=started)
    mismatch_observed = False
    for attempt in range(8):
        try:
            out, _, h = trace_api.get_trace_detail_with_http_info(
                trace_req, _return_http_data_only=False, **TIMEOUT
            )
        except Exception:
            out = None
        if (
            out
            and out.trace
            and out.summary
            and out.trace.trace_id == trace_id
            and out.summary.span_nums
        ):
            matches = out.trace.service_name.startswith(
                rid + "."
            ) and model in json.dumps(out.trace.to_dict(), default=str)
            require(not out.summary.error_span_ids, "TRACE_HAS_ERROR")
            if not matches:
                # Spans may arrive before their model attributes. Retain the bound
                # and reject a mismatch that remains after the final query.
                mismatch_observed = True
                if attempt < 7:
                    time.sleep(3)
                continue
            return dict(
                evidence,
                trace_status="passed",
                trace_spans=out.summary.span_nums,
                trace_request_id=request_id(h),
            ), key
        if attempt < 7:
            time.sleep(3)
    raise Blocked(
        "TRACE_RUNTIME_OR_MODEL_MISMATCH" if mismatch_observed else "TRACE_NOT_FOUND"
    )
