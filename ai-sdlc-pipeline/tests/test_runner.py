from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pipeline.contracts import AcceptanceCriterion, Gate, Plan, Spec, Task
from pipeline.storage import SQLiteLedger
from tests.support import copy_toy_service, process_runner


class RunnerTests(unittest.TestCase):
    def test_ledger_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ledger = SQLiteLedger(Path(tmp) / "ledger.sqlite3")
            self.assertIsNone(ledger.load_state("missing"))

    def test_runner_build_state_contains_index(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            target_repo = copy_toy_service(tmp_path)
            runner = process_runner(tmp_path, target_repo)
            state = runner.build_state(
                "Add pagination to list tasks",
                scenario="pagination",
                auto_approve=False,
            )
            self.assertTrue(state.index)
            self.assertEqual("spec", state.current_stage)

    def test_spec_stage_rejects_test_file_used_as_named_test(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            target_repo = copy_toy_service(tmp_path)
            runner = process_runner(tmp_path, target_repo)
            state = runner.build_state("Remove pagination from list tasks")
            for mapped_test in ("tests/test_service.py", "test_new_behavior.py"):
                with self.subTest(mapped_test=mapped_test):
                    file_only_spec = Spec(
                        goal="Remove pagination",
                        acceptance_criteria=[
                            AcceptanceCriterion(
                                id="AC-1",
                                statement="The task list no longer uses pagination",
                                testable=True,
                                maps_to_test=mapped_test,
                            )
                        ],
                        confidence=1.0,
                    )

                    result = runner._stage("spec").verify(file_only_spec, state)

                    self.assertEqual(Gate.REJECTED, result.gate)
                    self.assertIn(
                        f"AC-1 maps to a test file instead of a named test: {mapped_test}",
                        result.verifier_report["errors"],
                    )
                    self.assertIn("instead of a named test", result.feedback or "")

    def test_spec_stage_accepts_path_qualified_named_test(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            target_repo = copy_toy_service(tmp_path)
            runner = process_runner(tmp_path, target_repo)
            state = runner.build_state("Remove pagination from list tasks")
            qualified_spec = Spec(
                goal="Remove pagination",
                acceptance_criteria=[
                    AcceptanceCriterion(
                        id="AC-1",
                        statement="The task list no longer uses pagination",
                        testable=True,
                        maps_to_test=(
                            "tests/test_service.py::AppTests::test_list_tasks_returns_array"
                        ),
                    )
                ],
                confidence=1.0,
            )

            result = runner._stage("spec").verify(qualified_spec, state)

            self.assertEqual(Gate.AUTO_PASS, result.gate)

    def test_plan_stage_rejects_ungrounded_symbol(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            target_repo = copy_toy_service(tmp_path)
            runner = process_runner(tmp_path, target_repo)
            state = runner.build_state("Add pagination to list tasks", scenario="pagination")
            state = state.model_copy(
                update={
                    "spec": Spec(
                        goal="Add pagination",
                        acceptance_criteria=[
                            AcceptanceCriterion(
                                id="AC-1",
                                statement="Pagination works",
                                testable=True,
                            )
                        ],
                    )
                }
            )
            bad_plan = Plan(
                tasks=[
                    Task(
                        file="src/toy_service/service.py",
                        symbol="TaskService.missing_method",
                        change_type="modify",
                        why="exercise grounding gate",
                    )
                ]
            )

            result = runner._stage("plan").verify(bad_plan, state)

            self.assertEqual(Gate.REJECTED, result.gate)
            self.assertIn(
                "src/toy_service/service.py:TaskService.missing_method",
                result.verifier_report["ungrounded_symbols"],
            )

    def test_plan_stage_accepts_generated_grounded_plan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            target_repo = copy_toy_service(tmp_path)
            runner = process_runner(tmp_path, target_repo)
            state = runner.build_state("Add pagination to list tasks", scenario="pagination")
            spec_result = runner._stage("spec").run(state)
            state = state.model_copy(update={"spec": spec_result.artifact})

            result = runner._stage("plan").run(state)

            self.assertEqual(Gate.AUTO_PASS, result.gate)
            self.assertIn(
                "src/toy_service/service.py:TaskService.list_tasks",
                result.verifier_report["grounded_symbols"],
            )

    def test_plan_stage_rejects_missing_acceptance_criterion_test_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            target_repo = copy_toy_service(tmp_path)
            runner = process_runner(tmp_path, target_repo)
            state = runner.build_state("Add pagination to list tasks", scenario="pagination")
            state = state.model_copy(
                update={
                    "spec": Spec(
                        goal="Add pagination",
                        acceptance_criteria=[
                            AcceptanceCriterion(
                                id="AC-1",
                                statement="Pagination works",
                                testable=True,
                                maps_to_test="test_list_tasks_pagination_happy_path",
                            )
                        ],
                        confidence=1.0,
                    )
                }
            )
            plan_without_mapping = Plan(
                tasks=[
                    Task(
                        file="tests/test_service.py",
                        symbol=None,
                        change_type="test",
                        why="add coverage",
                    )
                ],
                test_plan=["python -m unittest discover -s tests -p test*.py"],
            )

            result = runner._stage("plan").verify(plan_without_mapping, state)

            self.assertEqual(Gate.REJECTED, result.gate)
            self.assertEqual(
                ["AC-1 (expected test_list_tasks_pagination_happy_path)"],
                result.verifier_report["missing_acceptance_criteria"],
            )
            self.assertIn("expected test_list_tasks_pagination_happy_path", result.feedback or "")

    def test_plan_stage_rejects_invented_or_unlinked_test_tasks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            target_repo = copy_toy_service(tmp_path)
            runner = process_runner(tmp_path, target_repo)
            state = runner.build_state("Add pagination to list tasks", scenario="pagination")
            state = state.model_copy(
                update={
                    "spec": Spec(
                        goal="Add pagination",
                        acceptance_criteria=[
                            AcceptanceCriterion(
                                id="AC-1",
                                statement="Pagination works",
                                testable=True,
                                maps_to_test="test_pagination",
                            )
                        ],
                        confidence=1.0,
                    )
                }
            )
            invented_path = Plan(
                tasks=[
                    Task(
                        file="made/test_pagination.py",
                        symbol="test_pagination",
                        change_type="test",
                        why="claim coverage",
                    )
                ],
                acceptance_criteria_coverage={"AC-1": "test_pagination"},
            )
            unlinked_symbol = Plan(
                tasks=[
                    Task(
                        file="tests/test_service.py",
                        symbol="test_something_else",
                        change_type="test",
                        why="unrelated coverage",
                    )
                ],
                acceptance_criteria_coverage={"AC-1": "test_pagination"},
            )

            invented_result = runner._stage("plan").verify(invented_path, state)
            unlinked_result = runner._stage("plan").verify(unlinked_symbol, state)

            self.assertEqual(
                ["made/test_pagination.py"],
                invented_result.verifier_report["invalid_test_files"],
            )
            self.assertFalse(invented_result.verifier_report["has_test_task"])
            self.assertEqual(
                ["AC-1=test_pagination"],
                unlinked_result.verifier_report["unmapped_acceptance_tests"],
            )

    def test_plan_stage_tolerates_case_and_whitespace_in_test_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            target_repo = copy_toy_service(tmp_path)
            runner = process_runner(tmp_path, target_repo)
            state = runner.build_state("Add pagination to list tasks", scenario="pagination")
            state = state.model_copy(
                update={
                    "spec": Spec(
                        goal="Add pagination",
                        acceptance_criteria=[
                            AcceptanceCriterion(
                                id="AC-1",
                                statement="Pagination works",
                                testable=True,
                                maps_to_test="Test_Pagination",
                            )
                        ],
                        confidence=1.0,
                    )
                }
            )
            equivalent_plan = Plan(
                tasks=[
                    Task(
                        file="tests/test_service.py",
                        symbol=" TEST_PAGINATION ",
                        change_type="test",
                        why="cover AC-1",
                    )
                ],
                acceptance_criteria_coverage={"AC-1": " test_pagination "},
            )

            result = runner._stage("plan").verify(equivalent_plan, state)

            self.assertEqual(Gate.AUTO_PASS, result.gate)

    def test_plan_stage_feedback_requires_full_qualified_test_task_symbol(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            target_repo = copy_toy_service(tmp_path)
            runner = process_runner(tmp_path, target_repo)
            state = runner.build_state("Add pagination to list tasks", scenario="pagination")
            state = state.model_copy(
                update={
                    "spec": Spec(
                        goal="Add pagination",
                        acceptance_criteria=[
                            AcceptanceCriterion(
                                id="AC-1",
                                statement="Pagination works",
                                testable=True,
                                maps_to_test="AppTests.test_pagination",
                            )
                        ],
                        confidence=1.0,
                    )
                }
            )
            leaf_only_plan = Plan(
                tasks=[
                    Task(
                        file="tests/test_service.py",
                        symbol="test_pagination",
                        change_type="test",
                        why="cover AC-1",
                    )
                ],
                acceptance_criteria_coverage={"AC-1": "AppTests.test_pagination"},
            )

            result = runner._stage("plan").verify(leaf_only_plan, state)

            self.assertEqual(Gate.REJECTED, result.gate)
            self.assertEqual(
                ["AC-1=AppTests.test_pagination"],
                result.verifier_report["unmapped_acceptance_tests"],
            )
            self.assertIn("copy the full mapped test name", result.feedback or "")
            self.assertIn("must not become test_example", result.feedback or "")

    def test_plan_stage_feedback_preserves_path_qualified_spec_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            target_repo = copy_toy_service(tmp_path)
            runner = process_runner(tmp_path, target_repo)
            state = runner.build_state("Remove pagination from list tasks")
            expected_test = "tests/test_service.py::AppTests::test_list_tasks_returns_array"
            state = state.model_copy(
                update={
                    "spec": Spec(
                        goal="Remove pagination",
                        acceptance_criteria=[
                            AcceptanceCriterion(
                                id="AC-1",
                                statement="The task list returns an array",
                                testable=True,
                                maps_to_test=expected_test,
                            )
                        ],
                        confidence=1.0,
                    )
                }
            )
            rewritten_plan = Plan(
                tasks=[
                    Task(
                        file="tests/test_service.py",
                        symbol="AppTests.test_list_tasks_returns_array",
                        change_type="test",
                        why="cover AC-1",
                    )
                ],
                acceptance_criteria_coverage={
                    "AC-1": "AppTests.test_list_tasks_returns_array"
                },
            )

            result = runner._stage("plan").verify(rewritten_plan, state)

            self.assertEqual(Gate.REJECTED, result.gate)
            self.assertEqual(
                [
                    "AC-1=AppTests.test_list_tasks_returns_array "
                    f"(expected {expected_test})"
                ],
                result.verifier_report["mismatched_acceptance_criteria"],
            )
            self.assertIn(
                "acceptance_criteria_coverage must copy each Spec maps_to_test value exactly",
                result.feedback or "",
            )
            self.assertIn("preserving any path", result.feedback or "")


if __name__ == "__main__":
    unittest.main()
