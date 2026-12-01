#!/usr/bin/env python3
"""Delete a remote file or directory."""

import argparse

from _common import DEFAULT_REMOTE_FILE, new_file_client, print_json


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--path", default=DEFAULT_REMOTE_FILE)
    cli.add_argument(
        "--recursive", action="store_true", help="delete directory contents"
    )
    args = cli.parse_args()
    print_json(
        new_file_client().post(
            "delete", {"path": args.path, "recursive": args.recursive}
        )
    )


if __name__ == "__main__":
    main()
