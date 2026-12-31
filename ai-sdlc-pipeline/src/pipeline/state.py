from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from .contracts import (
    AdequacyReport,
    ArtifactManifest,
    CIReport,
    EvidenceBundle,
    Gate,
    Impl,
    IndexEntry,
    LearningReport,
    Plan,
    ReleasePlan,
    ReviewDecision,
    ReviewTicket,
    LLMCallRecord,
    PatchProposal,
    PolicyDecision,
    QualityRepairBrief,
    Spec,
    StaticReport,
    StageAttempt,
)


class PipelineState(BaseModel):
    intent: str
    target_repo: str
    run_id: str
    scenario: str | None = None

    spec: Spec | None = None
    # Preserve explicit answers to model-raised requirement questions across
    # the guarded `resume-spec` path.
    spec_clarifications: list[str] = Field(default_factory=list)
    plan: Plan | None = None
    index: list[IndexEntry] = Field(default_factory=list)
    patch_proposal: PatchProposal | None = None
    impl: Impl | None = None
    static_report: StaticReport | None = None
    adequacy: AdequacyReport | None = None
    evidence: EvidenceBundle | None = None
    policy_decision: PolicyDecision | None = None
    artifact_manifest: ArtifactManifest | None = None
    llm_calls: list[LLMCallRecord] = Field(default_factory=list)
    review_ticket: ReviewTicket | None = None
    review_decision: ReviewDecision | None = None
    auto_approve: bool = False
    ci_report: CIReport | None = None
    release_plan: ReleasePlan | None = None
    learning_report: LearningReport | None = None
    # Advisory diagnostics for the current implementation attempt. They are
    # repair context and evidence, never a source of pass/fail decisions, and
    # upstream rework invalidates them before final evidence assembly.
    repair_briefs: list[QualityRepairBrief] = Field(default_factory=list)
    sandbox_path: str | None = None
    sandbox_isolation: str = "process"
    merged_files: list[str] = Field(default_factory=list)

    current_stage: str = "spec"
    last_gate: Gate | None = None
    attempts: dict[str, int] = Field(default_factory=dict)
    execution_history: list[StageAttempt] = Field(default_factory=list)
    last_feedback: str | None = None
    retry_class: str | None = None
    retry_delay_seconds: float | None = None
    next_action: Literal[
        "advance",
        "retry_current",
        "rework_implement",
        "wait_human",
        "fail",
    ] = "advance"
    trace_id: str | None = None
    status: Literal[
        "running",
        "awaiting_human",
        "merged",
        "ready_to_merge",
        "rejected",
        "failed",
        "released",
    ] = "running"
    per_stage_timing: dict[str, float] = Field(default_factory=dict)
