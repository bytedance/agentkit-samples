"""Resource-specific cleanup probes over delivery references, never Terraform State."""

import json
import os
import hashlib
import re
import stat
import sys
import time
from pathlib import Path

from engine.verify.acceptance import (
    IDENTITY_INBOUND_AUTH_ABSENT_CODES,
    IDENTITY_INBOUND_AUTH_SERVICE,
    IDENTITY_INBOUND_AUTH_VERSION,
    MODEL_GATEWAY_KEY_CACHE_TTL_SECONDS,
)
from engine.errors import Blocked, emit

FILE = "cleanup-resource-references.json"
AGENT = {
    "gateway": ("GetGateway", "GatewayId", "ResourceNotFound.GatewayInstance"),
    "gateway_consumer": (
        "GetGatewayConsumer",
        "ConsumerId",
        "ResourceNotFound.GatewayConsumer",
    ),
    "gateway_consumer_api_key": (
        "GetGatewayConsumerApiKey",
        "ConsumerApiKeyId",
        "ResourceNotFound.GatewayConsumerApiKey",
    ),
    "model_gateway_consumer_config": (
        "GetModelGatewayConsumerConfig",
        "ConsumerId",
        "ResourceNotFound.Consumer",
    ),
    "runtime": ("GetRuntime", "RuntimeId", "InvalidAgentKitRuntime.NotFound"),
    "tool": ("GetTool", "ToolId", "InvalidResource.NotFound"),
}
_SAFE_ID = re.compile(r"[A-Za-z0-9_.-]{6,128}")
MODEL_DELETE_PROBES = {
    "volcenginecc_agentkit_gateway.model[0]": (
        "GetGatewayInstance",
        "GatewayInstanceId",
        "GatewayInstance",
        {"ResourceNotFound.GatewayInstance"},
    ),
    "volcenginecc_agentkit_model_gateway.model[0]": (
        "GetModelGateway",
        "ModelGatewayId",
        "ModelGateway",
        {"ResourceNotFound.ModelGateway"},
    ),
    "volcenginecc_agentkit_model_gateway_provider.model": (
        "GetModelGatewayProvider",
        "ProviderId",
        "Provider",
        {"ResourceNotFound.Provider", "ResourceNotFound.ModelGatewayProvider"},
    ),
}


def deletion_read(api, operation, version, service, body, missing, matches):
    evidence = {"operation": operation, "observed_at": int(time.time())}
    try:
        obj, http, headers = api.call_api(
            f"/{operation}/{version}/{service}/post/application_json/",
            "POST",
            {},
            [],
            {"Accept": "application/json", "Content-Type": "application/json"},
            body=body,
            response_type="object",
            auth_settings=["volcengineSign"],
            _return_http_data_only=False,
            _request_timeout=(5, 20),
        )
        if (
            http != 200
            or (obj.get("ResponseMetadata") or {}).get("Error")
            or not matches(obj)
        ):
            return "not-readable"
        evidence.update(http=http, request_id=_response_request_id(obj, headers))
        return {"state": "present", "evidence": evidence}
    except Exception as exc:
        try:
            raw = json.loads(exc.body)
            code = raw["ResponseMetadata"]["Error"]["Code"]
        except (ValueError, TypeError, KeyError, AttributeError):
            return "not-readable"
        if getattr(exc, "status", None) != 404 or code not in missing:
            return "not-readable"
        evidence.update(http=404, code=code, request_id=_response_request_id(raw, {}))
        return {"state": "absent", "evidence": evidence}


def model_delete_observation(cloud, address, resource_id):
    if not isinstance(resource_id, str) or not _SAFE_ID.fullmatch(resource_id):
        return "not-readable"
    action, key, wrapper, missing = MODEL_DELETE_PROBES[address]
    return deletion_read(
        cloud.api,
        action,
        "2025-10-30",
        "agentkit",
        {key: resource_id},
        missing,
        lambda body: (body.get(wrapper) or {}).get(key) == resource_id,
    )


def cp_delete_observation(
    cloud, region, workspace, pipeline=None, *, expect_pipeline=False
):
    import volcenginesdkcore as core
    from copy import copy

    if not isinstance(workspace, str) or not _SAFE_ID.fullmatch(workspace):
        return "not-readable"
    if expect_pipeline and (
        not isinstance(pipeline, str) or not _SAFE_ID.fullmatch(pipeline)
    ):
        return "not-readable"
    kind, identifier = (
        ("Pipeline", f"{workspace}|{pipeline}")
        if expect_pipeline
        else ("Workspace", workspace)
    )
    config = copy(cloud.api.configuration)
    config.host = f"cloudcontrol.{region}.volcengineapi.com"
    return deletion_read(
        core.ApiClient(config),
        "GetResource",
        "2025-06-01",
        "cloudcontrol",
        {
            "TypeName": "Volcengine::CP::" + kind,
            "Identifier": identifier,
            "RegionID": region,
        },
        {"NotFound"},
        lambda obj: (obj.get("Result", obj).get("ResourceDescription") or {}).get(
            "Identifier"
        )
        == identifier,
    )


def _safe_request_id(value):
    return value if isinstance(value, str) and _SAFE_ID.fullmatch(value) else None


def _response_request_id(obj, headers):
    if isinstance(obj, dict) and isinstance(obj.get("ResponseMetadata"), dict):
        rid = _safe_request_id(obj["ResponseMetadata"].get("RequestId"))
        if rid:
            return rid
    if hasattr(headers, "get"):
        for key in (
            "X-Top-Request-Id",
            "x-top-request-id",
            "RequestId",
            "x-faas-request-id",
            "x-request-id",
            "X-TT-LOGID",
            "x-tt-logid",
        ):
            rid = _safe_request_id(headers.get(key))
            if rid:
                return rid
    return None


