#!/usr/bin/env python3
"""Provider-neutral channel adapter contract and isolated artifact storage."""

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class AgentChannel:
    id: str

    def health(self):
        raise NotImplementedError

    def generate(self, node):
        raise NotImplementedError

    def get_limits(self):
        raise NotImplementedError

    def normalize_error(self, error):
        return {"status": "error", "error_type": type(error).__name__, "message": str(error)}


class OpenAICompatibleAdapter(AgentChannel):
    def __init__(self, model_profile, api_key=None, base_url=None):
        self.profile = model_profile
        self.id = model_profile["model_id"]
        self.api_key = api_key
        self.base_url = (base_url or model_profile.get("base_url") or "").rstrip("/")
        pricing = model_profile["pricing"]
        self.capabilities = set(model_profile.get("capabilities") or model_profile.get("input_modalities") or ["text"])
        self.quality_score = model_profile.get("quality_score", 0)
        self.input_price = pricing.get("uncached_input")
        self.output_price = pricing.get("output")
        self.tokens_per_second = model_profile.get("tokens_per_second", 50)
        self.base_latency_seconds = model_profile.get("base_latency_seconds", 0)
        self.max_concurrency = model_profile.get("max_concurrency", 1)

    def health(self):
        return {"status": "configured" if self.api_key and self.base_url else "unconfigured", "model_id": self.id}

    def get_limits(self):
        return {"max_concurrency": self.max_concurrency, "rpm": None, "tpm": None}

    def normalize_error(self, error):
        if isinstance(error, HTTPError):
            if error.code == 401:
                status = "auth_failure"
            elif error.code == 400:
                status = "invalid_request"
            elif error.code == 429:
                status = "quota_or_rate_limit"
            elif error.code >= 500:
                status = "platform_error"
            else:
                status = "http_error"
        elif isinstance(error, TimeoutError):
            status = "timeout"
        else:
            status = "transport_failure"
        return {"status": status, "error_type": type(error).__name__, "message": str(error)}

    def generate(self, node):
        if not self.api_key or not self.base_url:
            return {"status": "unconfigured", "channel": self.id, "checkpoints": {}}
        started = time.perf_counter()
        requirements = node.route_requirements
        prompt = requirements.get("prompt") or node.goal
        body = {
            "model": self.id,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max(1, int(requirements["estimated_output_tokens"])),
            "stream": False,
        }
        chat_template_kwargs = self.profile.get("chat_template_kwargs")
        if isinstance(chat_template_kwargs, dict) and chat_template_kwargs:
            body["chat_template_kwargs"] = chat_template_kwargs
        if self.profile.get("reasoning_effort"):
            body["reasoning_effort"] = self.profile["reasoning_effort"]
        request = Request(
            self.base_url + "/chat/completions",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Authorization": "Bearer " + self.api_key, "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urlopen(request, timeout=300) as response:
                payload = json.load(response)
            choice = payload["choices"][0]
            message = choice["message"]
            content = message.get("content") or ""
            if not isinstance(content, str):
                content = json.dumps(content, ensure_ascii=False)
            api_usage = payload.get("usage") or {}
            input_tokens = api_usage.get("prompt_tokens", 0)
            cached_tokens = (api_usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
            completion_details = api_usage.get("completion_tokens_details") or {}
            usage = {
                "input_tokens": input_tokens,
                "cached_input_tokens": cached_tokens,
                "uncached_input_tokens": input_tokens - cached_tokens,
                "output_tokens": api_usage.get("completion_tokens", 0),
                "reasoning_tokens": completion_details.get("reasoning_tokens"),
            }
            pricing = self.profile["pricing"]
            if cached_tokens and pricing["cached_input"] is None:
                actual_cost = None
                cost_status = "unknown_cached_price"
            else:
                actual_cost = (
                    usage["cached_input_tokens"] / 1_000_000 * (pricing["cached_input"] or 0)
                    + usage["uncached_input_tokens"] / 1_000_000 * pricing["uncached_input"]
                    + usage["output_tokens"] / 1_000_000 * pricing["output"]
                )
                cost_status = "calculated"
            empty_content = not content.strip()
            return {
                "status": "content_failure" if empty_content else "pending_review",
                "channel": self.id,
                "content": content,
                "finish_reason": choice.get("finish_reason"),
                "response_id": payload.get("id"),
                "response_model": payload.get("model"),
                "reasoning_characters": len(message.get("reasoning_content") or ""),
                "error": {"status": "content_failure", "error_type": "empty_content"} if empty_content else None,
                "usage": usage,
                "actual_cost": actual_cost,
                "cost_status": cost_status,
                "elapsed_seconds": time.perf_counter() - started,
                "checkpoints": {checkpoint: "pending" for checkpoint in node.checkpoints},
            }
        except (HTTPError, URLError, TimeoutError, KeyError, ValueError) as exc:
            return {
                "status": "transport_failure",
                "channel": self.id,
                "elapsed_seconds": time.perf_counter() - started,
                "error": self.normalize_error(exc),
            }


class ConfigurableOpenAIChannel(OpenAICompatibleAdapter):
    """OpenAI-compatible channel with explicit endpoint and credential configuration."""

    def __init__(self, config, api_key=None, base_url=None):
        self.provider_id = config["provider_id"]
        self.api_key_env = config["api_key_env"]
        self.base_url_env = config.get("base_url_env", "")
        profile = dict(config["model_profile"])
        profile.setdefault("pricing", {"cached_input": None, "uncached_input": 0, "output": 0})
        configured_key = api_key or os.environ.get(self.api_key_env)
        configured_base = base_url or config.get("base_url") or (os.environ.get(self.base_url_env) if self.base_url_env else None)
        if not configured_base:
            configured_base = "http://unconfigured.local"
        super().__init__(profile, api_key=configured_key, base_url=configured_base)
        self.configured_base_url = configured_base if configured_base != "http://unconfigured.local" else None
        self.id = self.provider_id + ":" + self.profile["model_id"]

    def health(self):
        configured = bool(self.api_key and self.configured_base_url)
        return {
            "status": "configured" if configured else "unconfigured",
            "provider_id": self.provider_id,
            "model_id": self.profile["model_id"],
            "note": "仅表示配置存在，不代表已执行真实健康检查",
        }

    def generate(self, node):
        if not self.api_key or not self.configured_base_url:
            return {"status": "unconfigured", "channel": self.id, "checkpoints": {}}
        return super().generate(node)


class CommandAgentChannel(AgentChannel):
    """Run any local agent CLI or command as a model channel.

    The node prompt is piped to stdin by default, or appended as the final
    argument with ``prompt_via="argument"``. Stdout is treated as the result
    content; if it is a JSON object containing ``content``, optional ``usage``
    and ``actual_cost`` fields are recorded. Required checkpoints always start
    as ``pending``: a channel does not grade its own work, the scheduler's
    validators decide pass/fail.
    """

    def __init__(
        self,
        channel_id,
        command,
        capabilities=None,
        quality_score=0.5,
        input_price=0.0,
        output_price=0.0,
        tokens_per_second=50.0,
        base_latency_seconds=0.0,
        max_concurrency=1,
        timeout_seconds=300,
        prompt_via="stdin",
        cwd=None,
        env=None,
    ):
        if not channel_id:
            raise ValueError("Command channel requires a non-empty id")
        if isinstance(command, str):
            command = [command]
        if not isinstance(command, (list, tuple)) or not command or not all(isinstance(part, str) and part for part in command):
            raise ValueError("Command channel requires a non-empty command string or list of strings")
        if prompt_via not in ("stdin", "argument"):
            raise ValueError("prompt_via must be 'stdin' or 'argument'")
        self.id = channel_id
        self.command = list(command)
        self.capabilities = set(capabilities or ["text"])
        self.quality_score = quality_score
        self.input_price = input_price
        self.output_price = output_price
        self.tokens_per_second = tokens_per_second
        self.base_latency_seconds = base_latency_seconds
        self.max_concurrency = max_concurrency
        self.timeout_seconds = timeout_seconds
        self.prompt_via = prompt_via
        self.cwd = cwd
        self.env = dict(env or {})

    def health(self):
        executable = self.command[0]
        found = Path(executable).is_file() or shutil.which(executable)
        return {
            "status": "configured" if found else "unconfigured",
            "channel": self.id,
            "command": executable,
            "note": "仅表示命令可找到，不代表已执行健康检查",
        }

    def normalize_error(self, error):
        if isinstance(error, subprocess.TimeoutExpired):
            status = "timeout"
        elif isinstance(error, FileNotFoundError):
            status = "command_unavailable"
        else:
            status = "transport_failure"
        return {"status": status, "error_type": type(error).__name__, "message": str(error)}

    def generate(self, node):
        prompt = node.route_requirements.get("prompt") or node.goal
        if self.prompt_via == "argument":
            argv = self.command + [prompt]
            stdin_text = None
        else:
            argv = self.command
            stdin_text = prompt
        run_env = os.environ.copy()
        run_env.setdefault("PYTHONIOENCODING", "utf-8")
        run_env.update(self.env)
        started = time.perf_counter()
        try:
            completed = subprocess.run(
                argv,
                input=stdin_text,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_seconds,
                cwd=self.cwd,
                env=run_env,
                check=False,
            )
        except (subprocess.TimeoutExpired, OSError, ValueError) as exc:
            return {
                "status": "transport_failure",
                "channel": self.id,
                "elapsed_seconds": time.perf_counter() - started,
                "error": self.normalize_error(exc),
                "checkpoints": {checkpoint: "pending" for checkpoint in node.checkpoints},
            }
        elapsed = time.perf_counter() - started
        if completed.returncode != 0:
            stderr_tail = (completed.stderr or "").strip()[-2000:]
            return {
                "status": "transport_failure",
                "channel": self.id,
                "elapsed_seconds": elapsed,
                "error": {
                    "status": "command_failed",
                    "error_type": "NonZeroExit",
                    "message": "exit code {0}: {1}".format(completed.returncode, stderr_tail),
                },
                "checkpoints": {checkpoint: "pending" for checkpoint in node.checkpoints},
            }
        stdout_text = (completed.stdout or "").strip()
        envelope = None
        if stdout_text.startswith("{"):
            try:
                parsed = json.loads(stdout_text)
            except ValueError:
                parsed = None
            if isinstance(parsed, dict) and "content" in parsed:
                envelope = parsed
        content = envelope.get("content") if envelope is not None else stdout_text
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)
        usage = envelope.get("usage") if envelope is not None and isinstance(envelope.get("usage"), dict) else None
        actual_cost = envelope.get("actual_cost") if envelope is not None and isinstance(envelope.get("actual_cost"), (int, float)) else None
        empty_content = not content.strip()
        return {
            "status": "content_failure" if empty_content else "pending_review",
            "channel": self.id,
            "content": content,
            "usage": usage,
            "actual_cost": actual_cost,
            "cost_status": "reported" if actual_cost is not None else "unmetered",
            "elapsed_seconds": elapsed,
            "checkpoints": {checkpoint: "pending" for checkpoint in node.checkpoints},
            **({"error": {"status": "content_failure", "error_type": "empty_content"}} if empty_content else {}),
        }


class ChannelRegistry:
    """Build channels without embedding provider credentials or unknown endpoints."""

    @staticmethod
    def from_config(config):
        channels = []
        for item in config.get("channels", []):
            kind = item.get("kind", "openai_compatible")
            if kind == "command":
                if not item.get("id") or not item.get("command"):
                    raise ValueError("Command channels require id and command")
                channels.append(
                    CommandAgentChannel(
                        item["id"],
                        item["command"],
                        capabilities=item.get("capabilities"),
                        quality_score=item.get("quality_score", 0.5),
                        input_price=item.get("input_price", 0.0),
                        output_price=item.get("output_price", 0.0),
                        tokens_per_second=item.get("tokens_per_second", 50.0),
                        base_latency_seconds=item.get("base_latency_seconds", 0.0),
                        max_concurrency=item.get("max_concurrency", 1),
                        timeout_seconds=item.get("timeout_seconds", 300),
                        prompt_via=item.get("prompt_via", "stdin"),
                        cwd=item.get("cwd"),
                        env=item.get("env"),
                    )
                )
                continue
            if kind != "openai_compatible":
                raise ValueError("Unsupported channel kind: " + str(kind))
            if not item.get("provider_id") or not item.get("api_key_env") or not isinstance(item.get("model_profile"), dict):
                raise ValueError("Each channel requires provider_id, api_key_env and model_profile")
            channels.append(ConfigurableOpenAIChannel(item))
        return channels


class ArtifactStore:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def write(self, node_id, result):
        safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "-", node_id).strip("-.") or "node"
        relative = Path("artifacts") / (safe_id + ".json")
        target = (self.root / relative).resolve()
        target.relative_to(self.root)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, target)
        return str(relative)
