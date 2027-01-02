"""Delegate S04 image build to the reviewed shared scenario publisher."""

from hashlib import sha256
import os
from pathlib import Path
import subprocess
import sys


def main():
    if (
        sha256(Path(__file__).read_bytes()).hexdigest()
        != os.environ["S04_PUBLISHER_SHA256"]
    ):
        raise SystemExit("S04_CUSTOMER_PUBLISHER_BINDING")
    original = Path(__file__).resolve().parents[1] / "hosted-runtime/publish_image.py"
    env = dict(
        os.environ, S04_PUBLISHER_SHA256=sha256(original.read_bytes()).hexdigest()
    )
    return subprocess.run([sys.executable, str(original)], env=env).returncode


if __name__ == "__main__":
    raise SystemExit(main())