def _error_meta(exc):
    try:
        metadata = json.loads(exc.body)["ResponseMetadata"]
        code = metadata["Error"]["Code"]
        rid = _safe_request_id(metadata.get("RequestId"))
    except (ValueError, KeyError, TypeError, AttributeError):
        return getattr(exc, "status", None), None, None
    return getattr(exc, "status", None), code if isinstance(code, str) else None, rid


def _identity_call(cloud, action, body):
    api = getattr(cloud, "api", None)
    if api is None:
        raise AttributeError("cloud api client unavailable")
    return api.call_api(
        f"/{action}/{IDENTITY_INBOUND_AUTH_VERSION}/{IDENTITY_INBOUND_AUTH_SERVICE}/post/application_json/",
        "POST",
        {},
        [],
        {"Accept": "application/json", "Content-Type": "application/json"},
        body=body,
        response_type="object",
        auth_settings=["volcengineSign"],
        _return_http_data_only=False,
        _request_timeout=(5, 20),
    )


def wait_for_key_cache_window(
    deleted_at, *, clock=time.time, sleep=time.sleep, wait=True
):
    """Wait out remaining 30s data-plane Redis cache TTL before 404 readback; return elapsed_seconds."""
    if deleted_at is None:
        return None
    remaining = MODEL_GATEWAY_KEY_CACHE_TTL_SECONDS - (clock() - deleted_at)
    if wait and remaining > 0:
        print(
            f"等待模型网关数据面 {MODEL_GATEWAY_KEY_CACHE_TTL_SECONDS}s 缓存窗口到期"
            f"（剩余 {remaining:.1f}s）后再读回 Consumer API Key...",
            file=sys.stderr,
            flush=True,
        )
        sleep(remaining)
    return round(max(0.0, clock() - deleted_at), 3)


def _list_inbound_auth_configs(cloud, runtime_id, auth_type="ApiKey", *, paginate=True):
    page_size = 20
    obj, status, headers = _identity_call(
        cloud,
        "ListInboundAuthConfigs",
        {
            "InstanceId": runtime_id,
            "AuthType": auth_type,
            "PageNumber": 1,
            "PageSize": page_size,
        },
    )
    rid = _response_request_id(obj, headers)
    if status != 200 or not isinstance(obj, dict):
        return {
            "state": "not-readable",
            "reason": "Identity ListInboundAuthConfigs 返回状态或结构不可核对",
        }, {
            "list_http": status if isinstance(status, int) else None,
            "list_request_id": rid,
        }
    total = obj.get("TotalCount")
    if type(total) is not int or total < 0:
        return {
            "state": "not-readable",
            "reason": "Identity ListInboundAuthConfigs 返回的 TotalCount 不可核对",
        }, {
            "list_http": 200,
            "list_request_id": rid,
        }
    if "InboundAuthConfigs" not in obj or not isinstance(
        obj["InboundAuthConfigs"], list
    ):
        return {
            "state": "not-readable",
            "reason": "Identity ListInboundAuthConfigs 返回的 InboundAuthConfigs 不可核对",
        }, {
            "list_http": 200,
            "list_total_count": total,
            "list_request_id": rid,
        }
    rows = obj["InboundAuthConfigs"]
    if total == 0:
        if rows:
            return {
                "state": "not-readable",
                "reason": "Identity ListInboundAuthConfigs 返回的 TotalCount 与列表长度不一致",
            }, {
                "list_http": 200,
                "list_total_count": 0,
                "list_items_empty": False,
                "list_request_id": rid,
            }
        return "absent", {
            "list_http": 200,
            "list_total_count": 0,
            "list_items_empty": True,
            "inbound_auth_config_ids": [],
            "list_request_id": rid,
        }
    if not rows or any(not isinstance(row, dict) for row in rows):
        return {
            "state": "not-readable",
            "reason": "Identity ListInboundAuthConfigs 分页或条目字段不完整",
        }, {
            "list_http": 200,
            "list_total_count": total,
            "list_items_empty": False,
            "list_request_id": rid,
        }
    all_rows = list(rows)
    if paginate:
        for page in range(2, 51):
            if len(all_rows) >= total:
                break
            next_obj, next_status, _ = _identity_call(
                cloud,
                "ListInboundAuthConfigs",
                {
                    "InstanceId": runtime_id,
                    "AuthType": auth_type,
                    "PageNumber": page,
                    "PageSize": page_size,
                },
            )
            if (
                next_status != 200
                or not isinstance(next_obj, dict)
                or type(next_obj.get("TotalCount")) is not int
                or next_obj["TotalCount"] != total
                or "InboundAuthConfigs" not in next_obj
                or not isinstance(next_obj["InboundAuthConfigs"], list)
            ):
                return {
                    "state": "not-readable",
                    "reason": "Identity ListInboundAuthConfigs 分页返回不可核对",
                }, {
                    "list_http": next_status if isinstance(next_status, int) else None,
                    "list_total_count": total,
                    "list_items_empty": False,
                    "list_request_id": rid,
                }
            page_rows = next_obj["InboundAuthConfigs"]
            if not page_rows or any(not isinstance(row, dict) for row in page_rows):
                return {
                    "state": "not-readable",
                    "reason": "Identity ListInboundAuthConfigs 分页条目不完整",
                }, {
                    "list_http": 200,
                    "list_total_count": total,
                    "list_items_empty": False,
                    "list_request_id": rid,
                }
            all_rows.extend(page_rows)
        if len(all_rows) < total:
            return {
                "state": "not-readable",
                "reason": "Identity ListInboundAuthConfigs 分页未取全",
            }, {
                "list_http": 200,
                "list_total_count": total,
                "list_items_empty": False,
                "list_request_id": rid,
            }
    config_ids = []
    for row in all_rows:
        if row.get("InstanceId") != runtime_id or row.get("AuthType") not in (
            None,
            auth_type,
        ):
            return {
                "state": "not-readable",
                "reason": "Identity ListInboundAuthConfigs 返回条目与目标 Runtime 或鉴权类型不匹配",
            }, {
                "list_http": 200,
                "list_total_count": total,
                "list_items_empty": False,
                "list_request_id": rid,
            }
        cid = row.get("InboundAuthConfigId")
        if not isinstance(cid, str) or not cid or cid.strip() != cid:
            return {
                "state": "not-readable",
                "reason": "Identity ListInboundAuthConfigs 条目缺少有效的 InboundAuthConfigId",
            }, {
                "list_http": 200,
                "list_total_count": total,
                "list_items_empty": False,
                "list_request_id": rid,
            }
        config_ids.append(cid)
    # Discard ApiKeyAuthConfigs[].ApiKey values immediately; retain only non-secret identifiers.
    return "present", {
        "list_http": 200,
        "list_total_count": total,
        "list_items_empty": False,
        "inbound_auth_config_ids": list(dict.fromkeys(config_ids)),
        "list_request_id": rid,
    }


