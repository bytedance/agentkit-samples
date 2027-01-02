#!/usr/bin/env python3
"""S04 customer entry: isolated dependencies, Terraform and real acceptance."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(
    1, str(Path(__file__).resolve().parents[2])
)  # repository root: shared `engine` package
ROOT = Path(__file__).resolve().parent
DELIVERY = ROOT / "delivery"
sys.path.insert(0, str(DELIVERY))
if __name__ == "__main__":
    os.environ["AGENT_INFRA_SCENARIO"] = "s04"
PROVIDER_DOWNLOADER = DELIVERY / "provider_package.py"
from engine.bootstrap import setup as shared_setup  # noqa: E402
from engine.bootstrap import tools as setup  # noqa: E402  (reports blocked release manifests itself)


def identify_config(cfg, expected, shared, env, *, region=None):
    """Resolve the optional customer check; the executor still receives a bound config."""
    from delivery import require

    require(isinstance(cfg, dict), "S04_CONFIG_FIELDS")
    require("region" not in cfg or isinstance(cfg["region"], str), "S04_CONFIG_FIELDS")
    region = shared.deployment_region(region, cfg.get("region"))
    account = shared.resolve_account(
        region,
        expected if expected is not None else cfg.get("expected_account_id"),
        env,
    )
    require(
        "expected_account_id" not in cfg or cfg["expected_account_id"] == account,
        "STS_ACCOUNT_MISMATCH",
    )
    return {**cfg, "expected_account_id": account, "region": region}


def resolve_provider(args, directory, python, env):
    from delivery import require, Blocked

    require(
        bool(args.provider_bin) == bool(args.provider_sha256),
        "S04_PROVIDER_OVERRIDE_PAIR",
    )
    if args.provider_bin:
        provider, sha = args.provider_bin, args.provider_sha256
    else:
        print('{"schema_version":1,"event":"acquiring_registry_provider"}', flush=True)
        result = subprocess.run(
            [str(python), str(PROVIDER_DOWNLOADER), str(directory)],
            env=shared_setup.tool_environment(env),
            capture_output=True,
        )
        try:
            package = json.loads(result.stdout)
            require(
                result.returncode == 0
                and isinstance(package, dict)
                and set(package) == {"binary", "sha256"}
                and isinstance(package["binary"], str)
                and isinstance(package["sha256"], str),
                "PROVIDER_REGISTRY_DOWNLOAD_FAILED",
            )
            provider, sha = Path(package["binary"]), package["sha256"]
        except (ValueError, TypeError):
            raise Blocked("PROVIDER_REGISTRY_DOWNLOAD_FAILED") from None
    require(not provider.is_symlink(), "S04_PROVIDER_SYMLINK")
    provider = provider.resolve()
    require(
        provider.is_file()
        and os.access(provider, os.X_OK)
        and provider.name.startswith("terraform-provider-volcenginecc")
        and list(provider.parent.glob("terraform-provider-volcenginecc*")) == [provider]
        and hashlib.sha256(provider.read_bytes()).hexdigest() == sha,
        "S04_PROVIDER_DIGEST_MISMATCH",
    )
    try:
        setup.verify_designated_provider(provider, sha)
    except setup.SetupBlocked as exc:
        raise Blocked(str(exc)) from None
    return provider, sha


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config", type=Path, help="required except for --mode destroy"
    )
    parser.add_argument(
        "--account-id",
        help="optional expected account; defaults to STS credential identity",
    )
    parser.add_argument(
        "--region", help="optional region; defaults to the config region or cn-beijing"
    )
    parser.add_argument("--run-dir", required=True, type=Path)
    parser.add_argument(
        "--provider-bin", type=Path, help="optional reviewed local Provider override"
    )
    parser.add_argument(
        "--provider-sha256",
        help="required with --provider-bin; only official Registry bytes accepted",
    )
    parser.add_argument(
        "--terraform",
        help="optional existing Terraform; otherwise install pinned 1.11.4",
    )
    parser.add_argument(
        "--mode",
        choices=("deploy", "preflight", "plan", "verify", "destroy"),
        default="deploy",
        help="destroy previews deletion; execute with --yes and the preview's --plan-approval or a delete scope",
    )
    parser.add_argument(
        "--plan-approval",
        help="exact approval binding emitted for this deploy plan or destroy preview",
    )
    parser.add_argument(
        "--targets", type=Path, help="private Terraform runtimes output for verify mode"
    )
    parser.add_argument("--login", choices=("browser-auto",), default="browser-auto")
    parser.add_argument("--create-image-repository", action="store_true")
    parser.add_argument(
        "--allow-create-foundation",
        action="store_true",
        help="allow a scoped v2 deployment to create missing network or session store",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="destroy: execute once with --plan-approval from the reviewed preview",
    )
    parser.add_argument(
        "--include-dependencies",
        action="store_true",
        help="destroy: also delete the build dependencies this run created (kept by default)",
    )
    args = parser.parse_args()
    if args.mode != "destroy" and args.config is None:
        parser.error("the following arguments are required: --config")
    # Local validation is stdlib-only, before any dependency installation.
    from delivery import Blocked, private_directory, read_private, require, write_json

    os.umask(0o077)
    if args.mode == "destroy":
        # Destroy works only on a recorded run and reuses its account-bound config.
        require(args.yes == bool(args.plan_approval), "S04_DESTROY_APPROVAL_REQUIRED")
        require(args.run_dir.is_dir(), "S04_RUN_DIRECTORY_MISSING")
        bound = private_directory(args.run_dir) / "account-bound-config.json"
        require(bound.is_file(), "S04_DESTROY_RUN_NOT_FOUND")
        args.config = args.config or bound
    require(
        bool(args.provider_bin) == bool(args.provider_sha256),
        "S04_PROVIDER_OVERRIDE_PAIR",
    )
    from customer_foundation import validate_public_config, validate

    cfg = read_private(args.config)
    validate_public_config(cfg, region=args.region, account=args.account_id)
    if args.mode == "destroy":
        require(cfg == read_private(bound), "S04_CUSTOMER_INPUT_CHANGED")
    if args.mode == "deploy" and not args.allow_create_foundation:
        refs = cfg.get("references", {})
        require(isinstance(refs, dict), "S04_CUSTOMER_REFERENCES")
        network = refs.get("network", {})
        require(isinstance(network, dict), "S04_CUSTOMER_NETWORK_REFERENCE")
        missing = [
            f"references.network.{field}"
            for field in ("vpc_id", "subnet_id")
            if not network.get(field)
        ]
        if not refs.get("session_store_id"):
            missing.append("references.session_store_id")
        if missing:
            print(
                json.dumps(
                    {
                        "schema_version": 1,
                        "status": "blocked",
                        "code": "S04_FOUNDATION_INPUTS_REQUIRED",
                        "missing_inputs": missing,
                        "hint": "Supply existing resources, use --mode plan to preview, or use "
                        "--allow-create-foundation with a deployment scope that covers creation.",
                    }
                )
            )
            return 2
    directory = private_directory(args.run_dir)
    shared = setup.setup()
    try:
        env = setup.environment()
        cfg = identify_config(cfg, args.account_id, shared, env, region=args.region)
    except (setup.SetupBlocked, shared.Blocked) as exc:
        raise Blocked(str(exc)) from None
    validate(cfg)
    resolved_config = directory / "account-bound-config.json"
    require(not resolved_config.is_symlink(), "S04_CONFIG_SYMLINK")
    if resolved_config.exists():
        require(read_private(resolved_config) == cfg, "S04_CUSTOMER_INPUT_CHANGED")
    else:
        write_json(resolved_config, cfg)
    args.config = resolved_config
    if args.provider_bin:
        provider, sha = resolve_provider(args, directory, Path(sys.executable), {})
    try:
        args.terraform = setup.terraform(
            directory, args.terraform, maximum_version=(1, 12)
        )
    except setup.SetupBlocked as exc:
        raise Blocked(str(exc)) from None
    setup_env = setup.setup().tool_environment(env)
    runner = directory / "runner"
    require(not runner.is_symlink(), "S04_RUNNER_SYMLINK")
    python = runner / "bin/python"
    marker = runner / "requirements.sha256"
    checksum = setup.setup().requirements_checksum(DELIVERY)
    if not python.exists():
        result = subprocess.run(
            [sys.executable, "-m", "venv", str(runner)], env=setup_env
        )
        require(result.returncode == 0, "S04_VENV_FAILED")
    if not marker.exists() or marker.read_text() != checksum:
        print('{"schema_version":1,"event":"installing_dependencies"}', flush=True)
        result = subprocess.run(
            [
                str(python),
                "-m",
                "pip",
                "install",
                "-r",
                str(DELIVERY / "requirements-delivery.txt"),
            ],
            env=setup_env,
        )
        require(result.returncode == 0, "S04_DEPENDENCIES_FAILED")
        marker.write_text(checksum)
    env["PATH"] = str(python.parent) + os.pathsep + env.get("PATH", "")
    if args.login == "browser-auto" and args.mode != "destroy":
        # Playwright's bundled Chromium works on a fresh customer machine without Chrome.
        channel = env.setdefault("S04_LOGIN_BROWSER_CHANNEL", "chromium")
        if channel == "chromium":
            print('{"schema_version":1,"event":"preparing_login_browser"}', flush=True)
            result = subprocess.run(
                [str(python), "-m", "playwright", "install", "chromium"],
                env=setup.setup().tool_environment(env),
                capture_output=True,
            )
            require(result.returncode == 0, "S04_BROWSER_INSTALL_FAILED")
    if not args.provider_bin:
        provider, sha = resolve_provider(args, directory, python, env)
    command = [
        str(python),
        str(DELIVERY / "delivery.py"),
        "--config",
        str(args.config.resolve()),
        "--run-dir",
        str(directory),
        "--provider-bin",
        str(provider),
        "--provider-sha256",
        sha,
        "--terraform",
        args.terraform,
        "--mode",
        args.mode,
    ]
    command += ["--login", args.login]
    if args.create_image_repository:
        command += ["--create-image-repository"]
    if args.plan_approval:
        command += ["--plan-approval", args.plan_approval]
    if args.targets:
        command += ["--targets", str(args.targets)]
    command += [
        flag
        for flag, on in (
            ("--yes", args.yes),
            ("--include-dependencies", args.include_dependencies),
        )
        if on and args.mode == "destroy"
    ]
    return subprocess.run(command, env=env).returncode


if __name__ == "__main__":
    from delivery import Blocked

    try:
        raise SystemExit(main())
    except (Blocked, OSError, ValueError) as exc:
        code = str(exc) if isinstance(exc, Blocked) else "S04_LOCAL_SETUP_FAILED"
        print(
            json.dumps({"schema_version": 1, "status": "blocked", "code": code}),
            flush=True,
        )
        raise SystemExit(2)
