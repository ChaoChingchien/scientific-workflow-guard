#!/usr/bin/env python3
"""跨会话续跑入口：从落盘状态重建"现在该做什么"，不重复外部副作用。

单进程内的中断恢复由 `persistence.py` 负责；本模块解决的是**换会话**（关掉
终端、隔天再来、换机器）之后的问题：

1. 状态是否还可信——合同、任务图、成果哈希任一变化都必须重验，不能沿用旧结论；
2. 下一步该做什么——按依赖与检查点链算出可执行波次，而不是让人自己读 JSON；
3. 什么不许重做——已成功或有不确定结果的外部动作必须先对账，不能直接重发。

本模块只读状态并给出计划，不代替宿主执行；真正执行仍由调度器与宿主运行时负责。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from persistence import (  # noqa: E402
    PayloadMismatchError,
    StaleSnapshotError,
    StateStore,
    canonical_hash,
)

TERMINAL_NODE_STATUSES = {"passed"}
NON_RUNNABLE_NODE_STATUSES = {"waiting_review", "blocked", "failed"}


class ResumeError(ValueError):
    """状态无法安全续跑。"""


def _load_json(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _node_map(chain: dict) -> dict:
    return {node["id"]: node for node in chain.get("nodes", [])}


def _checkpoint_index(chain: dict) -> dict:
    index = {}
    for node in chain.get("nodes", []):
        for checkpoint in node.get("checkpoints", []):
            index[checkpoint["id"]] = {"node": node["id"], "checkpoint": checkpoint}
    final = chain.get("final_checkpoint")
    if isinstance(final, dict) and final.get("id"):
        index[final["id"]] = {"node": None, "checkpoint": final}
    return index


def _dependencies_satisfied(node: dict, nodes: dict) -> bool:
    for dependency in node.get("depends_on", []):
        dependency_node = nodes.get(dependency)
        if dependency_node is None:
            return False
        if dependency_node.get("status") not in TERMINAL_NODE_STATUSES:
            return False
    return True


def _node_ready(node: dict, nodes: dict) -> bool:
    if node.get("status") in TERMINAL_NODE_STATUSES:
        return False
    if node.get("status") in NON_RUNNABLE_NODE_STATUSES:
        return False
    if not _dependencies_satisfied(node, nodes):
        return False
    # 有失败检查点说明要返工，返工本身就是可执行动作。
    return True


def _stale_downstream(chain: dict) -> list[dict]:
    """找出因上游重做而必须重验的检查点。

    上游输出变化后，依赖它的下游已通过结论不能沿用。本模块不擅自改状态，
    只把这些检查点列成待重验清单交给执行方处理。
    """
    nodes = _node_map(chain)
    reworking = {node_id for node_id, node in nodes.items() if node.get("status") == "reworking"}
    if not reworking:
        return []
    affected = []
    for node in chain.get("nodes", []):
        if node.get("status") != "passed":
            continue
        if any(dependency in reworking for dependency in node.get("depends_on", [])):
            for checkpoint in node.get("checkpoints", []):
                if checkpoint.get("status") == "passed":
                    affected.append({
                        "checkpoint": checkpoint.get("id"),
                        "node": node.get("id"),
                        "reason": "上游节点 " + ",".join(
                            sorted(set(node.get("depends_on", [])) & reworking)
                        ) + " 正在返工，已通过结论需重验",
                    })
    return affected


def _external_action_blockers(root: Path) -> list[dict]:
    path = root / "idempotency_records.json"
    if not path.is_file():
        return []
    data = _load_json(path)
    blockers = []
    for record in data.get("records", []):
        status = record.get("status")
        if status == "succeeded":
            continue
        blockers.append({
            "idempotency_key": record.get("idempotency_key"),
            "status": status,
            "required_action": "先对账确认实际结果，再决定是否重试" if status in ("started", "unknown")
            else "经复核后才允许重试",
        })
    return blockers


def build_resume_plan(root: Path, task_contract: dict, task_graph: dict, chain: dict) -> dict:
    """根据落盘状态生成续跑计划。"""
    store = StateStore(root, task_contract, task_graph)
    blockers: list[dict] = []
    warnings: list[dict] = []

    try:
        snapshot = store.latest()
    except StaleSnapshotError as exc:
        snapshot = None
        blockers.append({
            "kind": "stale_snapshot",
            "detail": str(exc),
            "required_action": "合同或任务图已变化，旧检查点全部失效；需重新确认验收条件并重验受影响节点",
        })

    state = (snapshot or {}).get("state", {})
    nodes = _node_map(chain)
    chain_status = chain.get("status")

    ready_nodes = []
    for node in chain.get("nodes", []):
        if _node_ready(node, nodes):
            pending_checkpoints = [
                checkpoint.get("id") for checkpoint in node.get("checkpoints", [])
                if checkpoint.get("status") != "passed"
            ]
            failed_checkpoints = [
                checkpoint.get("id") for checkpoint in node.get("checkpoints", [])
                if checkpoint.get("status") == "failed"
            ]
            ready_nodes.append({
                "node": node.get("id"),
                "goal": node.get("goal"),
                "status": node.get("status"),
                "attempts": node.get("attempts", 0),
                "pending_checkpoints": pending_checkpoints,
                "failed_checkpoints": failed_checkpoints,
                "action": "返工失败检查点" if failed_checkpoints else "执行并完成待验检查点",
            })

    stale = _stale_downstream(chain)
    if stale:
        warnings.append({
            "kind": "stale_downstream_checkpoints",
            "count": len(stale),
            "detail": "上游返工导致下游已通过检查点需重验，不能沿用旧结论",
        })

    external_blockers = _external_action_blockers(Path(root))
    if external_blockers:
        blockers.append({
            "kind": "unresolved_external_actions",
            "count": len(external_blockers),
            "detail": "存在未确认结果的外部动作，重试可能造成重复发送、付费或覆盖",
            "items": external_blockers,
        })

    final_checkpoint = chain.get("final_checkpoint", {})
    all_nodes_passed = bool(nodes) and all(node.get("status") == "passed" for node in nodes.values())
    final_passed = final_checkpoint.get("status") == "passed"

    if chain_status == "completed" and not (all_nodes_passed and final_passed):
        blockers.append({
            "kind": "status_contradiction",
            "detail": "检查点链声称 completed，但仍有未通过节点或最终验收未通过",
            "required_action": "以检查点实际状态为准，不得按 completed 交付",
        })

    can_resume = not blockers and bool(ready_nodes or stale)
    if not ready_nodes and not stale and not blockers:
        if all_nodes_passed and final_passed:
            next_step = "主链已全部通过，可执行整体验收与交付"
        else:
            next_step = "当前无可执行节点：请确认是否等待审批、缺材料或需要人工判断"
    elif blockers:
        next_step = "先处理阻断项，再继续推进"
    else:
        next_step = "按 ready_nodes 推进；每完成一个检查点后同步更新 checkpoint-chain.json"

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "run_root": str(Path(root).resolve()),
        "snapshot_revision": (snapshot or {}).get("revision"),
        "chain_status": chain_status,
        "can_resume": can_resume,
        "next_step": next_step,
        "ready_nodes": ready_nodes,
        "stale_checkpoints": stale,
        "blockers": blockers,
        "warnings": warnings,
        "counts": {
            "nodes_total": len(nodes),
            "nodes_passed": sum(1 for node in nodes.values() if node.get("status") == "passed"),
            "checkpoints_total": len(_checkpoint_index(chain)),
            "final_acceptance_passed": final_passed,
        },
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="生成跨会话续跑计划（只读，不执行任何动作）")
    parser.add_argument("run_root", help="任务运行目录")
    parser.add_argument("--contract", required=True, help="task-contract.json 路径")
    parser.add_argument("--graph", required=True, help="task-graph.json 路径")
    parser.add_argument("--chain", required=True, help="checkpoint-chain.json 路径")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args(argv)

    root = Path(args.run_root)
    if not root.is_dir():
        print("ERROR: 运行目录不存在: " + str(root), file=sys.stderr)
        return 2

    try:
        task_contract = _load_json(Path(args.contract))
        task_graph = _load_json(Path(args.graph))
        chain = _load_json(Path(args.chain))
    except (OSError, json.JSONDecodeError) as exc:
        print("ERROR: 无法读取输入文件: " + str(exc), file=sys.stderr)
        return 2

    try:
        plan = build_resume_plan(root, task_contract, task_graph, chain)
    except (ResumeError, PayloadMismatchError, StaleSnapshotError) as exc:
        print("ERROR: " + str(exc), file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
    else:
        print("运行目录: " + plan["run_root"])
        print("快照版本: " + str(plan["snapshot_revision"]))
        print("链状态: " + str(plan["chain_status"]))
        print("可续跑: " + ("是" if plan["can_resume"] else "否"))
        print("下一步: " + plan["next_step"])
        print("节点: {nodes_passed}/{nodes_total} 已通过；最终验收: {final_acceptance_passed}".format(**plan["counts"]))
        if plan["ready_nodes"]:
            print("\n可执行节点:")
            for item in plan["ready_nodes"]:
                print("  - {node} [{status}] {action}".format(**item))
                if item["failed_checkpoints"]:
                    print("    失败检查点: " + ", ".join(item["failed_checkpoints"]))
                if item["pending_checkpoints"]:
                    print("    待验检查点: " + ", ".join(item["pending_checkpoints"]))
        if plan["stale_checkpoints"]:
            print("\n需重验的已通过检查点:")
            for item in plan["stale_checkpoints"]:
                print("  - {checkpoint} (节点 {node}): {reason}".format(**item))
        if plan["blockers"]:
            print("\n阻断项:")
            for item in plan["blockers"]:
                print("  - [" + item["kind"] + "] " + item["detail"])
                if item.get("required_action"):
                    print("    处理: " + item["required_action"])
        if plan["warnings"]:
            print("\n警告:")
            for item in plan["warnings"]:
                print("  - [" + item["kind"] + "] " + item["detail"])

    return 0 if plan["can_resume"] or not plan["blockers"] else 1


if __name__ == "__main__":
    sys.exit(main())
