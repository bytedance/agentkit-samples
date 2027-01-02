"""Read-only, offline readiness check for F01 and S01-S06 customer inputs.

``doctor`` only judges what is decidable on this machine: required inputs,
paired flags (``engine.bootstrap.inputs.pair_issues``, shared with the root entry),
whether secrets are injected (presence only), private file and directory
permissions, scope authorization structure and expiry, and local tools.
Without cloud credentials doctor is fully offline: anything that needs a cloud
read is reported as ``will_discover`` or ``unknown``. When AK/SK are present,
doctor additionally performs read-only cloud calls (STS GetCallerIdentity,
IAM attached-policy enumeration and the product quota center) to confirm the
credentials are valid, the caller has an attached policy, and the target
region has quota headroom for the scenario's created resources. Doctor never
runs Terraform and never writes files; a quota whose usage the platform does
not report is ``unknown`` and never blocks.

Secret values are never read into the report: environment variables are
tested for presence (and, as the scenario entries do, for empty or
multi-line values), ``*_FILE`` files are only ``stat``-ed.

Target regions are judged against the reviewed region support matrix
(``modules/region-support.json``): a region outside a subject's known
constraint is ``blocked`` with the scenario entry's own code; a region with
no confirmed real acceptance record is ``unknown``/``REGION_UNVALIDATED``
and never changes the overall result. A missing or malformed matrix blocks
every region decision (default deny).

Statuses per check: missing | blocked | will_create | will_discover |
unknown | satisfied. Overall: ready | needs-input | blocked. Optional inputs
that change only the approval path (for example the S01-S05 scope
authorization) are reported as ``satisfied`` notes and never change the
overall result.

Exit codes (``main``): 0 ready, 2 blocked, 3 needs-input, 64 usage error.
``2`` matches the existing scenario entries' ``blocked`` exit code.
"""

from __future__ import annotations

import argparse
import hashlib
from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import sys
import time

try:  # package import (python -m unittest from the repository root)
    from engine.bootstrap import inputs as catalog
except ImportError:  # pragma: no cover - direct script execution
    import inputs as catalog

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

SCHEMA_VERSION = 1
REPO = Path(__file__).resolve().parents[2]
STATUSES = (
    "missing",
    "blocked",
    "will_create",
    "will_discover",
    "unknown",
    "satisfied",
)
EXIT_CODES = {"ready": 0, "blocked": 2, "needs-input": 3}
USAGE_EXIT = 64

CLOUD_KEYS = (
    "VOLCENGINE_ACCESS_KEY",
    "VOLCENGINE_SECRET_KEY",
    "VOLCENGINE_SESSION_TOKEN",
)
SCOPE_ENV = "AGENT_INFRA_DEPLOYMENT_AUTHORIZATION"
SCOPE_FIELDS = {
    "schema_version",
    "environment",
    "expected_account_id",
    "region",
    "expires_at",
    "budget_cny",
    "max_model_tokens",
    "max_apply_attempts",
    "scopes",
}
DEFAULT_REGION = "cn-beijing"
REGION = re.compile(r"[a-z]{2}-[a-z0-9]+(-[a-z0-9]+)*")
# Ships in every scenario delivery package (scripts/package-delivery.py copies modules/*.json).
REGION_SUPPORT_NAME = "modules/region-support.json"
REGION_SUPPORT = REPO / REGION_SUPPORT_NAME
# Per-scenario read-only preflight inputs (quotas / IAM actions); missing file only skips cloud checks.
PREFLIGHT_REQUIREMENTS_NAME = "modules/preflight-requirements.json"
PREFLIGHT_REQUIREMENTS = REPO / PREFLIGHT_REQUIREMENTS_NAME
# Codes the scenario entries already return for a region outside their constraint.
REGION_BLOCK_CODES = {
    "s03": "S03_TARGET_INVALID",
    "s04": "S04_CUSTOMER_CONFIG_SCOPE",
    "s06": "S06_TARGET_INVALID",
}
ACCOUNT = re.compile(r"[0-9]{5,20}")
SHA256 = re.compile(r"[0-9a-f]{64}")
BOOL_FLAGS = {"--allow-create-foundation", "--require-trace", "--dependencies"}
ROOT_FLAGS = ("--deployment-authorization", "--dependencies")
PROVIDER_OVERRIDE = catalog.PROVIDER_OVERRIDE
PAIR_ITEMS = {
    "MODEL_REFERENCE_PAIR_REQUIRED": "model.route",
    "CP_REFERENCE_PAIR_REQUIRED": "build.parents",
    "S01_NAMESPACE_REQUIRES_REGISTRY_REFERENCE": "image.parents",
    "S02_NAMESPACE_REQUIRES_REGISTRY_REFERENCE": "image.parents",
}
F01_TOKENS = ("F01_ALLOWED_TOKEN", "F01_UNGRANTED_TOKEN")
F01_LOGIN = ("F01_A_USERNAME", "F01_A_PASSWORD", "F01_B_USERNAME", "F01_B_PASSWORD")
TITLES = {
    "environment.python": "Python 版本",
    "environment.host": "运行平台",
    "options.conflict": "参数冲突",
    "auth.account-binding": "授权账号绑定",
    "s04.schema": "S04 配置结构",
    "target.region-evidence": "地域验收记录",
}


@dataclass
class Check:
    id: str
    status: str
    code: str
    hint: str
    requirement: str | None = None
    via: list = field(default_factory=list)  # input names only, never values

    def to_json(self):
        return {
            "id": self.id,
            "status": self.status,
            "code": self.code,
            "hint": self.hint,
            "requirement": self.requirement,
            "via": self.via,
        }


# --------------------------------------------------------------------------- options


def parse_options(case, argv):
    """Parse the raw options of ``deploy.py <case> ...`` into {flag: [values] | True}.

    Only flags registered in the catalog (plus root-level flags) are kept;
    abbreviations are not expanded, matching the root entry's
    ``allow_abbrev=False``.
    """
    case = case.lower()
    flags = set(catalog.cli_flags(case)) | set(ROOT_FLAGS) | {"--mode"}
    if case == "f01":
        flags |= {"--stage"}
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    for flag in sorted(flags):
        if flag in BOOL_FLAGS:
            parser.add_argument(flag, dest=flag, action="store_true", default=None)
        else:
            parser.add_argument(flag, dest=flag, action="append")
    parsed, _ = parser.parse_known_args(list(argv))
    return {
        name: value
        for name, value in vars(parsed).items()
        if value not in (None, False, [])
    }


def _normalize(options):
    out = {}
    for name, value in (options or {}).items():
        if value is None or value is False:
            continue
        if value is True:
            out[name] = True
        elif isinstance(value, (list, tuple)):
            values = [str(v) for v in value if v is not None]
            if values:
                out[name] = values
        else:
            out[name] = [str(value)]
    return out


class Context:
    def __init__(
        self, case, options, env, config_path, now, python_version, which, host
    ):
        self.case = case
        self.opts = _normalize(options)
        self.env = dict(env)
        self.now = time.time() if now is None else now
        self.python_version = tuple(python_version[:2])
        self.which = which
        self.host = host
        self.checks = []
        self.handled = set()
        self.mode = self.value("--mode") or catalog.DEFAULT_MODE[case]
        self.component = (self.value("--component") or "bot") if case == "s06" else None
        explicit = (
            config_path
            or self.value("--config")
            or (self.value("--references-file") if case == "s05" else None)
        )
        self.config_path = Path(explicit).expanduser() if explicit else None
        self.config = None  # parsed JSON object when readable
        self.config_state = None  # None | "ok" | "unreadable" | "blocked"
        self.stage = None
        self.quota = None
        self.authorized_budget = False

    # Values -----------------------------------------------------------------
    def value(self, flag):
        values = self.opts.get(flag)
        if values is True:
            return True
        return values[-1] if values else None

    def has(self, flag):
        return flag in self.opts

    def env_present(self, name):
        return bool(self.env.get(name))

    def add(self, id, status, code, hint, requirement=None, via=()):
        self.checks.append(Check(id, status, code, hint, requirement, list(via)))
        self.handled.add(id)


# --------------------------------------------------------------------------- helpers


def _private_file_issue(path, *, max_size=None, allow_repo=False):
    """Return None when ``path`` is a private regular file; otherwise a reason."""
    path = Path(path).expanduser()
    if path.is_symlink():
        return "symlink"
    try:
        info = path.stat()
    except FileNotFoundError:
        return "not_found"
    except OSError:
        return "unreadable"
    if not stat.S_ISREG(info.st_mode):
        return "not_regular"
    if not allow_repo and path.resolve().is_relative_to(REPO):
        return "inside_repository"
    if info.st_uid != os.getuid():
        return "owner"
    if info.st_mode & 0o077:
        return "permissions"
    if max_size is not None and info.st_size > max_size:
        return "too_large"
    return None


def _private_dir_issue(path):
    path = Path(path).expanduser()
    if path.is_symlink():
        return "symlink"
    if not path.is_absolute():
        path = path.resolve()
    if path.resolve().is_relative_to(REPO):
        return "inside_repository"
    if not path.exists():
        return "not_found"
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode):
        return "not_directory"
    if info.st_uid != os.getuid():
        return "owner"
    if info.st_mode & 0o077:
        return "permissions"
    return None


REASON_TEXT = {
    "symlink": "不能是符号链接",
    "not_found": "文件不存在",
    "unreadable": "无法读取元数据",
    "not_regular": "必须是普通文件",
    "inside_repository": "必须放在仓库外",
    "owner": "属主必须是当前用户",
    "permissions": "组和其他用户不得有任何权限（chmod 600，目录 chmod 700）",
    "too_large": "文件过大",
    "not_directory": "必须是目录",
}


def _get(obj, dotted):
    for part in dotted.replace("[]", "").split("."):
        if not isinstance(obj, dict) or part not in obj:
            return None
        obj = obj[part]
    return obj


def _host_tag():
    arch = {
        "x86_64": "amd64",
        "AMD64": "amd64",
        "arm64": "arm64",
        "aarch64": "arm64",
    }.get(platform.machine())
    return platform.system().lower() + "_" + str(arch)


# --------------------------------------------------------------------------- checks


def check_option_conflicts(ctx):
    """Root rule: the same checked option with different values is blocked.

    Only the options the root entry checks; repeatable flags such as
    ``--employee`` and ``--plan-approval`` are left to the case parser.
    """
    checked = {*catalog.shared_input_names(ctx.case), "--deployment-authorization"}
    for name, values in ctx.opts.items():
        if name in checked and values is not True and len(set(values)) > 1:
            ctx.add(
                "options.conflict",
                "blocked",
                "SHARED_INPUT_VALUE_CONFLICT",
                f"{name} 传入了不同的值，只保留一个。",
                via=[name],
            )
            return
    if (
        ctx.case == "s05"
        and ctx.has("--config")
        and ctx.has("--references-file")
        and ctx.value("--config") != ctx.value("--references-file")
    ):
        ctx.add(
            "options.conflict",
            "blocked",
            "SHARED_INPUT_VALUE_CONFLICT",
            "S05 的 --config 与旧名 --references-file 指向同一输入，值必须一致。",
            via=["--config", "--references-file"],
        )


