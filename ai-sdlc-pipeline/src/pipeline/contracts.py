from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, Field

POLICY_VERSION = "v1"


class AcceptanceCriterion(BaseModel):
    id: str
    statement: str
    testable: bool
    maps_to_test: str | None = None


class Spec(BaseModel):
    goal: str
    acceptance_criteria: list[AcceptanceCriterion] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    out_of_scope: list[str] = Field(default_factory=list)
    risk_level: Literal["low", "medium", "high"] = "medium"
    # A specification is a model-generated candidate until deterministic
    # validation accepts it.  Keeping assumptions/questions in the artifact
    # makes an ambiguity visible and resumable instead of silently guessed.
    assumptions: list[str] = Field(default_factory=list)
    open_questions: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class Task(BaseModel):
    file: str
    symbol: str | None = None
    change_type: Literal["add", "modify", "delete", "test"]
    why: str


class Plan(BaseModel):
    tasks: list[Task] = Field(default_factory=list)
    test_plan: list[str] = Field(default_factory=list)
    blast_radius: Literal["small", "medium", "large"] = "small"
    # Keys are Spec.acceptance_criteria IDs and values are their planned test
    # names. The plan gate verifies this mapping and requires each value as a
    # test-task symbol under a recognized test path rather than trusting a
    # model's `testable=true` label alone.
    acceptance_criteria_coverage: dict[str, str] = Field(default_factory=dict)


class IndexEntry(BaseModel):
    file: str
    symbol: str
    kind: str
    line: int
    language: str = "python"


class TestResults(BaseModel):
    passed: int = 0
    failed: int = 0
    errors: int = 0
    skipped: int = 0
    added: int = 0
    failures: list[str] = Field(default_factory=list)
    command: str | None = None
    stdout: str = ""
    stderr: str = ""
    duration_s: float | None = None
    report_path: str | None = None


class PatchProposal(BaseModel):
    unified_diff: str
    files_changed: list[str] = Field(default_factory=list)
    tests_to_run: list[str] = Field(default_factory=list)
    rationale: str = ""
    raw_response: str | None = None


class RepairAttempt(BaseModel):
    iteration: int
    action: Literal["propose", "apply_failed", "tests_failed", "tests_passed", "no_strategy"]
    files_changed: list[str] = Field(default_factory=list)
    passed: bool = False
    failures: list[str] = Field(default_factory=list)
    feedback: str | None = None


class ImplFailure(BaseModel):
    """Why implementation produced nothing testable.

    A patch that never applied is not a failing test suite: no test ran at all.
    Keeping the two apart stops the ledger, the console and the repair feedback
    from reporting a fabricated test failure. ``kind`` doubles as the stage
    failure class recorded by the runner.
    """

    kind: Literal["patch_apply_failed", "no_coding_strategy", "repair_budget_exhausted"]
    detail: str
    diagnostics: list[str] = Field(default_factory=list)


class Impl(BaseModel):
    branch: str
    commit_sha: str | None = None
    diff: str = ""
    files_changed: list[str] = Field(default_factory=list)
    test_results: TestResults = Field(default_factory=TestResults)
    iterations: int = 1
    patch_proposal: PatchProposal | None = None
    repair_history: list[RepairAttempt] = Field(default_factory=list)
    failure: ImplFailure | None = None


class ToolReport(BaseModel):
    name: str
    command: str
    available: bool = True
    passed: bool = True
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    duration_s: float | None = None
    report_path: str | None = None
    findings: list[str] = Field(default_factory=list)


class StaticReport(BaseModel):
    lint_ok: bool = True
    type_ok: bool = True
    sast_findings: list[str] = Field(default_factory=list)
    sca_findings: list[str] = Field(default_factory=list)
    license_findings: list[str] = Field(default_factory=list)
    secret_findings: list[str] = Field(default_factory=list)
    unavailable_tools: list[str] = Field(default_factory=list)
    tool_reports: list[ToolReport] = Field(default_factory=list)

    @property
    def clean(self) -> bool:
        return self.lint_ok and self.type_ok and not (
            self.sast_findings
            or self.sca_findings
            or self.license_findings
            or self.secret_findings
        )


class AdequacyReport(BaseModel):
    coverage_before: float = 0.0
    coverage_after: float = 0.0
    mutation_score: float | None = None
    threshold: float = 0.70
    coverage_report_path: str | None = None
    tool_reports: list[ToolReport] = Field(default_factory=list)

    @property
    def adequate(self) -> bool:
        mutation_ok = self.mutation_score is None or self.mutation_score >= self.threshold
        coverage_target = max(self.coverage_before, self.threshold)
        return self.coverage_after >= coverage_target and mutation_ok


QualityGateStage = Literal["static_gate", "adequacy", "ci"]


class QualityRepairBrief(BaseModel):
    """Advisory model analysis for a deterministic quality-gate rejection.

    The brief is deliberately separate from a gate report: it may guide the
    next repair attempt, but it cannot change whether the original tools pass.
    Evidence IDs are validated against the deterministic report that triggered
    the brief before it is retained or fed to the coding agent.
    """

    stage: QualityGateStage
    attempt: int = Field(ge=1)
    source_fingerprint: str
    summary: str
    root_causes: list[str] = Field(default_factory=list)
    recommended_actions: list[str] = Field(default_factory=list)
    test_gaps: list[str] = Field(default_factory=list)
    cited_evidence_ids: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class CIReport(BaseModel):
    status: Literal["passed", "failed", "skipped"] = "skipped"
    checks: dict[str, bool] = Field(default_factory=dict)
    details: list[str] = Field(default_factory=list)
    head_sha: str | None = None
    check_runs: list[dict[str, Any]] = Field(default_factory=list)


