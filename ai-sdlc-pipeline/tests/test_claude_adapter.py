from __future__ import annotations

import json
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Iterator
from unittest.mock import patch

from pipeline.adapters.claude import ClaudeAdapter, ClaudeError
from pipeline.adapters.local import LocalLLMAdapter, build_model_adapters
from pipeline.settings import Settings

SPEC_JSON = (
    '{"goal":"demo","acceptance_criteria":[{"id":"AC-1","statement":"ok","testable":true}],'
    '"confidence":0.9}'
)


class ClaudeWireTests(unittest.TestCase):
    """Drive the real SDK against a loopback server and inspect what it sends."""

    def test_request_omits_sampling_and_records_usage(self) -> None:
        # Existing GLM setups keep a Z.ai token and host in these variables.
        env = {
            "ANTHROPIC_AUTH_TOKEN": "zai-token",
            "ANTHROPIC_BASE_URL": "https://api.z.ai/api/anthropic",
        }
        with patch.dict("os.environ", env), _server(_message(SPEC_JSON)) as server:
            adapter = _adapter(server)
            spec = adapter.generate_spec("demo")

        self.assertEqual("demo", spec.goal)
        self.assertEqual(1, len(server.seen))
        path, headers, body = server.seen[0]
        self.assertTrue(path.startswith("/v1/messages"))
        self.assertEqual("Bearer test-key", headers["authorization"])
        self.assertNotIn("zai-token", str(headers))
        self.assertIn("server-side-fallback-2026-07-01", headers["anthropic-beta"])
        self.assertEqual("claude-opus-5-6", body["model"])
        self.assertEqual(64000, body["max_tokens"])
        self.assertEqual({"effort": "medium"}, body["output_config"])
        self.assertEqual("default", body["fallbacks"])
        self.assertIs(True, body["stream"])
        for rejected in ("temperature", "top_p", "top_k", "thinking"):
            self.assertNotIn(rejected, body)

        record = adapter.call_records[0]
        self.assertEqual(
            ("claude", "anthropic", "claude-opus-5-6", True, 11, 22, 33),
            (
                record.provider,
                record.protocol,
                record.model,
                record.schema_valid,
                record.input_tokens,
                record.output_tokens,
                record.total_tokens,
            ),
        )

    def test_call_record_names_the_fallback_model_that_answered(self) -> None:
        with _server(_message(SPEC_JSON, model="claude-opus-4-8")) as server:
            adapter = _adapter(server)
            adapter.generate_spec("demo")

        self.assertEqual("claude-opus-4-8", adapter.call_records[0].model)

    def test_refusal_and_truncation_fail_without_repeating_the_call(self) -> None:
        cases = {
            "refusal": r"declined the request \(category: cyber\)",
            "max_tokens": "PIPELINE_CLAUDE_MAX_TOKENS",
        }
        for stop_reason, expected in cases.items():
            with self.subTest(stop_reason=stop_reason):
                with _server(_message("{", stop_reason=stop_reason)) as server:
                    adapter = _adapter(server)
                    with self.assertRaisesRegex(ClaudeError, expected):
                        adapter.generate_spec("demo")

                self.assertEqual(1, len(server.seen))
                self.assertFalse(adapter.call_records[0].schema_valid)

    def test_rejected_key_is_not_retried(self) -> None:
        error = {"type": "error", "error": {"type": "authentication_error", "message": "bad key"}}
        with _server((401, {"content-type": "application/json"}, json.dumps(error))) as server:
            adapter = _adapter(server)
            with self.assertRaisesRegex(ClaudeError, "401"):
                adapter.generate_spec("demo")

        self.assertEqual(1, len(server.seen))
        self.assertNotIn("test-key", adapter.call_records[0].error or "")

    def test_overload_is_retried_by_the_sdk(self) -> None:
        error = {"type": "error", "error": {"type": "overloaded_error", "message": "busy"}}
        overloaded = (
            529,
            {"content-type": "application/json", "retry-after-ms": "1"},
            json.dumps(error),
        )
        with _server(overloaded, _message(SPEC_JSON)) as server:
            self.assertEqual("demo", _adapter(server).generate_spec("demo").goal)

        self.assertEqual(2, len(server.seen))

    def test_redirect_never_forwards_the_key(self) -> None:
        with _server(_message(SPEC_JSON)) as other:
            location = {"location": f"{other.url}/v1/messages"}
            with _server((307, location, "")) as server:
                with self.assertRaises(ClaudeError):
                    _adapter(server).generate_spec("demo")

        self.assertEqual(1, len(server.seen))
        self.assertEqual([], other.seen)

    def test_plain_http_host_is_rejected_before_any_request(self) -> None:
        adapter = ClaudeAdapter(
            Settings(
                claude_api_key="test-key",
                claude_base_url="http://example.test",
                claude_max_retries=0,
            )
        )
        with patch("anthropic.Anthropic") as client:
            with self.assertRaisesRegex(ValueError, "HTTPS"):
                adapter.generate_spec("demo")

        client.assert_not_called()


