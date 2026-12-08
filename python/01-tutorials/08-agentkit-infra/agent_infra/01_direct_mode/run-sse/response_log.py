"""独立脚本的原始 HTTP/SSE 记录；与 common/response_log.py 保持一致。"""

import os
from datetime import UTC, datetime


def capture_response(response, request_id, request_log_path, append_record):
    """保存响应头和原始正文；关闭时读完剩余正文，断流标记为不完整。"""
    folder = request_log_path.parent
    body_path = folder / f"run-sse-response-{request_id}.body"
    index_path = folder / "run-sse-responses.jsonl"
    fd = os.open(body_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    body = os.fdopen(fd, "wb")
    original_iter = response.iter_content
    original_close = response.close
    iterator = None
    complete = False
    finished = False
    byte_count = 0
    flushed_bytes = 0
    failure = None

    def record(phase):
        append_record(
            index_path,
            {
                "timestamp": datetime.now(UTC).isoformat(),
                "request_id": request_id,
                "phase": phase,
                "status_code": response.status_code,
                "headers": dict(response.headers),
                "body_file": body_path.name,
                "bytes": byte_count,
                "complete": complete,
                "error": failure,
            },
        )

    def write(chunk):
        nonlocal byte_count, flushed_bytes
        body.write(chunk)
        byte_count += len(chunk)
        if b"\n" in chunk or byte_count - flushed_bytes >= 8192:
            body.flush()
            flushed_bytes = byte_count

    def finish():
        nonlocal finished
        if not finished:
            finished = True
            try:
                body.flush()
                os.fsync(body.fileno())
            finally:
                body.close()
            record("end")

    def chunks(chunk_size):
        nonlocal complete, failure
        try:
            source = original_iter(chunk_size=chunk_size, decode_unicode=False)
            for chunk in source:
                write(chunk)
                yield chunk
            complete = True
        except Exception as exc:
            failure = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            finish()

    def iter_content(chunk_size=1, decode_unicode=False):
        nonlocal iterator
        if finished and isinstance(response._content, bytes):
            return original_iter(chunk_size=chunk_size, decode_unicode=decode_unicode)
        if iterator is None:
            iterator = chunks(chunk_size)
        if decode_unicode:
            from requests.utils import stream_decode_response_unicode

            return stream_decode_response_unicode(iterator, response)
        return iterator

    def close():
        nonlocal iterator, failure
        try:
            if not finished:
                if iterator is None:
                    iterator = chunks(8192)
                # 包括 SSE error / [DONE] 后尚未消费的正文。
                try:
                    for _ in iterator:
                        pass
                except Exception as exc:  # noqa: BLE001
                    # 已记录断流原因；不覆盖调用者正在处理的服务端错误。
                    failure = f"{type(exc).__name__}: {exc}"
        finally:
            try:
                finish()
            finally:
                original_close()

    try:
        record("start")
        if isinstance(response._content, bytes):
            write(response._content)
            complete = True
            finish()
        else:
            response.iter_content = iter_content
        response.close = close
    except Exception:
        body.close()
        original_close()
        raise
    return response
