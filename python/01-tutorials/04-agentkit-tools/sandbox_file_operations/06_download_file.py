#!/usr/bin/env python3
"""Stream a remote file to disk and report its SHA-256 digest."""

import argparse
from pathlib import Path

from _common import DEFAULT_REMOTE_FILE, ROOT, new_file_client, print_json


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--remote-path", default=DEFAULT_REMOTE_FILE)
    cli.add_argument("--local-file", type=Path, default=ROOT / "downloads/hello.txt")
    cli.add_argument("--overwrite", action="store_true", help="replace a local file")
    args = cli.parse_args()
    print_json(
        new_file_client().download(
            args.remote_path,
            args.local_file.expanduser().resolve(),
            overwrite=args.overwrite,
        )
    )


if __name__ == "__main__":
    main()
