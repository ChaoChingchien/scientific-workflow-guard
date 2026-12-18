import json
import sys
import unittest

from channel_adapter import ChannelRegistry, CommandAgentChannel
from dag_scheduler import DAGScheduler, TaskNode
from validators import SchemaCheckpointValidator


def node(checkpoints=None):
    return TaskNode(
        id="node-a",
        goal="Produce a small JSON result",
        depends_on=[],
        route_requirements={
            "prompt": "please produce JSON",
            "estimated_input_tokens": 100,
            "estimated_output_tokens": 20,
            "capabilities": ["text"],
            "min_quality": 0.1,
        },
        checkpoints=list(checkpoints or ["schema"]),
    )


def python_command(code):
    return [sys.executable, "-c", code]


class CommandChannelTests(unittest.TestCase):
    def test_stdin_prompt_is_echoed_as_pending_review_content(self):
        channel = CommandAgentChannel(
            "local-cli",
            python_command("import sys; print('echo:' + sys.stdin.read())"),
        )
        result = channel.generate(node())
        self.assertEqual(result["status"], "pending_review")
        self.assertEqual(result["channel"], "local-cli")
        self.assertEqual(result["content"], "echo:please produce JSON")
        self.assertEqual(result["checkpoints"], {"schema": "pending"})
        self.assertIsNone(result["actual_cost"])
        self.assertEqual(result["cost_status"], "unmetered")

    def test_json_stdout_without_envelope_is_preserved_as_content(self):
        channel = CommandAgentChannel(
            "local-cli",
            python_command("print('{\"goal\": \"test\"}')"),
        )
        result = channel.generate(node())
        self.assertEqual(result["status"], "pending_review")
        self.assertEqual(result["content"], '{"goal": "test"}')
        self.assertEqual(result["checkpoints"], {"schema": "pending"})

    def test_content_envelope_records_usage_and_reported_cost(self):
        payload = {"content": "done", "usage": {"input_tokens": 10, "output_tokens": 5}, "actual_cost": 0.25}
        channel = CommandAgentChannel(
            "local-cli",
            python_command("print(" + repr(json.dumps(payload)) + ")"),
        )
        result = channel.generate(node())
        self.assertEqual(result["status"], "pending_review")
        self.assertEqual(result["content"], "done")
        self.assertEqual(result["usage"], {"input_tokens": 10, "output_tokens": 5})
        self.assertEqual(result["actual_cost"], 0.25)
        self.assertEqual(result["cost_status"], "reported")

    def test_empty_output_is_content_failure(self):
        channel = CommandAgentChannel("local-cli", python_command("print('   ')"))
        result = channel.generate(node())
        self.assertEqual(result["status"], "content_failure")
        self.assertEqual(result["error"]["error_type"], "empty_content")
        self.assertEqual(result["checkpoints"], {"schema": "pending"})

    def test_nonzero_exit_is_transport_failure(self):
        channel = CommandAgentChannel(
            "local-cli",
            python_command("import sys; print('boom', file=sys.stderr); sys.exit(3)"),
        )
        result = channel.generate(node())
        self.assertEqual(result["status"], "transport_failure")
        self.assertEqual(result["error"]["status"], "command_failed")
        self.assertIn("boom", result["error"]["message"])
        self.assertIn("3", result["error"]["message"])

    def test_timeout_is_transport_failure(self):
        channel = CommandAgentChannel(
            "local-cli",
            python_command("import time; time.sleep(2)"),
            timeout_seconds=0.2,
        )
        result = channel.generate(node())
        self.assertEqual(result["status"], "transport_failure")
        self.assertEqual(result["error"]["status"], "timeout")

    def test_missing_command_reports_unconfigured_health_and_unavailable_error(self):
        channel = CommandAgentChannel("missing-cli", ["definitely-not-a-real-command-xyz"])
        self.assertEqual(channel.health()["status"], "unconfigured")
        result = channel.generate(node())
        self.assertEqual(result["status"], "transport_failure")
        self.assertEqual(result["error"]["status"], "command_unavailable")

    def test_prompt_can_be_appended_as_argument(self):
        channel = CommandAgentChannel(
            "arg-cli",
            python_command("import sys; print(sys.argv[1])"),
            prompt_via="argument",
        )
        result = channel.generate(node())
        self.assertEqual(result["content"], "please produce JSON")

    def test_command_channel_integrates_with_scheduler_validator(self):
        channel = CommandAgentChannel(
            "local-cli",
            python_command("print('{\"goal\": \"test\"}')"),
        )
        scheduler = DAGScheduler(
            [node(["schema"])],
            [channel],
            validators={"schema": SchemaCheckpointValidator(["goal"])},
        )
        snapshot = scheduler.run()
        self.assertEqual(snapshot["status"], "completed")
        self.assertEqual(snapshot["nodes"][0]["status"], "passed")
        self.assertEqual(snapshot["nodes"][0]["checkpoints"], {"schema": "passed"})
        self.assertEqual(snapshot["nodes"][0]["attempts"], 1)

    def test_registry_builds_command_channels_and_rejects_incomplete_config(self):
        config = {
            "channels": [
                {
                    "kind": "command",
                    "id": "local-cli",
                    "command": python_command("print('ok')"),
                    "capabilities": ["text"],
                    "timeout_seconds": 30,
                }
            ]
        }
        channels = ChannelRegistry.from_config(config)
        self.assertEqual(len(channels), 1)
        self.assertIsInstance(channels[0], CommandAgentChannel)
        self.assertEqual(channels[0].id, "local-cli")
        self.assertEqual(channels[0].health()["status"], "configured")
        with self.assertRaises(ValueError):
            ChannelRegistry.from_config({"channels": [{"kind": "command", "id": "no-command"}]})
        with self.assertRaises(ValueError):
            ChannelRegistry.from_config({"channels": [{"kind": "unknown-kind", "id": "x"}]})


if __name__ == "__main__":
    unittest.main()
