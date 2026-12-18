#!/usr/bin/env python3
"""Offline DAG scheduler for independent, provider-specific agent branches."""

import json
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path

from validators import apply_validator


@dataclass
class TaskNode:
    id: str
    goal: str
    depends_on: list[str]
    route_requirements: dict
    checkpoints: list[str]
    status: str = "pending"
    attempts: int = 0
    assigned_channels: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    cost_incurred: float = 0.0
    result: dict | None = None
    rework_context: dict = field(default_factory=dict)
    consecutive_no_improvement: int = 0
    last_passed_checkpoints: list[str] = field(default_factory=list)
    attempt_history: list[dict] = field(default_factory=list)
    replan_required: bool = False


@dataclass
class ChannelProfile:
    id: str
    capabilities: set[str]
    quality_score: float
    input_price: float
    output_price: float
    tokens_per_second: float
    base_latency_seconds: float = 0.0
    max_concurrency: int = 1
    failure_sequence: list[str | None] = field(default_factory=list)
    active: int = 0
    max_observed_active: int = 0
    calls: int = 0

    def __post_init__(self):
        self._lock = threading.Lock()
        self._semaphore = threading.BoundedSemaphore(self.max_concurrency)

    def generate(self, node):
        with self._semaphore:
            with self._lock:
                self.active += 1
                self.max_observed_active = max(self.max_observed_active, self.active)
                self.calls += 1
                call_index = self.calls - 1
            time.sleep(self.base_latency_seconds)
            failure = self.failure_sequence[call_index] if call_index < len(self.failure_sequence) else None
            time.sleep(node.route_requirements["estimated_output_tokens"] / self.tokens_per_second)
            with self._lock:
                self.active -= 1
        requirements = node.route_requirements
        usage = {
            "input_tokens": requirements["estimated_input_tokens"],
            "cached_input_tokens": 0,
            "uncached_input_tokens": requirements["estimated_input_tokens"],
            "output_tokens": requirements["estimated_output_tokens"],
        }
        cost = (
            usage["uncached_input_tokens"] / 1_000_000 * self.input_price
            + usage["output_tokens"] / 1_000_000 * self.output_price
        )
        if failure == "transport":
            return {"status": "transport_failure", "channel": self.id, "usage": usage, "actual_cost": cost}
        failed_checkpoint = node.checkpoints[0] if failure == "content" else None
        return {
            "status": "content_failure" if failed_checkpoint else "passed",
            "channel": self.id,
            "content": "Mock result for " + node.id,
            "usage": usage,
            "actual_cost": cost,
            "checkpoints": {cp: "failed" if cp == failed_checkpoint else "passed" for cp in node.checkpoints},
        }


