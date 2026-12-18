import json
import tempfile
import unittest
from pathlib import Path

from dag_scheduler import ChannelProfile, DAGScheduler, TaskNode
from persistence import PayloadMismatchError, StaleSnapshotError, StateStore


def requirements(preferred):
    return {
        "estimated_input_tokens": 1000,
        "estimated_output_tokens": 100,
        "capabilities": ["text"],
        "preferred_channels": preferred,
        "min_quality": 0.5,
    }


def node(node_id, dependencies=None, preferred=None):
    return TaskNode(
        id=node_id,
        goal=node_id,
        depends_on=dependencies or [],
        route_requirements=requirements(preferred or ["healthy"]),
        checkpoints=["schema", "evidence"],
    )


def channel(channel_id, failures=None):
    return ChannelProfile(
        id=channel_id,
        capabilities={"text"},
        quality_score=0.8,
        input_price=1,
        output_price=2,
        tokens_per_second=1000,
        base_latency_seconds=0.01,
        max_concurrency=2,
        failure_sequence=failures or [],
    )


class PersistenceTests(unittest.TestCase):
    def test_snapshot_history_and_stale_contract_detection(self):
        with tempfile.TemporaryDirectory() as directory:
            contract = {"goal": "test"}
            graph = {"nodes": []}
            store = StateStore(directory, contract, graph)
            first = store.save({"nodes": []})
            second = store.save({"nodes": []})
            self.assertEqual(first["revision"], 1)
            self.assertEqual(second["revision"], 2)
            self.assertTrue(store.latest())
            self.assertEqual(len(list((Path(directory) / "checkpoints").glob("*.json"))), 2)
            changed = StateStore(directory, {"goal": "changed"}, graph)
            with self.assertRaises(StaleSnapshotError):
                changed.latest()

    def test_snapshot_hash_tampering_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            store = StateStore(directory, {"goal": "test"}, {"nodes": []})
            store.save({"nodes": []})
            path = Path(directory) / "state_snapshot.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            data["state"]["nodes"].append({"id": "fake"})
            path.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(StaleSnapshotError):
                store.latest()

    def test_external_action_reuse_and_payload_mismatch(self):
        with tempfile.TemporaryDirectory() as directory:
            store = StateStore(directory, {}, {})
            payload = {"action": "send", "target": "example"}
            self.assertEqual(store.external_action("key-1", payload)["decision"], "allow_once")
            self.assertEqual(store.external_action("key-1", payload)["decision"], "reconcile_before_retry")
            store.complete_external_action("key-1", payload, "succeeded", {"id": "receipt-1"})
            self.assertEqual(store.external_action("key-1", payload)["decision"], "reuse")
            with self.assertRaises(PayloadMismatchError):
                store.external_action("key-1", {"action": "send", "target": "changed"})

    def test_artifact_hash_change_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            artifact = root / "artifact.json"
            artifact.write_text('{"ok":true}', encoding="utf-8")
            store = StateStore(directory, {}, {})
            manifest = store.artifact_manifest([artifact])
            self.assertTrue(store.verify_artifacts(manifest))
            artifact.write_text('{"ok":false}', encoding="utf-8")
            with self.assertRaises(StaleSnapshotError):
                store.verify_artifacts(manifest)

    def test_dag_resume_does_not_repeat_passed_nodes(self):
        with tempfile.TemporaryDirectory() as directory:
            contract = {"goal": "resume-test"}
            graph = {"nodes": ["A", "B", "C"]}
            store = StateStore(directory, contract, graph)
            failing = channel("healthy", failures=["content"])
            healthy_b = channel("healthy-b")
            healthy_c = channel("healthy-c")
            first = DAGScheduler(
                [
                    node("A", preferred=["healthy"]),
                    node("B", preferred=["healthy-b"]),
                    node("C", dependencies=["A", "B"], preferred=["healthy-c"]),
                ],
                [failing, healthy_b, healthy_c],
                max_attempts=1,
                state_store=store,
            )
            interrupted = first.run()
            self.assertEqual(interrupted["status"], "blocked")
            self.assertTrue(store.latest())

            healthy_a = channel("healthy")
            resumed_b = channel("healthy-b")
            resumed_c = channel("healthy-c")
            resumed = DAGScheduler(
                [
                    node("A", preferred=["healthy"]),
                    node("B", preferred=["healthy-b"]),
                    node("C", dependencies=["A", "B"], preferred=["healthy-c"]),
                ],
                [healthy_a, resumed_b, resumed_c],
                state_store=store,
            )
            resumed.restore(store.latest())
            completed = resumed.run()
            self.assertEqual(completed["status"], "completed")
            first_node = next(item for item in completed["nodes"] if item["id"] == "A")
            self.assertEqual(len(first_node["attempt_history"]), 2)
            self.assertEqual(first_node["attempt_history"][0]["status"], "content_failure")
            self.assertEqual(first_node["attempt_history"][1]["status"], "passed")
            self.assertIn("schema", first_node["attempt_history"][1]["rework_context"]["failed_checkpoints"])
            self.assertEqual(healthy_a.calls, 1)
            self.assertEqual(resumed_b.calls, 0)
            self.assertEqual(resumed_c.calls, 1)
            self.assertGreaterEqual(store.latest()["revision"], 2)

    def test_resume_does_not_repeat_node_blocked_for_replanning(self):
        with tempfile.TemporaryDirectory() as directory:
            contract = {"goal": "replan-required"}
            graph = {"nodes": ["A"]}
            store = StateStore(directory, contract, graph)
            stuck = node("A", preferred=["stuck"])
            stuck.route_requirements["max_consecutive_no_improvement"] = 1
            first = DAGScheduler(
                [stuck],
                [channel("stuck", failures=["content", "content"])],
                max_attempts=5,
                state_store=store,
            )
            blocked = first.run()
            self.assertEqual(blocked["nodes"][0]["status"], "blocked")
            self.assertTrue(blocked["nodes"][0]["replan_required"])

            replacement = channel("stuck")
            resumed = DAGScheduler([node("A", preferred=["stuck"])], [replacement], state_store=store)
            resumed.restore(store.latest())
            snapshot = resumed.run()

            self.assertEqual(snapshot["nodes"][0]["status"], "blocked")
            self.assertTrue(snapshot["nodes"][0]["replan_required"])
            self.assertEqual(replacement.calls, 0)

    def test_resume_does_not_retry_terminal_auth_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            contract = {"goal": "auth-blocked"}
            graph = {"nodes": ["A"]}
            store = StateStore(directory, contract, graph)

            class UnauthorizedChannel:
                id = "unauthorized"
                capabilities = {"text"}
                quality_score = 0.8
                input_price = 1
                output_price = 2
                tokens_per_second = 1000
                base_latency_seconds = 0

                def generate(self, task_node):
                    return {"status": "auth_failure", "checkpoints": {}}

            first = DAGScheduler([node("A")], [UnauthorizedChannel()], state_store=store)
            blocked = first.run()
            self.assertEqual(blocked["nodes"][0]["status"], "blocked")
            self.assertTrue(blocked["nodes"][0]["replan_required"])

            replacement = channel("healthy")
            resumed = DAGScheduler([node("A")], [replacement], state_store=store)
            resumed.restore(store.latest())
            snapshot = resumed.run()

            self.assertEqual(snapshot["status"], "blocked")
            self.assertEqual(snapshot["nodes"][0]["status"], "blocked")
            self.assertEqual(replacement.calls, 0)


if __name__ == "__main__":
    unittest.main()
