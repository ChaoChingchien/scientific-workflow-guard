#!/usr/bin/env python3
"""Normalize task tables, request essential clarification and emit DAG artifacts."""

import argparse
import copy
import json
import sys
from pathlib import Path

from dag_scheduler import TaskNode


SKILL_SCRIPTS = Path(__file__).resolve().parents[1] / "scientific-workflow-guard" / "scripts"
sys.path.insert(0, str(SKILL_SCRIPTS))
from validate_checkpoint_chain import validate as validate_checkpoint_chain_data


ROUTE_REQUIRED = ("modality", "capability", "estimated_input_tokens", "estimated_output_tokens")
RISK_LEVELS = ("low", "medium", "high")
CHECKPOINT_KINDS = ("programmatic", "semantic", "human")
DEFAULT_REWORK_POLICY = {
    "continue_until_passed": True,
    "max_consecutive_no_improvement": 2,
    "on_no_improvement": "replan_or_escalate",
    "on_missing_input": "pause_affected_branch",
}


def nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def normalize_route(route):
    route = dict(route) if isinstance(route, dict) else {}
    capability = route.get("capability", "")
    capabilities = route.get("capabilities", capability if isinstance(capability, str) else [])
    if isinstance(capabilities, str):
        capabilities = [capabilities]
    return {
        "modality": route.get("modality", "text"),
        "capability": capability,
        "capabilities": capabilities,
        "estimated_input_tokens": route.get("estimated_input_tokens"),
        "estimated_output_tokens": route.get("estimated_output_tokens"),
        "preferred_channels": route.get("preferred_channels", []),
        "min_quality": route.get("min_quality", 0),
        "prompt": route.get("prompt", ""),
    }


def normalize_checkpoints(checkpoints, node_id):
    normalized = []
    if not isinstance(checkpoints, list):
        return normalized
    for index, checkpoint in enumerate(checkpoints):
        if isinstance(checkpoint, str):
            checkpoint = {"acceptance": checkpoint}
        if not isinstance(checkpoint, dict):
            continue
        normalized.append({
            "id": checkpoint.get("id") or checkpoint.get("check_id") or "{0}-cp-{1}".format(node_id, index + 1),
            "kind": checkpoint.get("kind", "semantic"),
            "acceptance": checkpoint.get("acceptance") or checkpoint.get("criterion") or checkpoint.get("check") or "",
            "status": checkpoint.get("status", "pending"),
            "attempts": checkpoint.get("attempts", 0),
            "evidence": checkpoint.get("evidence", ""),
        })
    return normalized


