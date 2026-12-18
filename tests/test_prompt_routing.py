import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


PROCESS_ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = PROCESS_ROOT / "scientific-workflow-guard"
sys.path.insert(0, str(SKILL_ROOT / "scripts"))
from select_prompt_route import select_route


class PromptRoutingTests(unittest.TestCase):
    def setUp(self):
        self.registry = json.loads((SKILL_ROOT / "assets" / "prompt-routes.json").read_text(encoding="utf-8"))

    def test_all_routes_bind_existing_benchmark_tasks(self):
        expected = {"scope_control", "task_planning", "evidence_extraction", "numeric_reasoning", "methodological_critique", "causal_bias", "evidence_synthesis", "code_repair"}
        self.assertEqual({route["benchmark_task_id"] for route in self.registry["routes"].values()}, expected)
        self.assertEqual(len(self.registry["routes"]), 8)

    def test_stage_selects_vendor_neutral_prompt_and_checkpoints(self):
        result = select_route({"stage": "evidence_extraction", "goal": "抽取样本量", "input": "合成原文"}, self.registry)
        self.assertEqual(result["stage"], "evidence_extraction")
        self.assertIn("引文逐字匹配", result["checkpoints"])
        self.assertIn("合成原文", result["prompt"])
        self.assertNotIn("Sage", result["prompt"])

    def test_missing_materials_override_execution_stage(self):
        result = select_route({"stage": "methodological_review", "materials_status": "missing"}, self.registry)
        self.assertEqual(result["stage"], "clarification")
        self.assertIn("不得编造材料", result["prompt"])

    def test_strict_json_and_high_risk_add_guardrails(self):
        result = select_route({"stage": "numeric_reasoning", "output_format": "strict_json", "risk_level": "high"}, self.registry)
        self.assertIn("只输出一个", result["prompt"])
        self.assertTrue(result["requires_human_review"])
        self.assertIn("不执行外部副作用", result["prompt"])

    def test_unknown_stage_is_rejected(self):
        with self.assertRaises(ValueError):
            select_route({"stage": "unknown"}, self.registry)

    def test_cli_returns_valid_json(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "task.json"
            path.write_text(json.dumps({"stage": "code_repair", "input": "修复函数"}), encoding="utf-8")
            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            result = subprocess.run([sys.executable, "-B", str(SKILL_ROOT / "scripts" / "select_prompt_route.py"), str(path), "--json"], capture_output=True, text=True, encoding="utf-8", env=env, check=False)
        self.assertEqual(result.returncode, 0)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["valid"])
        self.assertEqual(payload["data"]["stage"], "code_repair")


if __name__ == "__main__":
    unittest.main()
