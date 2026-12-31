from __future__ import annotations

from ..contracts import Gate, LearningReport, StageResult
from ..state import PipelineState
from .base import Stage


class LearnStage(Stage[LearningReport]):
    name = "learn"
    artifact_field = "learning_report"

    def generate(self, state: PipelineState) -> LearningReport:
        assert state.evidence is not None
        return self.services.llm.generate_learning_report(state.evidence)

    def verify(self, artifact: LearningReport, state: PipelineState) -> StageResult[LearningReport]:
        if artifact.summary:
            return StageResult(ok=True, artifact=artifact, gate=Gate.AUTO_PASS)
        return StageResult(
            ok=False,
            artifact=artifact,
            gate=Gate.REJECTED,
            feedback="Learning report is empty.",
        )
