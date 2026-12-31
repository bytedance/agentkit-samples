"""Pinned AgentKit CLI cloud build support; dependency discovery is read-only."""

from hashlib import sha256
import io
import json
import os
from pathlib import Path
import platform
import re
import tarfile
from urllib.request import urlopen

VERSION = "0.57.4"
# https://agentkit-cli.tos-cn-beijing.volces.com/0.57.4/SHA256SUMS
ARCHIVES = {
    "darwin-arm64": "e5b96b80a4d97fb5cbf8525de860d7e12dff008e354abd94fe2ba79eff38d760",
    "darwin-x64": "3a701132c260784a1aa128904c0e6acf73a7039dc051e61ff30c5961effdec7c",
    "linux-x64": "8ea6931e71ccc739fb7bfcee65928c430498dddfd4152014c91a09d535ef0c98",
}


class BuildBlocked(Exception):
    pass


def require(condition, code):
    if not condition:
        raise BuildBlocked(code)


def install(directory):
    """Install privately and compare cached files with the checksum-verified archive."""
    target = (
        platform.system().lower()
        + "-"
        + {
            "arm64": "arm64",
            "aarch64": "arm64",
            "x86_64": "x64",
            "AMD64": "x64",
        }.get(platform.machine(), "unsupported")
    )
    require(target in ARCHIVES, "AGENTKIT_HOST_UNSUPPORTED")
    directory = Path(directory)
    require(not directory.is_symlink(), "AGENTKIT_TOOLS_SYMLINK")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    archive = directory / f"agentkit-{VERSION}-{target}.tar.gz"
    require(not archive.is_symlink(), "AGENTKIT_ARCHIVE_SYMLINK")
    if archive.exists():
        raw = archive.read_bytes()
    else:
        with urlopen(
            f"https://agentkit-cli.tos-cn-beijing.volces.com/{VERSION}/"
            f"agentkit-{target}.tar.gz",
            timeout=60,
        ) as response:
            raw = response.read(64 * 1024 * 1024 + 1)
    require(
        len(raw) <= 64 * 1024 * 1024 and sha256(raw).hexdigest() == ARCHIVES[target],
        "AGENTKIT_ARCHIVE_CHECKSUM",
    )
    root = directory / f"agentkit-{VERSION}-{target}"
    require(not root.is_symlink(), "AGENTKIT_CACHE_SYMLINK")
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as bundle:
        members = bundle.getmembers()
        require(
            sum(m.size for m in members) <= 256 * 1024 * 1024,
            "AGENTKIT_ARCHIVE_TOO_LARGE",
        )
        for member in members:
            parts = Path(member.name).parts
            require(
                parts
                and parts[0] == root.name
                and not Path(member.name).is_absolute()
                and ".." not in parts
                and (member.isfile() or member.isdir()),
                "AGENTKIT_ARCHIVE_PATH",
            )
            path = directory / member.name
            require(
                not any(
                    p.is_symlink()
                    for p in [path, *path.parents]
                    if p == directory or directory in p.parents
                ),
                "AGENTKIT_CACHE_SYMLINK",
            )
            if member.isdir():
                path.mkdir(parents=True, exist_ok=True, mode=0o700)
            else:
                content = bundle.extractfile(member).read()
                if path.exists():
                    require(
                        path.is_file() and path.read_bytes() == content,
                        "AGENTKIT_CACHE_CHANGED",
                    )
                else:
                    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    path.write_bytes(content)
                    path.chmod(0o700 if member.mode & 0o111 else 0o600)
    if not archive.exists():
        archive.write_bytes(raw)
        archive.chmod(0o600)
    binary = root / "ak"
    require(binary.is_file() and os.access(binary, os.X_OK), "AGENTKIT_BINARY_MISSING")
    return binary


