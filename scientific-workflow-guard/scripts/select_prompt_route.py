#!/usr/bin/env python3
"""Select and render a vendor-neutral prompt route for one workflow stage."""

import argparse
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ALIASES = {
    "clarify": "clarification",
    "scope_control": "clarification",
    "task_planning": "planning",
    "plan": "planning",
    "evidence_extraction": "evidence_extraction",
    "numeric_reasoning": "numeric_reasoning",
    "numeric_analysis": "numeric_reasoning",
    "methodological_critique": "methodological_review",
    "methodological_review": "methodological_review",
    "causal_bias": "causal_review",
    "causal_review": "causal_review",
    "evidence_synthesis": "evidence_synthesis",
    "synthesis": "evidence_synthesis",
    "code_repair": "code_repair",
}


def select_route(task, registry=None):
    registry = registry or json.loads((ROOT / "assets" / "prompt-routes.json").read_text(encoding="utf-8"))
    requested = task.get("stage") or task.get("task_kind")
    if not requested:
        raise ValueError("stage or task_kind is required")
    stage = ALIASES.get(requested, requested)
    if stage not in registry["routes"]:
        raise ValueError("Unknown prompt route: " + str(requested))
    if task.get("materials_status") in ("missing", "insufficient"):
        stage = "clarification"
    route = registry["routes"][stage]
    rules = list(route["rules"])
    if task.get("output_format") in ("json", "strict_json"):
        rules.append("只输出一个符合输出字段合同的 JSON 对象，不添加 Markdown 或解释性尾注")
    if task.get("risk_level") == "high":
        rules.append("本节点为高风险：只提交待人工复核结果，不执行外部副作用")
    goal = task.get("goal") or task.get("input") or "未提供"
    input_payload = task.get("input") if task.get("input") is not None else task.get("materials", "未提供")
    serialized_input = input_payload if isinstance(input_payload, str) else json.dumps(input_payload, ensure_ascii=False)
    prompt = "\n".join([
        "你是" + route["role"] + "。",
        "环节目标：" + route["goal"],
        "任务目标：" + str(goal),
        "输入材料：\n" + serialized_input,
        "规则：\n- " + "\n- ".join(rules),
        "输出字段：" + "、".join(route["output_fields"]),
        "若输入材料包含原任务的输出字段或 Schema，以原任务合同为准；上述路线字段只作补充，不得替换原字段。",
        "不得虚构已读取的材料、已运行的工具或已完成的验收。",
    ])
    return {
        "stage": stage,
        "prompt_profile_version": registry["prompt_profile_version"],
        "benchmark_task_id": route["benchmark_task_id"],
        "prompt": prompt,
        "checkpoints": route["checkpoints"],
        "output_fields": route["output_fields"],
        "requires_human_review": task.get("risk_level") == "high",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    task = json.loads(args.input.read_text(encoding="utf-8"))
    result = select_route(task)
    if args.json:
        print(json.dumps({"valid": True, "data": result}, ensure_ascii=False, indent=2))
    else:
        print(result["prompt"])


if __name__ == "__main__":
    main()