def normalize_task_table(data):
    data = copy.deepcopy(data)
    warnings = []
    if not isinstance(data, dict):
        return data, warnings
    data.setdefault("version", "1.0")
    data.setdefault("materials", [])
    materials = data.get("materials")
    if isinstance(materials, dict):
        for key in ("papers", "items", "files"):
            if isinstance(materials.get(key), list):
                data["materials"] = materials[key]
                data["materials_metadata"] = {name: value for name, value in materials.items() if name != key}
                warnings.append("materials: 已从 " + key + " 数组归一化")
                break
    data.setdefault("scope", {})
    data.setdefault("exclusions", [])
    data.setdefault("constraints", [])
    data.setdefault("assumptions", [])
    data.setdefault("pending_questions", [])
    data.setdefault("risk_level", "low")
    data.setdefault("rework_policy", copy.deepcopy(DEFAULT_REWORK_POLICY))
    subtasks = data.get("subtasks")
    if not isinstance(subtasks, list):
        data["subtasks"] = []
        return data, warnings
    top_route = data.get("route_requirements")
    if isinstance(top_route, dict) and isinstance(top_route.get("subtasks"), list):
        top_route = top_route["subtasks"]
        warnings.append("route_requirements: 已展开 subtasks 包装层")
    normalized_nodes = []
    for index, original in enumerate(subtasks):
        if not isinstance(original, dict):
            original = {"goal": str(original)}
        if len(original) == 1 and not any(key in original for key in ("id", "goal", "name", "task", "description")):
            alias, value = next(iter(original.items()))
            if isinstance(value, dict):
                original = dict(value)
                original.setdefault("id", alias)
                warnings.append("subtasks: 已展开单键子任务 " + alias)
        node = dict(original)
        node_id = node.get("id") or node.get("task_id") or node.get("subtask_id") or node.get("slug") or "task-{0}".format(index + 1)
        node["id"] = node_id
        node["goal"] = node.get("goal") or node.get("name") or node.get("task") or node.get("description") or ""
        node.setdefault("depends_on", [])
        node.setdefault("inputs", [])
        output = node.get("output")
        if not isinstance(output, dict):
            output = {}
        output.setdefault("artifact", "artifacts/{0}.json".format(node_id))
        output.setdefault("required_fields", [])
        node["output"] = output
        node.setdefault("acceptance", [])
        node.setdefault("status", "pending")
        node.setdefault("attempts", 0)
        node.setdefault("rework_history", [])
        node["checkpoints"] = normalize_checkpoints(node.get("checkpoints", []), node_id)
        nested = node.get("route_requirements") or node.get("route")
        if isinstance(nested, list) and len(nested) == 1 and isinstance(nested[0], dict):
            nested = nested[0]
            warnings.append(node_id + ": 已展开单元素路由数组")
        if nested is None and all(key in node for key in ROUTE_REQUIRED):
            nested = {key: node[key] for key in ROUTE_REQUIRED}
        if nested is None and isinstance(top_route, list) and len(top_route) == len(subtasks):
            nested = top_route[index]
        if nested is None and isinstance(top_route, dict):
            aliases = (
                node_id, node["goal"], "task-{0}".format(index + 1), "task_{0}".format(index + 1),
                "subtask-{0}".format(index + 1), "subtask_{0}".format(index + 1), "st_{0}".format(index + 1),
            )
            for alias in aliases:
                if alias and isinstance(top_route.get(alias), dict):
                    nested = top_route[alias]
                    break
            if nested is None:
                mapped_routes = [value for value in top_route.values() if isinstance(value, dict) and any(key in value for key in ROUTE_REQUIRED)]
                if len(mapped_routes) == len(subtasks):
                    nested = mapped_routes[index]
                    warnings.append(node_id + ": 已按顺序归一化路由对象映射")
            if nested is None and any(key in top_route for key in ROUTE_REQUIRED):
                nested = top_route
                warnings.append("route_requirements: 顶层总路由配置已应用到各子任务")
        node["route_requirements"] = normalize_route(nested)
        normalized_nodes.append(node)
    data["subtasks"] = normalized_nodes
    questions = []
    for item in data.get("pending_questions", []):
        question = item.get("question") if isinstance(item, dict) else item
        if nonempty(question):
            questions.append(question)
    if not nonempty(data.get("goal")):
        questions.append("请明确任务目标和最终要解决的问题。")
    if not data["materials"]:
        questions.append("请提供完成任务所需的材料、文件或可访问来源。")
    elif any("待提供" in json.dumps(item, ensure_ascii=False) or "未提供" in json.dumps(item, ensure_ascii=False) for item in data["materials"]):
        questions.append("请补充当前标记为待提供或未提供的实际材料内容。")
    deliverable = data.get("deliverable")
    if not isinstance(deliverable, dict) or not nonempty(deliverable.get("artifact")):
        questions.append("请明确最终交付物的名称和格式。")
    if not isinstance(data.get("acceptance"), list) or not data["acceptance"]:
        questions.append("请确认最终成果必须满足的验收条件。")
    if data.get("risk_level") == "high":
        questions.append("该任务被标记为高风险，请确认人工复核范围和允许的副作用。")
    data["pending_questions"] = list(dict.fromkeys(questions))[:3]
    data["route_requirements"] = [node["route_requirements"] for node in normalized_nodes]
    return data, warnings


