from __future__ import annotations

from pathlib import Path

from ..contracts import Gate, Impl, ImplFailure, RepairAttempt, StageResult
from ..repair import RepairLoop
from ..state import PipelineState
from .base import Stage


class ImplementStage(Stage[Impl]):
    name = "implement"
    artifact_field = "impl"

    def generate(self, state: PipelineState) -> Impl:
        assert state.spec is not None
        assert state.plan is not None
        sandbox = Path(state.sandbox_path) if state.sandbox_path else Path(state.target_repo)
        repo_adapter = self.services.repo
        coding_agent = self.services.coding_agent
        if coding_agent is not None:
            loop = RepairLoop(coding_agent, repo_adapter, self.services.settings)
            return loop.run(
                sandbox,
                state.intent,
                state.spec,
                state.plan,
                state.index,
                initial_feedback=state.last_feedback,
            )
        # Offline path: only deterministic strategies (e.g. the pagination demo).
        impl = repo_adapter.apply_plan(
            sandbox,
            state.intent,
            state.spec,
            state.plan,
            feedback=state.last_feedback,
        )
        if not impl.files_changed:
            reason = (
                "No offline coding strategy for this intent. Configure an LLM coding agent "
                "(PIPELINE_CODING_AGENT=claude_patch + ANTHROPIC_API_KEY, "
                "PIPELINE_CODING_AGENT=qwen_patch + DASHSCOPE_API_KEY, or "
                "PIPELINE_CODING_AGENT=glm_patch + ZAI_API_KEY) to generate patches."
            )
            impl.repair_history = [RepairAttempt(iteration=0, action="no_strategy", feedback=reason)]
            impl.failure = ImplFailure(kind="no_coding_strategy", detail=reason)
            return impl
        impl.test_results = repo_adapter.run_tests(sandbox)
        return impl

    def verify(self, artifact: Impl, state: PipelineState) -> StageResult[Impl]:
        # A patch that never applied leaves empty test results, so the typed
        # failure has to be checked as well or an unimplemented change would
        # look like a clean test run.
        if (
            artifact.failure is None
            and artifact.test_results.failed == 0
            and artifact.test_results.errors == 0
        ):
            return StageResult(ok=True, artifact=artifact, gate=Gate.AUTO_PASS)
        return StageResult(
            ok=False,
            artifact=artifact,
            gate=Gate.REJECTED,
            feedback=self._failure_feedback(artifact),
        )

    def _failure_feedback(self, artifact: Impl) -> str:
        failure = artifact.failure
        if failure is not None:
            if failure.kind == "no_coding_strategy":
                return failure.detail
            # Say plainly that no test ran: reporting this as a failed test
            # sends the reader looking for a broken assertion that never existed.
            parts = [
                f"No patch applied after {artifact.iterations} repair attempt(s); "
                f"no tests were executed. {failure.detail}".strip()
            ]
            parts.extend(f"DIAGNOSIS: {item}" for item in failure.diagnostics[:3])
            return "\n".join(parts)
        tr = artifact.test_results
        detail = "; ".join(tr.failures[:3]) if tr.failures else ""
        base = f"{tr.failed} tests failed; {tr.errors} errors after {artifact.iterations} repair attempt(s)."
        return f"{base} {detail}".strip()
