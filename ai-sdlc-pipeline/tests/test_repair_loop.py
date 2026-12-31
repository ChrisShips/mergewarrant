from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from pipeline.adapters.base import CodingAgentAdapter
from pipeline.adapters.local import LocalRepoAdapter, _parse_unittest_output
from pipeline.contracts import (
    AcceptanceCriterion,
    Gate,
    Impl,
    ImplFailure,
    PatchProposal,
    Plan,
    Spec,
    Task,
    TestResults as PipelineTestResults,
)
from pipeline.patches import (
    _parse_hunks,
    apply_unified_diff,
    complete_unified_diff_trailing_context,
    diagnose_unified_diff,
    normalize_unified_diff_hunk_counts,
    normalize_unified_diff_line_endings,
    normalize_unified_diff_terminator,
)
from pipeline.repair import RepairLoop, build_structured_feedback
from pipeline.settings import Settings
from pipeline.stages.implement import ImplementStage
from pipeline.state import PipelineState


class ScriptedCodingAgent(CodingAgentAdapter):
    """Returns a fixed sequence of proposals to exercise the repair loop."""

    def __init__(self, proposals: list[PatchProposal]) -> None:
        self._proposals = list(proposals)
        self.feedback_seen: list[str | None] = []
        self.retrieved_seen: list[dict[str, str] | None] = []

    def propose_patch(self, sandbox_path, intent, spec, plan, feedback=None, retrieved=None):
        self.feedback_seen.append(feedback)
        self.retrieved_seen.append(retrieved)
        if not self._proposals:
            return PatchProposal(unified_diff="", files_changed=[], rationale="no more proposals")
        return self._proposals.pop(0)


def _new_file_diff(path: str, lines: list[str]) -> str:
    body = "".join(f"+{line}\n" for line in lines)
    return (
        f"diff --git a/{path} b/{path}\n"
        f"new file mode 100644\n"
        f"--- /dev/null\n"
        f"+++ b/{path}\n"
        f"@@ -0,0 +1,{len(lines)} @@\n"
        f"{body}"
    )


def _feature_proposal(return_value: int) -> PatchProposal:
    return PatchProposal(
        unified_diff=_new_file_diff("src/feature.py", ["def value():", f"    return {return_value}"]),
        files_changed=["src/feature.py"],
        rationale=f"return {return_value}",
    )


def _spec() -> Spec:
    return Spec(
        goal="add feature returning 3",
        acceptance_criteria=[AcceptanceCriterion(id="AC-1", statement="value() == 3", testable=True)],
    )


def _plan() -> Plan:
    return Plan(tasks=[Task(file="src/feature.py", symbol="value", change_type="add", why="feature")])


def _make_sandbox(tmp: str) -> Path:
    sandbox = Path(tmp) / "sandbox"
    (sandbox / "src").mkdir(parents=True)
    (sandbox / "tests").mkdir(parents=True)
    (sandbox / "tests" / "test_feature.py").write_text(
        "import sys\n"
        "sys.path.insert(0, 'src')\n"
        "from feature import value\n\n"
        "def test_value():\n"
        "    assert value() == 3\n",
        encoding="utf-8",
    )
    return sandbox


def _settings(budget: int) -> Settings:
    return Settings(
        sandbox_mode="process",
        repair_budget=budget,
        test_command=f"{sys.executable} -m pytest -q",
    )


