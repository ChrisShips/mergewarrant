from __future__ import annotations

from pathlib import Path

from ..assistance import quality_repair_feedback
from ..contracts import AdequacyReport, Gate, StageResult
from ..state import PipelineState
from .base import Stage


class AdequacyStage(Stage[AdequacyReport]):
    name = "adequacy"
    artifact_field = "adequacy"

    def generate(self, state: PipelineState) -> AdequacyReport:
        assert state.impl is not None
        sandbox = Path(state.sandbox_path) if state.sandbox_path else Path(state.target_repo)
        return self.services.scanner.run_adequacy_checks(sandbox, state.impl, state.impl.test_results)

    def verify(self, artifact: AdequacyReport, state: PipelineState) -> StageResult[AdequacyReport]:
        if artifact.adequate:
            return StageResult(ok=True, artifact=artifact, gate=Gate.AUTO_PASS)
        feedback, brief = quality_repair_feedback("adequacy", artifact, state, self.services.llm)
        if brief is not None:
            state.repair_briefs = [*state.repair_briefs, brief]
        return StageResult(
            ok=False,
            artifact=artifact,
            gate=Gate.REJECTED,
            feedback=feedback,
        )
