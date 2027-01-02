"""Structured customer input catalog for F01 and S01-S06.

Every entry points at the code or document that defines it (``refs``). The
catalog is data only: it reads no files, environment variables or cloud APIs.
Standard library only; no imports from other ``engine`` modules, so the root
``deploy.py --dependencies`` works without any cloud SDK installed.

Rendering:
    render_text(case)  -> grouped checklist for people (required first)
    render_json(case)  -> machine-readable dict with ``schema_version``

Rules shared by the root entry and doctor:
    shared_input_issue(case, argv) -> first value conflict or paired-flag issue
    pair_issues(case, present)     -> every paired-flag issue
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, replace
import json

SCHEMA_VERSION = 1
CASES = ("f01", "s01", "s02", "s03", "s04", "s05", "s06")
SCENARIOS = CASES[1:]
REQUIREMENTS = ("required", "conditional", "optional")
ON_OMIT = ("discover", "create-within-authorization", "default", "blocked")
KINDS = ("cli", "config", "env", "env_file", "terraform_var")

# Modes accepted by each case's parser (code is authoritative).
MODES = {
    "f01": ("init", "wizard", "preflight", "verify", "verify-revoked", "destroy"),
    "s01": ("deploy", "check", "preflight", "verify", "destroy"),
    "s02": (
        "deploy",
        "check",
        "preflight",
        "prepare-dependencies",
        "verify",
        "destroy",
        "rollback",
    ),
    "s03": ("deploy", "preflight", "verify", "destroy"),
    "s04": ("deploy", "preflight", "plan", "verify", "destroy"),
    "s05": ("deploy", "preflight", "plan", "verify", "destroy"),
    "s06": ("deploy", "preflight", "verify", "destroy", "feishu-setup"),
}
DEFAULT_MODE = {"f01": "preflight", **{case: "deploy" for case in SCENARIOS}}

# Files that define each case's CLI. Root deploy.py forwards unknown flags to
# these parsers; the consistency test fails if a declared parser disappears.
PARSER_FILES = {
    "root": ("deploy.py",),
    "f01": ("samples/fundamentals/userpool-runtime/deploy.py",),
    "s01": (
        "samples/launch-new-basic/deploy.py",
        "samples/launch-new-basic/delivery/customer.py",
    ),
    "s02": (
        "samples/launch-existing-basic/deploy.py",
        "samples/launch-existing-basic/delivery/s02_replay.py",
    ),
    "s03": (
        "samples/launch-new-tool-mcp/deploy.py",
        "samples/launch-new-tool-mcp/delivery/delivery.py",
    ),
    "s04": (
        "samples/launch-new-knowledge-qa/deploy.py",
        "samples/launch-new-knowledge-qa/delivery/delivery.py",
    ),
    "s05": ("samples/launch-new-code-sandbox/delivery.py",),
    "s06": (
        "samples/launch-new-feishu-sales/deploy.py",
        "samples/launch-new-feishu-sales/customer_bot.py",
        "samples/launch-new-feishu-sales/delivery.py",
    ),
}

CATEGORIES = {
    "credentials": "凭据",
    "authorization": "授权",
    "target": "目标账号与地域",
    "local": "私有配置与运行目录",
    "business": "业务输入",
    "resources": "资源引用",
    "acceptance": "验收输入",
    "tooling": "工具覆盖与运行选项",
}

SETUP = ("engine/bootstrap/setup.py",)  # environment(): AK/SK and *_FILE
AUTHZ = ("engine/provision/authorization.py",)
MODEL_DEPS = ("engine/provision/model_dependencies.py",)
F01 = "samples/fundamentals/userpool-runtime/deploy.py"
F01_TF = "samples/fundamentals/userpool-runtime/terraform"
F01_LOGIN = "samples/fundamentals/userpool-runtime/stage2_login.py"
S02_REPLAY = "samples/launch-existing-basic/delivery/s02_replay.py"
S04_FOUNDATION = "samples/launch-new-knowledge-qa/delivery/customer_foundation.py"
S05_DELIVERY = "samples/launch-new-code-sandbox/delivery.py"
S06_BOT = "samples/launch-new-feishu-sales/customer_bot.py"
S06_SECRET = "samples/launch-new-feishu-sales/independent_delivery.py"
DOC = "docs/customer-deployment.md"


@dataclass(frozen=True)
class Provision:
    """One way to supply an input.

    kind: cli | config | env | env_file | terraform_var
    name: flag (``--region``), config path (``references.network.vpc_id``),
          environment variable or Terraform variable name.
    entry: files that define this name; empty for CLI flags means the case's
           parser files (root deploy.py forwards them).
    """

    kind: str
    name: str
    entry: tuple = ()

    def label(self):
        return (
            {
                "cli": "CLI",
                "config": "配置",
                "env": "环境变量",
                "env_file": "_FILE 变量",
                "terraform_var": "Terraform 变量",
            }[self.kind]
            + " "
            + self.name
        )


@dataclass(frozen=True)
class InputSpec:
    id: str
    title: str
    cases: tuple
    category: str
    requirement: str
    provide: tuple
    value_format: str
    source: str
    on_omit: str
    modes: tuple = ()  # empty = every mode of the case
    condition: str = ""
    default: str | None = None
    secret: bool = False
    private_file: bool = False  # value is a path to a private file/dir
    omit_note: str = ""
    refs: tuple = ()
    notes: str = ""

    def to_json(self, case):
        return {
            "id": self.id,
            "title": self.title,
            "category": self.category,
            "requirement": self.requirement,
            "condition": self.condition or None,
            "modes": list(self.modes) or list(MODES[case]),
            "provide": [
                {
                    "kind": p.kind,
                    "name": p.name,
                    **({"entry": list(p.entry)} if p.entry else {}),
                }
                for p in self.provide
            ],
            "value_format": self.value_format,
            "source": self.source,
            "secret": self.secret,
            "private_file": self.private_file,
            "on_omit": self.on_omit,
            "default": self.default,
            "omit_note": self.omit_note or None,
            "notes": self.notes or None,
            "refs": list(self.refs),
        }


def cli(name, *entry):
    return Provision("cli", name, tuple(entry))


def cfg(name, *entry):
    return Provision("config", name, tuple(entry))


def env(name, *entry):
    return Provision("env", name, tuple(entry))


def env_file(name, *entry):
    return Provision("env_file", name, tuple(entry))


def tfvar(name, *entry):
    return Provision("terraform_var", name, tuple(entry))


MODEL = ("s01", "s02", "s03", "s05")
BUILD = ("s01", "s02", "s03")
PROVIDER_PAIR_CODE = {
    "s04": "S04_PROVIDER_OVERRIDE_PAIR",
    "s05": "S05_PROVIDER_OVERRIDE_PAIR",
}
CONFIG = "--config"
LEGACY_SANDBOX_CONFIG = "--references-file"
PROVIDER_OVERRIDE = ("--provider-bin", "--provider-sha256")
MODEL_OPTIONS = ("--gateway-id", "--model-provider-id", "--model-name")
BUILD_OPTIONS = ("--cp-workspace-id", "--cp-pipeline-id")
IMAGE_OPTIONS = ("--registry", "--namespace")


def shared_input_names(case):
    """Options the root entry checks before forwarding to the case parser."""
    names = ["--mode"]
    if case == "s01":
        return names + [
            "--account-id",
            "--region",
            "--run-dir",
            "--terraform",
            "--gateway-id",
            "--model-provider-id",
            "--model-name",
            "--registry",
            "--namespace",
            "--repository",
            "--role-name",
            "--tos-bucket",
            "--cp-workspace-id",
            "--cp-pipeline-id",
            "--token-quota",
            "--original-endpoint",
            "--delivery-run",
        ]
    if case == "f01":
        names.extend(("--stage", "--users-file", "--provider-schema"))
    if case in (*SCENARIOS, "s07"):
        names.extend(
            ("--account-id", "--region", "--run-dir", "--terraform", *PROVIDER_OVERRIDE)
        )
    if case != "s03":
        names.append(CONFIG)
    if case in MODEL:
        names.extend((*MODEL_OPTIONS, *IMAGE_OPTIONS))
    if case in BUILD:
        names.extend(("--role-name", "--tos-bucket", *BUILD_OPTIONS))
    return names


def pair_issues(case, present, missing=None):
    """Paired-flag rules with stable codes; ``present`` is the set of supplied flags.

    ``missing(flag)`` decides whether the partner is absent (default: not in
    ``present``); the root entry passes a lenient check for abbreviations.
    """
    missing = missing or (lambda name: name not in present)
    rules = []
    if case in (*SCENARIOS, "s07"):
        rules.append(
            (
                PROVIDER_OVERRIDE,
                PROVIDER_PAIR_CODE.get(case, "PROVIDER_OVERRIDE_PAIR_REQUIRED"),
            )
        )
    if case in MODEL and case not in ("s01", "s02"):
        rules.append((MODEL_OPTIONS[:2], "MODEL_REFERENCE_PAIR_REQUIRED"))
    issues = [
        {"code": code, "inputs": [left, right]}
        for (left, right), code in rules
        if (left in present and missing(right)) or (right in present and missing(left))
    ]
    workspace, pipeline = BUILD_OPTIONS
    if case in BUILD and pipeline in present and missing(workspace):
        issues.append(
            {"code": "CP_REFERENCE_PAIR_REQUIRED", "inputs": [workspace, pipeline]}
        )
    if case in ("s01", "s02"):
        gateway, provider = MODEL_OPTIONS[:2]
        if provider in present and missing(gateway):
            issues.append(
                {"code": "MODEL_REFERENCE_PAIR_REQUIRED", "inputs": [gateway, provider]}
            )
        registry, namespace = IMAGE_OPTIONS
        if namespace in present and missing(registry):
            issues.append(
                {
                    "code": case.upper() + "_NAMESPACE_REQUIRES_REGISTRY_REFERENCE",
                    "inputs": [registry, namespace],
                }
            )
    return issues


def shared_input_issue(case, options):
    """Check explicit public inputs before any case starts its bootstrap.

    Returns the first issue as ``{"code", "inputs"}`` or None.
    """
    parser = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    for name in shared_input_names(case):
        flags = (
            (name, LEGACY_SANDBOX_CONFIG)
            if case == "s05" and name == CONFIG
            else (name,)
        )
        parser.add_argument(*flags, dest=name, action="append")
    parsed, remaining = parser.parse_known_args(list(options))
    supplied = vars(parsed)
    for name, values in supplied.items():
        if values and len(set(values)) > 1:
            return {"code": "SHARED_INPUT_VALUE_CONFLICT", "inputs": [name]}
    present = {name for name, values in supplied.items() if any(values or ())}

    def missing(name):
        # Some case parsers accept abbreviations. Leave those to the case so
        # the public entry does not change their meaning.
        return name not in present and not any(
            token.startswith("--") and name.startswith(token.partition("=")[0])
            for token in remaining
        )

    issues = pair_issues(case, present, missing)
    return issues[0] if issues else None


# Local environment the entry checks itself, before any cloud call.
ENVIRONMENT = {
    "f01": {"python": None, "terraform": False},
    "s01": {"python": (3, 10), "python_code": "PYTHON_310_REQUIRED", "terraform": True},
    "s02": {"python": (3, 10), "python_code": "PYTHON_310_REQUIRED", "terraform": True},
    "s03": {
        "python": (3, 12),
        "python_code": "S03_PYTHON_312_REQUIRED",
        "terraform": True,
    },
    "s04": {"python": (3, 9), "python_code": "PYTHON_39_REQUIRED", "terraform": True},
    "s05": {
        "python": (3, 12),
        "python_code": "S05_PYTHON_312_REQUIRED",
        "terraform": True,
    },
    "s06": {
        "python": (3, 12),
        "python_code": "S06_PYTHON_312_REQUIRED",
        "terraform": True,
    },
}
ENVIRONMENT_REFS = (
    "samples/launch-new-basic/deploy.py: PYTHON_39_REQUIRED, HOST_PLATFORM_UNSUPPORTED, terraform()",
    "samples/launch-new-tool-mcp/deploy.py: S03_PYTHON_312_REQUIRED",
    "samples/launch-new-code-sandbox/deploy.py: S05_PYTHON_312_REQUIRED",
    "samples/launch-new-feishu-sales/deploy.py: S06_PYTHON_312_REQUIRED",
)
SUPPORTED_HOSTS = ("darwin_amd64", "darwin_arm64", "linux_amd64")


def _items():
    out = []
    add = out.append

    # ---------------------------------------------------------------- S01-S06 common
    for key, title in (
        ("access-key", "火山引擎 AccessKey"),
        ("secret-key", "火山引擎 SecretKey"),
    ):
        name = "VOLCENGINE_" + key.replace("-", "_").upper()
        add(
            InputSpec(
                id="cloud." + key,
                title=title,
                cases=SCENARIOS,
                category="credentials",
                requirement="required",
                provide=(env(name, *SETUP), env_file(name + "_FILE", *SETUP)),
                value_format="字符串；环境变量与 _FILE 二选一，_FILE 指向仓库外、仅当前用户可读（无组/其他权限）、≤8192 字节的普通文件",
                source="目标账号管理员或执行环境的凭据管理系统；优先 IAM 角色短期凭证",
                secret=True,
                on_omit="blocked",
                omit_note="CLOUD_CREDENTIALS_REQUIRED",
                refs=(SETUP[0] + ": environment()", DOC + "#公共参数"),
            )
        )
    add(
        InputSpec(
            id="cloud.session-token",
            title="火山引擎 Session Token",
            cases=SCENARIOS,
            category="credentials",
            requirement="conditional",
            condition="使用临时（STS）凭据时",
            provide=(
                env("VOLCENGINE_SESSION_TOKEN", *SETUP),
                env_file("VOLCENGINE_SESSION_TOKEN_FILE", *SETUP),
            ),
            value_format="字符串；空字符串视为未提供",
            source="与 AK/SK 同一次签发的临时凭据",
            secret=True,
            on_omit="blocked",
            omit_note="临时凭据缺 Token 时云端调用失败",
            refs=(SETUP[0] + ": environment()", DOC + "#公共参数"),
        )
    )
    scope_provide = (
        cli("--deployment-authorization", "deploy.py"),
        env("AGENT_INFRA_DEPLOYMENT_AUTHORIZATION", *AUTHZ),
    )
    scope_format = "仓库外私有 JSON 路径，权限 0600；schema_version 1、environment non-production、scopes.<场景>.run_dir 指向 0700 目录"
    scope_source = "授权人确认账号、地域、场景、资源范围、预算和有效期后，由交付方按 docs/development-test-authorization.md 生成"
    scope_refs = (
        "deploy.py: main() --deployment-authorization",
        AUTHZ[0] + ": ScopeAuthorization",
        "docs/development-test-authorization.md#客户范围授权文件",
    )
    add(
        InputSpec(
            id="auth.deployment-authorization",
            title="一次范围授权文件",
            cases=SCENARIOS[:5],
            category="authorization",
            requirement="optional",
            modes=("deploy",),
            condition="提供后一次确认全流程",
            provide=scope_provide,
            value_format=scope_format,
            source=scope_source,
            private_file=True,
            on_omit="default",
            default="入口按逐计划批准进行（--plan-approval 或终端确认）",
            refs=scope_refs,
        )
    )
    add(
        InputSpec(
            id="auth.deployment-authorization",
            title="一次范围授权文件",
            cases=("s06",),
            category="authorization",
            requirement="conditional",
            modes=("deploy",),
            condition="--component bot 部署必填；foundation 可选，未提供时按逐计划批准进行",
            provide=scope_provide,
            value_format=scope_format,
            source=scope_source,
            private_file=True,
            on_omit="blocked",
            omit_note="Bot：SCOPE_AUTHORIZATION_REQUIRED",
            refs=(*scope_refs, S06_BOT + ": SCOPE_AUTHORIZATION_REQUIRED"),
        )
    )
    add(
        InputSpec(
            id="auth.plan-approval",
            title="逐计划批准（兼容路径）",
            cases=SCENARIOS,
            category="authorization",
            requirement="optional",
            modes=("deploy",),
            condition="未使用范围授权时的旧兼容路径",
            provide=(cli("--plan-approval"),),
            value_format="PHASE=SHA256（S04、S05 为单值）",
            source="上一次运行输出的保存计划摘要",
            on_omit="default",
            default="终端交互确认",
            refs=(
                "samples/launch-new-basic/deploy.py",
                "samples/launch-new-knowledge-qa/deploy.py",
                S05_DELIVERY,
            ),
        )
    )

    # Target account.
    add(
        InputSpec(
            id="target.account-id",
            title="目标账号 ID",
            cases=("s01", "s02"),
            category="target",
            requirement="optional",
            provide=(cli("--account-id"), cfg("expected_account_id", *SETUP)),
            value_format="5–20 位数字",
            source="账号管理员或 STS GetCallerIdentity",
            on_omit="discover",
            omit_note="用云凭据经 STS 识别；与 profile 的 expected_account_id 不一致时 CONFIG_TARGET_MISMATCH",
            refs=(SETUP[0] + ": identify_target()", DOC + "#公共参数"),
        )
    )
    add(
        InputSpec(
            id="target.account-id",
            title="目标账号 ID",
            cases=("s03", "s05", "s06"),
            category="target",
            requirement="optional",
            provide=(cli("--account-id"),),
            value_format="5–20 位数字",
            source="账号管理员或 STS GetCallerIdentity",
            on_omit="discover",
            omit_note="用云凭据经 STS 识别；不匹配时 STS_ACCOUNT_MISMATCH",
            refs=(SETUP[0] + ": resolve_account()", DOC + "#公共参数"),
        )
    )
    add(
        InputSpec(
            id="target.account-id",
            title="目标账号 ID",
            cases=("s04",),
            category="target",
            requirement="optional",
            provide=(cli("--account-id"), cfg("expected_account_id", S04_FOUNDATION)),
            value_format="CLI 5–20 位数字；配置 expected_account_id 为 4–32 位数字",
            source="账号管理员或 STS GetCallerIdentity",
            on_omit="discover",
            omit_note="用云凭据经 STS 识别并写回私有 account-bound-config.json",
            refs=(
                "samples/launch-new-knowledge-qa/deploy.py: identify_config()",
                S04_FOUNDATION + ": validate()",
            ),
        )
    )

    # Target region.
    add(
        InputSpec(
            id="target.region",
            title="目标地域",
            cases=("s01", "s02"),
            category="target",
            requirement="optional",
            provide=(cli("--region"), cfg("terraform.region", *SETUP)),
            value_format="地域代码，如 cn-beijing；CLI 与 profile 都填时须一致",
            source="非生产环境负责人或既有资源详情",
            on_omit="default",
            default="profile 的 terraform.region，否则 cn-beijing",
            refs=(SETUP[0] + ": deployment_region()", DOC + "#公共参数"),
        )
    )
    add(
        InputSpec(
            id="target.region",
            title="目标地域",
            cases=("s05",),
            category="target",
            requirement="optional",
            provide=(cli("--region"),),
            value_format="地域代码",
            source="非生产环境负责人",
            on_omit="default",
            default="cn-beijing",
            refs=("samples/launch-new-code-sandbox/deploy.py", DOC + "#公共参数"),
        )
    )
    add(
        InputSpec(
            id="target.region",
            title="目标地域（仅北京）",
            cases=("s03", "s06"),
            category="target",
            requirement="optional",
            provide=(cli("--region"),),
            value_format="只接受 cn-beijing",
            source="固定",
            on_omit="default",
            default="cn-beijing",
            omit_note="其他地域阻断：S03_TARGET_INVALID／S06_TARGET_INVALID",
            refs=(
                "samples/launch-new-tool-mcp/deploy.py",
                "samples/launch-new-feishu-sales/deploy.py",
            ),
        )
    )
    add(
        InputSpec(
            id="target.region",
            title="目标地域（仅北京）",
            cases=("s04",),
            category="target",
            requirement="optional",
            provide=(cli("--region"), cfg("region", S04_FOUNDATION)),
            value_format="只接受 cn-beijing；CLI 与配置都填时须一致",
            source="固定",
            on_omit="default",
            default="配置的 region，否则 cn-beijing",
            omit_note="其他地域阻断：S04_CUSTOMER_CONFIG_SCOPE",
            refs=(
                "samples/launch-new-knowledge-qa/deploy.py: identify_config()",
                S04_FOUNDATION + ": validate()",
            ),
        )
    )

    # Private config / run directory.
    add(
        InputSpec(
            id="local.profile",
            title="私有 profile",
            cases=("s01", "s02"),
            category="local",
            requirement="optional",
            provide=(cli("--config"),),
            value_format="仓库外私有 JSON；含 environment 与 terraform 对象（terraform.region 必填）",
            source="按场景指南的配置样例填写",
            private_file=True,
            on_omit="discover",
            omit_note="入口按账号和地域自动发现并生成 profile",
            refs=(SETUP[0] + ": identify_target()", DOC + "#公共参数"),
        )
    )
    add(
        InputSpec(
            id="local.run-dir",
            title="私有运行目录",
            cases=("s01", "s02"),
            category="local",
            requirement="conditional",
            condition="传 --config 时必填（CONFIG_REQUIRES_RUN_DIRECTORY）；Apply 时须与授权 scopes.<场景>.run_dir 一致",
            provide=(cli("--run-dir"),),
            value_format="仓库外目录，属主为当前用户，权限 0700",
            source="自行选择",
            private_file=True,
            on_omit="default",
            default="~/.local/share/agent-infra/<场景>/<账号>-<地域>",
            refs=(
                "samples/launch-new-basic/deploy.py",
                "samples/launch-existing-basic/deploy.py: run_directory()",
            ),
        )
    )
    add(
        InputSpec(
            id="local.run-dir",
            title="私有运行目录",
            cases=("s03", "s05"),
            category="local",
            requirement="optional",
            condition="Apply 时须与授权 scopes.<场景>.run_dir 一致",
            provide=(cli("--run-dir"),),
            value_format="仓库外目录，属主为当前用户，权限 0700",
            source="自行选择",
            private_file=True,
            on_omit="default",
            default="~/.local/share/agent-infra/<场景>/<账号>-<地域>",
            refs=(
                "samples/launch-new-tool-mcp/deploy.py",
                "samples/launch-new-code-sandbox/deploy.py",
            ),
        )
    )
    add(
        InputSpec(
            id="local.run-dir",
            title="私有运行目录",
            cases=("s06",),
            category="local",
            requirement="optional",
            condition="Apply 时须与授权 scopes.s06.run_dir 一致",
            provide=(cli("--run-dir"),),
            value_format="仓库外目录，属主为当前用户，权限 0700",
            source="自行选择",
            private_file=True,
            on_omit="default",
            default="~/.local/share/agent-infra/s06-<component>/<账号>-<地域>",
            refs=("samples/launch-new-feishu-sales/deploy.py",),
        )
    )
    add(
        InputSpec(
            id="local.run-dir",
            title="私有运行目录",
            cases=("s04",),
            category="local",
            requirement="required",
            provide=(cli("--run-dir"),),
            value_format="仓库外目录，属主为当前用户，权限 0700",
            source="自行选择",
            private_file=True,
            on_omit="blocked",
            omit_note="argparse 必填",
            refs=(
                "samples/launch-new-knowledge-qa/deploy.py",
                "samples/launch-new-knowledge-qa/docs/user-guide.md#部署入参",
            ),
        )
    )

    # Tool overrides.
    add(
        InputSpec(
            id="tooling.terraform",
            title="Terraform 可执行文件",
            cases=SCENARIOS,
            category="tooling",
            requirement="optional",
            provide=(cli("--terraform"),),
            value_format="本地可执行文件路径",
            source="本机已安装的 Terraform",
            on_omit="default",
            default="PATH 上版本合格的 terraform，否则私有下载 1.11.4 并校验 SHA256（S03–S06 上限 <1.12）",
            refs=("samples/launch-new-basic/deploy.py: terraform()",),
        )
    )
    add(
        InputSpec(
            id="tooling.provider-override",
            title="官方 Provider 的本地副本（成对）",
            cases=SCENARIOS,
            category="tooling",
            requirement="optional",
            provide=(cli("--provider-bin"), cli("--provider-sha256")),
            value_format="可执行文件路径 + 64 位小写十六进制 SHA-256；须成对",
            source="官方 Terraform Registry 固定版的同平台、同摘要制品",
            on_omit="default",
            default="从 Terraform Registry 解析并下载固定版，校验发布包和二进制 SHA-256",
            omit_note="只给一半：PROVIDER_OVERRIDE_PAIR_REQUIRED（S04/S05 为 S04_/S05_PROVIDER_OVERRIDE_PAIR）",
            refs=("engine/bootstrap/inputs.py: shared_input_issue()",),
        )
    )
    add(
        InputSpec(
            id="tooling.mode",
            title="运行模式",
            cases=SCENARIOS,
            category="tooling",
            requirement="optional",
            provide=(cli("--mode"),),
            value_format="见 modes 列表",
            source="按目标选预检、计划、部署或复验",
            on_omit="default",
            default="deploy",
            refs=(
                "engine/bootstrap/inputs.py: shared_input_issue()",
                DOC + "#公共参数",
            ),
        )
    )
    add(
        InputSpec(
            id="tooling.budget",
            title="审阅预算",
            cases=("s01", "s02", "s03", "s06"),
            category="tooling",
            requirement="optional",
            provide=(cli("--budget-cny"),),
            value_format="正数，人民币",
            source="授权人确认的预算",
            on_omit="default",
            default="授权文件 budget_cny（无真实费用熔断）",
            refs=(
                "samples/launch-new-basic/deploy.py",
                S02_REPLAY,
                "samples/launch-new-tool-mcp/delivery/delivery.py",
                S06_BOT,
            ),
        )
    )
    add(
        InputSpec(
            id="tooling.token-quota",
            title="模型每分钟 Token 配额",
            cases=MODEL,
            category="tooling",
            requirement="optional",
            provide=(cli("--token-quota"),),
            value_format="正整数；S05 为 1–1000",
            source="模型预算负责人",
            on_omit="default",
            default="1000",
            refs=(
                "samples/launch-new-basic/delivery/customer.py",
                S02_REPLAY,
                "samples/launch-new-tool-mcp/delivery/delivery.py",
                S05_DELIVERY + ": validate_args()",
            ),
        )
    )
    add(
        InputSpec(
            id="tooling.destroy-yes",
            title="执行已审阅的销毁计划",
            cases=("s01", "s02", "s03", "s04", "s05"),
            category="authorization",
            requirement="optional",
            modes=("destroy",),
            provide=(cli("--yes"),),
            value_format="开关",
            source="资源负责人对本次删除清单的明确确认",
            on_omit="default",
            default="只生成销毁计划和删除／保留清单，不删除",
            omit_note="S01–S05 按创建回执执行；S06 不接受该参数，只输出手工清理清单",
            refs=(
                "engine/provision/destroy.py: run_destroy()",
                "samples/launch-new-basic/delivery/customer.py",
                "samples/launch-existing-basic/deploy.py",
                "samples/launch-new-tool-mcp/delivery/cleanup.py",
                "samples/launch-new-knowledge-qa/delivery/cleanup.py",
                S05_DELIVERY,
            ),
        )
    )
    add(
        InputSpec(
            id="s04.destroy-preview-approval",
            title="S04 销毁预览摘要",
            cases=("s04",),
            category="authorization",
            requirement="conditional",
            modes=("destroy",),
            condition="使用 --yes 执行清理；有效删除范围授权无需填写",
            provide=(cli("--plan-approval"),),
            value_format="上次预览返回的 64 位 SHA-256 审批摘要",
            source="同运行目录执行 --mode destroy 的 approval_binding",
            on_omit="blocked",
            omit_note="--yes 不带摘要：S04_DESTROY_APPROVAL_REQUIRED",
            refs=("samples/launch-new-knowledge-qa/delivery/cleanup.py",),
        )
    )
    add(
        InputSpec(
            id="tooling.destroy-include-dependencies",
            title="销毁时包含共享依赖",
            cases=("s01", "s02", "s03", "s04", "s05"),
            category="authorization",
            requirement="optional",
            modes=("destroy",),
            provide=(cli("--include-dependencies"),),
            value_format="开关",
            source="共享依赖负责人确认无其他场景使用",
            on_omit="default",
            default="保留共享构建和模型依赖",
            omit_note="S01、S02 可纳入有创建回执的构建及模型依赖；S04、S05 支持构建依赖；S03 传入即阻断；S06 不接受该参数",
            refs=(
                "engine/provision/destroy.py: plan_order()",
                "samples/launch-new-basic/delivery/customer.py",
                "samples/launch-existing-basic/deploy.py",
                "samples/launch-new-knowledge-qa/deploy.py",
                S05_DELIVERY,
            ),
        )
    )
    add(
        InputSpec(
            id="tooling.require-trace",
            title="把 Trace 查询作为部署要求",
            cases=("s01", "s02"),
            category="tooling",
            requirement="optional",
            provide=(cli("--require-trace"),),
            value_format="开关",
            source="验收要求",
            on_omit="default",
            default="关闭",
            refs=(
                "samples/launch-new-basic/deploy.py",
                "samples/launch-existing-basic/deploy.py",
            ),
        )
    )

    # Model route / image / build / role.
    add(
        InputSpec(
            id="model.route",
            title="模型路由引用（网关 + 供应商成对）",
            cases=MODEL,
            category="resources",
            requirement="optional",
            provide=(cli("--gateway-id"), cli("--model-provider-id")),
            value_format="AgentKit 模型网关 ID + 供应商 ID，须成对",
            source="AgentKit 模型网关详情",
            on_omit="discover",
            omit_note="先发现完整路由，兼容 Provider 可在授权内补齐；只给一半：MODEL_REFERENCE_PAIR_REQUIRED",
            refs=(
                "docs/s01-s05-model-automation.md",
                "engine/bootstrap/inputs.py: shared_input_issue()",
                MODEL_DEPS[0],
            ),
        )
    )
    add(
        InputSpec(
            id="model.name",
            title="模型名",
            cases=MODEL,
            category="resources",
            requirement="optional",
            provide=(cli("--model-name"),),
            value_format="模型名",
            source="AgentKit 模型网关详情或模型管理员",
            on_omit="discover",
            refs=("docs/s01-s05-model-automation.md",),
        )
    )
    add(
        InputSpec(
            id="model.ark-api-key",
            title="方舟 API Key",
            cases=MODEL,
            category="credentials",
            requirement="conditional",
            condition="需要新建方舟供应商且部署身份不能调用 Ark GetApiKey；复用完整路由时不需要",
            provide=(env("ARK_API_KEY", *MODEL_DEPS),),
            value_format="字符串（无 _FILE 变体）",
            source="模型管理员",
            secret=True,
            on_omit="discover",
            omit_note="入口用部署身份调用 Ark GetApiKey 取临时 Key",
            refs=(
                "docs/s01-s05-model-automation.md",
                MODEL_DEPS[0] + ": upstream_key()",
                "docs/s01-s05-model-automation.md",
            ),
        )
    )
    add(
        InputSpec(
            id="image.parents",
            title="镜像仓库父级（CR 实例 + 命名空间）",
            cases=MODEL,
            category="resources",
            requirement="optional",
            provide=(cli("--registry"), cli("--namespace")),
            value_format="CR 实例名、命名空间名；S02 代码要求给命名空间时同时给实例",
            source="容器镜像服务控制台",
            on_omit="discover",
            omit_note="优先发现，缺项按场景规则在授权内补齐",
            refs=(
                DOC + "#公共参数",
                "engine/provision/discovery.py: S02_NAMESPACE_REQUIRES_REGISTRY_REFERENCE",
            ),
        )
    )
    add(
        InputSpec(
            id="build.parents",
            title="云构建父级",
            cases=BUILD,
            category="resources",
            requirement="optional",
            provide=(
                cli("--tos-bucket"),
                cli("--cp-workspace-id"),
                cli("--cp-pipeline-id"),
            ),
            value_format="TOS 桶名、Code Pipeline 工作区 ID、流水线 ID；给流水线须同时给工作区",
            source="TOS 与 Code Pipeline 控制台",
            on_omit="discover",
            omit_note="先发现，缺项经保存计划校验后在授权内创建；只给流水线：CP_REFERENCE_PAIR_REQUIRED",
            refs=(
                DOC + "#公共参数",
                "engine/bootstrap/inputs.py: shared_input_issue()",
            ),
        )
    )
    add(
        InputSpec(
            id="role.runtime",
            title="Runtime 执行角色",
            cases=BUILD,
            category="resources",
            requirement="optional",
            provide=(cli("--role-name"),),
            value_format="IAM 角色名",
            source="IAM 角色详情，向所有者确认 Runtime 权限",
            on_omit="discover",
            omit_note="先查可用角色，按场景规则引用或在授权内创建；显式引用无法核对时阻断",
            refs=(DOC + "#公共参数",),
        )
    )

    # ---------------------------------------------------------------- S02
    add(
        InputSpec(
            id="s02.customer-image",
            title="客户已构建镜像与摘要",
            cases=("s02",),
            category="business",
            requirement="conditional",
            condition="迁入客户镜像时，与 runtime_image_build 互斥",
            provide=(
                cfg("terraform.runtime_deployment.image", S02_REPLAY),
                cfg("terraform.runtime_deployment.expected_image_digest", S02_REPLAY),
                cli("--image", S02_REPLAY),
                cli("--expected-image-digest", S02_REPLAY),
            ),
            value_format="同地域获准 CR 标签与 sha256:<64位十六进制>；linux/amd64",
            source="客户应用与镜像所有者；按 delivery/config.customer-image.example.json 填私有配置",
            on_omit="default",
            default="沿用订单 Demo 构建；显式客户镜像缺项时阻断，不回落 Demo",
            refs=(
                S02_REPLAY,
                "samples/launch-existing-basic/delivery/customer_migration.py",
            ),
        )
    )
    add(
        InputSpec(
            id="s02.customer-contract",
            title="客户应用声明与回放契约",
            cases=("s02",),
            category="acceptance",
            requirement="conditional",
            condition="客户镜像部署与迁移验收",
            provide=(cfg("application", S02_REPLAY), cfg("migration", S02_REPLAY)),
            value_format="application 声明框架/版本、8000 端口、s02-http-json/v1 和 authentication-v1；migration 固定 HTTPS 基线、版本与 schema_version=1 用例规则",
            source="应用所有者确认请求真值、工具参数/结果、拒绝层次和耗时阈值",
            on_omit="blocked",
            omit_note="S02_CUSTOMER_APPLICATION_PROTOCOL_REQUIRED / S02_CUSTOMER_REPLAY_CONTRACT_REQUIRED",
            refs=(
                "samples/launch-existing-basic/delivery/customer_migration.py",
                "samples/launch-existing-basic/docs/user-guide.md",
            ),
        )
    )
    add(
        InputSpec(
            id="s02.migration-source",
            title="待迁移源码或制品目录",
            cases=("s02",),
            category="business",
            requirement="optional",
            modes=("preflight",),
            provide=(cli("--source"),),
            value_format="本机目录：源码、构建上下文或已解包的制品；不跟随符号链接",
            source="原服务所有者提供的固定版本",
            on_omit="default",
            default="不做迁移预检，只预检自带订单 Demo",
            omit_note="目录不存在或是符号链接：S02_MIGRATION_SOURCE_INVALID；有拒绝项：S02_MIGRATION_PRECHECK_REFUSED",
            refs=(
                "samples/launch-existing-basic/migration_precheck.py",
                "samples/launch-existing-basic/docs/user-guide.md#迁移和回退的额外输入",
            ),
        )
    )
    add(
        InputSpec(
            id="s02.migration-entry",
            title="迁移入口",
            cases=("s02",),
            category="business",
            requirement="optional",
            modes=("preflight",),
            provide=(cli("--entry"),),
            value_format="--source 内的相对路径：Dockerfile 或启动文件",
            source="原服务所有者",
            on_omit="default",
            default="自动识别唯一的 Dockerfile（须有 CMD/ENTRYPOINT）或唯一的 __main__ 启动文件",
            omit_note="找不到：S02_MIGRATION_ENTRY_NOT_FOUND；多个候选：S02_MIGRATION_ENTRY_AMBIGUOUS",
            refs=(
                "samples/launch-existing-basic/migration_precheck.py: resolve_entry()",
            ),
        )
    )
    add(
        InputSpec(
            id="s02.baseline-endpoint",
            title="原服务基础 URL",
            cases=("s02",),
            category="acceptance",
            requirement="conditional",
            condition="迁移行为回放与回退（s02_replay.py verify --verification-scope migration、rollback）",
            provide=(cli("--baseline-endpoint", S02_REPLAY),),
            value_format="URL",
            source="原服务负责人",
            on_omit="blocked",
            omit_note="BASELINE_ENDPOINT_REQUIRED",
            refs=(
                S02_REPLAY + ": verify(), rollback",
                "samples/launch-existing-basic/docs/user-guide.md#部署入参",
            ),
        )
    )
    add(
        InputSpec(
            id="s02.baseline-auth",
            title="原服务调用凭据",
            cases=("s02",),
            category="credentials",
            requirement="conditional",
            condition="原服务入口要求鉴权时",
            provide=(env("S02_BASELINE_INVOKE_AUTH", S02_REPLAY),),
            value_format="字符串（无 _FILE 变体）",
            source="原服务负责人",
            secret=True,
            on_omit="default",
            default="不带鉴权调用原服务",
            refs=(
                S02_REPLAY,
                "samples/launch-existing-basic/docs/user-guide.md#部署入参",
            ),
        )
    )
    add(
        InputSpec(
            id="s02.runtime-gateway",
            title="S02 拒绝审计入口",
            cases=("s02",),
            category="resources",
            requirement="conditional",
            condition="本轮 G2 需要持久拒绝审计 E08",
            provide=(
                cli("--runtime-gateway-id", S02_REPLAY),
                cfg("terraform.runtime_gateway_id", S02_REPLAY),
            ),
            value_format="g-…，同账号同地域专属 RuntimeGateway 实例 ID",
            source="已有 Running、开启公网入口和 TLS 访问日志的专属 RuntimeGateway",
            on_omit="default",
            default="保持 Shared 并明确阻断本轮 E08",
            refs=(
                S02_REPLAY + ": Cloud.audit_gateway()",
                "samples/launch-existing-basic/docs/validation/s02-exclusive-runtime-audit.md",
            ),
        )
    )

    # ---------------------------------------------------------------- S04
    add(
        InputSpec(
            id="s04.config",
            title="S04 私有配置",
            cases=("s04",),
            category="local",
            requirement="required",
            provide=(cli("--config"),),
            value_format="仓库外 JSON，属主为当前用户、无组/其他权限；schema_version 2、environment（customer-test|validation）、name（s04-[a-z0-9-]，4–24 字符）",
            source="按 samples/launch-new-knowledge-qa/customer-config.example.json 填写",
            private_file=True,
            on_omit="blocked",
            omit_note="argparse 必填；权限过宽：S04_PRIVATE_CONFIG_PERMISSIONS",
            refs=(
                "samples/launch-new-knowledge-qa/delivery/delivery.py: read_private()",
                S04_FOUNDATION + ": validate()",
            ),
        )
    )
    add(
        InputSpec(
            id="s04.network",
            title="VPC 与子网引用",
            cases=("s04",),
            category="resources",
            requirement="conditional",
            modes=("deploy",),
            condition="默认部署（未传 --allow-create-foundation）",
            provide=(
                cfg("references.network.vpc_id", S04_FOUNDATION),
                cfg("references.network.subnet_id", S04_FOUNDATION),
            ),
            value_format="vpc-… 与同 VPC 的 subnet-…，须同时提供",
            source="VPC 控制台",
            on_omit="blocked",
            omit_note="S04_FOUNDATION_INPUTS_REQUIRED；传 --allow-create-foundation 时在授权内创建",
            refs=("samples/launch-new-knowledge-qa/deploy.py: main()",),
        )
    )
    add(
        InputSpec(
            id="s04.session-store",
            title="会话库引用",
            cases=("s04",),
            category="resources",
            requirement="conditional",
            modes=("deploy",),
            condition="默认部署（未传 --allow-create-foundation）；须同时引用网络",
            provide=(cfg("references.session_store_id", S04_FOUNDATION),),
            value_format="ss-…",
            source="AgentKit 会话库详情",
            on_omit="blocked",
            omit_note="S04_FOUNDATION_INPUTS_REQUIRED；只给会话库不给网络：S04_CUSTOMER_SESSION_NETWORK",
            refs=("samples/launch-new-knowledge-qa/deploy.py: main()", S04_FOUNDATION),
        )
    )
    add(
        InputSpec(
            id="s04.identity",
            title="现有 UserPool 与 A/B 用户",
            cases=("s04",),
            category="resources",
            requirement="required",
            modes=("deploy", "preflight", "plan", "verify"),
            provide=tuple(
                cfg("references.identity." + field, S04_FOUNDATION)
                for field in ("pool_uid", "user_a_uid", "user_b_uid")
            ),
            value_format="同一账号、同一池的三个 UUID；两名不同、已确认的用户名密码用户",
            source="客户 UserPool 管理员；入口通过 GetUserPool 和 GetUser 读回",
            on_omit="blocked",
            omit_note="S04_CUSTOMER_IDENTITY_REFERENCES_REQUIRED",
            refs=(S04_FOUNDATION + ": identity_references()",),
        )
    )
    add(
        InputSpec(
            id="s04.login-passwords",
            title="A/B 验收登录密码",
            cases=("s04",),
            category="credentials",
            requirement="required",
            modes=("deploy", "verify"),
            provide=(
                env("S04_LOGIN_A_PASSWORD", S04_FOUNDATION),
                env("S04_LOGIN_B_PASSWORD", S04_FOUNDATION),
            ),
            value_format="两位现有测试用户的登录密码；仅注入验收进程环境",
            source="客户凭据系统；用户名由 GetUser 独立读回",
            secret=True,
            on_omit="blocked",
            omit_note="S04_CUSTOMER_LOGIN_PASSWORDS_REQUIRED",
            refs=(
                "samples/launch-new-knowledge-qa/delivery/customer_delivery.py: login_passwords()",
            ),
        )
    )
    add(
        InputSpec(
            id="s04.openviking",
            title="OpenViking FAQ 与固定 KMS 版本引用",
            cases=("s04",),
            category="resources",
            requirement="conditional",
            modes=("deploy", "preflight", "plan", "verify"),
            condition="schema_version=2",
            provide=tuple(
                cfg("openviking." + field, S04_FOUNDATION)
                for field in (
                    "collection_id",
                    "space_id",
                    "user_id",
                    "agent_id",
                    "knowledge_uri",
                    "key_secret_name",
                    "key_version_id",
                )
            ),
            value_format="ov-…、空间／非管理员用户／Agent 标识、viking://resources/s04-… 子树、通用 Secret 名和版本 UUID",
            source="已批准的北京 OpenViking 库和同账号 KMS；只交付引用，不交付 Key",
            on_omit="blocked",
            omit_note="S04_OPENVIKING_REFERENCES_REQUIRED；不会替客户创建 OpenViking 库",
            refs=(S04_FOUNDATION + ": openviking_references()",),
        )
    )
    add(
        InputSpec(
            id="s04.allow-create-foundation",
            title="允许新建基础资源",
            cases=("s04",),
            category="authorization",
            requirement="conditional",
            modes=("deploy",),
            condition="缺网络或会话库且已用 --mode plan 确认创建范围",
            provide=(cli("--allow-create-foundation"),),
            value_format="开关",
            source="授权人确认",
            on_omit="blocked",
            omit_note="缺引用时 S04_FOUNDATION_INPUTS_REQUIRED",
            refs=("samples/launch-new-knowledge-qa/deploy.py",),
        )
    )
    add(
        InputSpec(
            id="s04.image-parents",
            title="CR 实例与命名空间",
            cases=("s04",),
            category="resources",
            requirement="optional",
            provide=(
                cfg("references.registry", S04_FOUNDATION),
                cfg("references.namespace", S04_FOUNDATION),
            ),
            value_format="CR 实例名、命名空间名；给命名空间须同时给实例",
            source="容器镜像服务控制台",
            on_omit="create-within-authorization",
            omit_note="只给命名空间：S04_CUSTOMER_CR_REFERENCE_PAIR",
            refs=(
                S04_FOUNDATION + ": validate()",
                "samples/launch-new-knowledge-qa/docs/user-guide.md#部署入参",
            ),
        )
    )
    add(
        InputSpec(
            id="s04.runtime-role",
            title="Runtime 执行角色",
            cases=("s04",),
            category="resources",
            requirement="optional",
            provide=(cfg("references.runtime_role", S04_FOUNDATION),),
            value_format="IAM 角色名",
            source="IAM 控制台",
            on_omit="create-within-authorization",
            refs=(
                S04_FOUNDATION + ": validate()",
                "samples/launch-new-knowledge-qa/docs/user-guide.md#部署入参",
            ),
        )
    )
    add(
        InputSpec(
            id="s04.login",
            title="验收登录方式",
            cases=("s04",),
            category="acceptance",
            requirement="optional",
            provide=(cli("--login"),),
            value_format="公开 v2 仅支持 browser-auto",
            source="—",
            on_omit="default",
            default="browser-auto",
            refs=("samples/launch-new-knowledge-qa/deploy.py",),
        )
    )
    add(
        InputSpec(
            id="s04.local-ark",
            title="本地 agent.py --ark 的模型 Key",
            cases=("s04",),
            category="credentials",
            requirement="optional",
            condition="仅本地运行 agent.py --ark；托管 FAQ Demo 不需要",
            provide=(
                env("ARK_API_KEY", "samples/launch-new-knowledge-qa/runtime/agent.py"),
                env("ARK_MODEL", "samples/launch-new-knowledge-qa/runtime/agent.py"),
            ),
            value_format="字符串",
            source="模型管理员",
            secret=True,
            on_omit="default",
            default="不使用",
            refs=(
                "samples/launch-new-knowledge-qa/docs/user-guide.md#部署入参",
                "samples/launch-new-knowledge-qa/runtime/agent.py",
            ),
        )
    )

    # ---------------------------------------------------------------- S05
    add(
        InputSpec(
            id="s05.tool-tags",
            title="Tool 归因标签专项",
            cases=("s05",),
            category="resources",
            requirement="optional",
            provide=(cli("--enable-tool-tags"),),
            value_format="开关，仅限新运行",
            source="S05 自动声明场景、蓝图、版本、交付运行及所有权五项用户标签",
            on_omit="default",
            default="关闭专项",
            omit_note="已登记的运行沿用原配置；不就地重打标签",
            refs=(S05_DELIVERY + ": discover(), tag_readback()",),
        )
    )
    add(
        InputSpec(
            id="s05.runtime-gateway-mode",
            title="Runtime 入口网关模式",
            cases=("s05",),
            category="resources",
            requirement="optional",
            provide=(cli("--runtime-gateway-mode"),),
            value_format="Exclusive 或 Shared",
            source="使用方选择",
            on_omit="default",
            default="Exclusive（新运行）",
            omit_note="旧运行目录沿用已登记的模式；旧 Shared 不会自动迁移",
            refs=(S05_DELIVERY + ": parser(), discover()",),
        )
    )
    add(
        InputSpec(
            id="s05.runtime-gateway-instance",
            title="专属 Runtime 网关引用",
            cases=("s05",),
            category="resources",
            requirement="conditional",
            condition="新运行选择 Exclusive（默认）且未选择新建专属网关",
            provide=(cli("--runtime-gateway-instance-id"),),
            value_format="g-…，专属 RuntimeGateway 实例 ID",
            source="同账号同地域的 AgentKit 运行时网关详情；E08 使用已开启 TLS 日志的网关",
            on_omit="blocked",
            omit_note="选择新建或 Shared 时必须省略；未选择新建时不会自动采购或降级",
            refs=(S05_DELIVERY + ": check_runtime_gateway()",),
        )
    )
    add(
        InputSpec(
            id="s05.runtime-gateway-create",
            title="创建专属 Runtime 网关",
            cases=("s05",),
            category="resources",
            requirement="optional",
            provide=(cli("--create-runtime-gateway"),),
            value_format="开关；仅用于 Exclusive",
            source="由使用方选择并确认计费资源范围",
            on_omit="default",
            default="不创建",
            omit_note="使用已引用的专属网关，或显式使用 Shared",
            refs=(S05_DELIVERY + ": parser(), discover()",),
        )
    )
    add(
        InputSpec(
            id="s05.runtime-gateway-spec-and-zones",
            title="新专属网关规格和可用区",
            cases=("s05",),
            category="resources",
            requirement="optional",
            condition="仅在新建专属入口时使用",
            provide=(cli("--runtime-gateway-spec-code"), cli("--runtime-gateway-zone")),
            value_format="gateway_… 规格；可用区旗标可重复，至少两个同地域 AZ",
            source="AgentKit ListGatewaySpecs 与 ECS DescribeZones",
            on_omit="discover",
            omit_note="核对 gateway_small_x1 可用，选择首两个可用区并冻结；续跑沿用",
            refs=(S05_DELIVERY + ": gateway_creation_inputs()",),
        )
    )
    add(
        InputSpec(
            id="s05.sandbox-zone",
            title="沙箱可用区",
            cases=("s05",),
            category="target",
            requirement="optional",
            provide=(cli("--sandbox-zone"),),
            value_format="<地域>-<后缀>，如 cn-beijing-a",
            source="ECS 可用区列表",
            on_omit="discover",
            omit_note="首次运行且未引用 sandbox_network 时取地域返回的首个可用区，续跑沿用",
            refs=(S05_DELIVERY + ": validate_args(), first_zone()",),
        )
    )
    add(
        InputSpec(
            id="s05.references",
            title="S05 私有引用文件",
            cases=("s05",),
            category="local",
            requirement="optional",
            provide=(cli("--config"), cli("--references-file")),
            value_format="JSON，键仅限 sandbox_network、sandbox_project_name、cloud_build、runtime_role；两个旗标同义，值须一致",
            source="按 S05 用户指南填写",
            private_file=True,
            on_omit="default",
            default="不引用，按下列各项发现或创建",
            refs=(
                S05_DELIVERY + ": parser(), read_iaas_references()",
                "samples/launch-new-code-sandbox/docs/user-guide.md#部署入参",
            ),
        )
    )
    add(
        InputSpec(
            id="s05.sandbox-network",
            title="沙箱私网引用",
            cases=("s05",),
            category="resources",
            requirement="optional",
            provide=(
                cfg("sandbox_network.vpc_id", S05_DELIVERY),
                cfg("sandbox_network.subnet_ids", S05_DELIVERY),
                cfg("sandbox_network.security_group_ids", S05_DELIVERY),
            ),
            value_format="vpc-…；1–5 个 subnet-…；≥1 个 sg-…；三项须同时提供",
            source="VPC 控制台",
            on_omit="create-within-authorization",
            omit_note="计划新建隔离 VPC、子网和安全组",
            refs=(S05_DELIVERY + ": read_iaas_references()",),
        )
    )
    add(
        InputSpec(
            id="s05.sandbox-project",
            title="沙箱 IAM Project 引用",
            cases=("s05",),
            category="resources",
            requirement="optional",
            provide=(cfg("sandbox_project_name", S05_DELIVERY),),
            value_format="非 default 的 IAM Project 名，[A-Za-z0-9][A-Za-z0-9_-]*，最多 64 字符",
            source="IAM Project 控制台",
            on_omit="create-within-authorization",
            omit_note="计划新建本运行专属 Project；配额阻断后的受控恢复只允许引用已核对 Project",
            refs=(S05_DELIVERY + ": read_iaas_references(), recover_references()",),
        )
    )
    add(
        InputSpec(
            id="s05.cloud-build",
            title="云构建父级",
            cases=("s05",),
            category="resources",
            requirement="optional",
            provide=(
                cfg("cloud_build.tos_bucket", S05_DELIVERY),
                cfg("cloud_build.cp_workspace_id", S05_DELIVERY),
                cfg("cloud_build.cp_pipeline_id", S05_DELIVERY),
            ),
            value_format="非空字符串；给流水线须同时给工作区",
            source="TOS 与 Code Pipeline 控制台",
            on_omit="discover",
            omit_note="先发现，缺项按授权补齐；CP_REFERENCE_PAIR_REQUIRED",
            refs=(S05_DELIVERY + ": read_iaas_references()",),
        )
    )
    add(
        InputSpec(
            id="s05.runtime-role",
            title="Runtime 执行角色",
            cases=("s05",),
            category="resources",
            requirement="optional",
            provide=(cfg("runtime_role", S05_DELIVERY),),
            value_format="IAM 角色名 [A-Za-z0-9+=,.@_-]{1,64}",
            source="IAM 控制台",
            on_omit="discover",
            refs=(S05_DELIVERY + ": read_iaas_references()",),
        )
    )
    add(
        InputSpec(
            id="s05.deployment-approval",
            title="一次批准冻结部署（S05 旧路径）",
            cases=("s05",),
            category="authorization",
            requirement="optional",
            modes=("deploy",),
            provide=(cli("--deployment-approval"),),
            value_format="入口输出的批准绑定",
            source="上一次 plan 输出",
            on_omit="default",
            default="不使用",
            refs=(S05_DELIVERY + ": parser()",),
        )
    )

    # ---------------------------------------------------------------- S06
    add(
        InputSpec(
            id="s06.feishu-setup",
            title="飞书应用权限与统一授权准备",
            cases=("s06",),
            category="business",
            requirement="optional",
            provide=(
                cli("--lark-profile"),
                cli("--resolve-employee-emails"),
                cli("--resolve-tenant-key"),
                cli("--idp-user-id"),
                cli("--check-feishu"),
            ),
            value_format="获准应用的 CLI profile 名称；条件项与只读权限检查 flags",
            source="飞书应用管理员",
            on_omit="default",
            default="只输出权限清单，不触发授权",
            omit_note="先用 --mode feishu-setup 一次输出 tenant/user permission_bundle；邮箱与姓名加 --resolve-employee-emails，租户信息加 --resolve-tenant-key，IdP user_id 加 --idp-user-id。优先 CLI 新建与合并 User 授权；缺后台权限一次批量导入。--check-feishu 带 --app-id 只读核对全部身份/权限状态。无需云凭据。",
            refs=(
                "samples/launch-new-feishu-sales/deploy.py",
                "samples/launch-new-feishu-sales/feishu_setup.py",
            ),
        )
    )
    add(
        InputSpec(
            id="s06.employee-identity-mode",
            title="员工身份核验模式",
            cases=("s06",),
            category="business",
            requirement="optional",
            provide=(cfg("employee_identity_mode", S06_BOT),),
            value_format="registered",
            source="部署管理员",
            on_omit="default",
            default="registered：预创建缺少的外部用户并确认原生 UUID，登记前创建 Identity Policy",
            omit_note="派生主体 dynamic 不用于 Identity 用户策略；旧运行需独立迁移计划，不能覆盖 KMS 或 State。",
            refs=(S06_BOT + ": validate_config(), Pipeline.__init__()",),
        )
    )
    add(
        InputSpec(
            id="s06.component",
            title="部署组件",
            cases=("s06",),
            category="tooling",
            requirement="optional",
            provide=(cli("--component"),),
            value_format="bot | foundation",
            source="—",
            on_omit="default",
            default="bot",
            omit_note="foundation 不支持 --mode verify（S06_FOUNDATION_VERIFY_MODE_UNSUPPORTED）",
            refs=("samples/launch-new-feishu-sales/deploy.py",),
        )
    )
    add(
        InputSpec(
            id="s06.sealed-configuration",
            title="Runtime 密文配置",
            cases=("s06",),
            category="resources",
            requirement="conditional",
            modes=("deploy", "preflight"),
            condition="component=bot；两条密文路径选一",
            provide=(
                cfg("configuration_kms_keyring", S06_BOT),
                cli("--configuration-kms-keyring"),
                cfg("configuration_bootstrap.bot", S06_BOT),
                cfg("configuration_bootstrap.tool", S06_BOT),
            ),
            value_format="同账号北京的 Keyring 名（2–31 位字母数字、下划线或短横线），或两个独立引导 Secret 的 secret_name 与 version_id",
            source="获准的 KMS 资源引用。选 Keyring 时，Terraform 在授权范围内新建两个专用 Key",
            on_omit="blocked",
            omit_note="S06_ENCRYPTED_CONFIGURATION_REQUIRED",
            refs=(
                S06_BOT + ": validate_config()",
                "samples/launch-new-feishu-sales/docs/identity-tool-permissions.md",
            ),
        )
    )
    add(
        InputSpec(
            id="s06.mcp-transport",
            title="MCP 传输与 Service",
            cases=("s06",),
            category="resources",
            requirement="conditional",
            modes=("deploy", "preflight", "verify"),
            condition="component=bot 且选用 Runtime 直连",
            provide=(cli("--mcp-transport", S06_BOT), cli("--mcp-service-id", S06_BOT)),
            value_format="runtime 与 Ready 的 m-… Service ID；同一运行须记录 Ready 的 Tool Runtime",
            source="原运行回执、GetRuntime 和 GetMCPService，核对 HTTPS 后端和专属 MCP 网关",
            on_omit="blocked",
            omit_note="默认 gateway，使用下方的 Identity 凭据引用。显式 runtime 缺 Service 或同次 Runtime 回执会阻断",
            refs=(
                S06_BOT + ": Pipeline.run()",
                "samples/launch-new-feishu-sales/runtime_mcp.py",
            ),
        )
    )
    add(
        InputSpec(
            id="s06.mcp-backend-credential",
            title="MCP 后端托管凭据",
            cases=("s06",),
            category="resources",
            requirement="conditional",
            modes=("deploy", "preflight"),
            condition="component=bot 且选用默认 gateway",
            provide=(
                cfg("mcp_backend_credential_provider_name", S06_BOT),
                cli("--prepare-mcp-backend", S06_BOT),
            ),
            value_format="同账号、同地域默认池的 Identity API Key 凭据名称（1–64 位字母、数字、下划线或短横线）；只传名称",
            source="先用 --prepare-mcp-backend 准备本轮 Tool Runtime；凭据所有者托管该 Runtime 的入站 Key，配置 Authorization: Bearer",
            on_omit="blocked",
            omit_note="缺名称或缺同运行 Tool Runtime 回执时阻断；引用由原所有者管理",
            refs=(
                S06_BOT + ": Pipeline.preflight_gateway_credential()",
                "samples/launch-new-feishu-sales/docs/user-guide.md",
            ),
        )
    )
    add(
        InputSpec(
            id="s06.policy-reference",
            title="已有原生工具策略",
            cases=("s06",),
            category="resources",
            requirement="optional",
            modes=("deploy", "preflight", "verify"),
            condition="component=bot，已有同一运行的 Ready Tool Runtime 与 MCP Service",
            provide=(cli("--reference-tool-policies", S06_BOT),),
            value_format="配合 --mcp-transport runtime --mcp-service-id m-…；按原目录已确认的员工与工具核对",
            source="既有运行回执、AgentKit 和 Identity 独立读回",
            on_omit="create-within-authorization",
            omit_note="省略时在获准范围内使用官方 id_policy 创建精确工具策略；MCP_Tools 语义须独立云端核验",
            refs=(
                S06_BOT + ": Pipeline.run()",
                "samples/launch-new-feishu-sales/docs/identity-tool-permissions.md",
            ),
        )
    )
    add(
        InputSpec(
            id="s06.config",
            title="S06 Bot 私有配置",
            cases=("s06",),
            category="local",
            requirement="conditional",
            condition="component=bot 且未用 --app-id/--tenant-key/--employee 生成；两种方式不能同时用",
            provide=(cli("--config"),),
            value_format="仓库外 JSON，属主为当前用户、无组/其他权限、≤1MiB；schema_version 1、app_id、tenant_key、employees",
            source="飞书管理员",
            private_file=True,
            on_omit="blocked",
            omit_note="两种方式都没有：S06_CUSTOMER_CONFIG_REQUIRED；同时使用：S06_CUSTOMER_CONFIG_CONFLICT",
            refs=(
                "samples/launch-new-feishu-sales/deploy.py",
                S06_BOT + ": validate_config()",
            ),
        )
    )
    add(
        InputSpec(
            id="s06.app-id",
            title="飞书应用 App ID",
            cases=("s06",),
            category="business",
            requirement="conditional",
            condition="component=bot",
            provide=(cli("--app-id"), cfg("app_id", S06_BOT)),
            value_format="已发布飞书应用的 App ID",
            source="飞书开放平台应用详情",
            on_omit="blocked",
            omit_note="S06_CUSTOMER_BUSINESS_INPUT_REQUIRED",
            refs=(
                "samples/launch-new-feishu-sales/deploy.py",
                S06_BOT + ": validate_config()",
            ),
        )
    )
    add(
        InputSpec(
            id="s06.resource-mode",
            title="独立新建模式",
            cases=("s06",),
            category="resources",
            requirement="optional",
            condition="component=bot；要求已有资源不参与写入时使用 create",
            provide=(
                cfg("resource_mode", S06_BOT),
                cfg("run_name", S06_BOT),
                cfg("build_resource_mode", S06_BOT),
                cfg("image_resource_mode", S06_BOT),
            ),
            value_format="resource_mode=auto 或 create；create 必须配置 s06-new- 开头的 run_name，后缀为 4–22 位小写字母、数字、短横线",
            source="部署范围",
            on_omit="discover",
            omit_note="默认 auto；固定版的 create 模式在新建 OAuth 凭据检查阻断。构建和镜像复用须获准",
            refs=(
                S06_BOT + ": validate_config()",
                "samples/launch-new-feishu-sales/docs/identity-tool-permissions.md",
            ),
        )
    )
    add(
        InputSpec(
            id="s06.tenant-key",
            title="飞书租户",
            cases=("s06",),
            category="business",
            requirement="conditional",
            condition="component=bot",
            provide=(cli("--tenant-key"), cfg("tenant_key", S06_BOT)),
            value_format="租户 Key",
            source="飞书管理员",
            on_omit="blocked",
            omit_note="S06_CUSTOMER_BUSINESS_INPUT_REQUIRED",
            refs=(
                "samples/launch-new-feishu-sales/deploy.py",
                S06_BOT + ": validate_config()",
            ),
        )
    )
    add(
        InputSpec(
            id="s06.employees",
            title="独立登记的测试员工",
            cases=("s06",),
            category="business",
            requirement="conditional",
            condition="component=bot",
            provide=(
                cli("--employee"),
                cfg("employees[].open_id", S06_BOT),
                cfg("employees[].region", S06_BOT),
                cfg("employees[].tools", S06_BOT),
            ),
            value_format="一至两位；open_id 形如 ou_…，region 为北京或上海（兼容华北/华东）；tools 可为两个 monthly_sales 工具的精确白名单；CLI 写 OPEN_ID:REGION 并传一至两次",
            source="飞书管理员",
            on_omit="blocked",
            omit_note="S06_CUSTOMER_BUSINESS_INPUT_REQUIRED／S06_EMPLOYEE_SCOPE_INVALID",
            refs=(
                "samples/launch-new-feishu-sales/deploy.py",
                S06_BOT + ": validate_config()",
            ),
        )
    )
    add(
        InputSpec(
            id="s06.app-secret",
            title="飞书应用 AppSecret",
            cases=("s06",),
            category="credentials",
            requirement="conditional",
            condition="component=bot；优先 --lark-profile 自动取用已存凭据；显式文件／环境变量优先且互斥",
            provide=(
                cli(
                    "--lark-profile",
                    "samples/launch-new-feishu-sales/deploy.py",
                    S06_BOT,
                ),
                cfg("app_secret_file", S06_BOT),
                cfg("app_secret_env", S06_BOT),
                env("FEISHU_APP_SECRET", S06_SECRET),
            ),
            value_format="app_secret_file：绝对路径、属主为当前用户、无组/其他权限；app_secret_env：[A-Z][A-Z0-9_]{0,63} 变量名；默认读 FEISHU_APP_SECRET",
            source="选定 lark-cli 应用加密存储或客户凭据系统",
            secret=True,
            on_omit="blocked",
            omit_note="先安全取用已存凭据，不可取用时才要求私有注入；S06_APP_SECRET_REQUIRED",
            refs=(
                S06_SECRET + ": discover_identity()",
                S06_BOT + ": validate_config()",
                "samples/launch-new-feishu-sales/docs/user-guide.md#部署入参",
            ),
        )
    )
    add(
        InputSpec(
            id="s06.foundation-network",
            title="数据库基础的 VPC 与子网（成对）",
            cases=("s06",),
            category="resources",
            requirement="optional",
            condition="component=foundation；Bot 的网络写在配置内（否则 S06_BOT_NETWORK_USE_CONFIG）",
            provide=(cli("--vpc-id"), cli("--subnet-id")),
            value_format="vpc-… 与同 VPC 的 subnet-…，须成对",
            source="VPC 控制台",
            on_omit="discover",
            omit_note="默认发现网络，完整盘点为空时在授权内新建；只给一半：S06_NETWORK_REFERENCE_PAIR",
            refs=(
                "samples/launch-new-feishu-sales/deploy.py",
                "samples/launch-new-feishu-sales/delivery.py",
            ),
        )
    )
    add(
        InputSpec(
            id="s06.foundation-options",
            title="数据库基础的网络模式、可用区与角色",
            cases=("s06",),
            category="resources",
            requirement="optional",
            condition="component=foundation（经根入口转发给 delivery.py）",
            provide=(cli("--network-mode"), cli("--zone-id"), cli("--bot-role-name")),
            value_format="network-mode：auto|create|reference；zone-id；IAM 角色名",
            source="VPC／IAM 控制台",
            on_omit="default",
            default="network-mode=auto",
            refs=("samples/launch-new-feishu-sales/delivery.py: main()",),
        )
    )
    add(
        InputSpec(
            id="s06.bot-network",
            title="Bot 网络引用",
            cases=("s06",),
            category="resources",
            requirement="optional",
            condition="component=bot",
            provide=(
                cfg("vpc_id", S06_BOT),
                cfg("subnet_id", S06_BOT),
                cfg("network_mode", S06_BOT),
                cfg("zone_id", S06_BOT),
            ),
            value_format="vpc-…、subnet-…（给子网须给 VPC）、network_mode auto|create|reference、zone_id cn-beijing-…",
            source="VPC 控制台",
            on_omit="discover",
            omit_note="S06_NETWORK_REFERENCE_PAIR／S06_NETWORK_MODE_CONFLICT",
            refs=(S06_BOT + ": validate_config()",),
        )
    )
    add(
        InputSpec(
            id="s06.identity",
            title="UserPool 与飞书 IdP 引用",
            cases=("s06",),
            category="resources",
            requirement="conditional",
            condition="component=bot 且使用固定版部署",
            provide=(cfg("user_pool_uid", S06_BOT), cfg("connection_uid", S06_BOT)),
            value_format="UserPool UID；IdP connection UID（须同时给 user_pool_uid）",
            source="身份管理员",
            on_omit="blocked",
            omit_note="给池可只读发现唯一匹配飞书应用的连接；缺池或无匹配连接报 S06_OAUTH_WRITE_ONLY_REQUIRED",
            refs=(
                S06_BOT + ": validate_config()",
                S06_SECRET + ": discover_identity()",
            ),
        )
    )
    add(
        InputSpec(
            id="s06.employee-access",
            title="设备码 Client 与外部员工",
            cases=("s06",),
            category="resources",
            requirement="optional",
            condition="component=bot",
            provide=(
                cfg("device_client_uid", S06_BOT),
                cfg("external_user_mode", S06_BOT),
            ),
            value_format="同池设备码 Client UUID；external_user_mode=auto|reference",
            source="GetUserPoolClient 与同池、同飞书连接的 ListUsers/GetUser",
            on_omit="create-within-authorization",
            omit_note="Client 省略则计划新建；员工默认 auto，只创建确实缺失者，不设置密码。reference 需显式池与连接，缺人即阻断",
            refs=(
                S06_BOT + ": validate_config()",
                "samples/launch-new-feishu-sales/external_users.py",
            ),
        )
    )
    add(
        InputSpec(
            id="s06.gateways",
            title="AgentKit 网关引用",
            cases=("s06",),
            category="resources",
            requirement="optional",
            condition="component=bot",
            provide=(
                cfg("runtime_gateway_id", S06_BOT),
                cfg("mcp_gateway_id", S06_BOT),
            ),
            value_format="网关 ID",
            source="AgentKit 网关详情",
            on_omit="discover",
            omit_note="只读发现合格的专属网关；Runtime 直连要求现存 Service 所属 MCP 网关。设备登录由 Identity 托管",
            refs=(
                S06_BOT + ": validate_config()",
                "samples/launch-new-feishu-sales/docs/user-guide.md#部署入参",
            ),
        )
    )
    add(
        InputSpec(
            id="s06.roles",
            title="Bot 与工具执行角色",
            cases=("s06",),
            category="resources",
            requirement="optional",
            condition="component=bot",
            provide=(cfg("bot_role_name", S06_BOT), cfg("tool_role_name", S06_BOT)),
            value_format="IAM 角色名，两者不能相同",
            source="IAM 控制台",
            on_omit="create-within-authorization",
            omit_note="S06_BOT_TOOL_ROLE_ISOLATION_REQUIRED",
            refs=(S06_BOT + ": validate_config()",),
        )
    )
    add(
        InputSpec(
            id="s06.build",
            title="Bot 镜像与云构建引用",
            cases=("s06",),
            category="resources",
            requirement="optional",
            condition="component=bot",
            provide=(
                cfg("registry", S06_BOT),
                cfg("namespace", S06_BOT),
                cfg("tos_bucket", S06_BOT),
                cfg("cp_workspace_id", S06_BOT),
                cfg("cp_pipeline_id", S06_BOT),
            ),
            value_format="CR 实例、命名空间、TOS 桶、工作区 ID、流水线 ID；给流水线须给工作区",
            source="CR／TOS／Code Pipeline 控制台",
            on_omit="discover",
            omit_note="CP_REFERENCE_PAIR_REQUIRED",
            refs=(S06_BOT + ": validate_config()",),
        )
    )
    add(
        InputSpec(
            id="s06.run-name",
            title="Bot 运行名",
            cases=("s06",),
            category="business",
            requirement="optional",
            condition="component=bot",
            provide=(cfg("run_name", S06_BOT),),
            value_format="s06-employee-[a-z0-9-]{4,22}",
            source="自行选择",
            on_omit="default",
            default="入口生成",
            refs=(S06_BOT + ": validate_config()",),
        )
    )
    add(
        InputSpec(
            id="s06.employee-wait",
            title="等待员工首次登记的秒数",
            cases=("s06",),
            category="acceptance",
            requirement="optional",
            condition="component=bot",
            provide=(cli("--employee-wait-seconds"),),
            value_format="0–1800",
            source="—",
            on_omit="default",
            default="300；用于员工消息验收等待，不阻断策略预配置",
            refs=(S06_BOT + ": main()",),
        )
    )

    add(
        InputSpec(
            id="s06.identity-permissions",
            title="Identity 工具权限与原生用户 ID",
            cases=("s06",),
            category="resources",
            requirement="conditional",
            condition="component=bot；预配置员工账号后、工具启用前",
            provide=(
                cfg("employee_identity_mode", S06_BOT),
                cfg("employees[].tools", S06_BOT),
            ),
            value_format="registered（默认）；tools 仅 monthly_sales_beijing、monthly_sales_shanghai；UserPool UUID 由同池同 IdP 的 GetUser 独立确认",
            source="外部身份用户预配置及身份管理员；Provider Schema 和运行角色权限须核对",
            on_omit="create-within-authorization",
            omit_note="省略 tools 时按 region；创建 <run_name>-permissions 和精确用户工具 Policy，必须纳入范围授权；缺少的外部用户按授权预创建并独立核对 UUID，不等待员工登录；不再写 PG 用户授权",
            refs=(
                S06_BOT + ": validate_config()",
                "samples/launch-new-feishu-sales/tool_permissions.py",
            ),
        )
    )

    # ---------------------------------------------------------------- F01
    f01_stage1 = ("init", "wizard", "verify")
    add(
        InputSpec(
            id="f01.mode",
            title="运行模式",
            cases=("f01",),
            category="tooling",
            requirement="optional",
            provide=(cli("--mode"),),
            value_format="init | wizard | preflight | verify | verify-revoked | destroy",
            source="—",
            on_omit="default",
            default="preflight",
            omit_note="init 或 wizard 不带 --config 时输出准备清单；destroy 只输出手工清理清单，不调用云端或 Terraform",
            refs=(F01 + ": main()",),
        )
    )
    add(
        InputSpec(
            id="f01.stage",
            title="阶段",
            cases=("f01",),
            category="tooling",
            requirement="optional",
            provide=(cli("--stage"),),
            value_format="1 | 2",
            source="—",
            on_omit="default",
            default="1；verify-revoked 为 2；非 init/wizard 模式且配置含 Stage 2 字段时为 2",
            refs=(F01 + ": main()",),
        )
    )
    add(
        InputSpec(
            id="f01.config",
            title="F01 私有配置",
            cases=("f01",),
            category="local",
            requirement="conditional",
            condition="preflight、verify、verify-revoked 必填；init、wizard 可省略；destroy 不需要",
            provide=(cli("--config"),),
            value_format="按模式和阶段填写的 JSON（见下列字段）",
            source="config.init.example.json／config.stage1.example.json／config.example.json",
            private_file=True,
            on_omit="blocked",
            omit_note="F01_CONFIG_REQUIRED；init/wizard 省略时输出清单",
            refs=(F01 + ": main()", DOC + "#公共参数"),
        )
    )
    add(
        InputSpec(
            id="f01.pool",
            title="UserPool 名称与 UID",
            cases=("f01",),
            category="resources",
            requirement="conditional",
            modes=f01_stage1,
            condition="Stage 1 带配置时；建池前只需 pool_name（池 UID 为 Terraform 输出）",
            provide=(
                cfg("pool_name", F01),
                cfg("user_pool_uid", F01),
                tfvar("pool_name", F01_TF + "/pool/main.tf", F01_TF + "/users/main.tf"),
                tfvar("user_pool_uid", F01_TF + "/users/main.tf"),
            ),
            value_format="pool_name 非空；user_pool_uid 为 UUID",
            source="建池 Terraform 输出与独立读回",
            on_omit="blocked",
            omit_note="F01_INIT_INPUTS_REQUIRED／F01_STAGE1_INPUTS_REQUIRED",
            refs=(F01 + ": validate_identity_config()", F01_TF + "/users/main.tf"),
        )
    )
    add(
        InputSpec(
            id="f01.username-prefix",
            title="测试用户名前缀",
            cases=("f01",),
            category="business",
            requirement="optional",
            modes=("init", "wizard"),
            provide=(
                cfg("username_prefix", F01),
                tfvar("username_prefix", F01_TF + "/users/main.tf"),
            ),
            value_format="[a-z][a-z0-9-]{1,29}[a-z0-9]",
            source="自行选择",
            on_omit="default",
            default="f01-test",
            refs=(F01 + ": DEFAULT_USERNAME_PREFIX",),
        )
    )
    add(
        InputSpec(
            id="f01.account-id",
            title="账号 ID",
            cases=("f01",),
            category="target",
            requirement="conditional",
            modes=("wizard", "verify"),
            condition="Stage 1 wizard（带配置）与 verify",
            provide=(cfg("account_id", F01),),
            value_format="5–32 位数字",
            source="STS GetCallerIdentity",
            on_omit="blocked",
            omit_note="F01_STAGE1_INPUTS_REQUIRED；与 STS 不一致：F01_STAGE1_ACCOUNT_MISMATCH",
            refs=(F01 + ": STAGE1_FIELDS, identity_api()",),
        )
    )
    add(
        InputSpec(
            id="f01.user-ids",
            title="A/B 两位用户 UID",
            cases=("f01",),
            category="resources",
            requirement="conditional",
            modes=("wizard", "verify"),
            condition="Stage 1 verify 必填；wizard 可省略（按用户名只读发现）",
            provide=(cfg("user_ids.a", F01), cfg("user_ids.b", F01)),
            value_format="[A-Za-z0-9_-]{1,128}，两者不同",
            source="用户模块 Terraform 输出或 wizard 读回",
            on_omit="discover",
            omit_note="verify 缺失：F01_STAGE1_INPUTS_REQUIRED",
            refs=(F01 + ": validate_identity_config()",),
        )
    )
    add(
        InputSpec(
            id="f01.users-file",
            title="向导用户文件",
            cases=("f01",),
            category="local",
            requirement="optional",
            modes=("wizard",),
            condition="仅 --mode wizard 且带 --config",
            provide=(cli("--users-file"),),
            value_format="私有 JSON；不存在时按 0600 新建，只含用户名与 UID 引用，不含密码",
            source="向导生成",
            private_file=True,
            on_omit="default",
            default="按 username_prefix 生成 A/B 用户名",
            omit_note="其他模式使用：F01_WIZARD_CONFIG_REQUIRED",
            refs=(F01 + ": load_wizard_users()",),
        )
    )
    add(
        InputSpec(
            id="f01.cloud-credentials",
            title="火山只读身份凭据（AK/SK）",
            cases=("f01",),
            category="credentials",
            requirement="conditional",
            modes=("wizard", "verify"),
            condition="Stage 1 wizard（带配置）与 verify",
            provide=(
                env("VOLCENGINE_ACCESS_KEY", F01),
                env("VOLCENGINE_SECRET_KEY", F01),
            ),
            value_format="字符串；F01 只读环境变量，不支持 _FILE",
            source="目标账号管理员；需 STS、GetUserPool、ListUsers、GetUser 只读权限",
            secret=True,
            on_omit="blocked",
            omit_note="F01_STAGE1_CREDENTIALS_REQUIRED",
            refs=(F01 + ": identity_api()",),
        )
    )
    add(
        InputSpec(
            id="f01.session-token",
            title="火山 Session Token",
            cases=("f01",),
            category="credentials",
            requirement="conditional",
            modes=("wizard", "verify"),
            condition="使用临时凭据时",
            provide=(env("VOLCENGINE_SESSION_TOKEN", F01),),
            value_format="字符串",
            source="临时凭据签发方",
            secret=True,
            on_omit="blocked",
            refs=(F01 + ": identity_api()",),
        )
    )
    add(
        InputSpec(
            id="f01.provider-schema",
            title="Provider Schema JSON",
            cases=("f01",),
            category="tooling",
            requirement="optional",
            modes=("init",),
            condition="仅 --mode init --stage 2",
            provide=(cli("--provider-schema"),),
            value_format="terraform providers schema -json 的输出文件",
            source="对 Stage 2 锁定的 volcengine/volcenginecc 运行 terraform providers schema -json",
            on_omit="default",
            default="不核对 Stage 2 能力",
            omit_note="其他模式：F01_PROVIDER_SCHEMA_MODE_INVALID；Stage 1：F01_PROVIDER_SCHEMA_STAGE_INVALID",
            refs=(F01 + ": stage2_provider_capability()",),
        )
    )
    add(
        InputSpec(
            id="f01.stage2-userpool",
            title="Stage 2 UserPool 与 Client",
            cases=("f01",),
            category="resources",
            requirement="conditional",
            modes=("preflight", "verify", "verify-revoked"),
            condition="Stage 2",
            provide=(
                cfg("issuer", F01),
                cfg("discovery_url", F01),
                cfg("client_id", F01),
            ),
            value_format="issuer、discovery_url 为同一池域名的 HTTPS URL；client_id 为 Stage 2 第一份计划输出",
            source="Stage 1 池读回与 Stage 2 Terraform 输出",
            on_omit="blocked",
            omit_note="F01_USERPOOL_INPUTS_REQUIRED",
            refs=(F01 + ": validate_access_config()",),
        )
    )
    add(
        InputSpec(
            id="f01.stage2-runtime",
            title="Stage 2 Runtime 与探针请求",
            cases=("f01",),
            category="resources",
            requirement="conditional",
            modes=("verify", "verify-revoked"),
            condition="Stage 2 在线验收",
            provide=(
                cfg("runtime_id", F01),
                cfg("gateway_url", F01),
                cfg("request_body", F01),
            ),
            value_format="runtime_id r-…；gateway_url HTTPS；request_body 无写入的 JSON 对象",
            source="Stage 2 第一份计划的 Terraform 输出",
            on_omit="blocked",
            omit_note="F01_RUNTIME_INPUTS_REQUIRED",
            refs=(F01 + ": validate_access_config()",),
        )
    )
    add(
        InputSpec(
            id="f01.stage2-optional",
            title="Stage 2 回调与预期主体",
            cases=("f01",),
            category="acceptance",
            requirement="optional",
            modes=("preflight", "verify", "verify-revoked"),
            provide=(
                cfg("callback_url", F01),
                cfg("test_users.allowed_subject", F01),
                cfg("test_users.ungranted_subject", F01),
            ),
            value_format="callback_url 为 http://127.0.0.1|localhost:<端口>/callback；两个不同的 sub",
            source="登录应用配置与 Stage 1 读回",
            on_omit="default",
            default="不核对主体",
            refs=(F01 + ": validate_access_config()",),
        )
    )
    add(
        InputSpec(
            id="f01.login-credentials",
            title="A/B 测试用户登录凭据",
            cases=("f01",),
            category="credentials",
            requirement="conditional",
            modes=("verify",),
            condition="Stage 2 验收默认自动 PKCE 登录；已注入两个 Token 或复用 --token-file 时不需要",
            provide=(
                env("F01_A_USERNAME", F01_LOGIN),
                env("F01_A_PASSWORD", F01_LOGIN),
                env("F01_B_USERNAME", F01_LOGIN),
                env("F01_B_PASSWORD", F01_LOGIN),
            ),
            value_format="字符串，≤8192 字符；A/B 用户名和密码各不相同；只读环境变量，不支持 _FILE",
            source="F01 Stage 1 创建的两位测试用户（密码与 TF_VAR_initial_passwords 一致）",
            secret=True,
            on_omit="blocked",
            omit_note="F01_OIDC_LOGIN_CREDENTIALS_REQUIRED",
            refs=(
                F01_LOGIN + ": credentials_from_env(), automatic_tokens()",
                F01 + ": resolve_stage2_tokens()",
            ),
        )
    )
    add(
        InputSpec(
            id="f01.client-secret",
            title="Stage 2 Client Secret",
            cases=("f01",),
            category="credentials",
            requirement="optional",
            modes=("verify",),
            condition="自动登录时使用",
            provide=(env("F01_CLIENT_SECRET", F01_LOGIN),),
            value_format="字符串；只在内存使用",
            source="UserPool Client 详情",
            secret=True,
            on_omit="discover",
            omit_note="入口用火山凭据只读取得 Client Secret",
            refs=(F01_LOGIN + ": read_client_secret()",),
        )
    )
    add(
        InputSpec(
            id="f01.tokens",
            title="A/B 用户 Token（替代自动登录）",
            cases=("f01",),
            category="credentials",
            requirement="optional",
            modes=("verify", "verify-revoked"),
            condition="Stage 2；两个须同时提供",
            provide=(env("F01_ALLOWED_TOKEN", F01), env("F01_UNGRANTED_TOKEN", F01)),
            value_format="JWT；只读环境变量，不支持 _FILE",
            source="两位测试用户经同一 Client 登录取得",
            secret=True,
            on_omit="default",
            default="verify 自动登录；verify-revoked 读 --token-file",
            omit_note="只给一个：F01_TWO_USER_TOKENS_REQUIRED",
            refs=(F01 + ": resolve_stage2_tokens()",),
        )
    )
    add(
        InputSpec(
            id="f01.token-file",
            title="Token 私有文件",
            cases=("f01",),
            category="local",
            requirement="conditional",
            modes=("verify", "verify-revoked"),
            condition="撤权复验（verify-revoked）未注入两个 Token 时必填；首次 verify 传入时把 Token 写入该文件",
            provide=(cli("--token-file"),),
            value_format="0600 私有 JSON；verify 时须是尚不存在的路径（父目录已存在）",
            source="首次 Stage 2 verify 生成",
            private_file=True,
            on_omit="blocked",
            omit_note="F01_SAME_TOKEN_REQUIRED；其他模式使用：F01_TOKEN_FILE_MODE_INVALID",
            refs=(F01 + ": load_stage2_tokens(), store_stage2_tokens()",),
        )
    )
    add(
        InputSpec(
            id="f01.deployment-readback",
            title="Stage 2 公开入口读回绑定",
            cases=("f01",),
            category="acceptance",
            requirement="conditional",
            modes=("verify", "verify-revoked"),
            condition="Stage 2 完整验收",
            provide=(
                cfg("deployment_readback.expected_account_id", F01),
                cfg("deployment_readback.delivery_run", F01),
                cfg("deployment_readback.binding_id", F01),
                cfg("deployment_readback.namespace_name", F01),
            ),
            value_format="已核对账号 ID、运行名、精确 binding ID 与策略 namespace；不得填历史回执",
            source="STS 与 Stage 2 Terraform 输出",
            on_omit="blocked",
            omit_note="F01_DEPLOYMENT_READBACK_CONFIG_REQUIRED",
            refs=(F01 + ": validate_access_config()", "engine/verify/f01_readback.py"),
        )
    )
    add(
        InputSpec(
            id="f01.gateway-audit",
            title="Gateway 审计入口",
            cases=("f01",),
            category="acceptance",
            requirement="conditional",
            modes=("verify", "verify-revoked"),
            condition="Stage 2 拒绝审计读回",
            provide=(
                cfg("gateway_audit.gateway_instance_id", F01),
                cfg("gateway_audit.topic_id", F01),
            ),
            value_format="两项均为 [A-Za-z0-9-]{8,128}",
            source="专属 Gateway 实例详情与其 TLS 日志 Topic",
            on_omit="blocked",
            omit_note="F01_DENIAL_AUDIT_CONFIG_REQUIRED",
            refs=(F01 + ": read_denial_audit()",),
        )
    )
    add(
        InputSpec(
            id="f01.baseline",
            title="首次验收报告",
            cases=("f01",),
            category="acceptance",
            requirement="conditional",
            modes=("verify-revoked",),
            condition="撤权复验",
            provide=(cli("--baseline"),),
            value_format="F01 verify 输出 JSON",
            source="首次 Stage 2 verify 的回执",
            on_omit="blocked",
            omit_note="F01_BASELINE_PARAMETER_INVALID",
            refs=(F01 + ": main()",),
        )
    )
    add(
        InputSpec(
            id="f01.report-dir",
            title="统一报告目录",
            cases=("f01",),
            category="local",
            requirement="optional",
            modes=("verify", "verify-revoked"),
            provide=(cli("--report-dir"),),
            value_format="目录路径；不存在时按 0700 新建，写入 0600 的 delivery-report.v1.json",
            source="自行选择私有运行目录",
            private_file=True,
            on_omit="default",
            default="不写统一报告",
            omit_note="其他模式使用：F01_REPORT_DIR_MODE_INVALID；报告生成失败只在 stderr 提示，不改变 F01 结果",
            refs=(
                F01 + ": write_unified_report()",
                "engine/verify/report_adapters.py: adapt_f01()",
            ),
        )
    )
    add(
        InputSpec(
            id="f01.stage2-plan1",
            title="Stage 2 第一份计划变量",
            cases=("f01",),
            category="resources",
            requirement="conditional",
            condition="Stage 2 Terraform 第一份计划（不经 deploy.py）",
            provide=(
                tfvar("delivery_run", F01_TF + "/stage2/main.tf"),
                tfvar("identity", F01_TF + "/stage2/main.tf"),
                tfvar("runtime", F01_TF + "/stage2/main.tf"),
                tfvar("authorization_gateway", F01_TF + "/stage2/main.tf"),
            ),
            value_format="delivery_run；identity{user_pool_uid,pool_name,issuer,discovery_url,callback_urls}；runtime{artifact_url,role_name,model_envs}；authorization_gateway{gateway_instance_id g-…, gateway_plugin_id gpl-…}",
            source="Stage 1 读回、S01 已验证交付、独立读回的专属网关与插件",
            on_omit="blocked",
            refs=(
                F01_TF + "/stage2/main.tf",
                "samples/fundamentals/userpool-runtime/README.md#部署入参",
            ),
        )
    )
    add(
        InputSpec(
            id="f01.stage2-consumer-reference",
            title="Stage 2 模型 Consumer 与 Key 引用",
            cases=("f01",),
            category="resources",
            requirement="conditional",
            condition="Stage 2 Terraform 第一份计划",
            provide=(tfvar("consumer_reference", F01_TF + "/stage2/main.tf"),),
            value_format="{consumer_id: gc-…, api_key_id: gck-…}，只传 ID，不传 Key 明文",
            source="S01 consumer_reference 输出，核对镜像支持角色取密及角色读取权限",
            on_omit="blocked",
            refs=(
                F01_TF + "/stage2/main.tf",
                "samples/fundamentals/userpool-runtime/README.md#部署入参",
            ),
        )
    )
    add(
        InputSpec(
            id="f01.stage2-agent-policy",
            title="Stage 2 第二份计划：A 的 Agent 策略",
            cases=("f01",),
            category="resources",
            requirement="conditional",
            condition="Stage 2 Terraform 第二份计划",
            provide=(tfvar("agent_policy", F01_TF + "/stage2/main.tf"),),
            value_format="{namespace_name（非 default）, name, allowed_user_id（A 的 UUID）, status ENABLE|DISABLE}",
            source="Stage 1 A 用户 UID 与策略命名",
            on_omit="default",
            default="null：只建 Client 与 Runtime",
            refs=(F01_TF + "/stage2/main.tf",),
            notes="以新建 Runtime 的精确 runtime_id 作为 Cedar agent 实体，不再要求人工 Agent ID",
        )
    )
    return tuple(out)


CATALOG = _items()


def inputs_for(case):
    """Return the catalog entries for one case, required first."""
    case = case.lower()
    if case not in CASES:
        raise ValueError("UNKNOWN_CASE")
    order = {name: index for index, name in enumerate(REQUIREMENTS)}
    category = {name: index for index, name in enumerate(CATEGORIES)}
    rows = [item for item in CATALOG if case in item.cases]
    if case in ("s01", "s02"):
        accepted = {
            "cloud.access-key",
            "cloud.secret-key",
            "cloud.session-token",
            "local.run-dir",
            "auth.deployment-authorization",
            "target.account-id",
            "target.region",
            "model.route",
            "model.name",
            "image.parents",
            "build.parents",
            "role.runtime",
            "tooling.terraform",
            "tooling.mode",
            "tooling.token-quota",
            "tooling.provider-override",
            "local.profile",
            "auth.plan-approval",
            "tooling.budget",
            "tooling.destroy-yes",
            "tooling.destroy-include-dependencies",
            "tooling.require-trace",
        }
        if case == "s02":
            accepted.update(
                (
                    "s02.migration-source",
                    "s02.migration-entry",
                    "s02.customer-image",
                    "s02.runtime-gateway",
                )
            )
        guide = PARSER_FILES[case][0].removesuffix("deploy.py") + "docs/user-guide.md"
        rows = [
            replace(
                item,
                provide=tuple(p for p in item.provide if p.kind != "config"),
                modes=() if case == "s01" else item.modes,
                refs=(*PARSER_FILES[case], guide),
            )
            for item in rows
            if item.id in accepted
        ]
        replacements = {
            "local.run-dir": dict(
                default=f"~/.local/share/agent-infra/{case}/<账号>-<地域>"
            ),
            "auth.deployment-authorization": dict(
                requirement="conditional",
                condition="Apply 前必填",
                on_omit="blocked",
                default=None,
                omit_note="准备第一份真实保存计划后 SCOPE_AUTHORIZATION_REQUIRED",
            ),
            "target.account-id": dict(omit_note="由 STS 核对凭据身份，显式值须一致"),
            "target.region": dict(default="cn-beijing", value_format="地域代码"),
            "model.route": dict(
                title="模型网关与供应商引用",
                value_format="模型网关 ID；指定供应商 ID 时必须同时指定网关",
                on_omit="create-within-authorization",
                omit_note="省略两项时新建网关及供应商；仅指定网关时只新建供应商。新建供应商须能调用 Ark GetApiKey",
            ),
            "role.runtime": dict(
                on_omit="create-within-authorization",
                omit_note="省略时创建执行角色；显式引用只读校验权限",
            ),
            "image.parents": dict(
                value_format="CR 实例与命名空间名称；指定命名空间时必须同时指定实例",
                on_omit="create-within-authorization",
                omit_note="未指定的层级新建",
            ),
            "build.parents": dict(
                on_omit="create-within-authorization",
                omit_note="未指定的桶、工作区、流水线新建；指定流水线时必须同时指定工作区",
            ),
            "tooling.terraform": dict(
                default="复用合格版本，否则私有下载并校验 Terraform 1.11.4"
            ),
            "tooling.provider-override": dict(
                default="下载并校验官方 Terraform Registry 固定版；只接受同摘要的本地原二进制"
            ),
        }
        rows = [replace(item, **replacements.get(item.id, {})) for item in rows]
        if case == "s02":
            rows.append(
                InputSpec(
                    id="s02.delivery-run",
                    title="交付运行名称",
                    cases=(case,),
                    category="local",
                    requirement="optional",
                    provide=(cli("--delivery-run"),),
                    value_format="交付运行名称",
                    source="交付方",
                    on_omit="default",
                    default="由入口生成并在续跑时复用",
                    refs=PARSER_FILES[case],
                )
            )
    return sorted(
        rows, key=lambda item: (order[item.requirement], category[item.category])
    )


def cli_flags(case):
    """CLI flags registered for a case (flag -> InputSpec)."""
    return {
        p.name: item
        for item in inputs_for(case)
        for p in item.provide
        if p.kind == "cli"
    }


DISCOVERY_NOTE = "省略的资源先只读发现，缺项在授权内补齐；显式引用无法核对时阻断。先用 --mode preflight 检查。"
EXPLICIT_REFERENCE_NOTE = "新运行只引用显式指定的资源；未指定的资源在授权内新建。先用 --mode preflight 核对拟创建项。"
# Case guidance that is not an input of its own (moved from the root entry).
INDEPENDENT_NOTE = (
    "独立验收 --environment-file 私有环境描述，或专用预演 --baseline-authorization 私有授权。"
    "仅 preflight、verify、report。环境描述可用 --mode preflight --readback 只读核对账号与资源，见用户指南。"
)
NOTES = {
    "f01": (
        "默认 Stage 1：--mode init 查看建池、添加两位用户和独立读回清单。北京地域，先确认非生产账号和 pool_name。",
        "池构建并读回后，用 F01 Terraform 用户模块创建 A/B；保存计划只允许两个 volcenginecc_id_user create。",
        "Provider 须经 Schema 核对包含 F01 用户资源；仓库扩展可构建本地候选，正式交付仍须三平台发行和双摘要校验。",
        "Stage 2 保存计划保留 S01 KeyAuth Runtime，复用已验证制品和角色，创建 Client、Exclusive/OAuth Runtime、"
        "namespace、A 的策略和 IdentityAuthorization binding；已有 Exclusive Gateway 与运行中 plugin 只读引用。"
        "Client ID、Runtime ID 和唯一新入口由 Terraform 输出。",
        "Stage 2 完整验收还须用控制面读回证明所有公开路径进入同一执行点；保留的旧 Shared Runtime 是当前完整验收的明确 blocker。",
    ),
    "s01": (EXPLICIT_REFERENCE_NOTE, INDEPENDENT_NOTE),
    "s02": (EXPLICIT_REFERENCE_NOTE, INDEPENDENT_NOTE, "订单 Demo 使用仓库自带请求。"),
    "s03": (
        DISCOVERY_NOTE,
        "环境要求：Python 3.12+、覆盖 MCP Service/Toolset 的 Provider。入口使用云构建，无需本地 Docker。",
    ),
    "s04": (
        "先用 --mode plan 确认创建范围。云构建只读发现 CodePipeline 工作区和兼容流水线；缺任一项返回 S04_BUILD_CP_REFERENCES_REQUIRED。仅缺构建桶时，计划创建私有桶。",
        "托管 FAQ Demo 引用已确认的两名测试用户，无需方舟 API Key。仅本地 agent.py --ark 需要 ARK_API_KEY 和 ARK_MODEL。",
    ),
    "s05": (
        DISCOVERY_NOTE,
        "先用 --mode preflight 检查，再用 --mode plan 核对资源范围。销售 CSV 和预期结果随 Demo 提供。",
    ),
    "s06": (
        "默认 --component bot；仅部署数据库基础时指定 --component foundation。",
        "Bot 使用 Identity 设备码登录，部署时选择一条 KMS 密文配置路径。",
        "先用 --mode preflight 核对，部署后可用 --mode verify 收集员工验收结果。",
    ),
}
REQUIREMENT_LABEL = {"required": "必填", "conditional": "条件必填", "optional": "可选"}
OMIT_LABEL = {
    "discover": "只读发现",
    "create-within-authorization": "在授权内创建",
    "default": "使用默认值",
    "blocked": "阻断",
}


def render_json(case):
    case = case.lower()
    environment = ENVIRONMENT[case]
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "customer-inputs",
        "case": case,
        "modes": list(MODES[case]),
        "default_mode": DEFAULT_MODE[case],
        "environment": {
            "python_min": ".".join(map(str, environment["python"]))
            if environment["python"]
            else None,
            "terraform": "required"
            if environment["terraform"]
            else "not-used-by-entry",
            "supported_hosts": list(SUPPORTED_HOSTS)
            if environment["terraform"]
            else None,
        },
        "inputs": [item.to_json(case) for item in inputs_for(case)],
        "notes": list(NOTES[case]),
    }


def _line(case, item):
    scope = [item.condition] if item.condition else []
    if item.modes and tuple(item.modes) != MODES[case]:
        scope.append("模式 " + "、".join(item.modes))
    head = (
        f"[{CATEGORIES[item.category]}] {item.title}{' [秘密]' if item.secret else ''}"
    )
    head += f"（{'；'.join(scope)}）" if scope else ""
    text = f"{head}：{'、'.join(p.label() for p in item.provide)}。格式：{item.value_format}"
    if item.requirement != "required":
        if item.on_omit == "default" and item.default:
            tail = f"省略时默认：{item.default}"
        else:
            tail = (
                "省略时："
                + OMIT_LABEL[item.on_omit]
                + (f"（{item.default}）" if item.default else "")
            )
        text += f"。{tail}" + (f"；{item.omit_note}" if item.omit_note else "")
    return text


def render_text(case):
    """One line per input plus where to get it; required first, then grouped."""
    case = case.lower()
    lines = [
        f"{case.upper()} 输入清单（默认模式 {DEFAULT_MODE[case]}；可用模式 {'、'.join(MODES[case])}）"
    ]
    environment = ENVIRONMENT[case]
    if environment["python"]:
        lines.append(
            f"本机：Python ≥ {'.'.join(map(str, environment['python']))}；"
            f"平台 {'、'.join(SUPPORTED_HOSTS)}；Terraform 缺省时入口私有安装"
        )
    for requirement in REQUIREMENTS:
        rows = [item for item in inputs_for(case) if item.requirement == requirement]
        if not rows:
            continue
        lines.append(f"\n{REQUIREMENT_LABEL[requirement]}（{len(rows)}）")
        for item in rows:
            lines.append("  - " + _line(case, item))
            lines.append(
                f"      怎么取得：{item.source if item.source != '—' else '按需自行选择'}"
            )
    lines.append("\n说明")
    lines.extend(f"  - {note}" for note in NOTES[case])
    lines.append(
        f"\n下一步：python3 deploy.py {case} --doctor 检查本机是否就绪（只读、离线）；"
        "加 --json 输出机器可读结果。"
    )
    if case in SCENARIOS:
        lines.append(
            f"范围授权：确认草稿后运行 python3 deploy.py {case} --confirm-scope <草稿> "
            "--confirmed-by <姓名> --out <仓库外授权文件>，再以 --deployment-authorization 传入。"
        )
    return "\n".join(lines) + "\n"


if __name__ == "__main__":  # pragma: no cover - manual inspection helper
    import sys

    target = sys.argv[1] if len(sys.argv) > 1 else "s01"
    if "--json" in sys.argv:
        print(json.dumps(render_json(target), ensure_ascii=False, indent=2))
    else:
        print(render_text(target), end="")
