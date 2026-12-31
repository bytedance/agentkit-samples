"""Install designated registry releases and verify pinned legacy artifacts."""

import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.request import urlopen
import zipfile

BUCKET = "agentkit-autotest"
REGION = "cn-beijing"
BINARY = "terraform-provider-volcenginecc"
BASE_URL = "https://agentkit-autotest.tos-cn-beijing.volces.com/"
REPO = Path(__file__).resolve().parents[2]
DEFAULT_MANIFEST_PATH = REPO / "docs/provider-release.json"
PINNED_SCENARIOS = frozenset(f"s{i:02}" for i in range(1, 8)) | {"f02", "f03", "f09"}
REGISTRY_PIN_SOURCE = Path(__file__).resolve()
REGISTRY_API = "https://registry.terraform.io/v1/providers/volcengine/volcenginecc"
PLATFORMS = ("darwin_amd64", "darwin_arm64", "linux_amd64")
# BEGIN REGISTRY PIN (scripts/sync-provider.py)
REGISTRY_VERSION = "0.0.84"
REGISTRY_MANIFEST_SHA256 = (
    "7eae506ee815ac10fe0eaedd60e52055f5b952bd237e6f9d1c64063672d6e6ef"
)
# Verified ZIP and executable SHA-256 digests, respectively.
REGISTRY_ARTIFACTS = {
    "darwin_amd64": (
        "cd0ee151a03dc0d3450cf07f636d8775c97f5a9a9be150f8a88b8ff09c829af2",
        "fd998442dd51f0babdcce712d87a64ade78ce153c73deecb1eb7d1401bd0794c",
    ),
    "darwin_arm64": (
        "cbbe894fbb769057c368befc8b252f064168e318ba346eebdf15b81d5f605c57",
        "dfaa85d288cea7a3d0fb5edae00d6824e01e649a2a19ca57da85b6797d829406",
    ),
    "linux_amd64": (
        "0d54ad7d3a171877a193e1d0a2d53740229a2ef0f57a99f8ae02186d914e616c",
        "48bbdb54b8b0eb9dff02422ae620b7eeb60fa1600c0580f1efa11a2ece7ad90d",
    ),
}
REGISTRY_LOCK_HASHES = (
    "h1:4eXz9ohwbNyZUbrH47UaJRMCHe8yVwvehhdZGOR0PwM=",
    "h1:Alb4wI++ds6c/zeuf/sEsbzOoFPOdDZIjTjyZHCxrIw=",
    "h1:OeJU1o4U7EgKfILf3dWMALL2+ObarAZPtocGe8+Y8bQ=",
    "zh:0d54ad7d3a171877a193e1d0a2d53740229a2ef0f57a99f8ae02186d914e616c",
    "zh:1070777f342e06d690f83538a706eecd25d68a21c725b039c2bfe56e966f0891",
    "zh:419352b8b785c6179179d1fb3f4a46300c3d46e25251a04eb02fcafdc155830b",
    "zh:54fb264b8378f756096af0ff5d75a4ede387c519c7541fd0a1ddc4fef9fb45bc",
    "zh:7bf98dd3c1754ebd5ddbbf68195891c87464222721909f88431f09dbda04734b",
    "zh:809df141fc354f85517397b897ddb5f70fea611102ad3830b66b4fab9109a579",
    "zh:8b61fa81cd86038ae4d2e46d3683d0a6c69a2d6841f5773ce18c6ba42d9ff420",
    "zh:ad97c0e318f496d9d2775955185c329372d9700020051528175f7708fe0b14bc",
    "zh:b9142f877adcecbccee24dd1dd8130e3045ee0527bfbf18c44b0d2069169ce84",
    "zh:c1191535145be94db8f2f594e8113600cca7e07a29e7381ea7df9d98751c0f6b",
    "zh:cbbe894fbb769057c368befc8b252f064168e318ba346eebdf15b81d5f605c57",
    "zh:cd0ee151a03dc0d3450cf07f636d8775c97f5a9a9be150f8a88b8ff09c829af2",
    "zh:f809ab383cca0a5f83072981c64208cbd7fa67e986a86ee02dd2c82333221e32",
    "zh:fe2f1ad065d15d2cd50afe814b9064b4a13fee8cc08b49ad223c382cfe0ab270",
)
# END REGISTRY PIN
REGISTRY_RELEASE = f"https://github.com/volcengine/terraform-provider-volcenginecc/releases/download/v{REGISTRY_VERSION}/"


