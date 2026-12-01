#!/usr/bin/env python3
"""List a remote directory and query one file's metadata."""

import argparse

from _common import DEFAULT_DIRECTORY, new_file_client, print_json


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--path", default=DEFAULT_DIRECTORY, help="directory to list")
    cli.add_argument("--file", help="file to stat; defaults to <path>/hello.txt")
    cli.add_argument("--recursive", action="store_true")
    args = cli.parse_args()
    client = new_file_client()
    print_json(
        {
            "listing": client.post(
                "list",
                {"path": args.path, "recursive": args.recursive, "include_size": True},
            ),
            "metadata": client.post(
                "stat", {"path": args.file or f"{args.path.rstrip('/')}/hello.txt"}
            ),
        }
    )


if __name__ == "__main__":
    main()
