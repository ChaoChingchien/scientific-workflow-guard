#!/usr/bin/env python3
"""Check final status, declared artifacts and local run-manifest consistency."""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path, PureWindowsPath

from validate_checkpoint_chain import validate as validate_checkpoint_chain


STATUSES = ("completed", "completed_with_omissions", "partial", "blocked", "failed")
CORE_ARTIFACTS = (
    "final_report.md",
    "evidence-ledger.json",
    "verification-report.json",
    "task-graph.json",
    "checkpoint-chain.json",
    "review-queue.json",
    "run-manifest.json",
)


def nonempty_string(value):
    return isinstance(value, str) and bool(value.strip())


def valid_timestamp(value):
    if not nonempty_string(value):
        return False
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
        return True
    except ValueError:
        return False


def safe_relative_path(value):
    if not nonempty_string(value):
        return False
    if Path(value).is_absolute() or PureWindowsPath(value).is_absolute():
        return False
    normalized = value.replace("\\", "/")
    return ".." not in normalized.split("/") and not normalized.endswith("/")


def validate_reason_list(value, field, require_artifact, errors):
    if not isinstance(value, list):
        errors.append(field + ": an array is required.")
        return
    for index, item in enumerate(value):
        label = "{0}[{1}]".format(field, index)
        if not isinstance(item, dict):
            errors.append(label + ": an object is required.")
            continue
        if require_artifact and not nonempty_string(item.get("artifact")):
            errors.append(label + ".artifact: a non-empty string is required.")
        if not nonempty_string(item.get("reason")):
            errors.append(label + ".reason: a non-empty string is required.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path, help="Path to run-manifest JSON")
    parser.add_argument("--json", action="store_true", help="Emit a JSON report")
    args = parser.parse_args()
    errors = []
    warnings = []
    failure = None
    data = {}

    try:
        with args.manifest.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            raise ValueError("Root must be a JSON object.")
        if data.get("version", "1.0") != "1.0":
            errors.append("version: supported value is '1.0'.")
        if not nonempty_string(data.get("task_id")):
            errors.append("task_id: a non-empty string is required.")
        status = data.get("status")
        if status not in STATUSES:
            errors.append("status: unsupported final status.")
        for field in ("started_at", "completed_at"):
            if not valid_timestamp(data.get(field)):
                errors.append(field + ": an ISO 8601 timestamp is required.")
        if valid_timestamp(data.get("started_at")) and valid_timestamp(data.get("completed_at")):
            start = datetime.fromisoformat(data["started_at"].replace("Z", "+00:00"))
            end = datetime.fromisoformat(data["completed_at"].replace("Z", "+00:00"))
            if end < start:
                errors.append("completed_at: must not precede started_at.")

        root = args.manifest.resolve().parent
        artifacts = data.get("artifacts")
        declared = {}
        if not isinstance(artifacts, list) or not artifacts:
            errors.append("artifacts: a non-empty array is required.")
            artifacts = []
        for index, artifact in enumerate(artifacts):
            label = "artifacts[{0}]".format(index)
            if not isinstance(artifact, dict):
                errors.append(label + ": an object is required.")
                continue
            relative = artifact.get("path")
            if not safe_relative_path(relative):
                errors.append(label + ".path: a safe relative file path is required.")
                continue
            normalized = relative.replace("\\", "/")
            if normalized in declared:
                errors.append(label + ".path: duplicate artifact " + normalized + ".")
            declared[normalized] = artifact
            required = artifact.get("required")
            if not isinstance(required, bool):
                errors.append(label + ".required: a boolean is required.")
            candidate = (root / Path(normalized)).resolve()
            try:
                candidate.relative_to(root)
            except ValueError:
                errors.append(label + ".path: artifact resolves outside the task directory.")
                continue
            if not candidate.is_file():
                message = label + ".path: file does not exist: " + normalized
                if required is True:
                    errors.append(message)
                else:
                    warnings.append(message)
            elif candidate.stat().st_size == 0:
                message = label + ".path: empty files cannot evidence completion: " + normalized
                if required is True:
                    errors.append(message)
                else:
                    warnings.append(message)

        if status == "completed":
            for relative in CORE_ARTIFACTS:
                artifact = declared.get(relative)
                if artifact is None or artifact.get("required") is not True:
                    errors.append("artifacts: completed runs must declare required artifact " + relative + ".")
            if data.get("omissions"):
                errors.append("status: completed cannot be used when omissions are present.")

        for field in ("tools", "models"):
            if not isinstance(data.get(field), list):
                errors.append(field + ": an array is required.")
        validate_reason_list(data.get("omissions"), "omissions", True, errors)
        validate_reason_list(data.get("failures"), "failures", False, errors)
        if status == "completed_with_omissions" and not data.get("omissions"):
            errors.append("omissions: completed_with_omissions requires at least one explained omission.")
        if status in ("partial", "blocked", "failed") and not data.get("omissions") and not data.get("failures"):
            warnings.append("status: add an omission or failure explaining the incomplete outcome.")

        verification = declared.get("verification-report.json")
        if verification and (root / "verification-report.json").is_file():
            try:
                with (root / "verification-report.json").open("r", encoding="utf-8") as handle:
                    report_data = json.load(handle)
                if status == "completed" and report_data.get("overall_status") != "passed":
                    errors.append("status: completed requires verification-report overall_status 'passed'.")
                if report_data.get("task_id") and report_data.get("task_id") != data.get("task_id"):
                    errors.append("task_id: does not match verification-report task_id.")
            except (OSError, UnicodeError, json.JSONDecodeError, AttributeError) as exc:
                errors.append("verification-report.json: unable to verify JSON content: " + str(exc))

        checkpoint = declared.get("checkpoint-chain.json")
        if checkpoint and (root / "checkpoint-chain.json").is_file():
            try:
                with (root / "checkpoint-chain.json").open("r", encoding="utf-8") as handle:
                    chain_data = json.load(handle)
                chain_errors, chain_warnings, incomplete = validate_checkpoint_chain(chain_data, status == "completed")
                errors.extend("checkpoint-chain.json: " + item for item in chain_errors)
                warnings.extend("checkpoint-chain.json: " + item for item in chain_warnings)
                if chain_data.get("task_id") and chain_data.get("task_id") != data.get("task_id"):
                    errors.append("task_id: does not match checkpoint-chain task_id.")
            except (OSError, UnicodeError, json.JSONDecodeError, AttributeError) as exc:
                errors.append("checkpoint-chain.json: unable to verify JSON content: " + str(exc))
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
        failure = "Unable to read run manifest: {0}".format(exc)
        errors = [failure]

    report = {
        "file": str(args.manifest),
        "valid": failure is None and not errors,
        "status": data.get("status") if isinstance(data, dict) else None,
        "errors": errors,
        "warnings": warnings,
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print("valid: " + str(report["valid"]).lower())
        for item in report["errors"]:
            print("ERROR: " + item)
        for item in warnings:
            print("WARNING: " + item)
    return 2 if failure else (1 if errors else 0)


if __name__ == "__main__":
    sys.exit(main())