class ClaudeContractTests(unittest.TestCase):
    def test_optional_request_fields_can_be_turned_off(self) -> None:
        request = ClaudeAdapter(
            Settings(claude_api_key="key", claude_effort=None, claude_fallbacks=False)
        )._claude_request("hi")

        self.assertEqual({"model", "max_tokens", "messages"}, set(request))

    def test_invalid_json_is_retried_inside_the_call_budget(self) -> None:
        responses = iter(["not json", SPEC_JSON])
        adapter = ClaudeAdapter(
            Settings(claude_api_key="key", claude_max_retries=1),
            transport=lambda _prompt, _settings: (next(responses), {}),
        )

        self.assertEqual("demo", adapter.generate_spec("demo").goal)
        self.assertEqual(2, adapter.call_records[0].attempts)

    def test_anthropic_style_key_is_redacted_before_transmission(self) -> None:
        fake_key = "-".join(["sk", "ant", "api03", "a" * 20])

        def transport(prompt: str, _settings: Settings) -> tuple[str, dict[str, Any]]:
            self.assertNotIn(fake_key, prompt)
            self.assertIn("[REDACTED]", prompt)
            return SPEC_JSON, {}

        adapter = ClaudeAdapter(Settings(claude_api_key="key"), transport=transport)
        adapter.generate_spec(f"use {fake_key}")

    def test_missing_key_fails_instead_of_returning_a_spec(self) -> None:
        with self.assertRaisesRegex(ClaudeError, "ANTHROPIC_API_KEY"):
            ClaudeAdapter(Settings(claude_api_key=None)).generate_spec("demo")

    def test_claude_patch_selects_claude_for_both_roles(self) -> None:
        settings = Settings(coding_agent="claude_patch", claude_api_key="key")
        llm, coding_agent = build_model_adapters(settings)

        self.assertIsInstance(llm, ClaudeAdapter)
        self.assertIs(llm, coding_agent)
        self.assertEqual("claude-opus-5-6", settings.active_model)

    def test_only_the_anthropic_api_key_enables_claude(self) -> None:
        env = {
            "PIPELINE_CODING_AGENT": "claude_patch",
            "ANTHROPIC_AUTH_TOKEN": "zai-token",
            "ANTHROPIC_BASE_URL": "https://api.z.ai/api/anthropic",
        }
        with patch.dict("os.environ", env, clear=True):
            without_key = Settings.from_env()
        with patch.dict("os.environ", {**env, "ANTHROPIC_API_KEY": "key"}, clear=True):
            with_key = Settings.from_env()

        llm, coding_agent = build_model_adapters(without_key)
        self.assertIsInstance(llm, LocalLLMAdapter)
        self.assertIsNone(coding_agent)
        self.assertEqual("local-offline", without_key.active_model)
        self.assertEqual("ANTHROPIC_API_KEY", without_key.coding_agent_credential_hint)
        self.assertEqual("claude", with_key.coding_agent_provider)
        self.assertEqual("https://api.anthropic.com", with_key.effective_claude_base_url)


Reply = tuple[int, dict[str, str], str]


class _Recorder(HTTPServer):
    seen: list[tuple[str, dict[str, str], dict[str, Any]]]
    replies: list[Reply]

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"


class _Handler(BaseHTTPRequestHandler):
    server: _Recorder

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        headers = {key.lower(): value for key, value in self.headers.items()}
        self.server.seen.append((self.path, headers, body))
        # The last reply repeats, so an unexpected retry shows up in ``seen``.
        replies = self.server.replies
        status, reply_headers, payload = replies.pop(0) if len(replies) > 1 else replies[0]
        encoded = payload.encode()
        self.send_response(status)
        for key, value in reply_headers.items():
            self.send_header(key, value)
        self.send_header("content-length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, *_args: Any) -> None:
        pass


@contextmanager
def _server(*replies: Reply) -> Iterator[_Recorder]:
    server = _Recorder(("127.0.0.1", 0), _Handler)
    server.seen = []
    server.replies = list(replies)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def _adapter(server: _Recorder) -> ClaudeAdapter:
    return ClaudeAdapter(
        Settings(
            claude_api_key="test-key",
            claude_base_url=server.url,
            claude_timeout_seconds=5,
            claude_max_retries=2,
        )
    )


def _message(
    text: str, *, model: str = "claude-opus-5-6", stop_reason: str = "end_turn"
) -> Reply:
    """One streamed answer: an empty thinking block, then the text."""
    refusal = {"type": "refusal", "category": "cyber", "explanation": None}
    events: list[dict[str, Any]] = [
        {
            "type": "message_start",
            "message": {
                "id": "msg_test",
                "type": "message",
                "role": "assistant",
                "model": model,
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {"input_tokens": 11, "output_tokens": 1},
            },
        },
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "thinking", "thinking": "", "signature": "sig"},
        },
        {"type": "content_block_stop", "index": 0},
        {
            "type": "content_block_start",
            "index": 1,
            "content_block": {"type": "text", "text": ""},
        },
        {
            "type": "content_block_delta",
            "index": 1,
            "delta": {"type": "text_delta", "text": text},
        },
        {"type": "content_block_stop", "index": 1},
        {
            "type": "message_delta",
            "delta": {
                "stop_reason": stop_reason,
                "stop_sequence": None,
                "stop_details": refusal if stop_reason == "refusal" else None,
            },
            "usage": {"output_tokens": 22},
        },
        {"type": "message_stop"},
    ]
    payload = "".join(
        f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events
    )
    return 200, {"content-type": "text/event-stream"}, payload


if __name__ == "__main__":
    unittest.main()
