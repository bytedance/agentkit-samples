"""Shared entry and evidence handling for focused capability checks."""

from __future__ import annotations

import argparse
from contextlib import contextmanager, redirect_stdout
import importlib.util
import json
import os
from pathlib import Path
import re
import stat
import sys
import time
from urllib.parse import urlsplit
from uuid import uuid4

from engine.verify import acceptance, report
from engine.bootstrap import inputs
from engine.errors import Blocked, CREDENTIALS, digest, require
from engine.provision.scope_draft import DraftBlocked, write_private

ROOT = Path(__file__).resolve().parents[2]
LIMIT = 262144
CLOUD_MODULES = (
    "volcenginesdkcore",
    "volcenginesdksts",
    "volcenginesdkcr",
    "volcenginesdkiam",
)
COMMON = {
    "schema_version": "固定 1",
    "environment": "固定 non-production；仅使用已获准只读验收的环境",
    "expected_account_id": "目标账号数字 ID，verify 时与 STS 身份核对",
    "region": "资源所在地域，例如 cn-beijing",
}


def valid_id(value, pattern=r"[A-Za-z0-9_.:-]{1,160}"):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def private_bytes(path):
    path = path.expanduser().absolute()
    require(not path.resolve().is_relative_to(ROOT), "FOUNDATION_PRIVATE_FILE_REQUIRED")
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as stream:
        info = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and not info.st_mode & 0o077
            and 0 < info.st_size <= LIMIT,
            "FOUNDATION_PRIVATE_FILE_REQUIRED",
        )
        raw = stream.read(LIMIT + 1)
    require(len(raw) <= LIMIT, "FOUNDATION_PRIVATE_FILE_REQUIRED")
    return raw


def private_json(path):
    try:
        value = report.strict_json(private_bytes(path))
    except (ValueError, RecursionError):
        raise Blocked("FOUNDATION_JSON_INVALID") from None
    require(isinstance(value, dict), "FOUNDATION_JSON_OBJECT_REQUIRED")
    return value


def receipt(directory, name, config):
    try:
        value = private_json(directory / (name + ".json"))
    except FileNotFoundError:
        raise Blocked("FOUNDATION_PHASE_RECEIPT_REQUIRED") from None
    require(
        value.get("schema_version") == 1
        and value.get("input_sha256") == fingerprint(config),
        "FOUNDATION_RECEIPT_INPUT_MISMATCH",
    )
    return value


def fingerprint(value):
    return digest(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())


def save_receipt(directory, name, config, **data):
    result = {"schema_version": 1, "input_sha256": fingerprint(config), **data}
    write_private(
        directory / (name + ".json"), json.dumps(result, sort_keys=True).encode()
    )
    return result


@contextmanager
def unused_receipt(directory, name):
    """Serialize live probes that must create a single immutable phase receipt."""
    lock = directory / (name + ".lock")
    try:
        write_private(lock, b"")
    except DraftBlocked:
        raise Blocked("FOUNDATION_PHASE_IN_PROGRESS") from None
    try:
        path = directory / (name + ".json")
        require(
            not path.exists() and not path.is_symlink(),
            "FOUNDATION_PHASE_ALREADY_RECORDED",
        )
        yield
    finally:
        lock.unlink()


def fact(matched, *, observed_at=None, **evidence):
    return {
        "observation": {"matched": matched},
        "evidence": {
            "observed_at": time.time() if observed_at is None else observed_at,
            **evidence,
        },
    }


def blocked(code, reason):
    return {"blocked_by": reason, "code": code}


def approved_cloud(config, cloud_config=None, env=None):
    from engine.provision.cloud import Cloud

    cloud = Cloud(
        dict(cloud_config or {}, region=config["region"]),
        config["expected_account_id"],
        os.environ if env is None else env,
    )
    cloud.account()
    return cloud


def credential(name):
    value = os.getenv(name, "")
    require(
        bool(value)
        and len(value) <= 24576
        and value.isascii()
        and not any(c.isspace() or ord(c) < 33 or ord(c) == 127 for c in value),
        "FOUNDATION_CREDENTIAL_INVALID",
    )
    return value


def validate_userpool_reference(config):
    """Validate the common issuer/discovery/client/subject boundary offline."""
    from engine.provision.cloud import trusted_url

    issuer = trusted_url(config["issuer"])
    discovery = trusted_url(config["discovery_url"])
    issuer_url, discovery_url = urlsplit(issuer), urlsplit(discovery)
    require(
        issuer_url.netloc == discovery_url.netloc
        and discovery_url.path.endswith("/.well-known/openid-configuration")
        and valid_id(config["client_id"])
        and valid_id(config["owner_subject"])
        and valid_id(config["other_subject"])
        and config["owner_subject"] != config["other_subject"],
        "FOUNDATION_USERPOOL_REFERENCE_INVALID",
    )