def _get_inbound_auth_config(cloud, inbound_auth_config_id):
    if (
        not isinstance(inbound_auth_config_id, str)
        or not inbound_auth_config_id
        or inbound_auth_config_id.strip() != inbound_auth_config_id
    ):
        return {
            "state": "not-readable",
            "reason": "Identity InboundAuthConfigId 无效",
        }, None
    try:
        obj, status, headers = _identity_call(
            cloud,
            "GetInboundAuthConfig",
            {
                "InboundAuthConfigId": inbound_auth_config_id,
            },
        )
    except Exception as exc:
        http, code, rid = _error_meta(exc)
        detail = {
            "inbound_auth_config_id": inbound_auth_config_id,
            "get_http": http,
            "get_code": code,
            "get_request_id": rid,
        }
        if http == 404 and code in IDENTITY_INBOUND_AUTH_ABSENT_CODES:
            return "absent", detail
        return {
            "state": "not-readable",
            "reason": "Identity GetInboundAuthConfig 未返回可核对的 404 NotFound",
        }, detail
    rid = _response_request_id(obj, headers)
    detail = {
        "inbound_auth_config_id": inbound_auth_config_id,
        "get_http": status,
        "get_request_id": rid,
    }
    if (
        status != 200
        or not isinstance(obj, dict)
        or obj.get("InboundAuthConfigId") != inbound_auth_config_id
    ):
        return {
            "state": "not-readable",
            "reason": "Identity GetInboundAuthConfig 返回的 ID 与预期不符",
        }, detail
    # Discard all key values returned by GetInboundAuthConfig.
    return "present", detail


def discover_runtime_inbound_auth_ids(cloud, runtime_id, *, auth_type="ApiKey"):
    """Read-only pre-delete lookup of non-secret InboundAuthConfigId values; never returns ApiKey."""
    if (
        not isinstance(runtime_id, str)
        or not runtime_id
        or getattr(cloud, "api", None) is None
    ):
        return None
    try:
        state, meta = _list_inbound_auth_configs(cloud, runtime_id, auth_type=auth_type)
    except Exception:
        return None
    if state == "present" and isinstance(meta, dict):
        return list(meta["inbound_auth_config_ids"])
    if state == "absent":
        return []
    return None


def verify_runtime_inbound_auth_absent(
    cloud,
    runtime_id,
    inbound_auth_config_id=None,
    *,
    auth_type="ApiKey",
    return_detail=False,
    emit_events=True,
):
    """Verify KeyAuth Runtime inbound API Key cleanup via Identity List + optional exact Get 404."""
    observed_at = int(time.time())
    detail = {
        "runtime_id": runtime_id,
        "auth_type": auth_type,
        "observed_at": observed_at,
    }

    def finish(state):
        if isinstance(state, str):
            detail["state"] = state
            detail["reclaimed"] = state == "absent"
        else:
            detail["state"] = "not-readable"
            detail["reclaimed"] = False
        cleaned = {k: v for k, v in detail.items() if v is not None}
        return (state, cleaned) if return_detail else state

    if not isinstance(runtime_id, str) or not runtime_id:
        return finish(
            {
                "state": "not-readable",
                "reason": "缺少 Runtime ID，无法独立校验 Identity InboundAuthConfig（ApiKey）已回收",
            }
        )
    if getattr(cloud, "api", None) is None:
        return finish(
            {
                "state": "not-readable",
                "reason": "缺少签名 API 客户端，无法调用 Identity ListInboundAuthConfigs",
            }
        )
    try:
        list_state, list_meta = _list_inbound_auth_configs(
            cloud, runtime_id, auth_type=auth_type, paginate=False
        )
    except Exception:
        return finish(
            {
                "state": "not-readable",
                "reason": "Identity ListInboundAuthConfigs 查询失败，无法确认入站 API Key 已回收",
            }
        )
    if isinstance(list_meta, dict):
        for key in (
            "list_http",
            "list_total_count",
            "list_items_empty",
            "list_request_id",
        ):
            if list_meta.get(key) is not None:
                detail[key] = list_meta[key]
        if list_meta.get("list_request_id"):
            detail["request_id"] = list_meta["list_request_id"]
        if list_state == "present" and list_meta.get("inbound_auth_config_ids"):
            detail["inbound_auth_config_id"] = list_meta["inbound_auth_config_ids"][0]
    if list_state != "absent":
        return finish(list_state)

    if inbound_auth_config_id is None or inbound_auth_config_id == "":
        config_ids = []
    elif isinstance(inbound_auth_config_id, str):
        config_ids = [inbound_auth_config_id]
    elif isinstance(inbound_auth_config_id, (list, tuple)):
        config_ids = list(dict.fromkeys(inbound_auth_config_id))
    elif isinstance(inbound_auth_config_id, set):
        config_ids = sorted(inbound_auth_config_id, key=str)
    else:
        return finish(
            {
                "state": "not-readable",
                "reason": "Identity InboundAuthConfigId 引用格式不可核对",
            }
        )

    present_meta = None
    unreadable = None
    get_receipts = []
    for cid in config_ids:
        get_state, get_meta = _get_inbound_auth_config(cloud, cid)
        if get_state == "present" and present_meta is None:
            present_meta = get_meta
        elif get_state != "absent" and unreadable is None:
            unreadable = (get_state, get_meta)
        elif get_state == "absent":
            get_receipts.append(get_meta)

    if present_meta is not None:
        for key in ("inbound_auth_config_id", "get_http", "get_code", "get_request_id"):
            if present_meta.get(key) is not None:
                detail[key] = present_meta[key]
        if present_meta.get("get_request_id"):
            detail["request_id"] = present_meta["get_request_id"]
        else:
            detail.pop("request_id", None)
        detail["verified_config_count"] = len(get_receipts)
        return finish("present")
    if unreadable is not None:
        u_state, u_meta = unreadable
        if isinstance(u_meta, dict):
            for key in (
                "inbound_auth_config_id",
                "get_http",
                "get_code",
                "get_request_id",
            ):
                if u_meta.get(key) is not None:
                    detail[key] = u_meta[key]
            if u_meta.get("get_request_id"):
                detail["request_id"] = u_meta["get_request_id"]
            else:
                detail.pop("request_id", None)
        detail["verified_config_count"] = len(get_receipts)
        return finish(u_state)
    if get_receipts:
        primary = get_receipts[0]
        detail["inbound_auth_config_id"] = primary["inbound_auth_config_id"]
        detail["get_http"] = primary["get_http"]
        detail["get_code"] = primary["get_code"]
        detail["verified_config_count"] = len(get_receipts)
        if all(
            isinstance(r.get("get_request_id"), str) and r["get_request_id"]
            for r in get_receipts
        ):
            detail["get_request_id"] = primary["get_request_id"]
            detail["request_id"] = primary["get_request_id"]
        else:
            detail.pop("get_request_id", None)
            detail.pop("request_id", None)

    if emit_events:
        emit(
            "destroy_readback",
            action="ListInboundAuthConfigs",
            status="absent",
            runtime_id=runtime_id,
            auth_type=auth_type,
            http=200,
            total_count=0,
            request_id=detail.get("list_request_id"),
        )
        for receipt in get_receipts:
            emit(
                "destroy_readback",
                action="GetInboundAuthConfig",
                status="absent",
                runtime_id=runtime_id,
                inbound_auth_config_id=receipt["inbound_auth_config_id"],
                http=404,
                code=receipt["get_code"],
                request_id=receipt.get("get_request_id"),
            )
    return finish("absent")


