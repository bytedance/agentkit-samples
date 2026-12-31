#!/usr/bin/env python3
"""One Python entry for the bundled S02 Demo; approved writes use Terraform."""

import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent
if __name__ == "__main__":
    os.environ["AGENT_INFRA_SCENARIO"] = "s02"
sys.path.insert(1, str(ROOT.parents[1]))  # repository root: shared `engine` package


def bootstrap():
    from engine.bootstrap import tools

    return tools


def terraform(directory, explicit=None):
    setup = bootstrap()
    try:
        return setup.terraform(directory, explicit)
    except setup.SetupBlocked as exc:
        raise ValueError(str(exc)) from exc


def identify_target(args, env):
    setup = bootstrap()
    try:
        setup.identify_target(args, env)
    except setup.SetupBlocked as exc:
        raise ValueError(str(exc)) from None


def migration_precheck():
    spec = importlib.util.spec_from_file_location(
        "s02_migration_precheck", ROOT / "migration_precheck.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_directory(args):
    if args.run_dir is None:
        if args.config:
            raise ValueError("CONFIG_REQUIRES_RUN_DIRECTORY")
        if not (
            re.fullmatch(r"[0-9]+", args.account_id or "")
            and re.fullmatch(r"[a-z]+-[a-z]+[0-9]*", args.region or "")
        ):
            raise ValueError("ACCOUNT_AND_REGION_REQUIRED")
        args.run_dir = (
            Path.home()
            / ".local/share/agent-infra/s02"
            / f"{args.account_id}-{args.region}"
        )
    return args.run_dir


def main():
    started = time.monotonic_ns()
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog=(
            "Cloud credentials: VOLCENGINE_ACCESS_KEY, VOLCENGINE_SECRET_KEY, optional "
            "VOLCENGINE_SESSION_TOKEN. Provider is pinned to the designated Terraform Registry release. "
            "Terraform, AgentKit CLI and runner dependencies are installed privately. "
            "Images are built in the cloud. Each saved customer plan requires approval."
        ),
    )
    parser.add_argument(
        "--run-dir", type=Path, help="default: private account/region directory"
    )
    parser.add_argument(
        "--mode",
        choices=(
            "deploy",
            "check",
            "preflight",
            "prepare-dependencies",
            "verify",
            "destroy",
            "rollback",
        ),
        default="deploy",
    )
    parser.add_argument(
        "--account-id",
        help="optional expected account; defaults to STS credential identity",
    )
    parser.add_argument(
        "--region", help="approved region; defaults to the profile region or cn-beijing"
    )
    parser.add_argument(
        "--config", type=Path, help="optional private S02 profile instead of discovery"
    )
    parser.add_argument("--provider-bin", type=Path)
    parser.add_argument("--provider-sha256")
    parser.add_argument("--terraform", help="optional existing Terraform executable")
    parser.add_argument(
        "--plan-approval", action="append", default=[], metavar="PHASE=SHA256"
    )
    parser.add_argument(
        "--require-trace",
        action="store_true",
        help="make Trace a deployment requirement",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="destroy: execute the reviewed destroy plan once",
    )
    parser.add_argument(
        "--include-dependencies",
        action="store_true",
        help="destroy: include owned build/model dependencies from this run",
    )
    parser.add_argument(
        "--source",
        type=Path,
        help="preflight: offline migration precheck of a local source, build context or unpacked artifact",
    )
    parser.add_argument(
        "--image",
        help="customer image, paired with --expected-image-digest and private --config",
    )
    parser.add_argument(
        "--expected-image-digest",
        help="expected sha256 OCI digest for the customer image",
    )
    parser.add_argument(
        "--entry", help="preflight with --source: explicit entry path inside the source"
    )
    args, options = parser.parse_known_args()
    if bool(args.image) != bool(args.expected_image_digest):
        return blocked("S02_IMAGE_PAIR_REQUIRED")
    if args.image and args.config is None:
        return blocked("S02_CUSTOMER_IMAGE_REQUIRES_CONFIG")
    if args.source is not None or args.entry is not None:
        # Offline migration precheck: refusals stop before credentials, tools or cloud reads.
        if args.mode != "preflight" or args.source is None:
            return blocked("S02_MIGRATION_PRECHECK_REQUIRES_PREFLIGHT_SOURCE")
        if migration_precheck().run(args.source, args.entry):
            return 2
    if bool(args.provider_bin) != bool(args.provider_sha256):
        return blocked("PROVIDER_OVERRIDE_PAIR_REQUIRED")
    os.umask(0o077)
    if args.mode == "preflight":
        from engine.bootstrap.doctor import launch_blockers

        refusal = launch_blockers("s02", sys.argv[1:])
        if refusal:
            print(json.dumps(refusal, ensure_ascii=False), flush=True)
            return 2
    setup = bootstrap()
    try:
        env = setup.environment()
        if args.config and args.run_dir is None:
            raise ValueError("CONFIG_REQUIRES_RUN_DIRECTORY")
        identify_target(args, env)
    except (setup.SetupBlocked, ValueError) as exc:
        return blocked(str(exc))
    try:
        run_directory(args)
    except ValueError as exc:
        return blocked(str(exc))
    if args.run_dir.is_symlink():
        return blocked("RUN_DIRECTORY_SYMLINK")
    directory = args.run_dir.resolve()
    if directory.is_relative_to(ROOT.parent.parent):
        return blocked("PRIVATE_RUN_DIRECTORY_REQUIRED")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077:
        return blocked("RUN_DIRECTORY_PERMISSIONS")
    try:
        if args.provider_bin:
            setup.verify_designated_provider(args.provider_bin, args.provider_sha256)
    except setup.SetupBlocked as exc:
        return blocked(str(exc))
    install_env = setup.setup().tool_environment(env)
    interpreter = directory / "runner/bin/python"
    marker = directory / "runner/requirements.sha256"
    requirements = ROOT / "delivery/requirements.txt"
    shared = ROOT.parents[1] / "engine/requirements.txt"
    checksum = hashlib.sha256(
        requirements.read_bytes() + shared.read_bytes()
    ).hexdigest()
    if (directory / "runner").is_symlink():
        return blocked("RUNNER_DIRECTORY_SYMLINK")
    if marker.is_symlink():
        return blocked("RUNNER_MARKER_SYMLINK")
    try:
        args.terraform = terraform(directory, args.terraform)
    except ValueError as exc:
        return blocked(str(exc))
    if not interpreter.exists():
        result = subprocess.run(
            [sys.executable, "-m", "venv", str(directory / "runner")], env=install_env
        )
        if result.returncode:
            return blocked("RUNNER_VENV_FAILED")
    if not marker.exists() or marker.read_text() != checksum:
        print(
            json.dumps(
                {"schema_version": 1, "event": "installing_runner_dependencies"}
            ),
            flush=True,
        )
        result = subprocess.run(
            [str(interpreter), "-m", "pip", "install", "-r", str(requirements)],
            env=install_env,
        )
        if result.returncode:
            return blocked("RUNNER_DEPENDENCIES_FAILED")
        marker.write_text(checksum)
    # Terraform image scripts use python3; make it the same pinned runner interpreter.
    env["PATH"] = str(interpreter.parent) + os.pathsep + env.get("PATH", "")
    if not args.provider_bin:
        result = subprocess.run(
            [
                str(interpreter),
                str(ROOT.parents[1] / "engine/bootstrap/provider_package.py"),
                str(directory),
            ],
            env=install_env,
            capture_output=True,
        )
        try:
            package = json.loads(result.stdout)
        except ValueError:
            return blocked("TOS_PROVIDER_DOWNLOAD_FAILED")
        if result.returncode:
            return blocked(package.get("code", "TOS_PROVIDER_DOWNLOAD_FAILED"))
        args.provider_bin, args.provider_sha256 = (
            Path(package["binary"]),
            package["sha256"],
        )
    try:
        setup.verify_designated_provider(args.provider_bin, args.provider_sha256)
    except setup.SetupBlocked as exc:
        return blocked(str(exc))
    command = [
        str(interpreter),
        str(ROOT / "delivery/s02_replay.py"),
        args.mode,
        "--run-dir",
        str(directory),
        "--provider-bin",
        str(args.provider_bin),
        "--provider-sha256",
        args.provider_sha256,
        "--terraform",
        args.terraform,
    ]
    if args.mode == "verify":
        command.extend(("--verification-scope", "deployment"))
    for flag, value in (
        ("--config", args.config),
        ("--account-id", args.account_id),
        ("--region", args.region),
        ("--image", args.image),
        ("--expected-image-digest", args.expected_image_digest),
    ):
        if value is not None:
            command.extend((flag, str(value)))
    for approval in args.plan_approval:
        command.extend(("--plan-approval", approval))
    if args.require_trace:
        command.append("--require-trace")
    for flag in ("yes", "include_dependencies"):
        if getattr(args, flag):
            command.append("--" + flag.replace("_", "-"))
    # Local setup time for the first-deployment stage durations (E13), as S01's entry records it.
    env["AGENT_INFRA_S02_SETUP_MS"] = str((time.monotonic_ns() - started) // 1_000_000)
    return subprocess.run(command + options, env=env).returncode


def blocked(code):
    from engine.bootstrap.readiness import failure

    print(
        json.dumps(
            {
                "schema_version": 1,
                "status": "blocked",
                "code": code,
                "readiness": failure("s02", code),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    return 2


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT.parents[1]))
    runpy.run_path(str(ROOT.parents[1] / "deploy.py"))["guard_registry_entry"]("s02")
    try:
        raise SystemExit(main())
    except OSError:
        raise SystemExit(blocked("LOCAL_SETUP_FAILED"))
