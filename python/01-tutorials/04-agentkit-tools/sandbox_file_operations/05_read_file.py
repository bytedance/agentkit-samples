#!/usr/bin/env python3
"""Read a remote text file through the JSON file API."""

import argparse

from _common import DEFAULT_REMOTE_FILE, new_file_client, print_json


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--path", default=DEFAULT_REMOTE_FILE, help="remote text file")
    args = cli.parse_args()
    print_json(new_file_client().post("read", {"file": args.path}))


if __name__ == "__main__":
    main()
