from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pipeline.adapters.github import (
    GitHubClient,
    GitHubReviewAdapter,
    GitHubScannerAdapter,
    GitWorktreeRepoAdapter,
)
from pipeline.adapters.base import ReviewAdapter
from pipeline.adapters.local import (
    LocalAdapters,
    LocalLedgerStore,
    LocalLLMAdapter,
    LocalReleaseAdapter,
    LocalRepoAdapter,
    LocalReviewAdapter,
    LocalScannerAdapter,
)
from pipeline.contracts import (
    AcceptanceCriterion,
    CIReport,
    Impl,
    PatchProposal,
    Plan,
    ReviewAssistantReport,
    ReviewTicket,
    Spec,
    Task,
    TestResults,
)
from pipeline.repair import RepairLoop
from pipeline.runner import PipelineRunner
from pipeline.settings import Settings
from pipeline.utils import unified_diff
from tests.support import copy_toy_service


def run_git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
        },
    )
    if proc.returncode != 0:
        raise AssertionError(proc.stderr or proc.stdout)
    return proc.stdout.strip()


def make_git_repo(root: Path) -> Path:
    repo = root / "repo"
    repo.mkdir()
    copy_toy_service(repo)
    run_git(repo, "init")
    run_git(repo, "add", ".")
    run_git(repo, "commit", "-m", "initial")
    return repo


class GitHubClientTests(unittest.TestCase):
    def test_cross_origin_redirect_is_rejected_before_forwarding_token(self) -> None:
        seen: dict[str, str | None] = {}

        class RedirectingOpener:
            def __init__(self, handler: object) -> None:
                self.handler = handler

            def open(self, request: object, timeout: float) -> object:
                seen["authorization"] = request.get_header("Authorization")  # type: ignore[attr-defined]
                self.handler.redirect_request(  # type: ignore[attr-defined]
                    request,
                    None,
                    302,
                    "Found",
                    {},
                    "http://127.0.0.1:8001/capture",
                )
                raise AssertionError("Cross-origin redirect should have been rejected.")

        client = GitHubClient("test-token", api_url="http://127.0.0.1:8000/api")
        with patch(
            "pipeline.utils.urllib.request.build_opener",
            side_effect=lambda handler: RedirectingOpener(handler),
        ):
            with self.assertRaisesRegex(ValueError, "configured origin"):
                client.request("GET", "/repos/owner/repo")

        self.assertEqual("Bearer test-token", seen["authorization"])

    def test_same_base_redirect_remains_available(self) -> None:
        seen: dict[str, str | None] = {}

        class Response:
            def __enter__(self) -> "Response":
                return self

            def __exit__(self, *args: object) -> None:
                return None

            def read(self) -> bytes:
                return b'{"ok": true}'

        class RedirectingOpener:
            def __init__(self, handler: object) -> None:
                self.handler = handler

            def open(self, request: object, timeout: float) -> Response:
                redirected = self.handler.redirect_request(  # type: ignore[attr-defined]
                    request,
                    None,
                    302,
                    "Found",
                    {},
                    "http://127.0.0.1:8000/api/final",
                )
                seen["authorization"] = redirected.get_header("Authorization")
                seen["url"] = redirected.full_url
                return Response()

        client = GitHubClient("test-token", api_url="http://127.0.0.1:8000/api")
        with patch(
            "pipeline.utils.urllib.request.build_opener",
            side_effect=lambda handler: RedirectingOpener(handler),
        ):
            result = client.request("GET", "/start")

        self.assertEqual({"ok": True}, result)
        self.assertEqual("Bearer test-token", seen["authorization"])
        self.assertEqual("http://127.0.0.1:8000/api/final", seen["url"])


