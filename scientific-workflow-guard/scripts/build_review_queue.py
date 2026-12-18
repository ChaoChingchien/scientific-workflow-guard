#!/usr/bin/env python3
"""Validate and deterministically merge clarification and approval queues."""

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path


KINDS = ("approval", "clarification", "exception")
RISKS = ("low", "medium", "high")
STATUSES = ("pending", "deferred", "approved", "rejected", "resolved", "cancelled")
REQUIRED_STRINGS = (
    "id",
    "kind",
    "action",
    "reason",
    "risk_level",
    "blocking_scope",
    "status",
    "consequence_if_rejected",
)


def nonempty_string(value):
    return isinstance(value, str) and bool(value.strip())


def validate_item(item, label, errors, warnings):
    if not isinstance(item, dict):
        errors.append(label + ": an object is required.")
        return
    for field in REQUIRED_STRINGS:
        if not nonempty_string(item.get(field)):
            errors.append(label + "." + field + ": a non-empty string is required.")
    if item.get("kind") not in KINDS:
        errors.append(label + ".kind: must be approval, clarification or exception.")
    if item.get("risk_level") not in RISKS:
        errors.append(label + ".risk_level: must be low, medium or high.")
    if item.get("status") not in STATUSES:
        errors.append(label + ".status: unsupported status.")
    outputs = item.get("affected_outputs")
    if not isinstance(outputs, list) or not all(nonempty_string(value) for value in outputs):
        errors.append(label + ".affected_outputs: an array of non-empty strings is required.")
    if "requested_payload" in item and not isinstance(item["requested_payload"], dict):
        errors.append(label + ".requested_payload: must be an object when present.")
    if "payload_hash" in item and not nonempty_string(item["payload_hash"]):
        errors.append(label + ".payload_hash: must be non-empty when present.")
    if item.get("kind") == "approval" and not nonempty_string(item.get("payload_hash")):
        message = label + ": approval has no payload_hash."
        if item.get("status") == "approved":
            errors.append(message + " An approved action must be bound to its payload.")
        else:
            warnings.append(message + " Add it before requesting approval.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inputs", type=Path, nargs="+", help="Queue JSON files to merge")
    parser.add_argument("--output", type=Path, required=True, help="Normalized queue to write")
    parser.add_argument("--json", action="store_true", help="Emit a JSON report")
    args = parser.parse_args()
    errors = []
    warnings = []
    items = []
    seen_ids = {}
    failure = None

    try:
        roots = [str(path.resolve().parent) for path in args.inputs]
        task_root = Path(os.path.commonpath(roots))
        output = args.output.resolve()
        try:
            output.relative_to(task_root)
        except ValueError:
            raise ValueError("Output must stay inside the task directory: " + str(task_root))
        if any(output == path.resolve() for path in args.inputs):
            raise ValueError("Output must not overwrite an input queue.")

        for path in args.inputs:
            with path.open("r", encoding="utf-8") as handle:
                data = json.load(handle)
            if not isinstance(data, dict):
                errors.append(str(path) + ": root must be a JSON object.")
                continue
            if data.get("version", "1.0") != "1.0":
                errors.append(str(path) + ": supported version is '1.0'.")
            branch_items = data.get("items")
            if not isinstance(branch_items, list):
                errors.append(str(path) + ": items must be an array.")
                continue
            for index, item in enumerate(branch_items):
                label = "{0}:items[{1}]".format(path, index)
                validate_item(item, label, errors, warnings)
                if isinstance(item, dict) and nonempty_string(item.get("id")):
                    item_id = item["id"]
                    if item_id in seen_ids:
                        errors.append(label + ".id: duplicate identifier also used at " + seen_ids[item_id] + ".")
                    else:
                        seen_ids[item_id] = label
                items.append(item)
    except (OSError, UnicodeError, ValueError, json.JSONDecodeError) as exc:
        failure = "Unable to build review queue: {0}".format(exc)

    if failure:
        errors = [failure]
    result = None
    if not errors:
        items.sort(key=lambda item: (str(item.get("created_at", "")), str(item.get("id", ""))))
        counts = Counter(item["status"] for item in items)
        summary = {"total": len(items)}
        summary.update({status: counts.get(status, 0) for status in STATUSES})
        result = {"version": "1.0", "items": items, "summary": summary}
        try:
            output.parent.mkdir(parents=True, exist_ok=True)
            with output.open("w", encoding="utf-8", newline="\n") as handle:
                json.dump(result, handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.write("\n")
        except OSError as exc:
            failure = "Unable to write review queue: {0}".format(exc)
            errors = [failure]

    report = {
        "valid": not errors,
        "output": str(args.output),
        "item_count": len(items),
        "errors": errors,
        "warnings": warnings,
    }
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print("valid: " + str(report["valid"]).lower())
        for item in errors:
            print("ERROR: " + item)
        for item in warnings:
            print("WARNING: " + item)
    return 2 if failure else (1 if errors else 0)


if __name__ == "__main__":
    sys.exit(main())