def source_manifest():
    """Return the source bytes included in plan approval digests."""
    scenario = os.environ.get("AGENT_INFRA_SCENARIO")
    if scenario in PINNED_SCENARIOS:
        return REGISTRY_PIN_SOURCE
    return DEFAULT_MANIFEST_PATH


MANIFEST_PATH = source_manifest()


class SetupBlocked(Exception):
    pass


def require(condition, code):
    if not condition:
        raise SetupBlocked(code)


def registry_manifest(version, artifacts):
    """Produce the fixed manifest bytes used by package and run provenance."""
    release = {
        "apiVersion": "terraform-registry-provider-release/v1",
        "release": f"volcenginecc-{version}",
        "distribution": "terraform-registry",
        "terraformSource": "volcengine/volcenginecc",
        "upstreamVersion": version,
        "installationVersion": version,
        "packages": {
            target: {
                "key": f"{BINARY}_{version}_{target}.zip",
                "archiveSha256": archive_sha,
                "binarySha256": binary_sha,
            }
            for target, (archive_sha, binary_sha) in artifacts.items()
        },
    }
    raw = (json.dumps(release, indent=2) + "\n").encode()
    return release, raw


def read_registry_release():
    release, raw = registry_manifest(REGISTRY_VERSION, REGISTRY_ARTIFACTS)
    require(
        hashlib.sha256(raw).hexdigest() == REGISTRY_MANIFEST_SHA256,
        "PROVIDER_MANIFEST_PIN_MISMATCH",
    )
    return release, raw


