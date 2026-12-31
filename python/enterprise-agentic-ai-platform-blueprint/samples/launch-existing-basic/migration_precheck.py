#!/usr/bin/env python3
"""S02 offline migration precheck: list every refusal at once, never print a secret value.

Only the two framework-independent classes of REPO_PLAN section 12.3 are checked:
plaintext secrets in the migrated source, artifacts and configuration, and an unclear
entry. The framework scope is confirmed in docs/s02-framework-support.json,
but the two framework-dependent classes are not implemented yet. The check reports and
blocks; it never rewrites customer files.

Standard library plus ``engine.verify.report.find_secrets`` (the repository's own secret
patterns), so it runs before credentials, the private runner or Terraform exist.

Exit codes: 0 no refusal; 2 refusals or an invalid source (the entries' blocked code).
"""

import argparse
import ast
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys

ROOT = Path(__file__).resolve().parent
sys.path.insert(1, str(ROOT.parents[1]))  # repository root: shared `engine` package
from engine.verify.report import find_secrets  # noqa: E402

SCHEMA_VERSION = 1
REFUSED = "S02_MIGRATION_PRECHECK_REFUSED"
SOURCE_INVALID = "S02_MIGRATION_SOURCE_INVALID"
SECRET_REFUSAL = "S02_MIGRATION_PLAINTEXT_SECRET"
ENTRY_NOT_FOUND = "S02_MIGRATION_ENTRY_NOT_FOUND"
ENTRY_AMBIGUOUS = "S02_MIGRATION_ENTRY_AMBIGUOUS"
ENTRY_HINT = "显式提供入口参数 --entry <源码内相对路径>（Dockerfile 或启动文件）"
ALTERNATIVES = {
    SECRET_REFUSAL: (
        "删除明文值，改用托管凭据引用（F04 托管凭据），或由私有执行环境注入进程环境变量；"
        "秘密不得留在源码、镜像或配置中"
    ),
    ENTRY_NOT_FOUND: ENTRY_HINT,
    ENTRY_AMBIGUOUS: ENTRY_HINT + "，从 candidates 中选定一个",
}
NOT_CHECKED = (
    "依赖原平台托管的检索、联网或代码执行工具：框架范围已确认，但该类拒绝规则尚未实现",
    "需要人工暂停审批的节点：框架范围已确认，但该类拒绝规则尚未实现",
    "远端镜像：只检查本机目录；带摘要的镜像须先解包到本机目录",
    "skipped 中的文件未扫描，须人工复核",
)
SKIP_DIRECTORIES = {".git", "__pycache__", ".venv", "venv", "node_modules"}
MAX_FILE_BYTES = 1024 * 1024
# One `key = value` / `key: value` per line: .env, YAML, JSON, INI/TOML, Dockerfile ENV, shell, JS.
KEY_VALUE = re.compile(
    r"""^\s*(?:-\s+)?(?:(?:export|ENV|ARG|const|let|var)\s+)?["']?([A-Za-z_][A-Za-z0-9_.-]*)["']?"""
    r"""\s*[:=]\s*(\S.*?)\s*[,;]?\s*$"""
)
QUOTED = re.compile(r"""(["'])(.*?)\1""")
# Environment interpolation or a documented placeholder, not a value.
REFERENCE = re.compile(r"\$\{?[A-Za-z_][A-Za-z0-9_]*\}?|<[^<>]*>")
# Unquoted code such as `process.env.API_KEY` or `os.environ["X"]`.
EXPRESSION = re.compile(
    r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+|.*[(\[].*"
)
DOCKER_START = re.compile(r"(?i)^\s*(CMD|ENTRYPOINT)\b")
DEFAULT_GETTERS = {"getenv", "get", "setdefault"}


def is_dockerfile(name):
    return (
        name in ("Dockerfile", "Containerfile")
        or name.startswith("Dockerfile.")
        or name.endswith(".Dockerfile")
    )


def is_test(path):
    name = path.name
    return (
        name.startswith("test_")
        or name.endswith("_test.py")
        or name == "conftest.py"
        or any(part in ("test", "tests") for part in path.parts[:-1])
    )


def inventory(source):
    """Regular text files under ``source``; everything not scanned is listed, never dropped."""
    files, skipped = {}, []
    for directory, names, filenames in os.walk(source):
        here = Path(directory)
        for name in sorted(names):
            path = here / name
            if path.is_symlink() or name in SKIP_DIRECTORIES:
                skipped.append(
                    {
                        "path": path.relative_to(source).as_posix(),
                        "reason": "symlink"
                        if path.is_symlink()
                        else "excluded-directory",
                    }
                )
        names[:] = sorted(
            n
            for n in names
            if n not in SKIP_DIRECTORIES and not (here / n).is_symlink()
        )
        for name in sorted(filenames):
            path, relative = here / name, (here / name).relative_to(source).as_posix()
            if path.is_symlink() or not path.is_file():
                skipped.append(
                    {
                        "path": relative,
                        "reason": "symlink" if path.is_symlink() else "not-regular",
                    }
                )
                continue
            try:
                if path.stat().st_size > MAX_FILE_BYTES:
                    skipped.append({"path": relative, "reason": "too-large"})
                    continue
                raw = path.read_bytes()
            except OSError:
                skipped.append({"path": relative, "reason": "unreadable"})
                continue
            if b"\0" in raw:
                skipped.append({"path": relative, "reason": "binary"})
                continue
            try:
                files[relative] = raw.decode("utf-8")
            except UnicodeDecodeError:
                skipped.append({"path": relative, "reason": "binary"})
    return files, sorted(skipped, key=lambda row: row["path"])


def rules(value, key=None):
    """Rule names from the repository patterns; the value itself is never returned."""
    found = {rule for _, rule in find_secrets(value if key is None else {key: value})}
    if key is not None and re.search(r"\s", value):
        found.discard(
            "secret-field"
        )  # prose under a secret-like name, e.g. a description
    return found


def python_findings(text):
    """(line, rules) for literal strings, and literals bound to secret-like names."""
    tree = ast.parse(text)
    found = []

    def literal(node):
        return isinstance(node, ast.Constant) and isinstance(node.value, str)

    def bound(name, node):
        if isinstance(name, str) and literal(node):
            found.append((node.lineno, rules(node.value, name)))

    def target_name(node):
        if isinstance(node, ast.Name):
            return node.id
        if isinstance(node, ast.Attribute):
            return node.attr
        if isinstance(node, ast.Subscript) and literal(node.slice):
            return node.slice.value
        return None

    for node in ast.walk(tree):
        if literal(node):
            found.append((node.lineno, rules(node.value)))
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                bound(target_name(target), node.value)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            bound(target_name(node.target), node.value)
        elif isinstance(node, ast.keyword):
            bound(node.arg, node.value)
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if key is not None and literal(key):
                    bound(key.value, value)
        elif (
            isinstance(node, ast.Call)
            and len(node.args) >= 2
            and literal(node.args[0])
            and target_name(node.func) in DEFAULT_GETTERS
        ):
            bound(
                node.args[0].value, node.args[1]
            )  # os.getenv("API_KEY", "<literal default>")
    return found


def text_findings(text):
    found = []
    for number, line in enumerate(text.splitlines(), 1):
        hits = rules(line)
        pair = KEY_VALUE.match(line)
        if pair:
            key, value = pair.groups()
            quoted = QUOTED.match(value)
            value = quoted.group(2) if quoted else re.split(r"\s+#", value)[0]
            if REFERENCE.fullmatch(value) or (
                not quoted and EXPRESSION.fullmatch(value)
            ):
                hits.discard("assignment")
            elif value:
                hits |= rules(value, key)
        found.append((number, hits))
    return found


def secret_refusals(files):
    refusals = []
    for relative, text in sorted(files.items()):
        try:
            found = (
                python_findings(text)
                if relative.endswith(".py")
                else text_findings(text)
            )
        except (SyntaxError, ValueError):
            found = text_findings(text)
        lines = {}
        for number, hits in found:
            lines.setdefault(number, set()).update(hits)
        refusals.extend(
            {
                "code": SECRET_REFUSAL,
                "path": relative,
                "line": number,
                "patterns": sorted(hits),
                "alternative": ALTERNATIVES[SECRET_REFUSAL],
            }
            for number, hits in sorted(lines.items())
            if hits
        )
    return refusals


def docker_start_line(text):
    lines = [
        number
        for number, line in enumerate(text.splitlines(), 1)
        if DOCKER_START.match(line)
    ]
    return lines[-1] if lines else None


def python_main(text):
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return None
    for node in tree.body:
        if (
            isinstance(node, ast.If)
            and isinstance(node.test, ast.Compare)
            and len(node.test.comparators) == 1
        ):
            sides = (node.test.left, node.test.comparators[0])
            names = {side.id for side in sides if isinstance(side, ast.Name)}
            values = {side.value for side in sides if isinstance(side, ast.Constant)}
            if names == {"__name__"} and values == {"__main__"}:
                return node.lineno
    return None


def refuse(code, **detail):
    return dict(code=code, **detail, alternative=ALTERNATIVES[code])


def resolve_entry(files, explicit):
    """Return (entry, refusal); exactly one of them is None."""
    if explicit is not None:
        path = PurePosixPath(explicit)
        if path.is_absolute() or ".." in path.parts or path.as_posix() not in files:
            return None, refuse(
                ENTRY_NOT_FOUND, reason="explicit-entry-missing", path=explicit
            )
        relative = path.as_posix()
        if is_dockerfile(path.name):
            line = docker_start_line(files[relative])
            if line is None:
                return None, refuse(
                    ENTRY_NOT_FOUND, reason="dockerfile-without-cmd", path=relative
                )
            return {
                "path": relative,
                "kind": "dockerfile",
                "line": line,
                "selected_by": "explicit",
            }, None
        return {"path": relative, "kind": "file", "selected_by": "explicit"}, None
    dockerfiles = sorted(p for p in files if is_dockerfile(PurePosixPath(p).name))
    if len(dockerfiles) > 1:
        return None, refuse(
            ENTRY_AMBIGUOUS, reason="multiple-dockerfiles", candidates=dockerfiles
        )
    if dockerfiles:
        line = docker_start_line(files[dockerfiles[0]])
        if (
            line is None
        ):  # Startup is inherited from the base image and cannot be read offline.
            return None, refuse(
                ENTRY_NOT_FOUND, reason="dockerfile-without-cmd", path=dockerfiles[0]
            )
        return {
            "path": dockerfiles[0],
            "kind": "dockerfile",
            "line": line,
            "selected_by": "discovered",
        }, None
    mains = {}
    for relative, text in sorted(files.items()):
        if relative.endswith(".py") and not is_test(PurePosixPath(relative)):
            line = python_main(text)
            if line is not None:
                mains[relative] = line
    if len(mains) > 1:
        return None, refuse(
            ENTRY_AMBIGUOUS, reason="multiple-python-mains", candidates=sorted(mains)
        )
    if not mains:
        return None, refuse(ENTRY_NOT_FOUND, reason="no-candidate")
    ((relative, line),) = mains.items()
    return {
        "path": relative,
        "kind": "python-main",
        "line": line,
        "selected_by": "discovered",
    }, None


def precheck(source, entry=None):
    source = Path(source)
    base = {"schema_version": SCHEMA_VERSION, "kind": "s02-migration-precheck"}
    if source.is_symlink() or not source.is_dir():
        return dict(
            base, status="blocked", code=SOURCE_INVALID, exit_code=2, refusals=[]
        )
    files, skipped = inventory(source)
    selected, entry_refusal = resolve_entry(files, entry)
    refusals = ([entry_refusal] if entry_refusal else []) + secret_refusals(files)
    return dict(
        base,
        status="blocked" if refusals else "passed",
        code=REFUSED if refusals else None,
        exit_code=2 if refusals else 0,
        entry=selected,
        refusals=refusals,
        scanned_files=len(files),
        skipped=skipped,
        not_checked=list(NOT_CHECKED),
    )


def run(source, entry=None):
    """Print the report and return its exit code; shared by this CLI and S02 ``--mode preflight``."""
    report = precheck(source, entry)
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    return report["exit_code"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--source",
        type=Path,
        required=True,
        help="local source, build context or unpacked artifact directory",
    )
    parser.add_argument(
        "--entry", help="explicit entry path inside --source (Dockerfile or start file)"
    )
    args = parser.parse_args(argv)
    return run(args.source, args.entry)


if __name__ == "__main__":
    raise SystemExit(main())
