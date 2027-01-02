#!/usr/bin/env python3
"""S03 customer bootstrap for the bundled Shared MCP Demo."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
if __name__ == "__main__":
    os.environ["AGENT_INFRA_SCENARIO"] = "s03"
sys.path.insert(1, str(ROOT.parents[1]))  # repository root: shared `engine` package
from engine.bootstrap import tools as setup  # noqa: E402  (reports blocked release manifests itself)
from engine.bootstrap import provider_package as package  # noqa: E402


def verify_provider_override(binary, sha):
    setup.verify_designated_provider(binary, sha)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--account-id",
        help="optional expected account; defaults to STS credential identity",
    )
    p.add_argument(
        "--region",
        default=setup.setup().DEFAULT_REGION,
        help="supported region: cn-beijing",
    )
    p.add_argument("--run-dir", type=Path)
    p.add_argument("--provider-bin", type=Path)
    p.add_argument("--provider-sha256")
    p.add_argument("--terraform")
    args, options = p.parse_known_args()
    os.umask(0o077)
    setup.require(sys.version_info >= (3, 12), "S03_PYTHON_312_REQUIRED")
    setup.require(args.region == "cn-beijing", "S03_TARGET_INVALID")
    setup.require(
        bool(args.provider_bin) == bool(args.provider_sha256),
        "PROVIDER_OVERRIDE_PAIR_REQUIRED",
    )
    env = setup.environment()
    args.config = None
    setup.identify_target(args, env)
    directory = args.run_dir or Path.home() / ".local/share/agent-infra/s03" / (
        args.account_id + "-" + args.region
    )
    setup.require(not directory.is_symlink(), "RUN_DIRECTORY_SYMLINK")
    directory = directory.resolve()
    setup.require(
        not directory.is_relative_to(ROOT.parents[1]), "PRIVATE_RUN_DIRECTORY_REQUIRED"
    )
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    setup.require(
        directory.stat().st_uid == os.getuid() and not directory.stat().st_mode & 0o077,
        "RUN_DIRECTORY_PERMISSIONS",
    )
    # `--mode destroy` (and `--yes`) is forwarded to delivery.py: the receipt-scoped
    # destroy needs the same Provider, Terraform and runner as the deployment.
    if args.provider_bin:
        binary, sha = args.provider_bin, args.provider_sha256
        verify_provider_override(binary, sha)
    else:
        try:
            binary, sha = package.download(directory)
        except package.SetupBlocked as exc:
            raise setup.SetupBlocked(str(exc)) from None
        setup.verify_designated_provider(binary, sha)
    tf = setup.terraform(directory, args.terraform, maximum_version=(1, 12))
    shared = setup.setup()
    try:
        python = shared.runner(ROOT / "delivery", directory, env)
    except shared.Blocked as exc:
        raise setup.SetupBlocked(str(exc)) from None
    env["PATH"] = str(python.parent) + os.pathsep + env.get("PATH", "")
    return subprocess.run(
        [
            str(python),
            str(ROOT / "delivery/delivery.py"),
            "--account-id",
            args.account_id,
            "--region",
            args.region,
            "--run-dir",
            str(directory),
            "--provider-bin",
            str(binary),
            "--provider-sha256",
            sha,
            "--terraform",
            tf,
            *options,
        ],
        env=env,
    ).returncode


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (setup.SetupBlocked, OSError, ValueError):
        error = sys.exc_info()[1]
        print(
            json.dumps(
                {
                    "schema_version": 1,
                    "status": "blocked",
                    "code": str(error)
                    if isinstance(error, setup.SetupBlocked)
                    else "S03_BOOTSTRAP_FAILED",
                }
            )
        )
        raise SystemExit(2)