def read_release(path=MANIFEST_PATH, *, require_published=True):
    """Read bootstrap or legacy pinned bytes without network access."""
    path = Path(path)
    if path == REGISTRY_PIN_SOURCE:
        return read_registry_release()
    require(not path.is_symlink(), "PROVIDER_MANIFEST_SYMLINK")
    try:

        def unique_pairs(pairs):
            obj = {}
            for key, value in pairs:
                require(key not in obj, "PROVIDER_MANIFEST_INVALID")
                obj[key] = value
            return obj

        raw = path.read_bytes()
        obj = json.loads(raw, object_pairs_hook=unique_pairs)
    except (OSError, ValueError):
        raise SetupBlocked("PROVIDER_MANIFEST_INVALID") from None
    if (
        isinstance(obj, dict)
        and obj.get("apiVersion") == "terraform-registry-provider-release/v1"
    ):
        require(
            hashlib.sha256(raw).hexdigest() == REGISTRY_MANIFEST_SHA256,
            "PROVIDER_MANIFEST_PIN_MISMATCH",
        )
        return obj, raw
    require(
        isinstance(obj, dict)
        and obj.get("apiVersion") == "unified-provider-release/v1"
        and obj.get("status")
        in (
            ("published-verified",)
            if require_published
            else ("candidate", "published-verified")
        ),
        "PROVIDER_MANIFEST_INVALID",
    )
    require(
        isinstance(obj.get("release"), str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", obj["release"])
        and isinstance(obj.get("upstreamVersion"), str)
        and re.fullmatch(r"\d+\.\d+\.\d+", obj["upstreamVersion"]),
        "PROVIDER_MANIFEST_INVALID",
    )
    require(
        isinstance(obj.get("sourceSnapshotSha256"), str)
        and re.fullmatch(r"[a-f0-9]{64}", obj["sourceSnapshotSha256"]),
        "PROVIDER_MANIFEST_INVALID",
    )
    candidates = obj.get("localCandidates", {})
    require(
        isinstance(candidates, dict)
        and set(candidates) <= {"s01", "s02", "s03", "s04", "s05", "s06"},
        "PROVIDER_MANIFEST_INVALID",
    )
    for values in candidates.values():
        require(
            isinstance(values, dict)
            and set(values) <= set(PLATFORMS)
            and all(
                isinstance(sha, str) and re.fullmatch(r"[a-f0-9]{64}", sha)
                for sha in values.values()
            ),
            "PROVIDER_MANIFEST_INVALID",
        )
    packages = obj.get("packages")
    require(
        isinstance(packages, dict) and set(packages) == set(PLATFORMS),
        "PROVIDER_MANIFEST_INVALID",
    )
    distribution = obj.get("distribution", "legacy-mutable")
    require(
        distribution in ("legacy-mutable", "content-addressed"),
        "PROVIDER_MANIFEST_INVALID",
    )
    for target, item in packages.items():
        require(
            isinstance(item, dict)
            and all(
                isinstance(item.get(name), str)
                and re.fullmatch(r"[a-f0-9]{64}", item[name])
                for name in ("archiveSha256", "binarySha256")
            ),
            "PROVIDER_MANIFEST_INVALID",
        )
        key = item.get("key")
        require(
            isinstance(key, str)
            and re.fullmatch(r"[A-Za-z0-9._/-]+", key)
            and all(part not in ("", ".", "..") for part in key.split("/"))
            and item.get("url") == BASE_URL + key,
            "PROVIDER_MANIFEST_INVALID",
        )
        expected = (
            f"provider/objects/sha256/{item['archiveSha256']}/{target}.zip"
            if distribution == "content-addressed"
            else f"terraform-provider-volcenginecc_{target}.zip"
        )
        require(key == expected, "PROVIDER_MANIFEST_OBJECT_IDENTITY")
    return obj, raw


def archive_binary(raw, *, registry=False, version=REGISTRY_VERSION):
    require(len(raw) <= 128 * 1024 * 1024, "PROVIDER_ARCHIVE_TOO_LARGE")
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        names = archive.namelist()
        entry = BINARY + f"_v{version}" if registry else BINARY
        companions = (
            {"README.md", "LICENSE", "CHANGELOG.md"}
            if registry
            else {"README.md", "LICENSE", "SHA256SUMS"}
        )
        require(
            len(names) == len(set(names))
            and entry in names
            and set(names) <= companions | {entry},
            "PROVIDER_ARCHIVE_MEMBERS",
        )
        require(
            archive.getinfo(entry).file_size <= 256 * 1024 * 1024,
            "PROVIDER_BINARY_TOO_LARGE",
        )
        return archive.read(entry)


def registry_archive(target, key, archive_sha):
    system, arch = target.split("_")
    metadata_url = f"{REGISTRY_API}/{REGISTRY_VERSION}/download/{system}/{arch}"
    try:
        with urlopen(metadata_url, timeout=30) as response:
            require(response.geturl() == metadata_url, "PROVIDER_REGISTRY_REDIRECT")
            metadata = json.loads(response.read(1024 * 1024))
        require(
            isinstance(metadata, dict)
            and (
                metadata.get("filename"),
                metadata.get("shasum"),
                metadata.get("download_url"),
            )
            == (key, archive_sha, REGISTRY_RELEASE + key),
            "PROVIDER_REGISTRY_METADATA_MISMATCH",
        )
        with urlopen(REGISTRY_RELEASE + key, timeout=60) as response:
            return response.read(128 * 1024 * 1024 + 1)
    except (HTTPError, URLError, TimeoutError, ValueError):
        raise SetupBlocked("PROVIDER_REGISTRY_DOWNLOAD_FAILED") from None


try:
    RELEASE, MANIFEST_BYTES = read_release()
except SetupBlocked as exc:
    if __name__ == "__main__":
        print(json.dumps({"status": "blocked", "code": str(exc)}))
        sys.exit(2)
    raise
# Compatibility view for existing consumers, derived exclusively from the manifest.
PACKAGES = {
    target: (item["key"], item["archiveSha256"], item["binarySha256"])
    for target, item in RELEASE["packages"].items()
}
HASHES = {target: item[2] for target, item in PACKAGES.items()}


def release_binding():
    return {
        "release": RELEASE["release"],
        "manifestSha256": hashlib.sha256(MANIFEST_BYTES).hexdigest(),
    }


def host(system=None, machine=None):
    arch = {
        "x86_64": "amd64",
        "AMD64": "amd64",
        "arm64": "arm64",
        "aarch64": "arm64",
    }.get(machine or platform.machine())
    target = (system or platform.system()).lower() + "_" + str(arch)
    require(target in PACKAGES, "PROVIDER_PLATFORM_UNSUPPORTED")
    return target


def client(env):
    require(
        env.get("VOLCENGINE_ACCESS_KEY") and env.get("VOLCENGINE_SECRET_KEY"),
        "TOS_CREDENTIALS_REQUIRED",
    )
    import tos

    return tos.TosClientV2(
        env["VOLCENGINE_ACCESS_KEY"],
        env["VOLCENGINE_SECRET_KEY"],
        "https://tos-cn-beijing.volces.com",
        REGION,
        security_token=env.get("VOLCENGINE_SESSION_TOKEN"),
        connection_time=10,
        socket_timeout=60,
    )


def download_release(directory, target, metadata, tos_client=None):
    """Keep new platform/version packages separate from legacy or other releases."""
    release = Path(directory) / f"provider-{target}-{metadata[2][:16]}"
    require(not release.is_symlink(), "PROVIDER_DIRECTORY_SYMLINK")
    release.mkdir(mode=0o700, exist_ok=True)
    require(
        release.stat().st_uid == os.getuid() and release.stat().st_mode & 0o077 == 0,
        "PROVIDER_DIRECTORY_PERMISSIONS",
    )
    return download(release, tos_client, metadata=metadata)


def download(directory, tos_client=None, *, metadata=None):
    if metadata is None:
        target = host()
        return download_release(directory, target, PACKAGES[target], tos_client)
    key, archive_sha, binary_sha = metadata
    registry_target = next(
        (
            target
            for target in PLATFORMS
            if key == f"{BINARY}_{REGISTRY_VERSION}_{target}.zip"
        ),
        None,
    )
    require(
        RELEASE.get("distribution") != "terraform-registry"
        or registry_target is not None,
        "PROVIDER_DESIGNATED_RELEASE_REQUIRED",
    )
    if registry_target is not None:
        designated, _ = read_registry_release()
        item = designated["packages"][registry_target]
        require(
            (archive_sha, binary_sha) == (item["archiveSha256"], item["binarySha256"])
            and tos_client is None,
            "PROVIDER_DESIGNATED_RELEASE_REQUIRED",
        )
    if registry_target is None:
        require(
            any(
                key
                in (
                    f"terraform-provider-volcenginecc_{target}.zip",
                    f"provider/objects/sha256/{archive_sha}/{target}.zip",
                )
                for target in PLATFORMS
            ),
            "PROVIDER_MANIFEST_OBJECT_IDENTITY",
        )
    tools = directory / "provider-package"
    require(not tools.is_symlink(), "PROVIDER_DIRECTORY_SYMLINK")
    tools.mkdir(mode=0o700, exist_ok=True)
    require(
        tools.stat().st_uid == os.getuid() and tools.stat().st_mode & 0o077 == 0,
        "PROVIDER_DIRECTORY_PERMISSIONS",
    )
    binary = tools / BINARY
    require(not binary.is_symlink(), "PROVIDER_FILE_SYMLINK")
    if binary.exists():
        require(
            binary.is_file()
            and os.access(binary, os.X_OK)
            and hashlib.sha256(binary.read_bytes()).hexdigest() == binary_sha,
            "PROVIDER_BINARY_CHECKSUM",
        )
        return binary, binary_sha
    if registry_target is not None:
        raw = registry_archive(registry_target, key, archive_sha)
    elif tos_client is None:
        try:
            url = BASE_URL + key
            with urlopen(url, timeout=60) as response:
                final = response.geturl()
                require(
                    not isinstance(final, str) or final == url,
                    "PROVIDER_BINARY_REDIRECT",
                )
                raw = response.read(128 * 1024 * 1024 + 1)
        except (HTTPError, URLError, TimeoutError):
            raise SetupBlocked("PROVIDER_HTTP_DOWNLOAD_FAILED") from None
    else:
        # Compatibility for callers explicitly using signed TOS reads.
        # SDK exceptions are never printed: their bodies may include signed request details.
        response = tos_client.get_object(BUCKET, key)
        raw = response.read(128 * 1024 * 1024 + 1)
    require(len(raw) <= 128 * 1024 * 1024, "PROVIDER_ARCHIVE_TOO_LARGE")
    require(hashlib.sha256(raw).hexdigest() == archive_sha, "PROVIDER_ARCHIVE_CHECKSUM")
    content = archive_binary(raw, registry=registry_target is not None)
    require(
        hashlib.sha256(content).hexdigest() == binary_sha, "PROVIDER_BINARY_CHECKSUM"
    )
    # Exclusive open prevents symlink replacement; never extract paths from the archive.
    with binary.open("xb") as stream:
        stream.write(content)
    binary.chmod(0o700)
    return binary, binary_sha


if __name__ == "__main__":
    os.umask(0o077)
    try:
        binary, sha = download(Path(sys.argv[1]))
        print(
            json.dumps(
                {
                    "binary": str(binary),
                    "sha256": sha,
                    "providerRelease": release_binding(),
                }
            )
        )
    except SetupBlocked as exc:
        print(json.dumps({"status": "blocked", "code": str(exc)}))
        sys.exit(2)
    except Exception:
        print(json.dumps({"status": "blocked", "code": "TOS_PROVIDER_DOWNLOAD_FAILED"}))
        sys.exit(2)