def compatible_pipeline(row):
    """Only reuse the reviewed CLI pipeline, including its complete steps and inputs."""
    import yaml

    if not isinstance(row.get("Spec"), str):
        return False
    try:
        directory = Path(__file__).resolve().parents[2] / "modules"
        declared = row.get("Parameters")
        expected_parameters = json.loads(
            (directory / "cloud-pipeline-parameters.json").read_text()
        )
        if not isinstance(declared, list) or not all(
            isinstance(p, dict) for p in declared
        ):
            return False
        keys = [p.get("Key") for p in declared]
        if (
            len(keys) != len(expected_parameters)
            or not all(isinstance(k, str) for k in keys)
            or set(keys) != {p["Key"] for p in expected_parameters}
        ):
            return False
        actual_parameters = {p["Key"]: p for p in declared}
        for parameter in expected_parameters:
            actual_parameter = actual_parameters[parameter["Key"]]
            # The pipeline uses $(parameters.KEY) static substitution, so the
            # fresh Provider's readback Env=None is expected and not a mismatch.
            if actual_parameter.get("Dynamic") is not True or actual_parameter.get(
                "Secret"
            ) not in (None, False):
                return False
        actual = yaml.safe_load(row.get("Spec", ""))
        expected = yaml.safe_load((directory / "cloud-pipeline.yaml").read_text())
        return actual == expected
    except (ValueError, TypeError, yaml.YAMLError):
        return False


