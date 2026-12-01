#!/usr/bin/env python3
"""Upload a local file using multipart form fields file and path."""

import argparse
from pathlib import Path

from _common import DEFAULT_REMOTE_FILE, ROOT, new_file_client, print_json


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--local-file", type=Path, default=ROOT / "assets/hello.txt")
    cli.add_argument("--remote-path", default=DEFAULT_REMOTE_FILE)
    args = cli.parse_args()
    local_file = args.local_file.expanduser().resolve()
    if not local_file.is_file():
        raise FileNotFoundError(f"local file does not exist: {local_file}")
    print_json(new_file_client().upload(local_file, args.remote_path))


if __name__ == "__main__":
    main()
