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
from pipeline.adapters.base import ReviewAdapter
from pipeline.adapters.local import LocalLLMAdapter, LocalReviewAdapter, default_adapters
from pipeline.assistance import (
    QualityEvidenceItem,
    changed_line_locations,
    quality_evidence_items,
    validate_quality_repair_brief,
)
from pipeline.contracts import (
    AcceptanceCriterion,
    AdequacyReport,
    CIReport,
    EvidenceBundle,
    Gate,
    Impl,
    Plan,
    QualityRepairBrief,
    ReviewAssistantReport,
    ReviewFinding,
    ReviewTicket,
    Spec,
    StaticReport,
    StageResult,
    Task,
    TestResults,
)
from pipeline.runner import PipelineRunner
from pipeline.settings import Settings
from pipeline.state import PipelineState
from tests.support import copy_toy_service


def spec() -> Spec:
    return Spec(
        goal="Add a safe example",
        acceptance_criteria=[
            AcceptanceCriterion(
                id="AC-1",
                statement="The endpoint returns the requested result.",
                testable=True,
                maps_to_test="test_requested_result",
            )
        ],
        confidence=1.0,
    )


def plan() -> Plan:
    return Plan(
        tasks=[
            Task(file="src/example.py", symbol="value", change_type="modify", why="implement request"),
            Task(
                file="tests/test_example.py",
                symbol="test_requested_result",
                change_type="test",
                why="cover AC-1",
            ),
        ],
        test_plan=["python -m unittest discover -s tests -p test*.py"],
        acceptance_criteria_coverage={"AC-1": "test_requested_result"},
    )


def impl() -> Impl:
    return Impl(
        branch="ai/test",
        commit_sha="abc123",
        files_changed=["src/example.py"],
        diff=(
            "diff --git a/src/example.py b/src/example.py\n"
            "--- a/src/example.py\n"
            "+++ b/src/example.py\n"
            "@@ -1 +1 @@\n"
            "-return old\n"
            "+return new\n"
        ),
        test_results=TestResults(passed=1),
    )


