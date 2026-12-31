"""Offline checks for stage-specific customer handoff, separate from deployment flags."""

import argparse
import json
from pathlib import Path
import sys

from engine.verify import fundamentals as f, report
from engine.errors import Blocked, require

INVALID = "PREFLIGHT_CUSTOMER_INPUTS_INVALID"
STAGES = ("prototype", "integration", "delivery", "acceptance", "validation")
KINDS = (
    "config",
    "test-data",
    "resource-reference",
    "credential-reference",
    "evidence-reference",
)
VERSION = "agentinfra.example/v1alpha1"


def _text(value):
    return isinstance(value, str) and bool(value.strip()) and value.strip() != "UNKNOWN"


def merge(case, case_path, root):
    """Resolve the reviewed base in this checkout or frozen package only."""
    from engine.verify.acceptance import load_yaml

    require(
        isinstance(case, dict)
        and case.get("apiVersion") == VERSION
        and case.get("kind") == "SampleCase"
        and isinstance(case.get("spec"), dict),
        INVALID,
    )
    spec = case["spec"]
    common = []
    if "customerInputsBase" in spec:
        ref = spec["customerInputsBase"]
        require(_text(ref) and not Path(ref).is_absolute(), INVALID)
        path = case_path.parent / ref
        require(
            not path.is_symlink()
            and path.resolve().is_relative_to(root.resolve())
            and path.is_file(),
            INVALID,
        )
        document = load_yaml(path.read_text(encoding="utf-8"))
        require(
            isinstance(document, dict)
            and document.get("kind") == "CustomerInputs"
            and document.get("apiVersion") == VERSION
            and isinstance(document.get("spec"), dict),
            INVALID,
        )
        common = document["spec"].get("inputs")
        require(isinstance(common, list) and common, INVALID)
    local = spec.get("customerInputs", [])
    require(isinstance(local, list), INVALID)
    rows = common + local
    ids = set()
    for row in rows:
        require(
            isinstance(row, dict)
            and set(row)
            <= {"id", "kind", "requiredFor", "when", "description", "consumer"}
            and f.valid_id(row.get("id"), r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
            and row["id"] not in ids
            and row.get("kind") in KINDS
            and _text(row.get("description"))
            and ("when" not in row or _text(row["when"]))
            and (row["kind"] != "credential-reference" or _text(row.get("consumer"))),
            INVALID,
        )
        stages = row.get("requiredFor")
        require(
            isinstance(stages, list)
            and stages
            and all(s in STAGES for s in stages)
            and len(stages) == len(set(stages)),
            INVALID,
        )
        ids.add(row["id"])
    return rows


def staged(path, stage):
    from engine.verify.acceptance import load_yaml

    require(
        path.is_file()
        and not path.is_symlink()
        and path.resolve().is_relative_to(f.ROOT),
        INVALID,
    )
    rows = merge(load_yaml(path.read_text(encoding="utf-8")), path, f.ROOT)
    selected = [row for row in rows if stage in row["requiredFor"]]
    require(selected, "PREFLIGHT_CUSTOMER_STAGE_UNAVAILABLE")
    return selected


def check(rows, submission, scenario, stage):
    require(
        set(submission)
        == {"schema_version", "scenario", "stage", "inputs", "not_applicable"}
        and type(submission["schema_version"]) is int
        and submission["schema_version"] == 1
        and submission["scenario"] == scenario
        and submission["stage"] == stage,
        INVALID,
    )
    values, skipped = submission["inputs"], submission["not_applicable"]
    require(
        isinstance(values, dict)
        and isinstance(skipped, dict)
        and not set(values).intersection(skipped)
        and set(values) <= {row["id"] for row in rows}
        and set(skipped) <= {row["id"] for row in rows if "when" in row}
        and all(_text(reason) for reason in skipped.values()),
        INVALID,
    )
    report.assert_no_secrets(submission)
    missing, invalid = [], []
    for row in rows:
        key = row["id"]
        if key in skipped:
            continue
        if key not in values:
            missing.append(key)
            continue
        value = values[key]
        if row["kind"] == "credential-reference":
            # Never fetch credentials or dereference arbitrary user-supplied locations.
            valid = (
                isinstance(value, dict)
                and set(value) == {"store", "reference", "consumer"}
                and value["consumer"] == row["consumer"]
                and all(
                    f.valid_id(value[k], r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,255}")
                    and _text(value[k])
                    for k in ("store", "reference")
                )
            )
        else:
            valid = _text(value) or (isinstance(value, (dict, list)) and bool(value))
        if not valid:
            invalid.append(key)
    return missing, invalid


def main(scenario, folder, options):
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--input-stage", choices=STAGES, required=True)
    parser.add_argument("--customer-inputs", type=Path)
    parser.add_argument("--mode", choices=("preflight",))
    parser.add_argument("--dependencies", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(options)
    result = dict(schema_version=1, scenario=scenario, stage=args.input_stage)
    try:
        require(
            (args.dependencies and args.mode is None and not args.customer_inputs)
            or (not args.dependencies and args.mode == "preflight"),
            "PREFLIGHT_CUSTOMER_MODE_INVALID",
        )
        rows = staged(f.ROOT / "samples" / folder / "case.yaml", args.input_stage)
        if args.dependencies and args.json:
            print(
                json.dumps(
                    dict(result, kind="customer-inputs", inputs=rows),
                    ensure_ascii=False,
                )
            )
            return 0
        stream = sys.stdout if args.dependencies else sys.stderr
        for row in rows:
            print(
                row["id"],
                row["kind"],
                row.get("when", "必填"),
                row["description"],
                row.get("consumer", ""),
                file=stream,
            )
        if args.dependencies:
            return 0
        submission = (
            f.private_json(args.customer_inputs)
            if args.customer_inputs
            else dict(result, inputs={}, not_applicable={})
        )
        missing, invalid = check(rows, submission, scenario, args.input_stage)
        if missing or invalid:
            return f.finish(
                result,
                "blocked",
                "PREFLIGHT_CUSTOMER_INPUTS_INCOMPLETE",
                missing=missing,
                invalid=invalid,
            )
        return f.finish(
            result, "ready-offline", checked=len(rows), cloud_verified=False
        )
    except Blocked as exc:
        return f.finish(result, "blocked", str(exc))
    except (ValueError, OSError, TypeError, ImportError, RecursionError):
        return f.finish(result, "blocked", INVALID)