def validate_task_table(data):
    normalized, warnings = normalize_task_table(data)
    errors = []
    if not isinstance(normalized, dict):
        return normalized, warnings, ["Root must be a JSON object"], "invalid"
    if not nonempty(normalized.get("goal")):
        errors.append("goal: a non-empty string is required")
    if not isinstance(normalized.get("materials"), list):
        errors.append("materials: an array is required")
    deliverable = normalized.get("deliverable")
    if not isinstance(deliverable, dict):
        errors.append("deliverable: an object is required")
    else:
        if not nonempty(deliverable.get("artifact")):
            errors.append("deliverable.artifact: a non-empty string is required")
        if not nonempty(deliverable.get("format")):
            errors.append("deliverable.format: a non-empty string is required")
    acceptance = normalized.get("acceptance")
    if not isinstance(acceptance, list) or not acceptance or not all(nonempty(item) for item in acceptance):
        errors.append("acceptance: a non-empty array of strings is required")
    if normalized.get("risk_level") not in RISK_LEVELS:
        errors.append("risk_level: unsupported value")
    subtasks = normalized.get("subtasks", [])
    if not subtasks:
        errors.append("subtasks: at least one subtask is required")
    node_ids = [node.get("id") for node in subtasks]
    if len(node_ids) != len(set(node_ids)):
        errors.append("subtasks: duplicate node identifiers")
    checkpoint_ids = []
    for node in subtasks:
        label = "subtasks." + str(node.get("id"))
        if not nonempty(node.get("goal")):
            errors.append(label + ".goal: required")
        dependencies = node.get("depends_on")
        if not isinstance(dependencies, list) or any(dep not in node_ids for dep in dependencies):
            errors.append(label + ".depends_on: contains an unknown dependency")
        output = node.get("output")
        if not isinstance(output, dict) or not nonempty(output.get("artifact")):
            errors.append(label + ".output.artifact: required")
        else:
            artifact = output["artifact"]
            if Path(artifact).is_absolute() or ".." in artifact.replace("\\", "/").split("/"):
                errors.append(label + ".output.artifact: unsafe path")
        checkpoints = node.get("checkpoints", [])
        if len(checkpoints) < 2:
            errors.append(label + ".checkpoints: at least two are required")
        for checkpoint in checkpoints:
            checkpoint_ids.append(checkpoint.get("id"))
            if not nonempty(checkpoint.get("acceptance")):
                errors.append(label + ".checkpoints: acceptance is required")
            if checkpoint.get("kind") not in CHECKPOINT_KINDS:
                errors.append(label + ".checkpoints: invalid kind")
        route = node.get("route_requirements", {})
        for field in ROUTE_REQUIRED:
            if field not in route or route[field] is None:
                errors.append(label + ".route_requirements." + field + ": required")
        for field in ("estimated_input_tokens", "estimated_output_tokens"):
            value = route.get(field)
            if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
                errors.append(label + ".route_requirements." + field + ": a non-negative number is required")
        if not isinstance(route.get("capabilities"), list):
            errors.append(label + ".route_requirements.capabilities: an array is required")
        min_quality = route.get("min_quality")
        if not isinstance(min_quality, (int, float)) or not 0 <= min_quality <= 1:
            errors.append(label + ".route_requirements.min_quality: must be between 0 and 1")
    if len(checkpoint_ids) != len(set(checkpoint_ids)):
        errors.append("checkpoints: duplicate identifiers across nodes")
    if normalized.get("pending_questions"):
        status = "waiting_clarification"
    elif errors:
        status = "invalid"
    else:
        status = "ready"
    return normalized, warnings, errors, status


def topological_nodes(nodes):
    node_map = {node["id"]: node for node in nodes}
    indegree = {node_id: len(node.get("depends_on", [])) for node_id, node in node_map.items()}
    ready = sorted(node_id for node_id, count in indegree.items() if count == 0)
    result = []
    while ready:
        node_id = ready.pop(0)
        result.append(node_map[node_id])
        for other in node_map.values():
            if node_id in other.get("depends_on", []):
                indegree[other["id"]] -= 1
                if indegree[other["id"]] == 0:
                    ready.append(other["id"])
        ready.sort()
    if len(result) != len(nodes):
        raise ValueError("subtasks contain a dependency cycle")
    return result


