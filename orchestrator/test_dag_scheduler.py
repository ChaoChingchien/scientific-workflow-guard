import json
import tempfile
import unittest
from pathlib import Path

from channel_adapter import ArtifactStore, OpenAICompatibleAdapter
from dag_scheduler import ChannelProfile, DAGScheduler, TaskNode


def requirements(capabilities=None, preferred=None, min_quality=0.0):
    return {
        "estimated_input_tokens": 1000,
        "estimated_output_tokens": 100,
        "capabilities": capabilities or ["text"],
        "preferred_channels": preferred or [],
        "min_quality": min_quality,
    }


def node(node_id, depends=None, requirements=None):
    return TaskNode(
        id=node_id,
        goal=node_id,
        depends_on=depends or [],
        route_requirements=requirements or requirements_for_test(),
        checkpoints=["schema", "evidence"],
    )


def requirements_for_test(preferred=None):
    return requirements(preferred=preferred)


def channel(channel_id, failures=None, max_concurrency=1, quality=0.8, input_price=1, output_price=2):
    return ChannelProfile(
        id=channel_id,
        capabilities={"text"},
        quality_score=quality,
        input_price=input_price,
        output_price=output_price,
        tokens_per_second=1000,
        base_latency_seconds=0.02,
        max_concurrency=max_concurrency,
        failure_sequence=failures or [],
    )


