"""Reference-first S04 delivery. Only Terraform writes cloud resources."""

import argparse
from datetime import datetime, timezone
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from types import SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = ROOT / "runtime"
REPO = ROOT.parent.parent
sys.path.insert(1, str(REPO))  # shared engine package
sys.path.insert(2, str(RUNTIME))  # local OIDC and OpenViking helpers
TF_ROOT = ROOT / "terraform/customer"
FILES = (
    "Dockerfile",
    ".dockerignore",
    "requirements-hosted.txt",
    "hosted_app.py",
    "hosted_logic.py",
    "openviking_client.py",
    "oidc_app.py",
    "agent.py",
    "fixtures/faq.json",
    "runtime-wheels.json",
)
ID_HOST = re.compile(
    r"userpool-[0-9a-f-]+\.userpool\.auth\.id\.cn-beijing\.volces\.com"
)


class Blocked(RuntimeError):
    pass


def require(condition, code):
    if not condition:
        raise Blocked(code)


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def private_directory(path):
    require(not path.is_symlink(), "S04_PRIVATE_DIRECTORY_SYMLINK")
    path = path.resolve()
    require(
        not path.is_relative_to(REPO), "S04_PRIVATE_DIRECTORY_OUTSIDE_REPO_REQUIRED"
    )
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(
        path.stat().st_uid == os.getuid() and not path.stat().st_mode & 0o077,
        "S04_PRIVATE_DIRECTORY_PERMISSIONS",
    )
    # Runner venv intentionally has interpreter symlinks; delivery files do not.
    require(
        not any(p.is_symlink() for p in path.iterdir()), "S04_RUN_DIRECTORY_SYMLINK"
    )
    return path


def read_private(path):
    require(
        not path.is_symlink()
        and path.is_file()
        and not path.resolve().is_relative_to(REPO)
        and path.stat().st_uid == os.getuid()
        and not path.stat().st_mode & 0o077,
        "S04_PRIVATE_CONFIG_PERMISSIONS",
    )
    return json.loads(path.read_text())


def identity_url(url, host=None):
    require(isinstance(url, str), "S04_IDENTITY_ENDPOINT")
    u = urlsplit(url)
    require(
        u.scheme == "https"
        and bool(ID_HOST.fullmatch(u.netloc))
        and not u.query
        and not u.fragment
        and (host is None or u.netloc == host),
        "S04_IDENTITY_ENDPOINT",
    )
    return url


def binding(paths):
    return hashlib.sha256(
        json.dumps(
            [(str(p.resolve()), digest(p)) for p in paths], separators=(",", ":")
        ).encode()
    ).hexdigest()


def approve(expected, paths, supplied, directory):
    require(
        expected == supplied and expected == binding(paths),
        "S04_APPROVAL_BINDING_CHANGED",
    )
    try:
        with (directory / ("attempt-" + expected + ".json")).open("x") as out:
            json.dump(
                {
                    "schema_version": 1,
                    "status": "started",
                    "approval_binding": expected,
                },
                out,
            )
    except FileExistsError:
        raise Blocked("S04_PLAN_ALREADY_ATTEMPTED") from None


def scope_grant(args, cfg, directory):
    """Share the customer scope used by S01–S06; no login secrets in its inputs."""
    from engine.provision.authorization import scope_authorization
    from engine.errors import Blocked as ScopeBlocked

    try:
        return scope_authorization(
            SimpleNamespace(
                run=directory, config=cfg, checksum=args.provider_sha256, env=os.environ
            ),
            cfg["expected_account_id"],
            "s04",
        )
    except ScopeBlocked as exc:
        raise Blocked(str(exc)) from None


def consume_scope(grant, obj, saved, phase):
    from engine.errors import Blocked as ScopeBlocked

    try:
        return grant.consume(obj, digest(saved), phase)
    except ScopeBlocked as exc:
        raise Blocked(str(exc)) from None


