"""Prepare and install pinned additions to the Linux AMD64 Runtime base image."""

from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.request import HTTPRedirectHandler, build_opener

MANIFEST = "runtime-wheels.json"
INSTALLER = Path(__file__).resolve()
MIRROR = "https://mirrors.volces.com/pypi/packages/"
ARTIFACTS = "https://files.pythonhosted.org/packages/"
MAX_WHEEL = 32 * 1024 * 1024


class WheelError(RuntimeError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def entries(manifest):
    try:
        obj = json.loads(Path(manifest).read_text())
        rows = obj["wheels"]
        if (
            type(obj["schema_version"]) is not int
            or obj["schema_version"] != 1
            or obj["target"] != "linux/amd64-cp313"
            or not isinstance(rows, list)
            or not 1 <= len(rows) <= 100
        ):
            raise ValueError()
        names = set()
        for row in rows:
            name, url, size, digest = (
                row[k] for k in ("filename", "url", "bytes", "sha256")
            )
            if (
                not re.fullmatch(r"[A-Za-z0-9_.+-]+\.whl", name)
                or name.split("-", 1)[0] in names
                or type(size) is not int
                or not 0 < size <= MAX_WHEEL
                or not re.fullmatch(r"[0-9a-f]{64}", digest)
                or not any(
                    re.fullmatch(
                        re.escape(host)
                        + r"[0-9a-f]{2}/[0-9a-f]{2}/[0-9a-f]{60}/"
                        + re.escape(name),
                        url,
                    )
                    for host in (MIRROR, ARTIFACTS)
                )
            ):
                raise ValueError()
            names.add(name.split("-", 1)[0])
        return rows
    except (OSError, KeyError, TypeError, ValueError):
        raise WheelError("WHEEL_MANIFEST_INVALID") from None


def artifact_rows(manifest):
    return [row for row in entries(manifest) if row["url"].startswith(ARTIFACTS)]


def artifact_hashes(context):
    """Hash order must match the manifest order in the Terraform image fingerprint."""
    return [row["sha256"] for row in artifact_rows(Path(context) / MANIFEST)]


def verify_bytes(raw, row):
    if len(raw) != row["bytes"] or sha256(raw).hexdigest() != row["sha256"]:
        raise WheelError("WHEEL_ARTIFACT_CHECKSUM")


def verify_file(path, row):
    if path.is_symlink() or not path.is_file():
        raise WheelError("WHEEL_ARTIFACT_FILE_REQUIRED")
    with path.open("rb") as stream:
        raw = stream.read(row["bytes"] + 1)
    verify_bytes(raw, row)
    return raw


def archive_name(row):
    # AgentKit's source archive rejects paths longer than 100 bytes.
    return row["sha256"] + ".whl"


def prepare(manifest, cache):
    """Fetch only the explicit wheel artifacts; never resolve packages on the host."""
    cache = Path(cache)
    try:
        if cache.is_symlink() or cache.parent.is_symlink():
            raise WheelError("WHEEL_CACHE_PRIVATE_REQUIRED")
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = cache.stat()
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
        ):
            raise WheelError("WHEEL_CACHE_PRIVATE_REQUIRED")
        files = {}
        for row in artifact_rows(manifest):
            path = cache / row["filename"]
            if path.is_symlink() or path.exists():
                verify_file(path, row)
            else:
                with build_opener(NoRedirect).open(row["url"], timeout=60) as response:
                    raw = response.read(row["bytes"] + 1)
                verify_bytes(raw, row)
                with NamedTemporaryFile(dir=cache, delete=False) as stream:
                    temporary = Path(stream.name)
                    try:
                        stream.write(raw)
                        stream.close()
                        temporary.replace(path)
                    finally:
                        temporary.unlink(missing_ok=True)
            files["wheelhouse/" + archive_name(row)] = path
        return files
    except (OSError, ValueError):
        raise WheelError("WHEEL_ARTIFACT_UNAVAILABLE") from None


def install(manifest, wheelhouse):
    if not (
        sys.platform == "linux"
        and sys.version_info[:2] == (3, 13)
        and platform.machine() == "x86_64"
        and platform.python_implementation() == "CPython"
    ):
        raise WheelError("WHEEL_PLATFORM_MISMATCH")
    with (
        TemporaryDirectory(prefix="runtime-wheels-") as temp,
        NamedTemporaryFile(mode="w", encoding="utf-8") as lock,
    ):
        pins = []
        for row in entries(manifest):
            url = row["url"]
            if url.startswith(ARTIFACTS):
                packed = Path(wheelhouse).resolve() / archive_name(row)
                named = Path(temp) / row["filename"]
                named.write_bytes(verify_file(packed, row))
                url = named.as_uri()
            pins.append(f"{url} --hash=sha256:{row['sha256']}")
        lock.write("\n".join(pins) + "\n")
        lock.flush()
        env = {
            key: val for key, val in os.environ.items() if not key.startswith("PIP_")
        }
        env["PIP_CONFIG_FILE"] = os.devnull
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "--isolated",
                "install",
                "--disable-pip-version-check",
                "--no-cache-dir",
                "--no-index",
                "--no-deps",
                "--only-binary=:all:",
                "--require-hashes",
                "-r",
                lock.name,
            ],
            env=env,
            check=True,
        )


if __name__ == "__main__":
    try:
        install(*sys.argv[1:])
    except WheelError as exc:
        sys.exit(str(exc))
