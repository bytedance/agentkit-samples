"""完整保存 Direct 请求体，与终端脱敏输出分开。"""

import fcntl
import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .response_log import capture_response

REQUEST_LOG_PATH = (
    Path(__file__).resolve().parents[1] / ".local/direct/run-sse-requests.jsonl"
)


def log_run_sse_request(method, url, body):
    """每次发送前追加原始 JSON；写入失败时不发送，文件仅当前用户可读写。"""
    request_id = uuid.uuid4().hex
    record = {
        "request_id": request_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "method": method,
        "url": url,
        "body": body,
    }
    append_record(REQUEST_LOG_PATH, record)
    return request_id


def append_record(path, record):
    line = json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(
        path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600
    )
    with os.fdopen(fd, "a", encoding="utf-8") as file:
        fcntl.flock(file, fcntl.LOCK_EX)
        os.fchmod(file.fileno(), 0o600)
        file.write(line)
        file.flush()
        os.fsync(file.fileno())


def log_run_sse_response(response, request_id):
    return capture_response(response, request_id, REQUEST_LOG_PATH, append_record)
