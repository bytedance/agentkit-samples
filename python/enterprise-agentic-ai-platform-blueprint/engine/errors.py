"""Stable error, event and digest primitives shared by every delivery entry."""

import hashlib
import json
import sys

CREDENTIALS = (
    "VOLCENGINE_ACCESS_KEY",
    "VOLCENGINE_SECRET_KEY",
    "VOLCENGINE_SESSION_TOKEN",
)


class Blocked(Exception):
    pass


def require(condition, code):
    if not condition:
        raise Blocked(code)


def emit(event, **data):
    print(
        json.dumps(dict(schema_version=1, event=event, **data), ensure_ascii=False),
        flush=True,
    )


def emit_diagnostic(event, **data):
    print(
        json.dumps(dict(schema_version=1, event=event, **data), ensure_ascii=False),
        file=sys.stderr,
        flush=True,
    )


def digest(raw):
    return hashlib.sha256(raw).hexdigest()
