"""The executable engine sources shared by delivery archives and plan bindings."""

from pathlib import Path


def engine_sources(repo: Path) -> list[Path]:
    root = repo / "engine"
    return sorted(
        path
        for path in root.rglob("*.py")
        if path.is_file()
        and not {"tests", "__pycache__"}.intersection(path.relative_to(root).parts)
    )
