from __future__ import annotations

from pathlib import Path

from ..contracts import Gate, Spec, StageResult
from ..retrieval import CodeRetriever
from ..state import PipelineState
from .base import Stage


class SpecStage(Stage[Spec]):
    name = "spec"
    artifact_field = "spec"

    def generate(self, state: PipelineState) -> Spec:
        feedback_parts = [*state.spec_clarifications]
        if state.last_feedback:
            feedback_parts.append(state.last_feedback)
        feedback = "\n\n".join(part.strip() for part in feedback_parts if part.strip()) or None
        return self.services.llm.generate_spec(
            state.intent,
            feedback=feedback,
            index=state.index,
            scenario=state.scenario,
            retrieved=self._code_context(state, feedback),
        )

    def _code_context(self, state: PipelineState, feedback: str | None) -> dict[str, str]:
        """Retrieve real file contents so the model can settle its own questions.

        The symbol index carries names only, which leaves the model no way to
        answer questions about existing shapes and behaviour, so it parks them
        in ``open_questions`` and the run stops for a human. Retrieval keeps
        spec grounded in the repository; it does not relax the clarification
        gate in ``verify``.
        """
        budget = self.services.settings.spec_context_max_bytes
        root = self._context_root(state)
        if budget <= 0 or root is None:
            return {}
        query = "\n".join(
            part.strip()
            for part in (state.intent, state.scenario, feedback)
            if part and part.strip()
        )
        return CodeRetriever(root).retrieve(
            query,
            budget_bytes=budget,
            per_file_bytes=min(8000, budget),
            include_unscored=True,
        )

    @staticmethod
    def _context_root(state: PipelineState) -> Path | None:
        for candidate in (state.sandbox_path, state.target_repo):
            if candidate and Path(candidate).is_dir():
                return Path(candidate)
        return None

    def verify(self, artifact: Spec, state: PipelineState) -> StageResult[Spec]:
        errors: list[str] = []
        criterion_ids: set[str] = set()
        for criterion in artifact.acceptance_criteria:
            criterion_id = criterion.id.strip()
            if not criterion_id:
                errors.append("acceptance criterion has an empty id")
            elif criterion_id in criterion_ids:
                errors.append(f"duplicate acceptance criterion id: {criterion_id}")
            criterion_ids.add(criterion_id)
            if len(criterion.statement.strip()) < 3:
                errors.append(f"{criterion_id or '<empty>'} has no observable statement")
            if not criterion.testable:
                errors.append(f"{criterion_id or '<empty>'} is not marked testable")
            mapped_test = (criterion.maps_to_test or "").strip()
            if not mapped_test:
                errors.append(f"{criterion_id or '<empty>'} has no mapped test")
            elif self._is_file_only_test_mapping(mapped_test, state):
                errors.append(
                    f"{criterion_id or '<empty>'} maps to a test file instead of a named test: "
                    f"{mapped_test}"
                )

        if not artifact.acceptance_criteria:
            errors.append("spec has no acceptance criteria")
        if errors:
            return StageResult(
                ok=False,
                artifact=artifact,
                gate=Gate.REJECTED,
                verifier_report={"errors": errors},
                feedback="Specification validation failed: " + "; ".join(errors),
            )

        questions = [question.strip() for question in artifact.open_questions if question.strip()]
        if questions or artifact.confidence < 0.6:
            reasons: list[str] = []
            if questions:
                reasons.append("Open questions:\n" + "\n".join(f"- {question}" for question in questions))
            if artifact.confidence < 0.6:
                reasons.append(f"Model confidence is {artifact.confidence:.2f}, below the 0.60 auto-pass threshold.")
            return StageResult(
                ok=False,
                artifact=artifact,
                gate=Gate.NEEDS_HUMAN,
                verifier_report={
                    "acceptance_criteria": sorted(criterion_ids),
                    "open_questions": questions,
                    "confidence": artifact.confidence,
                },
                feedback="Specification clarification required.\n" + "\n".join(reasons),
            )

        return StageResult(
            ok=True,
            artifact=artifact,
            gate=Gate.AUTO_PASS,
            verifier_report={
                "acceptance_criteria": sorted(criterion_ids),
                "mapped_tests": sorted(
                    criterion.maps_to_test or "" for criterion in artifact.acceptance_criteria
                ),
                "confidence": artifact.confidence,
            },
        )

    @staticmethod
    def _is_file_only_test_mapping(mapped_test: str, state: PipelineState) -> bool:
        """Reject a test file used as if it were a concrete test identifier.

        A path-qualified node ID such as ``tests/test_api.py::AppTests::test_list``
        is valid; a bare ``tests/test_api.py`` is not. Besides checking files in
        the repository, recognize common source/test suffixes so a planned new
        test file cannot bypass the same requirement merely because it does not
        exist yet.
        """
        normalized = mapped_test.strip().replace("\\", "/")
        if "::" in normalized or "#" in normalized:
            return False

        indexed_files = {entry.file.replace("\\", "/") for entry in state.index}
        if normalized in indexed_files:
            return True

        relative = Path(normalized)
        if not relative.is_absolute():
            for root_value in (state.sandbox_path, state.target_repo):
                if root_value and (Path(root_value) / relative).is_file():
                    return True

        source_suffixes = {
            ".py",
            ".js",
            ".jsx",
            ".ts",
            ".tsx",
            ".java",
            ".go",
            ".rs",
            ".rb",
            ".php",
            ".cs",
            ".kt",
            ".swift",
        }
        return relative.suffix.casefold() in source_suffixes
