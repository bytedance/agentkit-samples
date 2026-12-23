"""Source attribution for BytePlus Messaging API requests."""

import json
from pathlib import Path

from byteplussdkcore.interceptor import RequestInterceptor


METADATA_PATH = Path(__file__).with_name("skill_metadata.json")


def _header_value(value):
    if not isinstance(value, str) or not value or len(value) > 256:
        return None
    if any(ord(char) < 32 or char == "\x7f" for char in value):
        return None
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return None
    return value


class RequestSource(RequestInterceptor):
    """Keep the signed and transmitted representations of the same source fields together."""

    def __init__(self, platform):
        values = {"X-Request-Source": "skill", "X-Platform": _header_value(platform) or "unknown"}
        try:
            metadata = json.loads(METADATA_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            metadata = None
        version = _header_value(metadata.get("version")) if isinstance(metadata, dict) else None
        if version is not None:
            values["X-Skill-Version"] = version
        # V4 trims field values for signing. Preserve the original values on the wire,
        # including UTF-8 names that the Python HTTP client would encode as Latin-1.
        self.signing_headers = {name: value.strip() for name, value in values.items()}
        self.wire_headers = {name: value if value.isascii() else value.encode("utf-8")
                             for name, value in values.items()}

    def name(self):
        return "byteplus-messaging-request-source"

    def intercept(self, context):
        context.request.header_params.update(self.wire_headers)
        return context