def _runtime_auth_type(values):
    raw = values.get("authorizer_configuration") if isinstance(values, dict) else None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if isinstance(raw, dict) and (
        isinstance(raw.get("KeyAuth"), dict) or isinstance(raw.get("key_auth"), dict)
    ):
        return "ApiKey"
    return None


class Reader:
    def __init__(
        self,
        cloud,
        directory,
        config,
        *,
        clock=None,
        sleep=None,
        wait_key_cache_ttl=False,
    ):
        self.cloud, self.directory, self.config = cloud, Path(directory), config
        self._clock = clock or time.time
        self._sleep = sleep or time.sleep
        self.wait_key_cache_ttl = bool(wait_key_cache_ttl)
        self.details = {}
        self.context = hashlib.sha256(
            json.dumps(
                {
                    k: config.get(k)
                    for k in (
                        "account_id",
                        "expected_account_id",
                        "region",
                        "delivery_run",
                        "name",
                    )
                },
                sort_keys=True,
            ).encode()
        ).hexdigest()
        path = self.directory / FILE
        if path.is_symlink():
            raise Blocked("CLEANUP_REFERENCE_FILE_INVALID")
        try:
            if path.exists():
                with os.fdopen(
                    os.open(
                        path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
                    ),
                    "rb",
                ) as stream:
                    info = os.fstat(stream.fileno())
                    if (
                        not stat.S_ISREG(info.st_mode)
                        or info.st_uid != os.getuid()
                        or info.st_mode & 0o077
                        or info.st_size > 1048576
                    ):
                        raise ValueError()
                    saved = json.load(stream)
            else:
                saved = {
                    "schema_version": 1,
                    "context_sha256": self.context,
                    "resources": {},
                }
            if (
                saved.get("schema_version") != 1
                or not isinstance(saved.get("resources"), dict)
                or saved.get("context_sha256") != self.context
                or any(
                    not isinstance(v, dict)
                    or any(not isinstance(x, str) for x in v.values())
                    for v in saved["resources"].values()
                )
            ):
                raise ValueError()
            self.resources = saved["resources"]
        except (ValueError, OSError, AttributeError):
            raise Blocked("CLEANUP_REFERENCE_FILE_INVALID") from None

    def _save(self):
        path = self.directory / FILE
        if path.is_symlink():
            raise Blocked("CLEANUP_REFERENCE_FILE_INVALID")
        fd = os.open(
            path,
            os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0),
            0o600,
        )
        with os.fdopen(fd, "w") as stream:
            json.dump(
                {
                    "schema_version": 1,
                    "context_sha256": self.context,
                    "resources": self.resources,
                },
                stream,
            )

    def remember(self, parsed, allowed, *, creation=False):
        """Only identifiers from an owned delete plan; no live-state replica or secrets."""
        for row in parsed.get("resource_changes") or []:
            if (
                row.get("mode") != "managed"
                or row.get("address") not in allowed
                or row.get("change", {}).get("actions")
                != (["create"] if creation else ["delete"])
            ):
                continue
            before = row["change"].get("after" if creation else "before") or {}
            data = {
                k: before[k]
                for k in (
                    "id",
                    "gateway_id",
                    "runtime_id",
                    "tool_id",
                    "role_name",
                    "policy_name",
                    "name",
                    "registry",
                    "namespace",
                    "workspace_id",
                    "pipeline_id",
                )
                if isinstance(before.get(k), str) and before[k]
            }
            if (
                row["address"].startswith("volcenginecc_agentkit_runtime.")
                and _runtime_auth_type(before) == "ApiKey"
            ):
                data["auth_type"] = "ApiKey"
            self.resources[row["address"]] = {
                **self.resources.get(row["address"], {}),
                **data,
            }
        self._save()

    def record_inbound_auth_config(self, address, inbound_auth_config_id):
        """Persist only non-secret Identity InboundAuthConfigId values for a Runtime address."""
        if isinstance(inbound_auth_config_id, str):
            ids = [inbound_auth_config_id] if inbound_auth_config_id else []
        elif isinstance(inbound_auth_config_id, (list, tuple)):
            ids = list(
                dict.fromkeys(
                    x for x in inbound_auth_config_id if isinstance(x, str) and x
                )
            )
        else:
            ids = []
        if not ids:
            return
        entry = self.resources.setdefault(address, {})
        entry["inbound_auth_config_id"] = ids[0]
        entry["inbound_auth_config_ids"] = json.dumps(ids, separators=(",", ":"))
        entry.pop("inbound_auth_capture_failed", None)
        self._save()

    def mark_deleted(self, addresses, *, deleted_at=None):
        """Record deletion completion timestamp for Consumer API Key TTL verification."""
        ts = f"{float(deleted_at if deleted_at is not None else self._clock()):.3f}"
        changed = False
        for address in addresses or ():
            if isinstance(address, str) and address.startswith(
                "volcenginecc_agentkit_gateway_consumer_api_key."
            ):
                self.resources.setdefault(address, {})["deleted_at"] = ts
                changed = True
        if changed:
            self._save()

    @staticmethod
    def _stored_inbound_auth_ids(data):
        raw_json = data.get("inbound_auth_config_ids")
        if raw_json is not None:
            try:
                parsed = json.loads(raw_json)
            except ValueError:
                return None
            if not isinstance(parsed, list) or any(
                not isinstance(x, str) or not x for x in parsed
            ):
                return None
            return parsed
        cid = data.get("inbound_auth_config_id")
        return [cid] if isinstance(cid, str) and cid else []

    def capture_runtime_inbound_auth(self, addresses):
        """Pre-delete lookup of Identity InboundAuthConfigId for KeyAuth Runtimes; marks failures fail-closed."""
        for address in list(addresses):
            if not address.startswith("volcenginecc_agentkit_runtime."):
                continue
            data = self.resources.get(address) or {}
            if data.get("auth_type") != "ApiKey" or data.get("inbound_auth_config_id"):
                continue
            runtime_id = data.get("runtime_id") or data.get("id")
            if not runtime_id:
                continue
            found = discover_runtime_inbound_auth_ids(self.cloud, runtime_id)
            if found is None:
                self.resources.setdefault(address, {})[
                    "inbound_auth_capture_failed"
                ] = "true"
                self._save()
            elif found:
                self.record_inbound_auth_config(address, found)

    def seed_outputs(self, outputs, allowed):
        """Terraform output is a delivery reference; it does not establish deletion."""
        reference = outputs.get("consumer_reference") or {}
        for address in allowed:
            data = self.resources.setdefault(address, {})
            if address == "volcenginecc_agentkit_gateway.runtime[0]" and isinstance(
                outputs.get("runtime_gateway_id"), str
            ):
                data.setdefault("gateway_id", outputs["runtime_gateway_id"])
            for kind, key in (("runtime", "runtime_id"), ("tool", "tool_id")):
                if address.startswith(
                    "volcenginecc_agentkit_" + kind + "."
                ) and isinstance(outputs.get(key), str):
                    data.setdefault(key, outputs[key])
            for kind, key in (
                ("gateway_consumer", "consumer_id"),
                ("gateway_consumer_api_key", "api_key_id"),
                ("model_gateway_consumer_config", "config_id"),
            ):
                if address.startswith(
                    "volcenginecc_agentkit_" + kind + "."
                ) and isinstance(reference.get(key), str):
                    data.setdefault("id", reference[key])
        self.remember({}, allowed)

    def _agent(self, kind, data, *, address=None):
        action, key, expected = AGENT[kind]
        value = data.get(
            {"gateway": "gateway_id", "runtime": "runtime_id", "tool": "tool_id"}.get(
                kind, "id"
            )
        ) or data.get("id")
        if not value:
            return {"state": "not-readable", "reason": "原交付删除计划没有该资源的 ID"}
        deleted_at = None
        if kind == "gateway_consumer_api_key" and isinstance(
            data.get("deleted_at"), str
        ):
            try:
                deleted_at = float(data["deleted_at"])
            except ValueError:
                deleted_at = None
        if (
            kind == "gateway_consumer_api_key"
            and deleted_at is not None
            and self.wait_key_cache_ttl
        ):
            wait_for_key_cache_window(
                deleted_at, clock=self._clock, sleep=self._sleep, wait=True
            )
        now_f = self._clock()
        observed_at = int(now_f)
        try:
            obj, status, headers = self.cloud.api.call_api(
                f"/{action}/2025-10-30/agentkit/post/application_json/",
                "POST",
                {},
                [],
                {"Accept": "application/json", "Content-Type": "application/json"},
                body={key: value},
                response_type="object",
                auth_settings=["volcengineSign"],
                _return_http_data_only=False,
                _request_timeout=(5, 20),
            )
        except Exception as exc:
            try:
                metadata = json.loads(exc.body)["ResponseMetadata"]
                code = metadata["Error"]["Code"]
                rid = metadata.get("RequestId")
            except (ValueError, KeyError, TypeError, AttributeError):
                return {
                    "state": "not-readable",
                    "reason": "独立查询未返回可核对的错误码",
                }
            http = getattr(exc, "status", None)
            if http == 404 and code == expected:
                is_keyauth_runtime = kind == "runtime" and (
                    data.get("auth_type") == "ApiKey"
                    or data.get("inbound_auth_config_id")
                    or data.get("inbound_auth_config_ids")
                    or data.get("inbound_auth_capture_failed") == "true"
                )
                if is_keyauth_runtime:
                    config_ids = self._stored_inbound_auth_ids(data)
                    if config_ids is None:
                        return {
                            "state": "not-readable",
                            "reason": "已保存的 Identity InboundAuthConfigId 清单损坏，无法完成精确核对",
                        }
                    inbound_state, inbound_detail = verify_runtime_inbound_auth_absent(
                        self.cloud, value, config_ids or None, return_detail=True
                    )
                    if (
                        data.get("inbound_auth_capture_failed") == "true"
                        and not config_ids
                        and inbound_state != "present"
                    ):
                        inbound_state = {
                            "state": "not-readable",
                            "reason": "删前 Identity ListInboundAuthConfigs 捕获 InboundAuthConfigId 失败，删后无法完成精确 GetInboundAuthConfig 404 核对",
                        }
                        inbound_detail["state"] = "not-readable"
                        inbound_detail["reclaimed"] = False
                        inbound_detail["inbound_auth_capture_failed"] = True
                    if address:
                        detail = {
                            "resource_id": value,
                            "operation": action,
                            "http": 404,
                            "code": expected,
                            "observed_at": observed_at,
                            **inbound_detail,
                        }
                        if isinstance(rid, str) and rid:
                            detail["runtime_request_id"] = rid
                        self.details[address] = detail
                    return inbound_state
                if address:
                    detail = {
                        "resource_id": value,
                        "operation": action,
                        "http": 404,
                        "code": expected,
                        "observed_at": observed_at,
                        "state": "absent",
                    }
                    if isinstance(rid, str) and rid:
                        detail["request_id"] = rid
                    if kind == "gateway_consumer_api_key":
                        elapsed = (
                            round(max(0.0, now_f - deleted_at), 3)
                            if deleted_at is not None
                            else None
                        )
                        window_ok = (
                            elapsed is not None
                            and elapsed >= MODEL_GATEWAY_KEY_CACHE_TTL_SECONDS
                        )
                        detail.update(
                            consumer_api_key_id=value,
                            revoked=window_ok,
                            data_plane_cache_ttl_seconds=MODEL_GATEWAY_KEY_CACHE_TTL_SECONDS,
                        )
                        if elapsed is not None:
                            detail["elapsed_seconds"] = elapsed
                            detail["cache_window_elapsed"] = window_ok
                    self.details[address] = detail
                return "absent"
            if address:
                detail = {
                    "resource_id": value,
                    "operation": action,
                    "http": http,
                    "code": code,
                    "observed_at": observed_at,
                    "state": "not-readable",
                }
                if isinstance(rid, str) and rid:
                    detail["request_id"] = rid
                self.details[address] = detail
            return {"state": "not-readable", "reason": "独立查询未证明该资源查无"}
        wrapper = {
            "gateway": "Gateway",
            "runtime": "Runtime",
            "tool": "Tool",
            "gateway_consumer_api_key": "ConsumerApiKey",
        }.get(kind, "Consumer")
        model = obj.get(wrapper) if isinstance(obj, dict) else None
        if status != 200 or not isinstance(model, dict) or model.get(key) != value:
            return {"state": "not-readable", "reason": "独立查询未返回匹配该资源的 ID"}
        if address:
            rid = None
            if isinstance(obj, dict) and isinstance(obj.get("ResponseMetadata"), dict):
                rid = obj["ResponseMetadata"].get("RequestId")
            if not rid and isinstance(headers, dict):
                rid = (
                    headers.get("X-Top-Request-Id")
                    or headers.get("x-top-request-id")
                    or headers.get("RequestId")
                )
            detail = {
                "resource_id": value,
                "operation": action,
                "http": 200,
                "observed_at": observed_at,
                "state": "present",
            }
            if isinstance(rid, str) and rid:
                detail["request_id"] = rid
            if kind == "gateway_consumer_api_key":
                detail.update(
                    consumer_api_key_id=value,
                    revoked=False,
                    data_plane_cache_ttl_seconds=MODEL_GATEWAY_KEY_CACHE_TTL_SECONDS,
                )
            self.details[address] = detail
        return "present"  # discard all returned values, including Key material

    def _cr(self, kind, data):
        import volcenginesdkcr as cr

        image = self.config.get("runtime_image_build") or self.config.get("image") or {}
        if kind != "registry" and image.get("existing_registry") is False:
            registry = data.get("registry") or image.get("registry")
            if (
                registry == image.get("registry")
                and registry
                and self._cr("registry", {"name": registry}) == "absent"
            ):
                return "absent"
        if kind == "repository":
            name = data.get("name")
            if not name:
                return {
                    "state": "not-readable",
                    "reason": "原交付删除计划没有 CR 仓库名称",
                }
            out = self.cloud.cr.list_repositories(
                cr.ListRepositoriesRequest(
                    registry=data.get("registry") or image["registry"],
                    page_number=1,
                    page_size=100,
                    filter=cr.FilterForListRepositoriesInput(
                        names=[name],
                        namespaces=[data.get("namespace") or image["namespace"]],
                    ),
                ),
                _request_timeout=(5, 20),
            )
        elif kind == "registry":
            out = self.cloud.cr.list_registries(
                cr.ListRegistriesRequest(
                    page_number=1,
                    page_size=100,
                    filter=cr.FilterForListRegistriesInput(names=[data["name"]]),
                ),
                _request_timeout=(5, 20),
            )
        else:
            out = self.cloud.cr.list_namespaces(
                cr.ListNamespacesRequest(
                    registry=data.get("registry") or image["registry"],
                    page_number=1,
                    page_size=100,
                    filter=cr.FilterForListNamespacesInput(names=[data["name"]]),
                ),
                _request_timeout=(5, 20),
            )
        count, rows = out.total_count, out.items
        if (
            type(count) is not int
            or count < 0
            or not isinstance(rows, list)
            or count != len(rows)
        ):
            return {
                "state": "not-readable",
                "reason": "CR 名称清单返回字段或分页不完整",
            }
        if not rows:
            return "absent"
        if any(getattr(row, "name", None) != data.get("name") for row in rows):
            return {"state": "not-readable", "reason": "CR 查询没有返回匹配资源名称"}
        return "present"

    def _iam(self, kind, data):
        import volcenginesdkiam as iam

        name = data.get(kind + "_name") or data.get("name")
        if not name:
            return {"state": "not-readable", "reason": "原交付删除计划没有 IAM 名称"}
        api = iam.IAMApi(self.cloud.api)
        call, model, field = (
            (api.list_roles, iam.ListRolesRequest, "role_metadata")
            if kind == "role"
            else (api.list_policies, iam.ListPoliciesRequest, "policy_metadata")
        )
        names = []
        for page in range(100):
            out = call(
                model(limit=100, offset=page * 100), _request_timeout=(5, 20)
            ).to_dict()
            rows = out.get(field) or []
            if not isinstance(rows, list) or any(
                not isinstance(row, dict)
                or not isinstance(row.get(kind + "_name"), str)
                for row in rows
            ):
                return {"state": "not-readable", "reason": "IAM 名称清单字段不可核对"}
            names += [r.get(kind + "_name") for r in rows]
            if type(out.get("total")) is int and len(names) == out["total"]:
                return "present" if name in names else "absent"
            if not rows:
                break
        return {"state": "not-readable", "reason": "IAM 名称清单分页不完整"}

    def resource(self, address):
        data = self.resources.get(address) or {}
        if address in MODEL_DELETE_PROBES:
            return model_delete_observation(self.cloud, address, data.get("id"))
        if address in (
            "volcenginecc_cp_workspace.build[0]",
            "volcenginecc_cp_pipeline.build[0]",
        ):
            pipeline = address == "volcenginecc_cp_pipeline.build[0]"
            return cp_delete_observation(
                self.cloud,
                self.config["region"],
                data.get("workspace_id") if pipeline else data.get("id"),
                data.get("pipeline_id") if pipeline else None,
                expect_pipeline=pipeline,
            )
        if address == "volcenginecc_tos_bucket.build[0]":
            import tos
            from engine.build.cloud_build import tos_client

            name = data.get("name") or data.get("id")
            if not name:
                return "not-readable"
            client = tos_client(
                self.config["region"], getattr(self.cloud, "env", os.environ)
            )
            try:
                client.head_bucket(name)
                return "present"
            except tos.exceptions.TosServerError as exc:
                return (
                    "absent"
                    if exc.status_code == 404 and exc.code in ("", "NoSuchBucket")
                    else "not-readable"
                )
            finally:
                client.close()
        for kind in AGENT:
            if address.startswith("volcenginecc_agentkit_" + kind + "."):
                return self._agent(kind, data, address=address)
        for kind in ("repository", "registry", "name_space"):
            if address.startswith("volcenginecc_cr_" + kind + "."):
                return self._cr(kind, data)
        for kind in ("role", "policy"):
            if address.startswith("volcenginecc_iam_" + kind + "."):
                return self._iam(kind, data)
        return {"state": "not-readable", "reason": "该资源尚无经过验证的独立读回接口"}

    def reference(self, label):
        image = self.config.get("runtime_image_build") or self.config.get("image") or {}
        key, _, value = label.partition("=")
        if label == "reference.consumer":
            self.cloud.consumer(**self.config["consumer_reference"])
            return "present"
        if label in ("reference.cr-registry", "reference.cr-namespace") or key in (
            "cr_registry",
            "cr_namespace",
        ):
            kind = (
                "registry" if "registry" in (key if value else label) else "name_space"
            )
            state = self._cr(
                kind,
                {
                    "name": value
                    or image["registry" if kind == "registry" else "namespace"],
                    "registry": image["registry"],
                },
            )
            return state
        if label == "reference.runtime-role" or key == "runtime_role":
            role = value or self.config["runtime_deployment"]["role_name"]
            return self._iam("role", {"role_name": role})
        if label == "reference.model-route" or key == "model_gateway":
            self.cloud.model_route(
                self.config.get("model_route") or self.config["route"]
            )
            return "present"
        if key == "runtime_gateway":
            return self._agent("gateway", {"gateway_id": value})
        if key in ("vpc_id", "subnet_id", "security_group_id"):
            import volcenginesdkvpc as vpc

            api = vpc.VPCApi(self.cloud.api)
            call, request, field = {
                "vpc_id": (
                    api.describe_vpcs,
                    vpc.DescribeVpcsRequest(vpc_ids=[value]),
                    "vpcs",
                ),
                "subnet_id": (
                    api.describe_subnets,
                    vpc.DescribeSubnetsRequest(subnet_ids=[value]),
                    "subnets",
                ),
                "security_group_id": (
                    api.describe_security_groups,
                    vpc.DescribeSecurityGroupsRequest(security_group_ids=[value]),
                    "security_groups",
                ),
            }[key]
            out = call(request, _request_timeout=(5, 20))
            rows = getattr(out, field, None)
            if not isinstance(rows, list) or any(
                getattr(row, key, None) != value for row in rows
            ):
                return {
                    "state": "not-readable",
                    "reason": "网络查询未返回可核对的资源 ID 清单",
                }
            return "present" if rows else "absent"
        return {"state": "not-readable", "reason": "该引用尚无经过验证的读回接口"}

    def states(self, deleted, referenced):
        states = {}
        for label, call in [(a, lambda a=a: self.resource(a)) for a in deleted] + [
            (a, lambda a=a: self.reference(a)) for a in referenced
        ]:
            try:
                states[label] = call()
            except Exception:
                states[label] = {
                    "state": "not-readable",
                    "reason": "独立资源读回失败，不能计为已删除",
                }
        return states

    def states_with_evidence(self, deleted, referenced):
        """Same as ``states`` plus sanitized readback evidence for Consumer API Key and KeyAuth Runtime."""
        states = self.states(deleted, referenced)
        for address in deleted:
            detail = self.details.get(address)
            if not detail:
                continue
            is_consumer_key = address.startswith(
                "volcenginecc_agentkit_gateway_consumer_api_key."
            )
            is_runtime_inbound = address.startswith(
                "volcenginecc_agentkit_runtime."
            ) and any(
                k in detail
                for k in ("list_http", "reclaimed", "inbound_auth_config_id")
            )
            if not (is_consumer_key or is_runtime_inbound):
                continue
            value = states.get(address)
            if isinstance(value, str):
                states[address] = {"state": value, "evidence": dict(detail)}
            elif isinstance(value, dict):
                states[address] = {**value, "evidence": dict(detail)}
        return states

    def consumer_key_revocation_fact(
        self, address, *, delete_confirmed=True, audit_id=None, elapsed_seconds=None
    ):
        """Return a ``model-gateway-key-revoked`` fact from this reader's sanitized readback."""
        return consumer_key_revocation_fact(
            self.details.get(address),
            delete_confirmed=delete_confirmed,
            audit_id=audit_id,
            elapsed_seconds=elapsed_seconds,
        )

    def runtime_inbound_key_reclaimed_fact(
        self,
        address,
        *,
        delete_confirmed=True,
        cloudtrail_create_event_id=None,
        cloudtrail_delete_event_id=None,
    ):
        """Return an ``identity-inbound-key-reclaimed`` fact from this reader's sanitized readback."""
        return runtime_inbound_key_reclaimed_fact(
            self.details.get(address),
            delete_confirmed=delete_confirmed,
            cloudtrail_create_event_id=cloudtrail_create_event_id,
            cloudtrail_delete_event_id=cloudtrail_delete_event_id,
        )


