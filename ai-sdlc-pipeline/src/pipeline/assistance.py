"""Guarded model-assistance helpers for quality repair and human review.

The functions in this module deliberately keep model output on the advisory
side of the trust boundary.  Deterministic reports are converted into bounded,
redacted evidence items first; model output is accepted only when it cites
those items exactly.  Likewise, review findings must point at changed lines in
the evidence diff before they are shown to a reviewer.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import logging
import re
from typing import Callable, TYPE_CHECKING, TypeVar, cast

from pydantic import BaseModel

from .contracts import (
    AdequacyReport,
    CIReport,
    EvidenceBundle,
    QualityGateStage,
    QualityRepairBrief,
    ReviewAssistantReport,
    StaticReport,
    ToolReport,
)
from .policy import normalize_diff_path
from .redaction import redact_obj, redact_text

if TYPE_CHECKING:
    from .adapters.base import LLMAdapter
    from .state import PipelineState


_QUALITY_STAGES: set[str] = {"static_gate", "adequacy", "ci"}
_MAX_EVIDENCE_ITEMS = 20
_MAX_DETAIL_CHARS = 1200
_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(?P<line>\d+)(?:,\d+)? @@")
_LOGGER = logging.getLogger(__name__)
ModelT = TypeVar("ModelT", bound=BaseModel)


@dataclass(frozen=True)
class QualityEvidenceItem:
    id: str
    detail: str

    def as_payload(self) -> dict[str, str]:
        return {"id": self.id, "detail": self.detail}


def quality_repair_feedback(
    stage: QualityGateStage,
    artifact: StaticReport | AdequacyReport | CIReport,
    state: "PipelineState",
    llm: "LLMAdapter",
) -> tuple[str, QualityRepairBrief | None]:
    """Build reliable repair feedback and, when available, an advisory brief.

    A model error or an ungrounded response is intentionally non-fatal: the
    original deterministic findings are still returned to the repair loop and
    the original quality gate remains rejected.
    """

    items = quality_evidence_items(stage, artifact)
    feedback = _format_deterministic_feedback(stage, items)
    spec = state.spec
    plan = state.plan
    if spec is None or plan is None:
        return feedback, None

    source_fingerprint = _quality_source_fingerprint(stage, items)
    attempt = state.attempts.get(stage, 0) + 1
    brief = _guarded_model_output(
        label=f"{stage} repair brief",
        generate=lambda: llm.generate_repair_brief(
            stage=stage,
            attempt=attempt,
            source_fingerprint=source_fingerprint,
            intent=state.intent,
            spec=spec,
            plan=plan,
            deterministic_feedback=feedback,
            evidence_items=[item.as_payload() for item in items],
        ),
        validate=lambda candidate: validate_quality_repair_brief(
            candidate,
            stage,
            attempt,
            source_fingerprint,
            items,
        ),
    )
    if brief is None:
        return feedback, None
    return _format_advisory_feedback(feedback, brief), brief


def guarded_review_assistant_report(
    evidence: EvidenceBundle,
    llm: "LLMAdapter",
) -> ReviewAssistantReport | None:
    """Generate, redact, and ground a review aid without weakening review.

    Only model-domain work is fail-soft here. Attaching the validated report to
    a provider ticket remains outside this boundary so adapter/programming
    failures are observable and can follow the normal stage retry path.
    """

    return _guarded_model_output(
        label="review assistant report",
        generate=lambda: llm.generate_review_assistant_report(evidence),
        validate=lambda candidate: validate_review_assistant_report(candidate, evidence),
    )


def deterministic_quality_feedback(
    stage: QualityGateStage,
    artifact: StaticReport | AdequacyReport | CIReport,
) -> str:
    """Format authoritative gate evidence without invoking a model."""

    return _format_deterministic_feedback(stage, quality_evidence_items(stage, artifact))


def is_transient_ci_failure(report: CIReport) -> bool:
    """Classify CI transport/service failures before advisory model work."""

    message = " ".join(report.details).lower()
    markers = (
        "timeout",
        "timed out",
        "rate limit",
        "429",
        "connection",
        "temporar",
        "service unavailable",
        " 5xx",
    )
    return any(marker in message for marker in markers)


def quality_evidence_items(
    stage: QualityGateStage,
    artifact: StaticReport | AdequacyReport | CIReport,
) -> list[QualityEvidenceItem]:
    if stage not in _QUALITY_STAGES:
        raise ValueError(f"Unsupported quality-assistance stage: {stage}")
    if stage == "static_gate":
        assert isinstance(artifact, StaticReport)
        items = _static_evidence_items(artifact)
    elif stage == "adequacy":
        assert isinstance(artifact, AdequacyReport)
        items = _adequacy_evidence_items(artifact)
    else:
        assert isinstance(artifact, CIReport)
        items = _ci_evidence_items(artifact)
    return items[:_MAX_EVIDENCE_ITEMS] or [
        QualityEvidenceItem(
            id=f"{stage}.gate",
            detail="The deterministic quality gate rejected this run without a detailed finding.",
        )
    ]


def validate_quality_repair_brief(
    brief: QualityRepairBrief,
    stage: QualityGateStage,
    attempt: int,
    source_fingerprint: str,
    items: list[QualityEvidenceItem],
) -> bool:
    allowed_ids = {item.id for item in items}
    return bool(
        brief.stage == stage
        and brief.attempt == attempt
        and brief.source_fingerprint == source_fingerprint
        and brief.summary.strip()
        and any(action.strip() for action in brief.recommended_actions)
        and any(evidence_id.strip() for evidence_id in brief.cited_evidence_ids)
        and set(brief.cited_evidence_ids).issubset(allowed_ids)
    )


def validate_review_assistant_report(
    report: ReviewAssistantReport,
    evidence: EvidenceBundle,
) -> bool:
    """Accept only reports bound to this evidence and grounded in changed lines."""

    if report.evidence_fingerprint != evidence.fingerprint:
        return False
    if not report.summary.strip() or not report.change_summary.strip():
        return False

    changed_files = set(evidence.impl.files_changed)
    changed_lines = changed_line_locations(evidence.impl.diff)
    for finding in report.findings:
        if finding.file not in changed_files or finding.line_end < finding.line_start:
            return False
        available_lines = changed_lines.get(finding.file, set())
        if not available_lines:
            return False
        if any(line not in available_lines for line in range(finding.line_start, finding.line_end + 1)):
            return False
    return True


def redact_model(model: ModelT) -> ModelT:
    """Apply persisted-data redaction and revalidate the same model type."""

    payload = redact_obj(model.model_dump(mode="json"))
    return cast(ModelT, type(model).model_validate(payload))


def _guarded_model_output(
    *,
    label: str,
    generate: Callable[[], ModelT],
    validate: Callable[[ModelT], bool],
) -> ModelT | None:
    """Keep generation, redaction, and grounding in one fail-soft boundary."""

    try:
        candidate = redact_model(generate())
        return candidate if validate(candidate) else None
    except Exception as exc:  # noqa: BLE001 - advisory output must remain non-fatal.
        # Do not include the exception message because provider/model failures
        # can contain unredacted payload fragments. The exception class still
        # makes programming regressions visible instead of silently swallowing
        # every failure at the stage call site.
        _LOGGER.warning("Discarded %s after %s.", label, type(exc).__name__)
        return None


def changed_line_locations(diff: str) -> dict[str, set[int]]:
    """Return newly-added line numbers per file from a git-style unified diff."""

    locations: dict[str, set[int]] = {}
    current_file: str | None = None
    current_new_line: int | None = None

    for line in diff.splitlines():
        if line.startswith("+++ "):
            current_file = normalize_diff_path(line[4:])
            if current_file is not None:
                locations.setdefault(current_file, set())
            current_new_line = None
            continue

        match = _HUNK_RE.match(line)
        if match:
            current_new_line = int(match.group("line"))
            continue
        if current_file is None or current_new_line is None:
            continue
        if line.startswith("+") and not line.startswith("+++"):
            locations[current_file].add(current_new_line)
            current_new_line += 1
        elif line.startswith("-") and not line.startswith("---"):
            continue
        elif line.startswith(" "):
            current_new_line += 1
    return locations


def _static_evidence_items(report: StaticReport) -> list[QualityEvidenceItem]:
    items: list[QualityEvidenceItem] = []
    if not report.lint_ok:
        items.append(QualityEvidenceItem("static.lint", "Lint or syntax verification failed."))
    if not report.type_ok:
        items.append(QualityEvidenceItem("static.type", "Type verification failed."))
    for kind, findings in (
        ("sast", report.sast_findings),
        ("sca", report.sca_findings),
        ("license", report.license_findings),
        ("secret", report.secret_findings),
    ):
        for index, finding in enumerate(findings, start=1):
            items.append(QualityEvidenceItem(f"static.{kind}.{index}", _safe_detail(finding)))
    for index, tool in enumerate(report.tool_reports, start=1):
        if not tool.passed:
            items.append(_tool_evidence("static", index, tool))
    for index, tool_name in enumerate(report.unavailable_tools, start=1):
        items.append(
            QualityEvidenceItem(
                f"static.unavailable.{index}",
                _safe_detail(f"Required or configured tool unavailable: {tool_name}"),
            )
        )
    return items


def _adequacy_evidence_items(report: AdequacyReport) -> list[QualityEvidenceItem]:
    items = [
        QualityEvidenceItem(
            "adequacy.coverage",
            _safe_detail(
                "coverage_before="
                f"{report.coverage_before:.2f}; coverage_after={report.coverage_after:.2f}; "
                f"threshold={report.threshold:.2f}"
            ),
        )
    ]
    if report.mutation_score is not None:
        items.append(
            QualityEvidenceItem(
                "adequacy.mutation",
                _safe_detail(f"mutation_score={report.mutation_score:.2f}; threshold={report.threshold:.2f}"),
            )
        )
    for index, tool in enumerate(report.tool_reports, start=1):
        if not tool.passed:
            items.append(_tool_evidence("adequacy", index, tool))
    return items


def _ci_evidence_items(report: CIReport) -> list[QualityEvidenceItem]:
    items: list[QualityEvidenceItem] = []
    for index, (name, passed) in enumerate(sorted(report.checks.items()), start=1):
        if not passed:
            items.append(
                QualityEvidenceItem(
                    f"ci.check.{_safe_id(name)}.{index}",
                    _safe_detail(f"Failed check: {name}"),
                )
            )
    for index, detail in enumerate(report.details, start=1):
        items.append(QualityEvidenceItem(f"ci.detail.{index}", _safe_detail(detail)))
    for index, run in enumerate(report.check_runs, start=1):
        if run.get("conclusion") not in {None, "success"}:
            name = str(run.get("name") or f"run-{index}")
            conclusion = str(run.get("conclusion"))
            items.append(
                QualityEvidenceItem(
                    f"ci.run.{_safe_id(name)}.{index}",
                    _safe_detail(f"Check run {name} concluded {conclusion}."),
                )
            )
    return items


def _tool_evidence(prefix: str, index: int, tool: ToolReport) -> QualityEvidenceItem:
    excerpts = [*tool.findings[:3]]
    output = tool.stderr or tool.stdout
    if output:
        excerpts.append("\n".join(output.splitlines()[-12:]))
    detail = f"Tool {tool.name} failed"
    if tool.exit_code is not None:
        detail += f" (exit={tool.exit_code})"
    if excerpts:
        detail += ": " + " | ".join(excerpts)
    return QualityEvidenceItem(f"{prefix}.tool.{_safe_id(tool.name)}.{index}", _safe_detail(detail))


def _format_deterministic_feedback(
    stage: QualityGateStage,
    items: list[QualityEvidenceItem],
) -> str:
    lines = [
        f"QUALITY GATE REJECTED: {stage}",
        "The original deterministic tools remain authoritative. Do not bypass policy, scanning, tests, or review.",
        "EVIDENCE:",
    ]
    lines.extend(f"- [{item.id}] {item.detail}" for item in items)
    lines.append("Repair only the cited issue(s), then rerun the same deterministic gate.")
    return "\n".join(lines)


def _format_advisory_feedback(feedback: str, brief: QualityRepairBrief) -> str:
    lines = [
        feedback,
        "",
        "MODEL REPAIR BRIEF (advisory; it does not change the rejected gate):",
        brief.summary.strip(),
        "Recommended actions:",
    ]
    lines.extend(f"- {action}" for action in brief.recommended_actions[:8])
    if brief.test_gaps:
        lines.append("Test gaps:")
        lines.extend(f"- {gap}" for gap in brief.test_gaps[:8])
    lines.append("Cited deterministic evidence: " + ", ".join(brief.cited_evidence_ids))
    return "\n".join(lines)


def _quality_source_fingerprint(
    stage: QualityGateStage,
    items: list[QualityEvidenceItem],
) -> str:
    material = {
        "stage": stage,
        "evidence": [item.as_payload() for item in items],
    }
    encoded = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _safe_id(value: str) -> str:
    normalized = re.sub(r"[^a-zA-Z0-9_.-]+", "-", value).strip("-.")
    return normalized or "item"


def _safe_detail(value: str) -> str:
    redacted = redact_text(value)
    if len(redacted) <= _MAX_DETAIL_CHARS:
        return redacted
    return redacted[:_MAX_DETAIL_CHARS] + "…"
