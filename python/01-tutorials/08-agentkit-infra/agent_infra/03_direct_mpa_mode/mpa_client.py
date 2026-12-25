"""Direct MPA 基础设施客户端、镜像锁定、共享角色、AIDAP PG 与状态隔离工具。"""

from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import hmac
import json
import os
import re
import socket
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any, ClassVar, Self
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit

import requests

from common.clients import (
    ControlConfig,
    HarnessInfraError,
    TopClient,
    _decode_json,
    sign_headers,
)
from common.state import redact, wait_progress

_MEDIA_TYPES = (
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
)
_MANIFEST_LIMIT_BYTES = 1024 * 1024
_MAX_TAG_PAGES = 20
_MAX_TAGS = 1000
PG_PASS_KEY = "PG" + "PASSWORD"
PG_CORE_KEYS = ("PGHOST", "PGUSER", "PGDATABASE", PG_PASS_KEY)
PG_REQUIRED_KEYS = ("PGHOST", "PGPORT", "PGUSER", "PGDATABASE", PG_PASS_KEY)
PG_ALL_KEYS = ("PGHOST", "PGPORT", "PGUSER", "PGDATABASE", "PGSSLMODE", PG_PASS_KEY)
_DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}\Z")
_TAG_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}\Z")
_IMAGE_REF_RE = re.compile(r"[^@\s]+(?:@sha256:[a-f0-9]{64}|:[\w][\w.-]{0,127})")
_LATEST_CR_RE = re.compile(
    r"([a-z0-9][a-z0-9-]*\.cr\.volces\.com)/([a-z0-9][a-z0-9._-]*(?:/[a-z0-9][a-z0-9._-]*)+):latest"
)

SHARED_MPA_ROLE_NAME = "IDRoleForArkClawShareAgent"
MPA_RUNTIME_POLICY_NAME = "VeADKMPARuntimeExclusiveAccessV1"
MPA_APM_EXPORT_POLICY_NAME = "APMPlusServerDataExportRolePolicy"
MPA_TRUST_POLICY = {
    "Statement": [
        {
            "Effect": "Allow",
            "Action": ["sts:AssumeRole"],
            "Principal": {"Service": ["vefaas", "apig"]},
        }
    ]
}


def env_list(values: dict[str, str]) -> list[dict[str, str]]:
    """将键值映射转换为 UpdateRuntime / UpdateTool 所需的 Key/Value 列表。"""
    return [{"Key": key, "Value": value} for key, value in values.items()]


def env_map(resource: dict[str, Any]) -> dict[str, str]:
    """兼容列表或字典形态的 Envs 回读字段。"""
    raw = resource.get("Envs")
    if isinstance(raw, dict):
        return {str(k): "" if v is None else str(v) for k, v in raw.items()}
    if isinstance(raw, list):
        return {
            str(item["Key"]): (
                "" if item.get("Value") is None else str(item.get("Value"))
            )
            for item in raw
            if isinstance(item, dict) and item.get("Key") is not None
        }
    return {}


def is_not_found(exc: Exception) -> bool:
    """判断 TOP 异常是否表示资源已不存在。"""
    if not isinstance(exc, HarnessInfraError):
        return False
    code = (exc.code or "").lower()
    return exc.status_code == 404 or "notfound" in code or "notexist" in code


def matches_fields(actual: Any, expected: Any) -> bool:
    """递归子集匹配，兼容云端在回读 Config 中自动补充的默认字段。"""
    if isinstance(expected, dict):
        if not isinstance(actual, dict):
            return False
        return all(
            key in actual and matches_fields(actual[key], value)
            for key, value in expected.items()
        )
    if isinstance(expected, list):
        return (
            isinstance(actual, list)
            and len(actual) == len(expected)
            and all(matches_fields(a, b) for a, b in zip(actual, expected))
        )
    return actual == expected


class StateLock:
    """通过非阻塞文件锁防止同一部署目录被并发写入破坏。"""

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self._handle: Any = None

    def __enter__(self) -> Self:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock_path.parent.chmod(0o700)
        self._handle = self.lock_path.open("a", encoding="utf-8")
        try:
            fcntl.flock(self._handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self._handle.close()
            self._handle = None
            raise RuntimeError(
                f"另一个部署进程正在使用状态目录：{self.lock_path.parent}"
            ) from None
        return self

    def __exit__(self, *_: object) -> None:
        if self._handle is not None:
            try:
                fcntl.flock(self._handle, fcntl.LOCK_UN)
            finally:
                self._handle.close()
                self._handle = None


class SecretsStore:
    """以 0600 权限集中保存私有连接串与密钥，绝不写入 resources.json 或 YAML。"""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> dict[str, Any]:
        if not self.path.is_file():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise RuntimeError(f"私有凭据文件损坏，请检查或清理：{self.path}") from None
        return data if isinstance(data, dict) else {}

    def save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=2, ensure_ascii=False)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(tmp, 0o600)
            tmp.replace(self.path)
        finally:
            tmp.unlink(missing_ok=True)

    def update(self, **fields: Any) -> dict[str, Any]:
        data = self.load()
        data.update(fields)
        self.save(data)
        return data

    def remove(self) -> None:
        self.path.unlink(missing_ok=True)