def plan_authorization(args, grant, bound):
    """Select a fresh plan binding under a grant; plan-only mode never applies."""
    if args.mode == "plan":
        return None
    if args.plan_approval:
        return args.plan_approval
    require(grant is not None, "SCOPE_AUTHORIZATION_REQUIRED")
    from engine.errors import Blocked as ScopeBlocked

    try:
        grant.check()
    except ScopeBlocked as exc:
        raise Blocked(str(exc)) from None
    return bound


_STAGE_CLOCK = [time.monotonic()]


def stage_done(report, name):
    """Append one in-process stage duration (evidence for delivery.ready-within)."""
    now = time.monotonic()
    report.setdefault("stage_durations", []).append(
        {"name": name, "duration_ms": int((now - _STAGE_CLOCK[0]) * 1000)}
    )
    _STAGE_CLOCK[0] = now


def convergence_summary(path):
    return {"sha256": digest(path), "changes": 0, "observed_at": int(time.time())}


def scope_draft(directory, obj, saved, cfg, label):
    """Write an unconfirmed scope draft next to the saved plan; never affects the main flow."""
    try:
        from engine.provision import scope_draft as drafts

        sha = digest(saved)
        draft_path = directory / f"scope-draft-{sha[:12]}.json"
        summary_path = directory / f"scope-draft-{sha[:12]}.summary.txt"
        if draft_path.exists() and summary_path.exists():
            text = summary_path.read_text()
        else:
            draft, summary = drafts.build_draft(
                {label: obj},
                scenario="s04",
                run_dir=str(directory),
                account_id=cfg["expected_account_id"],
                region=cfg["region"],
                plan_sha256={label: sha},
            )
            text = drafts.render_summary(summary)
            drafts.write_private(
                draft_path,
                json.dumps(draft, indent=2, ensure_ascii=False).encode() + b"\n",
            )
            drafts.write_private(summary_path, text.encode())
        print(text, end="", flush=True)
        print(
            "确认后生成范围授权（一次确认覆盖本场景全部计划动作）：python3 deploy.py s04 --confirm-scope "
            f"{draft_path} --confirmed-by <姓名> --out <授权文件路径>",
            flush=True,
        )
        return draft_path
    except (
        Exception
    ) as exc:  # the draft is a convenience; the approval flow stays unchanged
        print(
            f"S04 scope draft not generated: {getattr(exc, 'code', type(exc).__name__)}",
            file=sys.stderr,
        )
        return None


def check_subjects(a, b, allowed):
    require(
        isinstance(a.get("sub"), str)
        and a["sub"] == allowed
        and isinstance(b.get("sub"), str)
        and b["sub"]
        and b["sub"] != a["sub"],
        "S04_TOKEN_SUBJECT_MISMATCH",
    )


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n")
    path.chmod(0o600)


def markdown_report(report):
    requests = (report.get("acceptance") or {}).get("requests") or {}
    if isinstance(requests, list):
        labels = {
            "faq": "write",
            "session_read": "resume",
            "unknown": "unknown_question",
        }
        requests = {
            labels.get(row["step"], row["step"]): {
                **row,
                "http": row.get("status"),
                "apmplus": row.get("list_span_receipt"),
            }
            for row in requests
        }
    missing = report.get("provider_missing_resources") or []
    provider_details = (
        ("- Provider缺失资源：" + ", ".join(f"`{name}`" for name in missing) + "\n")
        if missing
        else ""
    )
    rows = []
    for key, label in (
        ("anonymous", "匿名拒绝"),
        ("write", "知识检索与会话写入"),
        ("resume", "同主体跨实例续读"),
        ("denied", "异主体拒绝"),
        ("missing", "未知会话"),
        ("unknown_question", "未知问题人工兜底"),
    ):
        value = requests.get(key) or {}
        rows.append(
            f"| {label} | {value.get('http', '未执行')} | "
            f"{value.get('trace_id', '未执行')} | "
            f"{'已关联' if value.get('apmplus') else '未关联／不适用'} |"
        )
    return (
        "# S04 交付执行记录\n\n"
        f"- 状态：`{report['status']}`\n- 资源来源：`{report['provisionedBy']}`\n"
        f"- 错误码：`{report.get('code', 'none')}`\n"
        + provider_details
        + f"- 完整 Plan：`{report.get('convergence', '未执行')}`\n\n"
        "| 验收项 | HTTP | Trace ID | 平台 Trace |\n|---|---|---|---|\n"
        + "\n".join(rows)
        + "\n\n"
        "逐请求回执、Span 数与阶段结果见同目录 delivery-report.json / acceptance.json。\n"
        "Viking 空结果、历史数据恢复及清理不纳入此次入口的通过结论。\n"
        "私有 Terraform 日志、输入、计划和 State 不对外分发。\n"
    )


