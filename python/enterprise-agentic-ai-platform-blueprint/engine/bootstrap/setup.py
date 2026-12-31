"""Small shared customer bootstrap. No cloud writes and no secret logging."""

import os
from pathlib import Path
import stat
import shutil
import subprocess
import hashlib
import hmac
import json
import re
import sys

REPO = Path(__file__).resolve().parents[2]
CLOUD_KEYS = (
    "VOLCENGINE_ACCESS_KEY",
    "VOLCENGINE_SECRET_KEY",
    "VOLCENGINE_SESSION_TOKEN",
)
DEFAULT_REGION = "cn-beijing"


class Blocked(Exception):
    pass


def private_secret(path):
    path = Path(path)
    if path.is_symlink() or path.resolve().is_relative_to(REPO):
        raise Blocked("CREDENTIAL_FILE_PRIVATE_REQUIRED")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_mode & 0o077
                or info.st_size > 8192
            ):
                raise Blocked("CREDENTIAL_FILE_PRIVATE_REQUIRED")
            return stream.read(8193).decode().removesuffix("\n")
    except (OSError, UnicodeError):
        raise Blocked("CREDENTIAL_FILE_READ_FAILED") from None


def environment(source=None):
    env = {
        k: v
        for k, v in (os.environ if source is None else source).items()
        if not k.startswith("TF_")
        and k not in ("SDK_DEBUG", "PYTHONPATH", "PYTHONHOME")
    }
    for key in CLOUD_KEYS:
        reference = key + "_FILE"
        if key in env and reference in env:
            raise Blocked("CREDENTIAL_SOURCE_CONFLICT")
        if reference in env:
            env[key] = private_secret(env.pop(reference))
        if key == "VOLCENGINE_SESSION_TOKEN" and env.get(key) == "":
            env.pop(key)
        if key in env and (
            not env[key]
            or len(env[key]) > 8192
            or any(c in env[key] for c in "\x00\r\n")
        ):
            raise Blocked("CREDENTIAL_VALUE_INVALID")
    if not all(env.get(k) for k in CLOUD_KEYS[:2]):
        raise Blocked("CLOUD_CREDENTIALS_REQUIRED")
    return env


def tool_environment(env):
    """Dependency installers and browsers have no reason to receive service secrets."""
    return {
        k: v
        for k, v in env.items()
        if not k.startswith(
            (
                "VOLCENGINE_",
                "S01_",
                "S02_",
                "S03_",
                "S04_",
                "S05_",
                "S06_",
                "TF_",
                "FEISHU_",
                "USERPOOL_",
                "SALES_",
                "OIDC_",
                "ARK_",
                "AWS_",
                "MODEL_AGENT_",
                "OPENAI_",
                "ANTHROPIC_",
                "AZURE_OPENAI_",
            )
        )
        and k not in ("SDK_DEBUG", "PYTHONPATH", "PYTHONHOME")
    }


def identity_python(env):
    """Reuse an installed SDK or install the two pinned STS packages privately."""
    clean = tool_environment(env)
    try:
        probe = subprocess.run(
            [sys.executable, "-I", "-c", "import volcenginesdkcore, volcenginesdksts"],
            env=clean,
            capture_output=True,
            timeout=20,
        )
        if probe.returncode == 0:
            return Path(sys.executable)
        directory = Path.home() / ".local/share/agent-infra/account-identity"
        if directory.is_symlink() or directory.resolve().is_relative_to(REPO):
            raise Blocked("IDENTITY_DIRECTORY_PRIVATE_REQUIRED")
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077:
            raise Blocked("IDENTITY_DIRECTORY_PRIVATE_REQUIRED")
        runner = directory / "runner"
        marker = runner / "requirements.sha256"
        if runner.is_symlink() or marker.is_symlink():
            raise Blocked("IDENTITY_RUNNER_SYMLINK")
        python = runner / "bin/python"
        packages = ["volcenginesdk-core==5.0.59", "volcenginesdk-sts==5.0.59"]
        checksum = hashlib.sha256("\n".join(packages).encode()).hexdigest()
        if not python.exists():
            result = subprocess.run(
                [sys.executable, "-m", "venv", str(runner)],
                env=clean,
                capture_output=True,
                timeout=60,
            )
            if result.returncode:
                raise Blocked("IDENTITY_RUNNER_VENV_FAILED")
        if not marker.exists() or marker.read_text() != checksum:
            result = subprocess.run(
                [
                    str(python),
                    "-m",
                    "pip",
                    "install",
                    "--no-input",
                    "--disable-pip-version-check",
                    *packages,
                ],
                env=clean,
                capture_output=True,
                timeout=120,
            )
            if result.returncode:
                raise Blocked("IDENTITY_RUNNER_DEPENDENCIES_FAILED")
            marker.write_text(checksum)
        return python
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise Blocked("IDENTITY_TOOLING_FAILED") from None


