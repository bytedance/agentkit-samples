"""Official artifact installation and the existing-State migration boundary."""

import json
import base64
import hashlib
import re
from pathlib import Path

from engine.errors import require
from engine.bootstrap import provider_package


# Registry providers reviewed for this repository. Relative module sources are independent.
APPROVED_SOURCES = frozenset(
    {
        "volcengine/volcenginecc",
        "volcengine/volcengine",
        "hashicorp/external",
        "cyrilgdn/postgresql",
    }
)
SOURCE = re.compile(r'(?:\bsource\s*=|"source"\s*:|\bprovider\s+)\s*"([^"]+)"')


def unapproved_provider_source(text, *, staged=False):
    for match in SOURCE.finditer(text):
        address = match[1]
        if address.startswith(("./", "../")) or "/" not in address:
            continue
        # installation_root expands relative module sources only in the private copy.
        if staged and address.startswith("/"):
            continue
        if address.removeprefix("registry.terraform.io/") not in APPROVED_SOURCES:
            return True
    return False


def require_supported_root(root, seen=None, *, schema=None):
    """Check templates against observed Schema, never a fixed capability list.

    Before init, only inspect the implementation boundary. Terraform init and
    validate load the designated plugin and check its actual resource/field
    surface. Callers with its Schema can obtain stable capability error codes.
    """
    root = Path(root).resolve()
    seen = set() if seen is None else seen
    if root in seen:
        return
    seen.add(root)
    texts = [path.read_text() for path in sorted(root.glob("*.tf"))]
    resources = None
    uses_volcenginecc = any(
        re.search(
            r'\b(?:resource|data)\s+"volcenginecc_|'
            r'\bprovider\s+"volcenginecc"|'
            r'\bsource\s*=\s*"volcengine/volcenginecc"',
            text,
        )
        for text in texts
    )
    if schema is not None and uses_volcenginecc:
        try:
            resources = schema["provider_schemas"][
                "registry.terraform.io/volcengine/volcenginecc"
            ]["resource_schemas"]
        except (KeyError, TypeError):
            require(False, "OFFICIAL_PROVIDER_SCHEMA_INVALID")
        require(isinstance(resources, dict), "OFFICIAL_PROVIDER_SCHEMA_INVALID")
    for text in texts:
        declared = set(re.findall(r'resource\s+"([^"]+)"', text))
        require(
            not unapproved_provider_source(text, staged=True),
            "OFFICIAL_PROVIDER_RESOURCE_UNAVAILABLE",
        )
        resource_bodies = re.findall(
            r'resource\s+"(volcenginecc_[^"]+)"\s+"[^"]+"\s*\{(.*?)(?=^\}|\Z)',
            text,
            re.M | re.S,
        )
        if resources is not None:
            require(
                all(
                    name in resources
                    for name in declared
                    if name.startswith("volcenginecc_")
                ),
                "OFFICIAL_PROVIDER_RESOURCE_UNAVAILABLE",
            )
            for name, body in resource_bodies:
                attributes = resources[name].get("block", {}).get("attributes", {})
                for field in re.findall(r"^\s*([a-z_]+_wo)\s*=", body, re.M):
                    require(
                        attributes.get(field, {}).get("write_only") is True,
                        "OFFICIAL_PROVIDER_WRITE_ONLY_UNAVAILABLE",
                    )
        # Local Terraform modules are checked before the first phase can write.
        for relative in re.findall(r'\bsource\s*=\s*"(\.\.?/[^"]+)"', text):
            require_supported_root(root / relative, seen, schema=schema)


def require_fresh_run(run):
    """Check provenance markers, never inspect or change State contents."""
    run = Path(run)
    require(not run.is_symlink(), "PROVIDER_DIRECTORY_SYMLINK")
    artifacts = list(run.rglob("*.tfstate"))
    if provider_package.RELEASE["distribution"] == "terraform-registry":
        artifacts.extend(run.rglob("*.tfplan"))
    for directory in {artifact.parent for artifact in artifacts}:
        marker = directory / "official-provider.json"
        require(
            not marker.is_symlink() and marker.is_file(),
            "OFFICIAL_PROVIDER_STATE_MIGRATION_REQUIRED",
        )
        try:
            record = json.loads(marker.read_text())
        except (OSError, ValueError):
            require(False, "OFFICIAL_PROVIDER_STATE_MIGRATION_REQUIRED")
        require(
            record == provider_package.release_binding(),
            "OFFICIAL_PROVIDER_STATE_MIGRATION_REQUIRED",
        )