def verify_userpool_subjects(config, pairs):
    """Verify live UserPool tokens and return their exact signed subjects."""
    from engine.provision.cloud import trusted_url
    from engine.verify.data_plane import exchange
    from engine.verify.oidc import verify_userpool_jwt

    status, _, raw = exchange(trusted_url(config["discovery_url"]), use_proxy=False)
    require(status == 200, "FOUNDATION_OIDC_DISCOVERY_UNAVAILABLE")
    try:
        metadata = json.loads(raw)
        jwks_url = trusted_url(metadata["jwks_uri"])
        require(
            metadata.get("issuer") == config["issuer"]
            and urlsplit(jwks_url).netloc == urlsplit(config["issuer"]).netloc,
            "FOUNDATION_OIDC_ISSUER_MISMATCH",
        )
        status, _, raw = exchange(jwks_url, use_proxy=False)
        require(status == 200, "FOUNDATION_OIDC_KEYS_UNAVAILABLE")
        jwks = json.loads(raw)
        subjects = [
            verify_userpool_jwt(token, config["issuer"], config["client_id"], jwks)[
                "sub"
            ]
            for token, _ in pairs
        ]
    except Blocked:
        raise
    except Exception:
        raise Blocked("FOUNDATION_USERPOOL_TOKEN_INVALID") from None
    require(
        subjects == [expected for _, expected in pairs]
        and len(set(token for token, _ in pairs)) == len(pairs),
        "FOUNDATION_USERPOOL_SUBJECT_MISMATCH",
    )
    return subjects


def runtime_json(endpoint, token, payload, *, timeout=120):
    """Call one trusted Runtime JSON endpoint without redirects or proxy credentials."""
    from engine.provision.cloud import trusted_url
    from engine.verify.data_plane import exchange

    status, receipt, raw = exchange(
        trusted_url(endpoint) + "/invoke",
        key=token,
        data=payload,
        headers={"Accept": "application/json, text/event-stream"},
        timeout=timeout,
        use_proxy=False,
    )
    if status != 200:
        return status, receipt, {}
    try:
        body = json.loads(raw)
    except ValueError:
        try:
            rows = [
                json.loads(line[5:].strip())
                for line in raw.decode().splitlines()
                if line.startswith("data:") and line[5:].strip() != "[DONE]"
            ]
        except (UnicodeError, ValueError):
            rows = []
        require(len(rows) == 1, "FOUNDATION_RUNTIME_RESPONSE_INVALID")
        body = rows[0]
    require(isinstance(body, dict), "FOUNDATION_RUNTIME_RESPONSE_INVALID")
    return status, receipt, body


def parser_for(case, phases, correlate, *, profile=None, alternate_profile=None):
    command = f"deploy.py {case}" + (f" --{profile}" if profile else "")
    parser = argparse.ArgumentParser(
        prog=command,
        allow_abbrev=False,
        epilog=f"另见 deploy.py {case} --{alternate_profile} --dependencies。"
        if alternate_profile
        else None,
    )
    parser.add_argument("--dependencies", action="store_true")
    parser.add_argument(
        "--doctor", action="store_true", help="alias for offline preflight"
    )
    parser.add_argument(
        "--json", action="store_true", help="print dependencies as JSON"
    )
    parser.add_argument(
        "--mode",
        choices=("preflight", "verify", "report")
        if correlate
        else ("preflight", "verify"),
        default="preflight",
    )
    parser.add_argument("--config", type=Path)
    parser.add_argument("--run-dir", type=Path)
    if phases:
        parser.add_argument("--phase", choices=phases)
    if correlate:
        parser.add_argument(
            "--evidence", type=Path, help="0600 normalized platform export for report"
        )
    return parser


