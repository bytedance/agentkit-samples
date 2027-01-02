"""S04 Terraform image publication using the pinned AgentKit cloud builder."""

from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

FILES = (
    "Dockerfile",
    ".dockerignore",
    "requirements-hosted.txt",
    "hosted_app.py",
    "hosted_logic.py",
    "openviking_client.py",
    "oidc_app.py",
    "agent.py",
    "fixtures/faq.json",
)
REPO = Path(__file__).resolve().parents[4]
sys.path.insert(1, str(REPO))  # repository root: shared `engine` package
from engine.build import cloud_image as shared  # noqa: E402
from engine.build import runtime_wheels as wheels  # noqa: E402

PIPELINE = REPO / "modules/cloud-pipeline.yaml"
OIDC_SOURCE = REPO / "engine/verify/oidc.py"
OIDC_FILENAME = "blueprint_oidc.py"
FILES += (wheels.MANIFEST,)
EXTRA_FILES = {OIDC_FILENAME: OIDC_SOURCE, "runtime_wheels.py": wheels.INSTALLER}


def fingerprint(context, extra_files=EXTRA_FILES):
    parts = [sha256((Path(context) / name).read_bytes()).hexdigest() for name in FILES]
    parts.extend(sha256(path.read_bytes()).hexdigest() for path in extra_files.values())
    parts.extend(wheels.artifact_hashes(context))
    return sha256(
        ":".join(
            [
                *parts,
                "linux/amd64",
                shared.VERSION,
                sha256(PIPELINE.read_bytes()).hexdigest(),
            ]
        ).encode()
    ).hexdigest()


def main():
    shared.require(
        sha256(Path(__file__).read_bytes()).hexdigest()
        == os.environ["S04_PUBLISHER_SHA256"],
        "S04_PUBLISHER_PLAN_OUTDATED",
    )
    source = Path(os.environ["S04_BUILD_CONTEXT"])
    # Freeze the reviewed allowlist before shared build checks or network calls.
    # A changed source cannot slip into the cloud archive after fingerprint validation.
    expected = os.environ["S04_BUILD_FINGERPRINT"]
    with TemporaryDirectory(prefix="s04-source-") as directory:
        snap = Path(directory)
        for name in FILES:
            target = snap / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((source / name).read_bytes())
        extras = {name: snap / name for name in EXTRA_FILES}
        for name, target in extras.items():
            target.write_bytes(EXTRA_FILES[name].read_bytes())
        shared.require(fingerprint(snap, extras) == expected, "S04_BUILD_PLAN_OUTDATED")
        receipt = os.environ.get("S04_IMAGE_RECEIPT")
        if receipt and (Path(receipt).exists() or Path(receipt).is_symlink()):
            from engine.provision.cloud import Cloud

            _, region, _, _, _ = shared.checked_tag(os.environ["S04_IMAGE_TAG"])
            Cloud(
                {"region": region}, os.environ["S04_EXPECTED_ACCOUNT_ID"], os.environ
            ).account()
            resolved(
                {
                    "receipt": receipt,
                    "fingerprint": expected,
                    "tag": os.environ["S04_IMAGE_TAG"],
                }
            )
            return
        artifacts = wheels.prepare(
            snap / wheels.MANIFEST,
            Path(os.environ["S04_AGENTKIT_TOOLS"]) / "runtime-wheels",
        )
        try:
            os.environ["S04_BUILD_CONTEXT"] = str(snap)
            shared.build(
                prefix="S04",
                files=FILES,
                pipeline=PIPELINE,
                timeout_seconds=1800,
                extra_files={**extras, **artifacts},
            )
        finally:
            os.environ["S04_BUILD_CONTEXT"] = str(source)


def resolved(query):
    path = Path(query.get("receipt", ""))
    shared.require(
        path.is_file() and not path.is_symlink(), "S04_BUILD_RECEIPT_MISSING"
    )
    receipt = json.loads(path.read_text())
    shared.require(
        receipt.get("status") == "passed"
        and receipt.get("source") == "agentkit-release-build"
        and receipt.get("cli_version") == shared.VERSION
        and receipt.get("build_fingerprint") == query["fingerprint"],
        "S04_BUILD_REQUIRES_RECONCILIATION",
    )
    shared.require(
        isinstance(receipt.get("tag"), str)
        and receipt["tag"].rsplit(":", 1)[0] == query["tag"].rsplit(":", 1)[0],
        "S04_BUILD_RECEIPT_TARGET_CHANGED",
    )
    actual = shared.image_read(receipt["tag"])
    shared.require(actual["image"] == receipt.get("image"), "S04_BUILD_TAG_CHANGED")
    return actual


if __name__ == "__main__":
    try:
        if len(sys.argv) > 1 and sys.argv[1] == "resolve":
            print(json.dumps(resolved(json.load(sys.stdin))))
        else:
            main()
    except Exception as exc:
        # Exception bodies from SDKs can contain signed URLs or credentials.
        # Keep the exception class for diagnosis without copying the body.
        if isinstance(exc, wheels.WheelError):
            sys.exit(f"S04_{exc}")
        sys.exit(
            str(exc)
            if isinstance(exc, shared.BuildBlocked)
            else "S04_IMAGE_OPERATION_FAILED:" + type(exc).__name__
        )