def require_designated_binary(binary, checksum):
    """Normalize bootstrap failures for all internal delivery callers."""
    from engine.bootstrap.tools import SetupBlocked, verify_designated_provider

    try:
        verify_designated_provider(binary, checksum)
    except SetupBlocked as exc:
        require(False, str(exc))


def refresh_registry_lock(run, expected_hash=None):
    """Pin the unpacked, verified mirror package in a private Terraform root."""
    run = Path(run)
    require_fresh_run(run)
    path = run / ".terraform.lock.hcl"
    require(not path.is_symlink(), "PROVIDER_FILE_SYMLINK")
    if provider_package.RELEASE.get("distribution") != "terraform-registry":
        return
    if not path.exists() and not expected_hash:
        return
    text = path.read_text() if path.exists() else ""
    pattern = (
        r'(?m)^provider "registry\.terraform\.io/volcengine/volcenginecc" \{[^}]*\}\n?'
    )
    matches = list(re.finditer(pattern, text))
    require(len(matches) <= 1, "PROVIDER_LOCK_INVALID")
    # Built-in-only roots (for example delivery-image) must not pin a Provider
    # they do not declare: Terraform init -lockfile=readonly rejects the
    # unexpected dependency. Keep existing test fixtures without .tf unchanged.
    roots = list(run.glob("*.tf"))
    if roots and not any("volcenginecc" in root.read_text() for root in roots):
        if matches:
            require(
                not any(run.rglob("*.tfstate")),
                "OFFICIAL_PROVIDER_STATE_MIGRATION_REQUIRED",
            )
            require(not any(run.rglob("*.tfplan")), "PROVIDER_PLAN_RELEASE_CHANGED")
            path.write_text(re.sub(pattern, "", text))
        return
    if (not matches and not expected_hash) or (
        matches and expected_hash and json.dumps(expected_hash) in matches[0].group()
    ):
        return
    # A first lock for this root does not change an independent child lock.
    # require_fresh_run above already verified every child's release binding.
    artifacts = (
        run.glob if not path.exists() and not matches and expected_hash else run.rglob
    )
    require(
        not any(artifacts("*.tfstate")), "OFFICIAL_PROVIDER_STATE_MIGRATION_REQUIRED"
    )
    require(not any(artifacts("*.tfplan")), "PROVIDER_PLAN_RELEASE_CHANGED")
    replacement = ""
    if expected_hash:
        replacement = (
            'provider "registry.terraform.io/volcengine/volcenginecc" {\n'
            f'  version = "{provider_package.RELEASE["installationVersion"]}"\n'
            f'  constraints = "{provider_package.RELEASE["installationVersion"]}"\n'
            f"  hashes = [{json.dumps(expected_hash)}]\n}}\n"
        )
    path.write_text(
        re.sub(pattern, lambda _: replacement, text)
        if matches
        else text + "\n" + replacement
    )


def mirror_package_hash(checksum):
    name = (
        "terraform-provider-volcenginecc_v"
        + provider_package.RELEASE["installationVersion"]
    )
    return (
        "h1:"
        + base64.b64encode(
            hashlib.sha256((checksum + "  " + name + "\n").encode()).digest()
        ).decode()
    )