class DAGScheduler:
    def __init__(self, nodes, channels, max_workers=2, max_attempts=3, latency_weight=0.0, artifact_store=None, validators=None, state_store=None):
        nodes = list(nodes)
        channels = list(channels)
        missing_acceptance = [node.id for node in nodes if not node.checkpoints]
        if missing_acceptance:
            raise ValueError(
                "Every task node must declare at least one required checkpoint: "
                + ", ".join(missing_acceptance)
            )
        self.nodes = {node.id: node for node in nodes}
        if len(self.nodes) != len(nodes):
            raise ValueError("Task node identifiers must be unique")
        self.channels = {channel.id: channel for channel in channels}
        if len(self.channels) != len(channels):
            raise ValueError("Channel identifiers must be unique")
        unknown_dependencies = sorted({dependency for task_node in nodes for dependency in task_node.depends_on if dependency not in self.nodes})
        if unknown_dependencies:
            raise ValueError("Unknown task dependencies: " + ", ".join(unknown_dependencies))
        self._validate_dependency_graph()
        self.max_workers = max_workers
        self.max_attempts = max_attempts
        self.latency_weight = latency_weight
        self.artifact_store = artifact_store
        self.validators = validators or {}
        self.state_store = state_store
        self.started_at = datetime.now(timezone.utc)
        self.completed_at = None
        self._active_lock = threading.Lock()
        self.active_nodes = 0
        self.max_observed_parallel = 0

    def _validate_dependency_graph(self):
        remaining = {node_id: set(task_node.depends_on) for node_id, task_node in self.nodes.items()}
        ready = [node_id for node_id, dependencies in remaining.items() if not dependencies]
        visited = set()
        while ready:
            node_id = ready.pop()
            if node_id in visited:
                continue
            visited.add(node_id)
            for dependent_id, dependencies in remaining.items():
                if node_id in dependencies:
                    dependencies.remove(node_id)
                    if not dependencies:
                        ready.append(dependent_id)
        if len(visited) != len(remaining):
            raise ValueError("Task dependencies contain a cycle")

    def restore(self, snapshot):
        from persistence import recover_node_status
        state = snapshot.get("state", snapshot)
        for record in state.get("nodes", []):
            if record["id"] not in self.nodes:
                continue
            node = self.nodes[record["id"]]
            node.status = "blocked" if record.get("replan_required") else recover_node_status(record["status"])
            node.attempts = record.get("attempts", 0)
            node.assigned_channels = record.get("assigned_channels", [])
            node.errors = record.get("errors", [])
            node.cost_incurred = record.get("cost_incurred", 0)
            node.rework_context = record.get("rework_context", {})
            node.consecutive_no_improvement = record.get("consecutive_no_improvement", 0)
            node.last_passed_checkpoints = record.get("last_passed_checkpoints", [])
            node.attempt_history = record.get("attempt_history", [])
            node.replan_required = record.get("replan_required", False)
            if record.get("checkpoints"):
                node.result = {
                    "checkpoints": record["checkpoints"],
                    "artifact": record.get("artifact"),
                    "actual_cost": record.get("cost_incurred", 0),
                }
        self.max_observed_parallel = state.get("max_observed_parallel", 0)
        return self

    def route_candidates(self, node):
        requirements = node.route_requirements
        needed = set(requirements.get("capabilities", []))
        preferred = requirements.get("preferred_channels", [])
        candidates = []
        for channel in self.channels.values():
            if not needed.issubset(channel.capabilities):
                continue
            if channel.quality_score < requirements.get("min_quality", 0):
                continue
            estimated_seconds = channel.base_latency_seconds + requirements["estimated_output_tokens"] / channel.tokens_per_second
            estimated_cost = (
                requirements["estimated_input_tokens"] / 1_000_000 * channel.input_price
                + requirements["estimated_output_tokens"] / 1_000_000 * channel.output_price
                + self.latency_weight * estimated_seconds
            )
            candidates.append((channel, estimated_cost, estimated_seconds))
        candidates.sort(key=lambda item: (preferred.index(item[0].id) if item[0].id in preferred else len(preferred), item[1], item[2]))
        return [item[0] for item in candidates]

    def execute(self, node):
        with self._active_lock:
            self.active_nodes += 1
            self.max_observed_parallel = max(self.max_observed_parallel, self.active_nodes)
        try:
            node.attempts += 1
            candidates = self.route_candidates(node)
            if not candidates:
                return {"status": "no_eligible_channel"}
            for channel in candidates:
                if channel.id not in node.assigned_channels:
                    node.assigned_channels.append(channel.id)
                channel_node = node
                if node.rework_context:
                    requirements = dict(node.route_requirements)
                    original_prompt = requirements.get("prompt") or node.goal
                    failure_lines = [
                        "Targeted rework after attempt {0}.".format(node.rework_context.get("attempt", 1)),
                        "Failed criteria: {0}.".format(", ".join(node.rework_context.get("failed_checkpoints", [])) or "task acceptance"),
                        "Failure details: {0}.".format(node.rework_context.get("failure_reason", "Acceptance was not met.")),
                        "Validation evidence: {0}.".format(node.rework_context.get("validation_evidence", "No additional validation evidence.")),
                        "Repair targets: {0}.".format(", ".join(node.rework_context.get("rework_targets", [])) or node.id),
                        "Previous output excerpt:\n{0}".format(node.rework_context.get("previous_output_excerpt", "[no prior output]")),
                        "Revise the smallest affected part. Do not repeat the same result without addressing the failure. Preserve valid findings and satisfy the listed criteria.",
                    ]
                    requirements["prompt"] = original_prompt + "\n\n" + "\n".join(failure_lines)
                    channel_node = replace(node, route_requirements=requirements)
                try:
                    result = channel.generate(channel_node)
                except Exception as exc:
                    normalize_error = getattr(channel, "normalize_error", None)
                    if callable(normalize_error):
                        error = normalize_error(exc)
                    else:
                        error = {
                            "status": "channel_exception",
                            "error_type": type(exc).__name__,
                            "message": str(exc),
                        }
                    result = {
                        "status": "transport_failure",
                        "channel": channel.id,
                        "error": error,
                    }
                if not isinstance(result, dict):
                    result = {
                        "status": "transport_failure",
                        "channel": channel.id,
                        "error": {
                            "status": "invalid_channel_response",
                            "error_type": type(result).__name__,
                            "message": "Channel generate() must return a dictionary",
                        },
                    }
                node.cost_incurred += result.get("actual_cost") or 0
                if result.get("status") == "unconfigured":
                    node.attempt_history.append({
                        "attempt": node.attempts,
                        "channel": channel.id,
                        "status": "unconfigured",
                        "checkpoints": {},
                        "error": result.get("error"),
                    })
                    return result
                if result.get("status") == "transport_failure":
                    error_status = (result.get("error") or {}).get("status")
                    node.attempt_history.append({
                        "attempt": node.attempts,
                        "channel": channel.id,
                        "status": "transport_failure",
                        "checkpoints": dict(result.get("checkpoints") or {}),
                        "error": result.get("error"),
                        "usage": result.get("usage"),
                        "actual_cost": result.get("actual_cost"),
                    })
                    if error_status in ("auth_failure", "invalid_request"):
                        node.errors.append(error_status)
                        return {
                            "status": error_status,
                            "channel": channel.id,
                            "error": result.get("error"),
                            "attempt_history": list(node.attempt_history),
                        }
                    node.errors.append(error_status or "transport_failure")
                else:
                    return result
            return {"status": "transport_failure"}
        finally:
            with self._active_lock:
                self.active_nodes -= 1

    def run(self):
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            futures = {}
            while True:
                if all(node.status == "passed" for node in self.nodes.values()):
                    break
                if any(node.status == "blocked" for node in self.nodes.values()) and not futures:
                    break
                ready = [
                    node for node in self.nodes.values()
                    if node.status in ("pending", "reworking")
                    and all(self.nodes[dep].status == "passed" for dep in node.depends_on)
                ]
                for node in ready:
                    if node.attempts >= self.max_attempts:
                        node.status = "blocked"
                        continue
                    node.status = "running"
                    futures[executor.submit(self.execute, node)] = node
                if not futures:
                    if not ready:
                        break
                    continue
                done, _ = wait(set(futures), return_when=FIRST_COMPLETED)
                for future in done:
                    node = futures.pop(future)
                    try:
                        result = future.result()
                    except Exception as exc:
                        result = {
                            "status": "transport_failure",
                            "error": {
                                "status": "channel_exception",
                                "error_type": type(exc).__name__,
                                "message": str(exc),
                            },
                        }
                    if not isinstance(result, dict):
                        result = {
                            "status": "transport_failure",
                            "error": {
                                "status": "invalid_channel_response",
                                "error_type": type(result).__name__,
                                "message": "Channel generate() must return a dictionary",
                            },
                        }
                    reported_checkpoints = result.get("checkpoints")
                    if not isinstance(reported_checkpoints, dict):
                        reported_checkpoints = {}
                    result["checkpoints"] = reported_checkpoints
                    validation_records = result.setdefault("validation_records", [])
                    for checkpoint in node.checkpoints:
                        validator = self.validators.get(checkpoint)
                        if validator is not None:
                            validation = apply_validator(validator, result, node)
                            reported_checkpoints[checkpoint] = validation["status"]
                            validation_records.append({
                                "checkpoint": checkpoint,
                                "status": validation["status"],
                                "evidence": validation.get("evidence", ""),
                                "rework_target": validation.get("rework_target"),
                            })
                        elif checkpoint not in reported_checkpoints and result.get("status") in ("no_eligible_channel", "unconfigured", "auth_failure", "invalid_request"):
                            continue
                        elif checkpoint not in reported_checkpoints:
                            reported_checkpoints[checkpoint] = "failed"
                            validation_records.append({
                                "checkpoint": checkpoint,
                                "status": "failed",
                                "evidence": "Required checkpoint was not reported by the channel.",
                                "rework_target": node.id,
                            })
                        elif reported_checkpoints[checkpoint] not in ("passed", "failed", "pending"):
                            reported_checkpoints[checkpoint] = "failed"
                            validation_records.append({
                                "checkpoint": checkpoint,
                                "status": "failed",
                                "evidence": "Checkpoint returned an unsupported status.",
                                "rework_target": node.id,
                            })
                    validators_passed = all(self.validators.get(checkpoint) is not None for checkpoint in node.checkpoints)
                    required_statuses = [reported_checkpoints.get(checkpoint) for checkpoint in node.checkpoints]
                    if (
                        result.get("status") == "pending_review"
                        and validators_passed
                        and required_statuses
                        and all(status == "passed" for status in required_statuses)
                    ):
                        result["status"] = "passed"
                    node.attempt_history.append({
                        "attempt": node.attempts,
                        "channel": result.get("channel"),
                        "status": result.get("status"),
                        "content_excerpt": str(result.get("content") or "")[:12000],
                        "error": result.get("error"),
                        "usage": result.get("usage"),
                        "actual_cost": result.get("actual_cost"),
                        "checkpoints": dict(reported_checkpoints),
                        "validation_records": list(validation_records),
                        "rework_context": dict(node.rework_context),
                    })
                    reported_status = result.get("status")
                    reported_checkpoints = result["checkpoints"]
                    node.errors.extend("checkpoint_failed:" + checkpoint for checkpoint, value in reported_checkpoints.items() if value == "failed")
                    if result.get("content") and reported_status in ("passed", "pending_review") and self.artifact_store:
                        result["artifact"] = self.artifact_store.write(node.id, result)
                    required_checkpoints = {checkpoint: reported_checkpoints.get(checkpoint) for checkpoint in node.checkpoints}
                    passed_checkpoints = sorted(checkpoint for checkpoint, status in required_checkpoints.items() if status == "passed")
                    failed_checkpoints = sorted(checkpoint for checkpoint, status in required_checkpoints.items() if status == "failed")
                    all_required_passed = bool(required_checkpoints) and len(passed_checkpoints) == len(required_checkpoints)
                    if reported_status == "passed" and all_required_passed:
                        node.status = "passed"
                        node.result = result
                    elif reported_status in ("no_eligible_channel", "unconfigured", "auth_failure", "invalid_request"):
                        node.attempt_history = result.get("attempt_history", node.attempt_history)
                        node.replan_required = True
                        node.status = "blocked"
                        if not node.errors or node.errors[-1] != reported_status:
                            node.errors.append(reported_status)
                    elif failed_checkpoints or reported_status in ("content_failure", "transport_failure"):
                        failure_status = reported_status
                        if failure_status not in ("content_failure", "transport_failure"):
                            failure_status = "checkpoint_failure"
                        node.errors.append(failure_status)
                        node.result = result
                        no_improvement_limit = max(1, int(node.route_requirements.get("max_consecutive_no_improvement", 2)))
                        made_progress = set(passed_checkpoints) > set(node.last_passed_checkpoints)
                        if node.attempts > 1 and not made_progress:
                            node.consecutive_no_improvement += 1
                        else:
                            node.consecutive_no_improvement = 0
                        node.last_passed_checkpoints = passed_checkpoints
                        validation_evidence = [
                            record["checkpoint"] + ": " + record.get("evidence", "")
                            for record in result.get("validation_records", [])
                            if record.get("checkpoint") in failed_checkpoints
                        ]
                        content = result.get("content", "")
                        if not isinstance(content, str):
                            content = json.dumps(content, ensure_ascii=False)
                        node.rework_context = {
                            "attempt": node.attempts,
                            "failed_checkpoints": failed_checkpoints,
                            "failure_reason": (result.get("error") or {}).get("message") or failure_status,
                            "validation_evidence": " | ".join(validation_evidence),
                            "rework_targets": sorted({
                                record.get("rework_target") or node.id
                                for record in validation_records
                                if record.get("checkpoint") in failed_checkpoints
                            }),
                            "previous_output_excerpt": content[:12000] or "[no prior output]",
                        }
                        if node.consecutive_no_improvement >= no_improvement_limit:
                            node.errors.append("no_improvement_threshold_reached")
                            node.replan_required = True
                            node.status = "blocked"
                        else:
                            node.status = "reworking" if node.attempts < self.max_attempts else "blocked"
                    elif reported_status == "pending_review" or any(value == "pending" for value in reported_checkpoints.values()):
                        node.status = "waiting_review"
                        node.result = result
                    elif reported_status == "passed" and not all_required_passed:
                        node.result = result
                        node.errors.append("required_checkpoints_incomplete")
                        incomplete_checkpoints = [checkpoint for checkpoint, status in required_checkpoints.items() if status != "passed"]
                        node.rework_context = {
                            "attempt": node.attempts,
                            "failed_checkpoints": incomplete_checkpoints,
                            "failure_reason": "The channel claimed completion without passing every required checkpoint.",
                            "validation_evidence": "All declared required checkpoints must be present and passed.",
                            "previous_output_excerpt": str(result.get("content") or "[no prior output]")[:12000],
                        }
                        if node.attempts > 1 and not (set(passed_checkpoints) > set(node.last_passed_checkpoints)):
                            node.consecutive_no_improvement += 1
                        else:
                            node.consecutive_no_improvement = 0
                        node.last_passed_checkpoints = passed_checkpoints
                        no_improvement_limit = max(1, int(node.route_requirements.get("max_consecutive_no_improvement", 2)))
                        if node.consecutive_no_improvement >= no_improvement_limit:
                            node.errors.append("no_improvement_threshold_reached")
                            node.replan_required = True
                            node.status = "blocked"
                        else:
                            node.status = "reworking" if node.attempts < self.max_attempts else "blocked"
                    else:
                        node.errors.append(reported_status or "invalid_channel_response")
                        node.status = "reworking" if node.attempts < self.max_attempts else "blocked"
                    if self.state_store:
                        self.state_store.save(self.snapshot())
        self.completed_at = datetime.now(timezone.utc)
        final_snapshot = self.snapshot()
        if self.state_store:
            self.state_store.save(final_snapshot)
        return final_snapshot

    def snapshot(self):
        statuses = {node.status for node in self.nodes.values()}
        final_status = "completed" if statuses == {"passed"} else "blocked"
        total_cost = sum(node.cost_incurred for node in self.nodes.values())
        return {
            "version": "1.0",
            "status": final_status,
            "max_observed_parallel": self.max_observed_parallel,
            "started_at": self.started_at.isoformat(),
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
            "total_cost": round(total_cost, 6),
            "nodes": [
                {
                    "id": node.id,
                    "goal": node.goal,
                    "depends_on": node.depends_on,
                    "status": node.status,
                    "attempts": node.attempts,
                    "assigned_channels": node.assigned_channels,
                    "errors": node.errors,
                    "cost_incurred": round(node.cost_incurred, 6),
                    "artifact": node.result.get("artifact") if node.result else None,
                    "checkpoints": node.result.get("checkpoints") if node.result else {},
                    "validation_records": node.result.get("validation_records", []) if node.result else [],
                    "attempt_history": node.attempt_history,
                    "replan_required": node.replan_required,
                    "rework_context": node.rework_context,
                    "consecutive_no_improvement": node.consecutive_no_improvement,
                    "last_passed_checkpoints": node.last_passed_checkpoints,
                }
                for node in self.nodes.values()
            ],
        }


def write_snapshot(snapshot, path):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