def resolve_account(region, expected, env):
    """Identify the credential's account before choosing a run directory or a plan."""
    if not isinstance(region, str) or not re.fullmatch(
        r"[a-z]{2}-[a-z0-9]+(-[a-z0-9]+)*", region
    ):
        raise Blocked("REGION_FORMAT")
    if expected is not None and (
        not isinstance(expected, str) or not re.fullmatch(r"[0-9]{5,20}", expected)
    ):
        raise Blocked("ACCOUNT_ID_FORMAT")
    python = identity_python(env)
    try:
        result = subprocess.run(
            [
                str(python),
                "-I",
                str(Path(__file__).resolve()),
                "--identify-account",
                "--region",
                region,
            ],
            env=env,
            capture_output=True,
            timeout=30,
        )
        if result.returncode:
            raise Blocked("STS_ACCOUNT_FAILED")
        obj = json.loads(result.stdout)
        if (
            not isinstance(obj, dict)
            or obj.get("schema_version") != 1
            or not isinstance(obj.get("account_id"), str)
            or not re.fullmatch(r"[0-9]{5,20}", obj["account_id"])
        ):
            raise Blocked("STS_ACCOUNT_RESPONSE_INVALID")
        account = obj["account_id"]
        if expected is not None and not hmac.compare_digest(account, expected):
            raise Blocked("STS_ACCOUNT_MISMATCH")
        return account
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise Blocked("STS_ACCOUNT_FAILED") from None


def caller_account(region, env):
    """Read only GetCallerIdentity through the same SDK configuration as delivery."""
    import logging
    import volcenginesdkcore as core
    import volcenginesdksts as sts

    logging.disable(logging.CRITICAL)
    cfg = core.Configuration()
    cfg.region = region
    cfg.ak, cfg.sk, cfg.session_token = (env.get(key) for key in CLOUD_KEYS)
    cfg.debug, cfg.auto_retry = False, False
    result = sts.STSApi(core.ApiClient(cfg)).get_caller_identity(
        sts.GetCallerIdentityRequest(), _request_timeout=(5, 20)
    )
    account = getattr(result, "account_id", None)
    if type(account) not in (str, int) or not re.fullmatch(
        r"[0-9]{5,20}", str(account)
    ):
        raise Blocked("STS_ACCOUNT_RESPONSE_INVALID")
    return str(account)


def deployment_region(region=None, config_region=None):
    if region is not None and config_region is not None and region != config_region:
        raise Blocked("CONFIG_TARGET_MISMATCH")
    if region is not None:
        return region
    return DEFAULT_REGION if config_region is None else config_region


def identify_target(args, env):
    """Keep advanced profiles bound to their saved account while allowing no flag."""
    profile = {}
    if args.config:
        try:
            profile = json.loads(args.config.read_text())
            if not isinstance(profile, dict) or not isinstance(
                profile.get("terraform"), dict
            ):
                raise Blocked("CONFIG_TARGET_INVALID")
        except (OSError, ValueError):
            raise Blocked("CONFIG_TARGET_INVALID") from None
    config_account = profile.get("expected_account_id")
    if config_account is not None and args.account_id not in (None, config_account):
        raise Blocked("CONFIG_TARGET_MISMATCH")
    args.region = deployment_region(
        args.region, profile.get("terraform", {}).get("region")
    )
    expected = args.account_id if args.account_id is not None else config_account
    args.account_id = resolve_account(args.region, expected, env)