def installation_root(run, root, checksum, *, pin_volcenginecc=True):
    """Stage declarations privately, keeping original source paths."""
    run, root = Path(run).resolve(), Path(root).resolve()
    if provider_package.RELEASE.get("distribution") != "terraform-registry":
        return root
    require_fresh_run(run)
    package_hash = mirror_package_hash(checksum) if pin_volcenginecc else None
    if root.is_relative_to(run):
        refresh_registry_lock(root, package_hash)
        return root
    private = (
        run
        / "official-terraform-roots"
        / hashlib.sha256(str(root).encode()).hexdigest()[:16]
    )
    for path in (private, private.parent):
        require(not path.is_symlink(), "PROVIDER_DIRECTORY_SYMLINK")
    private.mkdir(mode=0o700, parents=True, exist_ok=True)
    sources = list(root.glob("*.tf"))
    require(
        sources and not list(root.glob("*.tf.json")),
        "PROVIDER_ROOT_STAGING_UNSUPPORTED",
    )
    for stale in private.glob("*.tf"):
        require(not stale.is_symlink(), "PROVIDER_FILE_SYMLINK")
        if stale.name not in {source.name for source in sources}:
            stale.unlink()
    for source in sources:
        dest = private / source.name
        require(
            not source.is_symlink() and not dest.is_symlink(), "PROVIDER_FILE_SYMLINK"
        )
        text = source.read_text()
        text = re.sub(
            r"\bpath\.(?:module|root)\b", lambda _: json.dumps(str(root)), text
        )
        text = re.sub(
            r'(\bsource\s*=\s*")(\.\.?/[^"]+)(")',
            lambda m: m[1] + str((root / m[2]).resolve()) + m[3],
            text,
        )
        dest.write_text(text)
    lock = root / ".terraform.lock.hcl"
    if lock.exists():
        require(
            not lock.is_symlink() and not (private / lock.name).is_symlink(),
            "PROVIDER_FILE_SYMLINK",
        )
        if not (private / lock.name).exists():
            (private / lock.name).write_bytes(lock.read_bytes())
    refresh_registry_lock(private, package_hash)
    return private


def explicit_provider_config(run, binary):
    """Keep the existing opt-in F02/F03 provider path after its digest check."""
    marker = run / "official-provider.json"
    require(
        not marker.exists() and not marker.is_symlink(),
        "OFFICIAL_PROVIDER_STATE_MIGRATION_REQUIRED",
    )
    plugins = run / "candidate"
    require(not plugins.is_symlink(), "PROVIDER_DIRECTORY_SYMLINK")
    plugins.mkdir(mode=0o700, exist_ok=True)
    plugin = plugins / "terraform-provider-volcenginecc"
    if plugin.is_symlink():
        require(plugin.resolve() == binary.resolve(), "PROVIDER_PATH_CHANGED_FOR_RUN")
    else:
        require(not plugin.exists(), "PROVIDER_OVERRIDE_ALREADY_EXISTS")
        plugin.symlink_to(binary.resolve())
    return (
        'provider_installation {\n dev_overrides {\n "volcengine/volcenginecc" = '
        + json.dumps(str(plugins.resolve()))
        + "\n }\n direct {}\n}\n"
    )


def installation_config(run, binary, checksum, *, pin_volcenginecc=True):
    """Use a filesystem mirror; init must never download the former Provider."""
    run, binary = Path(run), Path(binary)
    require_designated_binary(binary, checksum)
    release = provider_package.RELEASE
    if release.get("distribution") != "terraform-registry":
        return explicit_provider_config(run, binary)
    require_fresh_run(run)
    target = provider_package.host()
    mirror = run / "official-provider-mirror"
    directory = (
        mirror
        / "registry.terraform.io/volcengine/volcenginecc"
        / release["installationVersion"]
        / target
    )
    for path in (directory, *directory.parents):
        if path == run:
            break
        require(not path.is_symlink(), "PROVIDER_DIRECTORY_SYMLINK")
    require(not directory.is_symlink(), "PROVIDER_DIRECTORY_SYMLINK")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    plugin = directory / (
        "terraform-provider-volcenginecc_v" + release["installationVersion"]
    )
    require(
        not plugin.exists()
        or (plugin.is_symlink() and plugin.resolve() == binary.resolve()),
        "PROVIDER_PATH_CHANGED_FOR_RUN",
    )
    if not plugin.is_symlink():
        plugin.symlink_to(binary.resolve())
    # HashiCorp dirhash.Hash1 for this one-file, unpacked mirror package.
    refresh_registry_lock(
        run, mirror_package_hash(checksum) if pin_volcenginecc else None
    )
    marker = run / "official-provider.json"
    require(not marker.is_symlink(), "PROVIDER_FILE_SYMLINK")
    marker.write_text(json.dumps(provider_package.release_binding()) + "\n")
    marker.chmod(0o600)
    return (
        "provider_installation {\n filesystem_mirror {\n"
        + "  path = "
        + json.dumps(str(mirror.resolve()))
        + "\n"
        + '  include = ["volcengine/volcenginecc"]\n }\n'
        + ' direct { exclude = ["volcengine/volcenginecc"] }\n}\n'
    )
