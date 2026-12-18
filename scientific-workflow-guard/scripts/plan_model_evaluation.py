#!/usr/bin/env python3
"""Plan a new-model evaluation with public research, budget and privacy gates."""

import argparse
import json
from pathlib import Path


def plan(config):
    evaluation = config.get("evaluation") or {}
    requests = evaluation.get("requests", 128)
    max_tokens = evaluation.get("max_tokens", 4000)
    input_tokens = evaluation.get("estimated_input_tokens_per_request", 1000)
    pricing = (config.get("model_profile") or {}).get("pricing") or {}
    input_price = pricing.get("uncached_input")
    output_price = pricing.get("output")
    price_known = all(isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 for value in (input_price, output_price))
    estimated = None
    if price_known:
        estimated = round(requests * (input_tokens * input_price + max_tokens * output_price) / 1_000_000, 6)
    budget = evaluation.get("max_cost")
    over_budget = estimated is not None and isinstance(budget, (int, float)) and estimated > budget
    approved = evaluation.get("user_approved_over_budget") is True
    public_reviewed = evaluation.get("public_research_status") == "reviewed"
    history = config.get("user_history") or {}
    history_blocked = history.get("use") and not (history.get("authorized") and history.get("deidentified"))
    can_execute = price_known and public_reviewed and (not over_budget or approved) and not history_blocked
    if not price_known:
        stage = "pricing_required"
    elif not public_reviewed:
        stage = "public_research_required"
    elif history_blocked:
        stage = "history_privacy_blocked"
    elif over_budget and not approved:
        stage = "user_budget_decision_required"
    else:
        stage = "ready_for_evaluation"
    reduced = None
    if estimated is not None:
        reduced = round(estimated * 8 / requests, 6) if requests else None
    return {
        "valid": True,
        "stage": stage,
        "can_execute": can_execute,
        "estimated_cost": estimated,
        "cost_unit": evaluation.get("cost_unit") or pricing.get("unit"),
        "estimate_scope": "按输入估算与最大输出计算，不是平台硬费用上限；实际以 usage 为准",
        "over_budget": over_budget,
        "public_research_first": True,
        "research_queries": [
            str(config.get("model_profile", {}).get("model_id", "model")) + " 官方 模型卡 API 价格 上下文",
            str(config.get("model_profile", {}).get("model_id", "model")) + " 官方 benchmark 能力 限制",
            str(config.get("provider_id") or config.get("base_url") or "provider") + " API 思考档位 reasoning 参数",
        ],
        "options_if_over_budget": {
            "continue": "用户明确提高预算或批准本次超额预估后执行",
            "reduce": {"requests": 8, "description": "八类任务各一次，仅作初筛", "estimated_cost": reduced},
            "manual_declaration": "由用户填写已知能力与限制，只加入 experimental 路线，不冒充实测",
        },
        "user_history_policy": "只有用户明确提供、授权且脱敏的既往问题才能用于需求契合度评测",
        "next_command_if_approved": "python run_capability_eval.py --model-config <config.json> --requests " + str(requests),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    config = json.loads(args.input.read_text(encoding="utf-8"))
    result = plan(config)
    if args.json:
        print(json.dumps({"valid": True, "data": result}, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
