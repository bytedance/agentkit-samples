#!/usr/bin/env python3
"""Create a remote directory, including missing parent directories."""

import argparse

from _common import DEFAULT_DIRECTORY, new_file_client, print_json


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--path", default=DEFAULT_DIRECTORY, help="remote directory path")
    args = cli.parse_args()
    print_json(new_file_client().post("mkdir", {"path": args.path, "parents": True}))


if __name__ == "__main__":
    main()
