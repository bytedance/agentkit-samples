"""Read-only cloud build preparation and S04 image receipt verification."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "runtime"
spec = importlib.util.spec_from_file_location(
    "s04_cloud_publisher", ROOT / "terraform/hosted-runtime/publish_image.py"
)
publisher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(publisher)


def prepare(cloud, cfg, directory, env):
    from engine.build.cloud_build import discover_dependencies, install
    from engine.build import runtime_wheels as wheels
    from delivery import Blocked

    tools = directory / "agentkit-tools"
    try:
        wheels.prepare(RUNTIME / wheels.MANIFEST, tools / "runtime-wheels")
    except wheels.WheelError as exc:
        raise Blocked(f"S04_{exc}") from None
    if cfg.get("schema_version") == 2:
        refs = customer_dependencies(cloud, cfg, directory, env)
    else:
        refs = discover_dependencies(cloud.api, cfg["region"], env)
    binary = install(tools)
    inputs = dict(
        refs,
        tools=str(tools),
        receipt=str(directory / "image-receipt.json"),
        account_id=cfg["expected_account_id"],
        delivery_run=cfg.get("name", cfg.get("foundation", {}).get("name")),
    )
    return inputs, binary


def customer_dependencies(cloud, cfg, directory, env):
    """Freeze the verified CP parents; only the build bucket may be absent."""
    from engine.provision.build_dependencies import inventory
    from engine.build.cloud_build import BuildBlocked
    from engine.errors import Blocked as SharedBlocked
    from delivery import Blocked, require, read_private, write_json

    path = directory / "build-selection.json"
    require(not path.is_symlink(), "S04_BUILD_SELECTION_SYMLINK")
    previous = read_private(path) if path.exists() else None
    require(
        previous is None or previous.get("config") == cfg,
        "S04_BUILD_SELECTION_INPUT_CHANGED",
    )
    selected = previous["references"] if previous else {}
    try:
        refs = inventory(
            cloud.api,
            cfg["region"],
            env,
            bucket=selected.get("tos_bucket"),
            workspace_id=selected.get("cp_workspace_id"),
            pipeline_id=selected.get("cp_pipeline_id"),
        )
        if previous:
            require(
                refs == {k: selected[k] for k in refs},
                "S04_CLOUD_BUILD_REFERENCE_CHANGED",
            )
        require(
            all(
                isinstance(refs.get(k), str) and refs[k].strip()
                for k in ("cp_workspace_id", "cp_pipeline_id")
            ),
            "S04_BUILD_CP_REFERENCES_REQUIRED",
        )
    except (BuildBlocked, SharedBlocked) as exc:
        raise Blocked(str(exc)) from None
    # Preserve the input shape of historical runs that already referenced both parents.
    refs["user_id"] = "0"
    if previous:
        require(refs == selected, "S04_BUILD_EXECUTION_USER_CHANGED")
    else:
        write_json(path, {"schema_version": 1, "config": cfg, "references": refs})
    return refs


def binding_paths(binary):
    return [
        Path(__file__).resolve(),
        binary,
        ROOT / "terraform/hosted-runtime/publish_image.py",
        ROOT.parents[1] / "engine/build/cloud_image.py",
        ROOT.parents[1] / "engine/build/runtime_wheels.py",
        ROOT.parents[1] / "modules/cloud-pipeline.yaml",
        ROOT.parents[1] / "modules/cloud-pipeline-parameters.json",
        ROOT.parents[1] / "engine/build/cloud_build.py",
        ROOT.parents[1] / "engine/provision/build_dependencies.py",
        ROOT.parents[1] / "engine/provision/discovery.py",
    ]


def image(repository, directory, receipt=None):
    fingerprint = publisher.fingerprint(RUNTIME)
    result = publisher.resolved(
        {
            "receipt": str(receipt or directory / "image-receipt.json"),
            "fingerprint": fingerprint,
            "tag": repository + ":s04-" + fingerprint[:24],
        }
    )
    return fingerprint, result["tag"], result["image"].rsplit("@", 1)[1]
