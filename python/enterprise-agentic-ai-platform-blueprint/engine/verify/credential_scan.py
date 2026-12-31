"""Local E10 evidence for S01/S02. Terraform artifacts stay opaque to the report."""

import json
import re
import time
import zipfile

from engine.verify import report
from engine.errors import Blocked, require
from engine.provision.terraform import scan

LOCAL = "credentials.local-clean"
PLATFORM = "credentials.platform-clean"
LOCAL_VERIFIER = "local-credential-scan"
PLATFORM_VERIFIER = "platform-credential-scan"
GAP = "E10_PLATFORM_QUERY_UNVERIFIED"
SCAN_SCHEMA_VERSION = 2
LOG_JSON_LIMIT = 1024 * 1024
JSON_STRUCTURE = re.compile(r'"(?:\\.|[^"\\])*"|[{}\[\]]')


def _files(root, *, recursive=False):
    # Only delivery-owned paths. Never follow links into another run or inspect TF_DATA_DIR.
    for path in root.iterdir():
        if path.name in {
            "plans",
            "logs",
            "image",
            "build-dependencies",
            "model-dependencies",
        } or (recursive and path.is_dir()):
            require(not path.is_symlink() and path.is_dir(), "E10_UNSAFE_ARTIFACT")
            yield from _files(
                path, recursive=recursive or path.name in {"plans", "logs"}
            )
        elif path.name.endswith(
            (".tfplan", ".tfstate", ".tfstate.backup", ".log", ".jsonl")
        ):
            require(not path.is_symlink() and path.is_file(), "E10_UNSAFE_ARTIFACT")
            yield path


def _check_log(path, secrets, provider_schema=None):
    checked_schema = False
    record, depth, size = [], 0, 0
    with path.open("rb") as stream:
        for raw in stream:
            line = raw.decode("utf-8", errors="replace")
            # Older S02 runners appended the entire public schema to terraform.log.
            # Its field descriptions contain example assignments. Only an exact
            # match with the freshly validated plugin output is documentation.
            if provider_schema and raw == provider_schema:
                if not checked_schema:
                    schema = json.loads(raw)
                    require(
                        isinstance(schema, dict)
                        and isinstance(schema.get("provider_schemas"), dict)
                        and all(
                            rule == "assignment"
                            for _, rule in report.find_secrets(line, secrets)
                        )
                        and all(
                            rule == "assignment"
                            and field.startswith("$.provider_schemas.")
                            and field.endswith(".description")
                            for field, rule in report.find_secrets(schema, secrets)
                        ),
                        "E10_SECRET_IN_LOG",
                    )
                    checked_schema = True
                continue
            require(not report.find_secrets(line, secrets), "E10_SECRET_IN_LOG")
            if record or line.lstrip().startswith(("{", "[")):
                record.append(line)
                size += len(raw)
                require(size <= LOG_JSON_LIMIT, "E10_LOG_JSON_TOO_LARGE")
                for match in JSON_STRUCTURE.finditer(line):
                    token = match[0]
                    if token in ("{", "["):
                        depth += 1
                    elif token in ("}", "]"):
                        depth -= 1
                if depth > 0:
                    continue
                content = "".join(record)
                record, depth, size = [], 0, 0
                try:
                    obj = json.loads(content)
                except RecursionError:
                    raise Blocked("E10_LOG_JSON_INVALID") from None
                except ValueError:
                    continue
                require(not report.find_secrets(obj, secrets), "E10_SECRET_IN_LOG")
    require(not record, "E10_LOG_JSON_INCOMPLETE")