class GitWorktreeAdapterTests(unittest.TestCase):
    def test_repair_loop_rewinds_failed_committed_attempt_before_next_patch(self) -> None:
        class SequenceAgent:
            def __init__(self, proposals: list[PatchProposal]) -> None:
                self.proposals = list(proposals)

            def propose_patch(self, *args: object, **kwargs: object) -> PatchProposal:
                return self.proposals.pop(0)

        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo = make_git_repo(workspace)
            target_repo = repo / "toy-service"
            settings = Settings(sandbox_mode="process", repair_budget=2)
            adapter = GitWorktreeRepoAdapter(
                workspace_root=workspace,
                base_ref="HEAD",
                settings=settings,
            )
            sandbox = adapter.create_sandbox(target_repo, "repairrewind")
            api_path = sandbox / "src" / "toy_service" / "api.py"
            before = api_path.read_text(encoding="utf-8")
            after = before.replace(
                "from fastapi import FastAPI, HTTPException",
                "from fastapi import FastAPI, HTTPException, Query",
                1,
            )
            first = PatchProposal(
                unified_diff=unified_diff(
                    before,
                    after,
                    "a/src/toy_service/api.py",
                    "b/src/toy_service/api.py",
                ),
                files_changed=["src/toy_service/api.py"],
            )
            invalid = PatchProposal(
                unified_diff=(
                    "diff --git a/src/toy_service/api.py b/src/toy_service/api.py\n"
                    "--- a/src/toy_service/api.py\n"
                    "+++ b/src/toy_service/api.py\n"
                    "@@ -1,1 +1,1 @@\n"
                    "-not present in the original file\n"
                    "+still not present\n"
                ),
                files_changed=["src/toy_service/api.py"],
            )
            spec = Spec(
                goal="change API",
                acceptance_criteria=[
                    AcceptanceCriterion(id="AC-1", statement="API changes", testable=True)
                ],
            )
            plan = Plan(
                tasks=[
                    Task(
                        file="src/toy_service/api.py",
                        symbol="create_app",
                        change_type="modify",
                        why="test transactionality",
                    )
                ]
            )
            base_sha = run_git(sandbox.parent, "rev-parse", "HEAD")

            with patch.object(
                adapter,
                "run_tests",
                side_effect=lambda _sandbox: (
                    (_sandbox / "attempt-only.txt").write_text("discard me\n", encoding="utf-8"),
                    TestResults(failed=1, failures=["FAIL: force repair"]),
                )[1],
            ):
                impl = RepairLoop(  # type: ignore[arg-type]
                    SequenceAgent([first, invalid]),
                    adapter,
                    settings,
                ).run(sandbox, "change API", spec, plan, [])

            self.assertIsNone(impl.commit_sha)
            assert impl.failure is not None
            self.assertEqual("patch_apply_failed", impl.failure.kind)
            self.assertEqual(base_sha, run_git(sandbox.parent, "rev-parse", "HEAD"))
            self.assertEqual("", run_git(sandbox.parent, "status", "--porcelain"))
            self.assertFalse((sandbox / "attempt-only.txt").exists())

    def test_restore_reconciles_legacy_dirty_repair_worktree_to_matching_ancestor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo = make_git_repo(workspace)
            target_repo = repo / "toy-service"
            first = GitWorktreeRepoAdapter(workspace_root=workspace, base_ref="HEAD")
            sandbox = first.create_sandbox(target_repo, "legacyrepair")
            api_path = sandbox / "src" / "toy_service" / "api.py"
            before = api_path.read_text(encoding="utf-8")
            after = before.replace(
                "from fastapi import FastAPI, HTTPException",
                "from fastapi import FastAPI, HTTPException, Query",
                1,
            )
            proposal = PatchProposal(
                unified_diff=unified_diff(
                    before,
                    after,
                    "a/src/toy_service/api.py",
                    "b/src/toy_service/api.py",
                ),
                files_changed=["src/toy_service/api.py"],
            )
            base_sha = run_git(sandbox.parent, "rev-parse", "HEAD")
            impl = first.apply_patch_proposal(sandbox, proposal, "change API", Spec(goal="change"))
            self.assertNotEqual(base_sha, impl.commit_sha)

            run_git(
                sandbox.parent,
                "restore",
                "--source",
                base_sha,
                "--worktree",
                "--",
                "toy-service",
            )
            self.assertNotEqual("", run_git(sandbox.parent, "status", "--porcelain"))

            restored = GitWorktreeRepoAdapter(workspace_root=workspace, base_ref="HEAD")
            restored.restore_sandbox(
                sandbox,
                target_repo,
                "legacyrepair",
                branch=impl.branch,
                commit_sha=None,
            )

            self.assertEqual(base_sha, restored.compute_commit_sha(sandbox))
            self.assertEqual("", run_git(sandbox.parent, "status", "--porcelain"))

    def test_restore_rejects_legacy_target_changes_that_match_no_ancestor(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo = make_git_repo(workspace)
            target_repo = repo / "toy-service"
            first = GitWorktreeRepoAdapter(workspace_root=workspace, base_ref="HEAD")
            sandbox = first.create_sandbox(target_repo, "legacyunknown")
            api_path = sandbox / "src" / "toy_service" / "api.py"
            api_path.write_text(
                api_path.read_text(encoding="utf-8") + "\n# unrelated local edit\n",
                encoding="utf-8",
            )

            restored = GitWorktreeRepoAdapter(workspace_root=workspace, base_ref="HEAD")
            with self.assertRaisesRegex(ValueError, "do not match any recent ancestor"):
                restored.restore_sandbox(
                    sandbox,
                    target_repo,
                    "legacyunknown",
                    branch="ai/legacyunknown",
                    commit_sha=None,
                )

            self.assertIn("unrelated local edit", api_path.read_text(encoding="utf-8"))

    def test_restore_rejects_untracked_legacy_files_without_deleting_them(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo = make_git_repo(workspace)
            target_repo = repo / "toy-service"
            first = GitWorktreeRepoAdapter(workspace_root=workspace, base_ref="HEAD")
            sandbox = first.create_sandbox(target_repo, "legacyuntracked")
            unexpected = sandbox / "unexpected.txt"
            unexpected.write_text("keep until explicitly resolved\n", encoding="utf-8")

            restored = GitWorktreeRepoAdapter(workspace_root=workspace, base_ref="HEAD")
            with self.assertRaisesRegex(ValueError, "untracked files"):
                restored.restore_sandbox(
                    sandbox,
                    target_repo,
                    "legacyuntracked",
                    branch="ai/legacyuntracked",
                    commit_sha=None,
                )

            self.assertTrue(unexpected.exists())

    def test_worktree_commit_uses_real_sha_without_mutating_original_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo = make_git_repo(workspace)
            target_repo = repo / "toy-service"
            adapter = GitWorktreeRepoAdapter(workspace_root=workspace, base_ref="HEAD")
            sandbox = adapter.create_sandbox(target_repo, "run123")
            index = adapter.build_index(target_repo)
            llm = LocalLLMAdapter()
            spec = llm.generate_spec("Add pagination to list tasks")
            plan = llm.generate_plan("Add pagination to list tasks", spec, index)

            impl = adapter.apply_plan(sandbox, "Add pagination to list tasks", spec, plan)

            self.assertEqual("ai/run123", impl.branch)
            self.assertRegex(impl.commit_sha or "", r"^[0-9a-f]{40}$")
            self.assertIn("tests/test_service.py", impl.files_changed)
            self.assertIn(
                "test_list_tasks_returns_all_tasks",
                (target_repo / "tests" / "test_service.py").read_text(),
            )
            self.assertIn(
                "test_list_tasks_pagination_happy_path",
                (sandbox / "tests" / "test_service.py").read_text(),
            )

    def test_patch_apply_failure_keeps_missing_commit_signal_for_repair(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo = make_git_repo(workspace)
            target_repo = repo / "toy-service"
            adapter = GitWorktreeRepoAdapter(workspace_root=workspace, base_ref="HEAD")
            sandbox = adapter.create_sandbox(target_repo, "badpatch")
            spec = LocalLLMAdapter().generate_spec("Add pagination to list tasks")
            proposal = PatchProposal(
                unified_diff=(
                    "diff --git a/src/toy_service/api.py b/src/toy_service/api.py\n"
                    "--- a/src/toy_service/api.py\n"
                    "+++ b/src/toy_service/api.py\n"
                    "@@ malformed hunk header @@\n"
                ),
                files_changed=["src/toy_service/api.py"],
            )

            impl = adapter.apply_patch_proposal(
                sandbox,
                proposal,
                "Add pagination to list tasks",
                spec,
            )

            self.assertEqual("ai/badpatch", impl.branch)
            self.assertIsNone(impl.commit_sha)
            assert impl.failure is not None
            self.assertEqual("patch_apply_failed", impl.failure.kind)
            self.assertIn("git apply --check failed", impl.failure.detail)
            # No test ran, so nothing may be reported as a failing test.
            self.assertEqual(0, impl.test_results.failed)
            self.assertEqual([], impl.test_results.failures)
            self.assertEqual("", run_git(sandbox.parent, "status", "--porcelain"))

    def test_patch_applies_inside_nested_target_and_creates_real_commit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo = make_git_repo(workspace)
            target_repo = repo / "toy-service"
            adapter = GitWorktreeRepoAdapter(workspace_root=workspace, base_ref="HEAD")
            sandbox = adapter.create_sandbox(target_repo, "nestedpatch")
            spec = LocalLLMAdapter().generate_spec("Add pagination to list tasks")
            api_path = sandbox / "src" / "toy_service" / "api.py"
            before = api_path.read_text(encoding="utf-8")
            after = before.replace(
                "from fastapi import FastAPI, HTTPException",
                "from fastapi import FastAPI, HTTPException, Query",
                1,
            )
            proposal = PatchProposal(
                unified_diff=unified_diff(
                    before,
                    after,
                    "a/src/toy_service/api.py",
                    "b/src/toy_service/api.py",
                ),
                files_changed=["src/toy_service/api.py"],
            )
            base_sha = run_git(sandbox.parent, "rev-parse", "HEAD")

            impl = adapter.apply_patch_proposal(
                sandbox,
                proposal,
                "Add pagination to list tasks",
                spec,
            )

            self.assertEqual("ai/nestedpatch", impl.branch)
            self.assertRegex(
                impl.commit_sha or "",
                r"^[0-9a-f]{40}$",
                msg=str(impl.test_results.failures),
            )
            self.assertNotEqual(base_sha, impl.commit_sha)
            self.assertIn("HTTPException, Query", api_path.read_text(encoding="utf-8"))
            self.assertEqual("", run_git(sandbox.parent, "status", "--porcelain"))

    @staticmethod
    def _write_runtime_output(sandbox: Path) -> Path:
        """Recreate what the pipeline itself leaves inside a GitHub worktree."""
        artifacts = sandbox / ".pipeline-artifacts"
        artifacts.mkdir(parents=True, exist_ok=True)
        for name in (
            "gitleaks.log",
            "mypy.log",
            "pip-audit.log",
            "pip-install.log",
            "ruff.log",
            "semgrep.log",
            "tests.log",
            "venv-create.log",
        ):
            (artifacts / name).write_text(f"$ {name}\n", encoding="utf-8")
        venv_bin = sandbox / ".venv" / "bin"
        venv_bin.mkdir(parents=True, exist_ok=True)
        (venv_bin / "python").write_text("", encoding="utf-8")
        return artifacts

    def test_repair_base_capture_ignores_the_pipelines_own_runtime_output(self) -> None:
        # Run b9861e0af603 crashed here: static_gate wrote its tool logs into the
        # worktree, and the next implement pass read them as a dirty repository.
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo = make_git_repo(workspace)
            target_repo = repo / "toy-service"
            adapter = GitWorktreeRepoAdapter(workspace_root=workspace, base_ref="HEAD")
            sandbox = adapter.create_sandbox(target_repo, "runtimeoutput")

            first = adapter.capture_repair_base(sandbox)
            self._write_runtime_output(sandbox)
            second = adapter.capture_repair_base(sandbox)

            self.assertRegex(first, r"^[0-9a-f]{40}$")
            self.assertEqual(first, second)

    def test_repair_restore_keeps_tool_logs_and_drops_the_failed_attempt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo = make_git_repo(workspace)
            target_repo = repo / "toy-service"
            adapter = GitWorktreeRepoAdapter(workspace_root=workspace, base_ref="HEAD")
            sandbox = adapter.create_sandbox(target_repo, "runtimerestore")
            base = adapter.capture_repair_base(sandbox)
            artifacts = self._write_runtime_output(sandbox)
            attempt_file = sandbox / "src" / "toy_service" / "pagination.py"
            attempt_file.write_text("PAGE_SIZE = 6\n", encoding="utf-8")

            adapter.restore_repair_base(sandbox, base)

            self.assertFalse(attempt_file.exists())
            self.assertTrue((artifacts / "ruff.log").is_file())
            self.assertTrue((sandbox / ".venv" / "bin" / "python").is_file())

    def test_worktree_restore_accepts_runtime_output_from_an_earlier_process(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo = make_git_repo(workspace)
            target_repo = repo / "toy-service"
            first = GitWorktreeRepoAdapter(workspace_root=workspace, base_ref="HEAD")
            sandbox = first.create_sandbox(target_repo, "runtimeresume")
            head = run_git(sandbox.parent, "rev-parse", "HEAD")
            self._write_runtime_output(sandbox)

            restored = GitWorktreeRepoAdapter(workspace_root=workspace, base_ref="HEAD")
            restored.restore_sandbox(
                sandbox,
                target_repo,
                "runtimeresume",
                branch="ai/runtimeresume",
                commit_sha=head,
            )

            self.assertEqual(head, restored.compute_commit_sha(sandbox))

    def test_a_real_untracked_source_file_still_blocks_the_repair_loop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo = make_git_repo(workspace)
            target_repo = repo / "toy-service"
            adapter = GitWorktreeRepoAdapter(workspace_root=workspace, base_ref="HEAD")
            sandbox = adapter.create_sandbox(target_repo, "dirtysource")
            (sandbox / "src" / "toy_service" / "stray.py").write_text("x = 1\n", encoding="utf-8")

            with self.assertRaisesRegex(RuntimeError, "must be clean"):
                adapter.capture_repair_base(sandbox)

    def test_fresh_adapter_restores_validated_worktree_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            repo = make_git_repo(workspace)
            target_repo = repo / "toy-service"
            first = GitWorktreeRepoAdapter(workspace_root=workspace, base_ref="HEAD")
            sandbox = first.create_sandbox(target_repo, "restore123")
            llm = LocalLLMAdapter()
            spec = llm.generate_spec("Add pagination to list tasks")
            plan = llm.generate_plan("Add pagination to list tasks", spec, first.build_index(target_repo))
            impl = first.apply_plan(sandbox, "Add pagination to list tasks", spec, plan)

            restored = GitWorktreeRepoAdapter(workspace_root=workspace, base_ref="HEAD")
            restored.restore_sandbox(
                sandbox,
                target_repo,
                "restore123",
                branch=impl.branch,
                commit_sha=impl.commit_sha,
            )

            self.assertEqual(impl.commit_sha, restored.compute_commit_sha(sandbox))
            self.assertIn("TaskPage", restored.summarize_diff(sandbox, target_repo))

            with self.assertRaisesRegex(ValueError, "head changed"):
                restored.restore_sandbox(
                    sandbox,
                    target_repo,
                    "restore123",
                    branch=impl.branch,
                    commit_sha="0" * 40,
                )

            with self.assertRaisesRegex(ValueError, "does not match"):
                restored.restore_sandbox(
                    target_repo,
                    target_repo,
                    "restore123",
                    branch=impl.branch,
                    commit_sha=impl.commit_sha,
                )

            shutil.rmtree(sandbox.parent)
            with self.assertRaisesRegex(FileNotFoundError, "no longer exists"):
                restored.restore_sandbox(
                    sandbox,
                    target_repo,
                    "restore123",
                    branch=impl.branch,
                    commit_sha=impl.commit_sha,
                )


class FakeRepoAdapter:
    def __init__(self) -> None:
        self.pushes: list[tuple[str, str, str | None]] = []

    def push_branch(self, branch: str, remote_url: str, token: str | None = None) -> None:
        self.pushes.append((branch, remote_url, token))


class FakeGitHubClient:
    def __init__(self) -> None:
        self.pull_sha = "abc123"
        self.reviews: list[dict[str, Any]] = []
        self.comments: list[str] = []
        self.check_runs: list[dict[str, Any]] = []

    def create_or_update_pull(self, **_: Any) -> dict[str, Any]:
        return {"number": 7, "html_url": "https://github.example/pr/7"}

    def post_issue_comment(self, repo: str, number: int, body: str) -> dict[str, Any]:
        self.comments.append(body)
        return {"repo": repo, "number": number}

    def get_pull(self, repo: str, number: int) -> dict[str, Any]:
        return {"head": {"sha": self.pull_sha}}

    def list_reviews(self, repo: str, number: int) -> list[dict[str, Any]]:
        return self.reviews

    def list_check_runs(self, repo: str, sha: str) -> list[dict[str, Any]]:
        return self.check_runs


class GitHubReviewAdapterTests(unittest.TestCase):
    def test_adapter_implements_review_contract(self) -> None:
        self.assertTrue(issubclass(GitHubReviewAdapter, ReviewAdapter))

    def test_create_ticket_posts_evidence_and_records_pr_metadata(self) -> None:
        settings = Settings(
            mode="github-pr",
            github_token="token",
            github_repo="owner/repo",
            base_ref="main",
        )
        fake_repo = FakeRepoAdapter()
        fake_client = FakeGitHubClient()
        adapter = GitHubReviewAdapter(settings, fake_repo, fake_client)  # type: ignore[arg-type]
        spec = LocalLLMAdapter().generate_spec("demo")
        evidence = self._evidence(spec)

        ticket = adapter.create_ticket(evidence)

        self.assertEqual("github", ticket.provider)
        self.assertEqual(7, ticket.pr_number)
        self.assertEqual("abc123", ticket.head_sha)
        self.assertEqual([("ai/run", "https://github.com/owner/repo.git", "token")], fake_repo.pushes)
        self.assertIn('"policy_version": "v1"', fake_client.comments[0])
        self.assertIn("Fingerprint", fake_client.comments[0])

    def test_resolve_ticket_requires_current_head_approval(self) -> None:
        settings = Settings(mode="github-pr", github_repo="owner/repo")
        fake_client = FakeGitHubClient()
        adapter = GitHubReviewAdapter(settings, FakeRepoAdapter(), fake_client)  # type: ignore[arg-type]
        ticket = ReviewTicket(
            fingerprint="fp",
            evidence_summary="summary",
            provider="github",
            repo="owner/repo",
            pr_number=7,
            head_sha="abc123",
        )
        fake_client.reviews = [
            {
                "state": "APPROVED",
                "commit_id": "abc123",
                "submitted_at": "2026-01-01T00:00:00Z",
                "user": {"login": "reviewer"},
            }
        ]

        resolved = adapter.resolve_ticket(ticket, approved=True)

        self.assertTrue(resolved.approved)

    def test_resolve_ticket_rejects_stale_head_and_requested_changes(self) -> None:
        settings = Settings(mode="github-pr", github_repo="owner/repo")
        fake_client = FakeGitHubClient()
        adapter = GitHubReviewAdapter(settings, FakeRepoAdapter(), fake_client)  # type: ignore[arg-type]
        ticket = ReviewTicket(
            fingerprint="fp",
            evidence_summary="summary",
            provider="github",
            repo="owner/repo",
            pr_number=7,
            head_sha="abc123",
        )
        fake_client.pull_sha = "def456"
        with self.assertRaisesRegex(ValueError, "stale"):
            adapter.resolve_ticket(ticket, approved=True)

        fake_client.pull_sha = "abc123"
        fake_client.reviews = [
            {
                "state": "CHANGES_REQUESTED",
                "commit_id": "abc123",
                "submitted_at": "2026-01-01T00:00:00Z",
                "user": {"login": "reviewer"},
            }
        ]
        with self.assertRaisesRegex(ValueError, "requested changes"):
            adapter.resolve_ticket(ticket, approved=True)

    def test_attach_assistant_report_posts_advisory_without_approval(self) -> None:
        settings = Settings(mode="github-pr", github_repo="owner/repo")
        fake_client = FakeGitHubClient()
        adapter = GitHubReviewAdapter(settings, FakeRepoAdapter(), fake_client)  # type: ignore[arg-type]
        ticket = ReviewTicket(
            fingerprint="fp",
            evidence_summary="summary",
            provider="github",
            repo="owner/repo",
            pr_number=7,
            head_sha="abc123",
        )
        report = ReviewAssistantReport(
            evidence_fingerprint="fp",
            summary="Review the compatibility implication.",
            change_summary="One return value changed.",
            confidence=0.8,
        )

        updated = adapter.attach_assistant_report(ticket, report)

        self.assertIsNone(updated.approved)
        self.assertEqual(report, updated.assistant_report)
        self.assertIn("advisory", fake_client.comments[-1].lower())
        self.assertIn("does not approve", fake_client.comments[-1].lower())

        with self.assertRaisesRegex(ValueError, "does not match"):
            adapter.attach_assistant_report(
                ticket,
                report.model_copy(update={"evidence_fingerprint": "stale"}),
            )

    def _evidence(self, spec):
        from pipeline.contracts import AdequacyReport, EvidenceBundle, Plan, StaticReport

        impl = Impl(
            branch="ai/run",
            commit_sha="abc123",
            files_changed=["tests/test_service.py"],
            test_results=TestResults(passed=1),
        )
        return EvidenceBundle(
            run_id="run",
            intent="demo",
            spec=spec,
            plan=Plan(),
            impl=impl,
            static_report=StaticReport(),
            adequacy=AdequacyReport(),
            risk_score=0.1,
            fingerprint="fp",
            trace_id="run",
        )


class GitHubCITests(unittest.TestCase):
    def test_required_checks_must_succeed(self) -> None:
        settings = Settings(
            mode="github-pr",
            github_repo="owner/repo",
            required_checks=["quality", "secret-scan"],
            ci_timeout_seconds=0,
            ci_poll_seconds=0,
        )
        fake_client = FakeGitHubClient()
        fake_client.check_runs = [
            {"id": 1, "name": "quality", "status": "completed", "conclusion": "success"},
            {"id": 2, "name": "secret-scan", "status": "completed", "conclusion": "success"},
        ]
        adapter = GitHubScannerAdapter(settings, fake_client)  # type: ignore[arg-type]
        impl = Impl(branch="ai/run", commit_sha="abc123")

        report = adapter.run_ci_checks(Path("."), impl, LocalScannerAdapter().run_static_checks, None)  # type: ignore[arg-type]

        self.assertEqual("passed", report.status)
        self.assertEqual("abc123", report.head_sha)

    def test_missing_or_failed_checks_reject(self) -> None:
        settings = Settings(
            mode="github-pr",
            github_repo="owner/repo",
            required_checks=["quality", "secret-scan"],
            ci_timeout_seconds=0,
            ci_poll_seconds=0,
        )
        fake_client = FakeGitHubClient()
        fake_client.check_runs = [
            {"id": 1, "name": "quality", "status": "completed", "conclusion": "failure"},
        ]
        adapter = GitHubScannerAdapter(settings, fake_client)  # type: ignore[arg-type]
        impl = Impl(branch="ai/run", commit_sha="abc123")

        report = adapter.run_ci_checks(Path("."), impl, None, None)  # type: ignore[arg-type]

        self.assertEqual("failed", report.status)
        self.assertIn("Required check quality concluded failure.", report.details)
        self.assertIn("Missing required check: secret-scan", report.details)

    def test_stale_required_check_rejects(self) -> None:
        settings = Settings(
            mode="github-pr",
            github_repo="owner/repo",
            required_checks=["quality"],
            ci_timeout_seconds=0,
            ci_poll_seconds=0,
        )
        fake_client = FakeGitHubClient()
        fake_client.check_runs = [
            {
                "id": 1,
                "name": "quality",
                "head_sha": "oldsha",
                "status": "completed",
                "conclusion": "success",
            },
        ]
        adapter = GitHubScannerAdapter(settings, fake_client)  # type: ignore[arg-type]
        impl = Impl(branch="ai/run", commit_sha="abc123")

        report = adapter.run_ci_checks(Path("."), impl, None, None)  # type: ignore[arg-type]

        self.assertEqual("failed", report.status)
        self.assertIn("Required check quality is stale for head oldsha.", report.details)


class FakeReviewAdapter(LocalReviewAdapter):
    def create_ticket(self, evidence):
        return ReviewTicket(
            fingerprint=evidence.fingerprint,
            evidence_summary="summary",
            provider="github",
            repo="owner/repo",
            pr_number=1,
            pr_url="https://github.example/pr/1",
            base_ref="main",
            head_ref=evidence.impl.branch,
            head_sha=evidence.impl.commit_sha,
        )

    def resolve_ticket(self, ticket: ReviewTicket, approved: bool, reason: str | None = None):
        return ticket.model_copy(update={"approved": approved, "reason": reason or "approved"})


class FakeScannerAdapter(LocalScannerAdapter):
    def run_ci_checks(self, sandbox_path, impl, static_report, adequacy):
        return CIReport(
            status="passed",
            checks={"quality": True, "secret-scan": True},
            head_sha=impl.commit_sha,
        )


class FailingScannerAdapter(LocalScannerAdapter):
    def run_ci_checks(self, sandbox_path, impl, static_report, adequacy):
        return CIReport(
            status="failed",
            checks={"quality": False},
            details=["quality failed"],
            head_sha=impl.commit_sha,
        )


class GitHubModeIntegrationTests(unittest.TestCase):
    def make_runner(self, workspace: Path, target_repo: Path, settings: Settings, scanner) -> PipelineRunner:
        adapters = LocalAdapters(
            llm=LocalLLMAdapter(),
            repo=LocalRepoAdapter(workspace_root=workspace, settings=settings),
            scanner=scanner,
            review=FakeReviewAdapter(),
            release=LocalReleaseAdapter(),
            ledger=LocalLedgerStore(workspace / "ledger.sqlite3"),
        )
        return PipelineRunner(
            workspace_root=workspace,
            target_repo=target_repo,
            settings=settings,
            adapters=adapters,
        )

    def test_github_mode_stops_at_ready_to_merge_after_review_and_ci(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            settings = Settings(
                mode="github-pr", sandbox_mode="process", ci_timeout_seconds=0, ci_poll_seconds=0
            )
            runner = self.make_runner(workspace, target_repo, settings, FakeScannerAdapter(settings))
            state = runner.build_state(
                "Add pagination to list tasks",
                scenario="pagination",
                auto_approve=False,
            )
            awaiting = runner.run_pipeline(state)

            result = runner.resume_review(awaiting.run_id, approved=True, reason="approved")

            self.assertEqual("ready_to_merge", result.status)
            self.assertEqual([], result.merged_files)
            self.assertEqual("owner/repo", result.evidence.review_metadata["repo"])
            self.assertEqual(1, result.evidence.review_metadata["pr_number"])
            self.assertEqual(result.impl.commit_sha, result.evidence.review_metadata["head_sha"])

    def test_github_mode_auto_approve_still_waits_for_human_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            settings = Settings(
                mode="github-pr", sandbox_mode="process", ci_timeout_seconds=0, ci_poll_seconds=0
            )
            runner = self.make_runner(workspace, target_repo, settings, FakeScannerAdapter(settings))
            state = runner.build_state(
                "Add pagination to list tasks",
                scenario="pagination",
                auto_approve=True,
            )

            result = runner.run_pipeline(state)

            self.assertEqual("awaiting_human", result.status)
            self.assertIsNotNone(result.review_ticket)
            self.assertIsNone(result.ci_report)

    def test_github_mode_failed_ci_does_not_become_ready_to_merge(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            target_repo = copy_toy_service(workspace)
            settings = Settings(
                mode="github-pr",
                sandbox_mode="process",
                ci_timeout_seconds=0,
                ci_poll_seconds=0,
                max_attempts=1,
            )
            runner = self.make_runner(workspace, target_repo, settings, FailingScannerAdapter(settings))
            state = runner.build_state(
                "Add pagination to list tasks",
                scenario="pagination",
                auto_approve=False,
            )
            awaiting = runner.run_pipeline(state)

            result = runner.resume_review(awaiting.run_id, approved=True, reason="approved")

            self.assertEqual("failed", result.status)
            self.assertIsNotNone(result.ci_report)
            self.assertEqual("failed", result.ci_report.status)
            # The run is recorded, but as a failure: nothing may report it as
            # shipped, and the reason has to survive for the console and CLI.
            record = runner.adapters.ledger.load_run_record(awaiting.run_id)
            self.assertIsNotNone(record)
            assert record is not None
            self.assertEqual("failed", record.outcome)
            self.assertTrue(record.failure_reasons)


if __name__ == "__main__":
    unittest.main()