def check_mode(ctx):
    if ctx.mode not in catalog.MODES[ctx.case]:
        ctx.add(
            "tooling.mode",
            "blocked",
            "MODE_UNSUPPORTED",
            f"--mode 只能是 {', '.join(catalog.MODES[ctx.case])}。",
            via=["--mode"],
        )
    if ctx.case == "s06" and ctx.component not in ("bot", "foundation"):
        ctx.add(
            "s06.component",
            "blocked",
            "S06_COMPONENT_UNSUPPORTED",
            "--component 只能是 bot 或 foundation。",
            via=["--component"],
        )


def check_pairs(ctx):
    """Paired flags: the same rules and codes the root entry enforces."""
    for issue in catalog.pair_issues(ctx.case, set(ctx.opts)):
        left, right = issue["inputs"]
        one_way = issue["code"] == "CP_REFERENCE_PAIR_REQUIRED" or (
            ctx.case in ("s01", "s02") and issue["code"] in PAIR_ITEMS
        )
        hint = (
            f"指定 {right} 时须同时给 {left}。"
            if one_way
            else f"{left} 与 {right} 必须成对填写。"
        )
        ctx.add(
            PAIR_ITEMS.get(issue["code"], "tooling.provider-override"),
            "blocked",
            issue["code"],
            hint,
            via=issue["inputs"],
        )


def check_environment(ctx):
    spec = catalog.ENVIRONMENT[ctx.case]
    if spec["python"]:
        if ctx.python_version < spec["python"]:
            ctx.add(
                "environment.python",
                "blocked",
                spec["python_code"],
                f"需要 Python {'.'.join(map(str, spec['python']))} 或更高版本。",
                "required",
            )
        else:
            ctx.add(
                "environment.python",
                "satisfied",
                "PYTHON_VERSION_OK",
                "Python 版本满足入口要求。",
                "required",
            )
    if not spec["terraform"]:
        return
    if ctx.host not in catalog.SUPPORTED_HOSTS:
        ctx.add(
            "environment.host",
            "blocked",
            "HOST_PLATFORM_UNSUPPORTED",
            f"Provider 发行只覆盖 {', '.join(catalog.SUPPORTED_HOSTS)}。",
            "required",
        )
    else:
        ctx.add(
            "environment.host",
            "satisfied",
            "HOST_PLATFORM_SUPPORTED",
            "当前平台在 Provider 发行范围内。",
            "required",
        )
    explicit = ctx.value("--terraform")
    if explicit:
        candidate = Path(explicit).expanduser()
        found = (candidate.is_file() and os.access(candidate, os.X_OK)) or bool(
            ctx.which(explicit)
        )
        ctx.add(
            "tooling.terraform",
            "satisfied" if found else "blocked",
            "TERRAFORM_EXPLICIT_OK" if found else "TERRAFORM_EXECUTABLE_NOT_FOUND",
            "已指定 Terraform，版本由入口核对。"
            if found
            else "--terraform 指向的文件不存在或不可执行。",
            "optional",
            ["--terraform"],
        )
    elif ctx.which("terraform"):
        ctx.add(
            "tooling.terraform",
            "satisfied",
            "TERRAFORM_ON_PATH",
            "PATH 上有 terraform；入口要求 1.11 起（S03–S06 低于 1.12），不合格时私有安装 1.11.4。",
            "optional",
        )
    else:
        ctx.add(
            "tooling.terraform",
            "will_create",
            "TERRAFORM_PRIVATE_INSTALL",
            "入口会私有下载 Terraform 1.11.4 并校验 SHA256，需要访问 releases.hashicorp.com。",
            "optional",
        )
    if (
        ctx.has("--provider-bin")
        and ctx.has("--provider-sha256")
        and "tooling.provider-override" not in ctx.handled
    ):
        binary = Path(ctx.value("--provider-bin")).expanduser()
        digest_code = (
            "S05_PROVIDER_DIGEST_FORMAT"
            if ctx.case == "s05"
            else "PROVIDER_BINARY_OR_SHA256"
        )
        if not (binary.is_file() and os.access(binary, os.X_OK)):
            ctx.add(
                "tooling.provider-override",
                "blocked",
                "PROVIDER_BINARY_OR_SHA256",
                "--provider-bin 不存在或不可执行。",
                "optional",
                list(PROVIDER_OVERRIDE),
            )
        elif not SHA256.fullmatch(ctx.value("--provider-sha256")):
            ctx.add(
                "tooling.provider-override",
                "blocked",
                digest_code,
                "--provider-sha256 须为 64 位小写十六进制。",
                "optional",
                list(PROVIDER_OVERRIDE),
            )
        elif ctx.case in ("s01", "s02"):
            from engine.bootstrap.provider_package import REGISTRY_ARTIFACTS

            sha = ctx.value("--provider-sha256")
            if sha != REGISTRY_ARTIFACTS.get(ctx.host, (None, None))[1]:
                ctx.add(
                    "tooling.provider-override",
                    "blocked",
                    "PROVIDER_DESIGNATED_RELEASE_REQUIRED",
                    "使用当前平台固定发行的二进制及摘要，或省略覆盖参数。",
                    via=list(PROVIDER_OVERRIDE),
                )
                return
            try:
                matched = (
                    not binary.is_symlink()
                    and hashlib.sha256(binary.read_bytes()).hexdigest() == sha
                )
            except OSError:
                matched = False
            ctx.add(
                "tooling.provider-override",
                "satisfied" if matched else "blocked",
                "PROVIDER_DIGEST_MATCH" if matched else "PROVIDER_BINARY_OR_SHA256",
                "本地二进制与指定发行匹配，Schema 待预检。"
                if matched
                else "请更换为匹配发行摘要的普通可执行文件。",
                via=list(PROVIDER_OVERRIDE),
            )
        else:
            ctx.add(
                "tooling.provider-override",
                "will_discover",
                "PROVIDER_DIGEST_VERIFIED_BY_ENTRY",
                "入口会计算摘要并与指定发行比对。",
                "optional",
                list(PROVIDER_OVERRIDE),
            )


def check_cloud_credentials(ctx):
    if ctx.case == "f01":
        return check_f01_credentials(ctx)
    for key in CLOUD_KEYS:
        item = "cloud." + key.removeprefix("VOLCENGINE_").replace("_", "-").lower()
        reference = key + "_FILE"
        requirement = "conditional" if key.endswith("TOKEN") else "required"
        has_env = key in ctx.env and not (key.endswith("TOKEN") and ctx.env[key] == "")
        if key in ctx.env and reference in ctx.env:
            ctx.add(
                item,
                "blocked",
                "CREDENTIAL_SOURCE_CONFLICT",
                f"{key} 与 {reference} 只能选一种注入方式。",
                requirement,
                [key, reference],
            )
        elif reference in ctx.env:
            issue = _private_file_issue(ctx.env[reference], max_size=8192)
            if issue:
                ctx.add(
                    item,
                    "blocked",
                    "CREDENTIAL_FILE_PRIVATE_REQUIRED",
                    f"{reference} 指向的文件{REASON_TEXT[issue]}。",
                    requirement,
                    [reference],
                )
            else:
                ctx.add(
                    item,
                    "satisfied",
                    "CREDENTIAL_FILE_PRESENT",
                    "已通过私有文件注入（只检查了文件属性，未读取内容）。",
                    requirement,
                    [reference],
                )
        elif has_env:
            value = ctx.env[key]
            if not value or len(value) > 8192 or any(c in value for c in "\x00\r\n"):
                ctx.add(
                    item,
                    "blocked" if value else "missing",
                    "CREDENTIAL_VALUE_INVALID"
                    if value
                    else "CLOUD_CREDENTIALS_REQUIRED",
                    f"{key} 为空或格式无效，重新私有注入。",
                    requirement,
                    [key],
                )
            else:
                ctx.add(
                    item,
                    "satisfied",
                    "CREDENTIAL_ENV_PRESENT",
                    "已通过环境变量注入。",
                    requirement,
                    [key],
                )
        elif key.endswith("TOKEN"):
            ctx.add(
                item,
                "unknown",
                "SESSION_TOKEN_NOT_PROVIDED",
                "长期 AK/SK 不需要；若是 STS 临时凭据，补 VOLCENGINE_SESSION_TOKEN 或 _FILE。",
                requirement,
                [key, reference],
            )
        else:
            ctx.add(
                item,
                "missing",
                "CLOUD_CREDENTIALS_REQUIRED",
                f"私有注入 {key}，或用 {reference} 指向仓库外 0600 文件。",
                requirement,
                [key, reference],
            )


def check_f01_credentials(ctx):
    needed = ctx.stage == 1 and (
        ctx.mode == "verify" or (ctx.mode == "wizard" and ctx.config_path)
    )
    if not needed:
        return
    for key in CLOUD_KEYS[:2]:
        if ctx.env_present(key):
            continue
        hint = (
            f"F01 只读取环境变量 {key}，不支持 {key}_FILE；在私有执行环境注入。"
            if key + "_FILE" in ctx.env
            else f"私有注入只读身份凭据 {key}。"
        )
        ctx.add(
            "f01.cloud-credentials",
            "missing",
            "F01_STAGE1_CREDENTIALS_REQUIRED",
            hint,
            "conditional",
            [key],
        )
        return
    ctx.add(
        "f01.cloud-credentials",
        "satisfied",
        "CREDENTIAL_ENV_PRESENT",
        "已通过环境变量注入。",
        "conditional",
        list(CLOUD_KEYS[:2]),
    )
    if not ctx.env_present(CLOUD_KEYS[2]):
        ctx.add(
            "f01.session-token",
            "unknown",
            "SESSION_TOKEN_NOT_PROVIDED",
            "若是 STS 临时凭据，补 VOLCENGINE_SESSION_TOKEN。",
            "conditional",
            [CLOUD_KEYS[2]],
        )


def _resolved_region(ctx):
    cli = ctx.value("--region")
    if cli:
        return cli
    if ctx.case in ("s01", "s02") and isinstance(ctx.config, dict):
        value = _get(ctx.config, "terraform.region")
        return (
            DEFAULT_REGION if value is None else value if isinstance(value, str) else ""
        )
    if (
        ctx.case == "s04"
        and isinstance(ctx.config, dict)
        and isinstance(ctx.config.get("region"), str)
    ):
        return ctx.config["region"]
    return DEFAULT_REGION


def _known_account(ctx):
    account = ctx.value("--account-id")
    if account:
        return account
    if ctx.case in ("s01", "s02", "s04") and isinstance(ctx.config, dict):
        value = ctx.config.get("expected_account_id")
        return value if isinstance(value, str) else None
    return None


def _valid_region_subject(subject):
    if not (
        isinstance(subject, dict)
        and isinstance(subject.get("id"), str)
        and subject["id"]
    ):
        return False
    constraint = subject.get("platform_constraint")
    allowed = (
        constraint.get("allowed_regions") if isinstance(constraint, dict) else None
    )
    if not (
        allowed == "UNKNOWN"
        or (
            isinstance(allowed, list)
            and allowed
            and all(isinstance(r, str) and REGION.fullmatch(r) for r in allowed)
        )
    ):
        return False
    validated, unconfirmed = subject.get("validated"), subject.get("unconfirmed")
    if not (isinstance(validated, list) and isinstance(unconfirmed, list)):
        return False
    for record in (*validated, *unconfirmed):
        if not (
            isinstance(record, dict)
            and isinstance(record.get("region"), str)
            and isinstance(record.get("evidence"), str)
            and record["evidence"]
        ):
            return False
    # Only Terraform deliveries inside the known constraint count; manual or fake never do.
    return all(
        REGION.fullmatch(r["region"])
        and r.get("provisioned_by") == "terraform"
        and (allowed == "UNKNOWN" or r["region"] in allowed)
        for r in validated
    ) and all(
        r["region"] == "UNKNOWN" or REGION.fullmatch(r["region"]) for r in unconfirmed
    )