class ClarifyingLLM(LocalLLMAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.spec_inputs: list[tuple[list[object] | None, str | None, str | None]] = []
        self.spec_contexts: list[dict[str, str] | None] = []

    def generate_spec(self, intent, feedback=None, index=None, scenario=None, retrieved=None):
        self.spec_inputs.append((index, scenario, feedback))
        self.spec_contexts.append(retrieved)
        if not feedback:
            return Spec(
                goal=intent,
                acceptance_criteria=[
                    AcceptanceCriterion(
                        id="AC-1",
                        statement="The API has an explicitly selected response format.",
                        testable=True,
                        maps_to_test="test_selected_response_format",
                    )
                ],
                open_questions=["Should the response use the existing page envelope?"],
                confidence=0.40,
            )
        return super().generate_spec(intent, feedback=feedback, index=index, scenario=scenario)


class RecordingRepairLLM(LocalLLMAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.repair_stages: list[str] = []

    def generate_repair_brief(self, **kwargs):
        self.repair_stages.append(kwargs["stage"])
        return super().generate_repair_brief(**kwargs)


class UngroundedRepairLLM(LocalLLMAdapter):
    def generate_repair_brief(self, **kwargs):
        return QualityRepairBrief(
            stage=kwargs["stage"],
            attempt=kwargs["attempt"],
            source_fingerprint=kwargs["source_fingerprint"],
            summary="This must be discarded because its citation is invented.",
            recommended_actions=["Do something."],
            cited_evidence_ids=["invented.evidence"],
            confidence=1.0,
        )


class SecretBearingRepairLLM(LocalLLMAdapter):
    def generate_repair_brief(self, **kwargs):
        return QualityRepairBrief(
            stage=kwargs["stage"],
            attempt=kwargs["attempt"],
            source_fingerprint=kwargs["source_fingerprint"],
            summary="token=repair-secret-value must never reach the checkpoint.",
            recommended_actions=["Remove token=repair-secret-value from the diagnostic output."],
            cited_evidence_ids=[item["id"] for item in kwargs["evidence_items"]],
            confidence=1.0,
        )


class BrokenRepairRedactionLLM(LocalLLMAdapter):
    def generate_repair_brief(self, **kwargs):
        del kwargs
        return object()


class GroundedReviewLLM(LocalLLMAdapter):
    def generate_review_assistant_report(self, evidence: EvidenceBundle) -> ReviewAssistantReport:
        return ReviewAssistantReport(
            evidence_fingerprint=evidence.fingerprint,
            summary="One changed line deserves a human compatibility check.",
            change_summary="The return value changes in src/example.py.",
            findings=[
                ReviewFinding(
                    severity="medium",
                    category="compatibility",
                    summary="Confirm callers accept the changed return value.",
                    file="src/example.py",
                    line_start=1,
                    line_end=1,
                    suggested_question="Is the changed return value backward compatible?",
                )
            ],
            review_questions=["Does AC-1 cover the compatibility expectation?"],
            confidence=0.90,
        )


class UngroundedReviewLLM(LocalLLMAdapter):
    def generate_review_assistant_report(self, evidence: EvidenceBundle) -> ReviewAssistantReport:
        return ReviewAssistantReport(
            evidence_fingerprint=evidence.fingerprint,
            summary="This finding is ungrounded.",
            change_summary="Unrelated file.",
            findings=[
                ReviewFinding(
                    summary="Invented source location.",
                    file="src/not-changed.py",
                    line_start=1,
                    line_end=1,
                )
            ],
            confidence=1.0,
        )


class SecretBearingReviewLLM(LocalLLMAdapter):
    def generate_review_assistant_report(self, evidence: EvidenceBundle) -> ReviewAssistantReport:
        return ReviewAssistantReport(
            evidence_fingerprint=evidence.fingerprint,
            summary="token=review-secret-value must never reach the review ticket.",
            change_summary="No findings; ask the human to inspect the change.",
            confidence=1.0,
        )


class BrokenReviewRedactionLLM(LocalLLMAdapter):
    def generate_review_assistant_report(self, evidence: EvidenceBundle):
        del evidence
        return object()


class CountingReviewLLM(LocalLLMAdapter):
    def __init__(self) -> None:
        super().__init__()
        self.review_calls = 0

    def generate_review_assistant_report(self, evidence: EvidenceBundle) -> ReviewAssistantReport:
        self.review_calls += 1
        return super().generate_review_assistant_report(evidence)


class RecordingReviewAdapter(LocalReviewAdapter):
    def __init__(self, *, fail_attach: bool = False) -> None:
        self.fail_attach = fail_attach
        self.create_calls = 0
        self.attach_calls = 0

    def create_ticket(self, evidence: EvidenceBundle) -> ReviewTicket:
        self.create_calls += 1
        return super().create_ticket(evidence)

    def attach_assistant_report(
        self,
        ticket: ReviewTicket,
        report: ReviewAssistantReport,
    ) -> ReviewTicket:
        self.attach_calls += 1
        if self.fail_attach:
            raise RuntimeError("simulated attach programming failure")
        return super().attach_assistant_report(ticket, report)


def make_runner(
    workspace: Path,
    target_repo: Path,
    llm: LocalLLMAdapter,
    review: ReviewAdapter | None = None,
) -> PipelineRunner:
    settings = Settings(sandbox_mode="process", retry_backoff_seconds=(0.0,))
    defaults = default_adapters(
        workspace_root=workspace,
        ledger_path=workspace / settings.ledger_path,
        settings=settings,
    )
    adapters = AdapterSet(
        llm=llm,
        repo=defaults.repo,
        scanner=defaults.scanner,
        review=review or defaults.review,
        release=defaults.release,
        ledger=defaults.ledger,
        coding_agent=defaults.coding_agent,
    )
    return PipelineRunner(workspace_root=workspace, target_repo=target_repo, settings=settings, adapters=adapters)


class ModelAssistanceTests(unittest.TestCase):
    def test_spec_clarification_pauses_then_reenters_verified_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            llm = ClarifyingLLM()
            runner = make_runner(workspace, target_repo, llm)

            awaiting = runner.run_pipeline(
                runner.build_state(
                    "Add pagination to list tasks",
                    scenario="pagination",
                    auto_approve=True,
                )
            )

            self.assertEqual("awaiting_human", awaiting.status)
            self.assertEqual("spec", awaiting.current_stage)
            self.assertTrue(awaiting.spec and awaiting.spec.open_questions)
            self.assertNotIn("plan", awaiting.attempts)
            self.assertTrue(llm.spec_inputs[0][0])
            self.assertEqual("pagination", llm.spec_inputs[0][1])
            # Spec must see real file contents, not just the symbol index, so
            # the model can settle shape questions the index cannot answer.
            context = llm.spec_contexts[0] or {}
            self.assertIn("src/toy_service/api.py", context)
            self.assertIn("def list_tasks", context["src/toy_service/api.py"])

            completed = runner.resume_spec(
                awaiting.run_id,
                "Yes. Keep the existing page envelope and CRUD semantics.",
            )

            self.assertEqual("merged", completed.status)
            self.assertEqual(
                ["Yes. Keep the existing page envelope and CRUD semantics."],
                completed.spec_clarifications,
            )
            self.assertEqual("spec_clarification", awaiting.execution_history[-1].failure_class)

    def test_quality_gate_briefs_are_grounded_advisory_repair_context(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            llm = RecordingRepairLLM()
            runner = make_runner(workspace, target_repo, llm)
            state = PipelineState(
                intent="Add example",
                target_repo=str(target_repo),
                run_id="quality-brief",
                spec=spec(),
                plan=plan(),
                impl=impl(),
            )

            static_result = runner._stage("static_gate").verify(
                StaticReport(lint_ok=False, sast_findings=["src/example.py: syntax issue"]),
                state,
            )
            adequacy_result = runner._stage("adequacy").verify(
                AdequacyReport(coverage_after=0.50, threshold=0.70),
                state,
            )
            ci_result = runner._stage("ci").verify(
                CIReport(status="failed", checks={"quality": False}, details=["quality failed"]),
                state,
            )

            self.assertEqual("static_gate", state.repair_briefs[0].stage)
            self.assertEqual(["static_gate", "adequacy", "ci"], llm.repair_stages)
            self.assertIn("MODEL REPAIR BRIEF", static_result.feedback or "")
            self.assertIn("[static.sast.1]", static_result.feedback or "")
            self.assertIn("[adequacy.coverage]", adequacy_result.feedback or "")
            self.assertIn("[ci.check.quality.1]", ci_result.feedback or "")
            self.assertFalse(static_result.ok)
            self.assertFalse(adequacy_result.ok)
            self.assertFalse(ci_result.ok)

            captured = runner._capture_stage_artifacts("ci", ci_result, state)
            self.assertIsNotNone(captured.artifact_manifest)
            self.assertIn(
                "repair-briefs.json",
                [item.name for item in captured.artifact_manifest.artifacts],
            )

    def test_ungrounded_repair_brief_is_discarded_without_weakening_gate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            runner = make_runner(workspace, target_repo, UngroundedRepairLLM())
            state = PipelineState(
                intent="Add example",
                target_repo=str(target_repo),
                run_id="bad-brief",
                spec=spec(),
                plan=plan(),
                impl=impl(),
            )

            result = runner._stage("static_gate").verify(
                StaticReport(lint_ok=False, sast_findings=["src/example.py: syntax issue"]),
                state,
            )

            self.assertEqual([], state.repair_briefs)
            self.assertNotIn("MODEL REPAIR BRIEF", result.feedback or "")
            self.assertIn("[static.sast.1]", result.feedback or "")

    def test_advisory_redaction_failure_is_nonfatal_and_observable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            repair_runner = make_runner(workspace, target_repo, BrokenRepairRedactionLLM())
            repair_state = PipelineState(
                intent="Add example",
                target_repo=str(target_repo),
                run_id="broken-repair-redaction",
                spec=spec(),
                plan=plan(),
                impl=impl(),
            )

            with self.assertLogs("pipeline.assistance", level="WARNING") as repair_logs:
                repair_result = repair_runner._stage("static_gate").verify(
                    StaticReport(lint_ok=False),
                    repair_state,
                )

            self.assertEqual([], repair_state.repair_briefs)
            self.assertIn("AttributeError", " ".join(repair_logs.output))
            self.assertIn("QUALITY GATE REJECTED", repair_result.feedback or "")

            review_runner = make_runner(workspace, target_repo, BrokenReviewRedactionLLM())
            evidence = EvidenceBundle(
                run_id="broken-review-redaction",
                intent="Add example",
                spec=spec(),
                plan=plan(),
                impl=impl(),
                static_report=StaticReport(),
                adequacy=AdequacyReport(coverage_after=0.80),
                risk_score=0.1,
                fingerprint="evidence-fingerprint",
                trace_id="broken-review-redaction",
            )
            review_state = PipelineState(
                intent="Add example",
                target_repo=str(target_repo),
                run_id="broken-review-redaction",
                evidence=evidence,
            )

            with self.assertLogs("pipeline.assistance", level="WARNING") as review_logs:
                review_result = review_runner._stage("review").run(review_state)

            self.assertEqual("needs_human", review_result.gate.value)
            self.assertIsNone(review_state.review_ticket.assistant_report)
            self.assertIn("AttributeError", " ".join(review_logs.output))

    def test_review_adapter_attachment_bug_is_not_swallowed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            review = RecordingReviewAdapter(fail_attach=True)
            runner = make_runner(workspace, target_repo, GroundedReviewLLM(), review=review)
            evidence = EvidenceBundle(
                run_id="attach-failure",
                intent="Add example",
                spec=spec(),
                plan=plan(),
                impl=impl(),
                static_report=StaticReport(),
                adequacy=AdequacyReport(coverage_after=0.80),
                risk_score=0.1,
                fingerprint="evidence-fingerprint",
                trace_id="attach-failure",
            )
            state = PipelineState(
                intent="Add example",
                target_repo=str(target_repo),
                run_id="attach-failure",
                evidence=evidence,
            )

            with self.assertRaisesRegex(RuntimeError, "attach programming failure"):
                runner._stage("review").run(state)

    def test_review_assistant_report_is_grounded_persisted_and_never_approves(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            runner = make_runner(workspace, target_repo, GroundedReviewLLM())
            evidence = EvidenceBundle(
                run_id="review-aid",
                intent="Add example",
                spec=spec(),
                plan=plan(),
                impl=impl(),
                static_report=StaticReport(),
                adequacy=AdequacyReport(coverage_after=0.80),
                risk_score=0.1,
                fingerprint="evidence-fingerprint",
                trace_id="review-aid",
            )
            state = PipelineState(
                intent="Add example",
                target_repo=str(target_repo),
                run_id="review-aid",
                evidence=evidence,
            )

            result = runner._stage("review").run(state)

            self.assertEqual("needs_human", result.gate.value)
            self.assertIsNotNone(state.review_ticket)
            self.assertIsNone(state.review_ticket.approved)
            self.assertIsNotNone(state.review_ticket.assistant_report)
            self.assertEqual(
                "evidence-fingerprint",
                state.review_ticket.assistant_report.evidence_fingerprint,
            )
            captured = runner._capture_stage_artifacts("review", result, state)
            self.assertIn(
                "review-assistant.json",
                [item.name for item in captured.artifact_manifest.artifacts],
            )

    def test_ungrounded_review_report_is_dropped_but_human_review_remains(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            runner = make_runner(workspace, target_repo, UngroundedReviewLLM())
            evidence = EvidenceBundle(
                run_id="bad-review-aid",
                intent="Add example",
                spec=spec(),
                plan=plan(),
                impl=impl(),
                static_report=StaticReport(),
                adequacy=AdequacyReport(coverage_after=0.80),
                risk_score=0.1,
                fingerprint="evidence-fingerprint",
                trace_id="bad-review-aid",
            )
            state = PipelineState(
                intent="Add example",
                target_repo=str(target_repo),
                run_id="bad-review-aid",
                evidence=evidence,
            )

            result = runner._stage("review").run(state)

            self.assertEqual("needs_human", result.gate.value)
            self.assertIsNotNone(state.review_ticket)
            self.assertIsNone(state.review_ticket.assistant_report)

    def test_retry_review_reuses_same_fingerprint_ticket_and_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            llm = CountingReviewLLM()
            review = RecordingReviewAdapter()
            runner = make_runner(workspace, target_repo, llm, review=review)
            evidence = EvidenceBundle(
                run_id="reuse-review-ticket",
                intent="Add example",
                spec=spec(),
                plan=plan(),
                impl=impl(),
                static_report=StaticReport(),
                adequacy=AdequacyReport(coverage_after=0.80),
                risk_score=0.1,
                fingerprint="stable-fingerprint",
                trace_id="reuse-review-ticket",
            )
            existing_report = ReviewAssistantReport(
                evidence_fingerprint="stable-fingerprint",
                summary="Existing validated report.",
                change_summary="One return value changed.",
                confidence=0.9,
            )
            existing_ticket = ReviewTicket(
                fingerprint="stable-fingerprint",
                evidence_summary="existing ticket",
                assistant_report=existing_report,
            )
            state = PipelineState(
                intent="Add example",
                target_repo=str(target_repo),
                run_id="reuse-review-ticket",
                current_stage="review",
                status="awaiting_human",
                evidence=evidence,
                review_ticket=existing_ticket,
            )
            runner.adapters.ledger.save_state(state)

            retried = runner.retry_stage(state.run_id, "review", reason="recover ticket state")

            self.assertEqual("awaiting_human", retried.status)
            self.assertEqual(0, llm.review_calls)
            self.assertEqual(0, review.create_calls)
            self.assertEqual(0, review.attach_calls)
            self.assertEqual(existing_report, retried.review_ticket.assistant_report)

    def test_rework_invalidation_clears_stale_repair_briefs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            runner = make_runner(workspace, target_repo, LocalLLMAdapter())
            brief = QualityRepairBrief(
                stage="static_gate",
                attempt=1,
                source_fingerprint="source",
                summary="Old failure",
                recommended_actions=["Fix it"],
                cited_evidence_ids=["static.lint"],
                confidence=1.0,
            )
            state = PipelineState(
                intent="Add example",
                target_repo=str(target_repo),
                run_id="clear-stale-briefs",
                repair_briefs=[brief],
            )

            for stage in ("implement", "static_gate", "adequacy", "ci"):
                with self.subTest(stage=stage):
                    invalidated = runner._invalidate_from(state, stage)
                    self.assertEqual([], invalidated.repair_briefs)

    def test_successful_quality_snapshot_replaces_stale_repair_artifact(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            runner = make_runner(workspace, target_repo, LocalLLMAdapter())
            brief = QualityRepairBrief(
                stage="static_gate",
                attempt=1,
                source_fingerprint="source",
                summary="Old failure",
                recommended_actions=["Fix it"],
                cited_evidence_ids=["static.lint"],
                confidence=1.0,
            )
            state = PipelineState(
                intent="Add example",
                target_repo=str(target_repo),
                run_id="replace-stale-brief-artifact",
                repair_briefs=[brief],
            )
            failed = runner._capture_stage_artifacts(
                "static_gate",
                StageResult(
                    ok=False,
                    artifact=StaticReport(lint_ok=False),
                    gate=Gate.REJECTED,
                ),
                state,
            )
            invalidated = runner._invalidate_from(failed, "implement")

            refreshed = runner._capture_stage_artifacts(
                "static_gate",
                StageResult(ok=True, artifact=StaticReport(), gate=Gate.AUTO_PASS),
                invalidated,
            )

            artifact = runner.artifact_store.run_dir(state.run_id) / "repair-briefs.json"
            self.assertEqual("[]", artifact.read_text().strip())
            self.assertEqual([], refreshed.repair_briefs)

    def test_ci_transient_failure_skips_repair_model_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            llm = RecordingRepairLLM()
            runner = make_runner(workspace, target_repo, llm)
            state = PipelineState(
                intent="Add example",
                target_repo=str(target_repo),
                run_id="transient-ci",
                spec=spec(),
                plan=plan(),
                impl=impl(),
            )

            result = runner._stage("ci").verify(
                CIReport(
                    status="failed",
                    checks={"tests": False},
                    details=["Connection timed out while polling check runs"],
                ),
                state,
            )

            self.assertEqual([], llm.repair_stages)
            self.assertEqual([], state.repair_briefs)
            self.assertIn("Transient CI failure detected", result.feedback or "")

    def test_ci_evidence_ids_remain_unique_after_sanitization(self) -> None:
        items = quality_evidence_items(
            "ci",
            CIReport(status="failed", checks={"lint:ok": False, "lint/ok": False}),
        )

        ids = [item.id for item in items]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(["ci.check.lint-ok.1", "ci.check.lint-ok.2"], ids)

    def test_repair_brief_rejects_whitespace_only_actions(self) -> None:
        items = [QualityEvidenceItem(id="static.lint", detail="Lint failed")]
        brief = QualityRepairBrief(
            stage="static_gate",
            attempt=1,
            source_fingerprint="source",
            summary="Investigate lint",
            recommended_actions=["   "],
            cited_evidence_ids=["static.lint"],
        )

        self.assertFalse(
            validate_quality_repair_brief(
                brief,
                "static_gate",
                1,
                "source",
                items,
            )
        )

    def test_changed_line_locations_reuses_normalized_diff_paths(self) -> None:
        locations = changed_line_locations(
            "diff --git a/src/example.py b/src/example.py\n"
            "--- a/src/example.py\n"
            "+++ b/src/example.py\t2026-07-17\n"
            "@@ -0,0 +1 @@\n"
            "+value = 1\n"
        )

        self.assertEqual({"src/example.py": {1}}, locations)

    def test_model_assistance_is_redacted_before_checkpoint_or_review_ticket_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            repair_runner = make_runner(workspace, target_repo, SecretBearingRepairLLM())
            repair_state = PipelineState(
                intent="Add example",
                target_repo=str(target_repo),
                run_id="redacted-repair-brief",
                spec=spec(),
                plan=plan(),
                impl=impl(),
            )

            repair_runner._stage("static_gate").verify(
                StaticReport(lint_ok=False, sast_findings=["src/example.py: syntax issue"]),
                repair_state,
            )
            repair_runner.adapters.ledger.save_state(repair_state)
            saved_repair = repair_runner.adapters.ledger.load_state(repair_state.run_id)

            self.assertIsNotNone(saved_repair)
            self.assertNotIn("repair-secret-value", saved_repair.repair_briefs[0].summary)

            review_runner = make_runner(workspace, target_repo, SecretBearingReviewLLM())
            evidence = EvidenceBundle(
                run_id="redacted-review-report",
                intent="Add example",
                spec=spec(),
                plan=plan(),
                impl=impl(),
                static_report=StaticReport(),
                adequacy=AdequacyReport(coverage_after=0.80),
                risk_score=0.1,
                fingerprint="evidence-fingerprint",
                trace_id="redacted-review-report",
            )
            review_state = PipelineState(
                intent="Add example",
                target_repo=str(target_repo),
                run_id="redacted-review-report",
                evidence=evidence,
            )

            review_runner._stage("review").run(review_state)
            review_runner.adapters.ledger.save_state(review_state)
            saved_review = review_runner.adapters.ledger.load_state(review_state.run_id)

            self.assertIsNotNone(saved_review)
            self.assertIsNotNone(saved_review.review_ticket)
            assert saved_review.review_ticket.assistant_report is not None
            self.assertNotIn(
                "review-secret-value",
                saved_review.review_ticket.assistant_report.summary,
            )

    def test_adequacy_threshold_requires_actual_threshold(self) -> None:
        self.assertFalse(AdequacyReport(coverage_after=0.69, threshold=0.70).adequate)
        self.assertTrue(AdequacyReport(coverage_after=0.70, threshold=0.70).adequate)


if __name__ == "__main__":
    unittest.main()
