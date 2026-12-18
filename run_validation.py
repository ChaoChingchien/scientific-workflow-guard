#!/usr/bin/env python3
"""Run deterministic local end-to-end validation without network access."""

import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path


PROCESS_ROOT = Path(__file__).resolve().parent
VALIDATION_ROOT = PROCESS_ROOT / "validation"
SCRIPTS = PROCESS_ROOT / "scientific-workflow-guard" / "scripts"
EXAMPLES = {
    "literature-review": VALIDATION_ROOT / "literature-review",
    "data-analysis-audit": VALIDATION_ROOT / "data-analysis-audit",
}
ENV = os.environ.copy()
ENV["PYTHONIOENCODING"] = "utf-8"
ENV["PYTHONDONTWRITEBYTECODE"] = "1"


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def run_command(command, cwd):
    return subprocess.run(
        command,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=ENV,
        timeout=30,
        check=False,
    )


def script_result(example, script_name, input_name, extra=()):
    root = EXAMPLES[example]
    command = [sys.executable, "-B", str(SCRIPTS / script_name), input_name, *extra, "--json"]
    result = run_command(command, root)
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        payload = {"valid": False, "errors": ["Non-JSON script output: " + result.stdout], "warnings": []}
    return {
        "check": script_name,
        "status": "passed" if result.returncode == 0 and payload.get("valid") else "failed",
        "exit_code": result.returncode,
        "errors": payload.get("errors", []),
        "warnings": payload.get("warnings", []),
        "stderr": result.stderr.strip(),
    }


def quote_checks(example):
    root = EXAMPLES[example]
    ledger = load_json(root / "evidence-ledger.json")
    sources = {source["source_id"]: source for source in ledger["sources"]}
    checks = []
    for item in ledger["items"]:
        source = sources.get(item["source_id"], {})
        relative = source.get("uri_or_path", "")
        path = root / relative
        quote = item.get("evidence_quote", "")
        present = path.is_file() and quote in path.read_text(encoding="utf-8")
        checks.append({
            "evidence_id": item["evidence_id"],
            "source_id": item["source_id"],
            "status": "passed" if present else "failed",
        })
    return checks


def semantic_checks(example):
    root = EXAMPLES[example]
    if example == "literature-review":
        report = (root / "final_report.md").read_text(encoding="utf-8")
        queue = load_json(root / "review-queue.json")
        manifest = load_json(root / "run-manifest.json")
        return [
            {"check": "negative_result_preserved", "status": "passed" if "ev-c-results" in report and "阴性结果" in report else "failed"},
            {"check": "synthetic_boundary", "status": "passed" if "不是真实论文" in report and "不能证明" in report else "failed"},
            {"check": "deferred_external_search", "status": "passed" if queue["items"][0]["status"] == "deferred" and queue["items"][0]["blocking_scope"] == "optional-external-search" else "failed"},
            {"check": "omission_disclosed", "status": "passed" if manifest["status"] == "completed_with_omissions" and manifest["omissions"] else "failed"},
        ]
    trace = load_json(root / "execution-trace.json")
    graph = load_json(root / "task-graph.json")
    output = load_json(root / "analysis-output.json")
    report = (root / "final_report.md").read_text(encoding="utf-8")
    return [
        {"check": "first_attempt_failed", "status": "passed" if trace["events"][0]["exit_code"] == 1 and trace["events"][0]["error_type"] == "TypeError" else "failed"},
        {"check": "second_attempt_passed", "status": "passed" if trace["events"][1]["exit_code"] == 0 else "failed"},
        {"check": "rework_limit", "status": "passed" if graph["nodes"][0]["attempts"] == 2 else "failed"},
        {"check": "numeric_mismatch_detected", "status": "passed" if output["mean_rounded"] == 13.6667 and "15.0" in report and "不一致" in report else "failed"},
        {"check": "method_boundary", "status": "passed" if "不等于" in report and "推断统计" in report else "failed"},
    ]


def validate_example(example):
    root = EXAMPLES[example]
    checks = [
        script_result(example, "validate_task_contract.py", "task-contract.json"),
        script_result(example, "validate_evidence_ledger.py", "evidence-ledger.json"),
    ]
    normalized = root / ".review-queue.normalized.json"
    try:
        checks.append(script_result(example, "build_review_queue.py", "review-queue.json", ("--output", normalized.name)))
    finally:
        if normalized.exists():
            normalized.unlink()
    quotes = quote_checks(example)
    semantics = semantic_checks(example)
    checks.extend([
        {"check": "local_quote_checks", "status": "passed" if all(item["status"] == "passed" for item in quotes) else "failed", "items": quotes},
        {"check": "semantic_fixture_checks", "status": "passed" if all(item["status"] == "passed" for item in semantics) else "failed", "items": semantics},
        script_result(example, "validate_checkpoint_chain.py", "checkpoint-chain.json", ("--require-complete",)),
        script_result(example, "check_run_manifest.py", "run-manifest.json"),
    ])
    return {
        "status": "passed" if all(check["status"] == "passed" for check in checks) else "failed",
        "checks": checks,
    }


def update_matrix(results):
    path = VALIDATION_ROOT / "validation-matrix.json"
    matrix = load_json(path)
    literature = results["examples"]["literature-review"]["status"]
    data = results["examples"]["data-analysis-audit"]["status"]
    mapping = {
        "local-literature-end-to-end": literature,
        "local-literature-negative-result": literature,
        "local-deferred-approval": literature,
        "local-data-rework": data,
        "local-data-numeric-audit": data,
        "local-final-status": "passed" if literature == data == "passed" else "failed",
    }
    for case in matrix["cases"]:
        if case["id"] in mapping:
            case["status"] = mapping[case["id"]]
            case["evidence"] = "local-validation-report.json"
    write_json(path, matrix)


def main():
    analysis = run_command(
        [sys.executable, "-B", "materials/analysis.py"],
        EXAMPLES["data-analysis-audit"],
    )
    results = {
        "version": "1.0",
        "generated_at": datetime.now().astimezone().isoformat(),
        "network_access": False,
        "external_platform_executed": False,
        "analysis_replay": {
            "status": "passed" if analysis.returncode == 0 else "failed",
            "exit_code": analysis.returncode,
            "stderr": analysis.stderr.strip(),
        },
        "examples": {},
    }
    for example in EXAMPLES:
        results["examples"][example] = validate_example(example)
    results["status"] = "passed" if results["analysis_replay"]["status"] == "passed" and all(item["status"] == "passed" for item in results["examples"].values()) else "failed"
    write_json(VALIDATION_ROOT / "local-validation-report.json", results)
    update_matrix(results)
    print(json.dumps({
        "status": results["status"],
        "literature_review": results["examples"]["literature-review"]["status"],
        "data_analysis_audit": results["examples"]["data-analysis-audit"]["status"],
        "external_platform_executed": False,
        "report": str(VALIDATION_ROOT / "local-validation-report.json"),
    }, ensure_ascii=False, indent=2))
    return 0 if results["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(main())
