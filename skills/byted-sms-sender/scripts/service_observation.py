"""短信开通页的本机路径及物理调用观测；仅记录公开关联字段，失败不影响业务。"""

from contextlib import contextmanager
import json
import sys
import time
import uuid


class ServiceObservation:
    """ServiceObservation 为同一页面保留关联编号，不持有凭据或客户材料。"""

    def __init__(self, client, *, prefix="SMS_SERVICE"):
        context = getattr(client, "request_context", None)
        self.operation_id = getattr(context, "operation_id", None) or uuid.uuid4().hex
        self.prefix = prefix

    def emit(self, event, **fields):
        payload = {"operation_id": self.operation_id, "event": event, **fields}
        try:
            encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
            sys.stderr.write(self.prefix + "_LOG " + encoded + "\n")
            sys.stderr.write(self.prefix + "_OBSERVATION " + encoded + "\n")
            sys.stderr.flush()
        except Exception:
            pass

    @contextmanager
    def span(self, phase, **fields):
        started = time.monotonic()
        outcome = {"result_class": "success", "error_code": None}
        self.emit("start", phase=phase, **fields)
        try:
            yield outcome
        except Exception as error:
            outcome.update({
                "result_class": "failed",
                "error_code": getattr(error, "code", "internal_error"),
            })
            raise
        finally:
            self.emit("end", phase=phase, duration_ms=int((time.monotonic() - started) * 1000),
                      **fields, **outcome)


class ServiceClient:
    """ServiceClient 复用现有客户端和 HTTP 尝试观测接口，不改变认证或传输语义。"""

    def __init__(self, client, observation):
        self.client = client
        self.observation = observation

    @property
    def credential_scope(self):
        return self.client.credential_scope

    @property
    def output_secrets(self):
        return self.client.output_secrets

    def call(self, action, params, **options):
        def observe_attempt(event, fields):
            self.observation.emit(event, phase="http_attempt", action=action, **fields)

        with self.observation.span("api_call", action=action) as outcome:
            response = self.client.call(action, params, http_attempt_observer=observe_attempt, **options)
            error = response.get("error") or {}
            outcome.update({
                "result_class": "success" if response.get("success") is True else (
                    "unknown" if error.get("outcome_unknown") else "failed"
                ),
                "error_code": error.get("code"),
                "request_id": response.get("request_id"),
                "log_id": response.get("log_id"),
            })
            return response
