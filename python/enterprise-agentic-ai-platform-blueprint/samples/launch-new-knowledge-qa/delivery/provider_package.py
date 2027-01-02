"""S04 uses the shared customer-designated platform packages and verified cache."""

import json
import os
from pathlib import Path
import sys

if __name__ == "__main__":
    os.environ["AGENT_INFRA_SCENARIO"] = "s04"
sys.path.insert(
    1, str(Path(__file__).resolve().parents[3])
)  # repository root: shared `engine` package
from engine.bootstrap import provider_package as transport  # noqa: E402

PACKAGES = transport.PACKAGES


def download(directory):
    transport.host()
    return transport.download(directory)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        binary, sha = download(Path(sys.argv[1]))
        print(json.dumps({"binary": str(binary), "sha256": sha}))
    except transport.SetupBlocked as exc:
        print(json.dumps({"status": "blocked", "code": str(exc)}))
        sys.exit(2)
    except Exception:
        print(json.dumps({"status": "blocked", "code": "S04_PROVIDER_DOWNLOAD_FAILED"}))
        sys.exit(2)
