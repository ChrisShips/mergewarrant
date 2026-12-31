from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
from typing import Callable

from .errors import ControlError

# Every ledger table keyed by ``run_id``. A cleanup that skipped one of them
# would leave the console rendering half a run: ``list_runs`` unions
# ``run_records`` and ``checkpoints``, and a stale ``reviews`` row would still
# hand a fingerprint and PR link to the next reader.
LEDGER_TABLES: tuple[str, ...] = ("checkpoints", "run_records", "reviews", "artifacts")

# ``PipelineRunner`` mints run ids as a 12-character uuid fragment. Anything
# outside this alphabet cannot name a run, and would only ever be an attempt to
# walk out of ``.pipeline/`` through the URL path segment.
RUN_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

# The branch ``GitWorktreeRepoAdapter`` creates for a run. Cleanup deletes only
# this exact local ref, never a base branch and never anything on the remote:
# the PR and its pushed head stay untouched and reviewable after cleanup.
BRANCH_PREFIX = "ai"

GitRunner = Callable[[Path, tuple[str, ...]], "GitResult"]


@dataclass(frozen=True)
class GitResult:
    returncode: int
    output: str


@dataclass
class CleanupReport:
    """What a cleanup actually removed, plus what it could not."""

    run_id: str
    removed: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class RunCleaner:
    """Delete every local artifact one run produced.

    Scope is deliberately narrow: ledger rows for the run, its evidence
    directory, its sandbox/worktree directory and the local ``ai/<run_id>``
    branch. Nothing outside ``.pipeline/`` is touched, the target checkout is
    never modified, and no remote call is made.

    Order matters. The ledger rows are deleted last so that a failed
    filesystem removal leaves the run visible and retryable instead of hiding
    orphaned artifacts from the console.
    """

    def __init__(
        self,
        workspace_root: Path,
        ledger_path: Path,
        artifacts_dir: Path,
        target_repo: Path,
        git_runner: GitRunner | None = None,
    ) -> None:
        self.workspace_root = workspace_root.resolve()
        self.ledger_path = ledger_path
        self.artifacts_dir = artifacts_dir
        self.runs_dir = self.workspace_root / ".pipeline" / "runs"
        self.target_repo = target_repo
        self._git_runner = git_runner or self._run_git

    def clean(self, run_id: str) -> CleanupReport:
        if not RUN_ID_PATTERN.match(run_id):
            raise ControlError(f"Not a valid run id: {run_id}", status_code=400)

        run_dir = self._scoped(self.runs_dir, run_id)
        artifact_dir = self._scoped(self.artifacts_dir, run_id)
        tables = self._tables_holding(run_id)
        if not tables and not run_dir.exists() and not artifact_dir.exists():
            raise ControlError(f"Unknown run: {run_id}", status_code=404)

        report = CleanupReport(run_id=run_id)
        self._release_worktree(run_id, run_dir, report)
        self._remove_tree(run_dir, "sandbox", report)
        self._remove_tree(artifact_dir, "artifacts", report)
        self._delete_rows(run_id, tables, report)
        return report

    # ------------------------------------------------------------------ git

    def _release_worktree(self, run_id: str, run_dir: Path, report: CleanupReport) -> None:
        """Unregister the git worktree before its directory disappears.

        Deleting the directory alone leaves a stale entry in ``.git/worktrees``
        and keeps the branch checked out, so the next run on the same id would
        fail to create its worktree.
        """
        worktree = run_dir / "worktree"
        branch = f"{BRANCH_PREFIX}/{run_id}"
        git_root = self._git_root(report)
        if git_root is None:
            if worktree.exists():
                report.warnings.append(
                    "git metadata was left untouched: the console target is not a git checkout."
                )
            return

        if worktree.exists():
            removal = self._git(git_root, "worktree", "remove", "--force", str(worktree))
            if removal.returncode == 0:
                report.removed.append("worktree")
            else:
                # Fall through to the directory removal below; ``prune`` then
                # drops the registration that ``remove`` refused to.
                report.warnings.append(f"git worktree remove failed: {removal.output}")
        # Runs that never reached a worktree still leave nothing to prune, so
        # this is cheap, and it repairs registrations orphaned by an earlier
        # crash.
        self._git(git_root, "worktree", "prune")

        if self._git(git_root, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}").returncode == 0:
            deletion = self._git(git_root, "branch", "-D", branch)
            if deletion.returncode == 0:
                report.removed.append(f"branch:{branch}")
            else:
                report.warnings.append(f"local branch {branch} was kept: {deletion.output}")

    def _git_root(self, report: CleanupReport) -> Path | None:
        if not self.target_repo.is_dir():
            return None
        result = self._git(self.target_repo, "rev-parse", "--show-toplevel")
        if result.returncode != 0 or not result.output:
            report.warnings.append(f"git root lookup failed: {result.output}")
            return None
        return Path(result.output).resolve()

    def _git(self, cwd: Path, *args: str) -> GitResult:
        return self._git_runner(cwd, args)

    @staticmethod
    def _run_git(cwd: Path, args: tuple[str, ...]) -> GitResult:
        proc = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
        )
        output = (proc.stdout.strip() or proc.stderr.strip()) if proc.returncode else proc.stdout.strip()
        return GitResult(returncode=proc.returncode, output=output.strip())

    # ------------------------------------------------------------------- fs

    def _remove_tree(self, path: Path, label: str, report: CleanupReport) -> None:
        if not path.exists():
            return
        try:
            shutil.rmtree(path)
        except OSError as exc:
            # Stop before the ledger rows go: the run must stay listed while
            # its artifacts are still on disk.
            raise ControlError(
                f"Could not remove the {label} directory for this run: {exc}",
                status_code=500,
            ) from exc
        report.removed.append(label)

    def _scoped(self, parent: Path, run_id: str) -> Path:
        """Resolve ``parent/run_id``, refusing anything that leaves ``parent``.

        ``RUN_ID_PATTERN`` already rejects separators; this also catches a
        symlinked run directory, whose resolved parent is somewhere else
        entirely and which ``rmtree`` would happily follow.
        """
        resolved_parent = parent.resolve()
        candidate = (resolved_parent / run_id).resolve()
        if candidate.parent != resolved_parent:
            raise ControlError(f"Refusing to delete outside {parent.name}/", status_code=400)
        return candidate

    # --------------------------------------------------------------- ledger

    def _connect(self) -> sqlite3.Connection:
        # A short timeout rather than none: the ledger is only ever written by
        # a worker, and the console refuses cleanup while one runs, so a lock
        # here means something unexpected holds it and waiting forever would
        # hang the request.
        return sqlite3.connect(self.ledger_path, timeout=5)

    def _tables_holding(self, run_id: str) -> list[str]:
        if not self.ledger_path.is_file():
            return []
        conn = self._connect()
        try:
            present = {
                str(row[0])
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            return [
                table
                for table in LEDGER_TABLES
                if table in present
                and conn.execute(
                    f"SELECT 1 FROM {table} WHERE run_id = ? LIMIT 1",  # noqa: S608 - fixed allowlist.
                    (run_id,),
                ).fetchone()
            ]
        finally:
            conn.close()

    def _delete_rows(self, run_id: str, tables: list[str], report: CleanupReport) -> None:
        if not tables:
            return
        conn = self._connect()
        try:
            for table in tables:
                cursor = conn.execute(
                    f"DELETE FROM {table} WHERE run_id = ?",  # noqa: S608 - fixed allowlist.
                    (run_id,),
                )
                if cursor.rowcount:
                    report.removed.append(f"ledger:{table}")
            conn.commit()
        finally:
            conn.close()
