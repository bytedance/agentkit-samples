"""Shared, value-free S01/S02 readiness summary. No API calls or deployment authority."""

import re


def remediation(code):
    """Return the next action and responsible role without interpolating input or API details."""
    if code == "SCOPE_AUTHORIZATION_LAUNCH_SELECTION_CHANGED":
        return "approver", "沿用预检的资源参数和入口，或者用新参数重新预检并确认授权。"
    if code == "BUILD_DEPENDENCY_INPUT_CHANGED":
        return (
            "build-owner",
            "按原私有运行目录的 build-dependencies/config.json 显式提供已冻结的引用；新部署用新目录。",
        )
    if code == "MODEL_DEPENDENCY_TARGET_CHANGED":
        return (
            "model-owner",
            "核对原私有运行目录的模型依赖配置和回执；续跑显式保留已冻结的引用，新部署用新目录。",
        )
    if code == "MODEL_REFERENCE_PAIR_REQUIRED":
        return "model-owner", "指定 --model-provider-id 时须同时给 --gateway-id。"
    if code in (
        "S01_NAMESPACE_REQUIRES_REGISTRY_REFERENCE",
        "S02_NAMESPACE_REQUIRES_REGISTRY_REFERENCE",
    ):
        return "build-owner", "指定 --namespace 时须同时给 --registry。"
    for keywords, owner, hint in (
        (("COST_ESTIMATE",), "budget-owner", "按报价和预计用量核对费用。"),
        (("ACCOUNT_QUOTA",), "account-admin", "核对地域可用配额。"),
        (
            (
                "MODEL_DEPENDENCY",
                "MODEL_REFERENCE",
                "MODEL_SELECTED",
                "MODEL_ROUTE",
                "DISCOVERY_ROUTE",
            ),
            "model-owner",
            "在目标地域选择已有可用的完整模型路由，成对提供 --gateway-id 和 --model-provider-id。",
        ),
        (
            ("BUDGET", "SCOPE_AUTHORIZATION", "APPROVAL"),
            "approver",
            "核对非生产授权的账号、地域、运行目录、预算和操作范围，按实际需求调整输入或由授权人重新确认。",
        ),
        (
            ("QUOTA", "CONSUMER"),
            "model-owner",
            "核对 Consumer 的模型范围与每分钟 Token 上限，配置正整数并确认不超授权。",
        ),
        (
            ("IAM", "ROLE", "PERMISSION", "FORBIDDEN"),
            "iam-admin",
            "核对部署身份的只读权限、Runtime 角色信任策略和读取 Consumer Key 的权限。",
        ),
        (
            ("ACCOUNT", "REGION", "STS", "TARGET", "CREDENTIAL"),
            "account-admin",
            "核对 STS 身份、目标账号与地域，使用受控凭据注入，勿把密钥写入配置。",
        ),
        (
            ("PROVIDER", "TERRAFORM", "RUNNER", "TOOL", "HOST"),
            "operator",
            "核对当前平台、Terraform 和固定 Provider 的发行摘要、锁文件与 Schema。",
        ),
        (
            ("BUILD", "PIPELINE", "WORKSPACE", "TOS", "IMAGE", "CR_"),
            "build-owner",
            "核对同地域构建依赖、仓库权限和镜像摘要。新建依赖须列入授权。",
        ),
        (
            ("FRAMEWORK", "MIGRATION", "DEPENDENCY"),
            "application-owner",
            "核对迁入应用的框架版本、运行依赖、入口及回放契约。",
        ),
    ):
        if any(word in code for word in keywords):
            return owner, hint
    return "operator", "按场景输入清单核对配置和私有运行目录，再执行预检。"