def load_region_support(path=None):
    """Return ``({subject id: subject}, None)`` or ``(None, error code)``; any doubt is an error."""
    try:
        matrix = json.loads(Path(REGION_SUPPORT if path is None else path).read_bytes())
    except OSError:
        return None, "REGION_SUPPORT_MATRIX_MISSING"
    except ValueError:
        return None, "REGION_SUPPORT_MATRIX_INVALID"
    if not (
        isinstance(matrix, dict)
        and type(matrix.get("schema_version")) is int
        and matrix["schema_version"] == 1
        and matrix.get("kind") == "region-support-matrix"
        and isinstance(matrix.get("subjects"), list)
    ):
        return None, "REGION_SUPPORT_MATRIX_INVALID"
    index = {}
    for subject in matrix["subjects"]:
        if not _valid_region_subject(subject) or subject["id"] in index:
            return None, "REGION_SUPPORT_MATRIX_INVALID"
        index[subject["id"]] = subject
    if not set(catalog.SCENARIOS) <= set(index):
        return None, "REGION_SUPPORT_MATRIX_INVALID"
    return index, None


def _valid_preflight_quota_entry(entry):
    if not (
        isinstance(entry, dict)
        and isinstance(entry.get("provider_code"), str)
        and isinstance(entry.get("quota_code"), str)
        and entry["provider_code"]
        and entry["quota_code"]
        and "needed" in entry
    ):
        return False
    needed = entry["needed"]
    if needed != "UNKNOWN" and not isinstance(needed, (int, float)):
        return False
    category = entry.get("category")
    return category in (None, "network")


def load_preflight_requirements(path=None):
    """Return ``(data, None)`` or ``(None, error code)``.

    A missing or invalid file never blocks deployment; it only disables the
    optional cloud-side quota/permission preflight (reported as ``unknown``).
    """
    try:
        data = json.loads(
            Path(PREFLIGHT_REQUIREMENTS if path is None else path).read_bytes()
        )
    except OSError:
        return None, "PREFLIGHT_REQUIREMENTS_MISSING"
    except ValueError:
        return None, "PREFLIGHT_REQUIREMENTS_INVALID"
    if not (
        isinstance(data, dict)
        and type(data.get("schema_version")) is int
        and data["schema_version"] == 1
        and data.get("kind") == "preflight-requirements"
        and isinstance(data.get("subjects"), dict)
    ):
        return None, "PREFLIGHT_REQUIREMENTS_INVALID"
    for case, subject in data["subjects"].items():
        if case not in catalog.CASES or not isinstance(subject, dict):
            return None, "PREFLIGHT_REQUIREMENTS_INVALID"
        quotas = subject.get("quotas")
        if quotas is not None and not (
            isinstance(quotas, list)
            and all(_valid_preflight_quota_entry(e) for e in quotas)
        ):
            return None, "PREFLIGHT_REQUIREMENTS_INVALID"
        actions = subject.get("iam_actions")
        if actions is not None and not (
            isinstance(actions, list) and all(isinstance(a, str) for a in actions)
        ):
            return None, "PREFLIGHT_REQUIREMENTS_INVALID"
    return data, None


def check_region_support(ctx, region, selected):
    """Known constraint blocks; a region without confirmed real acceptance is flagged, never blocked."""
    via = ["--region"]
    index, error = load_region_support()
    if error:
        reason = (
            "缺失或无法读取"
            if error == "REGION_SUPPORT_MATRIX_MISSING"
            else "格式无效或未登记全部场景"
        )
        return ctx.add(
            "target.region",
            "blocked",
            error,
            f"地域支持矩阵 {REGION_SUPPORT_NAME} {reason}，按默认拒绝阻断地域判定；从仓库或交付包恢复该文件。",
            "optional",
            via,
        )
    subject = index[ctx.case]
    allowed = subject["platform_constraint"]["allowed_regions"]
    if allowed != "UNKNOWN" and region not in allowed:
        return ctx.add(
            "target.region",
            "blocked",
            REGION_BLOCK_CODES.get(ctx.case, "REGION_OUTSIDE_PLATFORM_CONSTRAINT"),
            f"该场景只支持 {'、'.join(allowed)}。",
            "optional",
            via,
        )
    ctx.add(
        "target.region",
        "satisfied",
        "REGION_SELECTED" if selected else "REGION_DEFAULT",
        "地域已确定。" if selected else "未指定地域，使用 cn-beijing。",
        "optional",
        via,
    )
    if region in {record["region"] for record in subject["validated"]}:
        return
    pending = any(record["region"] == region for record in subject["unconfirmed"])
    ctx.add(
        "target.region-evidence",
        "unknown",
        "REGION_UNVALIDATED",
        f"{region} 没有该场景已确认的真实验收记录，本次交付结果不能计入发布证据，也不从已验证地域推断"
        + ("；矩阵中该地域的记录待确认，确认前不计入" if pending else "")
        + f"。见 {REGION_SUPPORT_NAME}。",
        "optional",
        via,
    )


def check_target(ctx):
    if ctx.case == "f01":
        return
    account = ctx.value("--account-id")
    if account and not ACCOUNT.fullmatch(account):
        ctx.add(
            "target.account-id",
            "blocked",
            "S05_ACCOUNT_FORMAT" if ctx.case == "s05" else "ACCOUNT_ID_FORMAT",
            "--account-id 须为 5–20 位数字。",
            "optional",
            ["--account-id"],
        )
    elif _known_account(ctx):
        ctx.add(
            "target.account-id",
            "will_discover",
            "ACCOUNT_VERIFIED_BY_STS",
            "入口用 STS GetCallerIdentity 核对，不一致时阻断。",
            "optional",
            ["--account-id"],
        )
    else:
        ctx.add(
            "target.account-id",
            "will_discover",
            "ACCOUNT_DISCOVERED_BY_STS",
            "入口用云凭据经 STS 识别账号。",
            "optional",
            ["--account-id"],
        )
    region = _resolved_region(ctx)
    cli = ctx.value("--region")
    config_region = (
        _get(ctx.config, "terraform.region")
        if ctx.case in ("s01", "s02")
        else ctx.config.get("region")
        if ctx.case == "s04" and isinstance(ctx.config, dict)
        else None
    )
    if not REGION.fullmatch(region or ""):
        ctx.add(
            "target.region",
            "blocked",
            "S05_REGION_FORMAT" if ctx.case == "s05" else "REGION_FORMAT",
            "地域代码格式无效，如 cn-beijing。",
            "optional",
            ["--region"],
        )
    elif cli and config_region is not None and cli != config_region:
        ctx.add(
            "target.region",
            "blocked",
            "CONFIG_TARGET_MISMATCH",
            "--region 与配置中的地域不一致。",
            "optional",
            ["--region"],
        )
    else:
        check_region_support(ctx, region, bool(cli or config_region))
    if ctx.case in ("s01", "s02") and isinstance(ctx.config, dict):
        expected = ctx.config.get("expected_account_id")
        if expected is not None and account and expected != account:
            ctx.add(
                "target.account-id",
                "blocked",
                "CONFIG_TARGET_MISMATCH",
                "--account-id 与 profile 的 expected_account_id 不一致。",
                "optional",
                ["--account-id"],
            )


def _cloud_credentials_present(env):
    return bool(env.get(CLOUD_KEYS[0])) and bool(env.get(CLOUD_KEYS[1]))


def _network_referenced(ctx):
    """True when the scenario reuses an existing VPC and does not create one."""
    if ctx.case == "s04" and isinstance(ctx.config, dict):
        network = (ctx.config.get("references") or {}).get("network")
        return isinstance(network, dict) and bool(network.get("vpc_id"))
    if ctx.case == "s05" and isinstance(ctx.config, dict):
        network = ctx.config.get("sandbox_network")
        return isinstance(network, dict) and bool(network.get("vpc_id"))
    if ctx.case == "s06" and isinstance(ctx.config, dict):
        return bool(ctx.config.get("vpc_id"))
    return False


def check_cloud_preflight(ctx):
    """Read-only cloud preflight (STS / IAM / quota) when AK/SK are present.

    Without credentials this returns immediately so doctor stays fully offline
    (backward compatible). With credentials it confirms the credentials work,
    that the caller has an attached IAM policy (none = blocked), and that the
    target region has quota headroom for the resources this scenario creates.
    Network quotas are skipped when the scenario references an existing VPC.
    A quota whose usage the platform does not report is ``unknown`` and never
    blocks; this is detection, not a guarantee that Apply will succeed.
    """
    if ctx.case == "f01" or not _cloud_credentials_present(ctx.env):
        return
    region = _resolved_region(ctx)
    if not REGION.fullmatch(region or ""):
        return
    reqs, error = load_preflight_requirements()
    if error:
        return ctx.add(
            "preflight.requirements",
            "unknown",
            error,
            f"预检需求清单 {PREFLIGHT_REQUIREMENTS_NAME} 缺失或无效，跳过云侧只读核对（不阻断）。",
            "optional",
        )
    subject = (reqs.get("subjects") or {}).get(ctx.case) or {}
    expected = _known_account(ctx)
    try:
        from engine.provision.cloud import Cloud
        from engine.errors import Blocked

        cloud = Cloud({"region": region}, expected or "0", ctx.env)
        account_id, identity_type, _trn = cloud.whoami()
    except Blocked:
        return ctx.add(
            "preflight.credentials",
            "blocked",
            "PREFLIGHT_CLOUD_UNREACHABLE",
            "云凭据无效或网络无法到达 STS GetCallerIdentity，核对 AK/SK、网络与权限后重试。",
            "required",
            list(CLOUD_KEYS[:2]),
        )
    ctx.add(
        "preflight.credentials",
        "satisfied",
        "CLOUD_CREDENTIALS_VALID",
        f"STS 识别身份类型 {identity_type}，账号 {account_id}（只核对有效性，不输出密钥）。",
        "required",
    )
    if expected and str(expected) != str(account_id):
        ctx.add(
            "preflight.account-mismatch",
            "blocked",
            "STS_ACCOUNT_MISMATCH",
            f"--account-id {expected} 与凭据实际账号 {account_id} 不一致。",
            "optional",
            ["--account-id"],
        )

    # Attached IAM policy presence. Empty list = no permissions; None = not
    # enumerable (non-User identity or no IAM read) → unknown, not blocked.
    try:
        policies = cloud.iam_policies()
    except Blocked:
        policies = None
    if policies is None:
        ctx.add(
            "preflight.permission",
            "unknown",
            "PREFLIGHT_PERMISSION_UNKNOWN",
            "无法枚举当前身份的附加策略（非 User 身份或无 IAM 读权限）；具体操作权限由平台在 Apply 时校验，不足会返回明确错误码。",
            "optional",
        )
    elif not policies:
        ctx.add(
            "preflight.permission",
            "blocked",
            "PREFLIGHT_PERMISSION_MISSING",
            "当前身份没有附加任何 IAM 策略，无法创建或读取云资源；为该用户或角色附加策略后重试。",
            "required",
        )
    else:
        shown = "、".join(policies[:3]) + ("…" if len(policies) > 3 else "")
        ctx.add(
            "preflight.permission",
            "satisfied",
            "PREFLIGHT_PERMISSION_PRESENT",
            f"当前身份附加 {len(policies)} 个策略（{shown}）；具体操作权限由平台在 Apply 时校验，不足会返回明确错误码。",
            "optional",
        )

    network_referenced = _network_referenced(ctx)
    insufficient, unknowns, verified_ok = [], [], []
    for entry in subject.get("quotas") or []:
        provider_code, quota_code, needed = (
            entry["provider_code"],
            entry["quota_code"],
            entry["needed"],
        )
        if entry.get("category") == "network" and network_referenced:
            verified_ok.append(
                (provider_code, quota_code, None, None, needed, "引用既有网络")
            )
            continue
        try:
            total, usage = cloud.quota(provider_code, quota_code, region)
        except Blocked:
            total, usage = None, None
        if needed == "UNKNOWN":
            unknowns.append((provider_code, quota_code, total, usage, "未配置所需数量"))
        elif total is None:
            unknowns.append((provider_code, quota_code, None, None, "未查到匹配行"))
        elif usage is None:
            unknowns.append((provider_code, quota_code, total, None, "平台未上报用量"))
        elif (total - usage) < needed:
            insufficient.append((provider_code, quota_code, total, usage, needed))
        else:
            verified_ok.append((provider_code, quota_code, total, usage, needed, None))

    if insufficient:
        detail = "；".join(
            f"{p}/{q} 剩余 {int(t - u)}（总量 {int(t)}／已用 {int(u)}）< 所需 {n}"
            for p, q, t, u, n in insufficient
        )
        ctx.add(
            "preflight.quota",
            "blocked",
            "PREFLIGHT_QUOTA_INSUFFICIENT",
            f"目标地域 {region} 配额不足：{detail}。申请提额或释放资源后重试。",
            "required",
        )
    elif verified_ok:
        parts = []
        for p, q, t, u, n, note in verified_ok:
            if note:
                parts.append(f"{p}/{q}（{note}）")
            else:
                parts.append(f"{p}/{q} 剩余 {int(t - u)}（≥ 所需 {n}）")
        detail = "；".join(parts)
        if unknowns:
            detail += (
                "；另有 "
                + "、".join(f"{p}/{q}" for p, q, *_ in unknowns)
                + " 用量未上报或未配置所需数量，不阻断"
            )
        ctx.add(
            "preflight.quota",
            "satisfied",
            "PREFLIGHT_QUOTA_OK",
            f"目标地域 {region} 配额余量满足需求：{detail}。",
            "required",
        )
    else:
        detail = (
            "；".join(f"{p}/{q}（{reason}）" for p, q, _t, _u, reason in unknowns)
            if unknowns
            else "该场景未配置配额核对项"
        )
        ctx.add(
            "preflight.quota",
            "unknown",
            "PREFLIGHT_QUOTA_UNKNOWN",
            f"以下配额用量未上报或未配置所需数量，无法判定余量，不阻断本次预检：{detail}。",
            "optional",
        )


