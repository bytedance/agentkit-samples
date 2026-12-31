"""Shared Terraform image provisioner: AgentKit CLI cloud build and CR read-only resolution."""

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from engine.build.cloud_build import (
    BuildBlocked,
    VERSION,
    check_dependencies,
    install,
    require,
    tos_client,
)

# Defaults first verified with the S01 Runtime image; other scenarios pass their own.
FILES = ("Dockerfile", "model_key_bootstrap.py", ".dockerignore")
PIPELINE = Path(__file__).resolve().parents[2] / "modules/cloud-pipeline.yaml"


def private_build_log(raw):
    for key in (
        "VOLCENGINE_ACCESS_KEY",
        "VOLCENGINE_SECRET_KEY",
        "VOLCENGINE_SESSION_TOKEN",
    ):
        if os.environ.get(key):
            raw = raw.replace(os.environ[key].encode(), b"<redacted>")
    raw = re.sub(
        rb"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", b"<redacted-jwt>", raw
    )
    return re.sub(rb"(https?://[^\s?]+)\?[^\s]+", rb"\1?<redacted>", raw)


def check_build_result(result, artifacts, raw, receipt):
    """A failed status query does not establish the cloud worker's outcome."""
    if result.returncode == 0 and len(artifacts) == 1:
        return
    text = re.sub(rb"\x1b\[[0-?]*[ -/]*[@-~]", b"", raw)
    expired_query = all(
        marker in text
        for marker in (b"ListPipelineRuns", b"InvalidSecretToken", b"token expired")
    )
    code = (
        "AGENTKIT_CLOUD_BUILD_STATUS_CREDENTIALS_EXPIRED"
        if expired_query
        else "AGENTKIT_CLOUD_BUILD_FAILED"
    )
    previous = json.loads(receipt.read_text()) if receipt.exists() else {}
    receipt.write_text(
        json.dumps(
            dict(
                previous,
                schema_version=1,
                status="blocked",
                error_code=code,
                cloud_task_status="UNKNOWN",
                recovery="refresh_same_credential_source_read_original_task_then_save_new_plan"
                if expired_query
                else "read_original_task_then_save_new_plan",
            )
        )
    )
    raise BuildBlocked(code)


def checked_tag(tag):
    match = re.fullmatch(
        r"([a-z0-9-]+)-([a-z]{2}-[a-z0-9]+(?:-[a-z0-9]+)*)"
        r"\.cr\.volces\.com/([a-z0-9._-]+)/([a-z0-9._/-]+):"
        r"([A-Za-z0-9_][A-Za-z0-9_.-]{0,127})",
        tag,
    )
    require(match, "S01_IMAGE_TAG_INVALID")
    return match.groups()


def image_read(tag):
    import volcenginesdkcore as core
    import volcenginesdkcr as cr

    registry, region, namespace, repository, name = checked_tag(tag)
    cfg = core.Configuration()
    cfg.region = region
    cfg.ak, cfg.sk = (
        os.environ["VOLCENGINE_ACCESS_KEY"],
        os.environ["VOLCENGINE_SECRET_KEY"],
    )
    cfg.session_token = os.environ.get("VOLCENGINE_SESSION_TOKEN")
    cfg.debug, cfg.auto_retry = False, False
    api = core.ApiClient(cfg)
    result = cr.CRApi(api).list_tags(
        cr.ListTagsRequest(
            registry=registry,
            namespace=namespace,
            repository=repository,
            page_number=1,
            page_size=10,
            filter=cr.FilterForListTagsInput(names=[name]),
        ),
        _request_timeout=(5, 20),
    )
    matches = [row for row in result.items or [] if row.name == name]
    require(
        len(matches) == 1
        and re.fullmatch(r"sha256:[a-f0-9]{64}", matches[0].digest or "")
        and [(i.os, i.architecture) for i in matches[0].image_attributes or []]
        == [("linux", "amd64")],
        "S01_IMAGE_DIGEST_OR_PLATFORM_INVALID",
    )
    return {"tag": tag, "image": tag.rsplit(":", 1)[0] + "@" + matches[0].digest}