def to_task_graph(data):
    normalized, _, errors, _ = validate_task_table(data)
    if errors:
        raise ValueError("; ".join(errors))
    ordered = topological_nodes(normalized["subtasks"])
    return {
        "version": "1.0",
        "task_id": normalized.get("task_id", "task"),
        "nodes": [
            {
                "id": node["id"],
                "goal": node["goal"],
                "depends_on": node["depends_on"],
                "inputs": node["inputs"],
                "output": node["output"],
                "acceptance": node["acceptance"],
                "status": node["status"],
                "attempts": node["attempts"],
                "rework_policy": normalized["rework_policy"],
            }
            for node in ordered
        ],
    }


def to_checkpoint_chain(data):
    normalized, _, errors, status = validate_task_table(data)
    if errors:
        raise ValueError("; ".join(errors))
    ordered = topological_nodes(normalized["subtasks"])
    chain_order = []
    for node in ordered:
        chain_order.extend(checkpoint["id"] for checkpoint in node["checkpoints"])
    final_id = normalized.get("task_id", "task") + "-final-acceptance"
    chain_order.append(final_id)
    return {
        "version": "1.0",
        "task_id": normalized.get("task_id", "task"),
        "run_id": normalized.get("run_id", normalized.get("task_id", "task") + "-run"),
        "status": "blocked" if status == "waiting_clarification" else "in_progress",
        "rework_policy": normalized["rework_policy"],
        "nodes": [
            {
                "id": node["id"],
                "goal": node["goal"],
                "depends_on": node["depends_on"],
                "status": "pending",
                "attempts": 0,
                "rework_history": [],
                "checkpoints": node["checkpoints"],
            }
            for node in ordered
        ],
        "final_checkpoint": {
            "id": final_id,
            "kind": "semantic",
            "acceptance": "所有子任务与主链检查点通过，交付物满足任务合同",
            "status": "pending",
            "attempts": 0,
            "evidence": "",
        },
        "chain_order": chain_order,
    }


def to_dag_nodes(data):
    normalized, _, errors, status = validate_task_table(data)
    if errors:
        raise ValueError("; ".join(errors))
    if status != "ready":
        raise ValueError("Task table is not ready for execution: " + status)
    return [
        TaskNode(
            id=node["id"],
            goal=node["goal"],
            depends_on=node["depends_on"],
            route_requirements=node["route_requirements"],
            checkpoints=[checkpoint["id"] for checkpoint in node["checkpoints"]],
        )
        for node in topological_nodes(normalized["subtasks"])
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        data = json.loads(args.input.read_text(encoding="utf-8"))
        normalized, warnings, errors, status = validate_task_table(data)
        outputs = []
        if args.output_dir and not errors:
            root = args.input.resolve().parent
            output_dir = args.output_dir.resolve()
            try:
                output_dir.relative_to(root)
            except ValueError:
                raise ValueError("output-dir must stay inside the task directory")
            output_dir.mkdir(parents=True, exist_ok=True)
            graph = to_task_graph(normalized)
            chain = to_checkpoint_chain(normalized)
            chain_errors, _, _ = validate_checkpoint_chain_data(chain, False)
            if chain_errors:
                errors.extend("checkpoint-chain: " + item for item in chain_errors)
            for name, content in (("task-table.normalized.json", normalized), ("task-graph.json", graph), ("checkpoint-chain.json", chain)):
                target = output_dir / name
                write_json(target, content)
                outputs.append(str(target))
        report = {
            "valid": not errors,
            "status": status,
            "pending_questions": normalized.get("pending_questions", []) if isinstance(normalized, dict) else [],
            "warnings": warnings,
            "errors": errors,
            "outputs": outputs,
        }
        print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else report)
        return 1 if errors else 0
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        failure = {"valid": False, "errors": [str(exc)]}
        print(json.dumps(failure, ensure_ascii=False) if args.json else failure)
        return 2


if __name__ == "__main__":
    sys.exit(main())
