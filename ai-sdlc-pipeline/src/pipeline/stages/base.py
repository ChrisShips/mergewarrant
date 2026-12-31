from __future__ import annotations

from abc import ABC, abstractmethod
import time
from typing import Generic, TYPE_CHECKING

from ..contracts import A, Gate, StageResult
from ..observability import span

if TYPE_CHECKING:
    from ..runner import RuntimeServices
    from ..state import PipelineState


class Stage(ABC, Generic[A]):
    name: str
    artifact_field: str
    max_attempts: int = 3

    def __init__(self, services: "RuntimeServices") -> None:
        self.services = services

    @abstractmethod
    def generate(self, state: "PipelineState") -> A:
        raise NotImplementedError

    @abstractmethod
    def verify(self, artifact: A, state: "PipelineState") -> StageResult[A]:
        raise NotImplementedError

    def run(self, state: "PipelineState") -> StageResult[A]:
        attempt = state.attempts.get(self.name, 0) + 1
        start = time.perf_counter()
        with span(f"stage.{self.name}", run_id=state.run_id, attempt=attempt):
            artifact = self.generate(state)
            result = self.verify(artifact, state)
            if result.ok is None:
                result.ok = result.gate is not Gate.REJECTED
            if result.trace_id is None:
                result.trace_id = state.trace_id or state.run_id
            result.duration_s = round(time.perf_counter() - start, 3)
            return result