def cr_reference_check(cloud, cfg, *, require_namespace=True, require_repository=True):
    """Confirm all CR parents exist so CLI ensure calls have no create fallback."""
    import volcenginesdkcr as cr
    from engine.provision.cloud import TIMEOUT, cloud_call
    from engine.provision.discovery import page_items

    def listed(action, request):
        return lambda page, size: cloud_call(
            "CR_BUILD_REFERENCE", action, request(page, size), **TIMEOUT
        ).to_dict()

    registries = page_items(
        listed(
            cloud.cr.list_registries,
            lambda p, s: cr.ListRegistriesRequest(page_number=p, page_size=s),
        ),
        "items",
        "total_count",
    )
    require(
        any(
            r.get("name") == cfg["registry"]
            and isinstance(r.get("status"), dict)
            and r["status"].get("phase") == "Running"
            for r in registries
        ),
        "CR_BUILD_REGISTRY_NOT_READY",
    )
    if not require_namespace:
        return
    namespaces = page_items(
        listed(
            cloud.cr.list_namespaces,
            lambda p, s: cr.ListNamespacesRequest(
                registry=cfg["registry"], page_number=p, page_size=s
            ),
        ),
        "items",
        "total_count",
    )
    require(
        any(r.get("name") == cfg["namespace"] for r in namespaces),
        "CR_BUILD_NAMESPACE_MISSING",
    )
    if not require_repository:
        return
    repositories = page_items(
        listed(
            cloud.cr.list_repositories,
            lambda p, s: cr.ListRepositoriesRequest(
                registry=cfg["registry"],
                page_number=p,
                page_size=s,
                filter=cr.FilterForListRepositoriesInput(
                    names=[cfg["repository"]], namespaces=[cfg["namespace"]]
                ),
            ),
        ),
        "items",
        "total_count",
    )
    require(
        any(
            r.get("name") == cfg["repository"]
            and r.get("namespace") == cfg["namespace"]
            for r in repositories
        ),
        "CR_BUILD_REPOSITORY_MISSING",
    )


def cleanup_reconciled_source(previous, cfg, scenario, delivery_run, region, receipt):
    """Delete only the exact owned source object recorded by independent reconciliation."""
    references = {
        name: cfg[name] for name in ("tos_bucket", "cp_workspace_id", "cp_pipeline_id")
    }
    require(
        previous.get("cloud_build") == references
        and previous.get("delivery_run") == delivery_run
        and previous.get("expected_account_id")
        == os.environ[scenario.upper() + "_EXPECTED_ACCOUNT_ID"]
        and checked_tag(previous["tag"])[1] == region,
        "CLOUD_BUILD_SOURCE_CLEANUP_SCOPE_INVALID",
    )
    keys = previous.get("source_object_keys", [])
    if not keys:
        return
    expected = (
        re.escape(f"{scenario}-builds/{delivery_run}/{scenario}-{delivery_run}-")
        + r"\d{8}-\d{6}\.tar\.gz"
    )
    require(
        isinstance(keys, list)
        and len(keys) == 1
        and isinstance(keys[0], str)
        and re.fullmatch(expected, keys[0]),
        "CLOUD_BUILD_SOURCE_CLEANUP_SCOPE_INVALID",
    )
    client = None
    try:
        client = tos_client(region, os.environ)
        result = client.delete_object(previous["cloud_build"]["tos_bucket"], keys[0])
        previous["source_cleanup"] = {
            "status": "deleted",
            "request_id": getattr(result, "request_id", None) or "UNKNOWN",
        }
        receipt.write_text(json.dumps(previous))
    except Exception:
        raise BuildBlocked("CLOUD_BUILD_SOURCE_CLEANUP_FAILED") from None
    finally:
        if client is not None:
            client.close()


