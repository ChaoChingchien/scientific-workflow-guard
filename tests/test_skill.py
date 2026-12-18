import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


PROCESS_ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = PROCESS_ROOT / "scientific-workflow-guard"
SCRIPTS = SKILL_ROOT / "scripts"
TEMPLATES = SKILL_ROOT / "assets" / "templates"
TEMP_ROOT = Path(__file__).resolve().parent / "tmp"
TEMP_ROOT.mkdir(exist_ok=True)


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def run_script(script_name, *args):
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return subprocess.run(
        [sys.executable, "-B", str(SCRIPTS / script_name), *map(str, args), "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )


def valid_review(item_id="review-001", status="deferred"):
    return {
        "id": item_id,
        "kind": "approval",
        "action": "access_external_database",
        "reason": "Supplement candidate literature",
        "risk_level": "medium",
        "blocking_scope": "literature_search_branch",
        "status": status,
        "affected_outputs": ["extended_literature_set"],
        "consequence_if_rejected": "Use local literature only",
        "requested_payload": {"database": "example"},
        "payload_hash": "sha256:example",
    }


class SkillStructureTests(unittest.TestCase):
    def test_frontmatter_and_local_links(self):
        text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        frontmatter = text.split("---", 2)[1]
        keys = re.findall(r"^([a-z_]+):", frontmatter, flags=re.MULTILINE)
        self.assertEqual(keys, ["name", "description"])
        self.assertIn("name: scientific-workflow-guard", frontmatter)
        self.assertLess(len(text.splitlines()), 500)
        links = re.findall(r"\]\((references/[^)]+|assets/templates/[^)]+)\)", text)
        self.assertIn("references/orchestration.md", links)
        self.assertIn("references/domain-work.md", links)
        for link in links:
            self.assertTrue((SKILL_ROOT / link).is_file(), link)
        for reference in (SKILL_ROOT / "references").rglob("*.md"):
            reference_text = reference.read_text(encoding="utf-8")
            local_links = re.findall(r"\]\((?!https?://)([^)#]+\.md)(?:#[^)]+)?\)", reference_text)
            for link in local_links:
                target = (reference.parent / link).resolve()
                self.assertTrue(target.is_file(), "{0}: {1}".format(reference.relative_to(SKILL_ROOT), link))

    def test_core_skill_is_domain_neutral_and_progressively_disclosed(self):
        text = (SKILL_ROOT / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("General Task Workflow", text)
        self.assertIn("needs no formal task graph", text)
        self.assertIn("verification", text.lower())

    def test_all_json_templates_parse(self):
        for path in TEMPLATES.glob("*.json"):
            self.assertIsInstance(load_json(path), dict, path.name)


class ContractTests(unittest.TestCase):
    def test_template_is_valid(self):
        result = run_script("validate_task_contract.py", TEMPLATES / "task-contract.json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(json.loads(result.stdout)["valid"])

    def test_empty_acceptance_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as directory:
            path = Path(directory) / "contract.json"
            data = load_json(TEMPLATES / "task-contract.json")
            data["acceptance"] = []
            write_json(path, data)
            result = run_script("validate_task_contract.py", path)
            self.assertEqual(result.returncode, 1)
            self.assertIn("acceptance", result.stdout)

    def test_malformed_json_has_io_exit_code(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as directory:
            path = Path(directory) / "contract.json"
            path.write_text("{", encoding="utf-8")
            result = run_script("validate_task_contract.py", path)
            self.assertEqual(result.returncode, 2)


class EvidenceTests(unittest.TestCase):
    def test_template_is_valid(self):
        result = run_script("validate_evidence_ledger.py", TEMPLATES / "evidence-ledger.json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_missing_source_mapping_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as directory:
            path = Path(directory) / "ledger.json"
            data = load_json(TEMPLATES / "evidence-ledger.json")
            data["items"][0]["source_id"] = "missing-source"
            write_json(path, data)
            result = run_script("validate_evidence_ledger.py", path)
            self.assertEqual(result.returncode, 1)
            self.assertIn("no matching source", result.stdout)


class ReviewQueueTests(unittest.TestCase):
    def test_merge_and_summary(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as directory:
            root = Path(directory)
            first = root / "first.json"
            second = root / "second.json"
            output = root / "review-queue.json"
            clarification = valid_review("review-002", "pending")
            clarification["kind"] = "clarification"
            write_json(first, {"version": "1.0", "items": [valid_review()]})
            write_json(second, {"version": "1.0", "items": [clarification]})
            result = run_script("build_review_queue.py", first, second, "--output", output)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            queue = load_json(output)
            self.assertEqual(queue["summary"]["total"], 2)
            self.assertEqual(queue["summary"]["deferred"], 1)
            self.assertEqual(queue["summary"]["pending"], 1)

    def test_duplicate_ids_are_rejected_without_output(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as directory:
            root = Path(directory)
            first = root / "first.json"
            second = root / "second.json"
            output = root / "output.json"
            write_json(first, {"items": [valid_review()]})
            write_json(second, {"items": [valid_review()]})
            result = run_script("build_review_queue.py", first, second, "--output", output)
            self.assertEqual(result.returncode, 1)
            self.assertFalse(output.exists())

    def test_approved_payload_requires_hash(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as directory:
            root = Path(directory)
            source = root / "input.json"
            output = root / "output.json"
            item = valid_review(status="approved")
            del item["payload_hash"]
            write_json(source, {"items": [item]})
            result = run_script("build_review_queue.py", source, "--output", output)
            self.assertEqual(result.returncode, 1)
            self.assertIn("payload_hash", result.stdout)

    def test_output_cannot_escape_task_directory(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as directory:
            root = Path(directory)
            source = root / "input.json"
            write_json(source, {"items": []})
            result = run_script("build_review_queue.py", source, "--output", root.parent / "outside.json")
            self.assertEqual(result.returncode, 2)


class CheckpointChainTests(unittest.TestCase):
    def write_chain(self, root, data):
        path = root / "checkpoint-chain.json"
        write_json(path, data)
        return path

    def complete_template(self):
        data = load_json(TEMPLATES / "checkpoint-chain.json")
        data["status"] = "completed"
        data["final_checkpoint"].update({
            "status": "passed",
            "attempts": 1,
            "evidence": "Final acceptance evidence",
        })
        return data

    def test_template_is_structurally_valid_but_incomplete(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as directory:
            path = self.write_chain(Path(directory), load_json(TEMPLATES / "checkpoint-chain.json"))
            result = run_script("validate_checkpoint_chain.py", path)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            report = json.loads(result.stdout)
            self.assertFalse(report["complete"])
            self.assertIn("final-acceptance", report["incomplete_checkpoints"])

    def test_require_complete_rejects_pending_final_acceptance(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as directory:
            path = self.write_chain(Path(directory), load_json(TEMPLATES / "checkpoint-chain.json"))
            result = run_script("validate_checkpoint_chain.py", path, "--require-complete")
            self.assertEqual(result.returncode, 1)
            self.assertIn("not complete", result.stdout)

    def test_fully_passed_chain_is_complete(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as directory:
            path = self.write_chain(Path(directory), self.complete_template())
            result = run_script("validate_checkpoint_chain.py", path, "--require-complete")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertTrue(json.loads(result.stdout)["complete"])

    def test_failed_checkpoint_prevents_completion(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as directory:
            data = self.complete_template()
            checkpoint = data["nodes"][0]["checkpoints"][0]
            checkpoint.update({"status": "failed", "rework_target": "define-contract", "attempts": 2})
            path = self.write_chain(Path(directory), data)
            result = run_script("validate_checkpoint_chain.py", path, "--require-complete")
            self.assertEqual(result.returncode, 1)
            self.assertIn("requires every checkpoint", result.stdout)

    def test_dependency_must_pass_before_downstream_node(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as directory:
            data = self.complete_template()
            upstream = data["nodes"][0]
            downstream = json.loads(json.dumps(upstream))
            downstream["id"] = "downstream"
            downstream["depends_on"] = ["define-contract"]
            downstream["checkpoints"] = [
                dict(checkpoint, id="downstream-" + str(index)) for index, checkpoint in enumerate(downstream["checkpoints"][:2])
            ]
            upstream["checkpoints"][0].update({"status": "failed", "rework_target": "define-contract", "attempts": 2})
            upstream["status"] = "reworking"
            upstream["attempts"] = 2
            upstream["rework_history"] = [{"attempt": 2, "checkpoint_id": "contract-structure", "reason": "Failed", "change": "Repair", "outcome": "failed"}]
            data["nodes"].append(downstream)
            data["final_checkpoint"].update({"status": "pending", "attempts": 0, "evidence": ""})
            data["status"] = "in_progress"
            data["chain_order"] = ["contract-structure", "contract-acceptance", "contract-human-risk", "downstream-0", "downstream-1", "final-acceptance"]
            path = self.write_chain(Path(directory), data)
            result = run_script("validate_checkpoint_chain.py", path)
            self.assertEqual(result.returncode, 1)
            self.assertIn("dependency", result.stdout)

    def test_dependency_cycle_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as directory:
            data = self.complete_template()
            data["nodes"][0]["depends_on"] = ["define-contract"]
            path = self.write_chain(Path(directory), data)
            result = run_script("validate_checkpoint_chain.py", path)
            self.assertEqual(result.returncode, 1)
            self.assertIn("cycle", result.stdout)

    def test_rework_attempt_requires_history(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as directory:
            data = self.complete_template()
            data["nodes"][0]["attempts"] = 2
            path = self.write_chain(Path(directory), data)
            result = run_script("validate_checkpoint_chain.py", path)
            self.assertEqual(result.returncode, 1)
            self.assertIn("require documented rework", result.stdout)


class ManifestTests(unittest.TestCase):
    def make_run(self, root):
        for name in (
            "evidence-ledger.json",
            "verification-report.json",
            "task-graph.json",
            "checkpoint-chain.json",
            "review-queue.json",
            "run-manifest.json",
        ):
            shutil.copyfile(TEMPLATES / name, root / name)
        chain = load_json(root / "checkpoint-chain.json")
        chain["status"] = "completed"
        chain["final_checkpoint"].update({"status": "passed", "attempts": 1, "evidence": "Final acceptance evidence"})
        write_json(root / "checkpoint-chain.json", chain)
        (root / "final_report.md").write_text("# Verified result\n", encoding="utf-8")
        return root / "run-manifest.json"

    def test_complete_run_is_valid(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as directory:
            manifest = self.make_run(Path(directory))
            result = run_script("check_run_manifest.py", manifest)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_incomplete_checkpoint_chain_prevents_completed_manifest(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as directory:
            root = Path(directory)
            manifest = self.make_run(root)
            chain = load_json(root / "checkpoint-chain.json")
            chain["status"] = "in_progress"
            chain["final_checkpoint"].update({"status": "pending", "attempts": 0, "evidence": ""})
            write_json(root / "checkpoint-chain.json", chain)
            result = run_script("check_run_manifest.py", manifest)
            self.assertEqual(result.returncode, 1)
            self.assertIn("not complete", result.stdout)

    def test_missing_required_artifact_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as directory:
            root = Path(directory)
            manifest = self.make_run(root)
            (root / "final_report.md").unlink()
            result = run_script("check_run_manifest.py", manifest)
            self.assertEqual(result.returncode, 1)
            self.assertIn("does not exist", result.stdout)

    def test_completed_cannot_hide_omissions(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as directory:
            root = Path(directory)
            manifest = self.make_run(root)
            data = load_json(manifest)
            data["omissions"] = [{"artifact": "optional.csv", "reason": "Not run"}]
            write_json(manifest, data)
            result = run_script("check_run_manifest.py", manifest)
            self.assertEqual(result.returncode, 1)
            self.assertIn("cannot be used", result.stdout)

    def test_completed_with_omissions_requires_explanation(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as directory:
            root = Path(directory)
            manifest = self.make_run(root)
            data = load_json(manifest)
            data["status"] = "completed_with_omissions"
            write_json(manifest, data)
            result = run_script("check_run_manifest.py", manifest)
            self.assertEqual(result.returncode, 1)
            self.assertIn("requires at least one", result.stdout)

    def test_artifact_path_traversal_is_rejected(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as directory:
            root = Path(directory)
            manifest = self.make_run(root)
            data = load_json(manifest)
            data["artifacts"][0]["path"] = "../final_report.md"
            write_json(manifest, data)
            result = run_script("check_run_manifest.py", manifest)
            self.assertEqual(result.returncode, 1)
            self.assertIn("safe relative", result.stdout)

    def test_failed_verification_cannot_be_completed(self):
        with tempfile.TemporaryDirectory(dir=TEMP_ROOT) as directory:
            root = Path(directory)
            manifest = self.make_run(root)
            verification = load_json(root / "verification-report.json")
            verification["overall_status"] = "failed"
            write_json(root / "verification-report.json", verification)
            result = run_script("check_run_manifest.py", manifest)
            self.assertEqual(result.returncode, 1)
            self.assertIn("overall_status", result.stdout)


if __name__ == "__main__":
    unittest.main()