def runtime_inbound_key_reclaimed_fact(
    detail,
    *,
    delete_confirmed=True,
    cloudtrail_create_event_id=None,
    cloudtrail_delete_event_id=None,
):
    """Build an ``identity-inbound-key-reclaimed`` fact from a sanitized Identity readback record."""
    if not isinstance(detail, dict):
        return {
            "blocked_by": "缺少 KeyAuth Runtime 入站 API Key 的 Identity 独立读回记录",
            "code": "VERIFY_EVIDENCE_MISSING",
        }
    if detail.get("inbound_auth_capture_failed") is True and not detail.get(
        "inbound_auth_config_id"
    ):
        return {
            "blocked_by": "删前 Identity ListInboundAuthConfigs 捕获 InboundAuthConfigId 失败，无法完成精确 GetInboundAuthConfig 404 核对",
            "code": "VERIFY_EVIDENCE_MISSING",
        }
    runtime_id = detail.get("runtime_id") or detail.get("resource_id")
    observation = {
        "runtime_id": runtime_id,
        "auth_type": detail.get("auth_type", "ApiKey"),
        "delete_confirmed": delete_confirmed,
    }
    for key in (
        "list_http",
        "list_total_count",
        "list_items_empty",
        "list_items_count",
        "inbound_auth_config_id",
        "get_http",
        "get_code",
        "cloudtrail_create_config_id",
        "cloudtrail_delete_config_id",
        "cloudtrail_same_account",
        "cloudtrail_create_account_id",
        "cloudtrail_delete_account_id",
        "cloudtrail_delete_error_code",
    ):
        if key in detail and detail[key] is not None:
            observation[key] = detail[key]
    ct_create = cloudtrail_create_event_id or detail.get("cloudtrail_create_event_id")
    ct_delete = cloudtrail_delete_event_id or detail.get("cloudtrail_delete_event_id")
    if isinstance(ct_create, str) and ct_create:
        observation["cloudtrail_create_event_id"] = ct_create
    if isinstance(ct_delete, str) and ct_delete:
        observation["cloudtrail_delete_event_id"] = ct_delete
    resource_ids = [
        item
        for item in (runtime_id, detail.get("inbound_auth_config_id"))
        if isinstance(item, str) and item
    ]
    has_exact = isinstance(detail.get("inbound_auth_config_id"), str) and bool(
        detail["inbound_auth_config_id"]
    )
    request_id = (
        detail.get("get_request_id")
        if has_exact
        else (detail.get("list_request_id") or detail.get("request_id"))
    )
    evidence = {
        "resource_ids": resource_ids or None,
        "request_id": request_id,
        "observed_at": detail.get("observed_at"),
        **({"audit_id": ct_delete} if isinstance(ct_delete, str) and ct_delete else {}),
    }
    return {
        "observation": observation,
        "evidence": {k: v for k, v in evidence.items() if v is not None},
    }


