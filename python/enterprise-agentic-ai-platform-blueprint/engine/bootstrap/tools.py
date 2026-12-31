"""Local customer tooling: pinned Terraform download and designated Provider checks."""

import hashlib
from http.client import HTTPException
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time
from urllib.request import urlopen
import zipfile

from engine.bootstrap import setup as customer_setup

REPO = Path(__file__).resolve().parents[2]
# Source: https://releases.hashicorp.com/terraform/1.11.4/terraform_1.11.4_SHA256SUMS
TERRAFORM_HASHES = {
    "darwin_amd64": "a56d5002b9f7647291faccc3dd1a70350e60fb61e4c45037629508b8fdc2575b",
    "darwin_arm64": "867e0808fa971217043e25b7a792b10720c79b1546f8a68479b74f138be73e18",
    "linux_amd64": "1ce994251c00281d6845f0f268637ba50c0005657eb3cf096b92f753b42ef4dc",
}


class SetupBlocked(Exception):
    pass


def setup():
    return customer_setup


def environment(source=None):
    module = setup()
    try:
        return module.environment(source)
    except module.Blocked as exc:
        raise SetupBlocked(str(exc)) from None


def identify_target(args, env):
    module = setup()
    try:
        module.identify_target(args, env)
    except module.Blocked as exc:
        raise SetupBlocked(str(exc)) from None


def require(condition, code):
    if not condition:
        raise SetupBlocked(code)


def provider_release():
    try:
        from engine.bootstrap import provider_package as module
    except Exception as exc:
        if type(exc).__name__ != "SetupBlocked":
            raise
        raise SetupBlocked(str(exc)) from None
    return module


try:
    PROVIDER_RELEASE = provider_release()
except SetupBlocked as exc:
    # This module bootstraps every customer CLI during its import.
    print(json.dumps({"schema_version": 1, "status": "blocked", "code": str(exc)}))
    sys.exit(2)
# Keep the public compatibility view; no platform digest is maintained here.
PROVIDER_HASHES = PROVIDER_RELEASE.HASHES


def host(system=None, machine=None):
    system, machine = system or platform.system(), machine or platform.machine()
    arch = {
        "x86_64": "amd64",
        "AMD64": "amd64",
        "arm64": "arm64",
        "aarch64": "arm64",
    }.get(machine)
    target = system.lower() + "_" + str(arch)
    require(target in TERRAFORM_HASHES, "HOST_PLATFORM_UNSUPPORTED")
    return target


def provider(package, *, system=None, machine=None):
    target = host(system, machine)
    require(target in PROVIDER_HASHES, "PROVIDER_PLATFORM_UNSUPPORTED")
    binary = package / target / PROVIDER_RELEASE.BINARY
    checksum = PROVIDER_HASHES[target]
    require(
        binary.is_file()
        and os.access(binary, os.X_OK)
        and hashlib.sha256(binary.read_bytes()).hexdigest() == checksum,
        "PROVIDER_BINARY_OR_SHA256",
    )
    return binary.resolve(), checksum


def model_candidate_hashes():
    """Legacy bundle API, bound to the same release as downloaded Providers."""
    return {"schema_version": 1, "maturity": "candidate", **PROVIDER_HASHES}


def bundled_model_provider():
    if PROVIDER_RELEASE.RELEASE.get("distribution") == "terraform-registry":
        return None
    binary = REPO / "tools/model-provider" / host() / "terraform-provider-volcenginecc"
    require(not binary.is_symlink(), "MODEL_PROVIDER_BINARY_SYMLINK")
    if not binary.exists():
        return None
    sha = model_candidate_hashes()[host()]
    verify_designated_provider(binary, sha, allow_model_candidate=True)
    return binary, sha


def verify_designated_provider(binary, sha, *, allow_model_candidate=False):
    """Local overrides must be byte-identical to the designated host release."""
    binary = Path(binary)
    require(
        sha == PROVIDER_HASHES[host()]
        or (
            PROVIDER_RELEASE.RELEASE.get("distribution") != "terraform-registry"
            and allow_model_candidate
            and sha == model_candidate_hashes()[host()]
        ),
        "PROVIDER_DESIGNATED_RELEASE_REQUIRED",
    )
    require(
        not binary.is_symlink()
        and binary.is_file()
        and os.access(binary, os.X_OK)
        and hashlib.sha256(binary.read_bytes()).hexdigest() == sha,
        "PROVIDER_BINARY_OR_SHA256",
    )


def terraform(directory, explicit=None, *, maximum_version=(2, 0)):
    if explicit:
        return explicit
    installed = shutil.which("terraform")
    if installed:
        try:
            result = subprocess.run(
                [installed, "version", "-json"],
                capture_output=True,
                timeout=20,
                env=customer_setup.tool_environment(os.environ),
            )
            version = json.loads(result.stdout).get("terraform_version", "")
            if (
                result.returncode == 0
                and re.fullmatch(r"\d+\.\d+\.\d+", version)
                and (1, 11) <= tuple(map(int, version.split(".")[:2])) < maximum_version
            ):
                return installed
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
    target = host()
    tools = directory / "tools"
    require(not tools.is_symlink(), "TOOLS_DIRECTORY_SYMLINK")
    tools.mkdir(exist_ok=True)
    binary, archive = tools / "terraform", tools / "terraform.zip"
    require(not binary.is_symlink() and not archive.is_symlink(), "TOOLS_FILE_SYMLINK")
    if binary.exists():
        require(archive.is_file(), "TERRAFORM_ARCHIVE_MISSING")
        raw = archive.read_bytes()
    else:
        url = f"https://releases.hashicorp.com/terraform/1.11.4/terraform_1.11.4_{target}.zip"
        last_error = None
        for attempt in range(3):
            try:
                with urlopen(url, timeout=120) as response:
                    raw = response.read(64 * 1024 * 1024 + 1)
                break
            except (OSError, HTTPException) as exc:
                last_error = exc
                if attempt < 2:
                    time.sleep(attempt + 1)
        else:
            raise last_error
        require(len(raw) <= 64 * 1024 * 1024, "TERRAFORM_DOWNLOAD_TOO_LARGE")
    require(
        hashlib.sha256(raw).hexdigest() == TERRAFORM_HASHES[target],
        "TERRAFORM_DOWNLOAD_CHECKSUM",
    )
    with zipfile.ZipFile(io.BytesIO(raw)) as bundle:
        content = bundle.read("terraform")
    if binary.exists():
        require(binary.read_bytes() == content, "TERRAFORM_BINARY_CHANGED")
    else:
        archive.write_bytes(raw)
        binary.write_bytes(content)
        binary.chmod(0o700)
    return str(binary)
