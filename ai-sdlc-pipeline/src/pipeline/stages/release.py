from __future__ import annotations

from ..contracts import Gate, ReleasePlan, StageResult
from ..state import PipelineState
from .base import Stage


class ReleaseStage(Stage[ReleasePlan]):
    name = "release"
    artifact_field = "release_plan"

    def generate(self, state: PipelineState) -> ReleasePlan:
        assert state.evidence is not None
        return self.services.release.prepare_release(state.evidence)

    def verify(self, artifact: ReleasePlan, state: PipelineState) -> StageResult[ReleasePlan]:
        if artifact.simulated:
            return StageResult(ok=True, artifact=artifact, gate=Gate.AUTO_PASS)
        return StageResult(
            ok=False,
            artifact=artifact,
            gate=Gate.REJECTED,
            feedback="Release plan must remain simulated in offline mode.",
        )
