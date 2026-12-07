"""直接调用火山 AgentKit OpenAPI，签名与发送使用同一请求字节串。"""

import datetime as dt
import hashlib
import hmac
import json
import os
import re
from urllib.parse import urlencode

import requests

HOST = "open.volcengineapi.com"
VERSION = "2025-10-30"


def credential(config, name, *, required=True):
    """解析控制面凭据。

    输入：配置字面值、环境变量引用或默认环境变量。
    输出：单行凭据；缺失时只报告字段名，不输出凭据。
    """
    value = config.get(name, "")
    if not isinstance(value, str):
        raise TypeError(f"volcengine.{name} 必须为字符串")
    value = value.strip()
    match = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", value)
    if match:
        value = os.environ.get(match[1], "").strip()
    elif not value:
        names = [
            f"HARNESS_INFRA_{name.upper()}",
            f"VOLCENGINE_AGENTKIT_{name.upper()}",
            f"VOLCENGINE_{name.upper()}",
            name.upper(),
        ]
        value = next((os.environ[k].strip() for k in names if os.environ.get(k)), "")
    if (required and not value) or any(ord(c) < 32 for c in value):
        raise ValueError(f"volcengine.{name} 缺失或不是单行字符串")
    return value


def sign_headers(body, query, access_key, secret_key, region, session_token=""):
    """生成火山 HMAC-SHA256 签名。

    输入：实际请求体、规范查询串、地域和凭据。
    输出：签名头；可选 STS Token 同时参与签名。
    """
    timestamp = dt.datetime.now(dt.UTC).strftime("%Y%m%dT%H%M%SZ")
    date = timestamp[:8]
    digest = hashlib.sha256(body).hexdigest()
    headers = {
        "content-type": "application/json",
        "host": HOST,
        "x-content-sha256": digest,
        "x-date": timestamp,
    }
    if session_token:
        headers["x-security-token"] = session_token
    names = ";".join(sorted(headers))
    canonical = "\n".join(
        [
            "POST",
            "/",
            query,
            "".join(f"{name}:{headers[name]}\n" for name in sorted(headers)),
            names,
            digest,
        ]
    )
    scope = f"{date}/{region}/agentkit/request"
    message = "\n".join(
        [
            "HMAC-SHA256",
            timestamp,
            scope,
            hashlib.sha256(canonical.encode()).hexdigest(),
        ]
    )
    key = secret_key.encode()
    for part in (date, region, "agentkit", "request"):
        key = hmac.new(key, part.encode(), hashlib.sha256).digest()
    signature = hmac.new(key, message.encode(), hashlib.sha256).hexdigest()
    headers["Authorization"] = (
        f"HMAC-SHA256 Credential={access_key}/{scope}, "
        f"SignedHeaders={names}, Signature={signature}"
    )
    return headers


def safe_identifier(value):
    """过滤服务端诊断标识。

    输入：错误码或 RequestId；输出：可打印的有限长度标识。
    边界：不将服务端错误正文和凭据带入日志。
    """
    return (
        value
        if isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9._:-]{1,256}", value)
        else "unknown"
    )


class ControlClient:
    """使用 AK/SK 或 STS 调用 AgentKit 控制面。"""

    def __init__(self, config):
        """准备签名凭据。

        输入：volcengine 配置；输出：内存凭据和签名地域。
        """
        if not isinstance(config, dict):
            raise TypeError("volcengine 必须为对象")
        self.ak = credential(config, "access_key")
        self.sk = credential(config, "secret_key")
        self.token = credential(config, "session_token", required=False)
        self.region = config.get("region", "cn-beijing")
        if not isinstance(self.region, str) or not re.fullmatch(
            r"[a-z0-9-]+", self.region
        ):
            raise ValueError("volcengine.region 无效")

    def call(self, action, payload):
        """调用一个控制面 Action。

        输入：Action 与 PascalCase 请求对象；输出：Result 对象。
        边界：不自动重试写请求、不跟随重定向、不输出响应中的 Key。
        """
        body = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
        query = urlencode({"Action": action, "Version": VERSION})
        headers = sign_headers(body, query, self.ak, self.sk, self.region, self.token)
        with requests.post(
            f"https://{HOST}/?{query}",
            data=body,
            headers=headers,
            timeout=(10, 90),
            allow_redirects=False,
        ) as response:
            try:
                data = response.json()
            except ValueError:
                raise ValueError(
                    f"{action}: HTTP {response.status_code}，非 JSON 响应"
                ) from None
            if not isinstance(data, dict):
                raise TypeError(f"{action} 返回的不是对象")
            metadata = data.get("ResponseMetadata") or {}
            if not isinstance(metadata, dict):
                raise TypeError(f"{action} 响应元数据无效")
            error = metadata.get("Error")
            if not 200 <= response.status_code < 300 or error or data.get("error"):
                code = (
                    safe_identifier(error.get("Code"))
                    if isinstance(error, dict)
                    else "unknown"
                )
                request_id = safe_identifier(metadata.get("RequestId"))
                raise ValueError(
                    f"{action}: HTTP {response.status_code}，Code={code}，RequestId={request_id}"
                )
            result = data.get("Result")
            if not isinstance(result, dict):
                raise TypeError(f"{action} 缺少 Result 对象")
            return result
