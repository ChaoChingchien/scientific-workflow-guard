#!/usr/bin/env python3
"""Checkpoint validators for programmatic, semantic and human acceptance gates."""

import json


def outcome(status, evidence, rework_target=None):
    result = {"status": status, "evidence": evidence}
    if rework_target:
        result["rework_target"] = rework_target
    return result


class SchemaCheckpointValidator:
    """Validate a JSON response against required top-level fields."""

    def __init__(self, required_fields):
        self.required_fields = tuple(required_fields)

    def __call__(self, result, node):
        try:
            content = result.get("content", "")
            data = content if isinstance(content, dict) else json.loads(content)
            if not isinstance(data, dict):
                return outcome("failed", "JSON root is not an object", node.id)
            missing = [field for field in self.required_fields if field not in data]
            if missing:
                return outcome("failed", "Missing fields: " + ", ".join(missing), node.id)
            return outcome("passed", "Required fields present: " + ", ".join(self.required_fields))
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            return outcome("failed", "Invalid JSON: " + str(exc), node.id)


class CallableCheckpointValidator:
    """Wrap a semantic or programmatic callable without hiding its evidence."""

    def __init__(self, callback, kind="semantic"):
        self.callback = callback
        self.kind = kind

    def __call__(self, result, node):
        value = self.callback(result, node)
        if isinstance(value, dict):
            return value
        if value is True:
            return outcome("passed", self.kind + " callable returned true")
        if value is False:
            return outcome("failed", self.kind + " callable returned false", node.id)
        return outcome("pending", self.kind + " callable returned no decision")


class HumanCheckpointValidator:
    """Explicit human decision gate; pending by default and never auto-approved."""

    def __init__(self, approved=False, evidence=""):
        self.approved = approved
        self.evidence = evidence

    def __call__(self, result, node):
        if self.approved:
            return outcome("passed", self.evidence or "Explicit human approval recorded")
        return outcome("pending", self.evidence or "Human review is still required")


def apply_validator(validator, result, node):
    """Normalize validator output and preserve failures as reviewable evidence."""
    try:
        value = validator(result, node)
        if isinstance(value, str) and value in ("passed", "failed", "pending"):
            value = outcome(value, "Validator returned " + value)
        if not isinstance(value, dict):
            value = outcome("pending", "Validator returned no structured decision")
        if value.get("status") not in ("passed", "failed", "pending"):
            value = outcome("failed", "Invalid validator status", node.id)
    except Exception as exc:
        value = outcome("failed", "Validator exception: " + str(exc), node.id)
    return value