def build(
    *, prefix="S01", files=FILES, pipeline=None, timeout_seconds=1200, extra_files=None
):
    """Use the same verified cloud build protocol for both real scenario sources."""
    import yaml
    from engine.provision.cloud import Cloud

    maximum_timeout = 3600 if prefix in {"S03", "S06"} else 1800
    require(
        type(timeout_seconds) is int and 60 <= timeout_seconds <= maximum_timeout,
        "CLOUD_BUILD_TIMEOUT_INVALID",
    )

    def setting(name):
        return os.environ[prefix + "_" + name]

    scenario = prefix.lower()
    tag = setting("IMAGE_TAG")
    registry, region, namespace, repository, _ = checked_tag(tag)
    context = Path(setting("BUILD_CONTEXT"))
    sources = {name: context / name for name in files}
    sources.update(extra_files or {})
    parts = [sha256(source.read_bytes()).hexdigest() for source in sources.values()]
    parts += [
        setting("IMAGE_PLATFORM"),
        VERSION,
        sha256((pipeline or PIPELINE).read_bytes()).hexdigest(),
    ]
    fingerprint = sha256(":".join(parts).encode()).hexdigest()
    require(
        fingerprint == setting("BUILD_FINGERPRINT"), prefix + "_BUILD_INPUT_CHANGED"
    )
    cfg = dict(
        json.loads(setting("CLOUD_BUILD")),
        registry=registry,
        namespace=namespace,
        repository=repository,
    )
    cloud = Cloud({"region": region}, setting("EXPECTED_ACCOUNT_ID"), os.environ)
    cloud.account()
    check_dependencies(cloud.api, region, os.environ, cfg)
    cr_reference_check(cloud, cfg)
    binary = install(Path(setting("AGENTKIT_TOOLS")))
    receipt = Path(setting("IMAGE_RECEIPT"))
    require(
        receipt.is_absolute()
        and receipt.parent.is_dir()
        and not receipt.parent.is_symlink()
        and receipt.parent.stat().st_uid == os.getuid()
        and receipt.parent.stat().st_mode & 0o077 == 0,
        "S01_IMAGE_RECEIPT_PRIVATE_REQUIRED",
    )
    require(not receipt.is_symlink(), "S01_BUILD_RECEIPT_ALREADY_EXISTS")
    if receipt.exists():
        previous = json.loads(receipt.read_text())
        allowed_sources = ("agentkit-cloud-build-independent-readback",)
        if prefix == "S06":
            # S06 的镜像阶段可重放同一指纹回执（失败替换后重建本地 marker）；
            # 其他场景仍要求二次构建必须显式阻断。
            allowed_sources += ("agentkit-release-build",)
        require(
            previous.get("source") in allowed_sources,
            "S01_BUILD_RECEIPT_ALREADY_EXISTS",
        )
        require(
            previous.get("status") == "passed"
            and previous.get("build_fingerprint") == fingerprint
            and previous.get("tag", "").rsplit(":", 1)[0] == tag.rsplit(":", 1)[0],
            "S01_BUILD_REQUIRES_RECONCILIATION",
        )
        require(
            image_read(previous["tag"])["image"] == previous.get("image"),
            "S01_BUILD_TAG_CHANGED",
        )
        cleanup_reconciled_source(
            previous, cfg, scenario, setting("DELIVERY_RUN"), region, receipt
        )
        return
    metadata = {
        "schema_version": 1,
        "status": "executing",
        "build_fingerprint": fingerprint,
        "repository": tag.rsplit(":", 1)[0],
        "expected_account_id": setting("EXPECTED_ACCOUNT_ID"),
        "delivery_run": setting("DELIVERY_RUN"),
        "cloud_build": json.loads(setting("CLOUD_BUILD")),
        "cli_version": VERSION,
    }
    # Copy an explicit file allowlist. No .env, runtime model key, or client config is archived.
    with tempfile.TemporaryDirectory(
        prefix=scenario + "-cloud-build-", dir=receipt.parent
    ) as tmp:
        work = Path(tmp)
        for filename, source in sources.items():
            target = work / filename
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            # Docker's non-root base user must be able to read COPY sources.
            target.chmod(0o644)
        snapshot_parts = [
            sha256((work / name).read_bytes()).hexdigest() for name in sources
        ]
        snapshot_parts += parts[-3:]
        require(
            sha256(":".join(snapshot_parts).encode()).hexdigest() == fingerprint,
            prefix + "_BUILD_INPUT_CHANGED",
        )
        receipt.write_text(json.dumps(metadata))
        (work / ".agentkit").mkdir()
        (work / ".agentkit/agentkit.yaml").write_text(
            json.dumps(
                {
                    "name": scenario + "-" + setting("DELIVERY_RUN"),
                    "region": region,
                    "cloud_provider": "volcengine",
                    "dockerfile": "Dockerfile",
                    "infrastructure": {
                        "tos": {
                            "bucket_name": cfg["tos_bucket"],
                            "object_prefix": scenario
                            + "-builds/"
                            + setting("DELIVERY_RUN"),
                        },
                        "container_registry": {
                            "instance_name": registry,
                            "namespace_name": namespace,
                            "repo_name": repository,
                        },
                        "code_pipeline": {
                            "workspace_id": cfg["cp_workspace_id"],
                            "pipeline_id": cfg["cp_pipeline_id"],
                        },
                    },
                }
            )
        )
        home = work / "home"
        home.mkdir()
        # Override service-specific credentials and global CLI settings with one verified source.
        env = {
            k: os.environ[k]
            for k in ("PATH", "TMPDIR", "SYSTEMROOT", "SSL_CERT_FILE")
            if k in os.environ
        }
        env.update(
            {
                k: os.environ[k]
                for k in (
                    "VOLCENGINE_ACCESS_KEY",
                    "VOLCENGINE_SECRET_KEY",
                    "VOLCENGINE_SESSION_TOKEN",
                )
                if k in os.environ
            }
        )
        env.update(
            HOME=str(home), AGENTKIT_BUILD_TIMEOUT_MS=str(timeout_seconds * 1000)
        )
        result = subprocess.run(
            [str(binary), "release", "build"],
            cwd=work,
            env=env,
            capture_output=True,
            timeout=timeout_seconds + 300,
        )
        raw = result.stdout + result.stderr
        artifacts = list((work / ".agentkit/artifacts").glob("*/artifact.yaml"))
        for log in (work / ".agentkit/artifacts").glob("*/build.log"):
            raw += b"\n" + log.read_bytes()
        raw = private_build_log(raw)
        receipt.with_suffix(".private.log").write_bytes(raw)
        check_build_result(result, artifacts, raw, receipt)
        artifact = yaml.safe_load(artifacts[0].read_text())
        require(
            isinstance(artifact, dict) and isinstance(artifact.get("image"), dict),
            "AGENTKIT_ARTIFACT_INVALID",
        )
        image = artifact["image"]
        require(
            image.get("type") == "image"
            and image.get("region") == region
            and image.get("url", "").startswith(tag.rsplit(":", 1)[0] + ":"),
            "AGENTKIT_ARTIFACT_TARGET_CHANGED",
        )
        resolved = image_read(image["url"])
        require(
            resolved["image"].endswith("@" + str(image.get("digest"))),
            "AGENTKIT_ARTIFACT_DIGEST_MISMATCH",
        )
        receipt.write_text(
            json.dumps(
                dict(
                    metadata,
                    status="passed",
                    source="agentkit-release-build",
                    **resolved,
                )
            )
        )