def _default_run_dir(ctx, account, region):
    if not account:
        return None
    folder = f"s06-{ctx.component}" if ctx.case == "s06" else ctx.case
    return Path.home() / ".local/share/agent-infra" / folder / f"{account}-{region}"


def check_run_dir(ctx):
    if ctx.case == "f01":
        return
    given = ctx.value("--run-dir")
    if ctx.case in ("s01", "s02") and ctx.has("--config") and not given:
        ctx.add(
            "local.run-dir",
            "blocked",
            "CONFIG_REQUIRES_RUN_DIRECTORY",
            "使用 --config 时须同时传 --run-dir。",
            "conditional",
            ["--config", "--run-dir"],
        )
        return
    if ctx.case == "s04" and not given:
        ctx.add(
            "local.run-dir",
            "missing",
            "INPUT_REQUIRED",
            "S04 必须传 --run-dir <仓库外 0700 目录>。",
            "required",
            ["--run-dir"],
        )
        return
    requirement = "required" if ctx.case == "s04" else "optional"
    if not given:
        ctx.add(
            "local.run-dir",
            "will_discover",
            "RUN_DIRECTORY_DEFAULT",
            "省略时入口按账号和地域选择 ~/.local/share/agent-infra/ 下的私有目录（账号由 STS 识别）。",
            requirement,
            ["--run-dir"],
        )
        return
    issue = _private_dir_issue(given)
    code = {
        "symlink": "RUN_DIRECTORY_SYMLINK",
        "inside_repository": "PRIVATE_RUN_DIRECTORY_REQUIRED",
    }.get(issue, "RUN_DIRECTORY_PERMISSIONS")
    if issue == "not_found":
        ctx.add(
            "local.run-dir",
            "will_create",
            "RUN_DIRECTORY_WILL_BE_CREATED",
            "入口会以 0700 新建该目录；使用范围授权时须先建好并与授权 run_dir 一致。",
            requirement,
            ["--run-dir"],
        )
    elif issue:
        ctx.add(
            "local.run-dir",
            "blocked",
            code,
            f"运行目录{REASON_TEXT[issue]}。",
            requirement,
            ["--run-dir"],
        )
    else:
        ctx.add(
            "local.run-dir",
            "satisfied",
            "RUN_DIRECTORY_PRIVATE",
            "运行目录属主和权限符合要求。",
            requirement,
            ["--run-dir"],
        )


def _auth_required(ctx):
    """Only S06 Bot deployment enforces a scope authorization in code."""
    return ctx.mode == "deploy" and ctx.case == "s06" and ctx.component == "bot"


def check_authorization(ctx):
    if ctx.case == "f01":
        return
    cli = ctx.opts.get("--deployment-authorization")
    path = cli[-1] if isinstance(cli, list) else ctx.env.get(SCOPE_ENV)
    via = ["--deployment-authorization", SCOPE_ENV]
    item = "auth.deployment-authorization"
    if not path:
        if _auth_required(ctx):
            ctx.add(
                item,
                "missing",
                "SCOPE_AUTHORIZATION_REQUIRED",
                "S06 Bot 部署前传 --deployment-authorization <仓库外 0600 JSON> 或设置 "
                "AGENT_INFRA_DEPLOYMENT_AUTHORIZATION；可先用 --mode preflight。",
                "conditional",
                via,
            )
        elif ctx.mode == "deploy":
            ctx.add(
                item,
                "satisfied",
                "PER_PLAN_APPROVAL",
                "可提供范围授权一次确认全流程；未提供时入口按逐计划批准进行。",
                "optional",
                via,
            )
        return
    issue = _private_file_issue(path, max_size=1024 * 1024)
    if issue == "inside_repository":
        return ctx.add(
            item,
            "blocked",
            "SCOPE_AUTHORIZATION_PRIVATE_FILE_REQUIRED",
            "授权文件必须放在仓库外。",
            "conditional",
            via,
        )
    if issue:
        return ctx.add(
            item,
            "blocked",
            "SCOPE_AUTHORIZATION_FILE",
            f"授权文件{REASON_TEXT[issue]}。",
            "conditional",
            via,
        )
    try:
        policy = json.loads(Path(path).expanduser().read_bytes())
    except (OSError, ValueError):
        return ctx.add(
            item,
            "blocked",
            "SCOPE_AUTHORIZATION_FIELDS",
            "授权文件不是有效 JSON。",
            "conditional",
            via,
        )
    if not (
        isinstance(policy, dict)
        and set(policy) == SCOPE_FIELDS
        and type(policy["schema_version"]) is int
        and policy["schema_version"] == 1
        and policy["environment"] == "non-production"
    ):
        return ctx.add(
            item,
            "blocked",
            "SCOPE_AUTHORIZATION_FIELDS",
            "字段须与客户范围授权格式完全一致（schema_version 1、environment non-production）。",
            "conditional",
            via,
        )
    from engine.provision.authorization import (
        SCOPE_SCENARIOS,
        valid_budget,
        budget_within,
        valid_expiry,
        valid_scope_keys,
    )

    scopes = policy["scopes"]
    if not (
        isinstance(scopes, dict)
        and ctx.case in scopes
        and set(scopes) <= SCOPE_SCENARIOS
    ):
        return ctx.add(
            item,
            "blocked",
            "SCOPE_AUTHORIZATION_SCENARIO",
            f"授权 scopes 未包含 {ctx.case}。",
            "conditional",
            via,
        )
    scope = scopes[ctx.case]
    if not (
        valid_scope_keys(scope, ctx.case)
        and scope["reference_policy"] == "discovered-read-only"
        and isinstance(scope["run_dir"], str)
        and Path(scope["run_dir"]).is_absolute()
    ):
        return ctx.add(
            item,
            "blocked",
            "SCOPE_AUTHORIZATION_FIELDS",
            "scope 须含 run_dir（绝对路径）、reference_policy=discovered-read-only、resource_actions。",
            "conditional",
            via,
        )
    actions = scope["resource_actions"]
    if not (
        isinstance(actions, dict)
        and actions
        and all(
            isinstance(address, str)
            and address
            and not address.startswith("data.")
            and "*" not in address
            and isinstance(verbs, list)
            and verbs
            and all(isinstance(v, str) for v in verbs)
            and len(verbs) == len(set(verbs))
            and set(verbs) <= {"create", "update", "delete", "replace"}
            for address, verbs in actions.items()
        )
    ):
        return ctx.add(
            item,
            "blocked",
            "SCOPE_AUTHORIZATION_FIELDS",
            "resource_actions 须列出精确地址与 create/update/delete/replace，不接受通配符。",
            "conditional",
            via,
        )
    if not (
        all(
            type(policy[n]) is int and policy[n] > 0
            for n in ("max_model_tokens", "max_apply_attempts")
        )
        and valid_expiry(policy["expires_at"])
        and valid_budget(policy["budget_cny"])
    ):
        return ctx.add(
            item,
            "blocked",
            "SCOPE_AUTHORIZATION_LIMITS",
            "expires_at 须为正整数或显式 unlimited；max_model_tokens、max_apply_attempts 须为正整数，budget_cny 须为正数或显式 unlimited。",
            "conditional",
            via,
        )
    if policy["expires_at"] != "unlimited" and ctx.now >= policy["expires_at"]:
        return ctx.add(
            item,
            "blocked",
            "SCOPE_AUTHORIZATION_EXPIRED",
            "授权已过期，请授权人续期或更新范围后重新生成。",
            "conditional",
            via,
        )
    if _resolved_region(ctx) != policy["region"]:
        return ctx.add(
            item,
            "blocked",
            "SCOPE_AUTHORIZATION_TARGET",
            "授权地域与本次目标地域不一致。",
            "conditional",
            via,
        )
    account = _known_account(ctx)
    if account and account != policy["expected_account_id"]:
        return ctx.add(
            item,
            "blocked",
            "SCOPE_AUTHORIZATION_TARGET",
            "授权账号与 --account-id 不一致。",
            "conditional",
            via,
        )
    budget = ctx.value("--budget-cny")
    try:
        over = budget is not None and not budget_within(
            float(budget), policy["budget_cny"]
        )
    except ValueError:
        over = True
    if over:
        return ctx.add(
            item,
            "blocked",
            "SCOPE_AUTHORIZATION_BUDGET_EXCEEDED",
            "--budget-cny 超出授权预算。",
            "conditional",
            via,
        )
    if ctx.quota is not None and ctx.quota > policy["max_model_tokens"]:
        return ctx.add(
            item,
            "blocked",
            "SCOPE_AUTHORIZATION_QUOTA_EXCEEDED",
            "每分钟 Token 配额超过 max_model_tokens，请降低配额或请授权人复核。",
            "conditional",
            via,
        )
    root = Path(scope["run_dir"])
    issue = _private_dir_issue(root)
    if issue:
        return ctx.add(
            item,
            "blocked",
            "SCOPE_AUTHORIZATION_DIRECTORY",
            f"授权的 run_dir {REASON_TEXT[issue]}；先创建并 chmod 700。",
            "conditional",
            via,
        )
    run_dir = ctx.value("--run-dir")
    run_dir = (
        Path(run_dir).expanduser()
        if run_dir
        else _default_run_dir(ctx, account, _resolved_region(ctx))
    )
    if run_dir is not None and run_dir.resolve() != root.resolve():
        return ctx.add(
            item,
            "blocked",
            "SCOPE_AUTHORIZATION_DIRECTORY",
            "本次运行目录与授权 scopes.<场景>.run_dir 不一致。",
            "conditional",
            via + ["--run-dir"],
        )
    ctx.authorized_budget = True
    validity = (
        "持续有效"
        if policy["expires_at"] == "unlimited"
        else f"剩余约 {int(policy['expires_at'] - ctx.now) // 3600} 小时"
    )
    ctx.add(
        item,
        "satisfied",
        "SCOPE_AUTHORIZATION_STRUCTURE_OK",
        f"结构、地域、目录与有效期本地核对通过（{validity}）；"
        "每份计划的地址、所有权和次数由入口在 Apply 前核对。",
        "conditional",
        via,
    )
    if not account or run_dir is None:
        ctx.add(
            "auth.account-binding",
            "will_discover",
            "SCOPE_AUTHORIZATION_ACCOUNT_BY_STS",
            "授权账号和默认运行目录要等 STS 识别账号后核对。",
            "conditional",
            via,
        )


