"""Provider-agnostic structured-JSON model adapter.

Every hosted model this pipeline talks to obeys the same contract: redact the
payload, ask for exactly one JSON object, validate it against a Pydantic
artifact, retry within a bounded budget, and record model/prompt/token metadata.
Only the wire details differ (protocol, base URL, model id, credential, sampling
limits, provider-specific body fields), so those are described by
``ModelEndpoint`` and every provider subclass supplies one.

Concrete providers live in ``glm.py`` (Z.ai), ``qwen.py`` (Alibaba Bailian /
DashScope) and ``claude.py`` (Anthropic). Nothing here relaxes a gate: a valid response is still only a
*proposal* that must pass path checks, ``git apply``, policy and the test gates.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, ClassVar, Literal, TypeVar

from pydantic import BaseModel, ValidationError

from ..contracts import (
    AdequacyReport,
    EvidenceBundle,
    IndexEntry,
    LLMCallRecord,
    LearningReport,
    PatchProposal,
    Plan,
    QualityGateStage,
    QualityRepairBrief,
    ReleasePlan,
    ReviewAssistantReport,
    Spec,
    StaticReport,
)
from ..redaction import redact_obj
from ..retrieval import render_numbered_source
from ..settings import Settings
from ..utils import iter_python_files, open_validated_http_request, read_text
from .base import CodingAgentAdapter, LLMAdapter

T = TypeVar("T", bound=BaseModel)
R = TypeVar("R")


class StructuredModelError(RuntimeError):
    """A provider call, its JSON extraction, or its schema validation failed."""

    # ``False`` ends the bounded retry loop early when repeating cannot help.
    retryable: ClassVar[bool] = True


@dataclass(frozen=True)
class ModelEndpoint:
    """Everything that differs between providers for one structured call."""

    provider: str
    protocol: Literal["anthropic", "openai"]
    base_url: str
    model: str
    api_key: str | None
    max_tokens: int
    temperature: float | None  # None: the provider rejects sampling parameters.
    timeout_seconds: int
    max_retries: int
    extra_body: dict[str, Any] = field(default_factory=dict)


class StructuredModelAdapter(LLMAdapter, CodingAgentAdapter):
    """Shared prompt/validation/telemetry layer for hosted JSON model providers."""

    error_cls: ClassVar[type[StructuredModelError]] = StructuredModelError
    missing_credential_message: ClassVar[str] = "An API key is required for this model adapter."

    def __init__(self, settings: Settings, transport: Any | None = None) -> None:
        self.settings = settings
        self.transport = transport
        self.call_records: list[LLMCallRecord] = []

    def endpoint(self) -> ModelEndpoint:
        raise NotImplementedError

    def generate_spec(
        self,
        intent: str,
        feedback: str | None = None,
        index: list[IndexEntry] | None = None,
        scenario: str | None = None,
        retrieved: dict[str, str] | None = None,
    ) -> Spec:
        return self._structured(
            Spec,
            (
                "Generate a concise software change specification grounded in the supplied intent, "
                "repository index and code_context. code_context holds real file contents from the target "
                "repository: read it to settle existing field names, response shapes, defaults and caller "
                "expectations instead of asking about them. Record an open question only when the answer is "
                "a product decision that the supplied code cannot show; never invent product facts and never "
                "ask about something code_context already answers. Every acceptance criterion must be "
                "observable and map to exactly one named test identifier. maps_to_test must never be only "
                "a test file path: use a concrete test function/method, optionally as a fully qualified "
                "node ID such as 'tests/test_service.py::AppTests::test_example'. Do not create an "
                "acceptance criterion whose only outcome is adding, deleting or updating tests; test "
                "maintenance belongs in the implementation plan."
            ),
            {
                "intent": intent,
                "scenario": scenario,
                "feedback": feedback,
                "repository_index": [entry.model_dump(mode="json") for entry in (index or [])[:200]],
                "code_context": retrieved or {},
                "schema": (
                    "Spec(goal, acceptance_criteria[{id, statement, testable, maps_to_test}], "
                    "constraints, out_of_scope, risk_level, assumptions, open_questions, "
                    "confidence:number from 0 to 1)"
                ),
            },
        )

    def generate_plan(
        self,
        intent: str,
        spec: Spec,
        index: list[Any],
        feedback: str | None = None,
    ) -> Plan:
        required_test_mappings = {
            criterion.id: criterion.maps_to_test or ""
            for criterion in spec.acceptance_criteria
        }
        return self._structured(
            Plan,
            (
                "Generate a grounded implementation plan. Reference only files/symbols present in the index "
                "unless adding tests. acceptance_criteria_coverage must contain every entry from "
                "required_acceptance_test_mappings and copy each value exactly without changing its format. "
                "Preserve paths, dots, class/suite prefixes and '::' separators: never rewrite "
                "'tests/test_service.py::AppTests::test_example' as 'AppTests.test_example'. Every "
                "change_type='test' task must use a recognized test path and set symbol to exactly the same "
                "full mapped value; for example 'AppTests.test_example' must never become only "
                "'test_example'. Add one test task per mapped acceptance criterion."
            ),
            {
                "intent": intent,
                "spec": spec.model_dump(mode="json"),
                "required_acceptance_test_mappings": required_test_mappings,
                "index": [entry.model_dump(mode="json") for entry in index[:200]],
                "feedback": feedback,
                "schema": (
                    "Plan(tasks[{file, symbol, change_type, why}], test_plan, blast_radius, "
                    "acceptance_criteria_coverage{AC-id:test-name})"
                ),
            },
        )

    def summarize_risk(
        self,
        spec: Spec,
        plan: Plan,
        static_report: StaticReport,
        adequacy: AdequacyReport,
    ) -> float:
        if not self.endpoint().api_key:
            risk = 0.2
            risk += 0.3 if not static_report.clean else 0.0
            risk += 0.2 if not adequacy.adequate else 0.0
            risk += 0.2 if plan.blast_radius != "small" else 0.0
            return min(1.0, risk)
        payload = self._raw_json(
            "Return JSON with a numeric risk_score from 0 to 1.",
            {
                "spec": spec.model_dump(mode="json"),
                "plan": plan.model_dump(mode="json"),
                "static_clean": static_report.clean,
                "adequacy": adequacy.model_dump(mode="json"),
            },
            schema_name="risk_score",
        )
        try:
            return float(payload.get("risk_score", 0.5))
        except Exception:
            return 0.5

    def generate_release_plan(self, evidence: EvidenceBundle) -> ReleasePlan:
        if not self.endpoint().api_key:
            return ReleasePlan()
        return self._structured(
            ReleasePlan,
            "Generate a simulated release plan. It must remain simulated=true.",
            {"evidence": evidence.model_dump(mode="json")},
        )

    def generate_learning_report(self, evidence: EvidenceBundle) -> LearningReport:
        if not self.endpoint().api_key:
            return LearningReport(
                summary=f"Run {evidence.run_id} completed with fingerprint {evidence.fingerprint}.",
                promoted_to_golden=False,
            )
        return self._structured(
            LearningReport,
            "Generate a concise learning report. Do not promote unobserved changes to golden.",
            {"evidence": evidence.model_dump(mode="json")},
        )

    def generate_repair_brief(
        self,
        *,
        stage: QualityGateStage,
        attempt: int,
        source_fingerprint: str,
        intent: str,
        spec: Spec,
        plan: Plan,
        deterministic_feedback: str,
        evidence_items: list[dict[str, str]],
    ) -> QualityRepairBrief:
        return self._structured(
            QualityRepairBrief,
            (
                "Analyze this deterministic quality-gate rejection and return an advisory repair brief. "
                "The gate is authoritative: never claim it passed, recommend bypassing tests/scanners/policy, "
                "or recommend exposing credentials. Cite only IDs from evidence_items. Keep actions minimal and "
                "suitable for a later patch proposal."
            ),
            {
                "stage": stage,
                "attempt": attempt,
                "source_fingerprint": source_fingerprint,
                "intent": intent,
                "spec": spec.model_dump(mode="json"),
                "plan": plan.model_dump(mode="json"),
                "deterministic_feedback": deterministic_feedback,
                "evidence_items": evidence_items,
                "schema": (
                    "QualityRepairBrief(stage, attempt, source_fingerprint, summary, root_causes, "
                    "recommended_actions, test_gaps, cited_evidence_ids, confidence)"
                ),
            },
        )

    def generate_review_assistant_report(self, evidence: EvidenceBundle) -> ReviewAssistantReport:
        return self._structured(
            ReviewAssistantReport,
            (
                "Prepare an advisory report for a human code reviewer. Never approve or reject the change. "
                "Only raise findings you can ground in an added line of the supplied unified diff; otherwise "
                "return no findings and use review_questions for uncertainty. Do not suggest bypassing policy, "
                "tests, security checks, or human approval."
            ),
            {
                "evidence_fingerprint": evidence.fingerprint,
                "intent": evidence.intent,
                "spec": evidence.spec.model_dump(mode="json"),
                "plan": evidence.plan.model_dump(mode="json"),
                "implementation": {
                    "files_changed": evidence.impl.files_changed,
                    "diff": evidence.impl.diff[:60000],
                    "test_results": evidence.impl.test_results.model_dump(mode="json"),
                },
                "static_report": evidence.static_report.model_dump(mode="json"),
                "adequacy": evidence.adequacy.model_dump(mode="json"),
                "repair_briefs": [brief.model_dump(mode="json") for brief in evidence.repair_briefs],
                "schema": (
                    "ReviewAssistantReport(evidence_fingerprint, summary, change_summary, "
                    "findings[{severity, category, summary, file, line_start, line_end, suggested_question}], "
                    "review_questions, confidence)"
                ),
            },
        )

    def propose_patch(
        self,
        sandbox_path: Path,
        intent: str,
        spec: Spec,
        plan: Plan,
        feedback: str | None = None,
        retrieved: dict[str, str] | None = None,
    ) -> PatchProposal:
        context = retrieved if retrieved is not None else self._code_context(sandbox_path, plan)
        proposal = self._structured(
            PatchProposal,
            "Generate a minimal unified diff for the requested change. Return JSON only.",
            {
                "intent": intent,
                "spec": spec.model_dump(mode="json"),
                "plan": plan.model_dump(mode="json"),
                "feedback": feedback,
                "code_context": context,
                "requirements": [
                    "unified_diff must be a valid git-style unified diff",
                    "files_changed must match the diff paths",
                    "change only files in the plan unless adding tests",
                    (
                        "regenerate the complete diff against code_context on every retry; do not edit "
                        "a previous proposal or assume any earlier attempt remains applied"
                    ),
                    (
                        "every hunk's context and removed lines must come from the original file in "
                        "code_context; a later hunk must never depend on text added by an earlier hunk"
                    ),
                    (
                        "hunks in the same file must not overlap; combine nearby edits into one hunk "
                        "when that is needed to keep every preimage grounded in the original file"
                    ),
                    (
                        "every code_context line is prefixed with a 'NNN| ' gutter giving its real "
                        "line number: cite those numbers in hunk headers, and never copy the gutter "
                        "itself into the diff"
                    ),
                    (
                        "a '[... CONTEXT TRUNCATED ...]' or '[... CONTEXT OMITTED ...]' marker means "
                        "the file continues beyond what you were shown: never treat the last shown "
                        "line as end of file, never write a hunk against the omitted region, and "
                        "never append a definition that may already exist there"
                    ),
                ],
                "schema": "PatchProposal(unified_diff, files_changed, tests_to_run, rationale)",
            },
        )
        return proposal.model_copy(update={"raw_response": proposal.raw_response})

    def _structured(self, schema: type[T], instruction: str, payload: dict[str, Any]) -> T:
        def validate(raw: dict[str, Any]) -> T:
            try:
                return schema.model_validate(raw)
            except ValidationError as exc:
                raise self.error_cls(
                    f"Model output failed {schema.__name__} validation: {exc}"
                ) from exc

        schema_payload = {
            **payload,
            # Replace any compact human-readable schema hint with the actual
            # Pydantic JSON Schema so arrays, enums and numeric bounds are not
            # left to provider interpretation.
            "schema": schema.model_json_schema(),
        }
        return self._call_json(
            instruction + " Follow the supplied JSON Schema exactly, including field types and enums.",
            schema_payload,
            schema_name=schema.__name__,
            validator=validate,
        )

    def _raw_json(self, instruction: str, payload: dict[str, Any], schema_name: str) -> dict[str, Any]:
        return self._call_json(
            instruction,
            payload,
            schema_name=schema_name,
            validator=lambda raw: raw,
        )

    def _call_json(
        self,
        instruction: str,
        payload: dict[str, Any],
        *,
        schema_name: str,
        validator: Callable[[dict[str, Any]], R],
    ) -> R:
        endpoint = self.endpoint()
        if not endpoint.api_key:
            raise self.error_cls(self.missing_credential_message)
        safe_payload = redact_obj(payload)
        prompt = "\n".join(
            [
                instruction,
                "Return exactly one JSON object and no markdown.",
                json.dumps(safe_payload, ensure_ascii=False, indent=2, default=str),
            ]
        )
        attempts = 0
        last_error: str | None = None
        while attempts <= endpoint.max_retries:
            attempts += 1
            start = time.perf_counter()
            try:
                text, usage = self._send(prompt)
                data = extract_json(text, self.error_cls)
                result = validator(data)
                self.call_records.append(
                    LLMCallRecord(
                        provider=endpoint.provider,
                        protocol=endpoint.protocol,
                        # A provider may answer with a fallback model; record that one.
                        model=usage.get("model") or endpoint.model,
                        prompt_version=self.settings.prompt_version,
                        latency_s=round(time.perf_counter() - start, 3),
                        input_tokens=usage.get("input_tokens"),
                        output_tokens=usage.get("output_tokens"),
                        total_tokens=usage.get("total_tokens"),
                        attempts=attempts,
                        schema_name=schema_name,
                        schema_valid=True,
                    )
                )
                return result
            except Exception as exc:  # noqa: BLE001 - record and retry bounded model calls.
                last_error = str(exc)
                if attempts > endpoint.max_retries or not getattr(exc, "retryable", True):
                    self.call_records.append(
                        LLMCallRecord(
                            provider=endpoint.provider,
                            protocol=endpoint.protocol,
                            model=endpoint.model,
                            prompt_version=self.settings.prompt_version,
                            latency_s=round(time.perf_counter() - start, 3),
                            attempts=attempts,
                            schema_name=schema_name,
                            schema_valid=False,
                            error=last_error,
                        )
                    )
                    raise
        raise self.error_cls(last_error or "Model call failed.")

    def _send(self, prompt: str) -> tuple[str, dict[str, Any]]:
        if self.transport is not None:
            return self.transport(prompt, self.settings)
        if self.endpoint().protocol == "openai":
            return self._send_openai(prompt)
        return self._send_anthropic(prompt)

    def _openai_body(self, prompt: str) -> dict[str, Any]:
        endpoint = self.endpoint()
        return {
            "model": endpoint.model,
            "temperature": endpoint.temperature,
            "max_tokens": endpoint.max_tokens,
            "messages": [{"role": "user", "content": prompt}],
            **endpoint.extra_body,
        }

    def _send_openai(self, prompt: str) -> tuple[str, dict[str, Any]]:
        endpoint = self.endpoint()
        url = f"{endpoint.base_url}/chat/completions"
        payload = self._request(
            url,
            self._openai_body(prompt),
            {"Authorization": f"Bearer {endpoint.api_key}"},
        )
        text = payload["choices"][0]["message"]["content"]
        usage = payload.get("usage", {})
        return text, {
            "input_tokens": usage.get("prompt_tokens"),
            "output_tokens": usage.get("completion_tokens"),
            "total_tokens": usage.get("total_tokens"),
        }

    def _send_anthropic(self, prompt: str) -> tuple[str, dict[str, Any]]:
        endpoint = self.endpoint()
        url = f"{endpoint.base_url}/v1/messages"
        body = {
            "model": endpoint.model,
            "temperature": endpoint.temperature,
            "max_tokens": endpoint.max_tokens,
            "messages": [{"role": "user", "content": prompt}],
            **endpoint.extra_body,
        }
        payload = self._request(
            url,
            body,
            {
                "x-api-key": endpoint.api_key or "",
                "anthropic-version": "2023-06-01",
            },
        )
        chunks = payload.get("content", [])
        text = "\n".join(chunk.get("text", "") for chunk in chunks if chunk.get("type") == "text")
        usage = payload.get("usage", {})
        return text, {
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "total_tokens": (
                usage.get("input_tokens", 0) + usage.get("output_tokens", 0)
                if usage
                else None
            ),
        }

    def _request(self, url: str, body: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
        endpoint = self.endpoint()
        request = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "User-Agent": "ai-sdlc-pipeline",
                **headers,
            },
        )
        try:
            # The initial URL and every redirect remain under the configured provider base.
            with open_validated_http_request(
                request,
                allowed_base=endpoint.base_url,
                timeout_seconds=endpoint.timeout_seconds,
                allow_loopback_http=True,
            ) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise self.error_cls(f"{endpoint.provider} API failed: {exc.code} {detail}") from exc

    def _code_context(self, sandbox_path: Path, plan: Plan) -> dict[str, str]:
        requested = {task.file for task in plan.tasks}
        context: dict[str, str] = {}
        for file_path in iter_python_files(sandbox_path):
            rel = str(file_path.relative_to(sandbox_path)).replace("\\", "/")
            if rel in requested or rel.startswith("tests/"):
                # Same rendering contract as CodeRetriever: line numbers the
                # model can cite, and an explicit notice when a file is cut, so
                # this fallback cannot silently claim a file ends early either.
                rendered, _ = render_numbered_source(read_text(file_path), 20000)
                context[rel] = rendered
        return context


def extract_json(
    text: str,
    error_cls: type[StructuredModelError] = StructuredModelError,
) -> dict[str, Any]:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.strip("`")
        if stripped.lower().startswith("json"):
            stripped = stripped[4:].strip()
    start = stripped.find("{")
    end = stripped.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise error_cls("Model output did not contain a JSON object.")
    result: dict[str, Any] = json.loads(stripped[start : end + 1])
    return result
