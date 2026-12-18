import csv
import json
import tempfile
import unittest
from pathlib import Path

from channel_adapter import ArtifactStore
from dag_scheduler import ChannelProfile, DAGScheduler, TaskNode
from persistence import StateStore
from validators import CallableCheckpointValidator, HumanCheckpointValidator, SchemaCheckpointValidator, outcome


def node(content=""):
    return TaskNode(
        id="node-a",
        goal="test",
        depends_on=[],
        route_requirements={
            "estimated_input_tokens": 1000,
            "estimated_output_tokens": 100,
            "capabilities": ["text"],
            "min_quality": 0.5,
            "preferred_channels": ["pending"],
        },
        checkpoints=["schema", "evidence"],
    )


class PendingChannel:
    id = "pending"
    capabilities = {"text"}
    quality_score = 0.8
    input_price = 1
    output_price = 2
    tokens_per_second = 1000
    base_latency_seconds = 0

    def __init__(self, content):
        self.content = content

    def generate(self, current_node):
        return {
            "status": "pending_review",
            "channel": self.id,
            "content": self.content,
            "usage": {},
            "actual_cost": 0,
            "checkpoints": {checkpoint: "pending" for checkpoint in current_node.checkpoints},
        }


class CheckpointValidatorTests(unittest.TestCase):
    def test_null_error_does_not_interrupt_failed_validation(self):
        class NullErrorChannel(PendingChannel):
            def generate(self, current_node):
                result = super().generate(current_node)
                result["error"] = None
                return result

        current = node()
        validators = {"schema": SchemaCheckpointValidator(["goal"])}
        snapshot = DAGScheduler([current], [NullErrorChannel("{}")], validators=validators, max_attempts=1).run()
        self.assertEqual(snapshot["status"], "blocked")
        self.assertIn("schema", current.rework_context["failed_checkpoints"])
        self.assertEqual(current.rework_context["rework_targets"], [current.id])

    def test_pending_review_requires_validators_for_every_required_check(self):
        class SelfReportingChannel(PendingChannel):
            def generate(self, current_node):
                result = super().generate(current_node)
                result["checkpoints"]["evidence"] = "passed"
                return result

        validators = {"schema": SchemaCheckpointValidator(["goal"])}
        snapshot = DAGScheduler([node()], [SelfReportingChannel('{"goal":"test"}')], validators=validators).run()
        self.assertEqual(snapshot["nodes"][0]["status"], "waiting_review")

    def test_general_csv_workflow_reworks_verifies_and_resumes(self):
        """Scripted local channel exercises files and gates, without an LLM."""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "orders.csv"
            source.write_text("id,amount_cents\na,1020\nb,2030\nc,500\n", encoding="utf-8")
            summary_path = root / "summary.json"
            report_path = root / "report.txt"

            class LocalFileChannel(PendingChannel):
                def __init__(self):
                    self.calls = []

                def generate(self, current_node):
                    self.calls.append(current_node.id)
                    if current_node.id == "summarize":
                        with source.open(encoding="utf-8", newline="") as handle:
                            rows = list(csv.DictReader(handle))
                        data = {"ids": [row["id"] for row in rows], "total_cents": sum(int(row["amount_cents"]) for row in rows)}
                        if current_node.attempts == 1:
                            data = {"ids": ["a", "b"], "total_cents": 3000}
                        else:
                            if "csv_matches" not in current_node.route_requirements["prompt"]:
                                raise AssertionError("Missing failed check in repair prompt")
                            if '"total_cents": 3000' not in current_node.route_requirements["prompt"]:
                                raise AssertionError("Missing prior output in repair prompt")
                        content = json.dumps(data)
                        summary_path.write_text(content, encoding="utf-8")
                    else:
                        data = json.loads(summary_path.read_text(encoding="utf-8"))
                        content = "3 orders, total " + str(data["total_cents"]) + " cents"
                        report_path.write_text(content, encoding="utf-8")
                    return {"status": "pending_review", "channel": self.id, "content": content, "error": None}

            def verify_csv(result, current_node):
                with source.open(encoding="utf-8", newline="") as handle:
                    rows = list(csv.DictReader(handle))
                data = json.loads(summary_path.read_text(encoding="utf-8"))
                expected_ids = [row["id"] for row in rows]
                expected_total = sum(int(row["amount_cents"]) for row in rows)
                passed = data == {"ids": expected_ids, "total_cents": expected_total}
                return outcome("passed" if passed else "failed", "Expected all 3 order IDs and total 3550 cents", current_node.id)

            def verify_report(result, current_node):
                content = report_path.read_text(encoding="utf-8")
                return outcome("passed" if content == "3 orders, total 3550 cents" else "failed", "Read back report.txt", current_node.id)

            def make_nodes():
                requirements = {"estimated_input_tokens": 100, "estimated_output_tokens": 100, "prompt": "Process the supplied orders"}
                return [
                    TaskNode("summarize", "Summarize all orders", [], dict(requirements), ["csv_matches"]),
                    TaskNode("report", "Write the verified summary", ["summarize"], dict(requirements), ["report_matches"]),
                ]

            validators = {"csv_matches": verify_csv, "report_matches": verify_report}
            state_store = StateStore(root / "state", {"goal": "Order summary"}, {"report": ["summarize"]})
            channel = LocalFileChannel()
            snapshot = DAGScheduler(make_nodes(), [channel], max_workers=1, validators=validators, state_store=state_store).run()
            self.assertEqual(snapshot["status"], "completed")
            self.assertEqual(channel.calls, ["summarize", "summarize", "report"])
            history = snapshot["nodes"][0]["attempt_history"]
            self.assertEqual([item["checkpoints"]["csv_matches"] for item in history], ["failed", "passed"])
            self.assertEqual(history[1]["rework_context"]["rework_targets"], ["summarize"])
            self.assertEqual(json.loads(summary_path.read_text(encoding="utf-8"))["total_cents"], 3550)
            self.assertEqual(state_store.latest()["state"]["nodes"][0]["attempt_history"], history)

            saved_states = [json.loads(path.read_text(encoding="utf-8")) for path in sorted(state_store.checkpoint_dir.glob("*.json"))]
            intermediate = next(saved for saved in saved_states if saved["state"]["nodes"][0]["status"] == "passed" and saved["state"]["nodes"][1]["status"] == "pending")
            resumed_channel = LocalFileChannel()
            resumed = DAGScheduler(make_nodes(), [resumed_channel], validators=validators).restore(intermediate).run()
            self.assertEqual(resumed["status"], "completed")
            self.assertEqual(resumed_channel.calls, ["report"])
            self.assertEqual(resumed["nodes"][0]["attempt_history"], history)

            completed_channel = LocalFileChannel()
            restored = DAGScheduler(make_nodes(), [completed_channel], validators=validators).restore(state_store.latest()).run()
            self.assertEqual(restored["status"], "completed")
            self.assertEqual(completed_channel.calls, [])

    def test_pending_result_passes_only_after_all_validators_pass(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ArtifactStore(directory)
            validators = {
                "schema": SchemaCheckpointValidator(["goal"]),
                "evidence": HumanCheckpointValidator(approved=True, evidence="reviewer accepted evidence"),
            }
            current = node()
            snapshot = DAGScheduler([current], [PendingChannel("{\"goal\":\"test\"}")], validators=validators, artifact_store=store).run()
            self.assertEqual(snapshot["status"], "completed")
            self.assertEqual(snapshot["nodes"][0]["status"], "passed")
            artifact = Path(directory) / snapshot["nodes"][0]["artifact"]
            saved = json.loads(artifact.read_text(encoding="utf-8"))
            self.assertEqual(len(saved["validation_records"]), 2)
            self.assertEqual(saved["validation_records"][1]["evidence"], "reviewer accepted evidence")

    def test_failed_validator_triggers_bounded_rework(self):
        validators = {
            "schema": SchemaCheckpointValidator(["goal"]),
            "evidence": CallableCheckpointValidator(lambda result, current: outcome("passed", "evidence accepted")),
        }
        snapshot = DAGScheduler([node()], [PendingChannel("{}")], validators=validators, max_attempts=3).run()
        self.assertEqual(snapshot["status"], "blocked")
        self.assertEqual(snapshot["nodes"][0]["attempts"], 3)
        self.assertIn("checkpoint_failed:schema", snapshot["nodes"][0]["errors"])

    def test_human_review_remains_pending(self):
        validators = {
            "schema": SchemaCheckpointValidator(["goal"]),
            "evidence": HumanCheckpointValidator(approved=False),
        }
        snapshot = DAGScheduler([node()], [PendingChannel("{\"goal\":\"test\"}")], validators=validators).run()
        self.assertEqual(snapshot["status"], "blocked")
        self.assertEqual(snapshot["nodes"][0]["status"], "waiting_review")

    def test_validator_exception_becomes_reviewable_failure(self):
        def broken_validator(result, current):
            raise RuntimeError("test validator failure")

        validators = {
            "schema": broken_validator,
            "evidence": CallableCheckpointValidator(lambda result, current: True),
        }
        snapshot = DAGScheduler([node()], [PendingChannel("{\"goal\":\"test\"}")], validators=validators, max_attempts=2).run()
        self.assertEqual(snapshot["status"], "blocked")
        self.assertEqual(snapshot["nodes"][0]["attempts"], 2)

    def test_failed_content_can_pass_after_targeted_rework(self):
        current = node()
        channel = ChannelProfile(
            id="pending",
            capabilities={"text"},
            quality_score=0.8,
            input_price=1,
            output_price=2,
            tokens_per_second=1000,
            base_latency_seconds=0,
            failure_sequence=["content"],
        )
        validators = {"schema": CallableCheckpointValidator(lambda result, current_node: True)}
        snapshot = DAGScheduler([current], [channel], validators=validators).run()
        self.assertEqual(snapshot["status"], "completed")
        self.assertEqual(snapshot["nodes"][0]["attempts"], 2)


if __name__ == "__main__":
    unittest.main()