class RepairLoopTests(unittest.TestCase):
    def test_local_repair_restore_preserves_runtime_environment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = _make_sandbox(tmp)
            source = sandbox / "src" / "existing.py"
            source.write_text("before\n", encoding="utf-8")
            runtime_marker = sandbox / ".venv" / "bin" / "python"
            runtime_marker.parent.mkdir(parents=True)
            runtime_marker.write_text("prepared environment\n", encoding="utf-8")
            repo = LocalRepoAdapter(workspace_root=Path(tmp), settings=_settings(2))
            token = repo.capture_repair_base(sandbox)

            source.write_text("attempt\n", encoding="utf-8")
            (sandbox / "src" / "attempt_only.py").write_text("remove me\n", encoding="utf-8")
            runtime_marker.write_text("still prepared\n", encoding="utf-8")
            repo.restore_repair_base(sandbox, token)

            self.assertEqual("before\n", source.read_text(encoding="utf-8"))
            self.assertFalse((sandbox / "src" / "attempt_only.py").exists())
            self.assertEqual("still prepared\n", runtime_marker.read_text(encoding="utf-8"))
            repo.discard_repair_base(sandbox, token)
            self.assertFalse(Path(token).exists())

    def test_unittest_output_reports_accurate_counts_and_concise_failures(self) -> None:
        giant_html = "<html>" + ("page body " * 1_000) + "</html>"
        output = (
            "..F..F..........\n"
            "======================================================================\n"
            "FAIL: test_first (test_service.AppTests.test_first)\n"
            "----------------------------------------------------------------------\n"
            "Traceback (most recent call last):\n"
            '  File "tests/test_service.py", line 130, in test_first\n'
            '    self.assertIn("expected", html)\n'
            f"AssertionError: expected not found in {giant_html}\n\n"
            "======================================================================\n"
            "FAIL: test_second (test_service.AppTests.test_second)\n"
            "----------------------------------------------------------------------\n"
            "Traceback (most recent call last):\n"
            '  File "tests/test_service.py", line 141, in test_second\n'
            "    self.assertEqual(1, 2)\n"
            "AssertionError: 1 != 2\n\n"
            "----------------------------------------------------------------------\n"
            "Ran 16 tests in 0.048s\n\n"
            "FAILED (failures=2)\n"
        )

        parsed = _parse_unittest_output(output)

        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(14, parsed["passed"])
        self.assertEqual(2, parsed["failed"])
        self.assertEqual(0, parsed["errors"])
        self.assertEqual(2, len(parsed["failures"]))
        self.assertIn("test_first", parsed["failures"][0])
        self.assertLess(len(parsed["failures"][0]), 1_500)
        self.assertIn("…", parsed["failures"][0])

    def test_structured_feedback_bounds_large_multiline_failures(self) -> None:
        giant_html = "<html>" + ("page body " * 1_000) + "</html>"
        results = PipelineTestResults(
            passed=14,
            failed=2,
            failures=[
                "FAIL: test_frontend\n"
                "File tests/test_service.py, line 130\n"
                f"AssertionError: expected text not found in {giant_html}"
            ],
            stderr="duplicate output that must not be repeated",
        )

        feedback = build_structured_feedback(results)

        self.assertIsNotNone(feedback)
        assert feedback is not None
        self.assertIn("TESTS FAILED: 2 failed, 0 errors", feedback)
        self.assertIn("FAIL: test_frontend", feedback)
        self.assertNotIn("duplicate output", feedback)
        self.assertLessEqual(len(feedback), 8_000)
        self.assertIn("…", feedback)

    def test_patch_feedback_points_at_the_line_numbered_context(self) -> None:
        feedback = build_structured_feedback(
            None,
            patch_error="error: patch failed: tests/test_service.py:109",
            patch_diagnostics=["hunk context diverges at line 102"],
        )

        self.assertIsNotNone(feedback)
        assert feedback is not None
        self.assertIn("PATCH DID NOT APPLY", feedback)
        self.assertIn("hunk context diverges at line 102", feedback)
        # The model is handed numbered context, so tell it to read the numbers
        # off the gutter instead of counting lines by hand.
        self.assertIn("code_context is line-numbered", feedback)
        self.assertIn("never copy the gutter into the diff", feedback)
        # And that a truncation marker is not end of file.
        self.assertIn("CONTEXT TRUNCATED", feedback)
        self.assertIn("continues past what you were shown", feedback)


    def test_fixes_after_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = _make_sandbox(tmp)
            settings = _settings(3)
            repo = LocalRepoAdapter(workspace_root=Path(tmp), settings=settings)
            agent = ScriptedCodingAgent([_feature_proposal(1), _feature_proposal(3)])

            impl = RepairLoop(agent, repo, settings).run(sandbox, "add feature", _spec(), _plan(), [])

            self.assertEqual(0, impl.test_results.failed)
            self.assertEqual(0, impl.test_results.errors)
            actions = [a.action for a in impl.repair_history]
            self.assertIn("tests_failed", actions)
            self.assertEqual("tests_passed", actions[-1])
            self.assertEqual(2, impl.iterations)
            # the second attempt received structured feedback from the first failure
            self.assertIsNotNone(agent.feedback_seen[1])
            self.assertIn("TESTS FAILED", agent.feedback_seen[1])

    def test_budget_exhausted_rejects(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = _make_sandbox(tmp)
            settings = _settings(2)
            repo = LocalRepoAdapter(workspace_root=Path(tmp), settings=settings)
            agent = ScriptedCodingAgent([_feature_proposal(1), _feature_proposal(2)])

            impl = RepairLoop(agent, repo, settings).run(sandbox, "add feature", _spec(), _plan(), [])

            self.assertGreater(impl.test_results.failed, 0)
            actions = [a.action for a in impl.repair_history]
            self.assertNotIn("tests_passed", actions)
            self.assertEqual(2, len(impl.repair_history))
            self.assertIn("return 2", (sandbox / "src" / "feature.py").read_text(encoding="utf-8"))

    def test_empty_proposal_is_no_strategy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = _make_sandbox(tmp)
            settings = _settings(3)
            repo = LocalRepoAdapter(workspace_root=Path(tmp), settings=settings)
            agent = ScriptedCodingAgent([PatchProposal(unified_diff="", files_changed=[], rationale="cannot")])

            impl = RepairLoop(agent, repo, settings).run(sandbox, "add feature", _spec(), _plan(), [])

            assert impl.failure is not None
            self.assertEqual("no_coding_strategy", impl.failure.kind)
            self.assertEqual(0, impl.test_results.failed)
            self.assertEqual(["no_strategy"], [a.action for a in impl.repair_history])

    def test_apply_failure_is_fed_back(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = _make_sandbox(tmp)
            settings = _settings(2)
            repo = LocalRepoAdapter(workspace_root=Path(tmp), settings=settings)
            # First proposal is a malformed diff that cannot apply, second is valid.
            bad = PatchProposal(
                unified_diff="diff --git a/src/feature.py b/src/feature.py\n@@ totally broken @@\n",
                files_changed=["src/feature.py"],
            )
            agent = ScriptedCodingAgent([bad, _feature_proposal(3)])

            impl = RepairLoop(agent, repo, settings).run(sandbox, "add feature", _spec(), _plan(), [])

            actions = [a.action for a in impl.repair_history]
            self.assertEqual("apply_failed", actions[0])
            self.assertEqual("tests_passed", actions[-1])
            self.assertIsNotNone(agent.feedback_seen[1])
            self.assertIn("PATCH DID NOT APPLY", agent.feedback_seen[1])
            self.assertIn("later hunks cannot use text introduced by earlier hunks", agent.feedback_seen[1])


def _sandbox_file_lines() -> list[str]:
    return [
        "def render(rows):",
        "    total = 0",
        "    for row in rows:",
        "        total += row",
        "    return total",
        "",
        "",
        "def summary(rows):",
        "    return f'total={render(rows)}'",
    ]


def _diff_without_trailing_context() -> str:
    """A hunk that stops mid-file with no trailing context after its change.

    Valid line by line, yet ``git apply`` refuses it: a hunk that carries no
    trailing context is only accepted when it reaches end of file.
    """
    return (
        "diff --git a/src/feature.py b/src/feature.py\n"
        "--- a/src/feature.py\n"
        "+++ b/src/feature.py\n"
        "@@ -1,2 +1,2 @@\n"
        " def render(rows):\n"
        "-    total = 0\n"
        "+    total = 1\n"
    )


def _diff_with_unmatched_context() -> str:
    """A hunk whose context does not exist in the file at all.

    Unlike a hunk that merely lacks trailing context, nothing here can be
    completed from the file, so the patch stays rejected and the repair loop
    has to report it.
    """
    return (
        "diff --git a/src/feature.py b/src/feature.py\n"
        "--- a/src/feature.py\n"
        "+++ b/src/feature.py\n"
        "@@ -1,3 +1,3 @@\n"
        " def render(rows):\n"
        "     subtotal = 0\n"
        "-    for row in rows:\n"
        "+    for row in sorted(rows):\n"
    )


class PatchDiagnosticsTests(unittest.TestCase):
    def test_diagnosis_identifies_later_hunk_using_earlier_postimage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = Path(tmp)
            (sandbox / "src").mkdir()
            (sandbox / "src" / "feature.py").write_text(
                "alpha\nold\nmiddle\nomega\n",
                encoding="utf-8",
            )
            diff = (
                "diff --git a/src/feature.py b/src/feature.py\n"
                "--- a/src/feature.py\n"
                "+++ b/src/feature.py\n"
                "@@ -1,3 +1,3 @@\n"
                " alpha\n"
                "-old\n"
                "+new\n"
                " middle\n"
                "@@ -1,3 +1,3 @@\n"
                " alpha\n"
                " new\n"
                "-middle\n"
                "+changed\n"
            )

            findings = diagnose_unified_diff(sandbox, diff)

            self.assertTrue(
                any("introduced by an earlier hunk" in finding for finding in findings),
                findings,
            )

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.sandbox = Path(self._tmp.name) / "sandbox"
        (self.sandbox / "src").mkdir(parents=True)
        (self.sandbox / "src" / "feature.py").write_text(
            "\n".join(_sandbox_file_lines()) + "\n", encoding="utf-8"
        )
        self.addCleanup(self._tmp.cleanup)

    def _git_apply_check(self, diff: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "apply", "--check", "--whitespace=nowarn"],
            cwd=self.sandbox,
            input=diff,
            capture_output=True,
            text=True,
        )

    def test_missing_trailing_context_is_named_and_the_advice_makes_git_accept_it(self) -> None:
        diff = _diff_without_trailing_context()
        # Premise: git really does reject this, and says nothing useful about why.
        rejected = self._git_apply_check(diff)
        self.assertNotEqual(0, rejected.returncode)
        self.assertNotIn("trailing", rejected.stderr)

        findings = diagnose_unified_diff(self.sandbox, diff)

        self.assertTrue(findings)
        self.assertIn("no trailing context", findings[0])
        self.assertIn("stops at line 2 of 9", findings[0])
        self.assertIn("for row in rows:", findings[0])

        # Following the advice turns the same patch into one git accepts, which
        # is what makes the diagnosis worth feeding back.
        repaired = diff.replace("@@ -1,2 +1,2 @@", "@@ -1,3 +1,3 @@") + "     for row in rows:\n"
        self.assertEqual(0, self._git_apply_check(repaired).returncode)

    def test_context_that_does_not_match_reports_the_divergence(self) -> None:
        diff = (
            "diff --git a/src/feature.py b/src/feature.py\n"
            "--- a/src/feature.py\n"
            "+++ b/src/feature.py\n"
            "@@ -1,3 +1,3 @@\n"
            " def render(rows):\n"
            "-    total = 99\n"
            "+    total = 1\n"
            "     for row in rows:\n"
        )
        self.assertNotEqual(0, self._git_apply_check(diff).returncode)

        findings = diagnose_unified_diff(self.sandbox, diff)

        self.assertTrue(findings)
        self.assertIn("diverges", findings[0])
        self.assertIn("total = 99", findings[0])
        self.assertIn("total = 0", findings[0])

    def test_stale_line_numbers_alone_are_reported_as_advisory(self) -> None:
        # git locates this hunk by context, so it applies; the note exists only
        # to stop the model from inventing line numbers.
        diff = (
            "diff --git a/src/feature.py b/src/feature.py\n"
            "--- a/src/feature.py\n"
            "+++ b/src/feature.py\n"
            "@@ -40,3 +40,3 @@\n"
            " def render(rows):\n"
            "-    total = 0\n"
            "+    total = 1\n"
            "     for row in rows:\n"
        )
        self.assertEqual(0, self._git_apply_check(diff).returncode)

        findings = diagnose_unified_diff(self.sandbox, diff)

        self.assertEqual(1, len(findings))
        self.assertIn("really starts at line 1", findings[0])

    def test_missing_target_file_is_reported(self) -> None:
        diff = (
            "diff --git a/src/gone.py b/src/gone.py\n"
            "--- a/src/gone.py\n"
            "+++ b/src/gone.py\n"
            "@@ -1,1 +1,1 @@\n"
            "-old\n"
            "+new\n"
        )

        findings = diagnose_unified_diff(self.sandbox, diff)

        self.assertEqual(1, len(findings))
        self.assertIn("not a file in the sandbox", findings[0])

    def test_hunk_body_is_read_by_line_count_not_by_dashes(self) -> None:
        """A removed line whose own text starts with ``-- `` reads as ``--- ``.

        Scanning a hunk body for ``---``/``+++`` file headers instead of
        counting its lines cuts the body short there. The truncated body then
        looks like a hunk that ends on a changed line with no trailing context,
        so a clean patch gets a phantom defect reported against it.
        """
        (self.sandbox / "src" / "notes.txt").write_text(
            "keep\nold line\n-- separator\nend\ntail\n", encoding="utf-8"
        )
        diff = (
            "diff --git a/src/notes.txt b/src/notes.txt\n"
            "--- a/src/notes.txt\n"
            "+++ b/src/notes.txt\n"
            "@@ -1,4 +1,4 @@\n"
            " keep\n"
            "-old line\n"
            "+new line\n"
            "--- separator\n"  # removes the line "-- separator"
            "+++ marker\n"  # adds the line "++ marker"
            " end\n"
        )
        self.assertEqual(0, self._git_apply_check(diff).returncode)

        findings = diagnose_unified_diff(self.sandbox, diff)

        self.assertEqual([], findings)

    def test_new_file_diff_produces_no_findings(self) -> None:
        self.assertEqual([], diagnose_unified_diff(self.sandbox, _new_file_diff("src/added.py", ["x = 1"])))


class TrailingContextCompletionTests(unittest.TestCase):
    """Missing trailing context is completed from the file, not asked for again.

    A model that ends a hunk on a changed line gets the patch rejected. Telling
    it to append context proved unreliable in practice, and the lines it should
    have appended are not a judgement call, so the pipeline fills them in.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.sandbox = Path(self._tmp.name) / "sandbox"
        (self.sandbox / "src").mkdir(parents=True)
        (self.sandbox / "src" / "feature.py").write_text(
            "\n".join(_sandbox_file_lines()) + "\n", encoding="utf-8"
        )
        self.addCleanup(self._tmp.cleanup)

    def _git_apply(self, diff: str, check: bool) -> subprocess.CompletedProcess[str]:
        args = ["git", "apply", "--whitespace=nowarn"] + (["--check"] if check else [])
        return subprocess.run(
            args, cwd=self.sandbox, input=diff, capture_output=True, text=True
        )

    @staticmethod
    def _changed_lines(diff: str) -> list[str]:
        return [
            line
            for line in diff.splitlines()
            if line[:1] in {"+", "-"} and not line.startswith(("+++ ", "--- "))
        ]

    def test_missing_trailing_context_is_completed_and_the_patch_then_applies(self) -> None:
        diff = _diff_without_trailing_context()
        self.assertNotEqual(0, self._git_apply(diff, check=True).returncode)

        repaired = complete_unified_diff_trailing_context(self.sandbox, diff)

        self.assertEqual(0, self._git_apply(repaired, check=True).returncode)
        self.assertEqual(0, self._git_apply(repaired, check=False).returncode)
        # The applied result is exactly the edit the model asked for.
        text = (self.sandbox / "src" / "feature.py").read_text(encoding="utf-8")
        self.assertIn("    total = 1", text)
        self.assertNotIn("    total = 0", text)

    def test_completion_adds_context_only_and_never_edits_changed_lines(self) -> None:
        """The added lines are context, so the patch keeps the model's effect."""
        diff = _diff_without_trailing_context()

        repaired = complete_unified_diff_trailing_context(self.sandbox, diff)

        self.assertNotEqual(diff, repaired)
        self.assertEqual(self._changed_lines(diff), self._changed_lines(repaired))
        # Paths and hunk start lines are left exactly as the model wrote them.
        self.assertIn("+++ b/src/feature.py", repaired)
        self.assertIn("@@ -1,", repaired)

    def test_ambiguous_preimage_is_left_untouched(self) -> None:
        """Two identical sites means the anchor is not forced; do not guess."""
        (self.sandbox / "src" / "dup.py").write_text(
            "alpha\nbeta\ngamma\nalpha\nbeta\ngamma\ntail\n", encoding="utf-8"
        )
        diff = (
            "diff --git a/src/dup.py b/src/dup.py\n"
            "--- a/src/dup.py\n"
            "+++ b/src/dup.py\n"
            "@@ -1,2 +1,2 @@\n"
            " alpha\n"
            "-beta\n"
            "+beta2\n"
        )

        self.assertEqual(diff, complete_unified_diff_trailing_context(self.sandbox, diff))

    def test_hunk_that_reaches_end_of_file_is_left_untouched(self) -> None:
        """git accepts a context-free hunk at EOF, so there is nothing to add."""
        diff = (
            "diff --git a/src/feature.py b/src/feature.py\n"
            "--- a/src/feature.py\n"
            "+++ b/src/feature.py\n"
            "@@ -8,2 +8,2 @@\n"
            " def summary(rows):\n"
            "-    return f'total={render(rows)}'\n"
            "+    return 'x'\n"
        )

        self.assertEqual(diff, complete_unified_diff_trailing_context(self.sandbox, diff))
        self.assertEqual(0, self._git_apply(diff, check=True).returncode)

    def test_completion_stops_before_the_next_hunk(self) -> None:
        """Growing a hunk into the region the next one claims would overlap."""
        diff = (
            "diff --git a/src/feature.py b/src/feature.py\n"
            "--- a/src/feature.py\n"
            "+++ b/src/feature.py\n"
            "@@ -1,2 +1,2 @@\n"
            " def render(rows):\n"
            "-    total = 0\n"
            "+    total = 1\n"
            "@@ -4,2 +4,2 @@\n"
            "         total += row\n"
            "-    return total\n"
            "+    return 0\n"
        )

        repaired = complete_unified_diff_trailing_context(self.sandbox, diff)

        # Only one line of room exists before the second hunk's own preimage.
        self.assertIn("@@ -1,3 +1,3 @@", repaired)
        self.assertEqual(0, self._git_apply(repaired, check=True).returncode)

    def test_diff_against_a_missing_file_is_left_untouched(self) -> None:
        diff = (
            "diff --git a/src/nope.py b/src/nope.py\n"
            "--- a/src/nope.py\n"
            "+++ b/src/nope.py\n"
            "@@ -1,2 +1,2 @@\n"
            " def render(rows):\n"
            "-    total = 0\n"
            "+    total = 1\n"
        )

        self.assertEqual(diff, complete_unified_diff_trailing_context(self.sandbox, diff))

    def test_blank_context_lines_do_not_truncate_recomputed_counts(self) -> None:
        """A blank context line arrives with no leading space.

        Counting must treat it as context, the way git does. Stopping there
        would understate the hunk and make the header describe fewer lines
        than the body actually carries.
        """
        diff = (
            "diff --git a/src/feature.py b/src/feature.py\n"
            "--- a/src/feature.py\n"
            "+++ b/src/feature.py\n"
            "@@ -5,1 +5,1 @@\n"
            "-    return total\n"
            "+    return total + 0\n"
            "\n"
            "\n"
            " def summary(rows):\n"
        )

        normalized = normalize_unified_diff_hunk_counts(diff)

        self.assertIn("@@ -5,4 +5,4 @@", normalized)
        self.assertEqual(0, self._git_apply(normalized, check=True).returncode)


class DiffStructureNormalizationTests(unittest.TestCase):
    """Structural defects git refuses outright, fixed without touching content.

    A missing final newline or a hunk header that over-counts are not judgement
    calls about the edit. git rejects such a patch as ``corrupt``, which tells
    the model nothing it can act on, so it regenerates the same defect until the
    repair budget is gone -- exactly what happened to run 26dda6ff4eae.
    """

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.sandbox = Path(self._tmp.name) / "sandbox"
        (self.sandbox / "src").mkdir(parents=True)
        (self.sandbox / "src" / "feature.py").write_text(
            "\n".join(_sandbox_file_lines()) + "\n", encoding="utf-8"
        )
        self.addCleanup(self._tmp.cleanup)

    def _git_apply(self, diff: str, check: bool) -> subprocess.CompletedProcess[str]:
        args = ["git", "apply", "--whitespace=nowarn"] + (["--check"] if check else [])
        return subprocess.run(
            args, cwd=self.sandbox, input=diff, capture_output=True, text=True
        )

    def test_terminator_is_added_only_when_missing(self) -> None:
        self.assertEqual("a\n", normalize_unified_diff_terminator("a"))
        self.assertEqual("a\n", normalize_unified_diff_terminator("a\n"))
        self.assertEqual("", normalize_unified_diff_terminator(""))

    def test_a_diff_without_a_final_newline_applies_after_normalization(self) -> None:
        lines = _sandbox_file_lines()
        diff = (
            "diff --git a/src/feature.py b/src/feature.py\n"
            "--- a/src/feature.py\n"
            "+++ b/src/feature.py\n"
            "@@ -5,3 +5,3 @@\n"
            "-    return total\n"
            "+    return total + 0\n"
            f" {lines[5]}\n"
            f" {lines[6]}"  # no trailing newline: git calls this a corrupt patch
        )
        rejected = self._git_apply(diff, check=True)
        self.assertNotEqual(0, rejected.returncode)
        self.assertIn("corrupt patch", rejected.stderr)

        repaired = normalize_unified_diff_terminator(diff)

        self.assertEqual(0, self._git_apply(repaired, check=True).returncode)
        # Only the terminator changed; every content line is untouched.
        self.assertEqual(diff.splitlines(), repaired.splitlines())

    def test_apply_unified_diff_tolerates_a_missing_final_newline(self) -> None:
        lines = _sandbox_file_lines()
        proposal = PatchProposal(
            unified_diff=(
                "diff --git a/src/feature.py b/src/feature.py\n"
                "--- a/src/feature.py\n"
                "+++ b/src/feature.py\n"
                "@@ -5,3 +5,3 @@\n"
                "-    return total\n"
                "+    return total + 0\n"
                f" {lines[5]}\n"
                f" {lines[6]}"
            ),
            files_changed=["src/feature.py"],
        )
        subprocess.run(["git", "init", "-q"], cwd=self.sandbox, check=True)

        self.assertEqual(["src/feature.py"], apply_unified_diff(self.sandbox, proposal))
        self.assertIn(
            "return total + 0",
            (self.sandbox / "src" / "feature.py").read_text(encoding="utf-8"),
        )

    def test_an_over_counting_header_does_not_swallow_the_next_file_section(self) -> None:
        # The header claims 6 old lines but the body carries 4. Consuming by the
        # declared count reads the next file's '---'/'+++' pair as a deleted and
        # an added source line, which is what produced the nonsense diagnosis
        # "the hunk expects '-- a/src/other.py'".
        diff = (
            "--- a/src/feature.py\n"
            "+++ b/src/feature.py\n"
            "@@ -1,6 +1,6 @@\n"
            " def total(rows):\n"
            "-    total = 0\n"
            "+    total = 1\n"
            "     for row in rows:\n"
            "--- a/src/other.py\n"
            "+++ b/src/other.py\n"
            "@@ -1,1 +1,1 @@\n"
            "-x = 1\n"
            "+x = 2\n"
        )

        hunks = _parse_hunks(diff)

        self.assertEqual(2, len(hunks))
        self.assertEqual(["src/feature.py", "src/other.py"], [hunk.path for hunk in hunks])
        for hunk in hunks:
            for line in hunk.preimage():
                self.assertFalse(line.startswith("-- a/"), msg=f"swallowed header: {line!r}")
        self.assertIn("@@ -1,3 +1,3 @@", normalize_unified_diff_hunk_counts(diff))

    def _crlf_diff(self) -> str:
        lines = _sandbox_file_lines()
        return (
            "--- a/src/feature.py\n"
            "+++ b/src/feature.py\n"
            "@@ -5,3 +5,3 @@\n"
            "-    return total\n"
            "+    return total + 0\n"
            f" {lines[5]}\n"
            f" {lines[6]}\n"
        ).replace("\n", "\r\n")

    def test_a_crlf_diff_is_converted_for_an_lf_only_file(self) -> None:
        diff = self._crlf_diff()
        self.assertNotEqual(0, self._git_apply(diff, check=True).returncode)

        repaired = normalize_unified_diff_line_endings(self.sandbox, diff)

        self.assertNotIn("\r", repaired)
        self.assertEqual(0, self._git_apply(repaired, check=True).returncode)
        # Only the endings changed; the lines themselves are identical.
        self.assertEqual(diff.splitlines(), repaired.splitlines())

    def test_a_crlf_target_file_keeps_its_crlf_diff(self) -> None:
        (self.sandbox / "src" / "feature.py").write_bytes(
            ("\n".join(_sandbox_file_lines()) + "\n").replace("\n", "\r\n").encode("utf-8")
        )
        diff = self._crlf_diff()

        self.assertEqual(diff, normalize_unified_diff_line_endings(self.sandbox, diff))

    def test_mixed_endings_and_unknown_targets_are_left_alone(self) -> None:
        mixed = self._crlf_diff().replace("@@ -5,3 +5,3 @@\r\n", "@@ -5,3 +5,3 @@\n", 1)
        self.assertEqual(mixed, normalize_unified_diff_line_endings(self.sandbox, mixed))

        unknown = self._crlf_diff().replace("src/feature.py", "src/absent.py")
        self.assertEqual(unknown, normalize_unified_diff_line_endings(self.sandbox, unknown))

        lf_only = self._crlf_diff().replace("\r\n", "\n")
        self.assertEqual(lf_only, normalize_unified_diff_line_endings(self.sandbox, lf_only))

    def test_content_lines_shaped_like_a_header_are_still_content(self) -> None:
        """A '---'/'+++' pair ends a hunk only when both sides name one file.

        Source text can legitimately hold a dashed line followed by a plussed
        one; a correct diff deletes and adds them as ordinary content, and the
        boundary check must not mistake that for the next file section.
        """
        diff = (
            "--- a/src/feature.py\n"
            "+++ b/src/feature.py\n"
            "@@ -1,3 +1,3 @@\n"
            "--- separator\n"
            "+++ marker\n"
            " def total(rows):\n"
            "     total = 0\n"
        )

        hunks = _parse_hunks(diff)

        self.assertEqual(1, len(hunks))
        self.assertEqual(
            ["-- separator", "def total(rows):", "    total = 0"], hunks[0].preimage()
        )
        self.assertIn("@@ -1,3 +1,3 @@", normalize_unified_diff_hunk_counts(diff))


class ApplyFailureReportingTests(unittest.TestCase):
    def test_apply_failure_feeds_back_the_diagnosis_and_is_not_a_test_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = _make_sandbox(tmp)
            (sandbox / "src" / "feature.py").write_text(
                "\n".join(_sandbox_file_lines()) + "\n", encoding="utf-8"
            )
            settings = _settings(1)
            repo = LocalRepoAdapter(workspace_root=Path(tmp), settings=settings)
            bad = PatchProposal(
                unified_diff=_diff_with_unmatched_context(),
                files_changed=["src/feature.py"],
            )
            agent = ScriptedCodingAgent([bad])

            impl = RepairLoop(agent, repo, settings).run(sandbox, "add feature", _spec(), _plan(), [])

            assert impl.failure is not None
            self.assertEqual("patch_apply_failed", impl.failure.kind)
            self.assertTrue(impl.failure.diagnostics)
            # Nothing ran, so nothing may be counted as a failing test.
            self.assertEqual(0, impl.test_results.failed)
            self.assertEqual(0, impl.test_results.errors)

            feedback = impl.repair_history[0].feedback or ""
            self.assertIn("PATCH DID NOT APPLY", feedback)
            self.assertIn("DIAGNOSIS", feedback)
            self.assertIn("diverges", feedback)

    def test_repairable_missing_context_no_longer_blocks_the_repair_loop(self) -> None:
        """The same diff that used to exhaust the budget now applies.

        This is the whole point of completing the context in the apply path:
        the model's patch is correct, only its trailing context was absent.
        """
        with tempfile.TemporaryDirectory() as tmp:
            sandbox = _make_sandbox(tmp)
            (sandbox / "src" / "feature.py").write_text(
                "\n".join(_sandbox_file_lines()) + "\n", encoding="utf-8"
            )
            settings = _settings(1)
            repo = LocalRepoAdapter(workspace_root=Path(tmp), settings=settings)
            agent = ScriptedCodingAgent(
                [
                    PatchProposal(
                        unified_diff=_diff_without_trailing_context(),
                        files_changed=["src/feature.py"],
                    )
                ]
            )

            impl = RepairLoop(agent, repo, settings).run(sandbox, "add feature", _spec(), _plan(), [])

            self.assertIsNone(impl.failure)
            self.assertIn("src/feature.py", impl.files_changed)
            text = (sandbox / "src" / "feature.py").read_text(encoding="utf-8")
            self.assertIn("    total = 1", text)

    def test_blocked_implementation_does_not_report_phantom_test_failures(self) -> None:
        impl = Impl(
            branch="ai/test",
            iterations=3,
            failure=ImplFailure(
                kind="patch_apply_failed",
                detail="git apply --check failed: patch does not apply",
                diagnostics=["src/feature.py hunk '@@ -1,2 +1,2 @@' ... no trailing context ..."],
            ),
        )
        state = PipelineState(intent="x", target_repo="/tmp/repo", run_id="run-1")

        result = ImplementStage(None).verify(impl, state)  # type: ignore[arg-type]

        self.assertIs(Gate.REJECTED, result.gate)
        assert result.feedback is not None
        self.assertIn("No patch applied after 3 repair attempt(s)", result.feedback)
        self.assertIn("no tests were executed", result.feedback)
        self.assertIn("DIAGNOSIS", result.feedback)
        self.assertNotIn("tests failed", result.feedback)


if __name__ == "__main__":
    unittest.main()
