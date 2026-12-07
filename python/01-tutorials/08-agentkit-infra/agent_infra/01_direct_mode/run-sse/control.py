"""使用火山 OpenAPI 签名，只读获取 Runtime 的 Endpoint 和 KeyAuth。"""

import datetime as dt
import hashlib
import hmac
import json
import os
from urllib.parse import urlencode

import requests

HOST = "open.volcengineapi.com"
API_VERSION = "2025-10-30"


def credential(config, name, env_names, *, required=True):
    """解析控制面凭据。

    输入：YAML 字面值、${ENV_NAME} 引用或默认环境变量。
    输出：单行凭据；必填凭据缺失时拒绝请求，不输出凭据内容。
    """
    value = config.get(name, "")
    if not isinstance(value, str):
        raise TypeError(f"volcengine.{name} 必须是字符串")
    value = value.strip()
    if value.startswith("${") and value.endswith("}"):
        reference = value[2:-1]
        value = os.environ.get(reference, "").strip()
        if required and not value:
            raise ValueError(f"volcengine.{name} 引用的环境变量未设置")
    elif not value:
        value = next(
            (
                os.environ[key].strip()
                for key in env_names
                if os.environ.get(key, "").strip()
            ),
            "",
        )
    if required and not value:
        raise ValueError(f"获取 Runtime Key 需要 volcengine.{name} 或对应环境变量")
    if any(ord(char) < 32 for char in value):
        raise ValueError(f"volcengine.{name} 必须是单行字符串")
    return value


def sign_headers(body, query, access_key, secret_key, region, session_token=""):
    """生成 GetRuntime 的火山 HMAC-SHA256 签名。

    输入：实际发送的请求体、查询字符串、地域和 AK/SK，可选 STS Token。
    输出：签名请求头；签名与发送均使用同一字节串和根路径。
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
    headers["Accept"] = "application/json"
    return headers


def get_runtime(runtime_id, config):
    """只读获取 Runtime。

    输入：RuntimeId 和独立目录的 volcengine 配置。
    输出：GetRuntime 结果；失败只报告状态和 RequestId，不输出响应中的 Key。
    """
    access_key = credential(
        config,
        "access_key",
        (
            "HARNESS_INFRA_ACCESS_KEY",
            "VOLCENGINE_AGENTKIT_ACCESS_KEY",
            "VOLCENGINE_ACCESS_KEY",
            "ACCESS_KEY",
        ),
    )
    secret_key = credential(
        config,
        "secret_key",
        (
            "HARNESS_INFRA_SECRET_KEY",
            "VOLCENGINE_AGENTKIT_SECRET_KEY",
            "VOLCENGINE_SECRET_KEY",
            "SECRET_KEY",
        ),
    )
    session_token = credential(
        config,
        "session_token",
        (
            "HARNESS_INFRA_SESSION_TOKEN",
            "VOLCENGINE_AGENTKIT_SESSION_TOKEN",
            "VOLCENGINE_SESSION_TOKEN",
        ),
        required=False,
    )
    region = config.get("region", "cn-beijing")
    if (
        not isinstance(region, str)
        or not region.strip()
        or any(c.isspace() for c in region)
    ):
        raise ValueError("volcengine.region 必须为非空地域名称")
    body = json.dumps({"RuntimeId": runtime_id}, separators=(",", ":")).encode()
    query = urlencode({"Action": "GetRuntime", "Version": API_VERSION})
    headers = sign_headers(body, query, access_key, secret_key, region, session_token)
    with requests.post(
        f"https://{HOST}/?{query}",
        data=body,
        headers=headers,
        timeout=(10, 90),
        allow_redirects=False,
    ) as response:
        try:
            payload = response.json()
        except ValueError:
            raise ValueError(
                f"GetRuntime: HTTP {response.status_code}，响应不是 JSON"
            ) from None
        if not isinstance(payload, dict):
            raise TypeError("GetRuntime 响应不是 JSON 对象")
        metadata = payload.get("ResponseMetadata") or {}
        if not isinstance(metadata, dict):
            raise TypeError("GetRuntime 响应元数据无效")
        if (
            not 200 <= response.status_code < 300
            or metadata.get("Error")
            or payload.get("error")
        ):
            request_id = metadata.get("RequestId") or response.headers.get(
                "request-id", ""
            )
            raise ValueError(
                f"GetRuntime 失败：HTTP {response.status_code}，RequestId={request_id}"
            )
        result = payload.get("Result", payload)
        if not isinstance(result, dict):
            raise TypeError("GetRuntime 结果不是 JSON 对象")
        return result
