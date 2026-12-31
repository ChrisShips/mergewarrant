from __future__ import annotations

from pathlib import Path

from ..assistance import quality_repair_feedback
from ..contracts import Gate, StaticReport, StageResult
from ..state import PipelineState
from .base import Stage


class StaticGateStage(Stage[StaticReport]):
    name = "static_gate"
    artifact_field = "static_report"

    def generate(self, state: PipelineState) -> StaticReport:
        # A missing tool is an environment fault: stop here rather than reject and
        # ask the model to repair code that was never scanned.
        self.services.scanner.preflight()
        sandbox = Path(state.sandbox_path) if state.sandbox_path else Path(state.target_repo)
        return self.services.scanner.run_static_checks(sandbox)

    def verify(self, artifact: StaticReport, state: PipelineState) -> StageResult[StaticReport]:
        if artifact.clean:
            return StageResult(ok=True, artifact=artifact, gate=Gate.AUTO_PASS)
        feedback, brief = quality_repair_feedback("static_gate", artifact, state, self.services.llm)
        if brief is not None:
            state.repair_briefs = [*state.repair_briefs, brief]
        return StageResult(
            ok=False,
            artifact=artifact,
            gate=Gate.REJECTED,
            feedback=feedback,
        )
