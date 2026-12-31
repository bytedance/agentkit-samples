"""Bounded authentication checks and immutable delivery evidence; no resource writes."""

import copy
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time
from uuid import uuid4

from engine.errors import Blocked

PROTOCOL = "authentication-v1"
BODY = {"agentinfra_probe": PROTOCOL}
HEADERS = {"x-agentinfra-probe": PROTOCOL}
ACK = {"agentinfra_probe": PROTOCOL, "status": "ok"}
MAX_BODY = 262144
HISTORY = "security-events"
ID = re.compile(r"[A-Za-z0-9_.-]{1,128}")


class AuthenticationFailure(Blocked):
    def __init__(self, event):
        super().__init__(event["code"])
        self.security_event = event


def target(
    scenario,
    resource_id,
    endpoint,
    *,
    version=None,
    assertion_id="access.denies-unauthorized",
):
    if (
        not ID.fullmatch(scenario)
        or not isinstance(resource_id, str)
        or not ID.fullmatch(resource_id)
    ):
        raise Blocked("AUTHENTICATION_TARGET_INVALID")
    return {
        "scenario": scenario.upper(),
        "resource_id": resource_id,
        "version": version,
        "endpoint_sha256": hashlib.sha256(endpoint.encode()).hexdigest(),
        "assertion_id": assertion_id,
    }


def _read(path):
    if path.is_symlink():
        raise Blocked("AUTHENTICATION_HISTORY_INVALID")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or info.st_size > 1048576
        ):
            raise Blocked("AUTHENTICATION_HISTORY_INVALID")
        value = json.load(stream)
    if (
        not isinstance(value, dict)
        or value.get("schema_version") != 1
        or value.get("status") not in ("failed", "blocked")
        or not isinstance(value.get("target"), dict)
        or not isinstance(value.get("event_id"), str)
        or not ID.fullmatch(value["event_id"])
        or not isinstance(value.get("code"), str)
        or not ID.fullmatch(value["code"])
        or type(value.get("observed_at")) not in (int, float)
        or not 0 <= value["observed_at"] <= 253402300799
        or value.get("http") is not None
        and type(value["http"]) is not int
        or any(
            not isinstance(value["target"].get(k), str)
            or not ID.fullmatch(value["target"][k])
            for k in ("scenario", "resource_id", "assertion_id")
        )
    ):
        raise Blocked("AUTHENTICATION_HISTORY_INVALID")
    return value


def events(directory):
    folder = Path(directory) / HISTORY
    first = Path(directory) / "security-event.json"
    if not folder.exists() and not folder.is_symlink():
        try:
            return [_read(first)] if first.exists() or first.is_symlink() else []
        except (OSError, ValueError, TypeError):
            raise Blocked("AUTHENTICATION_HISTORY_INVALID") from None
    if (
        folder.is_symlink()
        or not folder.is_dir()
        or folder.stat().st_uid != os.getuid()
        or folder.stat().st_mode & 0o077
    ):
        raise Blocked("AUTHENTICATION_HISTORY_INVALID")
    try:
        history = [_read(path) for path in sorted(folder.glob("*.json"))]
        if first.exists() or first.is_symlink():
            event = _read(first)
            if event["event_id"] not in {e["event_id"] for e in history}:
                history.append(event)
        return history
    except (OSError, ValueError, TypeError):
        raise Blocked("AUTHENTICATION_HISTORY_INVALID") from None


def same_target(left, right):
    return all(
        left.get(k) == right.get(k)
        for k in ("scenario", "resource_id", "version", "assertion_id")
    )


def ensure_no_failure(directory, identity):
    for event in events(directory):
        if event["status"] == "failed" and same_target(event["target"], identity):
            raise AuthenticationFailure(event)


def _safe_headers(headers, secrets):
    result = {}
    if not hasattr(headers, "items"):
        return result
    allowed = {
        "x-faas-request-id",
        "x-request-id",
        "x-tt-logid",
        "x-volc-request-id",
        "request-id",
        "traceparent",
        "content-type",
        "date",
        "retry-after",
    }
    for key, value in (headers or {}).items():
        key = str(key).lower()
        if key not in allowed or not isinstance(value, str) or len(value) > 128:
            continue
        if any(secret and secret in value for secret in secrets):
            continue
        if key in {"content-type", "date"}:
            if not re.fullmatch(r"[A-Za-z0-9 ,:;/=.+_-]{1,128}", value):
                continue
        elif not ID.fullmatch(value):
            continue
        result[key] = value
    return result