def _sign_form_post(
    host: str,
    query: dict[str, Any],
    body: bytes,
    *,
    config: ControlConfig,
) -> dict[str, str]:
    """为 TagResources 等 form-urlencoded POST 接口生成 Volcengine V4 签名。"""
    now = dt.datetime.now(dt.UTC)
    timestamp = now.strftime("%Y%m%dT%H%M%SZ")
    date = timestamp[:8]
    payload_hash = hashlib.sha256(body).hexdigest()
    signed = {
        "content-type": "application/x-www-form-urlencoded",
        "host": host,
        "x-content-sha256": payload_hash,
        "x-date": timestamp,
    }
    if config.session_token:
        signed["x-security-token"] = config.session_token
    signed_names = ";".join(sorted(signed))
    canonical_headers = "".join(f"{name}:{signed[name]}\n" for name in sorted(signed))
    canonical_query = "&".join(
        f"{quote(str(k), safe='-_.~')}={quote(str(v), safe='-_.~')}"
        for k, v in sorted(query.items())
    )
    canonical_request = f"POST\n/\n{canonical_query}\n{canonical_headers}\n{signed_names}\n{payload_hash}"
    scope = f"{date}/{config.region}/{config.service}/request"
    string_to_sign = "\n".join(
        [
            "HMAC-SHA256",
            timestamp,
            scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )

    def _hmac(key: bytes, msg: str) -> bytes:
        return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

    signing_key = _hmac(
        _hmac(
            _hmac(_hmac(config.secret_key.encode("utf-8"), date), config.region),
            config.service,
        ),
        "request",
    )
    signature = hmac.new(
        signing_key, string_to_sign.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/x-www-form-urlencoded",
        "Host": host,
        "X-Date": timestamp,
        "X-Content-Sha256": payload_hash,
        "Authorization": (
            f"HMAC-SHA256 Credential={config.access_key}/{scope}, "
            f"SignedHeaders={signed_names}, Signature={signature}"
        ),
    }
    if config.session_token:
        headers["X-Security-Token"] = config.session_token
    return headers


class VolcServiceClient:
    """复用 common.clients 签名能力调用多云服务 TOP 接口（零额外云 SDK 依赖）。"""

    SERVICE_DEFAULTS: ClassVar[dict[str, tuple[str, str, str, bool]]] = {
        # service: (method, default_host, version, allow_empty_result)
        "agentkit": ("POST", "open.volcengineapi.com", "2025-10-30", True),
        "sts": ("POST", "sts.volcengineapi.com", "2018-01-01", False),
        "iam": ("GET", "iam.volcengineapi.com", "2018-01-01", True),
        "ark": ("POST", "open.volcengineapi.com", "2024-01-01", False),
        "aidap": ("POST", "open.volcengineapi.com", "2025-10-01", True),
        "tag": ("POST", "open.volcengineapi.com", "2022-06-01", True),
        "vikingdb": ("POST", "open.volcengineapi.com", "2025-06-09", False),
    }

    def __init__(self, control: ControlConfig) -> None:
        self.control = control
        self.timeout = int(os.getenv("HARNESS_INFRA_HTTP_TIMEOUT_SECONDS", "60"))
        self.agentkit = TopClient(control)

    def agentkit_for_project(self, project_name: str = "") -> TopClient:
        if not project_name or project_name == self.control.project_name:
            return self.agentkit
        return TopClient(replace(self.control, project_name=project_name))

    def call_agentkit(
        self,
        action: str,
        body: dict[str, Any] | None = None,
        *,
        project_name: str = "",
        preserve_project: bool = False,
    ) -> dict[str, Any]:
        payload = dict(body or {})
        if preserve_project:
            if project_name and "ProjectName" not in payload:
                payload["ProjectName"] = project_name
            return self.call("agentkit", action, payload)
        return self.agentkit_for_project(project_name).call(action, payload)

    def call(
        self,
        service: str,
        action: str,
        params: dict[str, Any] | None = None,
        *,
        version: str | None = None,
    ) -> dict[str, Any]:
        if service not in self.SERVICE_DEFAULTS:
            raise ValueError(f"Unsupported TOP service: {service}")
        method, default_host, default_version, allow_empty = self.SERVICE_DEFAULTS[
            service
        ]
        resolved_version = version or default_version
        host = (
            self.control.host
            if service == "agentkit"
            else os.getenv(
                f"HARNESS_INFRA_{service.upper()}_HOST", default_host
            ).strip()
            or default_host
        )
        scheme = (
            self.control.scheme
            if service == "agentkit"
            else os.getenv(
                f"HARNESS_INFRA_{service.upper()}_SCHEME", self.control.scheme
            ).strip()
            or self.control.scheme
        )
        region = (
            os.getenv("HARNESS_INFRA_IAM_REGION", self.control.region).strip()
            if service == "iam"
            else self.control.region
        )
        svc_cfg = ControlConfig(
            access_key=self.control.access_key,
            secret_key=self.control.secret_key,
            session_token=self.control.session_token,
            region=region,
            service=service,
            host=host,
            scheme=scheme,
            api_version=resolved_version,
        )
        payload = dict(params or {})
        if method == "GET":
            query = {"Action": action, "Version": resolved_version, **payload}
            headers = sign_headers("GET", host, query, b"", config=svc_cfg)
            url = f"{scheme}://{host}/?{urlencode(query)}"
            try:
                response = requests.get(
                    url, headers=headers, timeout=self.timeout, allow_redirects=False
                )
            except requests.RequestException:
                raise RuntimeError(f"{service}:{action}: network error") from None
            return _decode_json(
                f"{service}:{action}",
                response,
                top_envelope=True,
                allow_empty_result=allow_empty,
            )

        query = {"Action": action, "Version": resolved_version}
        if service == "tag":
            fields: dict[str, str] = {}
            for idx, trn in enumerate(payload.get("ResourceTrnList") or [], 1):
                fields[f"ResourceTrnList.{idx}"] = str(trn)
            for idx, tag in enumerate(payload.get("Tags") or [], 1):
                for key, val in tag.items():
                    fields[f"Tags.{idx}.{key}"] = str(val)
            body_bytes = urlencode(fields).encode("utf-8")
            headers = _sign_form_post(host, query, body_bytes, config=svc_cfg)
        else:
            body_bytes = (
                b""
                if service == "sts" and not payload
                else json.dumps(
                    payload, ensure_ascii=False, separators=(",", ":")
                ).encode("utf-8")
            )
            headers = sign_headers("POST", host, query, body_bytes, config=svc_cfg)
        url = f"{scheme}://{host}/?{urlencode(query)}"
        try:
            response = requests.post(
                url,
                data=body_bytes,
                headers=headers,
                timeout=self.timeout,
                allow_redirects=False,
            )
        except requests.RequestException:
            raise RuntimeError(f"{service}:{action}: network error") from None
        result = _decode_json(
            f"{service}:{action}",
            response,
            top_envelope=True,
            allow_empty_result=allow_empty,
        )
        if service == "tag" and result.get("FailedResources"):
            raise HarnessInfraError(
                f"tag:{action}",
                "ResourceTaggingFailed",
                f"FailedResources={result.get('FailedResources')}",
                status_code=response.status_code,
            )
        return result


def validate_image_reference(image: str, label: str) -> str:
    """校验非空容器镜像引用格式。"""
    value = str(image or "").strip()
    if not value or not _IMAGE_REF_RE.fullmatch(value):
        raise RuntimeError(f"{label} 镜像引用格式无效：{value!r}")
    return value


def snapshot_image(
    image: str, *, selection: dict[str, str] | None = None
) -> dict[str, str]:
    """解析 *.cr.volces.com/...:latest 为同 digest 的固定版本标签，或校验续跑未漂移。"""
    match = _LATEST_CR_RE.fullmatch(image)
    if not match:
        raise RuntimeError(f"仅支持火山引擎 CR 仓库的 :latest 镜像自动锁定：{image}")
    host, repository = match.groups()
    prefix = image.removesuffix("latest")
    saved_tag = ""
    if selection is not None:
        if not isinstance(selection, dict):
            raise RuntimeError("已保存的镜像快照格式无效")
        saved_image = selection.get("image") or ""
        saved_tag = (
            saved_image.removeprefix(prefix) if saved_image.startswith(prefix) else ""
        )
        if (
            not isinstance(selection.get("digest"), str)
            or not _DIGEST_RE.fullmatch(selection["digest"])
            or not _TAG_RE.fullmatch(saved_tag)
            or saved_tag == "latest"
        ):
            raise RuntimeError("已保存的镜像快照摘要或标签无效")
    base = f"https://{host}/v2/{repository}/"
    deadline = time.monotonic() + 120

    def _read_body(response: requests.Response) -> bytes:
        try:
            buf = bytearray()
            for chunk in response.iter_content(chunk_size=65536):
                if time.monotonic() >= deadline:
                    raise RuntimeError("镜像仓库查询超时")
                buf.extend(chunk)
                if len(buf) > _MANIFEST_LIMIT_BYTES:
                    raise RuntimeError("镜像仓库响应超出大小限制")
            return bytes(buf)
        finally:
            response.close()

    with requests.Session() as session:
        session.trust_env = False
        session.auth = None
        session.headers["Accept"] = ",".join(_MEDIA_TYPES)

        def _req(url: str, **kwargs: Any) -> requests.Response:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError("镜像仓库查询超时")
            return session.request(
                "GET",
                url,
                timeout=(min(10.0, remaining), min(30.0, remaining)),
                allow_redirects=False,
                stream=True,
                **kwargs,
            )

        def _get(url: str) -> requests.Response:
            response = _req(url)
            if response.status_code == 401:
                challenge = response.headers.get("WWW-Authenticate", "")
                response.close()
                params = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
                realm = urlsplit(params.get("realm", ""))
                if (
                    not challenge.startswith("Bearer ")
                    or realm.scheme != "https"
                    or realm.hostname != host
                    or realm.port not in (None, 443)
                    or realm.username is not None
                    or realm.password is not None
                ):
                    raise RuntimeError("镜像仓库鉴权地址不受信任")
                auth = _req(
                    params["realm"],
                    params={
                        "service": params.get("service", host),
                        "scope": f"repository:{repository}:pull",
                    },
                )
                if auth.status_code != 200:
                    auth.close()
                    raise RuntimeError("获取匿名镜像仓库 Token 失败")
                tokens = json.loads(_read_body(auth))
                token = tokens.get("token") or tokens.get("access_token")
                if (
                    not isinstance(token, str)
                    or not token.strip()
                    or "\n" in token
                    or "\r" in token
                ):
                    raise RuntimeError("镜像仓库返回了无效 Token")
                session.headers["Authorization"] = "Bearer " + token
                response = _req(url)
            return response

        def _manifest(tag: str, *, missing: bool = False) -> str | None:
            resp = _get(base + "manifests/" + tag)
            if resp.status_code == 404:
                resp.close()
                if missing:
                    return None
                raise RuntimeError(f"镜像 manifest 不存在：{repository}:{tag}")
            if resp.status_code != 200:
                resp.close()
                raise RuntimeError(f"读取镜像 manifest 失败（HTTP {resp.status_code}）")
            media = resp.headers.get("Content-Type", "").split(";", 1)[0]
            declared = resp.headers.get("Docker-Content-Digest")
            body = _read_body(resp)
            digest = "sha256:" + hashlib.sha256(body).hexdigest()
            doc = json.loads(body)
            if (
                media not in _MEDIA_TYPES
                or declared != digest
                or not isinstance(doc, dict)
                or doc.get("schemaVersion") != 2
                or doc.get("mediaType", media) != media
            ):
                raise RuntimeError("镜像 manifest 校验失败")
            return digest

        if selection is not None:
            if _manifest(saved_tag) != selection["digest"]:
                raise RuntimeError(
                    f"已锁定镜像 {selection['image']} 的云端内容发生变化，拒绝续跑"
                )
            return dict(selection)

        digest = _manifest("latest")
        assert digest is not None
        page = base + "tags/list?n=100"
        seen: set[str] = set()
        tags: list[str] = []
        while page:
            if page in seen or len(seen) >= _MAX_TAG_PAGES:
                raise RuntimeError("镜像 tag 分页超出上限")
            seen.add(page)
            resp = _get(page)
            if resp.status_code != 200:
                resp.close()
                raise RuntimeError(f"列出镜像标签失败（HTTP {resp.status_code}）")
            link = resp.headers.get("Link", "")
            doc = json.loads(_read_body(resp))
            names = doc.get("tags") if isinstance(doc, dict) else False
            if names is None:
                names = []
            if not isinstance(names, list) or any(
                not isinstance(t, str) or not _TAG_RE.fullmatch(t) for t in names
            ):
                raise RuntimeError("镜像标签列表格式无效")
            tags.extend(names)
            if len(tags) > _MAX_TAGS:
                raise RuntimeError("镜像标签数量超出限制")
            page = ""
            if link:
                following = [
                    item["url"]
                    for item in requests.utils.parse_header_links(link)
                    if item.get("rel") == "next"
                ]
                if len(following) != 1:
                    raise RuntimeError("镜像标签分页 Link 头无效")
                candidate = urljoin(base + "tags/list", following[0])
                parsed = urlsplit(candidate)
                query = parse_qsl(parsed.query, keep_blank_values=True)
                if (
                    parsed.scheme != "https"
                    or parsed.hostname != host
                    or parsed.port not in (None, 443)
                    or parsed.username is not None
                    or parsed.password is not None
                    or parsed.fragment
                    or parsed.path != f"/v2/{repository}/tags/list"
                    or len(dict(query)) != len(query)
                    or any(k not in {"n", "last"} for k, _ in query)
                    or candidate in seen
                ):
                    raise RuntimeError("镜像标签分页链接不受信任")
                page = candidate
        ordered = sorted(set(tags) - {"latest"}, reverse=True)
        preferred = "mpa-sha256-" + digest[7:]
        if preferred in ordered:
            ordered.remove(preferred)
            ordered.insert(0, preferred)
        for tag in ordered:
            if _manifest(tag, missing=True) == digest:
                return {"digest": digest, "image": prefix + tag}
        raise RuntimeError(f"未找到与 {image} 相同 digest 的固定版本标签")


def pin_images(
    state: dict[str, Any],
    *,
    main_image: str,
    worker_image: str,
    save_fn: Any,
) -> tuple[str, str]:
    """将 :latest 镜像锁定为版本标签并保存 digest 快照，保证重跑一致。"""
    requested = {
        "main_image": validate_image_reference(main_image, "mpa.main_image"),
        "worker_image": validate_image_reference(worker_image, "mpa.worker_image"),
    }
    latest = {k: v for k, v in requested.items() if v.endswith(":latest")}
    saved = state.get("image_snapshots")
    if saved is not None and (
        not isinstance(saved, dict)
        or set(saved) != set(latest)
        or any(not isinstance(choice, dict) for choice in saved.values())
    ):
        raise RuntimeError("状态文件中的 image_snapshots 与当前镜像配置不匹配")
    if latest:
        with ThreadPoolExecutor(max_workers=2) as pool:
            pending = {
                key: pool.submit(
                    snapshot_image,
                    image,
                    selection=saved[key] if saved is not None else None,
                )
                for key, image in latest.items()
            }
            selected = {key: future.result() for key, future in pending.items()}
        if saved is None:
            state["image_snapshots"] = selected
            save_fn(state)
        for key, choice in selected.items():
            requested[key] = choice["image"]
    return requested["main_image"], requested["worker_image"]


def _canonical_policy(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _canonical_policy(v) for k, v in value.items()}
    if isinstance(value, list):
        return sorted(
            (_canonical_policy(item) for item in value),
            key=lambda item: json.dumps(item, sort_keys=True),
        )
    return value


def _parse_policy_doc(raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return {}
    return raw if isinstance(raw, dict) else {}


def _validate_mpa_role_trust(
    role: dict[str, Any], account_id: str, role_name: str = SHARED_MPA_ROLE_NAME
) -> None:
    if role.get("RoleName") != role_name:
        raise RuntimeError("MPA Runtime RoleName 不匹配")
    expected_trn = f"trn:iam::{account_id}:role/{role_name}"
    if role.get("Trn") != expected_trn:
        raise RuntimeError(f"MPA Runtime 角色归属异常：{role.get('Trn')}")
    trust = _parse_policy_doc(role.get("TrustPolicyDocument"))
    statements = trust.get("Statement")
    if not isinstance(statements, list):
        raise TypeError("MPA Runtime 角色信任策略格式无效")
    services: set[str] = set()
    for stmt in statements:
        if not isinstance(stmt, dict) or stmt.get("Effect") == "Deny":
            raise RuntimeError("MPA Runtime 角色信任策略存在拒绝项")
        actions = stmt.get("Action", [])
        principal = stmt.get("Principal", {})
        if (
            stmt.get("Effect") == "Allow"
            and not stmt.get("Condition")
            and "sts:AssumeRole"
            in (actions if isinstance(actions, list) else [actions])
            and isinstance(principal, dict)
        ):
            svc = principal.get("Service", [])
            if isinstance(svc, str):
                svc = [svc]
            if isinstance(svc, list) and all(isinstance(s, str) for s in svc):
                services.update(svc)
    if not {"vefaas", "apig"} <= services:
        raise RuntimeError("MPA Runtime 角色信任策略缺少 vefaas 或 apig 服务主体")


def verify_existing_mpa_runtime_role(
    client: VolcServiceClient, account_id: str, role_name: str
) -> None:
    """只读校验用户提供的 Runtime 角色，策略由角色所有者管理。"""
    result = client.call("iam", "GetRole", {"RoleName": role_name})
    _validate_mpa_role_trust(result.get("Role", result), account_id, role_name)


def ensure_mpa_runtime_role(
    client: VolcServiceClient,
    account_id: str,
) -> tuple[str, bool]:
    """复用已有默认角色，仅为本次新建的角色初始化权限。"""

    def _wait_ready(read_fn: Any, check_fn: Any, message: str) -> Any:
        deadline = time.monotonic() + 120
        while True:
            val = read_fn()
            if check_fn(val):
                return val
            if time.monotonic() >= deadline:
                raise RuntimeError(message)
            time.sleep(2)

    def _get_role() -> dict[str, Any] | None:
        try:
            res = client.call("iam", "GetRole", {"RoleName": SHARED_MPA_ROLE_NAME})
        except HarnessInfraError as exc:
            if is_not_found(exc):
                return None
            raise
        role = res.get("Role", res)
        return role if isinstance(role, dict) and role.get("RoleName") else None

    def _get_policy() -> dict[str, Any] | None:
        try:
            return client.call(
                "iam",
                "GetPolicy",
                {"PolicyName": MPA_RUNTIME_POLICY_NAME, "PolicyType": "Custom"},
            )
        except HarnessInfraError as exc:
            if is_not_found(exc):
                return None
            raise

    def _missing_bindings() -> list[tuple[str, str]]:
        res = client.call(
            "iam", "ListAttachedRolePolicies", {"RoleName": SHARED_MPA_ROLE_NAME}
        )
        bindings = {
            (item["PolicyName"], item["PolicyType"])
            for item in (res.get("AttachedPolicyMetadata") or [])
        }
        if extra := bindings.difference(required):
            names = ", ".join(f"{name} ({kind})" for name, kind in sorted(extra))
            raise RuntimeError(
                f"新建共享角色 {SHARED_MPA_ROLE_NAME} 出现预期外的策略：{names}"
            )
        return [binding for binding in required if binding not in bindings]

    role = _get_role()
    reused = role is not None
    if role is None:
        try:
            client.call(
                "iam",
                "CreateRole",
                {
                    "RoleName": SHARED_MPA_ROLE_NAME,
                    "TrustPolicyDocument": json.dumps(MPA_TRUST_POLICY),
                    "Description": "VeADK managed MPA execution role",
                },
            )
        except HarnessInfraError as exc:
            if "AlreadyExists" not in (exc.code or "") and exc.status_code != 409:
                raise
            reused = True
        role = _wait_ready(_get_role, bool, "等待共享 MPA Role 可读超时")
    _validate_mpa_role_trust(role, account_id)

    if reused:
        return SHARED_MPA_ROLE_NAME, True

    policy_path = Path(__file__).with_name("runtime-policy.exclusive.json")
    policy_doc = json.loads(policy_path.read_text(encoding="utf-8"))
    required = (
        (MPA_RUNTIME_POLICY_NAME, "Custom"),
        (MPA_APM_EXPORT_POLICY_NAME, "System"),
    )

    missing = _missing_bindings()
    policy = _get_policy()
    if policy is None:
        try:
            client.call(
                "iam",
                "CreatePolicy",
                {
                    "PolicyName": MPA_RUNTIME_POLICY_NAME,
                    "PolicyDocument": json.dumps(policy_doc),
                    "Description": "Direct MPA exclusive Runtime permissions",
                },
            )
        except HarnessInfraError as exc:
            if "AlreadyExist" not in (exc.code or "") and exc.status_code != 409:
                raise
        policy = _wait_ready(
            _get_policy, bool, f"等待 IAM 策略 {MPA_RUNTIME_POLICY_NAME} 可读超时"
        )
    inner = policy.get("Policy", policy)
    if _canonical_policy(_parse_policy_doc(inner.get("PolicyDocument"))) != (
        _canonical_policy(policy_doc)
    ):
        raise RuntimeError(f"自定义策略 {MPA_RUNTIME_POLICY_NAME} 内容与预期冲突")

    for name, kind in missing:
        try:
            client.call(
                "iam",
                "AttachRolePolicy",
                {
                    "RoleName": SHARED_MPA_ROLE_NAME,
                    "PolicyName": name,
                    "PolicyType": kind,
                },
            )
        except HarnessInfraError as exc:
            if exc.code != "PolicyAttachConflict" and exc.status_code != 409:
                raise
    _wait_ready(
        _missing_bindings,
        lambda pending: not pending,
        "等待共享 MPA 角色策略绑定生效超时",
    )
    return SHARED_MPA_ROLE_NAME, False


def _field(obj: dict[str, Any], *names: str) -> Any:
    for name in names:
        if name in obj and obj[name] is not None:
            return obj[name]
    return None


def _pg_ready(status: Any) -> bool:
    normalized = str(status or "").lower()
    if normalized in {"failed", "error", "deleted", "createfailed", "initfailed"}:
        raise RuntimeError(f"AIDAP PostgreSQL 资源异常：{status}")
    return normalized in {"running", "ready", "available", "active", "normal"}


def parse_aidap_connection(result: dict[str, Any]) -> dict[str, str]:
    """解析 AIDAP DescribeDBAccountConnection 返回的连接串参数。"""
    examples = [
        item
        for item in (_field(result, "ConnectionExamples", "connection_examples") or [])
        if isinstance(item, dict)
        and str(_field(item, "ConnectionType", "connection_type") or "").lower()
        == "parameters"
    ]
    values: dict[str, str] = {}
    if len(examples) == 1:
        raw_text = str(
            _field(examples[0], "ConnectionExample", "connection_example") or ""
        )
        for line in raw_text.splitlines():
            key, sep, val = line.strip().partition("=")
            if not sep:
                continue
            val = val.strip()
            if len(val) >= 2 and val[0] in "\"'" and val[-1] == val[0]:
                val = val[1:-1]
            values[key] = val
    elif len(examples) > 1:
        raise RuntimeError("AIDAP 返回了多个 parameters 连接示例")
    else:
        url = str(_field(result, "ConnectionUrl", "connection_url") or "")
        account_pwd = str(
            result.get("AccountPassword") or result.get("account_password") or ""
        )
        account = str(_field(result, "AccountName", "account_name") or "")
        database = str(_field(result, "DatabaseName", "database_name") or "")
        parsed = urlsplit(url) if url else None
        if parsed and parsed.hostname and account_pwd and account and database:
            values = {
                "PGHOST": parsed.hostname,
                "PGPORT": str(parsed.port or 5432),
                "PGUSER": account,
                PG_PASS_KEY: account_pwd,
                "PGDATABASE": database,
                "PGSSLMODE": "require",
            }
    if not all(values.get(k) for k in PG_CORE_KEYS):
        raise RuntimeError("AIDAP 连接参数缺少必填字段")
    values.setdefault("PGPORT", "5432")
    values.setdefault("PGSSLMODE", "require")
    port = int(values["PGPORT"])
    if not 1 <= port <= 65535 or values["PGSSLMODE"] not in {
        "require",
        "verify-ca",
        "verify-full",
    }:
        raise RuntimeError("AIDAP 连接端口或 SSLMode 无效")
    if values["PGDATABASE"] != "aidb":
        raise RuntimeError(f"AIDAP 数据库名必须为 aidb，实际为 {values['PGDATABASE']}")
    return {k: values[k] for k in PG_ALL_KEYS}


def probe_postgres_tls(pg: dict[str, str], *, timeout_seconds: int = 900) -> None:
    """零依赖探测 Serverless PG 端口 TCP + PostgreSQL SSLRequest TLS 握手就绪。"""
    host = pg["PGHOST"]
    port = int(pg["PGPORT"])
    deadline = time.monotonic() + timeout_seconds
    ssl_ctx = ssl.create_default_context()
    last_reason = "not_observed"
    with wait_progress("等待 PostgreSQL TLS 就绪"):
        while True:
            try:
                with socket.create_connection((host, port), timeout=5) as raw_sock:
                    raw_sock.settimeout(5)
                    # PostgreSQL SSLRequest 报文：length=8, code=80877103
                    raw_sock.sendall(b"\x00\x00\x00\x08\x04\xd2\x16\x2f")
                    reply = raw_sock.recv(1)
                    if reply != b"S":
                        raise OSError(f"unexpected SSLRequest reply: {reply!r}")
                    with ssl_ctx.wrap_socket(raw_sock, server_hostname=host):
                        return
            except (OSError, ssl.SSLError) as exc:
                last_reason = type(exc).__name__
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"PostgreSQL TLS 探活超时（{host}:{port}, last={last_reason}）"
                )
            time.sleep(5)


class AidapClient:
    """使用 TOP V4 签名管理 AIDAP Serverless PG 工作区（无需 volcenginesdkaidap）。"""

    def __init__(self, client: VolcServiceClient) -> None:
        self.client = client

    def _call(self, action: str, body: dict[str, Any]) -> dict[str, Any]:
        return self.client.call("aidap", action, body)

    def _list(
        self, action: str, collection: str, **params: Any
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for offset in range(0, 10000, 100):
            res = self._call(action, {"Limit": 100, "Offset": offset, **params})
            batch = _field(res, collection, collection.lower()) or []
            if not isinstance(batch, list):
                raise TypeError(f"aidap:{action} 返回的 {collection} 格式无效")
            rows.extend(item for item in batch if isinstance(item, dict))
            if len(batch) < 100:
                return rows
        raise RuntimeError(f"aidap:{action} 分页超出限制")

    def create_workspace(self, ws_name: str, deployment_name: str) -> str:
        res = self._call(
            "CreateWorkspace",
            {
                "WorkspaceName": ws_name,
                "ProjectName": "default",
                "EngineVersion": "PostgreSQL_17",
                "WorkspaceTags": [{"Key": "mpa-deployment", "Value": deployment_name}],
            },
        )
        ws = _field(res, "Workspace", "workspace")
        wid = _field(res, "WorkspaceId", "workspace_id") or (
            _field(ws, "WorkspaceId", "workspace_id") if isinstance(ws, dict) else None
        )
        if not isinstance(wid, str) or not wid:
            raise RuntimeError("aidap:CreateWorkspace 响应缺少 WorkspaceId")
        return wid

    def find_workspace_by_name(self, ws_name: str) -> str | None:
        rows = self._list("DescribeWorkspaces", "Workspaces", Search=ws_name)
        matches = [
            row
            for row in rows
            if _field(row, "WorkspaceName", "workspace_name") == ws_name
        ]
        if len(matches) > 1:
            raise RuntimeError(f"存在多个同名 AIDAP Workspace：{ws_name}")
        if not matches:
            return None
        wid = _field(matches[0], "WorkspaceId", "workspace_id")
        return str(wid) if wid else None

    def try_connection(self, workspace_id: str) -> dict[str, str] | None:
        branches = [
            b
            for b in self._list(
                "DescribeBranches", "Branches", WorkspaceId=workspace_id
            )
            if _field(b, "BranchName", "branch_name") == "main"
        ]
        if len(branches) != 1 or not _pg_ready(
            _field(branches[0], "BranchStatus", "branch_status")
        ):
            return None
        branch_id = str(_field(branches[0], "BranchId", "branch_id") or "")
        if not branch_id:
            return None
        computes_res = self._call(
            "DescribeComputes",
            {
                "WorkspaceId": workspace_id,
                "BranchId": branch_id,
                "ServiceType": "Database",
            },
        )
        computes = [
            c
            for c in (_field(computes_res, "Computes", "computes") or [])
            if isinstance(c, dict) and not _field(c, "Disabled", "disabled")
        ]
        primary = [
            c
            for c in computes
            if str(_field(c, "ComputeRole", "compute_role") or "").lower()
            in {"primary", "readwrite", "read_write"}
        ]
        candidates = primary or computes
        if len(candidates) != 1 or not _pg_ready(
            _field(candidates[0], "ComputeStatus", "compute_status")
        ):
            return None
        compute_id = str(_field(candidates[0], "ComputeId", "compute_id") or "")
        if not compute_id:
            return None
        endpoints_res = self._call(
            "DescribeWorkspaceEndpoint",
            {
                "WorkspaceId": workspace_id,
                "BranchId": branch_id,
                "ComputeId": compute_id,
            },
        )
        public_addrs = [
            addr
            for ep in (_field(endpoints_res, "Endpoints", "endpoints") or [])
            if isinstance(ep, dict)
            for addr in (_field(ep, "Addresses", "addresses") or [])
            if isinstance(addr, dict)
            and str(_field(addr, "AddressType", "address_type") or "").lower()
            == "public"
        ]
        if not public_addrs:
            return None
        if len(public_addrs) > 1:
            raise RuntimeError("AIDAP Workspace 返回多个公网地址")
        address_id = str(_field(public_addrs[0], "AddressId", "address_id") or "")
        accounts = [
            a
            for a in self._list(
                "DescribeDBAccounts",
                "Accounts",
                WorkspaceId=workspace_id,
                BranchId=branch_id,
            )
            if _field(a, "AccountName", "account_name") == "user_admin"
        ]
        databases = [
            d
            for d in self._list(
                "DescribeDatabases",
                "Databases",
                WorkspaceId=workspace_id,
                BranchId=branch_id,
            )
            if _field(d, "DatabaseName", "database_name") == "aidb"
        ]
        if not address_id or not accounts or not databases:
            return None
        conn = self._call(
            "DescribeDBAccountConnection",
            {
                "WorkspaceId": workspace_id,
                "BranchId": branch_id,
                "ComputeId": compute_id,
                "AddressId": address_id,
                "AccountName": "user_admin",
                "DatabaseName": "aidb",
            },
        )
        return parse_aidap_connection(conn)

    def wait_connection(
        self, workspace_id: str, *, timeout_seconds: int = 900
    ) -> dict[str, str]:
        deadline = time.monotonic() + timeout_seconds
        with wait_progress("等待 AIDAP Serverless PG 就绪") as progress:
            while True:
                try:
                    conn = self.try_connection(workspace_id)
                except HarnessInfraError as exc:
                    if (
                        exc.operation != "aidap:DescribeWorkspaceEndpoint"
                        or exc.status_code != 400
                        or exc.code != "OperationDenied_WorkspaceStatusNotRunning"
                    ):
                        raise
                    progress("Workspace 尚未 Running")
                    conn = None
                if conn is not None:
                    return conn
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"等待 AIDAP Workspace {workspace_id} 就绪超时")
                time.sleep(5)

    def delete_workspace(self, workspace_id: str) -> None:
        def _read() -> dict[str, Any] | None:
            try:
                res = self._call(
                    "DescribeWorkspaceDetail", {"WorkspaceId": workspace_id}
                )
            except HarnessInfraError as exc:
                if is_not_found(exc):
                    return None
                raise
            ws = _field(res, "Workspace", "workspace")
            ws = ws if isinstance(ws, dict) else res
            status = str(
                _field(ws, "WorkspaceStatus", "workspace_status") or ""
            ).lower()
            if status in {"deleted", "closed"}:
                return None
            return ws

        ws = _read()
        if ws is None:
            return
        status = str(_field(ws, "WorkspaceStatus", "workspace_status") or "").lower()
        if status != "deleting":
            setting = _field(ws, "WorkspaceSetting", "workspace_setting")
            flags = (
                _field(ws, "DeletionProtectionStatus", "deletion_protection_status"),
                _field(setting, "DeletionProtection", "deletion_protection")
                if isinstance(setting, dict)
                else None,
            )
            if any(
                str(flag or "").lower()
                in {
                    "true",
                    "enabled",
                    "enable",
                    "on",
                    "deletionprotectionenabled",
                    "deletionprotectionenable",
                }
                for flag in flags
            ):
                self._call(
                    "ModifyWorkspaceDeletionProtectionPolicy",
                    {"WorkspaceId": workspace_id, "DeletionProtection": "Disabled"},
                )
            try:
                self._call("DeleteWorkspace", {"WorkspaceId": workspace_id})
            except HarnessInfraError as exc:
                if not is_not_found(exc):
                    raise
        deadline = time.monotonic() + 600
        with wait_progress("删除 AIDAP Serverless PG"):
            while time.monotonic() < deadline:
                current = _read()
                if current is None:
                    return
                cur_status = str(
                    _field(current, "WorkspaceStatus", "workspace_status") or ""
                ).lower()
                if cur_status in {"deletefailed", "failed", "error"}:
                    raise RuntimeError(f"删除 AIDAP Workspace 失败：{cur_status}")
                time.sleep(3)
        raise TimeoutError(f"删除 AIDAP Workspace {workspace_id} 超时")


def private_only_enabled(section: dict[str, Any], cli_flag: bool) -> bool:
    """网关准备和 MPA 部署使用同一个入口开关。"""
    configured = section.get("private_only", False)
    if not isinstance(configured, bool):
        raise ValueError("mpa.private_only 必须是布尔值 true 或 false")
    return cli_flag or configured


def matches_ingress(network: dict[str, Any], private_only: bool) -> bool:
    return network.get("EnablePrivateNetwork") is True and network.get(
        "EnablePublicNetwork"
    ) is (not private_only)


def runtime_endpoint(runtime: dict[str, Any], *, private_only: bool = False) -> str:
    """仅私网模式只认明确标记为 private 的地址，禁止回退到顶层 Endpoint。"""
    kind = "private" if private_only else "public"
    networks = runtime.get("NetworkConfigurations") or []
    if private_only and any(
        isinstance(item, dict) and str(item.get("NetworkType")).lower() == "public"
        for item in networks
    ):
        raise RuntimeError("仅私网模式下 Main Runtime 仍有公网入口")
    for item in networks:
        if (
            isinstance(item, dict)
            and str(item.get("NetworkType") or "").lower() == kind
            and item.get("Endpoint")
        ):
            return str(item["Endpoint"]).rstrip("/")
    if private_only:
        return ""
    endpoint = runtime.get("Endpoint") or ""
    return str(endpoint).rstrip("/")


def runtime_api_key(runtime: dict[str, Any]) -> str:
    """校验并读取 Runtime Header KeyAuth ApiKey。"""
    auth = runtime.get("AuthorizerConfiguration") or {}
    if auth.get("CustomJwtAuthorizer"):
        raise RuntimeError("Main Runtime 不应启用 CustomJwtAuthorizer")
    key_auth = auth.get("KeyAuth") or {}
    key = key_auth.get("ApiKey") or ""
    if (
        not key
        or str(key_auth.get("ApiKeyName") or "").lower() != "authorization"
        or str(key_auth.get("ApiKeyLocation") or "").lower() != "header"
    ):
        raise RuntimeError("Main Runtime 缺少有效的 Authorization Header KeyAuth 凭据")
    return str(key)


class MpaRuntimeClient:
    """直接调用 MPA Main Runtime HTTP/SSE 接口；错误信息自动脱敏。"""

    def __init__(
        self,
        runtime: dict[str, Any],
        *,
        user_id: str = "mpa-sample-user",
        private_only: bool = False,
    ) -> None:
        self.base_url = runtime_endpoint(runtime, private_only=private_only)
        if not self.base_url:
            kind = "私网" if private_only else "公网"
            raise RuntimeError(f"GetRuntime 未返回{kind} Endpoint")
        self.api_key = runtime_api_key(runtime)
        self.user_id = user_id

    def _headers(
        self, *, accept: str = "application/json", extra: dict[str, str] | None = None
    ) -> dict[str, str]:
        headers = {
            "Accept": accept,
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
            "X-MPA-Channel-Key": self.api_key,
            "x-user-id": self.user_id,
        }
        if extra:
            headers.update(extra)
        return headers

    def request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        extra_headers: dict[str, str] | None = None,
        allowed: tuple[int, ...] = (),
        timeout: tuple[int, int] = (10, 45),
    ) -> dict[str, Any]:
        url = self.base_url + path
        try:
            response = requests.request(
                method,
                url,
                json=body,
                headers=self._headers(extra=extra_headers),
                timeout=timeout,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise RuntimeError(
                f"MPA Runtime {method} {path} 请求失败：{type(exc).__name__}"
            ) from None
        if response.status_code not in allowed and response.status_code >= 400:
            req_id = (
                response.headers.get("X-Request-Id")
                or response.headers.get("x-request-id")
                or ""
            )
            try:
                detail = response.json()
            except ValueError:
                detail = response.text[:300]
            msg = json.dumps(redact(detail), ensure_ascii=False).replace(
                self.api_key, "<redacted>"
            )
            raise RuntimeError(
                f"MPA Runtime {method} {path} HTTP {response.status_code}: {msg}"
                + (f" (RequestId={req_id})" if req_id else "")
            )
        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError:
            return {}

    def health(self) -> dict[str, Any]:
        return self.request("GET", "/health")

    def create_session(self) -> dict[str, Any]:
        return self.request("POST", "/api/v1/sessions", {})

    def run_turn(
        self, session_id: str, content: str, idempotency_key: str
    ) -> dict[str, Any]:
        return self.request(
            "POST",
            f"/api/v1/sessions/{quote(session_id, safe='')}/run",
            {"content": content},
            extra_headers={"Idempotency-Key": idempotency_key},
        )

    def get_events(self, session_id: str) -> list[dict[str, Any]]:
        res = self.request(
            "GET", f"/api/v1/sessions/{quote(session_id, safe='')}/events"
        )
        events = res.get("events")
        return events if isinstance(events, list) else []

    def stream_sse(self, session_id: str, invocation_id: str) -> list[dict[str, Any]]:
        """订阅 /api/v1/sessions/{id}/sse，解析 message/done/error 事件帧。"""
        url = self.base_url + f"/api/v1/sessions/{quote(session_id, safe='')}/sse"
        headers = self._headers(accept="text/event-stream")
        collected: list[dict[str, Any]] = []
        deadline = time.monotonic() + 300
        saw_done = False

        def _handle_frame(kind: str, raw: str) -> bool:
            if not raw:
                return False
            payload = json.loads(raw)
            if kind == "error":
                safe = json.dumps(redact(payload), ensure_ascii=False).replace(
                    self.api_key, "<redacted>"
                )
                raise RuntimeError(f"MPA SSE 错误：{safe}")
            if kind == "done":
                if isinstance(payload, dict) and payload.get("status") == "error":
                    raise RuntimeError(
                        f"MPA 对话执行失败：{payload.get('reason') or 'error'}"
                    )
                return True
            if isinstance(payload, dict):
                collected.append(payload)
                safe_line = json.dumps(redact(payload), ensure_ascii=False).replace(
                    self.api_key, "<redacted>"
                )
                print(safe_line, flush=True)
            return False

        try:
            with requests.post(
                url,
                json={"invocationId": invocation_id},
                headers=headers,
                timeout=(10, 90),
                stream=True,
                allow_redirects=False,
            ) as response:
                if response.status_code >= 400:
                    raise RuntimeError(
                        f"MPA Runtime POST /sse HTTP {response.status_code}"
                    )
                event_name = ""
                data_lines: list[bytes] = []
                for line in response.iter_lines(chunk_size=1):
                    if time.monotonic() > deadline:
                        raise TimeoutError("等待 MPA SSE 对话结束超时")
                    if line.startswith(b"event:"):
                        event_name = line[6:].strip().decode("utf-8", errors="replace")
                    elif line.startswith(b"data:"):
                        data_lines.append(line[5:].lstrip())
                    elif not line and (data_lines or event_name):
                        raw = b"\n".join(data_lines).decode("utf-8", errors="replace")
                        data_lines.clear()
                        kind = event_name or "message"
                        event_name = ""
                        if _handle_frame(kind, raw):
                            saw_done = True
                            return collected
                if data_lines or event_name:
                    raw = b"\n".join(data_lines).decode("utf-8", errors="replace")
                    if _handle_frame(event_name or "message", raw):
                        saw_done = True
        except requests.RequestException as exc:
            raise RuntimeError(f"MPA SSE 连接中断：{type(exc).__name__}") from None
        if not saw_done:
            raise RuntimeError("MPA SSE 连接结束，但未收到 done 结束帧")
        return collected
