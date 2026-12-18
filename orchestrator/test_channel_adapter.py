import io
import json
import os
import tempfile
import threading
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from channel_adapter import ChannelRegistry, ConfigurableOpenAIChannel, OpenAICompatibleAdapter
from dag_scheduler import DAGScheduler, TaskNode


def profile(cached_price=0.8):
    return {
        "model_id": "example-model",
        "capabilities": ["text"],
        "quality_score": 0.8,
        "tokens_per_second": 1000,
        "pricing": {"cached_input": cached_price, "uncached_input": 4, "output": 16},
    }


def task_node():
    return TaskNode(
        id="node-a",
        goal="Return a small JSON task table",
        depends_on=[],
        route_requirements={
            "prompt": "Return JSON",
            "estimated_input_tokens": 1000,
            "estimated_output_tokens": 100,
            "capabilities": ["text"],
            "min_quality": 0.5,
        },
        checkpoints=["schema", "evidence"],
    )


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        self.server.last_request = json.loads(self.rfile.read(length).decode("utf-8"))
        status = self.server.status
        if status == 200:
            payload = {
                "id": "local-response",
                "model": "example-model",
                "choices": [{
                    "finish_reason": self.server.finish_reason,
                    "message": {"content": self.server.content, "reasoning_content": self.server.reasoning_content},
                }],
                "usage": {
                    "prompt_tokens": 1000,
                    "completion_tokens": 100,
                    "prompt_tokens_details": {"cached_tokens": 200},
                    "completion_tokens_details": {"reasoning_tokens": 20},
                },
            }
        else:
            payload = {"error": "test error"}
        encoded = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, *args):
        pass


class LocalServer:
    def __init__(self, status=200, content="{\"goal\":\"test\"}", finish_reason="stop", reasoning_content=""):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.status = status
        self.server.content = content
        self.server.finish_reason = finish_reason
        self.server.reasoning_content = reasoning_content
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        host, port = self.server.server_address
        return "http://127.0.0.1:{0}".format(port)

    def __exit__(self, *args):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