def record(directory, receipt, secrets, subject, *, provider_schema=None):
    """Scan before saving. Never return paths, matched strings, indices or hashes of secrets."""
    known = {s for s in secrets if isinstance(s, str) and s}
    require(known, "E10_CREDENTIALS_UNAVAILABLE")
    needles = known | {
        json.dumps(s, ensure_ascii=ascii_only)[1:-1]
        for s in known
        for ascii_only in (True, False)
    }
    # S02's historical credential field contains a fixed retrieval instruction.
    fields = dict(receipt)
    if (
        fields.get("credential")
        == "Runtime KeyAuth; read via authorized GetRuntime, never printed"
    ):
        require(
            not report.find_secrets(fields.pop("credential"), needles),
            "E10_SECRET_IN_RECEIPT",
        )
    require(not report.find_secrets(fields, needles), "E10_SECRET_IN_RECEIPT")
    plan = receipt.get("zero_change_plan") or receipt.get("assertions", {}).get(
        "terraform.reapply-no-change", {}
    )
    counts = dict(plans=0, states=0, logs=0)
    drift = state = terraform_log = False
    try:
        for path in _files(directory):
            if path.suffix in (".log", ".jsonl"):
                schema = (
                    provider_schema
                    if subject == "S02" and path == directory / "terraform.log"
                    else None
                )
                _check_log(path, needles, schema)
                counts["logs"] += 1
                terraform_log |= path == directory / "terraform.log"
            elif path.suffix == ".tfplan":
                sha = scan(path, needles)
                counts["plans"] += 1
                if path == directory / "drift.tfplan":
                    require(sha == plan.get("plan_sha256"), "E10_PLAN_MISMATCH")
                    drift = True
            else:
                require(path.stat().st_size > 0, "E10_STATE_EMPTY")
                scan(path, needles)
                counts["states"] += 1
                state |= path == directory / "terraform.tfstate"
    except (OSError, zipfile.BadZipFile, RuntimeError, EOFError):
        raise Blocked("E10_ARTIFACT_UNREADABLE") from None
    require(
        state and drift and (subject != "S02" or terraform_log), "E10_ARTIFACT_MISSING"
    )
    receipt["credential_scan"] = dict(
        schema_version=SCAN_SCHEMA_VERSION,
        subject=subject,
        delivery_run=receipt["delivery_run"],
        runtime_id=receipt["runtime_id"],
        plan_sha256=plan["plan_sha256"],
        observed_at=int(time.time()),
        receipt_checked=True,
        findings=0,
        **counts,
    )


def valid(proof, subject, run, runtime, sha):
    return (
        isinstance(proof, dict)
        and set(proof)
        == {
            "schema_version",
            "subject",
            "delivery_run",
            "runtime_id",
            "plan_sha256",
            "observed_at",
            "receipt_checked",
            "findings",
            "plans",
            "states",
            "logs",
        }
        and all(
            type(proof[k]) is int and proof[k] >= minimum
            for k, minimum in (
                ("plans", 1),
                ("states", 1),
                ("logs", 1 if subject == "S02" else 0),
                ("observed_at", 1),
            )
        )
        and type(proof["schema_version"]) is int
        and proof["schema_version"] == SCAN_SCHEMA_VERSION
        and type(proof["findings"]) is int
        and proof["findings"] == 0
        and proof["receipt_checked"] is True
        and all(
            isinstance(x, str) and x.strip() and x != report.UNKNOWN
            for x in (run, runtime)
        )
        and isinstance(sha, str)
        and bool(re.fullmatch("[0-9a-f]{64}", sha))
        and (
            proof["subject"],
            proof["delivery_run"],
            proof["runtime_id"],
            proof["plan_sha256"],
        )
        == (subject, run, runtime, sha)
        and proof["observed_at"] < 253402300800
    )


def assertions(receipt, subject, run):
    plan = (
        receipt.get("zero_change_plan")
        if subject == "S01"
        else (receipt.get("assertions", {}).get("terraform.reapply-no-change"))
    )
    proof = receipt.get("credential_scan")
    ok = (
        isinstance(plan, dict)
        and run == receipt.get("delivery_run")
        and (subject != "S01" or receipt.get("status") == "passed")
        and valid(
            proof, subject, run, receipt.get("runtime_id"), plan.get("plan_sha256")
        )
    )
    return [
        report.make_assertion(
            LOCAL,
            "passed" if ok else "blocked",
            evidence_id="E10",
            origin="scenario",
            verifier=LOCAL_VERIFIER,
            required_evidence=("observed_at",),
            evidence={"observed_at": proof["observed_at"]} if ok else {},
            observations=proof if ok else {},
            code=None if ok else "E10_LOCAL_SCAN_INCOMPLETE",
            blocked_by=None
            if ok
            else "缺少与本轮 Runtime 和完整计划匹配的本地凭据检查",
        ),
        report.make_assertion(
            PLATFORM,
            "blocked",
            evidence_id="E10",
            origin="scenario",
            verifier=PLATFORM_VERIFIER,
            code=GAP,
            blocked_by="平台日志与 Trace 的完整查询和脱敏验证尚未核实",
        ),
    ]
