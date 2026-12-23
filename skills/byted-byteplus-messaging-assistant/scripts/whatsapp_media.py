"""WhatsApp 页眉素材的有界校验，保留上传原始字节。"""

from contracts import MessagingError
from urllib.parse import urlsplit


MAX_MEDIA_BYTES = 8 * 1024 * 1024
MEDIA_TYPES = {
    "jpg": "image/jpeg", "png": "image/png",
    "mp4": "video/mp4", "pdf": "application/pdf",
}


def media_preview(client, value):
    """仅解析后端返回的素材地址；服务端不抓取客户地址，失败不影响申请。"""
    if (not isinstance(value, dict) or set(value) != {"fileName"}
            or not isinstance(value["fileName"], str) or not value["fileName"]
            or len(value["fileName"]) > 8192):
        raise MessagingError("invalid_media", "Provide the uploaded media handle.")
    response = client.call("GetFilePublicTosURL", value, read_only=True)
    result = response.get("result")
    url = result.get("url") if isinstance(result, dict) else None
    try:
        parsed = urlsplit(url) if isinstance(url, str) else None
        valid = (parsed is not None and parsed.scheme in {"https", "http"} and parsed.hostname
                 and not parsed.username and not parsed.password and not any(ord(c) <= 32 for c in url))
    except ValueError:
        valid = False
    if not valid:
        raise MessagingError("invalid_media_response", "The media preview response has no valid URL.",
                             request_id=response.get("request_id"))
    return {"url": url}


def validate_media(data, suffix):
    """扩展名与签名字节一致才进入上传；不转码或解析客户文档。"""
    if suffix not in MEDIA_TYPES or not isinstance(data, bytes) or not 0 < len(data) <= MAX_MEDIA_BYTES:
        raise MessagingError("invalid_media", "Upload JPG, PNG, MP4 or PDF content of up to 8 MB.")
    matches = {
        "jpg": data.startswith(b"\xff\xd8\xff"),
        "png": data.startswith(b"\x89PNG\r\n\x1a\n"),
        "pdf": data.startswith(b"%PDF-"),
        "mp4": len(data) >= 12 and data[4:8] == b"ftyp",
    }
    if not matches[suffix]:
        raise MessagingError("invalid_media", "The media bytes do not match the selected file type.")
    return MEDIA_TYPES[suffix]