class ChannelAdapterTests(unittest.TestCase):
    def test_success_records_usage_reasoning_and_actual_cost(self):
        with LocalServer() as base_url:
            adapter = OpenAICompatibleAdapter(profile(), api_key="test-key", base_url=base_url)
            result = adapter.generate(task_node())
        self.assertEqual(result["status"], "pending_review")
        self.assertEqual(result["usage"]["cached_input_tokens"], 200)
        self.assertEqual(result["usage"]["uncached_input_tokens"], 800)
        self.assertEqual(result["usage"]["output_tokens"], 100)
        self.assertEqual(result["usage"]["reasoning_tokens"], 20)
        self.assertEqual(result["actual_cost"], 0.00496)
        self.assertEqual(result["cost_status"], "calculated")
        self.assertIsInstance(result["elapsed_seconds"], float)
        self.assertTrue(all(value == "pending" for value in result["checkpoints"].values()))

    def test_explicit_reasoning_options_are_sent_to_api(self):
        configured_profile = profile()
        configured_profile["chat_template_kwargs"] = {"enable_thinking": False}
        configured_profile["reasoning_effort"] = "low"
        server = LocalServer()
        with server as base_url:
            adapter = OpenAICompatibleAdapter(configured_profile, api_key="test-key", base_url=base_url)
            result = adapter.generate(task_node())
            self.assertEqual(server.server.last_request["chat_template_kwargs"], {"enable_thinking": False})
            self.assertEqual(server.server.last_request["reasoning_effort"], "low")
        self.assertEqual(result["status"], "pending_review")

    def test_empty_content_is_retryable_content_failure_with_usage(self):
        server = LocalServer(content="", finish_reason="length", reasoning_content="analysis")
        with server as base_url:
            adapter = OpenAICompatibleAdapter(profile(), api_key="test-key", base_url=base_url)
            result = adapter.generate(task_node())
        self.assertEqual(result["status"], "content_failure")
        self.assertEqual(result["error"]["error_type"], "empty_content")
        self.assertEqual(result["finish_reason"], "length")
        self.assertEqual(result["reasoning_characters"], 8)
        self.assertEqual(result["actual_cost"], 0.00496)

    def test_unknown_cached_price_does_not_become_zero(self):
        with LocalServer() as base_url:
            adapter = OpenAICompatibleAdapter(profile(cached_price=None), api_key="test-key", base_url=base_url)
            result = adapter.generate(task_node())
        self.assertIsNone(result["actual_cost"])
        self.assertEqual(result["cost_status"], "unknown_cached_price")

    def test_auth_rate_limit_and_platform_errors_are_classified(self):
        for http_status, expected in ((401, "auth_failure"), (429, "quota_or_rate_limit"), (500, "platform_error")):
            with self.subTest(status=http_status):
                with LocalServer(status=http_status) as base_url:
                    adapter = OpenAICompatibleAdapter(profile(), api_key="test-key", base_url=base_url)
                    result = adapter.generate(task_node())
                self.assertEqual(result["status"], "transport_failure")
                self.assertEqual(result["error"]["status"], expected)

    def test_auth_failure_is_blocked_without_retry(self):
        with LocalServer(status=401) as base_url:
            adapter = OpenAICompatibleAdapter(profile(), api_key="test-key", base_url=base_url)
            snapshot = DAGScheduler([task_node()], [adapter]).run()
        self.assertEqual(snapshot["status"], "blocked")
        self.assertEqual(snapshot["nodes"][0]["attempts"], 1)

    def test_adapter_integrates_with_dag_as_pending_review(self):
        with tempfile.TemporaryDirectory() as directory:
            with LocalServer() as base_url:
                adapter = OpenAICompatibleAdapter(profile(), api_key="test-key", base_url=base_url)
                from channel_adapter import ArtifactStore
                store = ArtifactStore(directory)
                snapshot = DAGScheduler([task_node()], [adapter], artifact_store=store).run()
            self.assertEqual(snapshot["status"], "blocked")
            self.assertEqual(snapshot["nodes"][0]["status"], "waiting_review")
            artifact = Path(directory) / snapshot["nodes"][0]["artifact"]
            self.assertTrue(artifact.is_file())
            saved = json.loads(artifact.read_text(encoding="utf-8"))
            self.assertEqual(saved["actual_cost"], 0.00496)
            self.assertEqual(saved["usage"]["reasoning_tokens"], 20)

    def test_configurable_channel_uses_explicit_env_configuration(self):
        config = {
            "provider_id": "minimax-test",
            "api_key_env": "MINIMAX_TEST_API_KEY",
            "base_url_env": "MINIMAX_TEST_BASE_URL",
            "model_profile": profile(),
        }
        with LocalServer() as base_url:
            with mock.patch.dict(os.environ, {"MINIMAX_TEST_API_KEY": "test-key", "MINIMAX_TEST_BASE_URL": base_url}):
                channel = ConfigurableOpenAIChannel(config)
                self.assertEqual(channel.health()["status"], "configured")
                result = channel.generate(task_node())
                self.assertEqual(result["status"], "pending_review")
                self.assertEqual(result["channel"], "minimax-test:example-model")

    def test_configurable_channel_without_endpoint_or_key_is_inactive(self):
        config = {"provider_id": "kimi-test", "api_key_env": "KIMI_TEST_API_KEY", "base_url_env": "KIMI_TEST_BASE_URL", "model_profile": profile()}
        with mock.patch.dict(os.environ, {}, clear=True):
            channel = ConfigurableOpenAIChannel(config)
            self.assertEqual(channel.health()["status"], "unconfigured")
            self.assertEqual(channel.generate(task_node())["status"], "unconfigured")

    def test_channel_registry_rejects_incomplete_configuration(self):
        with self.assertRaises(ValueError):
            ChannelRegistry.from_config({"channels": [{"provider_id": "incomplete"}]})


if __name__ == "__main__":
    unittest.main()