class ReleasePlan(BaseModel):
    environment: str = "local-staging"
    canary_percent: int = 10
    health_checks: list[str] = Field(default_factory=list)
    rollback_plan: str = "Revert local merge marker and preserve evidence bundle."
    simulated: bool = True


class ReviewFinding(BaseModel):
    """A grounded, advisory finding for a human reviewer."""

    severity: Literal["low", "medium", "high"] = "medium"
    category: Literal[
        "requirements",
        "correctness",
        "security",
        "testing",
        "compatibility",
        "maintainability",
    ] = "correctness"
    summary: str
    file: str
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    suggested_question: str | None = None


class ReviewAssistantReport(BaseModel):
    """A model-produced reading aid bound to exactly one evidence bundle."""

    evidence_fingerprint: str
    summary: str
    change_summary: str
    findings: list[ReviewFinding] = Field(default_factory=list)
    review_questions: list[str] = Field(default_factory=list)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class ReviewTicket(BaseModel):
    fingerprint: str
    evidence_summary: str
    approved: bool | None = None
    reason: str | None = None
    provider: str | None = None
    repo: str | None = None
    pr_number: int | None = None
    pr_url: str | None = None
    base_ref: str | None = None
    head_ref: str | None = None
    head_sha: str | None = None
    assistant_report: ReviewAssistantReport | None = None


class ReviewDecision(BaseModel):
    approved: bool
    fingerprint: str
    reason: str | None = None


class LearningReport(BaseModel):
    summary: str
    promoted_to_golden: bool = False


class PolicyDecision(BaseModel):
    allowed: bool
    policy_version: str
    risk_level: Literal["low", "medium", "high"] = "low"
    violations: list[str] = Field(default_factory=list)
    required_checks: list[str] = Field(default_factory=list)
    required_reviewers: list[str] = Field(default_factory=list)
    changed_files: list[str] = Field(default_factory=list)
    changed_lines: int = 0


class ArtifactRecord(BaseModel):
    name: str
    path: str
    sha256: str
    kind: str = "json"
    size_bytes: int = 0


class ArtifactManifest(BaseModel):
    run_id: str
    artifacts: list[ArtifactRecord] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class LLMCallRecord(BaseModel):
    provider: str = "glm"
    protocol: Literal["anthropic", "openai"] = "anthropic"
    model: str
    prompt_version: str = "v1"
    latency_s: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None
    estimated_cost_usd: float | None = None
    attempts: int = 1
    schema_name: str | None = None
    schema_valid: bool = True
    error: str | None = None


class EvidenceBundle(BaseModel):
    run_id: str
    intent: str
    spec: Spec
    plan: Plan
    impl: Impl
    static_report: StaticReport
    adequacy: AdequacyReport
    ci_report: CIReport | None = None
    release_plan: ReleasePlan | None = None
    risk_score: float
    fingerprint: str
    trace_id: str
    policy_version: str = POLICY_VERSION
    review_metadata: dict[str, Any] = Field(default_factory=dict)
    policy_decision: PolicyDecision | None = None
    artifact_manifest: ArtifactManifest | None = None
    llm_calls: list[LLMCallRecord] = Field(default_factory=list)
    repair_briefs: list[QualityRepairBrief] = Field(default_factory=list)
    sandbox_isolation: str = "process"


class RunRecord(BaseModel):
    run_id: str
    intent: str
    outcome: Literal["merged", "ready_to_merge", "rejected", "reverted", "incident", "failed", "running"]
    per_stage_timing: dict[str, float] = Field(default_factory=dict)
    cost_usd: float | None = None
    evidence_path: str | None = None
    model: str | None = None
    prompt_version: str | None = None
    token_usage: dict[str, int] = Field(default_factory=dict)
    attempts: dict[str, int] = Field(default_factory=dict)
    failure_reasons: list[str] = Field(default_factory=list)
    sandbox_isolation: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class Gate(str, Enum):
    AUTO_PASS = "auto_pass"
    NEEDS_HUMAN = "needs_human"
    REJECTED = "rejected"


class StageAttempt(BaseModel):
    """An immutable record of one graph-node execution.

    The record is retained in the durable pipeline state so that a resumed run
    can explain both the failure and the routing decision that followed it.
    """

    stage: str
    attempt: int
    outcome: Literal["passed", "rejected", "exception", "waiting"]
    route: Literal["advance", "retry_current", "rework_implement", "wait_human", "fail"]
    feedback: str | None = None
    failure_class: str | None = None
    duration_s: float | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


A = TypeVar("A", bound=BaseModel)


class StageResult(BaseModel, Generic[A]):
    ok: bool | None = None
    artifact: A | None = None
    verifier_report: dict[str, Any] = Field(default_factory=dict)
    gate: Gate
    feedback: str | None = None
    trace_id: str | None = None
    duration_s: float | None = None


def compute_fingerprint(commit_sha: str, policy_version: str = POLICY_VERSION) -> str:
    return hashlib.sha256(f"{commit_sha}|{policy_version}".encode("utf-8")).hexdigest()


def compute_evidence_fingerprint(
    commit_sha: str,
    policy_version: str,
    evidence_sha: str | None = None,
) -> str:
    material = "|".join(part for part in (commit_sha, policy_version, evidence_sha or "") if part)
    return hashlib.sha256(material.encode("utf-8")).hexdigest()