def dependency_json(
    case,
    site,
    fields,
    secrets,
    notes,
    modes,
    modules,
    optional_fields=(),
    defaults=None,
):
    """Use the root input catalog's JSON format for foundation-only fields."""
    ref = (str((site / "README.md").relative_to(ROOT)),)
    rows = []
    for category, values, provision in (
        (
            "local",
            {name: value for name, value in notes.items() if name.startswith("--")},
            inputs.cli,
        ),
        ("resources", fields, inputs.cfg),
        ("credentials", secrets, inputs.env),
    ):
        for name, description in values.items():
            is_secret = category == "credentials"
            has_default = name in (defaults or {})
            conditional = (
                name in optional_fields
                or name in ("--run-dir", "--phase", "--evidence")
                or is_secret
                and (name.endswith("SESSION_TOKEN") or name == "F04_OLD_API_KEY")
            )
            scope = (
                ("verify",)
                if (is_secret or name == "--phase")
                else (
                    ("report",)
                    if name == "--evidence"
                    else tuple(mode for mode in modes if mode != "preflight")
                    if name == "--run-dir"
                    else modes
                )
            )
            rows.append(
                inputs.InputSpec(
                    id=f"{case}.{name.lstrip('-').lower().replace('_', '-')}",
                    title=name,
                    cases=(case,),
                    category=category,
                    requirement="optional"
                    if has_default
                    else "conditional"
                    if conditional
                    else ("optional" if name == "--mode" else "required"),
                    provide=(provision(name),),
                    value_format=description,
                    source=ref[0],
                    on_omit="default" if name == "--mode" or has_default else "blocked",
                    modes=scope,
                    default=(defaults or {}).get(name),
                    private_file=name in ("--config", "--run-dir", "--evidence"),
                    secret=is_secret,
                    refs=ref,
                ).to_json(case)
            )
    return {
        "schema_version": inputs.SCHEMA_VERSION,
        "kind": "customer-inputs",
        "case": case,
        "modes": list(modes),
        "default_mode": "preflight",
        "environment": {
            "python_min": "3.11",
            "terraform": "not-used-by-entry",
            "supported_hosts": None,
            "python_modules": ["yaml", *CLOUD_MODULES, *modules],
        },
        "inputs": rows,
        "notes": [notes["授权"]],
    }