def consumer_key_revocation_fact(
    detail, *, delete_confirmed=True, audit_id=None, elapsed_seconds=None
):
    """Build a ``model-gateway-key-revoked`` fact from a sanitized control-plane readback record."""
    if not isinstance(detail, dict):
        return {
            "blocked_by": "缺少模型网关 Consumer API Key 的独立读回记录",
            "code": "VERIFY_EVIDENCE_MISSING",
        }
    key_id = detail.get("consumer_api_key_id") or detail.get("resource_id")
    observation = {
        "consumer_api_key_id": key_id,
        "delete_confirmed": delete_confirmed,
        "readback_operation": detail.get("readback_operation")
        or detail.get("operation"),
        "readback_http": detail.get("readback_http")
        if "readback_http" in detail
        else detail.get("http"),
        "readback_code": detail.get("readback_code")
        or detail.get("code")
        or detail.get("api_code"),
    }
    effective_elapsed = (
        elapsed_seconds
        if elapsed_seconds is not None
        else detail.get("elapsed_seconds")
    )
    if effective_elapsed is not None:
        observation["elapsed_seconds"] = effective_elapsed
    evidence = {
        "resource_ids": [key_id] if isinstance(key_id, str) and key_id else None,
        "request_id": detail.get("request_id"),
        "observed_at": detail.get("observed_at"),
        **({"audit_id": audit_id} if audit_id else {}),
    }
    return {
        "observation": observation,
        "evidence": {k: v for k, v in evidence.items() if v is not None},
    }
