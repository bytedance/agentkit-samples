"""S02 Terraform image publication via the verified AgentKit CLI cloud builder."""

import json
import os
from pathlib import Path
import sys

CASE = Path(__file__).resolve().parents[1]
INPUTS = Path("runtime/build-inputs.json")
PIPELINE = Path(__file__).resolve().parents[3] / "modules/cloud-pipeline.yaml"
sys.path.insert(
    1, str(Path(__file__).resolve().parents[3])
)  # repository root: shared `engine` package
from engine.build import cloud_image as shared  # noqa: E402

EXTRA_FILES = {
    "runtime_model_key.py": Path(__file__).resolve().parents[3]
    / "engine/runtime_model_key.py"
}


def source_files(context=CASE):
    # Archive paths and order are part of the approved build and framework digest.
    return {
        entry["archive"]: context / entry["source"]
        for entry in json.loads((context / INPUTS).read_text())
    }


def build():
    context = Path(os.environ["S02_BUILD_CONTEXT"])
    shared.build(
        prefix="S02",
        files=(),
        pipeline=PIPELINE,
        extra_files=source_files(context) | EXTRA_FILES,
    )


def resolve():
    query = json.load(sys.stdin)
    if query.get("receipt"):
        shared.require(Path(query["receipt"]).is_file(), "S02_BUILD_RECEIPT_MISSING")
    shared.resolve(query)


if __name__ == "__main__":
    try:
        {"build": build, "resolve": resolve}[sys.argv[1]]()
    except Exception as exc:
        sys.exit(
            str(exc)
            if isinstance(exc, shared.BuildBlocked)
            else "S02_IMAGE_OPERATION_FAILED"
        )