def main(
    case,
    entry,
    *,
    fields,
    env,
    modules,
    validate,
    verify,
    phases=(),
    correlate=None,
    provisioned_by="external",
    optional_fields=(),
    test_data_scope=None,
    defaults=None,
    profile=None,
    alternate_profile=None,
    argv=None,
):
    site = Path(entry).resolve().parent
    fields = {**COMMON, **fields}
    if test_data_scope:
        fields["environment"] = "固定 non-production；仅使用范围已获准的独占测试环境"
    optional_fields = set(optional_fields) | set(defaults or {})
    parser = parser_for(
        case, phases, correlate, profile=profile, alternate_profile=alternate_profile
    )
    argv = sys.argv[1:] if argv is None else argv
    args = parser.parse_args(argv)
    if not argv or args.dependencies:
        example = (
            "config.example.json" if not profile else f"config.{profile}.example.json"
        )
        notes = {
            "--config": f"必填。填写仓库外、当前用户所有的 0600 JSON；缺项阻断。见 {example}。",
            "--run-dir": "verify/report 必填。仓库外 0700 目录，按本次验收创建；只写私有回执。",
            "--mode": "默认 preflight，只做本机校验；verify 执行获准的只读探针。",
            "授权": "目标账号、引用资源和业务调用须在已确认的非生产范围。发布、轮换和授权更新由所有者的 Terraform 根完成。",
        }
        if test_data_scope:
            notes["--mode"] = (
                "默认 preflight，只做本机校验；verify 会写入和清理本轮合成测试数据。"
            )
            notes["授权"] += " " + test_data_scope
        if phases:
            notes["--phase"] = "verify 必填，依次执行 " + " → ".join(phases)
        if correlate:
            notes["--evidence"] = (
                "report 必填；关联先前 verify 的回执与 0600 平台导出。"
            )
        secrets = {
            **dict.fromkeys(CREDENTIALS[:2], "verify 必填，私有环境注入，只读权限"),
            CREDENTIALS[2]: "临时凭据必填",
            **{
                key: desc[0] if isinstance(desc, tuple) else desc
                for key, desc in env.items()
            },
        }
        if args.json:
            modes = (
                ("preflight", "verify", "report")
                if correlate
                else ("preflight", "verify")
            )
            output = dependency_json(
                case,
                site,
                fields,
                secrets,
                notes,
                modes,
                modules,
                optional_fields,
                defaults,
            )
            print(json.dumps(output, ensure_ascii=False, indent=2))
        else:
            print(f"{case.upper()} 输入清单")
            for group in (notes, fields, secrets):
                for field, description in group.items():
                    print(f"  - {field} · {description}")
            print("  - Python 依赖 · " + "、".join(("yaml", *CLOUD_MODULES, *modules)))
        return 0

    result = {"schema_version": 1, "scenario": case}
    if args.json and not args.doctor:
        return finish(result, "blocked", "JSON_REQUIRES_DEPENDENCIES_OR_DOCTOR")
    if args.doctor and args.mode != "preflight":
        return finish(result, "blocked", "FOUNDATION_DOCTOR_MODE_INVALID")
    print(
        f"{case} 输入清单见 python3 {parser.prog} --dependencies",
        file=sys.stderr,
        flush=True,
    )
    missing = ["--config"] if args.config is None else []
    if args.mode != "preflight" and args.run_dir is None:
        missing.append("--run-dir")
    if args.mode == "verify" and phases and args.phase is None:
        missing.append("--phase")
    if args.mode == "report" and args.evidence is None:
        missing.append("--evidence")
    if correlate and args.mode != "report" and args.evidence is not None:
        return finish(result, "blocked", "FOUNDATION_EVIDENCE_MODE_INVALID")
    if args.mode == "verify":
        missing += [name for name in CREDENTIALS[:2] if not os.getenv(name)]
        missing += [
            name
            for name in env
            if not os.getenv(name)
            and (not isinstance(env[name], tuple) or args.phase in env[name][1])
        ]
    try:
        config = private_json(args.config) if args.config is not None else {}
        if args.config is not None:
            missing += [
                name
                for name in fields
                if name not in optional_fields
                and (name not in config or config[name] in (None, ""))
            ]
        if missing:
            return finish(
                result, "blocked", "FOUNDATION_INPUTS_REQUIRED", missing=missing
            )
        require(
            type(config["schema_version"]) is int
            and config["schema_version"] == 1
            and config["environment"] == "non-production"
            and valid_id(config["expected_account_id"], r"[0-9]{5,20}")
            and valid_id(config["region"], r"[a-z]{2}(?:-[a-z0-9]+)+")
            and set(config) <= set(fields)
            and set(fields) - set(optional_fields) <= set(config),
            "FOUNDATION_CONFIG_INVALID",
        )
        needed = (
            ("yaml", *CLOUD_MODULES)
            if args.mode == "report"
            else ("yaml", *CLOUD_MODULES, *modules)
        )
        unavailable = [
            name for name in needed if importlib.util.find_spec(name) is None
        ]
        if unavailable:
            return finish(
                result,
                "blocked",
                "FOUNDATION_DEPENDENCIES_UNAVAILABLE",
                modules=unavailable,
            )
        report.assert_no_secrets(config)
        validate(config)
        contract = (
            acceptance.load_contract(site / f"acceptance.{profile}.yaml")
            if profile
            else acceptance.load_case_acceptance(site / "case.yaml")
        )
        if args.mode == "preflight":
            return finish(result, "ready-offline")

        from engine.provision.discovery import private_directory

        directory = private_directory(args.run_dir.expanduser())
        secrets = [os.getenv(name) for name in (*CREDENTIALS, *env)]
        if args.mode == "verify":
            with redirect_stdout(sys.stderr):
                facts, source = verify(
                    config, directory, getattr(args, "phase", None), secrets
                )
        else:
            facts, source = correlate(config, directory, private_json(args.evidence))
        if callable(provisioned_by):
            provisioned_by = provisioned_by(source)
            require(
                provisioned_by in ("manual", "terraform", "external"),
                "FOUNDATION_PROVENANCE_INVALID",
            )
        delivery = report.new_report(
            subject_id=case.upper(),
            run_id=uuid4().hex,
            provisioned_by=provisioned_by,
            environment="non-production",
            assertions=acceptance.evaluate_contract(contract, facts, provisioned_by),
            contract=contract.label,
            source=source,
        )
        report_path = directory / ("report-" + delivery["run_id"] + ".json")
        report.write_report(report_path, delivery, secrets)
        summary = {row["assertion_id"]: row["status"] for row in delivery["assertions"]}
        return finish(
            result, delivery["status"], report=str(report_path), assertions=summary
        )
    except Blocked as exc:
        if getattr(exc, "security_event", None) is not None:
            if callable(provisioned_by):
                provisioned_by = (
                    "manual"  # No successful source resolution on an interrupted probe.
                )
            delivery = report.new_report(
                subject_id=case.upper(),
                run_id=uuid4().hex,
                provisioned_by=provisioned_by,
                environment="non-production",
                assertions=acceptance.evaluate_contract(contract, {}, provisioned_by),
                contract=contract.label,
                source={"code": str(exc)},
            )
            report_path = directory / ("report-" + delivery["run_id"] + ".json")
            report.write_report(report_path, delivery, secrets)
            return finish(result, delivery["status"], str(exc), report=str(report_path))
        return finish(result, "blocked", str(exc))
    except (acceptance.ContractError, report.ReportError, DraftBlocked) as exc:
        return finish(result, "blocked", exc.code)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError):
        return finish(result, "blocked", "FOUNDATION_INPUT_OR_READBACK_INVALID")


def finish(result, status, code=None, **extra):
    print(
        json.dumps(dict(result, status=status, code=code, **extra), ensure_ascii=False)
    )
    return (
        0
        if status
        in ("passed", "ready-offline", "ready-for-approval", "reconciled", "destroyed")
        else 1
        if status == "failed"
        else 2
    )
