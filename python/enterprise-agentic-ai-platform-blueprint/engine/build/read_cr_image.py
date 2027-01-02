"""Resolve a referenced CR tag for Terraform external data without a build receipt."""

import json
from pathlib import Path
import sys

sys.path.insert(1, str(Path(__file__).resolve().parents[2]))
from engine.build import cloud_image  # noqa: E402


def main():
    try:
        query = json.load(sys.stdin)
        cloud_image.require(
            isinstance(query, dict)
            and query.keys() == {"tag"}
            and isinstance(query["tag"], str)
            and query["tag"].strip(),
            "CR_IMAGE_REFERENCE_INPUTS_INVALID",
        )
        cloud_image.resolve(query)
    except Exception as exc:
        # Do not copy raw SDK exceptions into the Terraform output.
        sys.exit(
            str(exc)
            if isinstance(exc, cloud_image.BuildBlocked)
            else "CR_IMAGE_REFERENCE_READ_FAILED"
        )


if __name__ == "__main__":
    main()
