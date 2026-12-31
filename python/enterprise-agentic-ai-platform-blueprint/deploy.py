#!/usr/bin/env python3
"""Customer entry for scenario delivery and foundational checks."""

import argparse
import hashlib
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent
SCENARIOS = {"s01": "launch-new-basic", "s02": "launch-existing-basic"}
FUNDAMENTALS = {}
OPS = {}
ENTRIES = SCENARIOS
S07_DEPENDENCIES = ()


def engine(name):
    """Import a stdlib-only engine module that sits next to this entry (repo or package root)."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    return importlib.import_module("engine." + name)


def blocked(scenario, code, **extra):
    print(
        json.dumps(
            {
                "schema_version": 1,
                "scenario": scenario,
                "status": "blocked",
                "code": code,
                **extra,
            }
        )
    )
    return 2


def verify_package():
    manifest = ROOT / "tools/delivery/manifest.json"
    if not manifest.exists():
        return
    if manifest.is_symlink():
        raise ValueError("DELIVERY_PACKAGE_MANIFEST_INVALID")
    try:
        obj = json.loads(manifest.read_bytes())
        if (
            not isinstance(obj, dict)
            or obj.get("apiVersion") != "delivery-package/v1"
            or not isinstance(obj.get("source_sha256"), dict)
            or "docs/provider-release.json" not in obj["source_sha256"]
        ):
            raise ValueError()
        for name, expected in obj["source_sha256"].items():
            path = Path(name)
            source = ROOT / path
            if (
                path.is_absolute()
                or ".." in path.parts
                or source.is_symlink()
                or not source.resolve().is_relative_to(ROOT)
                or hashlib.sha256(source.read_bytes()).hexdigest() != expected
            ):
                raise ValueError()
    except (OSError, ValueError, TypeError):
        raise ValueError("DELIVERY_PACKAGE_SOURCE_CHECKSUM") from None


def guard_registry_entry(scenario):
    """Verify the bundled sources before bootstrapping a direct scenario entry."""
    try:
        verify_package()
        retired = {"--provider-profile", "--prepare-provider", "--provider-candidate"}
        if any(arg.partition("=")[0] in retired for arg in sys.argv[1:]):
            raise ValueError("PROVIDER_DESIGNATED_RELEASE_REQUIRED")
    except ValueError as exc:
        raise SystemExit(blocked(scenario, str(exc), cloudWrites=0)) from None


def confirm_scope(scenario, options):
    """Turn a reviewed scope draft into the formal authorization file; no cloud or Terraform."""
    sd = engine("provision.scope_draft")
    parser = argparse.ArgumentParser(
        prog=f"deploy.py {scenario} --confirm-scope", allow_abbrev=False
    )
    parser.add_argument("--confirm-scope", type=Path, required=True)
    parser.add_argument("--confirmed-by", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--include-destructive", action="store_true")
    parser.add_argument("--expires-in", type=int)
    parser.add_argument("--budget-cny", type=float)
    parser.add_argument("--max-model-tokens", type=int)
    parser.add_argument("--max-apply-attempts", type=int)
    args = parser.parse_args(options)
    if scenario not in sd.SCENARIOS:
        return blocked(scenario, "SCOPE_DRAFT_INPUT_INVALID", field="scenario")
    out = args.out.expanduser().absolute()
    if out.resolve().is_relative_to(ROOT):
        return blocked(scenario, "SCOPE_DRAFT_OUTPUT_IN_REPOSITORY", field="--out")
    try:
        path = args.confirm_scope.expanduser()
        if path.is_symlink() or not path.is_file():
            raise sd.DraftBlocked("SCOPE_DRAFT_NOT_A_DRAFT", "--confirm-scope")
        try:
            draft = json.loads(path.read_bytes())
        except (OSError, ValueError):
            raise sd.DraftBlocked(
                "SCOPE_DRAFT_NOT_A_DRAFT", "--confirm-scope"
            ) from None
        now = int(time.time())
        expires_at = None if args.expires_in is None else now + args.expires_in
        authorization, confirmation = sd.confirm(
            draft,
            confirmed_by=args.confirmed_by,
            expires_at=expires_at,
            budget_cny=args.budget_cny,
            max_model_tokens=args.max_model_tokens,
            max_apply_attempts=args.max_apply_attempts,
            include_destructive=args.include_destructive,
            now=now,
        )
        if confirmation["scenario"] != scenario:
            raise sd.DraftBlocked("SCOPE_DRAFT_SCENARIO_MISMATCH", "scenario")
        record = (
            out.parent
            / f"scope-confirmation-{confirmation['authorization_sha256'][:12]}.json"
        )
        if out.exists() or out.is_symlink() or record.exists() or record.is_symlink():
            raise sd.DraftBlocked("SCOPE_DRAFT_OUTPUT_EXISTS")
        sd.write_private(out, sd.dumps_authorization(authorization))
        sd.write_private(
            record,
            json.dumps(
                confirmation, indent=2, sort_keys=True, ensure_ascii=False
            ).encode()
            + b"\n",
        )
    except sd.DraftBlocked as exc:
        extra = {"field": exc.field} if exc.field else {}
        return blocked(scenario, exc.code, **extra)
    actions = authorization["scopes"][scenario]["resource_actions"]
    print(
        json.dumps(
            {
                "schema_version": 1,
                "scenario": scenario,
                "status": "confirmed",
                "authorization": str(out),
                "authorization_sha256": confirmation["authorization_sha256"],
                "confirmation": str(record),
                "expires_at": authorization["expires_at"],
                "budget_cny": authorization["budget_cny"],
                "max_model_tokens": authorization["max_model_tokens"],
                "max_apply_attempts": authorization["max_apply_attempts"],
                "resource_actions": sum(len(v) for v in actions.values()),
                "selected_destructive": confirmation["selected_destructive"],
                "next_command": f"python3 deploy.py {scenario} --deployment-authorization {out}",
            },
            ensure_ascii=False,
        )
    )
    return 0


def main(argv=None):
    try:
        verify_package()
    except ValueError as exc:
        print(json.dumps({"schema_version": 1, "status": "blocked", "code": str(exc)}))
        return 2
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Run deploy.py SCENARIO --dependencies to see what to prepare, "
        "or deploy.py SCENARIO --doctor to check local readiness offline.",
    )
    parser.add_argument("scenario", choices=ENTRIES)
    # Scenario flags, including --help, belong to the selected scenario.
    args = parser.parse_args(argv[:1])
    options = argv[1:]
    if any(
        option.split("=")[0] in {"--input-stage", "--customer-inputs"}
        for option in options
    ):
        return engine("bootstrap.customer_inputs").main(
            args.scenario, ENTRIES[args.scenario], options
        )
    if any(
        option.split("=")[0]
        in {"--environment-file", "--baseline-authorization", "--billing-export"}
        for option in options
    ):
        if args.scenario not in {"s01", "s02"}:
            return blocked(args.scenario, "INDEPENDENT_SCENARIO_INVALID")
        return engine("verify.environment").main(args.scenario, options)
    # Application composition is independently runnable; it never bootstraps Terraform.
    applications = {
        "s03": {"--customer-support": "customer_support.py"},
        "s04": {"--customer-knowledge": "customer_knowledge.py"},
        "s06": {
            "--employee-pilot": "employee_pilot.py",
            "--business-workflow": "business_workflow.py",
        },
        "s07": {"--research-report": "research_report.py"},
    }
    selected = [
        (flag, name)
        for flag, name in applications.get(args.scenario, {}).items()
        if flag in options
    ]
    if len(selected) > 1:
        return blocked(args.scenario, "CUSTOMER_APPLICATION_FLAGS_CONFLICT")
    if selected:
        flag, name = selected[0]
        return subprocess.run(
            [
                sys.executable,
                str(ROOT / "samples" / ENTRIES[args.scenario] / name),
                *[o for o in options if o != flag],
            ]
        ).returncode
    if "--version-regression" in options:
        return blocked(args.scenario, "SCENARIO_ENTRY_UNAVAILABLE")
    if args.scenario in {"f02", "f03"} and any(
        o == "--confirm-scope" or o.startswith("--confirm-scope=") for o in options
    ):
        return confirm_scope(args.scenario, options)
    if args.scenario in OPS or args.scenario in FUNDAMENTALS and args.scenario != "f01":
        entry = ROOT / "samples" / ENTRIES[args.scenario] / "deploy.py"
        if not entry.is_file():
            return blocked(args.scenario, "SCENARIO_ENTRY_UNAVAILABLE")
        return subprocess.run([sys.executable, str(entry), *options]).returncode
    if any(o == "--confirm-scope" or o.startswith("--confirm-scope=") for o in options):
        return confirm_scope(args.scenario, options)
    shared = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    shared.add_argument("--deployment-authorization", type=Path, action="append")
    shared.add_argument("--dependencies", action="store_true")
    shared.add_argument("--doctor", action="store_true")
    shared.add_argument("--json", action="store_true")
    scope, options = shared.parse_known_args(options)
    inputs = engine("bootstrap.inputs")
    has_input_catalog = args.scenario in inputs.CASES
    if scope.doctor:
        authorization = [
            token
            for path in scope.deployment_authorization or ()
            for token in ("--deployment-authorization", str(path))
        ]
        return engine("bootstrap.doctor").main(
            [
                args.scenario,
                *(["--json"] if scope.json else []),
                *options,
                *authorization,
            ]
        )
    if scope.json and not scope.dependencies:
        return blocked(
            args.scenario, "JSON_REQUIRES_DEPENDENCIES_OR_DOCTOR", inputs=["--json"]
        )
    if scope.dependencies and scope.json:
        if args.scenario == "s07":
            print(
                json.dumps(
                    {
                        "schema_version": 1,
                        "kind": "customer-inputs",
                        "case": "s07",
                        "inputs": list(S07_DEPENDENCIES),
                        "guide": "samples/launch-new-efs-workspace/docs/user-guide.md",
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        if not has_input_catalog:
            return blocked(args.scenario, "DEPENDENCIES_JSON_UNAVAILABLE")
        print(
            json.dumps(inputs.render_json(args.scenario), ensure_ascii=False, indent=2)
        )
        return 0
    guide_only = scope.dependencies or not options
    stream = sys.stdout if guide_only else sys.stderr
    if guide_only:
        print(
            f"{args.scenario.upper()} 第一步：准备依赖资源与凭据",
            file=stream,
            flush=True,
        )
        if has_input_catalog:
            print(inputs.render_text(args.scenario), file=stream, end="", flush=True)
        else:
            for dependency in S07_DEPENDENCIES:
                print(f"  - {dependency}", file=stream, flush=True)
        return 0
    doctor_hint = "；就绪检查：--doctor" if has_input_catalog else ""
    print(
        f"{args.scenario} 输入清单：python3 deploy.py {args.scenario} --dependencies{doctor_hint}",
        file=stream,
        flush=True,
    )
    help_requested = "--help" in options or "-h" in options
    if args.scenario in SCENARIOS and help_requested:
        options_help = (
            "--dependencies [--json], --doctor [--json], --confirm-scope DRAFT"
            if has_input_catalog
            else "--dependencies"
        )
        print(
            f"Shared options: {options_help}, --deployment-authorization PATH "
            "(reuse one bounded non-production scope across plans).",
            file=stream,
            flush=True,
        )
    if not help_requested:
        issue = (
            {
                "code": "SHARED_INPUT_VALUE_CONFLICT",
                "inputs": ["--deployment-authorization"],
            }
            if len(set(scope.deployment_authorization or ())) > 1
            else inputs.shared_input_issue(args.scenario, options)
        )
        if issue:
            if args.scenario in ("s01", "s02"):
                mode = (
                    engine("bootstrap.doctor")
                    .parse_options(args.scenario, options)
                    .get("--mode")
                )
                if mode and mode[-1] == "preflight":
                    issue["readiness"] = engine("bootstrap.readiness").failure(
                        args.scenario, issue["code"]
                    )
            return blocked(args.scenario, **issue)
    env = dict(os.environ, AGENT_INFRA_SCENARIO=args.scenario)
    if scope.deployment_authorization:
        env["AGENT_INFRA_DEPLOYMENT_AUTHORIZATION"] = str(
            scope.deployment_authorization[-1]
        )
    entry = ROOT / "samples" / ENTRIES[args.scenario] / "deploy.py"
    if not entry.is_file():
        return blocked(args.scenario, "SCENARIO_ENTRY_UNAVAILABLE")
    return subprocess.run([sys.executable, str(entry), *options], env=env).returncode


if __name__ == "__main__":
    raise SystemExit(main())
