#!/usr/bin/env python3
"""S01 validation delivery: Terraform is the sole infrastructure writer."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

if __name__ == "__main__":
    os.environ["AGENT_INFRA_SCENARIO"] = "s01"
sys.path.insert(
    1, str(Path(__file__).resolve().parents[3])
)  # repository root: shared `engine` package
from engine.errors import Blocked, digest, emit, require
from engine.provision.profile import read_config
from engine.provision.terraform import (
    Terraform,
    check_consumer_state,
    check_identity_state,
    scan,
)

ROOT = Path(__file__).resolve().parents[1] / "terraform"
CONSUMER = {
    f"volcenginecc_agentkit_{kind}.s01[0]"
    for kind in (
        "gateway_consumer",
        "gateway_consumer_api_key",
        "model_gateway_consumer_config",
    )
}
CR = {
    f"volcenginecc_cr_{kind}.s01[0]"
    for kind in ("registry", "name_space", "repository")
}
IMAGE = "terraform_data.publish_image[0]"
RUNTIME = "volcenginecc_agentkit_runtime.s01[0]"


def published_image_reference(tf, values):
    """Read the OCI manifest even when a targeted Apply omitted the root output."""
    tag = values.get("runtime_image_tag")
    require(
        isinstance(tag, str)
        and re.fullmatch(
            r"[A-Za-z0-9.-]+(:[0-9]+)?/[A-Za-z0-9._/-]+:[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}",
            tag,
        ),
        "PUBLISHED_IMAGE_REFERENCE_INVALID",
    )
    from engine.build.cloud_build import VERSION

    parts = [
        digest((ROOT.parent / "runtime" / name).read_bytes())
        for name in ("Dockerfile", "model_key_bootstrap.py", ".dockerignore")
    ]
    parts.append(digest((ROOT.parents[2] / "engine/runtime_model_key.py").read_bytes()))
    fingerprint = digest(
        ":".join(
            parts
            + [
                "linux/amd64",
                VERSION,
                digest((ROOT.parents[2] / "modules/cloud-pipeline.yaml").read_bytes()),
            ]
        ).encode()
    )
    variables = json.loads(tf.variables.read_text())
    receipts = variables.get("image_receipt_directory")
    require(
        isinstance(receipts, str) and Path(receipts).is_absolute(),
        "IMAGE_RECEIPT_DIRECTORY_REQUIRED",
    )
    out = subprocess.run(
        [sys.executable, str(ROOT / "image_artifact.py"), "resolve"],
        input=json.dumps(
            {
                "tag": tag,
                "receipt": str(Path(receipts) / (fingerprint + ".json")),
                "fingerprint": fingerprint,
            }
        ).encode(),
        capture_output=True,
        env={
            key: value
            for key, value in tf.env.items()
            if key != "TF_VAR_runtime_model_key"
        },
    )
    require(out.returncode == 0, "PUBLISHED_IMAGE_RESOLVE_FAILED")
    try:
        result = json.loads(out.stdout)
    except (ValueError, TypeError):
        raise Blocked("PUBLISHED_IMAGE_REFERENCE_INVALID") from None
    require(
        isinstance(result, dict)
        and set(result) == {"tag", "image"}
        and isinstance(result["tag"], str)
        and re.fullmatch(
            re.escape(tag.rsplit(":", 1)[0]) + r":[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}",
            result["tag"],
        )
        and isinstance(result["image"], str)
        and re.fullmatch(
            re.escape(tag.rsplit(":", 1)[0]) + r"@sha256:[0-9a-f]{64}", result["image"]
        ),
        "PUBLISHED_IMAGE_REFERENCE_INVALID",
    )
    values["runtime_image_tag"] = result["tag"]
    return result["image"]


def run(args):
    obj = read_config(args.config)
    cfg = obj["terraform"]
    directory = args.run_dir.resolve()
    require(not directory.is_relative_to(ROOT.parent), "RUN_DIR_MUST_BE_OUTSIDE_SAMPLE")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    require(directory.stat().st_mode & 0o077 == 0, "RUN_DIRECTORY_PERMISSIONS")
    marker = directory / "input.sha256"
    fingerprint = digest(
        json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()
    )
    if not marker.exists():
        require(
            not (directory / "terraform.tfstate").exists(), "UNBOUND_EXISTING_STATE"
        )
        with marker.open("x") as record:
            record.write(fingerprint)
    require(marker.read_text() == fingerprint, "RUN_INPUT_CHANGED_USE_NEW_DIRECTORY")
    tf = Terraform(
        directory,
        args.provider_bin.resolve(),
        args.provider_sha256,
        cfg,
        args.terraform,
        root=ROOT,
    )
    if getattr(args, "authorization", None):
        from engine.provision.authorization import StandingAuthorization

        tf.authorization = StandingAuthorization(
            args.authorization, tf, obj["expected_account_id"], "s01"
        )
    tf.init()
    state_resources = (
        tf.call(["state", "list", f"-state={tf.state}"]).stdout.decode().splitlines()
        if tf.state.exists()
        else []
    )
    check_consumer_state(state_resources)
    check_identity_state(state_resources)
    if args.mode == "check":
        return
    from engine.provision.cloud import Cloud
    from s01_cloud import verify
    from engine.build.cloud_build import BuildBlocked, check_dependencies, install

    cloud = Cloud(cfg, obj["expected_account_id"], tf.env)
    cloud.account()
    image = cfg.get("runtime_image_build")
    if image:
        require(
            all(
                image.get(k)
                for k in ("tos_bucket", "cp_workspace_id", "cp_pipeline_id")
            ),
            "S01_CLOUD_BUILD_REFERENCES_REQUIRED",
        )
        try:
            check_dependencies(cloud.api, cfg["region"], tf.env, image)
            install(directory / "tools")
        except BuildBlocked as exc:
            raise Blocked(str(exc)) from None
    receipts = directory / "image-receipts"
    require(not receipts.is_symlink(), "IMAGE_RECEIPT_DIRECTORY_SYMLINK")
    receipts.mkdir(exist_ok=True, mode=0o700)
    tf.env.update(
        S01_AGENTKIT_TOOLS=str(directory / "tools"),
        S01_EXPECTED_ACCOUNT_ID=obj["expected_account_id"],
    )
    tf.variables.write_text(
        json.dumps(dict(cfg, image_receipt_directory=str(receipts)))
    )
    cloud.preflight()
    from engine.provision.role_permissions import runtime_model_key_gap

    require(
        runtime_model_key_gap(cloud.api, cfg["runtime_deployment"]["role_name"])
        is None,
        "S01_RUNTIME_KEY_READ_PERMISSION_NOT_VERIFIED",
    )
    emit("preflight_pass", region=cfg["region"], delivery_run=cfg["delivery_run"])
    if args.mode == "preflight":
        return
    (directory / "acceptance.json").unlink(missing_ok=True)
    cloud.runtime_ownership(
        tf.outputs().get("runtime_id") if RUNTIME in state_resources else None
    )
    bootstrap = (CONSUMER if not cfg.get("consumer_reference") else set()) | (
        CR if image else set()
    )
    if bootstrap:
        tf.phase("bootstrap", bootstrap, cloud.account, targets=sorted(bootstrap))
    consumer_reference = (
        cfg.get("consumer_reference") or tf.outputs()["consumer_reference"]
    )
    consumer_key = cloud.consumer(**consumer_reference)
    tf.secrets.append(consumer_key)

    if image:
        tf.phase(
            "image",
            {IMAGE},
            cloud.account,
            targets=(IMAGE, "data.external.published_image[0]"),
        )
        values = tf.outputs()
        resolved_image = published_image_reference(tf, values)
        cloud.image(values["runtime_image_tag"], resolved_image)
    tf.phase("runtime", {RUNTIME}, cloud.account)
    values = tf.outputs()
    if image:
        cloud.image(values["runtime_image_tag"], values["runtime_image_digest"])
    evidence, inbound_key = verify(
        cloud, values, consumer_key, evidence_directory=tf.run
    )
    tf.secrets.append(inbound_key)
    tf.phase("drift", set(), cloud.account, apply=False, require_no_changes=True)
    for path in [
        tf.state,
        *directory.glob("*.tfstate.backup"),
        *directory.glob("*.tfplan"),
    ]:
        scan(path, tf.secrets)
    report = dict(
        schema_version=1,
        status="passed",
        scope="s01_runtime_smoke",
        provisioned_by="terraform",
        region=cfg["region"],
        delivery_run=cfg["delivery_run"],
        image_digest=values["runtime_image_digest"],
        provider_sha256=tf.checksum,
        no_drift=True,
        **evidence,
    )
    (directory / "acceptance.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    )
    emit(
        "accepted",
        runtime_id=evidence["runtime_id"],
        trace_id=evidence["trace_id"],
        receipt=str(directory / "acceptance.json"),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("check", "preflight", "deploy"))
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument("--provider-bin", required=True, type=Path)
    parser.add_argument("--provider-sha256", required=True)
    parser.add_argument("--terraform", default=shutil.which("terraform") or "terraform")
    parser.add_argument(
        "--apply",
        action="store_true",
        help="enable saved-plan Apply in the validation account",
    )
    parser.add_argument(
        "--authorization",
        type=Path,
        help="private standing development/test authorization JSON",
    )
    args = parser.parse_args()
    os.umask(0o077)
    if (args.mode == "deploy") != args.apply:
        parser.error("deploy requires --apply; check/preflight do not accept it")
    try:
        run(args)
    except Blocked as err:
        emit("blocked", code=str(err))
        return 1
    except Exception as err:
        from traceback import extract_tb

        at = extract_tb(err.__traceback__)[-1]
        emit(
            "blocked",
            code="UNEXPECTED_ERROR",
            error_type=type(err).__name__,
            location=f"{Path(at.filename).name}:{at.lineno}",
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
