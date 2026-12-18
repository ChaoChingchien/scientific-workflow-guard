#!/usr/bin/env python3
"""跨会话续跑测试：换会话后状态是否可信、下一步是否明确、外部动作是否会被重复执行。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from persistence import StateStore, canonical_hash
from resume import build_resume_plan


def contract():
    return {"goal": "产出一份可提交的综述", "deliverable": "final_report.md", "acceptance": ["引用可核"]}


def graph():
    return {"nodes": [{"id": "search"}, {"id": "extract"}, {"id": "write"}]}


def checkpoint(status, cp_id, evidence="ok", rework_target=None):
    data = {"id": cp_id, "kind": "programmatic", "acceptance": "可观察", "status": status,
            "attempts": 1, "evidence": evidence}
    if rework_target:
        data["rework_target"] = rework_target
    return data


def chain(nodes, final_status="pending", chain_status="in_progress"):
    return {
        "version": "1.0",
        "task_id": "t1",
        "run_id": "r1",
        "status": chain_status,
        "rework_policy": {"continue_until_passed": True, "max_consecutive_no_improvement": 2},
        "nodes": nodes,
        "final_checkpoint": {"id": "final-acceptance", "kind": "semantic", "acceptance": "全部通过",
                             "status": final_status, "attempts": 0, "evidence": ""},
        "chain_order": [cp["id"] for node in nodes for cp in node["checkpoints"]] + ["final-acceptance"],
    }


def node(node_id, status, checkpoints, depends_on=None):
    return {"id": node_id, "goal": "做 " + node_id, "depends_on": depends_on or [],
            "status": status, "attempts": 1, "rework_history": [], "checkpoints": checkpoints}


class ResumeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def _save_state(self, state, contract_data=None, graph_data=None):
        store = StateStore(self.root, contract_data or contract(), graph_data or graph())
        return store.save(state)

    def test_ready_node_is_reported_with_pending_checkpoints(self):
        data = chain([
            node("search", "passed", [checkpoint("passed", "s1")]),
            node("extract", "running", [checkpoint("pending", "e1"), checkpoint("pending", "e2")],
                 depends_on=["search"]),
        ])
        self._save_state({"nodes": {"search": "passed"}})
        plan = build_resume_plan(self.root, contract(), graph(), data)
        self.assertTrue(plan["can_resume"])
        self.assertEqual([item["node"] for item in plan["ready_nodes"]], ["extract"])
        self.assertEqual(plan["ready_nodes"][0]["pending_checkpoints"], ["e1", "e2"])
        self.assertEqual(plan["ready_nodes"][0]["action"], "执行并完成待验检查点")

    def test_dependency_not_passed_blocks_downstream(self):
        data = chain([
            node("search", "reworking", [checkpoint("failed", "s1", rework_target="search")]),
            node("extract", "pending", [checkpoint("pending", "e1")], depends_on=["search"]),
        ])
        self._save_state({"nodes": {}})
        plan = build_resume_plan(self.root, contract(), graph(), data)
        ready = [item["node"] for item in plan["ready_nodes"]]
        self.assertIn("search", ready)
        self.assertNotIn("extract", ready)
        self.assertEqual(plan["ready_nodes"][0]["action"], "返工失败检查点")

    def test_waiting_review_is_not_runnable(self):
        data = chain([
            node("publish", "waiting_review", [checkpoint("pending", "p1")]),
        ])
        self._save_state({"nodes": {}})
        plan = build_resume_plan(self.root, contract(), graph(), data)
        self.assertEqual(plan["ready_nodes"], [])
        self.assertFalse(plan["can_resume"])
        self.assertIn("等待审批", plan["next_step"])

    def test_upstream_rework_marks_downstream_passed_checkpoints_stale(self):
        data = chain([
            node("search", "reworking", [checkpoint("failed", "s1", rework_target="search")]),
            node("extract", "passed", [checkpoint("passed", "e1")], depends_on=["search"]),
        ])
        self._save_state({"nodes": {}})
        plan = build_resume_plan(self.root, contract(), graph(), data)
        stale_ids = [item["checkpoint"] for item in plan["stale_checkpoints"]]
        self.assertEqual(stale_ids, ["e1"])
        self.assertTrue(any(w["kind"] == "stale_downstream_checkpoints" for w in plan["warnings"]))

    def test_changed_contract_blocks_resume(self):
        self._save_state({"nodes": {"search": "passed"}})
        data = chain([node("search", "passed", [checkpoint("passed", "s1")])])
        changed = dict(contract())
        changed["acceptance"] = ["引用可核", "新增一条验收"]
        plan = build_resume_plan(self.root, changed, graph(), data)
        kinds = [item["kind"] for item in plan["blockers"]]
        self.assertIn("stale_snapshot", kinds)
        self.assertFalse(plan["can_resume"])

    def test_tampered_state_is_rejected(self):
        self._save_state({"nodes": {"search": "passed"}})
        snapshot_path = self.root / "state_snapshot.json"
        snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
        snapshot["state"] = {"nodes": {"search": "passed", "extract": "passed"}}
        snapshot_path.write_text(json.dumps(snapshot, ensure_ascii=False), encoding="utf-8")
        data = chain([node("search", "passed", [checkpoint("passed", "s1")])])
        plan = build_resume_plan(self.root, contract(), graph(), data)
        self.assertIn("stale_snapshot", [item["kind"] for item in plan["blockers"]])

    def test_unresolved_external_action_blocks_resume(self):
        self._save_state({"nodes": {}})
        store = StateStore(self.root, contract(), graph())
        store.external_action("send-report", {"to": "a@example.org"})
        data = chain([node("search", "running", [checkpoint("pending", "s1")])])
        plan = build_resume_plan(self.root, contract(), graph(), data)
        blocker = next(item for item in plan["blockers"] if item["kind"] == "unresolved_external_actions")
        self.assertEqual(blocker["items"][0]["idempotency_key"], "send-report")
        self.assertIn("对账", blocker["items"][0]["required_action"])
        self.assertFalse(plan["can_resume"])

    def test_succeeded_external_action_does_not_block(self):
        self._save_state({"nodes": {}})
        store = StateStore(self.root, contract(), graph())
        store.external_action("send-report", {"to": "a@example.org"})
        store.complete_external_action("send-report", {"to": "a@example.org"}, "succeeded", {"ok": True})
        data = chain([node("search", "running", [checkpoint("pending", "s1")])])
        plan = build_resume_plan(self.root, contract(), graph(), data)
        self.assertEqual(plan["blockers"], [])
        self.assertTrue(plan["can_resume"])

    def test_completed_claim_with_unpassed_final_is_blocked(self):
        data = chain(
            [node("search", "passed", [checkpoint("passed", "s1")])],
            final_status="pending", chain_status="completed",
        )
        self._save_state({"nodes": {}})
        plan = build_resume_plan(self.root, contract(), graph(), data)
        kinds = [item["kind"] for item in plan["blockers"]]
        self.assertIn("status_contradiction", kinds)

    def test_fully_passed_chain_reports_delivery(self):
        data = chain(
            [node("search", "passed", [checkpoint("passed", "s1")])],
            final_status="passed", chain_status="completed",
        )
        self._save_state({"nodes": {}})
        plan = build_resume_plan(self.root, contract(), graph(), data)
        self.assertEqual(plan["blockers"], [])
        self.assertIn("整体验收", plan["next_step"])
        self.assertTrue(plan["counts"]["final_acceptance_passed"])

    def test_missing_snapshot_still_plans_from_chain(self):
        data = chain([node("search", "running", [checkpoint("pending", "s1")])])
        plan = build_resume_plan(self.root, contract(), graph(), data)
        self.assertIsNone(plan["snapshot_revision"])
        self.assertTrue(plan["can_resume"])

    def test_plan_is_read_only(self):
        self._save_state({"nodes": {"search": "passed"}})
        before = canonical_hash(json.loads((self.root / "state_snapshot.json").read_text(encoding="utf-8")))
        data = chain([node("search", "running", [checkpoint("pending", "s1")])])
        build_resume_plan(self.root, contract(), graph(), data)
        after = canonical_hash(json.loads((self.root / "state_snapshot.json").read_text(encoding="utf-8")))
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