def load_config(ctx):
    path = ctx.config_path
    if path is None:
        return
    enforced = ctx.case in ("s04", "s06")
    issue = _private_file_issue(path, max_size=1024 * 1024)
    item = {
        "s04": "s04.config",
        "s05": "s05.references",
        "s06": "s06.config",
        "f01": "f01.config",
    }.get(ctx.case, "local.profile")
    if issue in ("not_found", "not_regular", "symlink", "unreadable"):
        ctx.config_state = "blocked"
        return ctx.add(
            item,
            "blocked",
            "PRIVATE_CONFIG_UNAVAILABLE",
            f"配置文件{REASON_TEXT[issue]}。",
            via=["--config"],
        )
    if issue and enforced:
        ctx.config_state = "blocked"
        code = (
            "S04_PRIVATE_CONFIG_PERMISSIONS"
            if ctx.case == "s04"
            else "S06_CUSTOMER_CONFIG_PRIVATE_REQUIRED"
        )
        return ctx.add(
            item, "blocked", code, f"配置文件{REASON_TEXT[issue]}。", via=["--config"]
        )
    try:
        ctx.config = json.loads(Path(path).read_text())
        ctx.config_state = "ok"
    except (OSError, ValueError):
        ctx.config_state = "blocked"
        return ctx.add(
            item,
            "blocked",
            "CONFIG_JSON_INVALID",
            "配置文件不是有效 JSON。",
            via=["--config"],
        )
    if issue:
        ctx.add(
            item,
            "satisfied",
            "CONFIG_PERMISSIONS_ADVISORY",
            f"配置已读取；建议{REASON_TEXT[issue]}（该场景代码当前不强制）。",
            via=["--config"],
        )
    else:
        ctx.add(
            item,
            "satisfied",
            "CONFIG_PRIVATE",
            "配置文件私有且可解析。",
            via=["--config"],
        )


def check_profile(ctx):
    if ctx.case not in ("s01", "s02"):
        return
    from engine.errors import Blocked
    from engine.provision.profile import validate_launch_profile

    if ctx.has("--budget-cny"):
        try:
            amount = float(ctx.value("--budget-cny"))
        except ValueError:
            amount = 0
        if not math.isfinite(amount) or amount <= 0:
            ctx.add(
                "tooling.budget",
                "blocked",
                "BUDGET_INVALID",
                "提供有限正数作为审阅预算。",
                via=["--budget-cny"],
            )
    try:
        ctx.quota = (
            int(ctx.value("--token-quota")) if ctx.has("--token-quota") else 1000
        )
    except ValueError:
        ctx.quota = 0
    if ctx.quota <= 0:
        ctx.add(
            "tooling.token-quota",
            "blocked",
            "MODEL_TOKEN_QUOTA_INVALID",
            "--token-quota 须为每分钟正整数。",
            via=["--token-quota"],
        )
    if ctx.config_state != "ok":
        return
    try:
        validate_launch_profile(ctx.config, ctx.case)
    except (Blocked, TypeError, ValueError) as exc:
        code = str(exc) if isinstance(exc, Blocked) else "CONFIG_TARGET_INVALID"
        return ctx.add(
            "local.profile",
            "blocked",
            code,
            "按本场景 schema_version=2 示例核对账号、模型路由、每分钟配额、角色和镜像配置。",
            via=["--config"],
        )
    cfg = ctx.config["terraform"]
    quota = cfg["model_token_quota"]["value"]
    if ctx.has("--token-quota") and ctx.quota != quota:
        ctx.add(
            "tooling.token-quota",
            "blocked",
            "RUN_INPUT_CHANGED",
            "--token-quota 须与 profile 中的 model_token_quota.value 一致。",
            via=["--config", "--token-quota"],
        )
    ctx.quota = quota
    image = cfg.get("runtime_image_build")
    if ctx.mode in ("deploy", "preflight"):
        if image and not all(
            image.get(k) for k in ("tos_bucket", "cp_workspace_id", "cp_pipeline_id")
        ):
            ctx.add(
                "build.parents",
                "blocked",
                "S01_CLOUD_BUILD_REFERENCES_REQUIRED"
                if ctx.case == "s01"
                else "S02_CLOUD_BUILD_REFERENCES_REQUIRED_NEW_PROFILE",
                "在 runtime_image_build 补齐 tos_bucket、cp_workspace_id 和 cp_pipeline_id。",
                via=["--config"],
            )
        if not image and ctx.case == "s02" and not ctx.config.get("migration"):
            ctx.add(
                "local.profile",
                "blocked",
                "S02_CUSTOMER_REPLAY_CONTRACT_REQUIRED",
                "客户镜像需要在 migration 中声明回放契约和基线。",
                via=["--config"],
            )


def check_s04(ctx):
    if ctx.case != "s04":
        return
    if not ctx.config_path and ctx.mode == "destroy":
        return ctx.add(
            "s04.config",
            "will_discover",
            "S04_DESTROY_BOUND_CONFIG",
            "destroy 默认读取运行目录里的 account-bound-config.json，不需要 --config。",
            "optional",
            ["--config"],
        )
    if not ctx.config_path:
        return ctx.add(
            "s04.config",
            "missing",
            "INPUT_REQUIRED",
            "S04 必须传 --config <仓库外私有 v2 JSON>，参照 customer-config.example.json。",
            "required",
            ["--config"],
        )
    if ctx.config_state != "ok":
        return
    cfg = ctx.config
    if not isinstance(cfg, dict) or cfg.get("schema_version") != 2:
        return ctx.add(
            "s04.schema",
            "blocked",
            "S04_PUBLIC_V2_CONFIG_REQUIRED",
            "公开 S04 入口只接受 schema_version 为 2 的引用配置。",
            "required",
            ["--config"],
        )
    refs = cfg.get("references", {})
    allowed = {
        "schema_version",
        "environment",
        "expected_account_id",
        "region",
        "name",
        "references",
        "document_scope",
        "openviking",
    }
    if (
        set(cfg) - allowed
        or not isinstance(refs, dict)
        or set(refs)
        - {
            "network",
            "session_store_id",
            "knowledge_id",
            "runtime_role",
            "registry",
            "namespace",
            "bucket",
            "identity",
        }
    ):
        return ctx.add(
            "s04.schema",
            "blocked",
            "S04_CUSTOMER_CONFIG_FIELDS",
            "配置含未知字段。",
            "required",
            ["--config"],
        )
    if cfg.get("document_scope") or {"knowledge_id", "bucket"} & set(refs):
        return ctx.add(
            "s04.schema",
            "blocked",
            "S04_LEGACY_CUSTOMER_CONFIG_REQUIRES_ORIGINAL_TEMPLATE",
            "旧 Viking 配置须用原模板；新 v2 使用 OpenViking 引用。",
            "required",
            ["--config"],
        )
    if (
        cfg.get("environment") not in ("validation", "customer-test")
        or not isinstance(cfg.get("name"), str)
        or not re.fullmatch(r"s04-[a-z0-9][a-z0-9-]{2,20}[a-z0-9]", cfg["name"])
    ):
        return ctx.add(
            "s04.schema",
            "blocked",
            "S04_CUSTOMER_CONFIG_SCOPE",
            "environment 须为 customer-test 或 validation，name 须以 s04- 开头（4–24 字符）。",
            "required",
            ["--config"],
        )
    if "namespace" in refs and "registry" not in refs:
        ctx.add(
            "s04.image-parents",
            "blocked",
            "S04_CUSTOMER_CR_REFERENCE_PAIR",
            "references.namespace 须同时给 references.registry。",
            "optional",
            ["references.registry", "references.namespace"],
        )
    if "session_store_id" in refs and "network" not in refs:
        ctx.add(
            "s04.session-store",
            "blocked",
            "S04_CUSTOMER_SESSION_NETWORK",
            "引用会话库时须同时引用 references.network。",
            "conditional",
            ["references.session_store_id"],
        )
    settings = cfg.get("openviking")
    fields = (
        "collection_id",
        "space_id",
        "user_id",
        "agent_id",
        "knowledge_uri",
        "key_secret_name",
        "key_version_id",
    )
    via = ["openviking." + field for field in fields]
    if (
        not isinstance(settings, dict)
        or set(settings) != set(fields)
        or any(
            not isinstance(settings[k], str) or not settings[k].strip() for k in fields
        )
    ):
        ctx.add(
            "s04.openviking",
            "blocked",
            "S04_OPENVIKING_REFERENCES_REQUIRED",
            "填写已有 OpenViking 库、专用目录及固定 KMS Secret 版本引用。",
            "conditional",
            via,
        )
    else:
        ctx.add(
            "s04.openviking",
            "will_discover",
            "REFERENCE_READBACK_REQUIRED",
            "入口校验引用格式并只读确认库、数据用户及 KMS 版本。",
            "conditional",
            via,
        )
    identity = refs.get("identity")
    uid_fields = ("pool_uid", "user_a_uid", "user_b_uid")
    identity_inputs = ["references.identity." + k for k in uid_fields]
    if (
        not isinstance(identity, dict)
        or set(identity) != set(uid_fields)
        or not all(
            isinstance(v, str)
            and re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", v)
            for v in identity.values()
        )
        or identity["user_a_uid"] == identity["user_b_uid"]
    ):
        ctx.add(
            "s04.identity",
            "blocked",
            "S04_CUSTOMER_IDENTITY_REFERENCES_REQUIRED",
            "提供现有 UserPool UUID 和同池两名不同用户的 UUID。",
            "required",
            identity_inputs,
        )
    else:
        ctx.add(
            "s04.identity",
            "will_discover",
            "REFERENCE_READBACK_REQUIRED",
            "入口只读确认已启用的用户池和两名已确认的用户。",
            "required",
            identity_inputs,
        )
    if ctx.mode in ("deploy", "verify"):
        required = ["S04_LOGIN_A_PASSWORD", "S04_LOGIN_B_PASSWORD"]
        missing = [key for key in required if not ctx.env.get(key)]
        ctx.add(
            "s04.login-passwords",
            "missing" if missing else "satisfied",
            "S04_CUSTOMER_LOGIN_PASSWORDS_REQUIRED"
            if missing
            else "CREDENTIAL_ENV_PRESENT",
            "通过验收进程的私有环境注入两位用户的密码。",
            "required",
            missing or required,
        )
    if ctx.mode != "deploy":
        return
    network = refs.get("network") if isinstance(refs.get("network"), dict) else {}
    wanted = (
        (
            "s04.network",
            ["references.network.vpc_id", "references.network.subnet_id"],
            all(network.get(f) for f in ("vpc_id", "subnet_id")),
        ),
        (
            "s04.session-store",
            ["references.session_store_id"],
            bool(refs.get("session_store_id")),
        ),
    )
    create = ctx.has("--allow-create-foundation")
    for item, via, present in wanted:
        if item in ctx.handled:
            continue
        if present:
            ctx.add(
                item,
                "will_discover",
                "REFERENCE_READBACK_REQUIRED",
                "显式引用由入口云端只读核对。",
                "conditional",
                via,
            )
        elif create:
            ctx.add(
                item,
                "will_create",
                "S04_FOUNDATION_CREATE_ALLOWED",
                "已传 --allow-create-foundation，缺项在范围授权内创建。",
                "conditional",
                via,
            )
        else:
            ctx.add(
                item,
                "missing",
                "S04_FOUNDATION_INPUTS_REQUIRED",
                "填写引用；或先 --mode plan 预览，确认创建范围后传 --allow-create-foundation。",
                "conditional",
                via,
            )