def _action(code, hint=None):
    code = (
        code
        if isinstance(code, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{1,95}", code)
        else "PREFLIGHT_BLOCKED"
    )
    owner, advice = remediation(code)
    return {"code": code, "owner": owner, "hint": hint or advice}


def summary(case, *, checks=None, config=None, code=None, budget=False):
    """Offline checks describe intent. Only completed preflight reads substantiate live checks."""
    offline = checks is not None
    checked = (
        not offline
        and code is None
        and isinstance(config, dict)
        and bool(config.get("model_route"))
    )
    issues = [
        dict(_action(c.code, c.hint), id=c.id, inputs=c.via)
        for c in checks or ()
        if c.status in ("missing", "blocked")
    ]
    if code:
        issues.append(_action(code))
    cfg = config if isinstance(config, dict) else {}
    image = cfg.get("runtime_image_build")
    deps = dict.fromkeys(
        ("model_route", "runtime_role", "consumer", "build", "runtime"), "managed"
    )
    if cfg and cfg.get("model_route") and cfg.get("runtime_deployment"):
        deps.update(
            model_route="reference",
            runtime_role="managed" if cfg.get("runtime_role_create") else "reference",
            consumer="reference" if cfg.get("consumer_reference") else "managed",
            build="reference" if image else "not_applicable",
        )
        if cfg.get("runtime_role_policy_document"):
            deps["role_supplement"] = "managed"
        if isinstance(image, dict):
            for key in ("registry", "namespace", "repository"):
                deps[key] = "reference" if image.get("existing_" + key) else "managed"
        if cfg.get("runtime_gateway_id"):
            deps["runtime_gateway"] = "reference"
    elif offline:
        for c in checks:
            if c.code == "REFERENCE_READBACK_REQUIRED":
                if c.id == "model.route" and "--model-provider-id" in c.via:
                    deps["model_route"] = "reference"
                if c.id == "role.runtime":
                    deps["runtime_role"] = "reference"
                if c.id == "build.parents" and {
                    "--tos-bucket",
                    "--cp-workspace-id",
                    "--cp-pipeline-id",
                } <= set(c.via):
                    deps["build"] = "reference"
    evidence = {
        k: "passed" if checked else "UNKNOWN"
        for k in (
            "account_identity",
            "provider_schema",
            "model_route",
            "runtime_ownership",
        )
    }
    evidence["runtime_role"] = (
        "passed"
        if checked
        and deps["runtime_role"] == "reference"
        and "role_supplement" not in deps
        else "UNKNOWN"
    )
    evidence["consumer_quota"] = (
        "passed" if checked and deps["consumer"] == "reference" else "UNKNOWN"
    )
    evidence["build_references"] = (
        ("passed" if image else "not_applicable") if checked else "UNKNOWN"
    )
    evidence["region"] = "references_verified" if checked else "UNKNOWN"
    evidence.update(
        iam_write_permissions="UNKNOWN",
        account_quota="UNKNOWN",
        cost_estimate="UNKNOWN",
    )
    if offline and any(c.code in ("REGION_SELECTED", "REGION_DEFAULT") for c in checks):
        evidence["region"] = "selected"
    followup = [
        _action(
            "IAM_WRITE_SCOPE_UNKNOWN", "部署身份的写权限仍需按授权与具体计划核对。"
        ),
        _action(
            "ACCOUNT_QUOTA_UNKNOWN",
            "向账号管理员核对目标地域的 Runtime、网关与构建剩余配额。",
        ),
        _action(
            "COST_ESTIMATE_UNKNOWN",
            "用目标地域报价和预计用量复核费用，预算不会自动停止计费。",
        ),
    ]
    if offline and any(c.code == "REGION_UNVALIDATED" for c in checks):
        followup.append(
            _action(
                "REGION_UNVALIDATED",
                "目标地域尚无该场景的真实验收记录，不能据此声明发布通过。",
            )
        )
    if not budget:
        followup.append(
            _action(
                "BUDGET_UNCONFIRMED", "部署前核对 --budget-cny 或范围授权中的预算。"
            )
        )
    return {
        "schema_version": 1,
        "case": case,
        "stage": "doctor" if offline else "preflight",
        "deployability": "blocked" if issues else "UNKNOWN",
        "evidence": evidence,
        "dependencies": deps,
        "blockers": issues,
        "follow_up": followup,
        "estimated_cost_cny": "UNKNOWN",
    }


def failure(case, code):
    return summary(case, code=code or "PREFLIGHT_BLOCKED")
