"""S03 Terraform publication via the verified AgentKit CLI cloud builder."""

import json
import os
from pathlib import Path
import sys

INPUTS = Path("runtime/build-inputs.json")
FILES = tuple(json.loads((Path(__file__).resolve().parents[1] / INPUTS).read_text()))
PIPELINE = Path(__file__).resolve().parents[3] / "modules/cloud-pipeline.yaml"
sys.path.insert(
    1, str(Path(__file__).resolve().parents[3])
)  # repository root: shared `engine` package
from engine.build import cloud_image as shared  # noqa: E402
from engine.build.runtime_wheels import (  # noqa: E402
    INSTALLER,
    MANIFEST,
    WheelError,
    artifact_hashes as artifact_hashes,
    prepare,
)

EXTRA_FILES = {
    name: PIPELINE.parents[1] / "engine" / name
    for name in ("runtime_model_key.py", "runtime_mcp_key.py")
}
EXTRA_FILES["runtime_wheels.py"] = INSTALLER


def build():
    artifacts = prepare(
        Path(os.environ["S03_BUILD_CONTEXT"]) / MANIFEST,
        Path(os.environ["S03_AGENTKIT_TOOLS"]) / "runtime-wheels",
    )
    shared.build(
        prefix="S03",
        files=FILES,
        pipeline=PIPELINE,
        timeout_seconds=3600,
        extra_files={**EXTRA_FILES, **artifacts},
    )


def resolve():
    query = json.load(sys.stdin)
    if query.get("receipt"):
        shared.require(Path(query["receipt"]).is_file(), "S03_BUILD_RECEIPT_MISSING")
    shared.resolve(query)


if __name__ == "__main__":
    try:
        {"build": build, "resolve": resolve}[sys.argv[1]]()
    except Exception as exc:
        if isinstance(exc, WheelError):
            sys.exit(f"S03_{exc}")
        sys.exit(
            str(exc)
            if isinstance(exc, shared.BuildBlocked)
            else "S03_IMAGE_OPERATION_FAILED"
        )