def check_s05(ctx):
    if ctx.case != "s05":
        return
    zone = ctx.value("--sandbox-zone")
    region = _resolved_region(ctx)
    if zone and not re.fullmatch(re.escape(region) + r"-[a-z0-9]+", zone):
        ctx.add(
            "s05.sandbox-zone",
            "blocked",
            "S05_ZONE_FORMAT",
            "--sandbox-zone 须以目标地域开头，如 cn-beijing-a。",
            "optional",
            ["--sandbox-zone"],
        )
    quota = ctx.value("--token-quota")
    if quota is not None and not (quota.isdigit() and 0 < int(quota) <= 1000):
        ctx.add(
            "tooling.token-quota",
            "blocked",
            "S05_QUOTA_BOUNDARY",
            "S05 的 --token-quota 须在 1–1000。",
            "optional",
            ["--token-quota"],
        )
    if ctx.has("--plan-approval") and ctx.has("--deployment-approval"):
        ctx.add(
            "auth.plan-approval",
            "blocked",
            "S05_APPROVAL_MODES_CONFLICT",
            "--plan-approval 与 --deployment-approval 只能用一个。",
            "optional",
        )
    if ctx.config_state != "ok":
        return
    cfg = ctx.config
    if not isinstance(cfg, dict) or set(cfg) - {
        "sandbox_network",
        "sandbox_project_name",
        "cloud_build",
        "runtime_role",
    }:
        return ctx.add(
            "s05.references",
            "blocked",
            "S05_REFERENCE_FIELDS_INVALID",
            "引用文件只允许 sandbox_network、sandbox_project_name、cloud_build、runtime_role。",
            "optional",
            ["--config"],
        )
    network = cfg.get("sandbox_network")
    if network is not None and not (
        isinstance(network, dict)
        and set(network) == {"vpc_id", "subnet_ids", "security_group_ids"}
    ):
        ctx.add(
            "s05.sandbox-network",
            "blocked",
            "S05_NETWORK_REFERENCE_INVALID",
            "sandbox_network 须同时含 vpc_id、subnet_ids、security_group_ids。",
            "optional",
        )
    build = cfg.get("cloud_build")
    if (
        isinstance(build, dict)
        and "cp_pipeline_id" in build
        and "cp_workspace_id" not in build
    ):
        ctx.add(
            "s05.cloud-build",
            "blocked",
            "CP_REFERENCE_PAIR_REQUIRED",
            "cloud_build.cp_pipeline_id 须同时给 cp_workspace_id。",
            "optional",
        )
    role = cfg.get("runtime_role")
    if role is not None and not (
        isinstance(role, str) and re.fullmatch(r"[A-Za-z0-9+=,.@_-]{1,64}", role)
    ):
        ctx.add(
            "s05.runtime-role",
            "blocked",
            "S05_ROLE_REFERENCE_INVALID",
            "runtime_role 不是有效角色名。",
            "optional",
        )
    project = cfg.get("sandbox_project_name")
    if project is not None and not (
        isinstance(project, str)
        and len(project) <= 64
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", project)
        and project.lower() != "default"
    ):
        ctx.add(
            "s05.sandbox-project",
            "blocked",
            "S05_PROJECT_REFERENCE_INVALID",
            "sandbox_project_name 须为非 default 的有效 IAM Project 名。",
            "optional",
        )