class DAGSchedulerTests(unittest.TestCase):
    def test_nodes_without_required_checkpoints_are_rejected_before_execution(self):
        channel_instance = channel("channel")
        task_node = node("A", requirements=requirements_for_test(["channel"]))
        task_node.checkpoints = []

        with self.assertRaisesRegex(ValueError, "at least one required checkpoint"):
            DAGScheduler([task_node], [channel_instance])

        self.assertEqual(channel_instance.calls, 0)

    def test_duplicate_node_ids_are_rejected(self):
        first = node("duplicate")
        second = node("duplicate")
        with self.assertRaisesRegex(ValueError, "identifiers must be unique"):
            DAGScheduler([first, second], [channel("test")])

    def test_unknown_dependency_is_rejected(self):
        downstream = node("downstream", depends=["missing"])
        with self.assertRaisesRegex(ValueError, "Unknown task dependencies"):
            DAGScheduler([downstream], [channel("test")])

    def test_dependency_cycle_is_rejected(self):
        first = node("first", depends=["second"])
        second = node("second", depends=["first"])
        with self.assertRaisesRegex(ValueError, "contain a cycle"):
            DAGScheduler([first, second], [channel("test")])

    def test_independent_nodes_run_concurrently_and_join_at_final_node(self):
        cheap = channel("cheap", max_concurrency=2)
        strong = channel("strong", max_concurrency=2, quality=0.95, input_price=10, output_price=20)
        nodes = [
            node("A", requirements=requirements_for_test(["cheap"])),
            node("B", depends=[], requirements=requirements_for_test(["cheap"])),
            node("C", depends=["A", "B"], requirements=requirements_for_test(["strong"])),
        ]
        snapshot = DAGScheduler(nodes, [cheap, strong], max_workers=2).run()
        self.assertEqual(snapshot["status"], "completed")
        self.assertGreaterEqual(snapshot["max_observed_parallel"], 2)
        self.assertEqual(snapshot["total_cost"], 0.0144)

    def test_missing_required_checkpoint_triggers_targeted_rework(self):
        class OmitThenReturnCheckpointChannel:
            id = "omit-then-return"
            capabilities = {"text"}
            quality_score = 0.8
            input_price = 1
            output_price = 2
            tokens_per_second = 1000
            base_latency_seconds = 0

            def __init__(self):
                self.prompts = []

            def generate(self, task_node):
                self.prompts.append(task_node.route_requirements["prompt"])
                checkpoints = {"schema": "passed"}
                if len(self.prompts) > 1:
                    checkpoints["evidence"] = "passed"
                return {
                    "status": "passed",
                    "channel": self.id,
                    "content": "repaired output",
                    "usage": {},
                    "actual_cost": 0,
                    "checkpoints": checkpoints,
                }

        task_node = node("A", requirements=requirements_for_test(["omit-then-return"]))
        task_node.route_requirements["prompt"] = "Original task prompt"
        repair_channel = OmitThenReturnCheckpointChannel()
        snapshot = DAGScheduler([task_node], [repair_channel], max_attempts=3).run()

        self.assertEqual(snapshot["status"], "completed")
        self.assertEqual(task_node.attempts, 2)
        self.assertIn("Original task prompt", repair_channel.prompts[1])
        self.assertIn("evidence", repair_channel.prompts[1])
        self.assertIn("previous output", repair_channel.prompts[1].lower())

    def test_pending_required_checkpoint_remains_waiting_review(self):
        class PendingCheckpointChannel:
            id = "pending-check"
            capabilities = {"text"}
            quality_score = 0.8
            input_price = 1
            output_price = 2
            tokens_per_second = 1000
            base_latency_seconds = 0

            def generate(self, task_node):
                return {
                    "status": "passed",
                    "content": "output awaiting evidence review",
                    "checkpoints": {"schema": "passed", "evidence": "pending"},
                }

        snapshot = DAGScheduler(
            [node("A", requirements=requirements_for_test(["pending-check"]))],
            [PendingCheckpointChannel()],
        ).run()

        self.assertEqual(snapshot["status"], "blocked")
        self.assertEqual(snapshot["nodes"][0]["status"], "waiting_review")

    def test_pending_review_status_cannot_complete_when_checkpoints_are_marked_passed(self):
        class AwaitingReviewChannel:
            id = "awaiting-review"
            capabilities = {"text"}
            quality_score = 0.8
            input_price = 1
            output_price = 2
            tokens_per_second = 1000
            base_latency_seconds = 0

            def generate(self, task_node):
                return {
                    "status": "pending_review",
                    "content": "ready for human decision",
                    "checkpoints": {checkpoint: "passed" for checkpoint in task_node.checkpoints},
                }

        snapshot = DAGScheduler(
            [node("A", requirements=requirements_for_test(["awaiting-review"]))],
            [AwaitingReviewChannel()],
        ).run()

        self.assertEqual(snapshot["status"], "blocked")
        self.assertEqual(snapshot["nodes"][0]["status"], "waiting_review")

    def test_checkpoint_failure_overrides_channel_pass_claim(self):
        class FailingCheckpointChannel:
            id = "checkpoint-failure"
            capabilities = {"text"}
            quality_score = 0.8
            input_price = 1
            output_price = 2
            tokens_per_second = 1000
            base_latency_seconds = 0

            def generate(self, task_node):
                return {
                    "status": "passed",
                    "content": "output with failed validation",
                    "checkpoints": {"schema": "passed", "evidence": "failed"},
                }

        snapshot = DAGScheduler(
            [node("A", requirements=requirements_for_test(["checkpoint-failure"]))],
            [FailingCheckpointChannel()],
            max_attempts=1,
        ).run()

        self.assertEqual(snapshot["status"], "blocked")
        self.assertEqual(snapshot["nodes"][0]["status"], "blocked")
        self.assertIn("checkpoint_failure", snapshot["nodes"][0]["errors"])

    def test_failed_validator_overrides_pending_channel_status(self):
        from validators import CallableCheckpointValidator

        class PendingContentChannel:
            id = "pending-content"
            capabilities = {"text"}
            quality_score = 0.8
            input_price = 1
            output_price = 2
            tokens_per_second = 1000
            base_latency_seconds = 0

            def generate(self, task_node):
                return {
                    "status": "pending_review",
                    "content": "validator rejects this result",
                    "checkpoints": {"schema": "pending", "evidence": "pending"},
                }

        validators = {
            "schema": CallableCheckpointValidator(lambda result, current: True),
            "evidence": CallableCheckpointValidator(lambda result, current: False),
        }
        snapshot = DAGScheduler(
            [node("A", requirements=requirements_for_test(["pending-content"]))],
            [PendingContentChannel()],
            validators=validators,
            max_attempts=1,
        ).run()

        self.assertEqual(snapshot["status"], "blocked")
        self.assertEqual(snapshot["nodes"][0]["status"], "blocked")
        self.assertIn("checkpoint_failure", snapshot["nodes"][0]["errors"])

    def test_identical_checkpoint_failures_trigger_replanning_limit(self):
        failing = channel("unchanged", failures=["content"] * 6)
        task_node = node("A", requirements=requirements_for_test(["unchanged"]))
        task_node.route_requirements["max_consecutive_no_improvement"] = 2

        snapshot = DAGScheduler([task_node], [failing], max_attempts=6).run()

        self.assertEqual(snapshot["status"], "blocked")
        self.assertEqual(snapshot["nodes"][0]["attempts"], 3)
        self.assertIn("no_improvement_threshold_reached", snapshot["nodes"][0]["errors"])

    def test_transport_failure_uses_fallback_and_counts_failed_call_cost(self):
        cheap = channel("cheap", failures=["transport"])
        strong = channel("strong", quality=0.95, input_price=10, output_price=20)
        nodes = [
            node("A", requirements=requirements_for_test(["cheap", "strong"])),
            node("B", depends=["A"], requirements=requirements_for_test(["cheap"])),
        ]
        snapshot = DAGScheduler(nodes, [cheap, strong], max_workers=2).run()
        self.assertEqual(snapshot["status"], "completed")
        node_a = next(item for item in snapshot["nodes"] if item["id"] == "A")
        self.assertEqual(node_a["attempts"], 1)
        self.assertEqual(node_a["assigned_channels"], ["cheap", "strong"])
        self.assertEqual(snapshot["total_cost"], 0.0144)

    def test_channel_exception_retries_node_without_crashing_scheduler(self):
        class RaisingChannel:
            id = "raising"
            capabilities = {"text"}
            quality_score = 0.8
            input_price = 1
            output_price = 2
            tokens_per_second = 1000
            base_latency_seconds = 0

            def __init__(self):
                self.calls = 0

            def generate(self, task_node):
                self.calls += 1
                if self.calls == 1:
                    raise RuntimeError("temporary channel failure")
                return {
                    "status": "passed",
                    "channel": self.id,
                    "content": "recovered",
                    "usage": {},
                    "actual_cost": 0,
                    "checkpoints": {checkpoint: "passed" for checkpoint in task_node.checkpoints},
                }

        raising = RaisingChannel()
        snapshot = DAGScheduler(
            [node("A", requirements=requirements_for_test(["raising"]))],
            [raising],
            max_attempts=2,
        ).run()

        self.assertEqual(snapshot["status"], "completed")
        self.assertEqual(snapshot["nodes"][0]["attempts"], 2)
        self.assertIn("transport_failure", snapshot["nodes"][0]["errors"])

    def test_invalid_channel_response_retries_node_without_crashing_scheduler(self):
        class InvalidThenValidChannel:
            id = "invalid-then-valid"
            capabilities = {"text"}
            quality_score = 0.8
            input_price = 1
            output_price = 2
            tokens_per_second = 1000
            base_latency_seconds = 0

            def __init__(self):
                self.calls = 0

            def generate(self, task_node):
                self.calls += 1
                if self.calls == 1:
                    return None
                return {
                    "status": "passed",
                    "channel": self.id,
                    "content": "recovered",
                    "usage": {},
                    "actual_cost": 0,
                    "checkpoints": {checkpoint: "passed" for checkpoint in task_node.checkpoints},
                }

        snapshot = DAGScheduler(
            [node("A", requirements=requirements_for_test(["invalid-then-valid"]))],
            [InvalidThenValidChannel()],
            max_attempts=2,
        ).run()

        self.assertEqual(snapshot["status"], "completed")
        self.assertEqual(snapshot["nodes"][0]["attempts"], 2)
        self.assertIn("transport_failure", snapshot["nodes"][0]["errors"])

    def test_channel_exception_uses_next_eligible_channel(self):
        class RaisingChannel:
            id = "raising"
            capabilities = {"text"}
            quality_score = 0.8
            input_price = 1
            output_price = 2
            tokens_per_second = 1000
            base_latency_seconds = 0

            def generate(self, task_node):
                raise RuntimeError("temporary channel failure")

        fallback = channel("fallback", quality=0.9)
        snapshot = DAGScheduler(
            [node("A", requirements=requirements_for_test(["raising", "fallback"]))],
            [RaisingChannel(), fallback],
        ).run()

        self.assertEqual(snapshot["status"], "completed")
        self.assertEqual(snapshot["nodes"][0]["assigned_channels"], ["raising", "fallback"])
        self.assertEqual(snapshot["nodes"][0]["attempts"], 1)
        self.assertEqual(fallback.calls, 1)
        self.assertEqual(len(snapshot["nodes"][0]["attempt_history"]), 2)
        self.assertEqual(snapshot["nodes"][0]["attempt_history"][0]["status"], "transport_failure")
        self.assertEqual(snapshot["nodes"][0]["attempt_history"][1]["channel"], "fallback")

    def test_auth_failure_from_channel_exception_is_not_retried(self):
        class UnauthorizedChannel:
            id = "unauthorized"
            capabilities = {"text"}
            quality_score = 0.8
            input_price = 1
            output_price = 2
            tokens_per_second = 1000
            base_latency_seconds = 0

            def __init__(self):
                self.calls = 0

            def generate(self, task_node):
                self.calls += 1
                raise RuntimeError("credential rejected")

            def normalize_error(self, error):
                return {"status": "auth_failure", "message": str(error)}

        unauthorized = UnauthorizedChannel()
        fallback = channel("fallback", quality=0.9)
        snapshot = DAGScheduler(
            [node("A", requirements=requirements_for_test(["unauthorized", "fallback"]))],
            [unauthorized, fallback],
        ).run()

        self.assertEqual(snapshot["status"], "blocked")
        self.assertEqual(unauthorized.calls, 1)
        self.assertEqual(fallback.calls, 0)
        self.assertEqual(snapshot["nodes"][0]["errors"], ["auth_failure"])
        self.assertEqual(len(snapshot["nodes"][0]["attempt_history"]), 1)
        self.assertEqual(snapshot["nodes"][0]["attempt_history"][0]["status"], "transport_failure")

    def test_repeated_content_failure_blocks_only_affected_branch(self):
        failing = channel("failing", failures=["content", "content", "content"])
        healthy = channel("healthy")
        nodes = [
            node("A", requirements=requirements_for_test(["failing"])),
            node("B", requirements=requirements_for_test(["healthy"])),
            node("C", depends=["A"], requirements=requirements_for_test(["healthy"])),
            node("D", depends=["B"], requirements=requirements_for_test(["healthy"])),
        ]
        snapshot = DAGScheduler(nodes, [failing, healthy], max_workers=2, max_attempts=3).run()
        self.assertEqual(snapshot["status"], "blocked")
        statuses = {item["id"]: item["status"] for item in snapshot["nodes"]}
        self.assertEqual(statuses["A"], "blocked")
        self.assertEqual(statuses["B"], "passed")
        self.assertEqual(statuses["D"], "passed")
        self.assertEqual(statuses["C"], "pending")
        self.assertEqual(next(item for item in snapshot["nodes"] if item["id"] == "A")["attempts"], 3)

    def test_channel_concurrency_limit_is_enforced(self):
        limited = channel("limited", max_concurrency=1)
        nodes = [
            node("A", requirements=requirements_for_test(["limited"])),
            node("B", requirements=requirements_for_test(["limited"])),
        ]
        snapshot = DAGScheduler(nodes, [limited], max_workers=2).run()
        self.assertEqual(snapshot["status"], "completed")
        self.assertEqual(limited.max_observed_active, 1)

    def test_no_eligible_channel_is_blocked_not_completed(self):
        text_only = channel("text-only")
        nodes = [node("A", requirements=requirements(capabilities=["vision"]))]
        snapshot = DAGScheduler(nodes, [text_only]).run()
        self.assertEqual(snapshot["status"], "blocked")
        self.assertIn("no_eligible_channel", snapshot["nodes"][0]["errors"])

    def test_artifacts_are_isolated_and_written_atomically(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ArtifactStore(directory)
            cheap = channel("cheap")
            nodes = [
                node("A", requirements=requirements_for_test(["cheap"])),
                node("B", requirements=requirements_for_test(["cheap"])),
            ]
            snapshot = DAGScheduler(nodes, [cheap], artifact_store=store).run()
            self.assertEqual(snapshot["status"], "completed")
            artifacts = [item["artifact"] for item in snapshot["nodes"]]
            self.assertEqual(len(set(artifacts)), 2)
            for relative in artifacts:
                path = Path(directory) / relative
                self.assertTrue(path.is_file())
                self.assertIn("checkpoints", json.loads(path.read_text(encoding="utf-8")))
            self.assertFalse(list(Path(directory).glob("*.tmp")))

    def test_pending_review_does_not_count_as_completed(self):
        class PendingChannel:
            id = "pending"
            capabilities = {"text"}
            quality_score = 0.8
            input_price = 1
            output_price = 2
            tokens_per_second = 1000
            base_latency_seconds = 0

            def generate(self, node):
                return {
                    "status": "pending_review",
                    "channel": self.id,
                    "content": "needs review",
                    "usage": {},
                    "actual_cost": 0,
                    "checkpoints": {checkpoint: "pending" for checkpoint in node.checkpoints},
                }

        snapshot = DAGScheduler([node("A", requirements=requirements_for_test(["pending"]))], [PendingChannel()]).run()
        self.assertEqual(snapshot["status"], "blocked")
        self.assertEqual(snapshot["nodes"][0]["status"], "waiting_review")

    def test_api_adapter_does_not_call_without_credentials(self):
        adapter = OpenAICompatibleAdapter({"model_id": "test-model", "pricing": {}}, api_key="")
        self.assertEqual(adapter.health()["status"], "unconfigured")
        self.assertEqual(adapter.generate(node("A"))["status"], "unconfigured")


if __name__ == "__main__":
    unittest.main()