def _body_summary(raw):
    """Keep structure and fixed markers, never raw response text or arbitrary keys."""
    known = {
        "error",
        "code",
        "status",
        "message",
        "detail",
        "content",
        "output",
        "usageMetadata",
        "data",
    }
    keys, count = set(), 0
    for line in raw.splitlines():
        if line.startswith(b"data:"):
            count += 1
    try:
        obj = json.loads(raw[:MAX_BODY])
        if isinstance(obj, dict):
            keys = set(obj) & known
    except (ValueError, UnicodeError):
        pass
    return {
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "summary_truncated": len(raw) > MAX_BODY,
        "json_keys": sorted(keys),
        "sse_events": count,
    }


def _write_new(path, value):
    raw = (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode()
    fd = os.open(
        path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600
    )
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def _record(directory, event):
    folder = Path(directory) / HISTORY
    if folder.is_symlink():
        raise Blocked("AUTHENTICATION_HISTORY_INVALID")
    folder.mkdir(mode=0o700, exist_ok=True)
    if folder.stat().st_uid != os.getuid() or folder.stat().st_mode & 0o077:
        raise Blocked("AUTHENTICATION_HISTORY_INVALID")
    _write_new(folder / (event["event_id"] + ".json"), event)
    try:
        _write_new(Path(directory) / "security-event.json", event)
    except FileExistsError:
        if (Path(directory) / "security-event.json").is_symlink():
            raise Blocked("AUTHENTICATION_HISTORY_INVALID") from None


def check(
    send,
    directory,
    identity,
    *,
    expected=401,
    attempts=3,
    interval=1,
    secrets=(),
    ready_at=None,
    clock=time.monotonic,
    sleep=None,
):
    """Require consecutive denials. Any unexpected response stops this invocation.

    send returns (HTTP status, response headers, body). A 2xx/3xx is a permanent
    failure of this candidate; 403/404/5xx/timeouts cannot become denial evidence.
    """
    if (
        expected not in (401, 403)
        or type(attempts) is not int
        or not 1 <= attempts <= 5
        or not 0 <= interval <= 5
    ):
        raise Blocked("AUTHENTICATION_PROBE_LIMIT_INVALID")
    ensure_no_failure(directory, identity)
    sleep = time.sleep if sleep is None else sleep
    secrets = tuple(secrets) + tuple(
        os.getenv(key)
        for key in (
            "VOLCENGINE_ACCESS_KEY",
            "VOLCENGINE_SECRET_KEY",
            "VOLCENGINE_SESSION_TOKEN",
        )
    )
    checks = []
    for index in range(attempts):
        started = clock()
        try:
            status, headers, raw = send()
        except Exception:
            status, headers, raw = None, {}, b""
        if not isinstance(raw, bytes):
            raw = b""
        safe = _safe_headers(headers, tuple(s for s in secrets if isinstance(s, str)))
        request_id = next(
            (
                safe[k]
                for k in (
                    "x-faas-request-id",
                    "x-request-id",
                    "x-tt-logid",
                    "x-volc-request-id",
                    "request-id",
                )
                if k in safe
            ),
            None,
        )
        row = {
            "attempt": index + 1,
            "http": status,
            "request_id": request_id,
            "headers": safe,
            "body": _body_summary(raw),
            "duration_ms": int((clock() - started) * 1000),
        }
        checks.append(row)
        if type(status) is not int or status != expected:
            failed = type(status) is int and 200 <= status < 400
            code = (
                "AUTHENTICATION_ANONYMOUS_ACCEPTED"
                if failed
                else "AUTHENTICATION_LAYER_MISMATCH"
                if status in (401, 403)
                else "AUTHENTICATION_NOT_PROVEN"
            )
            event = {
                "schema_version": 1,
                "event_id": uuid4().hex,
                "status": "failed" if failed else "blocked",
                "code": code,
                "expected_http": expected,
                "target": dict(identity),
                "observed_at": time.time(),
                "ready_elapsed_ms": int((started - ready_at) * 1000)
                if ready_at is not None
                else None,
                **row,
            }
            from engine.verify.report import collect_revision

            event["revision"] = collect_revision()
            _record(directory, event)
            raise AuthenticationFailure(event)
        if index + 1 < attempts:
            sleep(interval)
    return {
        "schema_version": 1,
        "status": "passed",
        "http": expected,
        "request_id": checks[-1]["request_id"],
        "checks": checks,
        "target": identity,
    }


def httpx_response(client, url, *, headers=None, body=None):
    """Read only bounded response bytes, including non-2xx diagnostics."""
    with client.stream(
        "POST",
        url,
        headers={**HEADERS, **(headers or {})},
        json=BODY if body is None else body,
    ) as response:
        raw = bytearray()
        for chunk in response.iter_bytes():
            raw.extend(chunk[: MAX_BODY + 1 - len(raw)])
            if len(raw) > MAX_BODY:
                break
        return response.status_code, dict(response.headers), bytes(raw)


def apply_to_report(value, directory):
    """A later verification cannot erase a failed authentication event."""
    subject = value["subject"]["id"]
    try:
        history = [
            e
            for e in events(directory)
            if e["status"] == "failed" and e["target"].get("scenario") == subject
        ]
    except Blocked:
        history = None
    if history == []:
        return value
    result = copy.deepcopy(value)
    ids = {r["id"] for r in result["resources"] if r.get("kind") == "runtime"}
    if isinstance(result["source"].get("runtime_id"), str):
        ids.add(result["source"]["runtime_id"])
    version = result["source"].get("runtime_version")
    selected = [
        e
        for e in history or []
        if (
            not ids
            or not e["target"].get("resource_id", "").startswith("r-")
            or e["target"].get("resource_id") in ids
        )
        and (version is None or e["target"].get("version") in (None, version))
    ]
    for row in result["assertions"]:
        matches = [
            e
            for e in selected
            if e["target"].get("assertion_id") == row["assertion_id"]
        ]
        if matches:
            event = matches[0]
            row.update(
                status="failed",
                code=event["code"],
                blocked_by=None,
                observations={
                    "http": event["http"],
                    "security_event_id": event["event_id"],
                },
                note="本候选已发生认证安全事件，后续复验不能覆盖原失败",
            )
            row["evidence"].update(
                observed_at=time.strftime(
                    "%Y-%m-%dT%H:%M:%SZ", time.gmtime(event["observed_at"])
                ),
                resource_ids=[event["target"]["resource_id"]],
            )
            if event.get("request_id"):
                row["evidence"]["request_id"] = event["request_id"]
        elif (
            history is None
            and row.get("evidence_id") == "E08"
            and row["status"] != "failed"
        ):
            row.update(
                status="blocked",
                code="AUTHENTICATION_HISTORY_INVALID",
                blocked_by="认证安全事件历史不可核对",
            )
    from engine.verify.report import (
        delivery_status,
        make_assertion,
        platform_evidence,
        worst_status,
    )

    existing = {row["assertion_id"] for row in result["assertions"]}
    for event in selected:
        assertion_id = event["target"]["assertion_id"]
        if assertion_id not in existing:
            result["assertions"].append(
                make_assertion(
                    assertion_id,
                    "failed",
                    evidence_id="E08",
                    origin="scenario",
                    code=event["code"],
                    evidence={
                        "observed_at": event["observed_at"],
                        "resource_ids": [event["target"]["resource_id"]],
                        "request_id": event.get("request_id"),
                    },
                    observations={
                        "http": event["http"],
                        "security_event_id": event["event_id"],
                    },
                )
            )
            existing.add(assertion_id)
    if history is None:
        result["assertions"] = [
            row
            for row in result["assertions"]
            if row["assertion_id"] != "security.history-readable"
        ]
        result["assertions"].append(
            make_assertion(
                "security.history-readable",
                "blocked",
                origin="scenario",
                code="AUTHENTICATION_HISTORY_INVALID",
                blocked_by="认证安全事件历史不可核对",
            )
        )
    result["status"] = worst_status(row["status"] for row in result["assertions"])
    result["delivery_status"] = delivery_status(result["assertions"])
    result["platform_evidence"] = platform_evidence(result["assertions"])
    result["source"]["security_events_failed"] = len(selected)
    return result
