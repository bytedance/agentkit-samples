#!/usr/bin/env python3
"""S01 single Python customer entry; Terraform owns all cloud resource writes."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import time
import zipfile

ROOT = Path(__file__).resolve().parent
if __name__ == "__main__":
    os.environ["AGENT_INFRA_SCENARIO"] = "s01"
sys.path.insert(1, str(ROOT.parents[1]))  # repository root: shared `engine` package
from engine.bootstrap.tools import (  # noqa: E402
    PROVIDER_HASHES as PROVIDER_HASHES,
    PROVIDER_RELEASE,
    SetupBlocked,
    environment,
    identify_target,
    provider,
    require,
    setup,
    terraform,
    verify_designated_provider,
)


def main():
    started = time.monotonic_ns()
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog=(
            "Credentials: VOLCENGINE_ACCESS_KEY / VOLCENGINE_SECRET_KEY / optional "
            "VOLCENGINE_SESSION_TOKEN. Runner dependencies and Terraform are installed privately. "
            "The bundled image uses a pinned AgentKit CLI cloud build; local Docker is not required."
        ),
    )
    parser.add_argument(
        "--account-id",
        help="optional expected account; defaults to STS credential identity",
    )
    parser.add_argument(
        "--region", help="approved region; defaults to the profile region or cn-beijing"
    )
    parser.add_argument("--config", type=Path, help="optional private advanced profile")
    parser.add_argument(
        "--run-dir", type=Path, help="private output directory outside the repository"
    )
    parser.add_argument(
        "--provider-package",
        type=Path,
        help="optional local copy of the official Registry binaries",
    )
    parser.add_argument(
        "--provider-bin", type=Path, help="local copy of the pinned Registry binary"
    )
    parser.add_argument("--provider-sha256", help="required with --provider-bin")
    parser.add_argument("--terraform", help="optional existing Terraform executable")
    parser.add_argument(
        "--budget-cny",
        type=float,
        help="budget to review with every saved customer plan",
    )
    parser.add_argument(
        "--mode",
        choices=("deploy", "check", "preflight", "verify", "destroy"),
        default="deploy",
    )
    parser.add_argument(
        "--plan-approval", action="append", default=[], metavar="PHASE=SHA256"
    )
    parser.add_argument(
        "--require-trace",
        action="store_true",
        help="make Trace querying a deployment requirement",
    )
    args, options = parser.parse_known_args()
    os.umask(0o077)
    require(sys.version_info >= (3, 9), "PYTHON_39_REQUIRED")
    require(
        bool(args.provider_bin) == bool(args.provider_sha256),
        "PROVIDER_OVERRIDE_PAIR_REQUIRED",
    )
    # Validate target before using it in a filesystem path.
    if args.account_id:
        require(re.fullmatch(r"[0-9]{5,20}", args.account_id), "ACCOUNT_ID_FORMAT")
    if args.region is not None:
        require(
            re.fullmatch(r"[a-z]{2}-[a-z0-9]+(-[a-z0-9]+)*", args.region),
            "REGION_FORMAT",
        )
    require(not args.config or args.run_dir, "CONFIG_REQUIRES_RUN_DIRECTORY")
    if args.mode == "preflight":
        from engine.bootstrap.doctor import launch_blockers

        refusal = launch_blockers("s01", sys.argv[1:])
        if refusal:
            print(json.dumps(refusal, ensure_ascii=False), flush=True)
            return 2
    env = environment()
    identify_target(args, env)
    directory = args.run_dir or Path.home() / ".local/share/agent-infra/s01" / (
        args.account_id + "-" + args.region
    )
    require(not directory.is_symlink(), "RUN_DIRECTORY_SYMLINK")
    directory = directory.resolve()
    require(
        not directory.is_relative_to(ROOT.parents[1]), "PRIVATE_RUN_DIRECTORY_REQUIRED"
    )
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    require(
        directory.stat().st_uid == os.getuid()
        and directory.stat().st_mode & 0o077 == 0,
        "RUN_DIRECTORY_PERMISSIONS",
    )
    if args.provider_bin:
        binary, sha = args.provider_bin.resolve(), args.provider_sha256
        require(
            binary.is_file()
            and os.access(binary, os.X_OK)
            and hashlib.sha256(binary.read_bytes()).hexdigest() == sha,
            "PROVIDER_BINARY_OR_SHA256",
        )
    elif args.provider_package:
        binary, sha = provider(args.provider_package)
    else:
        package = PROVIDER_RELEASE
        try:
            binary, sha = package.download(directory)
        except package.SetupBlocked as exc:
            raise SetupBlocked(str(exc)) from None
    verify_designated_provider(binary, sha)
    executable = terraform(directory, args.terraform)
    install_env = setup().tool_environment(env)
    runner = directory / "runner"
    require(not runner.is_symlink(), "RUNNER_DIRECTORY_SYMLINK")
    interpreter = runner / "bin/python"
    marker = runner / "requirements.sha256"
    require(not marker.is_symlink(), "RUNNER_MARKER_SYMLINK")
    requirements = ROOT.parents[1] / "engine/requirements.txt"
    checksum = hashlib.sha256(requirements.read_bytes()).hexdigest()
    if not interpreter.exists():
        require(
            subprocess.run(
                [sys.executable, "-m", "venv", str(runner)], env=install_env
            ).returncode
            == 0,
            "RUNNER_VENV_FAILED",
        )
    if not marker.exists() or marker.read_text() != checksum:
        print(
            json.dumps(
                {"schema_version": 1, "event": "installing_runner_dependencies"}
            ),
            flush=True,
        )
        require(
            subprocess.run(
                [str(interpreter), "-m", "pip", "install", "-r", str(requirements)],
                env=install_env,
            ).returncode
            == 0,
            "RUNNER_DEPENDENCIES_FAILED",
        )
        marker.write_text(checksum)
    env["PATH"] = str(interpreter.parent) + os.pathsep + env.get("PATH", "")
    if args.mode in ("deploy", "preflight"):
        from engine.build import cloud_build as build_tools

        try:
            build_tools.install(directory / "tools")
        except build_tools.BuildBlocked as exc:
            raise SetupBlocked(str(exc)) from None
    command = [
        str(interpreter),
        str(ROOT / "delivery/customer.py"),
        "--run-dir",
        str(directory),
        "--provider-bin",
        str(binary),
        "--provider-sha256",
        sha,
        "--terraform",
        executable,
        "--mode",
        args.mode,
    ]
    for flag, value in (
        ("--account-id", args.account_id),
        ("--region", args.region),
        ("--config", args.config),
    ):
        if value is not None:
            command.extend((flag, str(value)))
    if args.budget_cny is not None:
        command.extend(("--budget-cny", str(args.budget_cny)))
    for approval in args.plan_approval:
        command.extend(("--plan-approval", approval))
    if args.require_trace:
        command.append("--require-trace")
    env["AGENT_INFRA_S01_SETUP_MS"] = str((time.monotonic_ns() - started) // 1_000_000)
    return subprocess.run(command + options, env=env).returncode


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT.parents[1]))
    runpy.run_path(str(ROOT.parents[1] / "deploy.py"))["guard_registry_entry"]("s01")
    try:
        raise SystemExit(main())
    except (SetupBlocked, OSError, ValueError, zipfile.BadZipFile) as exc:
        code = str(exc) if isinstance(exc, SetupBlocked) else "LOCAL_SETUP_FAILED"
        from engine.bootstrap.readiness import failure

        print(
            json.dumps(
                {
                    "schema_version": 1,
                    "status": "blocked",
                    "code": code,
                    "readiness": failure("s01", code),
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        raise SystemExit(2)