def verify_runtime_image(cloud, plan, address, region):
    """Check that veFaaS can pull the exact tag sealed in a Runtime creation plan."""
    from engine.errors import Blocked, emit
    from engine.provision.cloud import TIMEOUT, request_id

    changes = [
        row for row in plan.get("resource_changes", []) if row.get("address") == address
    ]
    if len(changes) != 1:
        raise Blocked("RUNTIME_IMAGE_PLAN_MISMATCH")
    change = changes[0]["change"]
    values = change.get("after") or {}
    tag = values.get("artifact_url")
    try:
        correct_region = isinstance(tag, str) and checked_tag(tag)[1] == region
    except BuildBlocked:
        correct_region = False
    if not (
        change.get("actions") == ["create"]
        and values.get("artifact_type") == "image"
        and correct_region
    ):
        raise Blocked("RUNTIME_IMAGE_PLAN_MISMATCH")
    response, http, req, code = None, None, None, None
    try:
        response, http, headers = cloud.api.call_api(
            "/GetImageConfig/2021-03-03/vefaas/post/application_json/",
            "POST",
            {},
            [],
            {"Accept": "application/json", "Content-Type": "application/json"},
            body={"Source": tag},
            response_type="object",
            auth_settings=["volcengineSign"],
            _return_http_data_only=False,
            **TIMEOUT,
        )
        req = request_id(headers)
        meta = (
            response.get("ResponseMetadata") or {} if isinstance(response, dict) else {}
        )
    except Exception as exc:
        http = getattr(exc, "status", None)
        try:
            meta = json.loads(exc.body).get("ResponseMetadata") or {}
        except (AttributeError, TypeError, ValueError):
            meta = {}

    def safe(text):
        return (
            text
            if isinstance(text, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", text)
            else None
        )

    code = safe((meta.get("Error") or {}).get("Code"))
    req = safe(req or meta.get("RequestId"))
    config = response.get("Result", response) if isinstance(response, dict) else None
    passed = (
        http == 200
        and not meta.get("Error")
        and isinstance(config, dict)
        and config.get("Os") == "linux"
        and config.get("Architecture") == "amd64"
        and config.get("Cmd") == ["python", "/app/model_key_bootstrap.py"]
    )
    emit(
        "runtime_image_readback",
        status="passed" if passed else "blocked",
        http=http,
        request_id=req,
        api_code=code,
        address=address,
    )
    if not passed:
        raise Blocked(
            "VEFAAS_IMAGE_READ_FAILED"
            if http != 200 or code
            else "VEFAAS_IMAGE_CONFIG_MISMATCH"
        )


def resolve(query=None):
    query = json.load(sys.stdin) if query is None else query
    tag = query["tag"]
    path = query.get("receipt")
    if path and Path(path).exists():
        require(not Path(path).is_symlink(), "S01_BUILD_RECEIPT_SYMLINK")
        receipt = json.loads(Path(path).read_text())
        require(
            receipt.get("status") == "passed"
            and receipt.get("build_fingerprint") == query.get("fingerprint"),
            "S01_BUILD_REQUIRES_RECONCILIATION",
        )
        require(
            receipt["tag"].rsplit(":", 1)[0] == tag.rsplit(":", 1)[0],
            "S01_BUILD_RECEIPT_TARGET_CHANGED",
        )
        tag = receipt["tag"]
        result = image_read(tag)
        require(result["image"] == receipt["image"], "S01_BUILD_TAG_CHANGED")
    else:
        result = image_read(tag)
    print(json.dumps(result))
