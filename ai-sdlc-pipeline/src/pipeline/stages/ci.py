from __future__ import annotations

from pathlib import Path

from ..assistance import (
    deterministic_quality_feedback,
    is_transient_ci_failure,
    quality_repair_feedback,
)
from ..contracts import CIReport, Gate, StageResult
from ..state import PipelineState
from .base import Stage


class CIStage(Stage[CIReport]):
    name = "ci"
    artifact_field = "ci_report"

    def generate(self, state: PipelineState) -> CIReport:
        sandbox = Path(state.sandbox_path) if state.sandbox_path else Path(state.target_repo)
        assert state.impl is not None
        assert state.static_report is not None
        assert state.adequacy is not None
        return self.services.scanner.run_ci_checks(sandbox, state.impl, state.static_report, state.adequacy)

    def verify(self, artifact: CIReport, state: PipelineState) -> StageResult[CIReport]:
        if artifact.status == "passed":
            return StageResult(ok=True, artifact=artifact, gate=Gate.AUTO_PASS)
        if is_transient_ci_failure(artifact):
            feedback = deterministic_quality_feedback("ci", artifact)
            return StageResult(
                ok=False,
                artifact=artifact,
                gate=Gate.REJECTED,
                feedback=feedback + "\nTransient CI failure detected; retry CI without model repair advice.",
            )
        feedback, brief = quality_repair_feedback("ci", artifact, state, self.services.llm)
        if brief is not None:
            state.repair_briefs = [*state.repair_briefs, brief]
        return StageResult(
            ok=False,
            artifact=artifact,
            gate=Gate.REJECTED,
            feedback=feedback,
        )
