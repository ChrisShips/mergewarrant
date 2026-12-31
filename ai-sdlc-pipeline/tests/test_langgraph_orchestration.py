from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pipeline.adapters import AdapterSet
from pipeline.adapters.local import default_adapters, LocalLLMAdapter
from pipeline.contracts import (
    Impl,
    ImplFailure,
    PatchProposal,
    Plan,
    StageAttempt,
    Task,
    TestResults,
)
from pipeline.runner import PipelineRunner
from pipeline.settings import Settings
from pipeline.state import PipelineState
from tests.support import copy_toy_service


class FlakyPlanLLM(LocalLLMAdapter):
    def __init__(self, fail_plan: bool = True) -> None:
        super().__init__()
        self.fail_plan = fail_plan

    def generate_plan(self, intent, spec, index, feedback=None):
        if self.fail_plan:
            return Plan(
                tasks=[
                    Task(
                        file="missing/not-real.py",
                        symbol="not_real",
                        change_type="modify",
                        why="exercise graph retry routing",
                    )
                ]
            )
        return super().generate_plan(intent, spec, index, feedback=feedback)


class TransientPlanLLM(LocalLLMAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0

    def generate_plan(self, intent, spec, index, feedback=None):
        self.calls += 1
        if self.calls == 1:
            raise ConnectionError("simulated provider outage")
        return super().generate_plan(intent, spec, index, feedback=feedback)


def make_runner(
    workspace: Path,
    target_repo: Path,
    llm: LocalLLMAdapter,
    settings: Settings,
) -> PipelineRunner:
    defaults = default_adapters(
        workspace_root=workspace,
        ledger_path=workspace / settings.ledger_path,
        settings=settings,
    )
    adapters = AdapterSet(
        llm=llm,
        repo=defaults.repo,
        scanner=defaults.scanner,
        review=defaults.review,
        release=defaults.release,
        ledger=defaults.ledger,
        coding_agent=defaults.coding_agent,
    )
    return PipelineRunner(
        workspace_root=workspace,
        target_repo=target_repo,
        settings=settings,
        adapters=adapters,
    )


class LangGraphOrchestrationTests(unittest.TestCase):
    def test_transient_node_exception_is_retried_within_the_graph(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            runner = make_runner(
                workspace,
                target_repo,
                TransientPlanLLM(),
                Settings(sandbox_mode="process", max_attempts=2, retry_backoff_seconds=(0.0,)),
            )
            state = runner.build_state(
                "Add pagination to list tasks",
                scenario="pagination",
                auto_approve=True,
            )

            result = runner.run_pipeline(state)

            self.assertEqual("merged", result.status)
            plan_attempts = [item for item in result.execution_history if item.stage == "plan"]
            self.assertEqual("exception", plan_attempts[0].outcome)
            self.assertEqual("retry_current", plan_attempts[0].route)
            self.assertEqual("transient_exception", plan_attempts[0].failure_class)

    def test_rejected_plan_retries_only_the_plan_node(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            llm = FlakyPlanLLM(fail_plan=True)
            runner = make_runner(
                workspace,
                target_repo,
                llm,
                Settings(sandbox_mode="process", max_attempts=2, retry_backoff_seconds=(0.0,)),
            )
            state = runner.build_state(
                "Add pagination to list tasks",
                scenario="pagination",
                auto_approve=True,
            )

            # The first generated plan fails grounding, while the second
            # receives feedback and succeeds. This exercises LangGraph's
            # retry_wait -> dispatch -> plan conditional edge.
            original_generate_plan = llm.generate_plan
            calls = 0

            def generate_plan_once_bad(*args, **kwargs):
                nonlocal calls
                calls += 1
                if calls == 2:
                    llm.fail_plan = False
                return original_generate_plan(*args, **kwargs)

            llm.generate_plan = generate_plan_once_bad  # type: ignore[method-assign]
            result = runner.run_pipeline(state)

            self.assertEqual("merged", result.status)
            self.assertEqual(1, result.attempts["spec"])
            self.assertEqual(2, result.attempts["plan"])
            plan_attempts = [item for item in result.execution_history if item.stage == "plan"]
            self.assertEqual(["retry_current", "advance"], [item.route for item in plan_attempts])

    def test_manual_retry_resets_the_requested_stage_budget(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            llm = FlakyPlanLLM(fail_plan=True)
            runner = make_runner(
                workspace,
                target_repo,
                llm,
                Settings(sandbox_mode="process", max_attempts=1, retry_backoff_seconds=(0.0,)),
            )
            state = runner.build_state(
                "Add pagination to list tasks",
                scenario="pagination",
                auto_approve=True,
            )

            failed = runner.run_pipeline(state)
            self.assertEqual("failed", failed.status)
            self.assertEqual(1, failed.attempts["plan"])
            self.assertTrue(Path(failed.sandbox_path or "").exists())

            llm.fail_plan = False
            retried = runner.retry_stage(
                failed.run_id,
                "plan",
                reason="repository context corrected",
            )

            self.assertEqual("merged", retried.status)
            self.assertEqual(1, retried.attempts["plan"])
            plan_attempts = [item for item in retried.execution_history if item.stage == "plan"]
            self.assertEqual(2, len(plan_attempts))

    def test_resume_drives_an_interrupted_run_to_completion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            runner = make_runner(
                workspace,
                target_repo,
                LocalLLMAdapter(),
                Settings(sandbox_mode="process", max_attempts=2, retry_backoff_seconds=(0.0,)),
            )
            state = runner.build_state(
                "Add pagination to list tasks",
                scenario="pagination",
                auto_approve=True,
            )
            # Simulate a process that started the run and died before finishing:
            # only the initial running checkpoint is in the ledger.
            runner.persist_checkpoint(state)

            resumed = runner.resume_run(state.run_id)

            self.assertEqual("merged", resumed.status)
            self.assertTrue(resumed.execution_history)

    def test_resume_returns_a_terminal_run_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            runner = make_runner(
                workspace,
                target_repo,
                LocalLLMAdapter(),
                Settings(sandbox_mode="process", max_attempts=2, retry_backoff_seconds=(0.0,)),
            )
            state = runner.build_state(
                "Add pagination to list tasks",
                scenario="pagination",
                auto_approve=True,
            )
            merged = runner.run_pipeline(state)
            self.assertEqual("merged", merged.status)
            history_len = len(merged.execution_history)

            # Resuming a completed run must not re-execute any stage.
            again = runner.resume_run(merged.run_id)
            self.assertEqual("merged", again.status)
            self.assertEqual(history_len, len(again.execution_history))

    def test_terminal_failure_is_recorded_with_its_reason(self) -> None:
        """A blocked run must explain itself durably.

        Without a run record, a failed run leaves nothing behind but a
        checkpoint, so every reader can say that it stopped but not why.
        """
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            settings = Settings(sandbox_mode="process", max_attempts=1)
            runner = make_runner(workspace, target_repo, FlakyPlanLLM(fail_plan=True), settings)
            state = runner.build_state(
                "Add pagination to list tasks",
                scenario="pagination",
                auto_approve=True,
            )

            result = runner.run_pipeline(state)

            self.assertEqual("failed", result.status)
            record = runner.adapters.ledger.load_run_record(result.run_id)
            self.assertIsNotNone(record)
            assert record is not None
            self.assertEqual("failed", record.outcome)
            self.assertEqual([result.last_feedback], record.failure_reasons)
            self.assertTrue(record.failure_reasons[0])

    def test_terminal_failure_without_feedback_falls_back_to_the_failure_class(self) -> None:
        state_fields = {
            "intent": "Add pagination to list tasks",
            "target_repo": "/tmp/toy-service",
            "run_id": "run-no-feedback",
            "status": "failed",
        }
        state = PipelineState(
            **state_fields,
            execution_history=[
                StageAttempt(
                    stage="implement",
                    attempt=1,
                    outcome="rejected",
                    route="fail",
                    failure_class="repair_budget_exhausted",
                )
            ],
        )

        self.assertEqual(
            ["implement: repair_budget_exhausted"],
            PipelineRunner._failure_reasons(state, shipped=False),
        )
        self.assertEqual([], PipelineRunner._failure_reasons(state, shipped=True))

    def test_blocked_implementation_is_classified_by_what_actually_blocked_it(self) -> None:
        """A diff that never applied and a suite that failed need different responses.

        Reporting both as ``repair_budget_exhausted`` sent operators looking for
        a broken assertion when the patch had never been applied at all.
        """
        base = {
            "intent": "Add pagination to list tasks",
            "target_repo": "/tmp/toy-service",
            "run_id": "run-implement-class",
        }

        def failure_class(impl: Impl) -> str:
            return PipelineRunner._implement_failure_class(PipelineState(**base, impl=impl))

        self.assertEqual(
            "patch_apply_failed",
            failure_class(
                Impl(
                    branch="ai/test",
                    failure=ImplFailure(kind="patch_apply_failed", detail="git apply failed"),
                )
            ),
        )
        self.assertEqual(
            "no_coding_strategy",
            failure_class(
                Impl(
                    branch="ai/test",
                    failure=ImplFailure(kind="no_coding_strategy", detail="no offline strategy"),
                )
            ),
        )
        # Tests that ran and failed keep the existing class.
        self.assertEqual(
            "repair_budget_exhausted",
            failure_class(
                Impl(
                    branch="ai/test",
                    test_results=TestResults(failed=2, failures=["FAIL: test_x"]),
                )
            ),
        )

    def test_allowed_policy_keeps_the_implement_rejection_reason(self) -> None:
        """An allowed patch is not a verdict on the implementation.

        Policy evaluation runs inside the implement node, after the stage has
        already rejected the attempt; clearing the feedback there erased the
        only record of why the run stopped.
        """
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            runner = make_runner(
                workspace,
                target_repo,
                LocalLLMAdapter(),
                Settings(sandbox_mode="process", max_attempts=1),
            )
            state = runner.build_state("Add pagination to list tasks", scenario="pagination")
            diff = (
                "diff --git a/src/toy_service/service.py b/src/toy_service/service.py\n"
                "--- a/src/toy_service/service.py\n"
                "+++ b/src/toy_service/service.py\n"
                "@@ -1,2 +1,2 @@\n"
                "-old\n"
                "+new\n"
            )
            proposal = PatchProposal(
                unified_diff=diff,
                files_changed=["src/toy_service/service.py"],
            )
            reason = "1 tests failed; 0 errors after 3 repair attempt(s). git apply --check failed"
            rejected = state.model_copy(
                update={
                    "impl": Impl(
                        branch="ai/test",
                        diff=diff,
                        files_changed=["src/toy_service/service.py"],
                        patch_proposal=proposal,
                        test_results=TestResults(failed=1, failures=["git apply --check failed"]),
                    ),
                    "patch_proposal": proposal,
                    "last_feedback": reason,
                }
            )

            evaluated, policy_rejected = runner._evaluate_policy_after_implement(rejected)

            self.assertFalse(policy_rejected)
            assert evaluated.policy_decision is not None
            self.assertTrue(evaluated.policy_decision.allowed)
            self.assertEqual(reason, evaluated.last_feedback)


if __name__ == "__main__":
    unittest.main()