def cp_read(api, action, body):
    require(action in ("ListWorkspaces", "ListPipelines"), "CP_READ_ONLY_ACTION")
    from copy import copy
    import volcenginesdkcore as core

    cfg = copy(api.configuration)
    cfg.host = "open.volcengineapi.com"
    result, _, _ = core.ApiClient(cfg).call_api(
        f"/{action}/2023-05-01/CP/post/application_json/",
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
    require(isinstance(result, dict), "CP_READ_FAILED")
    if result.get("ResponseMetadata", {}).get("Error"):
        import re

        metadata = result["ResponseMetadata"]
        code, rid = metadata["Error"].get("Code"), metadata.get("RequestId")
        print(
            json.dumps(
                {
                    "schema_version": 1,
                    "event": "cloud_error",
                    "operation": action,
                    "api_code": code
                    if isinstance(code, str) and re.fullmatch(r"[\w.-]{1,80}", code)
                    else None,
                    "request_id": rid
                    if isinstance(rid, str) and re.fullmatch(r"[\w-]{1,128}", rid)
                    else None,
                }
            ),
            file=__import__("sys").stderr,
        )
        raise BuildBlocked("CP_READ_FAILED")
    return result.get("Result", result)


def cp_rows(api, action, **body):
    seen = set()
    total = None
    for page in range(1, 101):
        result = cp_read(api, action, dict(body, PageNumber=page, PageSize=100))
        rows = result.get("Items")
        count = result.get("TotalCount")
        require(
            isinstance(rows, list)
            and len(rows) <= 100
            and all(isinstance(r, dict) for r in rows)
            and type(count) is int
            and count >= 0,
            "CP_LIST_INVALID",
        )
        total = count if total is None else total
        require(total == count, "CP_INVENTORY_CHANGED")
        ids = [r.get("Id") for r in rows]
        require(
            all(isinstance(i, str) and i and i not in seen for i in ids)
            and len(set(ids)) == len(ids),
            "CP_PAGINATION_LOOP",
        )
        seen.update(ids)
        require(len(seen) <= total, "CP_INVENTORY_CHANGED")
        # A validated positive match can be reused immediately. Only exhausting
        # this generator proves absence; incomplete pagination raises instead.
        yield from rows
        if len(seen) == total:
            return
        require(bool(rows), "CP_INVENTORY_INCOMPLETE")
    raise BuildBlocked("CP_PAGINATION_LIMIT")


def tos_client(region, env):
    import tos

    return tos.TosClientV2(
        env["VOLCENGINE_ACCESS_KEY"],
        env["VOLCENGINE_SECRET_KEY"],
        endpoint=f"https://tos-{region}.volces.com",
        region=region,
        security_token=env.get("VOLCENGINE_SESSION_TOKEN"),
        max_retry_count=0,
        connection_time=5,
        socket_timeout=20,
    )


def discover_dependencies(
    api, region, env, *, bucket=None, workspace_id=None, pipeline_id=None
):
    """Reference a regional existing bucket and an exact reviewed build pipeline."""
    require(bool(workspace_id) == bool(pipeline_id), "CP_REFERENCE_PAIR_REQUIRED")
    client = tos_client(region, env)
    try:
        rows = client.list_buckets().buckets
        names = sorted(
            (
                row.name
                for row in rows
                if row.location == region and (not bucket or row.name == bucket)
            ),
            key=lambda name: (not name.startswith("agentkit"), name),
        )
        require(names, "S01_CLOUD_BUILD_TOS_NOT_FOUND")
        chosen = names[0]
        client.head_bucket(chosen)
    finally:
        client.close()
    workspace_filter = {"Filter": {"Ids": [workspace_id]}} if workspace_id else {}
    # Existing successful CLI workspaces may have customer-selected names.
    # Limit pipeline names to CLI candidates, not a workspace name convention.
    for workspace in cp_rows(api, "ListWorkspaces", **workspace_filter):
        if workspace_id and workspace.get("Id") != workspace_id:
            continue
        wid = workspace.get("Id")
        require(isinstance(wid, str) and wid, "CP_WORKSPACE_ID_MISSING")
        filters = {"Filter": {"Ids": [pipeline_id]}} if pipeline_id else {"Filter": {}}
        for row in cp_rows(api, "ListPipelines", WorkspaceId=wid, **filters):
            if (
                not pipeline_id or row.get("Id") == pipeline_id
            ) and compatible_pipeline(row):
                return dict(
                    tos_bucket=chosen, cp_workspace_id=wid, cp_pipeline_id=row["Id"]
                )
    raise BuildBlocked("S01_CLOUD_BUILD_PIPELINE_NOT_FOUND")


def check_private_bucket(region, env, bucket, account):
    """Independently verify the exact ACL of a bucket created for this run."""
    from tos.enum import GranteeType, PermissionType
    from tos.exceptions import TosError
    from engine.errors import emit

    client = tos_client(region, env)
    try:
        try:
            result = client.get_bucket_acl(bucket)
        except (TosError, AttributeError, KeyError, TypeError, ValueError):
            raise BuildBlocked("BUILD_TOS_ACL_READ_FAILED") from None
    finally:
        client.close()

    request_id = getattr(result, "request_id", None)
    require(
        result.status_code == 200
        and isinstance(request_id, str)
        and re.fullmatch(r"[\w-]{1,128}", request_id),
        "BUILD_TOS_ACL_READ_FAILED",
    )
    grants = result.grants
    private = (
        result.owner is not None
        and result.owner.id == account
        and isinstance(grants, list)
        and len(grants) == 1
        and grants[0].permission == PermissionType.Permission_Full_Control
        and grants[0].grantee is not None
        and grants[0].grantee.type == GranteeType.Grantee_User
        and grants[0].grantee.id == account
        and grants[0].grantee.canned is None
    )
    emit(
        "build_tos_acl_readback",
        operation="GetBucketACL",
        http=200,
        request_id=request_id,
        status="owner-only" if private else "mismatch",
    )
    require(private, "BUILD_TOS_ACL_NOT_OWNER_ONLY")


def check_dependencies(api, region, env, cfg, *, owned_bucket_account=None):
    # No create fallback; a removed or changed reference blocks before running the CLI.
    found = discover_dependencies(
        api,
        region,
        env,
        bucket=cfg["tos_bucket"],
        workspace_id=cfg["cp_workspace_id"],
        pipeline_id=cfg["cp_pipeline_id"],
    )
    require(all(found[k] == cfg[k] for k in found), "CLOUD_BUILD_REFERENCE_CHANGED")
    if owned_bucket_account is not None:
        check_private_bucket(region, env, found["tos_bucket"], owned_bucket_account)
    return found