def check_s06(ctx):
    if ctx.case != "s06":
        return
    business = [
        f
        for f in (
            "--app-id",
            "--tenant-key",
            "--employee",
            "--configuration-kms-keyring",
        )
        if ctx.has(f)
    ]
    if ctx.component == "bot":
        if ctx.has("--vpc-id") or ctx.has("--subnet-id"):
            ctx.add(
                "s06.foundation-network",
                "blocked",
                "S06_BOT_NETWORK_USE_CONFIG",
                "Bot 的网络写在配置 vpc_id/subnet_id 中，不用 CLI。",
                "optional",
                ["--vpc-id", "--subnet-id"],
            )
    else:
        if ctx.mode == "verify":
            ctx.add(
                "s06.component",
                "blocked",
                "S06_FOUNDATION_VERIFY_MODE_UNSUPPORTED",
                "foundation 组件不支持 --mode verify。",
                "optional",
                ["--component", "--mode"],
            )
        if ctx.has("--vpc-id") != ctx.has("--subnet-id"):
            ctx.add(
                "s06.foundation-network",
                "blocked",
                "S06_NETWORK_REFERENCE_PAIR",
                "--vpc-id 与 --subnet-id 必须成对。",
                "optional",
                ["--vpc-id", "--subnet-id"],
            )
    if ctx.config_path and business:
        return ctx.add(
            "s06.config",
            "blocked",
            "S06_CUSTOMER_CONFIG_CONFLICT",
            "--config 与生成私有配置的 CLI 参数只能选一种。",
            "conditional",
            ["--config", *business],
        )
    if ctx.component != "bot":
        return
    if not ctx.config_path and not business:
        return ctx.add(
            "s06.config",
            "missing",
            "S06_CUSTOMER_CONFIG_REQUIRED",
            "提供 --config <私有 JSON>，或传 --app-id、--tenant-key 和一至两次 --employee OPEN_ID:REGION。",
            "conditional",
            ["--config", "--app-id", "--tenant-key", "--employee"],
        )
    secret_source = {}
    if not ctx.config_path:
        employees = ctx.opts.get("--employee") or []
        if not (
            ctx.value("--app-id")
            and ctx.value("--tenant-key")
            and 1 <= len(employees) <= 2
            and all(":" in e for e in employees)
        ):
            ctx.add(
                "s06.config",
                "missing",
                "S06_CUSTOMER_BUSINESS_INPUT_REQUIRED",
                "需要 --app-id、--tenant-key 和一至两次 --employee OPEN_ID:REGION。",
                "conditional",
                business,
            )
        else:
            ctx.add(
                "s06.employees",
                "will_discover",
                "S06_EMPLOYEES_READBACK",
                "员工身份与地域由入口生成私有配置后校验并在登记时读回。",
                "conditional",
                ["--employee"],
            )
    elif ctx.config_state == "ok":
        cfg = ctx.config
        required = {"schema_version", "app_id", "tenant_key", "employees"}
        if not (
            isinstance(cfg, dict)
            and required <= set(cfg)
            and cfg.get("schema_version") == 1
        ):
            return ctx.add(
                "s06.config",
                "blocked",
                "S06_CUSTOMER_CONFIG_FIELDS",
                "配置须含 schema_version: 1、app_id、tenant_key、employees。",
                "conditional",
                ["--config"],
            )
        employees = cfg["employees"]
        if not (
            isinstance(employees, list)
            and 1 <= len(employees) <= 2
            and all(
                isinstance(e, dict)
                and {"open_id", "region"} <= set(e) <= {"open_id", "region", "tools"}
                and isinstance(e["open_id"], str)
                and re.fullmatch(r"ou_[A-Za-z0-9_-]+", e["open_id"])
                and isinstance(e["region"], str)
                and e["region"] in {"北京", "上海", "华北", "华东"}
                and (
                    "tools" not in e
                    or isinstance(e["tools"], list)
                    and e["tools"]
                    and all(isinstance(t, str) for t in e["tools"])
                    and len(set(e["tools"])) == len(e["tools"])
                    and set(e["tools"])
                    <= {"monthly_sales_beijing", "monthly_sales_shanghai"}
                )
                for e in employees
            )
            and len({e["open_id"] for e in employees}) == len(employees)
        ):
            ctx.add(
                "s06.employees",
                "blocked",
                "S06_EMPLOYEE_SCOPE_INVALID",
                "employees 须为一至两位不同员工（ou_…），region 为北京或上海（兼容华北／华东，可相同），tools 为城市工具的非空、无重复白名单。",
                "conditional",
                ["employees"],
            )
        for left, right, code in (
            ("subnet_id", "vpc_id", "S06_NETWORK_REFERENCE_PAIR"),
            ("connection_uid", "user_pool_uid", "S06_IDP_REFERENCE_PAIR"),
            ("cp_pipeline_id", "cp_workspace_id", "CP_REFERENCE_PAIR_REQUIRED"),
        ):
            if left in cfg and right not in cfg:
                ctx.add(
                    "s06.config",
                    "blocked",
                    code,
                    f"配置 {left} 须同时给 {right}。",
                    "conditional",
                    [left, right],
                )
        if "app_secret_file" in cfg and "app_secret_env" in cfg:
            return ctx.add(
                "s06.app-secret",
                "blocked",
                "S06_SECRET_REFERENCE_CONFLICT",
                "app_secret_file 与 app_secret_env 只能配置一个。",
                "conditional",
                ["app_secret_file", "app_secret_env"],
            )
        secret_source = {
            k: cfg[k] for k in ("app_secret_file", "app_secret_env") if k in cfg
        }
    else:
        return
    if ctx.mode in ("deploy", "preflight"):
        config = ctx.config if ctx.config_path else {}
        if not (
            {"configuration_bootstrap", "configuration_kms_keyring"} & config.keys()
            or ctx.value("--configuration-kms-keyring")
        ):
            ctx.add(
                "s06.sealed-configuration",
                "missing",
                "S06_ENCRYPTED_CONFIGURATION_REQUIRED",
                "通过私有配置提供 configuration_bootstrap 或 configuration_kms_keyring。",
                "conditional",
                [
                    "configuration_bootstrap",
                    "configuration_kms_keyring",
                    "--configuration-kms-keyring",
                ],
            )
    if "app_secret_file" in secret_source:
        target = secret_source["app_secret_file"]
        if not (isinstance(target, str) and Path(target).is_absolute()):
            return ctx.add(
                "s06.app-secret",
                "blocked",
                "S06_PRIVATE_SECRET_FILE_REQUIRED",
                "app_secret_file 须为绝对路径。",
                "conditional",
                ["app_secret_file"],
            )
        issue = _private_file_issue(target, max_size=1024 * 1024, allow_repo=False)
        if issue:
            return ctx.add(
                "s06.app-secret",
                "blocked",
                "S06_APP_SECRET_FILE_PRIVATE_REQUIRED",
                f"app_secret_file {REASON_TEXT[issue]}（入口会报 SCOPE_AUTHORIZATION_FILE）。",
                "conditional",
                ["app_secret_file"],
            )
        return ctx.add(
            "s06.app-secret",
            "satisfied",
            "CREDENTIAL_FILE_PRESENT",
            "AppSecret 通过私有文件提供（未读取内容）。",
            "conditional",
            ["app_secret_file"],
        )
    name = secret_source.get("app_secret_env", "FEISHU_APP_SECRET")
    if not (isinstance(name, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", name)):
        return ctx.add(
            "s06.app-secret",
            "blocked",
            "S06_SECRET_ENV_INVALID",
            "app_secret_env 不是合法变量名。",
            "conditional",
            ["app_secret_env"],
        )
    if ctx.env.get(name, "").strip():
        ctx.add(
            "s06.app-secret",
            "satisfied",
            "CREDENTIAL_ENV_PRESENT",
            "AppSecret 已通过环境变量注入。",
            "conditional",
            [name],
        )
    else:
        if "app_secret_env" not in secret_source and ctx.value("--lark-profile"):
            return ctx.add(
                "s06.app-secret",
                "will_discover",
                "S06_LARK_SECRET_PREPARATION_REQUIRED",
                "入口先核对选定 CLI profile 的 App ID，再安全取用该应用已存凭据并向飞书验证；doctor 不读取秘密。无法取用时返回具体阻断码。",
                "conditional",
                ["--lark-profile"],
            )
        ctx.add(
            "s06.app-secret",
            "missing",
            "S06_APP_SECRET_REQUIRED",
            f"优先传 --lark-profile 安全取用已存应用凭据（不配置 app_secret_env）；也可私有注入 {name}，或用 app_secret_file 指向仓库外 0600 文件。",
            "conditional",
            [name],
        )


def _f01_stage(ctx):
    raw = ctx.value("--stage")
    if raw is not None:
        return int(raw) if raw in ("1", "2") else None
    if ctx.mode == "verify-revoked":
        return 2
    if (
        ctx.mode not in ("init", "wizard")
        and isinstance(ctx.config, dict)
        and set(ctx.config)
        & {
            "issuer",
            "discovery_url",
            "client_id",
            "runtime_id",
            "gateway_url",
            "request_body",
        }
    ):
        return 2
    return 1


def check_f01(ctx):
    if ctx.case != "f01":
        return
    if ctx.stage is None:
        return ctx.add(
            "f01.stage",
            "blocked",
            "F01_STAGE_INVALID",
            "--stage 只能是 1 或 2。",
            "optional",
            ["--stage"],
        )
    mode, stage = ctx.mode, ctx.stage
    if ctx.has("--users-file") and (mode != "wizard" or not ctx.config_path):
        ctx.add(
            "f01.users-file",
            "blocked",
            "F01_WIZARD_CONFIG_REQUIRED",
            "--users-file 只用于 --mode wizard 且须带 --config。",
            "optional",
            ["--users-file"],
        )
    if ctx.has("--token-file") and (
        stage != 2 or mode not in ("verify", "verify-revoked")
    ):
        ctx.add(
            "f01.token-file",
            "blocked",
            "F01_TOKEN_FILE_MODE_INVALID",
            "--token-file 只用于 Stage 2 的 verify 或 verify-revoked。",
            "conditional",
            ["--token-file"],
        )
    if ctx.has("--provider-schema"):
        if mode != "init":
            ctx.add(
                "f01.provider-schema",
                "blocked",
                "F01_PROVIDER_SCHEMA_MODE_INVALID",
                "--provider-schema 只用于 --mode init。",
                "optional",
                ["--provider-schema"],
            )
        elif stage != 2:
            ctx.add(
                "f01.provider-schema",
                "blocked",
                "F01_PROVIDER_SCHEMA_STAGE_INVALID",
                "--provider-schema 只用于 --stage 2。",
                "optional",
                ["--provider-schema"],
            )
    if (
        (mode == "verify-revoked") != ctx.has("--baseline")
        and stage == 2
        and mode not in ("init",)
    ):
        ctx.add(
            "f01.baseline",
            "missing" if mode == "verify-revoked" else "blocked",
            "F01_BASELINE_PARAMETER_INVALID",
            "verify-revoked 须传 --baseline <首次验收 JSON>，其他模式不传。",
            "conditional",
            ["--baseline"],
        )
    if mode == "wizard" and stage != 1:
        ctx.add(
            "f01.stage",
            "blocked",
            "F01_WIZARD_STAGE_INVALID",
            "wizard 只用于 Stage 1。",
            "optional",
            ["--stage"],
        )
    if mode == "verify-revoked" and stage == 1:
        ctx.add(
            "f01.stage",
            "blocked",
            "F01_STAGE1_MODE_INVALID",
            "Stage 1 没有 verify-revoked。",
            "optional",
        )
    if not ctx.config_path:
        if mode in ("init", "wizard", "destroy"):
            ctx.add(
                "f01.config",
                "satisfied",
                "F01_GUIDE_ONLY",
                "未带配置时只输出准备清单。",
                "conditional",
                ["--config"],
            )
        else:
            ctx.add(
                "f01.config",
                "missing",
                "F01_CONFIG_REQUIRED",
                "preflight/verify 须传 --config <私有 JSON>。",
                "conditional",
                ["--config"],
            )
        return
    if ctx.config_state != "ok" or not isinstance(ctx.config, dict):
        return
    keys = set(ctx.config)
    if stage == 1:
        need = {
            "init": {"user_pool_uid", "pool_name"},
            "wizard": {"user_pool_uid", "pool_name", "account_id"},
            "preflight": {"user_pool_uid", "pool_name", "account_id", "user_ids"},
            "verify": {"user_pool_uid", "pool_name", "account_id", "user_ids"},
        }.get(mode, set())
        code = (
            "F01_INIT_INPUTS_REQUIRED"
            if mode == "init"
            else "F01_STAGE1_INPUTS_REQUIRED"
        )
        missing = sorted(need - keys)
        if missing:
            ctx.add(
                "f01.pool",
                "missing",
                code,
                "配置缺少字段：" + "、".join(missing) + "。",
                "conditional",
                missing,
            )
        return
    if mode == "init":
        ctx.add(
            "f01.stage2-consumer-reference",
            "unknown",
            "F01_STAGE2_CONSUMER_REFERENCE",
            "在 Terraform 变量中提供 S01 consumer_reference 两个 ID，核对镜像和角色取密权限。",
            "conditional",
            ["consumer_reference"],
        )
        return
    missing = sorted({"issuer", "discovery_url", "client_id"} - keys)
    if missing:
        ctx.add(
            "f01.stage2-userpool",
            "missing",
            "F01_USERPOOL_INPUTS_REQUIRED",
            "配置缺少字段：" + "、".join(missing) + "。",
            "conditional",
            missing,
        )
    if mode in ("verify", "verify-revoked"):
        missing = sorted({"runtime_id", "gateway_url", "request_body"} - keys)
        if missing:
            ctx.add(
                "f01.stage2-runtime",
                "missing",
                "F01_RUNTIME_INPUTS_REQUIRED",
                "配置缺少字段：" + "、".join(missing) + "。",
                "conditional",
                missing,
            )
        if "gateway_audit" not in keys:
            ctx.add(
                "f01.gateway-audit",
                "missing",
                "F01_DENIAL_AUDIT_CONFIG_REQUIRED",
                "配置补 gateway_audit.gateway_instance_id 和 gateway_audit.topic_id（专属 Gateway 与其 TLS 日志 Topic）。",
                "conditional",
                ["gateway_audit"],
            )
        if "deployment_readback" not in keys:
            ctx.add(
                "f01.deployment-readback",
                "missing",
                "F01_DEPLOYMENT_READBACK_CONFIG_REQUIRED",
                "配置补 deployment_readback 的 expected_account_id、delivery_run、binding_id 和 namespace_name。",
                "conditional",
                ["deployment_readback"],
            )
        check_f01_tokens(ctx)


def check_f01_tokens(ctx):
    """Mirror resolve_stage2_tokens(): two env tokens, a token file, or automatic login."""
    present = [n for n in F01_TOKENS if ctx.env_present(n)]
    token_file = ctx.value("--token-file")
    if len(present) == 1:
        return ctx.add(
            "f01.tokens",
            "blocked",
            "F01_TWO_USER_TOKENS_REQUIRED",
            "F01_ALLOWED_TOKEN 与 F01_UNGRANTED_TOKEN 须同时注入，或都不注入。",
            "optional",
            list(F01_TOKENS),
        )
    if present:
        return ctx.add(
            "f01.tokens",
            "satisfied",
            "CREDENTIAL_ENV_PRESENT",
            "两位用户 Token 已注入。",
            "optional",
            list(F01_TOKENS),
        )
    if token_file and Path(token_file).expanduser().exists():
        issue = _private_file_issue(token_file, allow_repo=True)
        return ctx.add(
            "f01.token-file",
            "blocked" if issue else "satisfied",
            "F01_TOKEN_FILE_PERMISSIONS_INVALID" if issue else "F01_TOKEN_FILE_PRESENT",
            f"--token-file {REASON_TEXT[issue]}。"
            if issue
            else "复用 Token 私有文件（未读取内容）。",
            "conditional",
            ["--token-file"],
        )
    if ctx.mode == "verify-revoked":
        return ctx.add(
            "f01.token-file",
            "missing",
            "F01_SAME_TOKEN_REQUIRED",
            "传首次 verify 写入的 --token-file <0600 JSON>，或注入 F01_ALLOWED_TOKEN 和 F01_UNGRANTED_TOKEN。",
            "conditional",
            ["--token-file", *F01_TOKENS],
        )
    absent = [n for n in F01_LOGIN if not ctx.env_present(n)]
    if absent:
        return ctx.add(
            "f01.login-credentials",
            "missing",
            "F01_OIDC_LOGIN_CREDENTIALS_REQUIRED",
            "私有注入 "
            + "、".join(absent)
            + "（两位测试用户），或注入 F01_ALLOWED_TOKEN 和 F01_UNGRANTED_TOKEN。",
            "conditional",
            list(F01_LOGIN),
        )
    ctx.add(
        "f01.login-credentials",
        "will_discover",
        "F01_AUTOMATIC_LOGIN",
        "入口自动 PKCE 登录取得两个 Token；未注入 F01_CLIENT_SECRET 时用火山凭据只读取得。",
        "conditional",
        list(F01_LOGIN),
    )


# Generic per-catalog-item fallbacks for items no specific check handled.
CONDITIONAL_SKIP = {
    "auth.deployment-authorization",
    "cloud.session-token",
    "s02.baseline-endpoint",
    "s02.baseline-auth",
    "s04.allow-create-foundation",
    "s04.local-ark",
    "s04.network",
    "s04.session-store",
    "s04.openviking",
    "s06.config",
    "s06.app-id",
    "s06.tenant-key",
    "s06.employees",
    "s06.app-secret",
    "local.run-dir",
}


def _provided(ctx, provision):
    if provision.kind == "cli":
        return ctx.has(provision.name)
    if provision.kind in ("env", "env_file"):
        return provision.name in ctx.env
    if provision.kind == "config":
        return (
            isinstance(ctx.config, dict)
            and _get(ctx.config, provision.name) is not None
        )
    return False


def check_catalog(ctx):
    for item in catalog.inputs_for(ctx.case):
        if (
            item.id in ctx.handled
            or item.id in CONDITIONAL_SKIP
            or item.id.startswith("f01.")
        ):
            continue
        if item.id == "auth.plan-approval" and not ctx.has("--plan-approval"):
            continue  # legacy path; only reported when used
        if item.id.startswith("cloud.") or item.id.startswith("environment."):
            continue
        if item.modes and ctx.mode not in item.modes:
            continue
        if (
            ctx.case == "s06"
            and item.condition.startswith("component=")
            and not item.condition.startswith("component=" + ctx.component)
        ):
            continue
        via = [p.name for p in item.provide]
        provided = [p.name for p in item.provide if _provided(ctx, p)]
        if provided:
            if item.category == "resources":
                children = {
                    "--model-provider-id": "模型供应商",
                    "--namespace": "CR 命名空间",
                    "--tos-bucket": "TOS 桶",
                    "--cp-pipeline-id": "Code Pipeline 流水线",
                    "--cp-workspace-id": "Code Pipeline 工作区",
                }
                pending = [
                    children[flag]
                    for flag in via
                    if flag in children and flag not in provided
                ]
                hint = "显式引用需由入口云端只读核对，doctor 不判断其存在性。"
                if (
                    ctx.case in ("s01", "s02")
                    and item.on_omit == "create-within-authorization"
                    and pending
                    and ctx.mode in ("deploy", "preflight", "check")
                    and not ctx.config
                ):
                    hint += "缺省将新建：" + "、".join(pending) + "。"
                ctx.add(
                    item.id,
                    "will_discover",
                    "REFERENCE_READBACK_REQUIRED",
                    hint,
                    item.requirement,
                    provided,
                )
            else:
                ctx.add(
                    item.id,
                    "satisfied",
                    "INPUT_PROVIDED",
                    "已提供。",
                    item.requirement,
                    provided,
                )
            continue
        if item.requirement == "required":
            ctx.add(
                item.id,
                "missing",
                "INPUT_REQUIRED",
                f"提供 {item.title}：{'；'.join(p.label() for p in item.provide)}。",
                item.requirement,
                via,
            )
        elif item.on_omit == "discover":
            note = "；".join(
                part
                for part in item.omit_note.split("；")
                if part and not re.search(r"[A-Z][A-Z0-9_]{5,}", part)
            )
            ctx.add(
                item.id,
                "will_discover",
                "WILL_DISCOVER",
                "省略时入口只读发现" + (f"；{note}" if note else "") + "。",
                item.requirement,
                via,
            )
        elif item.on_omit == "create-within-authorization":
            ctx.add(
                item.id,
                "will_create",
                "WILL_CREATE_WITHIN_AUTHORIZATION",
                item.omit_note or "省略时进入创建计划，须在范围授权内。",
                item.requirement,
                via,
            )
        elif item.requirement == "optional":
            ctx.add(
                item.id,
                "satisfied",
                "DEFAULT_APPLIED",
                f"使用默认：{item.default}。" if item.default else "未使用，可省略。",
                item.requirement,
                via,
            )
        else:
            ctx.add(
                item.id,
                "unknown",
                "CONDITION_NOT_DECIDABLE_OFFLINE",
                f"条件：{item.condition}；离线无法判断是否需要。",
                item.requirement,
                via,
            )


def check_model_key(ctx):
    if ctx.case not in catalog.MODEL:
        return
    if ctx.case in ("s01", "s02"):
        if not ctx.value("--model-provider-id") and not ctx.config:
            ctx.add(
                "model.ark-api-key",
                "will_discover",
                "MODEL_KEY_VIA_GETAPIKEY",
                "新建供应商时，预览入口在授权后向 Ark 取得目标模型临时 Key。须允许 Ark GetApiKey；不手填 Key。",
                "conditional",
                ["--model-provider-id"],
            )
        return
    if ctx.env_present("ARK_API_KEY"):
        ctx.add(
            "model.ark-api-key",
            "satisfied",
            "CREDENTIAL_ENV_PRESENT",
            "ARK_API_KEY 已注入。",
            "conditional",
            ["ARK_API_KEY"],
        )
    else:
        ctx.add(
            "model.ark-api-key",
            "will_discover",
            "MODEL_KEY_VIA_GETAPIKEY",
            "复用完整路由时不需要；新建方舟供应商时入口用部署身份调用 Ark GetApiKey，失败再私有注入 ARK_API_KEY。",
            "conditional",
            ["ARK_API_KEY"],
        )


# --------------------------------------------------------------------------- entry points


def run_doctor(
    case,
    options=None,
    env=None,
    config_path=None,
    *,
    now=None,
    python_version=None,
    which=None,
    host=None,
):
    """Return the readiness report dict. Pure read-only; never prints."""
    case = str(case).lower()
    if case not in catalog.CASES:
        raise ValueError("UNKNOWN_CASE")
    ctx = Context(
        case,
        options,
        os.environ if env is None else env,
        config_path,
        now,
        sys.version_info if python_version is None else python_version,
        shutil.which if which is None else which,
        _host_tag() if host is None else host,
    )
    check_option_conflicts(ctx)
    check_mode(ctx)
    load_config(ctx)
    if case == "f01":
        ctx.stage = _f01_stage(ctx)
    check_environment(ctx)
    check_pairs(ctx)
    check_cloud_credentials(ctx)
    check_target(ctx)
    check_cloud_preflight(ctx)
    check_run_dir(ctx)
    check_profile(ctx)
    check_authorization(ctx)
    check_model_key(ctx)
    check_s04(ctx)
    check_s05(ctx)
    check_s06(ctx)
    check_f01(ctx)
    check_catalog(ctx)

    statuses = [c.status for c in ctx.checks]
    overall = (
        "blocked"
        if "blocked" in statuses
        else "needs-input"
        if "missing" in statuses
        else "ready"
    )
    order = {name: index for index, name in enumerate(STATUSES)}
    checks = sorted(ctx.checks, key=lambda c: order[c.status])
    cloud_ran = "preflight.credentials" in ctx.handled
    not_verified = [
        "云端资源存在性、归属与就绪状态（will_discover）",
        "Provider 安装和 Schema"
        if case in ("s01", "s02")
        else "Provider 摘要与发行清单",
        "授权与保存计划的逐项匹配",
    ]
    if not cloud_ran:
        not_verified.insert(1, "凭据是否有效及权限范围")
    extra = {}
    if case in ("s01", "s02"):
        from engine.bootstrap.readiness import summary

        extra["readiness"] = summary(
            case,
            checks=checks,
            config=_get(ctx.config, "terraform"),
            budget=ctx.authorized_budget or ctx.has("--budget-cny"),
        )
    return {
        **extra,
        "schema_version": SCHEMA_VERSION,
        "kind": "doctor",
        "case": case,
        "mode": ctx.mode,
        **({"component": ctx.component} if case == "s06" else {}),
        **({"stage": ctx.stage} if case == "f01" else {}),
        "status": overall,
        "exit_code": EXIT_CODES[overall],
        "offline": not cloud_ran,
        "summary": {name: statuses.count(name) for name in STATUSES},
        "checks": [c.to_json() for c in checks],
        "next_step": next_step(case, ctx.mode, overall),
        "not_verified": not_verified,
    }


def launch_blockers(case, argv):
    """Reuse local validation before bootstrap. No writes, including authorization ledgers."""
    options = parse_options(case, argv)
    result = run_doctor(case, options)
    if result["status"] != "ready":
        readiness = result["readiness"]
        return {
            "schema_version": 1,
            "status": "blocked",
            "code": readiness["blockers"][0]["code"],
            "readiness": readiness,
        }
    return None


def next_step(case, mode, overall):
    """The command to run next; options are left as a placeholder, never echoed."""
    same = "<同样的选项>"
    if overall != "ready":
        return f"补齐上面的缺失项、解除阻断后重新运行：python3 deploy.py {case} --doctor {same}"
    if case != "f01" and mode == "deploy":
        return (
            f"先预检：python3 deploy.py {case} --mode preflight {same}；"
            f"通过后部署：python3 deploy.py {case} {same}"
        )
    return f"python3 deploy.py {case} --mode {mode} {same}"


def render_text(report):
    """Conclusion first, then missing -> blocked -> will create -> will discover -> satisfied."""
    label = {
        "missing": "缺失",
        "blocked": "阻断",
        "will_create": "将创建",
        "will_discover": "将发现",
        "unknown": "待确认",
        "satisfied": "已满足",
    }
    head = {"ready": "就绪", "blocked": "阻断", "needs-input": "需要补充输入"}[
        report["status"]
    ]
    titles = {
        item.id: item.title for item in catalog.inputs_for(report["case"])
    } | TITLES
    summary = "、".join(
        f"{label[name]} {count}" for name, count in report["summary"].items() if count
    )
    extra = "".join(f"，{k}={report[k]}" for k in ("component", "stage") if k in report)
    lines = [
        f"{report['case'].upper()} doctor：{head}（{summary}；mode={report['mode']}{extra}；"
        f"退出码 {report['exit_code']}）"
    ]
    for status in STATUSES:
        rows = [c for c in report["checks"] if c["status"] == status]
        if not rows:
            continue
        lines.append(f"\n{label[status]}（{len(rows)}）")
        for row in rows:
            title = titles.get(row["id"], row["id"])
            if status == "missing":
                lines.append(f"  - {title}（{row['code']}）")
                lines.append(f"      怎么补：{row['hint']}")
            elif status == "blocked":
                lines.append(f"  - {title}（{row['code']}）：{row['hint']}")
            else:
                lines.append(f"  - {title}：{row['hint']}")
    if "readiness" in report:
        readiness = report["readiness"]
        lines.append(
            f"\n部署条件 {readiness['deployability']}（doctor 只判断本地输入）"
        )
        for action in readiness["follow_up"]:
            lines.append(f"  - {action['owner']}（{action['code']}）{action['hint']}")
    lines.append(f"\n下一步：{report['next_step']}")
    lines.append("离线检查未覆盖：" + "；".join(report["not_verified"]) + "。")
    return "\n".join(lines) + "\n"


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0].lower() not in catalog.CASES:
        print(
            json.dumps(
                {
                    "schema_version": SCHEMA_VERSION,
                    "status": "blocked",
                    "code": "DOCTOR_USAGE",
                    "usage": "doctor.py <f01|s01..s06> [--json] [场景选项...]",
                }
            ),
            file=sys.stderr,
        )
        return USAGE_EXIT
    case, rest = argv[0].lower(), argv[1:]
    as_json = "--json" in rest
    rest = [a for a in rest if a != "--json"]
    report = run_doctor(case, parse_options(case, rest))
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(render_text(report), end="")
    return report["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
