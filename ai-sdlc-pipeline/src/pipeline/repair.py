"""Bounded, structured repair loop for the implement stage (P0-1 + P0-2).

Replaces the previous "single propose -> apply -> test, then re-run the whole
stage" behaviour. Each iteration runs against a clean checkout of the sandbox,
retrieves the most relevant code, asks the coding agent for a patch given the
previous failure, applies it, and runs the tests. Structured failure feedback
(failed test names + tracebacks + apply errors) is fed back into the next
attempt. The loop stops on success, on an empty proposal (no strategy), or when
the repair budget is exhausted.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Literal

from .adapters.base import CodingAgentAdapter, RepoAdapter
from .contracts import (
    Impl,
    ImplFailure,
    IndexEntry,
    Plan,
    RepairAttempt,
    Spec,
    StaticReport,
    TestResults,
)
from .retrieval import CodeRetriever
from .settings import Settings


_MAX_DIAGNOSTIC_LINES = 24
_MAX_DIAGNOSTIC_LINE_CHARS = 400
_MAX_DIAGNOSTIC_CHARS = 2_000
_MAX_FEEDBACK_CHARS = 8_000


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + "…"


def _compact_diagnostic(text: str) -> str:
    """Bound noisy tool output without discarding the first and last clues."""
    lines = [
        _truncate(line.rstrip(), _MAX_DIAGNOSTIC_LINE_CHARS)
        for line in text.strip().splitlines()
    ]
    if len(lines) > _MAX_DIAGNOSTIC_LINES:
        keep = _MAX_DIAGNOSTIC_LINES // 2
        omitted = len(lines) - (keep * 2)
        lines = lines[:keep] + [f"… {omitted} diagnostic lines omitted …"] + lines[-keep:]
    return _truncate("\n".join(lines), _MAX_DIAGNOSTIC_CHARS)


def build_structured_feedback(
    test_results: TestResults | None,
    patch_error: str | None = None,
    static_report: StaticReport | None = None,
    patch_diagnostics: list[str] | None = None,
) -> str | None:
    """Turn a failure into a compact, model-actionable instruction block."""
    parts: list[str] = []
    if patch_error:
        block = [f"PATCH DID NOT APPLY: {_compact_diagnostic(patch_error)}"]
        if patch_diagnostics:
            # git says which hunk it rejected but not why. These findings are
            # derived from the sandbox files, so they name the actual defect.
            block.append("DIAGNOSIS (checked against the current files):")
            block.extend(f"- {_compact_diagnostic(item)}" for item in patch_diagnostics[:6])
        block.append(
            "Regenerate a valid git-style unified diff against the current file contents. "
            "code_context is line-numbered ('NNN| '): take hunk header line numbers from that "
            "gutter rather than counting, and never copy the gutter into the diff. A "
            "'[... CONTEXT TRUNCATED ...]' or '[... CONTEXT OMITTED ...]' marker means the file "
            "continues past what you were shown, so do not treat the last shown line as end of "
            "file. Every hunk needs at least one line of trailing context unless it truly reaches "
            "end of file. Every hunk is matched against the same original "
            "file: later hunks cannot use text introduced by earlier hunks; combine overlapping edits."
        )
        parts.append("\n".join(block))
    if test_results is not None and (test_results.failed or test_results.errors):
        parts.append(f"TESTS FAILED: {test_results.failed} failed, {test_results.errors} errors.")
        for failure in test_results.failures[:5]:
            parts.append(f"FAILURE:\n{_compact_diagnostic(failure)}")
        if not test_results.failures:
            output = test_results.stderr or test_results.stdout
            if output.strip():
                parts.append("OUTPUT:\n" + _compact_diagnostic(output))
    if static_report is not None and not static_report.clean:
        findings = (
            static_report.sast_findings
            + static_report.secret_findings
            + static_report.sca_findings
        )
        for finding in findings[:5]:
            parts.append(f"STATIC FINDING: {_compact_diagnostic(finding)}")
    return _truncate("\n".join(parts), _MAX_FEEDBACK_CHARS) if parts else None


class RepairLoop:
    def __init__(
        self,
        coding_agent: CodingAgentAdapter,
        repo: RepoAdapter,
        settings: Settings,
    ) -> None:
        self.coding_agent = coding_agent
        self.repo = repo
        self.settings = settings

    def run(
        self,
        sandbox: Path,
        intent: str,
        spec: Spec,
        plan: Plan,
        index: list[IndexEntry],
        initial_feedback: str | None = None,
    ) -> Impl:
        budget = max(1, self.settings.repair_budget)
        repair_base = self.repo.capture_repair_base(sandbox)
        preserve_current_attempt = False
        try:
            retriever = CodeRetriever(sandbox)
            history: list[RepairAttempt] = []
            feedback: str | None = initial_feedback
            last_impl: Impl | None = None
            for iteration in range(1, budget + 1):
                if iteration > 1:
                    self.repo.restore_repair_base(sandbox, repair_base)
                query = self._query(intent, spec, plan, feedback)
                retrieved = retriever.retrieve(query, plan, self.settings.retrieval_max_bytes)
                proposal = self.coding_agent.propose_patch(
                    sandbox,
                    intent,
                    spec,
                    plan,
                    feedback=feedback,
                    retrieved=retrieved,
                )
                if not proposal.unified_diff.strip():
                    history.append(
                        RepairAttempt(
                            iteration=iteration,
                            action="no_strategy",
                            feedback=proposal.rationale or "empty patch proposal",
                        )
                    )
                    return self._fail_impl(
                        intent,
                        spec,
                        history,
                        proposal.rationale or "Coding agent returned an empty patch proposal.",
                        kind="no_coding_strategy",
                    )

                impl = self.repo.apply_patch_proposal(sandbox, proposal, intent, spec)
                impl.iterations = iteration

                if impl.commit_sha is None:  # apply_patch_proposal signals failure with no commit
                    failure = impl.failure
                    error = failure.detail if failure is not None else "git apply failed"
                    feedback = build_structured_feedback(
                        None,
                        patch_error=error,
                        patch_diagnostics=failure.diagnostics if failure is not None else None,
                    )
                    history.append(
                        RepairAttempt(
                            iteration=iteration,
                            action="apply_failed",
                            files_changed=proposal.files_changed,
                            passed=False,
                            failures=[error],
                            feedback=feedback,
                        )
                    )
                    last_impl = impl
                    continue

                tests = self.repo.run_tests(sandbox)
                impl.test_results = tests
                if tests.failed == 0 and tests.errors == 0:
                    history.append(
                        RepairAttempt(
                            iteration=iteration,
                            action="tests_passed",
                            files_changed=impl.files_changed,
                            passed=True,
                        )
                    )
                    impl.repair_history = list(history)
                    preserve_current_attempt = True
                    return impl

                feedback = build_structured_feedback(tests)
                history.append(
                    RepairAttempt(
                        iteration=iteration,
                        action="tests_failed",
                        files_changed=impl.files_changed,
                        passed=False,
                        failures=tests.failures,
                        feedback=feedback,
                    )
                )
                last_impl = impl

            if last_impl is not None:
                last_impl.repair_history = list(history)
                preserve_current_attempt = last_impl.commit_sha is not None
                return last_impl
            return self._fail_impl(
                intent,
                spec,
                history,
                "Repair budget exhausted with no applicable patch.",
                kind="repair_budget_exhausted",
            )
        finally:
            try:
                if not preserve_current_attempt:
                    self.repo.restore_repair_base(sandbox, repair_base)
            finally:
                self.repo.discard_repair_base(sandbox, repair_base)

    def _query(self, intent: str, spec: Spec, plan: Plan, feedback: str | None) -> str:
        parts = [intent, spec.goal]
        parts.extend(c.statement for c in spec.acceptance_criteria)
        parts.extend(task.symbol or "" for task in plan.tasks)
        parts.extend(task.file for task in plan.tasks)
        if feedback:
            parts.append(feedback)
        return " ".join(part for part in parts if part)

    def _fail_impl(
        self,
        intent: str,
        spec: Spec,
        history: list[RepairAttempt],
        reason: str,
        *,
        kind: Literal["no_coding_strategy", "repair_budget_exhausted"],
    ) -> Impl:
        # Nothing was executed, so the test results stay empty and the typed
        # failure carries the reason.
        return Impl(
            branch=f"ai/{hashlib.sha256((intent + spec.goal).encode('utf-8')).hexdigest()[:12]}",
            iterations=len(history) or 1,
            repair_history=history,
            failure=ImplFailure(kind=kind, detail=reason),
        )
