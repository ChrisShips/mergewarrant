from __future__ import annotations

from pathlib import Path
import re
from typing import TypedDict

from ..contracts import Gate, Plan, StageResult
from ..state import PipelineState
from .base import Stage


class PlanGroundingReport(TypedDict):
    task_count: int
    grounded_files: list[str]
    grounded_symbols: list[str]
    missing_files: list[str]
    ungrounded_symbols: list[str]
    missing_acceptance_criteria: list[str]
    mismatched_acceptance_criteria: list[str]
    invalid_test_files: list[str]
    unmapped_acceptance_tests: list[str]
    has_test_task: bool


class PlanStage(Stage[Plan]):
    name = "plan"
    artifact_field = "plan"

    def generate(self, state: PipelineState) -> Plan:
        assert state.spec is not None
        planning_intent = " ".join(
            part for part in (state.intent, state.scenario or "") if part
        )
        return self.services.llm.generate_plan(
            planning_intent,
            state.spec,
            state.index,
            feedback=state.last_feedback,
        )

    def verify(self, artifact: Plan, state: PipelineState) -> StageResult[Plan]:
        if not artifact.tasks:
            return StageResult(
                ok=False,
                artifact=artifact,
                gate=Gate.REJECTED,
                feedback="Plan is empty.",
            )

        report = self._grounding_report(artifact, state)
        if (
            not report["missing_files"]
            and not report["ungrounded_symbols"]
            and not report["missing_acceptance_criteria"]
            and not report["mismatched_acceptance_criteria"]
            and not report["invalid_test_files"]
            and not report["unmapped_acceptance_tests"]
            and report["has_test_task"]
        ):
            return StageResult(
                ok=True,
                artifact=artifact,
                verifier_report=dict(report),
                gate=Gate.AUTO_PASS,
            )

        feedback_parts: list[str] = []
        if report["missing_files"]:
            feedback_parts.append(f"missing files: {', '.join(report['missing_files'])}")
        if report["ungrounded_symbols"]:
            feedback_parts.append(f"ungrounded symbols: {', '.join(report['ungrounded_symbols'])}")
        if report["missing_acceptance_criteria"]:
            feedback_parts.append(
                "acceptance criteria without a planned test: "
                + ", ".join(report["missing_acceptance_criteria"])
            )
        if report["mismatched_acceptance_criteria"]:
            feedback_parts.append(
                "acceptance-criterion test mapping mismatch "
                "(acceptance_criteria_coverage must copy each Spec maps_to_test value exactly, "
                "preserving any path, class/suite prefix, dots and '::' separators): "
                + ", ".join(report["mismatched_acceptance_criteria"])
            )
        if report["invalid_test_files"]:
            feedback_parts.append(
                "test tasks outside recognized test paths: "
                + ", ".join(report["invalid_test_files"])
            )
        if report["unmapped_acceptance_tests"]:
            feedback_parts.append(
                "acceptance tests without a matching test-task symbol "
                "(each change_type='test' task must copy the full mapped test name, including any "
                "path, class or suite prefix and '::' separators; for example, AppTests.test_example "
                "must not become test_example, and tests/test_service.py::AppTests::test_example "
                "must not become AppTests.test_example): "
                + ", ".join(report["unmapped_acceptance_tests"])
            )
        if not report["has_test_task"]:
            feedback_parts.append("plan has no test task")
        return StageResult(
            ok=False,
            artifact=artifact,
            verifier_report=dict(report),
            gate=Gate.REJECTED,
            feedback="Plan grounding failed; " + "; ".join(feedback_parts),
        )

    def _grounding_report(self, plan: Plan, state: PipelineState) -> PlanGroundingReport:
        repo_path = Path(state.target_repo)
        files_from_index = {entry.file for entry in state.index}
        symbols_by_file: dict[str, set[str]] = {}
        for entry in state.index:
            symbols_by_file.setdefault(entry.file, set()).add(entry.symbol)

        grounded_files: list[str] = []
        grounded_symbols: list[str] = []
        missing_files: list[str] = []
        ungrounded_symbols: list[str] = []
        invalid_test_files: list[str] = []
        test_task_symbols: set[str] = set()
        has_test_task = False

        for task in plan.tasks:
            normalized_file = self._normalize_task_file(task.file)
            if normalized_file is None:
                missing_files.append(task.file)
                continue

            file_exists = normalized_file in files_from_index or (repo_path / normalized_file).is_file()
            if task.change_type == "test":
                if not self._is_recognized_test_path(normalized_file, file_exists=file_exists):
                    invalid_test_files.append(normalized_file)
                    continue
                has_test_task = True
                if task.symbol and task.symbol.strip():
                    test_task_symbols.add(self._normalize_test_name(task.symbol))
            elif task.change_type != "add" and not file_exists:
                missing_files.append(normalized_file)
                continue
            grounded_files.append(normalized_file)

            if task.symbol and task.change_type in {"modify", "delete"}:
                if self._symbol_exists(task.symbol, normalized_file, symbols_by_file):
                    grounded_symbols.append(f"{normalized_file}:{task.symbol}")
                else:
                    ungrounded_symbols.append(f"{normalized_file}:{task.symbol}")

        missing_criteria, mismatched_criteria, unmapped_tests = self._acceptance_criteria_coverage(
            plan,
            state,
            test_task_symbols,
        )
        return {
            "task_count": len(plan.tasks),
            "grounded_files": sorted(set(grounded_files)),
            "grounded_symbols": sorted(set(grounded_symbols)),
            "missing_files": sorted(set(missing_files)),
            "ungrounded_symbols": sorted(set(ungrounded_symbols)),
            "missing_acceptance_criteria": missing_criteria,
            "mismatched_acceptance_criteria": mismatched_criteria,
            "invalid_test_files": sorted(set(invalid_test_files)),
            "unmapped_acceptance_tests": unmapped_tests,
            "has_test_task": has_test_task,
        }

    def _acceptance_criteria_coverage(
        self,
        plan: Plan,
        state: PipelineState,
        test_task_symbols: set[str],
    ) -> tuple[list[str], list[str], list[str]]:
        assert state.spec is not None
        missing: list[str] = []
        mismatched: list[str] = []
        unmapped: list[str] = []
        for criterion in state.spec.acceptance_criteria:
            expected_test = (criterion.maps_to_test or "").strip()
            actual_test = plan.acceptance_criteria_coverage.get(criterion.id, "").strip()
            if not actual_test:
                suffix = f" (expected {expected_test})" if expected_test else ""
                missing.append(f"{criterion.id}{suffix}")
                continue
            if expected_test and self._normalize_test_name(actual_test) != self._normalize_test_name(
                expected_test
            ):
                mismatched.append(f"{criterion.id}={actual_test} (expected {expected_test})")
            if self._normalize_test_name(actual_test) not in test_task_symbols:
                unmapped.append(f"{criterion.id}={actual_test}")
        return sorted(missing), sorted(mismatched), sorted(unmapped)

    @staticmethod
    def _normalize_test_name(test_name: str) -> str:
        return re.sub(r"\s+", "", test_name).casefold()

    @staticmethod
    def _is_recognized_test_path(file_name: str, *, file_exists: bool) -> bool:
        path = Path(file_name)
        directory_parts = {part.casefold() for part in path.parts[:-1]}
        if directory_parts.intersection({"test", "tests", "__tests__"}):
            return True
        if not file_exists:
            return False
        name = path.name.casefold()
        return bool(
            name.startswith(("test_", "test-"))
            or re.search(r"(?:^|[._-])(?:test|spec)(?:[._-]|$)", name)
        )

    def _normalize_task_file(self, task_file: str) -> str | None:
        normalized = task_file.replace("\\", "/").strip()
        path = Path(normalized)
        if not normalized or path.is_absolute() or ":" in normalized or ".." in path.parts:
            return None
        return path.as_posix()

    def _symbol_exists(
        self,
        symbol: str,
        task_file: str,
        symbols_by_file: dict[str, set[str]],
    ) -> bool:
        file_symbols = symbols_by_file.get(task_file, set())
        if symbol in file_symbols:
            return True
        if "." not in symbol:
            return False
        parent, leaf = symbol.split(".", maxsplit=1)
        return parent in file_symbols and leaf in file_symbols