def engine(env):
    """Start only the existing selected local engine; never switch Docker contexts."""
    clean = tool_environment(env)
    host = env.get("DOCKER_HOST") if not env.get("DOCKER_CONTEXT") else None
    if host and not host.startswith("unix://"):
        raise Blocked("LOCAL_DOCKER_ENGINE_REQUIRED")
    try:
        if not host:
            selected = subprocess.run(
                [
                    "docker",
                    "context",
                    "inspect",
                    "--format",
                    "{{.Endpoints.docker.Host}}",
                ],
                env=clean,
                capture_output=True,
                timeout=20,
            )
            if selected.returncode:
                raise Blocked("DOCKER_CONTEXT_UNAVAILABLE")
            host = selected.stdout.decode().strip()
        if not host.startswith("unix://"):
            raise Blocked("LOCAL_DOCKER_ENGINE_REQUIRED")
        if (
            subprocess.run(
                ["docker", "info"], env=clean, capture_output=True, timeout=20
            ).returncode
            == 0
        ):
            return
        if "/.colima/default/docker.sock" in host and shutil.which(
            "colima", path=clean.get("PATH")
        ):
            command = [shutil.which("colima", path=clean.get("PATH")), "start"]
        elif (
            "/.docker/run/docker.sock" in host
            and Path("/Applications/Docker.app").is_dir()
        ):
            command = ["open", "-a", "Docker", "--args", "--unattended"]
        else:
            raise Blocked("DOCKER_ENGINE_START_REQUIRED")
        if subprocess.run(
            command, env=clean, capture_output=True, timeout=60
        ).returncode:
            raise Blocked("DOCKER_ENGINE_START_FAILED")
        # Colima waits for readiness; Desktop may still be starting, reported without applying.
        if subprocess.run(
            ["docker", "info"], env=clean, capture_output=True, timeout=20
        ).returncode:
            raise Blocked("DOCKER_ENGINE_NOT_READY")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise Blocked("DOCKER_TOOLING_UNAVAILABLE") from None


def requirements_checksum(case):
    paths = [case / "requirements-delivery.txt", REPO / "engine/requirements.txt"]
    if (case / "requirements.txt").is_file():
        paths.append(case / "requirements.txt")
    checksum = hashlib.sha256()
    for path in paths:
        raw = path.read_bytes()
        checksum.update(len(raw).to_bytes(8, "big"))
        checksum.update(raw)
    return checksum.hexdigest()


def runner(case, directory, env):
    python = directory / "runner/bin/python"
    marker = directory / "runner/requirements.sha256"
    if (directory / "runner").is_symlink() or marker.is_symlink():
        raise Blocked("RUNNER_SYMLINK")
    requirements = case / "requirements-delivery.txt"
    checksum = requirements_checksum(case)
    clean = tool_environment(env)
    if not python.exists():
        result = subprocess.run(
            [sys.executable, "-m", "venv", str(python.parents[1])],
            env=clean,
            capture_output=True,
        )
        if result.returncode:
            raise Blocked("RUNNER_VENV_FAILED")
    if not marker.exists() or marker.read_text() != checksum:
        command = [
            str(python),
            "-m",
            "pip",
            "install",
            "--no-input",
            "--disable-pip-version-check",
            "--retries",
            "1",
            "--timeout",
            "20",
            "-r",
            str(requirements),
        ]
        result = subprocess.run(command, env=clean, capture_output=True)
        log = result.stdout + result.stderr
        # A configured mirror can time out or omit a pinned public distribution.
        # Retry the same requirements once against PyPI, in this deploy process.
        unavailable = any(
            marker in log
            for marker in (
                b"ReadTimeoutError",
                b"ConnectTimeoutError",
                b"NewConnectionError",
                b"Temporary failure in name resolution",
                b"No matching distribution found",
            )
        )
        if result.returncode and unavailable:
            fallback = {k: v for k, v in clean.items() if not k.startswith("PIP_")}
            fallback["PIP_CONFIG_FILE"] = os.devnull
            result = subprocess.run(
                [*command, "--index-url", "https://pypi.org/simple"],
                env=fallback,
                capture_output=True,
            )
            log += b"\n--- same pinned requirements; official PyPI fallback ---\n"
            log += result.stdout + result.stderr
        (directory / "dependency-install.private.log").write_bytes(log)
        if result.returncode:
            raise Blocked("RUNNER_DEPENDENCIES_FAILED")
        marker.write_text(checksum)
    return python


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("--identify-account", action="store_true", required=True)
    parser.add_argument("--region", required=True)
    args = parser.parse_args()
    try:
        account = caller_account(args.region, environment())
        print(json.dumps({"schema_version": 1, "account_id": account}))
    except Exception:
        print(
            json.dumps(
                {"schema_version": 1, "status": "blocked", "code": "STS_ACCOUNT_FAILED"}
            )
        )
        raise SystemExit(2)
