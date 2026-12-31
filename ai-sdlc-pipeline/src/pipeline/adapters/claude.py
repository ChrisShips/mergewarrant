"""Anthropic Claude API provider binding.

Selected with ``PIPELINE_CODING_AGENT=claude_patch`` plus ``ANTHROPIC_API_KEY``.
Prompts, redaction, schema validation and call telemetry stay in
``structured.py``; this module only replaces the wire call with the official
``anthropic`` SDK, because current Claude models differ from the other
providers in ways the shared request body cannot express:

* sampling parameters are rejected, so ``temperature`` is never sent; reasoning
  depth is controlled with ``PIPELINE_CLAUDE_EFFORT`` instead;
* thinking is always on and counts against ``max_tokens``, so the limit is high
  and the response is streamed to stay clear of HTTP timeouts;
* a safety refusal is an HTTP 200 with ``stop_reason="refusal"``. Server-side
  fallbacks may answer with another Claude model, and the call record then names
  the model that really produced the output.

The JSON contract is still "prompt + Pydantic validation". Claude's structured
outputs are not used: they cannot return maps with arbitrary keys, which would
empty ``Plan.acceptance_criteria_coverage``.
"""

from __future__ import annotations

from typing import Any, ClassVar

from ..settings import Settings
from ..utils import validate_outbound_http_url
from .structured import ModelEndpoint, StructuredModelAdapter, StructuredModelError

FALLBACK_BETA = "server-side-fallback-2026-07-01"


class ClaudeError(StructuredModelError):
    pass


class ClaudeCallError(ClaudeError):
    """The call itself failed; asking again with the same prompt will not help.

    The SDK has already retried rate limits, overloads and connection errors.
    """

    retryable: ClassVar[bool] = False


class ClaudeAdapter(StructuredModelAdapter):
    error_cls: ClassVar[type[StructuredModelError]] = ClaudeError
    missing_credential_message: ClassVar[str] = (
        "ANTHROPIC_API_KEY is required for the Claude adapter."
    )

    def __init__(self, settings: Settings, transport: Any | None = None) -> None:
        super().__init__(settings, transport)

    def endpoint(self) -> ModelEndpoint:
        return ModelEndpoint(
            provider="claude",
            protocol="anthropic",
            base_url=self.settings.effective_claude_base_url,
            model=self.settings.claude_model,
            api_key=self.settings.claude_api_key,
            max_tokens=self.settings.claude_max_tokens,
            temperature=None,
            timeout_seconds=self.settings.claude_timeout_seconds,
            max_retries=self.settings.claude_max_retries,
        )

    def _claude_request(self, prompt: str) -> dict[str, Any]:
        endpoint = self.endpoint()
        request: dict[str, Any] = {
            "model": endpoint.model,
            "max_tokens": endpoint.max_tokens,
            "messages": [{"role": "user", "content": prompt}],
        }
        if self.settings.claude_effort:
            request["output_config"] = {"effort": self.settings.claude_effort}
        if self.settings.claude_fallbacks:
            request["betas"] = [FALLBACK_BETA]
            request["fallbacks"] = "default"
        return request

    def _send_anthropic(self, prompt: str) -> tuple[str, dict[str, Any]]:
        # Imported here so offline runs and read-only CLI commands skip the SDK.
        import anthropic

        endpoint = self.endpoint()
        validate_outbound_http_url(endpoint.base_url, allow_loopback_http=True)
        try:
            # Passing the key explicitly keeps the SDK from reading any other
            # credential (ANTHROPIC_AUTH_TOKEN may hold a Z.ai token here), and
            # redirects stay off so the key never leaves the configured origin.
            with anthropic.Anthropic(
                api_key=endpoint.api_key,
                base_url=endpoint.base_url,
                timeout=float(endpoint.timeout_seconds),
                max_retries=endpoint.max_retries,
                http_client=anthropic.DefaultHttpxClient(follow_redirects=False),
            ) as client:
                with client.beta.messages.stream(**self._claude_request(prompt)) as stream:
                    message = stream.get_final_message()
        except anthropic.APIStatusError as exc:
            raise ClaudeCallError(
                f"claude API failed: {exc.status_code} {exc.message}"
            ) from exc
        except anthropic.APIError as exc:
            raise ClaudeCallError(f"claude API failed: {exc.message}") from exc

        if message.stop_reason == "refusal":
            details = message.stop_details
            category = getattr(details, "category", None) or "unspecified"
            raise ClaudeCallError(f"Claude declined the request (category: {category}).")
        if message.stop_reason == "max_tokens":
            raise ClaudeCallError(
                f"Claude output was cut off at {endpoint.max_tokens} tokens; "
                "raise PIPELINE_CLAUDE_MAX_TOKENS or lower PIPELINE_CLAUDE_EFFORT."
            )
        if message.stop_reason != "end_turn":
            raise ClaudeCallError(f"Claude stopped early: {message.stop_reason}.")

        text = "".join(block.text for block in message.content if block.type == "text")
        usage = message.usage
        return text, {
            "model": message.model,
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "total_tokens": usage.input_tokens + usage.output_tokens,
        }
