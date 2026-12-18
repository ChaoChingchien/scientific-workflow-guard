#!/usr/bin/env python3
"""Validate evidence structure, identifiers and source mappings."""

import argparse
import json
import sys
from pathlib import Path


REQUIRED_ITEM_FIELDS = (
    "evidence_id",
    "source_id",
    "claim",
    "evidence_locator",
    "uncertainty",
    "verification_status",
)


def nonempty_string(value):
    return isinstance(value, str) and bool(value.strip())


def validate(data):
    errors = []
    warnings = []
    if not isinstance(data, dict):
        return ["Root must be a JSON object."], warnings
    if data.get("version", "1.0") != "1.0":
        errors.append("version: supported value is '1.0'.")

    sources = data.get("sources")
    source_ids = set()
    if not isinstance(sources, list):
        errors.append("sources: an array is required.")
        sources = []
    elif not sources:
        warnings.append("sources: the source registry is empty.")

    for index, source in enumerate(sources):
        label = "sources[{0}]".format(index)
        if not isinstance(source, dict):
            errors.append(label + ": an object is required.")
            continue
        source_id = source.get("source_id")
        if not nonempty_string(source_id):
            errors.append(label + ".source_id: a non-empty string is required.")
        elif source_id in source_ids:
            errors.append(label + ".source_id: duplicate identifier " + source_id + ".")
        else:
            source_ids.add(source_id)
        if not nonempty_string(source.get("title")):
            errors.append(label + ".title: a non-empty string is required.")
        if "uri_or_path" in source and not nonempty_string(source["uri_or_path"]):
            errors.append(label + ".uri_or_path: must be non-empty when present.")

    items = data.get("items")
    evidence_ids = set()
    used_sources = set()
    if not isinstance(items, list):
        errors.append("items: an array is required.")
        items = []
    elif not items:
        warnings.append("items: the evidence ledger is empty.")

    for index, item in enumerate(items):
        label = "items[{0}]".format(index)
        if not isinstance(item, dict):
            errors.append(label + ": an object is required.")
            continue
        for field in REQUIRED_ITEM_FIELDS:
            if not nonempty_string(item.get(field)):
                errors.append(label + "." + field + ": a non-empty string is required.")
        evidence_id = item.get("evidence_id")
        if nonempty_string(evidence_id):
            if evidence_id in evidence_ids:
                errors.append(label + ".evidence_id: duplicate identifier " + evidence_id + ".")
            evidence_ids.add(evidence_id)
        source_id = item.get("source_id")
        if nonempty_string(source_id):
            used_sources.add(source_id)
            if source_id not in source_ids:
                errors.append(label + ".source_id: no matching source " + source_id + ".")
        if item.get("verification_status") not in ("verified", "unverified", "conflicted"):
            errors.append(label + ".verification_status: must be verified, unverified or conflicted.")
        if "evidence_quote" in item and not isinstance(item["evidence_quote"], str):
            errors.append(label + ".evidence_quote: must be a string when present.")
        if item.get("verification_status") == "verified" and not nonempty_string(item.get("evidence_quote")):
            warnings.append(label + ": verified evidence has no evidence_quote; confirm the locator independently.")

    for source_id in sorted(source_ids - used_sources):
        warnings.append("sources: unreferenced source_id " + source_id + ".")
    return errors, warnings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger", type=Path, help="Path to evidence-ledger JSON")
    parser.add_argument("--json", action="store_true", help="Emit a JSON report")
    args = parser.parse_args()
    try:
        with args.ledger.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
        errors, warnings = validate(data)
        failure = None
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        errors, warnings = [], []
        failure = "Unable to read evidence ledger: {0}".format(exc)

    report = {
        "file": str(args.ledger),
        "valid": failure is None and not errors,
        "errors": errors,
        "warnings": warnings,
    }
    if failure:
        report["errors"] = [failure]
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