class Terraform:
    def __init__(self, executable, directory, provider, root=TF_ROOT):
        self.executable, self.directory = executable, directory
        self.root = root
        self.env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("TF_", "S04_LOGIN_")) and k != "SDK_DEBUG"
        }
        # Terraform local-exec runs from the staged root, where pyenv may
        # resolve a different Python without the delivery dependencies.
        self.env["PATH"] = os.pathsep.join(
            (str(Path(sys.executable).parent), self.env.get("PATH", os.defpath))
        )
        rc = directory / "terraform.rc"
        from engine.bootstrap.official_provider import (
            installation_config,
            installation_root,
        )

        rc.write_text(installation_config(directory, provider, digest(provider)))
        self.root = installation_root(directory, root, digest(provider))
        self.env.update(
            TF_CLI_CONFIG_FILE=str(rc),
            TF_DATA_DIR=str(directory / "tf-data"),
            TF_IN_AUTOMATION="1",
            TF_INPUT="0",
        )
        self.count = 0
        self.log_prefix = uuid4().hex[:12]

    def run(self, arguments, allowed=(0,)):
        if arguments[0] in ("init", "plan", "apply", "destroy"):
            from engine.bootstrap.official_provider import require_supported_root

            require_supported_root(self.root)
        self.count += 1
        log = self.directory / f"terraform-{self.log_prefix}-{self.count:02d}.log"
        result = subprocess.run(
            [self.executable, f"-chdir={self.root}", *arguments],
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        # Terraform output and diagnostics can contain state values or signed URLs.
        # Keep them available to the caller in memory, never copy them to logs.
        write_json(
            log,
            {
                "command": "state list"
                if arguments[:2] == ["state", "list"]
                else arguments[0],
                "return_code": result.returncode,
                "stdout_bytes": len(result.stdout),
                "stderr_bytes": len(result.stderr),
            },
        )
        require(result.returncode in allowed, "S04_TERRAFORM_COMMAND_FAILED")
        return result

    def plan(self, output):
        return self.run(
            [
                "plan",
                "-input=false",
                "-detailed-exitcode",
                "-state=" + str(self.directory / "terraform.tfstate"),
                "-var-file=" + str(self.directory / "inputs.tfvars.json"),
                "-out=" + str(output),
            ],
            allowed=(0, 2),
        )


def preflight(cloud, cfg, create_image_repository=False):
    from engine.provision.cloud import cloud_call, request_id, TIMEOUT
    import volcenginesdkiam as iam
    import volcenginesdkcr as cr

    cloud.account()
    notes = {"account": "matched", "region": cfg["region"], "references": {}}
    for action, field, wrapper, id_key in (
        ("GetKnowledgeBase", "knowledge_id", "KnowledgeBase", "KnowledgeId"),
        ("GetSessionStore", "session_store_id", "SessionStore", "SessionStoreId"),
    ):
        if field == "knowledge_id" and field not in cfg["foundation"]:
            continue  # OpenViking is checked independently by the v2 customer entry.
        obj, status, headers = cloud.agent(action, {id_key: cfg["foundation"][field]})
        value = obj.get(wrapper, obj) if isinstance(obj, dict) else {}
        require(
            status == 200
            and value.get(id_key) == cfg["foundation"][field]
            and value.get("Status") == "Ready",
            "S04_REFERENCE_NOT_READY",
        )
        if field == "session_store_id":
            require(
                value.get("VpcId") == cfg["foundation"]["vpc_id"],
                "S04_SESSION_STORE_NETWORK_MISMATCH",
            )
        notes["references"][field] = {
            "status": "Ready",
            "request_receipt": request_id(headers),
        }
    role = cloud_call(
        "IAM_RUNTIME_ROLE",
        iam.IAMApi(cloud.api).get_role,
        iam.GetRoleRequest(role_name=cfg["foundation"]["runtime_role"]),
        **TIMEOUT,
    ).role
    require(
        role.role_name == cfg["foundation"]["runtime_role"]
        and "vefaas" in role.trust_policy_document,
        "S04_RUNTIME_ROLE_TRUST",
    )
    image = cloud.config["runtime_image_build"]
    repositories = cloud_call(
        "CR_REPOSITORY",
        cloud.cr.list_repositories,
        cr.ListRepositoriesRequest(
            registry=image["registry"],
            page_number=1,
            page_size=10,
            filter=cr.FilterForListRepositoriesInput(
                names=[image["repository"]], namespaces=[image["namespace"]]
            ),
        ),
        **TIMEOUT,
    )
    items = repositories.items or []
    require(
        (
            len(items) == 1
            and items[0].name == image["repository"]
            and items[0].namespace == image["namespace"]
        )
        or (create_image_repository and not items),
        "S04_REPOSITORY_NOT_FOUND",
    )
    if create_image_repository:
        registries = cloud_call(
            "CR_REGISTRY",
            cloud.cr.list_registries,
            cr.ListRegistriesRequest(
                page_number=1,
                page_size=10,
                filter=cr.FilterForListRegistriesInput(names=[image["registry"]]),
            ),
            **TIMEOUT,
        )
        namespaces = cloud_call(
            "CR_NAMESPACE",
            cloud.cr.list_namespaces,
            cr.ListNamespacesRequest(
                registry=image["registry"],
                page_number=1,
                page_size=10,
                filter=cr.FilterForListNamespacesInput(names=[image["namespace"]]),
            ),
            **TIMEOUT,
        )
        require(
            len(registries.items or []) == 1
            and registries.items[0].name == image["registry"]
            and len(namespaces.items or []) == 1
            and namespaces.items[0].name == image["namespace"],
            "S04_REPOSITORY_PARENT_NOT_FOUND",
        )
        notes["references"]["image_repository_parents"] = "matched"
    import volcenginesdkvpc as vpc

    network = vpc.VPCApi(cloud.api)
    subnets = cloud_call(
        "VPC_SUBNET",
        network.describe_subnets,
        vpc.DescribeSubnetsRequest(subnet_ids=[cfg["foundation"]["subnet_id"]]),
        **TIMEOUT,
    )
    require(
        len(subnets.subnets or []) == 1
        and subnets.subnets[0].subnet_id == cfg["foundation"]["subnet_id"]
        and subnets.subnets[0].vpc_id == cfg["foundation"]["vpc_id"]
        and subnets.subnets[0].status == "Available",
        "S04_SUBNET_BINDING",
    )
    vpcs = cloud_call(
        "VPC_REFERENCE",
        network.describe_vpcs,
        vpc.DescribeVpcsRequest(vpc_ids=[cfg["foundation"]["vpc_id"]]),
        **TIMEOUT,
    )
    require(
        len(vpcs.vpcs or []) == 1
        and vpcs.vpcs[0].vpc_id == cfg["foundation"]["vpc_id"]
        and vpcs.vpcs[0].status == "Available",
        "S04_VPC_NOT_AVAILABLE",
    )
    identity_keys(cfg["identity"])
    notes["references"].update(
        runtime_role="trust_verified",
        image_repository="readable" if items else "absent_creation_requested",
        network="matched",
        identity="discovery_and_jwks_verified",
    )
    return notes


def ownership(cloud, rows):
    known = {}
    for row in rows:
        if row["type"] == "volcenginecc_agentkit_runtime":
            ch = row["change"]
            known[ch["after"]["name"]] = (ch.get("before") or {}).get("runtime_id")
    matches, seen, body = {}, set(), {"MaxResults": 100}
    for _ in range(100):
        obj, status, _ = cloud.agent("ListRuntimes", body)
        require(
            status == 200 and isinstance(obj.get("AgentKitRuntimes"), list),
            "S04_RUNTIME_LIST_INVALID",
        )
        for row in obj["AgentKitRuntimes"]:
            if row.get("Name") in known:
                matches.setdefault(row["Name"], []).append(row.get("RuntimeId"))
        token = obj.get("NextToken")
        if not token:
            require(
                all(
                    matches.get(name, []) == ([rid] if rid else [])
                    for name, rid in known.items()
                ),
                "S04_RUNTIME_OWNERSHIP_MISMATCH",
            )
            return
        require(token not in seen, "S04_RUNTIME_PAGINATION_LOOP")
        seen.add(token)
        body["NextToken"] = token
    raise Blocked("S04_RUNTIME_PAGINATION_LIMIT")


def identity_keys(identity):
    import httpx
    import jwt
    from oidc_app import userpool_signing_keys

    with httpx.Client(timeout=20, follow_redirects=False, trust_env=False) as http:
        out = http.get(identity["discovery"])
        require(out.status_code == 200, "S04_DISCOVERY_FAILED")
        discovery = out.json()
        require(discovery.get("issuer") == identity["issuer"], "S04_DISCOVERY_ISSUER")
        jwks_url = identity_url(
            discovery.get("jwks_uri"), urlsplit(identity["issuer"]).netloc
        )
        out = http.get(jwks_url)
        require(out.status_code == 200, "S04_JWKS_FAILED")
        jwks = out.json()
    try:
        userpool_signing_keys(jwks)
    except (ValueError, AttributeError, jwt.PyJWTError):
        raise Blocked("S04_JWKS_UNTRUSTED") from None
    return jwks


def fresh_tokens(identity, mode="token", *, denied_subject=None):
    from oidc_app import verified_id_claims

    jwks = identity_keys(identity)
    if mode == "browser-auto":
        from delivery_login import automatic_tokens

        tokens = automatic_tokens(identity)
    elif mode == "browser":
        require(sys.stdin.isatty(), "S04_INTERACTIVE_LOGIN_REQUIRED")
        from delivery_login import browser_tokens

        tokens = browser_tokens(identity)
    else:
        require(sys.stdin.isatty(), "S04_INTERACTIVE_LOGIN_REQUIRED")
        tokens = {
            name: getpass.getpass(
                f"Employee {name.upper()} fresh OIDC ID token (hidden): "
            )
            for name in ("a", "b")
        }
    try:
        claims = [
            verified_id_claims(
                tokens[n], identity["issuer"], identity["client_id"], jwks
            )
            for n in ("a", "b")
        ]
    except Exception:
        raise Blocked("S04_TOKEN_VERIFICATION_FAILED") from None
    check_subjects(*claims, identity["allowed_subject"])
    require(
        denied_subject is None or claims[1]["sub"] == denied_subject,
        "S04_TOKEN_SUBJECT_MISMATCH",
    )
    return tokens


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--provider-bin", type=Path, required=True)
    parser.add_argument("--provider-sha256", required=True)
    parser.add_argument("--terraform", default="terraform")
    parser.add_argument(
        "--mode",
        choices=("deploy", "preflight", "plan", "verify", "destroy"),
        default="deploy",
        help="destroy: preview unless --yes with --plan-approval or a delete scope",
    )
    parser.add_argument("--plan-approval")
    parser.add_argument("--targets", type=Path)
    parser.add_argument("--login", choices=("browser-auto",), default="browser-auto")
    parser.add_argument(
        "--create-image-repository",
        action="store_true",
        help="create only the private run repository in existing registry/namespace",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="destroy: execute once with --plan-approval from the reviewed preview",
    )
    parser.add_argument(
        "--include-dependencies",
        action="store_true",
        help="destroy: also delete the build dependencies this run created",
    )
    args = parser.parse_args()
    os.environ["AGENT_INFRA_SCENARIO"] = "s04"
    os.umask(0o077)
    from customer_foundation import validate_public_config

    try:
        cfg = read_private(args.config)
        validate_public_config(cfg)
        if args.mode == "destroy":
            require(
                args.yes == bool(args.plan_approval), "S04_DESTROY_APPROVAL_REQUIRED"
            )
            bound = private_directory(args.run_dir) / "account-bound-config.json"
            require(
                bound.is_file() and cfg == read_private(bound),
                "S04_CUSTOMER_INPUT_CHANGED",
            )
    except (Blocked, OSError, ValueError) as exc:
        code = str(exc) if isinstance(exc, Blocked) else "S04_LOCAL_SETUP_FAILED"
        print(json.dumps({"schema_version": 1, "status": "blocked", "code": code}))
        return 2
    if args.mode == "destroy":
        import cleanup  # never writes delivery-report.json

        return cleanup.main(args)
    directory = private_directory(args.run_dir)
    _STAGE_CLOCK[0] = time.monotonic()
    report = {
        "schema_version": "s04-delivery/v1",
        "run_id": uuid4().hex,
        "status": "blocked",
        "provisionedBy": "UNKNOWN",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "scope": "existing references; two Beijing Shared Runtimes; no model calls",
        "limitations": [
            "customer corpus must match runtime/fixtures/faq.json",
            "empty Viking search is covered by the separate S04 report",
            "no production, automatic destruction or history recovery",
        ],
    }
    try:
        from customer_delivery import execute as execute_customer

        execute_customer(args, report)
    except Exception as exc:
        # SDK/HTTP exception text may contain credentials or private resource fields.
        code = str(exc) if isinstance(exc, RuntimeError) else "S04_DELIVERY_FAILED"
        report["code"] = (
            code
            if re.fullmatch(r"(?:S04_|SCOPE_|PREVIOUS_APPLY_)[A-Z0-9_]+", code)
            else "S04_DELIVERY_FAILED"
        )
    if args.mode in ("deploy", "verify"):
        try:
            import unified_report

            runtimes = directory / "runtimes.json"
            unified_report.write(
                directory,
                report,
                mode=args.mode,
                runtimes=read_private(runtimes)
                if report["status"] == "passed" and runtimes.is_file()
                else None,
            )
        except Exception:
            current = directory / "delivery-report.v1.json"
            try:
                if current.is_file() and not current.is_symlink():
                    current.rename(
                        directory / f"delivery-report.v1.before-{report['run_id']}.json"
                    )
            except OSError:
                pass  # The blocked run explicitly invalidates the canonical report for this run.
            report["unified_report"] = {
                "status": "blocked",
                "code": "S04_UNIFIED_REPORT_FAILED",
            }
            if report["status"] == "passed":
                report.update(status="blocked", code="S04_UNIFIED_REPORT_FAILED")
            print("S04_UNIFIED_REPORT_FAILED", file=sys.stderr, flush=True)
    write_json(directory / ("delivery-report-" + report["run_id"] + ".json"), report)
    if args.mode == "preflight":
        # Preflight must not overwrite an earlier successful delivery report.
        main_report = directory / "preflight.json"
        write_json(main_report, report)
    else:
        main_report = directory / "delivery-report.json"
        write_json(main_report, report)
        (directory / "delivery-report.md").write_text(markdown_report(report))
    print(
        json.dumps(
            {
                "schema_version": 1,
                "status": report["status"],
                "code": report.get("code"),
                "report": str(main_report),
            }
        ),
        flush=True,
    )
    return (
        0
        if report["status"] in ("passed", "preflight-passed", "awaiting-plan-approval")
        else 2
    )


if __name__ == "__main__":
    sys.modules["delivery"] = sys.modules[__name__]
    raise SystemExit(main())
