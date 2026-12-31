"""Runtime release facts and saved plans; never access Terraform State contents."""

import json
import re

from engine.provision.authorization import finish_attempt
from engine.errors import Blocked, digest, require
from engine.provision.terraform import scan


def zero_plan_valid(parsed):
    return (
        not parsed.get("errored")
        and not parsed.get("deferred_changes")
        and parsed.get("complete") is not False
        and not parsed.get("resource_drift")
        and all(
            row["change"]["actions"] == ["no-op"]
            or row.get("mode") == "data"
            and row["change"]["actions"] == ["read"]
            for row in parsed.get("resource_changes", [])
        )
    )


def model_binding(runtime, route, key, *, reference=None, region=None):
    from engine.provision.cloud import verify_model_envs

    rows = runtime.get("Envs")
    if isinstance(rows, str):
        rows = json.loads(rows)
    require(
        isinstance(rows, list)
        and all(isinstance(row, dict) and set(row) >= {"Key", "Value"} for row in rows),
        "RUNTIME_MODEL_ENVIRONMENTS_REQUIRED",
    )
    values = {row["Key"]: row["Value"] for row in rows}
    require(len(values) == len(rows), "RUNTIME_MODEL_ENVIRONMENTS_AMBIGUOUS")
    return verify_model_envs(
        values,
        {
            "MODEL_AGENT_PROVIDER": "openai",
            "MODEL_AGENT_API_BASE": route["api_base_url"],
            "MODEL_AGENT_NAME": route["model_name"],
        },
        key,
        reference=reference,
        region=region,
        require_role_reference=reference is not None,
    )


def release_artifact(cloud, runtime_id, version, expected, prefix="RUNTIME"):
    from engine.provision.cloud import request_id

    try:
        obj, _, headers = cloud.agent(
            "GetRuntimeVersion", {"RuntimeId": runtime_id, "VersionNumber": version}
        )
    except Blocked:
        return {
            "status": "blocked",
            "actual_digest": "UNKNOWN",
            "code": prefix + "_RELEASE_ARTIFACT_UNREADABLE",
        }
    require(
        obj.get("RuntimeId") == runtime_id
        and obj.get("VersionNumber") == version
        and obj.get("ArtifactType") == "image",
        prefix + "_RELEASE_VERSION_MISMATCH",
    )
    url = obj.get("ArtifactUrl")
    match = (
        re.fullmatch(r"[^\s@]+@(sha256:[a-f0-9]{64})", url)
        if isinstance(url, str)
        else None
    )
    rid = request_id(headers)
    if not match or not rid:
        return {
            "status": "blocked",
            "actual_digest": "UNKNOWN",
            "runtime_version": version,
            "request_id": rid,
            "code": prefix + "_RELEASE_DIGEST_NOT_EXPOSED",
        }
    actual = match.group(1)
    return {
        "status": "passed" if actual == expected else "failed",
        "actual_digest": actual,
        "runtime_version": version,
        "request_id": rid,
        "code": None if actual == expected else prefix + "_RELEASE_DIGEST_MISMATCH",
    }


def runtime_absence(
    cloud,
    runtime_id,
    *,
    inbound_auth_config_ids=None,
    check_inbound_auth=False,
    capture_failed=False,
):
    require(
        isinstance(runtime_id, str) and re.fullmatch(r"r-[A-Za-z0-9-]+", runtime_id),
        "RUNTIME_ABSENCE_ID_REQUIRED",
    )
    try:
        cloud.api.call_api(
            "/GetRuntime/2025-10-30/agentkit/post/application_json/",
            "POST",
            {},
            [],
            {"Accept": "application/json", "Content-Type": "application/json"},
            body={"RuntimeId": runtime_id},
            response_type="object",
            auth_settings=["volcengineSign"],
            _return_http_data_only=False,
            _request_timeout=(5, 20),
        )
    except Exception as exc:
        try:
            meta = json.loads(exc.body)["ResponseMetadata"]
            code, rid = meta["Error"]["Code"], meta["RequestId"]
        except (TypeError, ValueError, KeyError, AttributeError):
            raise Blocked("RUNTIME_ABSENCE_UNCONFIRMED") from None
        require(
            getattr(exc, "status", None) == 404
            and code == "InvalidAgentKitRuntime.NotFound"
            and isinstance(rid, str)
            and re.fullmatch(r"[A-Za-z0-9_.-]{6,128}", rid),
            "RUNTIME_ABSENCE_UNCONFIRMED",
        )
        result = {
            "status": "absent",
            "http": 404,
            "code": code,
            "request_id": rid,
            "runtime_id": runtime_id,
        }
        if check_inbound_auth:
            from engine.verify.cleanup_readback import (
                verify_runtime_inbound_auth_absent,
            )

            inbound_state, inbound_detail = verify_runtime_inbound_auth_absent(
                cloud,
                runtime_id,
                inbound_auth_config_ids or None,
                return_detail=True,
                emit_events=False,
            )
            if inbound_state == "present":
                raise Blocked("RUNTIME_INBOUND_KEY_STILL_PRESENT")
            if capture_failed and not inbound_auth_config_ids:
                raise Blocked("RUNTIME_INBOUND_KEY_CAPTURE_FAILED")
            require(
                inbound_state == "absent", "RUNTIME_INBOUND_KEY_ABSENCE_UNCONFIRMED"
            )
            result["inbound_auth"] = inbound_detail
        return result
    raise Blocked("RUNTIME_STILL_PRESENT")


def execute_saved(
    tf, cloud, plan, parsed, authorization, phase, *, check, before_apply=None
):
    """Both independent Runtime creation and original-owner changes consume exact plans."""
    require(authorization is not None, "SAVED_PLAN_AUTHORIZATION_REQUIRED")
    check()
    sha = digest(plan.read_bytes())
    cloud.account()
    scan(plan, tf.secrets)
    require(
        parsed.get("applyable") is True
        and digest(tf.binary.read_bytes()) == tf.checksum,
        "SAVED_PLAN_OR_PROVIDER_CHANGED",
    )
    require(
        json.loads(tf.call(["show", "-json", str(plan)]).stdout) == parsed,
        "SAVED_PLAN_CHANGED",
    )
    attempt = authorization.consume(parsed, sha, phase)
    try:
        check()
        require(
            digest(plan.read_bytes()) == sha
            and digest(tf.binary.read_bytes()) == tf.checksum,
            "SAVED_PLAN_OR_PROVIDER_CHANGED",
        )
        if before_apply:
            before_apply(attempt)
        tf.call(
            [
                "apply",
                "-input=false",
                "-no-color",
                "-lock-timeout=30s",
                *tf.state_args(),
                str(plan),
            ]
        )
    except BaseException as exc:
        finish_attempt(
            attempt,
            "interrupted_requires_reconciliation"
            if isinstance(exc, (KeyboardInterrupt, SystemExit))
            else "failed_requires_new_plan",
        )
        raise
    finish_attempt(attempt, "applied")
    return attempt
