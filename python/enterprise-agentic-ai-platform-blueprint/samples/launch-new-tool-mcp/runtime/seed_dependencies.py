"""Copy only matching locked distributions from the pinned template to a clean venv."""

from importlib.metadata import distributions
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import sysconfig


def locked():
    return dict(
        line.split("==", 1)
        for line in Path("/app/s03-requirements.lock").read_text().splitlines()
        if line and not line.startswith("#")
    )


def installed(path):
    return {
        re.sub(r"[-_.]+", "-", dist.metadata["Name"]).lower(): dist
        for dist in distributions(path=[str(path)])
    }


def seed():
    destination = Path(
        subprocess.check_output(
            [
                "/opt/s03/bin/python",
                "-c",
                "import sysconfig; print(sysconfig.get_paths()['purelib'])",
            ],
            text=True,
        ).strip()
    )
    source = Path(sysconfig.get_paths()["purelib"]).resolve()
    if destination.resolve() == source:
        raise RuntimeError("S03_DEPENDENCY_ENV_NOT_ISOLATED")
    inherited = installed(source)
    copied = 0
    for name, expected in locked().items():
        dist = inherited.get(name)
        if dist is None or dist.version != expected:
            continue
        if not dist.files:
            raise RuntimeError("S03_DEPENDENCY_FILE_METADATA_MISSING")
        for entry in dist.files:
            path = Path(dist.locate_file(entry)).resolve()
            # Console scripts outside site-packages belong to the template.
            # S03 starts through its isolated Python, never through those scripts.
            if not path.is_relative_to(source) or path.suffix == ".pyc":
                continue
            if not path.is_file():
                raise RuntimeError("S03_DEPENDENCY_SOURCE_FILE_MISSING")
            target = destination / path.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
        copied += 1
    print(
        json.dumps({"event": "locked-template-dependencies-copied", "packages": copied})
    )


def verify():
    versions = {
        name: dist.version
        for name, dist in installed(sysconfig.get_paths()["purelib"]).items()
    }
    mismatches = [
        name for name, version in locked().items() if versions.get(name) != version
    ]
    if mismatches:
        raise RuntimeError("S03_DEPENDENCY_LOCK_MISMATCH: " + ", ".join(mismatches))


if __name__ == "__main__":
    verify() if sys.argv[1:] == ["--verify"] else seed()
