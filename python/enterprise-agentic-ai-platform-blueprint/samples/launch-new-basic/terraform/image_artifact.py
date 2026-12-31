"""S01 Terraform image provisioner: AgentKit CLI cloud build and CR read-only resolution."""

from pathlib import Path
import sys

sys.path.insert(
    1, str(Path(__file__).resolve().parents[3])
)  # repository root: shared `engine` package
from engine.build.cloud_image import BuildBlocked, build as shared_build, resolve  # noqa: E402

EXTRA_FILES = {
    "runtime_model_key.py": Path(__file__).resolve().parents[3]
    / "engine/runtime_model_key.py"
}


def build():
    shared_build(extra_files=EXTRA_FILES)


if __name__ == "__main__":
    try:
        {"build": build, "resolve": resolve}[sys.argv[1]]()
    except Exception as exc:
        # SDK/CLI exceptions can include credentials or raw request bodies.
        sys.exit(
            str(exc) if isinstance(exc, BuildBlocked) else "S01_IMAGE_OPERATION_FAILED"
        )
