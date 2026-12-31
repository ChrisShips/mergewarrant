from __future__ import annotations

import atexit
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
import hmac
import json
import os
from pathlib import Path
import secrets
import signal
import sqlite3
import subprocess
import sys
import threading
from typing import Any, Callable, Mapping

from pipeline.adapters.github import GitHubClient
from pipeline.runner import PipelineRunner
from pipeline.settings import Settings
from pipeline.state import PipelineState
from pipeline.tools import GateToolingError

from .cleanup import CleanupReport, RunCleaner
from .errors import ControlError
from .scrub import Scrubber


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class ConsoleConfig:
    workspace_root: Path
    target_repo: Path
    actions_enabled: bool
    github_repo: str | None
    base_ref: str | None
    toy_service_url: str
    allowed_origins: tuple[str, ...]
    settings: Settings

    @classmethod
    def from_env(
        cls,
        workspace_root: Path,
        environ: Mapping[str, str] | None = None,
    ) -> "ConsoleConfig":
        env = os.environ if environ is None else environ
        github_repo = env.get("PIPELINE_GITHUB_REPO") or None
        base_ref = env.get("PIPELINE_BASE_REF") or None
        settings = Settings.from_env()
        settings = replace(
            settings,
            mode="github-pr",
            github_repo=github_repo,
            base_ref=base_ref or settings.base_ref,
        )
        frontend_port = env.get("CONSOLE_FRONTEND_PORT", "5173")
        origins = (
            f"http://127.0.0.1:{frontend_port}",
            f"http://localhost:{frontend_port}",
        )
        toy_url = env.get("CONSOLE_TOY_SERVICE_URL") or (
            f"http://127.0.0.1:{env.get('CONSOLE_TOY_SERVICE_PORT', '8000')}"
        )
        workspace = workspace_root.resolve()
        return cls(
            workspace_root=workspace,
            target_repo=(workspace / "toy-service").resolve(),
            actions_enabled=env.get("CONSOLE_ACTIONS_ENABLED", "0") == "1",
            github_repo=github_repo,
            base_ref=base_ref,
            toy_service_url=toy_url,
            allowed_origins=origins,
            settings=settings,
        )

    def missing_requirements(self) -> list[str]:
        missing: list[str] = []
        if not self.actions_enabled:
            missing.append("CONSOLE_ACTIONS_ENABLED=1")
        if not self.settings.github_token:
            missing.append("GITHUB_TOKEN")
        if self.settings.coding_agent_provider is None:
            missing.append(self.settings.coding_agent_credential_hint)
        if not self.github_repo:
            missing.append("PIPELINE_GITHUB_REPO")
        elif self.github_repo.count("/") != 1:
            missing.append("PIPELINE_GITHUB_REPO must use owner/repo")
        if not self.base_ref:
            missing.append("PIPELINE_BASE_REF")
        if not self.target_repo.is_dir():
            missing.append("workspace toy-service directory")
        return missing


@dataclass
class WorkerJob:
    run_id: str
    action: str
    status: str
    pid: int | None
    started_at: str
    finished_at: str | None = None
    error: str | None = None


PopenFactory = Callable[..., subprocess.Popen[str]]


class WorkerManager:
    """Own one non-queued worker process and expose its bounded runtime status."""

    def __init__(
        self,
        workspace_root: Path,
        scrubber: Scrubber,
        popen_factory: PopenFactory = subprocess.Popen,
    ) -> None:
        self.workspace_root = workspace_root.resolve()
        self.scrubber = scrubber
        self._popen_factory = popen_factory
        self._process: subprocess.Popen[str] | None = None
        self._active_job: WorkerJob | None = None
        self._jobs: dict[str, WorkerJob] = {}
        self._lock = threading.Lock()
        atexit.register(self.shutdown)

    def refresh(self) -> None:
        with self._lock:
            self._refresh_locked()

    def _refresh_locked(self) -> None:
        process = self._process
        job = self._active_job
        if process is None or job is None:
            return
        return_code = process.poll()
        if return_code is None:
            return
        stderr = process.stderr.read() if process.stderr is not None else ""
        job.finished_at = _utc_now()
        job.pid = None
        if return_code == 0:
            job.status = "succeeded"
        else:
            detail = (stderr or f"worker exited with status {return_code}").strip()
            job.status = "failed"
            job.error = self.scrubber.text(detail[:2000])
        self._process = None
        self._active_job = None

    def is_busy(self) -> bool:
        self.refresh()
        return self._process is not None

    def start(self, action: str, run_id: str, payload: dict[str, Any] | None = None) -> WorkerJob:
        with self._lock:
            self._refresh_locked()
            if self._process is not None:
                active = self._active_job
                label = f"{active.action} for {active.run_id}" if active else "another action"
                raise ControlError(f"Console worker is busy with {label}.", status_code=409)
            command = [sys.executable, "-m", "console.server.worker", action, run_id]
            process = self._popen_factory(
                command,
                cwd=self.workspace_root,
                env=dict(os.environ),
                stdin=subprocess.PIPE if payload is not None else subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                start_new_session=True,
            )
            if payload is not None and process.stdin is not None:
                process.stdin.write(json.dumps(payload, ensure_ascii=False))
                process.stdin.close()
                process.stdin = None
            job = WorkerJob(
                run_id=run_id,
                action=action,
                status="running",
                pid=process.pid,
                started_at=_utc_now(),
            )
            self._process = process
            self._active_job = job
            self._jobs[run_id] = job
            return job

    def active_payload(self) -> dict[str, Any] | None:
        self.refresh()
        return asdict(self._active_job) if self._active_job is not None else None

    def job_payload(self, run_id: str) -> dict[str, Any] | None:
        self.refresh()
        job = self._jobs.get(run_id)
        return asdict(job) if job is not None else None

    def forget(self, run_id: str) -> None:
        """Drop the finished job of a run that no longer exists.

        The active job is never dropped: a caller may only forget a run it has
        already established is idle.
        """
        with self._lock:
            self._refresh_locked()
            active = self._active_job
            if active is not None and active.run_id == run_id:
                return
            self._jobs.pop(run_id, None)

    def shutdown(self) -> None:
        with self._lock:
            process = self._process
            if process is None or process.poll() is not None:
                self._refresh_locked()
                return
            try:
                os.killpg(os.getpgid(process.pid), signal.SIGTERM)
                process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    os.killpg(os.getpgid(process.pid), signal.SIGKILL)
                except OSError:
                    process.kill()
                process.wait(timeout=5)
            self._refresh_locked()


class ConsoleControl:
    def __init__(
        self,
        config: ConsoleConfig,
        manager: WorkerManager | None = None,
        github_client_factory: Callable[[str | None], GitHubClient] = GitHubClient,
    ) -> None:
        self.config = config
        self.scrubber = Scrubber(config.workspace_root)
        self.manager = manager or WorkerManager(config.workspace_root, self.scrubber)
        self.github_client_factory = github_client_factory
        self.action_token = secrets.token_urlsafe(32)
        self._submission_lock = threading.Lock()

    def verify_token(self, token: str | None) -> bool:
        if token is None:
            return False
        return hmac.compare_digest(token, self.action_token)

    def public_status(self) -> dict[str, Any]:
        missing = self.config.missing_requirements()
        return {
            "action_token": self.action_token,
            "actions_enabled": self.config.actions_enabled,
            "configured": not missing,
            "missing": missing,
            "target": "toy-service",
            "github_repo": self.config.github_repo,
            "base_ref": self.config.base_ref,
            "model": (
                self.config.settings.active_model
                if self.config.settings.coding_agent_provider
                else None
            ),
            "sandbox_isolation": self.config.settings.effective_sandbox_isolation(),
            "required_checks": self.config.settings.required_checks,
            "toy_service_url": self.config.toy_service_url,
            "active_worker": self.manager.active_payload(),
        }

    def create_run(self, intent: str) -> WorkerJob:
        if not self._submission_lock.acquire(blocking=False):
            raise ControlError("Another Console action is being prepared.", status_code=409)
        try:
            self._require_configured()
            if self.manager.is_busy():
                raise ControlError("Console worker is already running another action.", status_code=409)
            self._preflight_new_run()
            runner = self._runner()
            try:
                state = runner.build_state(
                    intent=intent.strip(),
                    scenario=None,
                    auto_approve=False,
                )
            except GateToolingError as exc:
                raise ControlError(str(exc), status_code=409) from exc
            runner.persist_checkpoint(state)
            return self.manager.start("run", state.run_id)
        finally:
            self._submission_lock.release()

    def start_action(
        self,
        action: str,
        run_id: str,
        payload: dict[str, Any] | None = None,
    ) -> WorkerJob:
        if not self._submission_lock.acquire(blocking=False):
            raise ControlError("Another Console action is being prepared.", status_code=409)
        try:
            self._require_configured()
            if self.manager.is_busy():
                raise ControlError("Console worker is already running another action.", status_code=409)
            state = self._owned_state(run_id)
            expected = {
                "clarify": ("awaiting_human", "spec"),
                "sync-review": ("awaiting_human", "review"),
                "resume": ("running", state.current_stage),
            }
            if action not in expected:
                raise ControlError(f"Unknown Console action: {action}", status_code=404)
            status, stage = expected[action]
            if state.status != status or state.current_stage != stage:
                raise ControlError(
                    f"Run {run_id} is not eligible for {action} from "
                    f"{state.status}/{state.current_stage}.",
                    status_code=409,
                )
            return self.manager.start(action, run_id, payload)
        finally:
            self._submission_lock.release()

    def cleanup_run(self, run_id: str) -> CleanupReport:
        """Delete one run's ledger rows, evidence, sandbox/worktree and branch.

        Cleanup is the one mutation the control layer performs itself instead
        of handing to a worker: it is a deletion of run-local state rather than
        a pipeline transition, and an operator must be able to clear a wedged
        run without holding model or GitHub credentials. It stays a single
        writer by refusing whenever a worker is alive.
        """
        if not self._submission_lock.acquire(blocking=False):
            raise ControlError("Another Console action is being prepared.", status_code=409)
        try:
            if not self.config.actions_enabled:
                raise ControlError(
                    "Console actions are not configured: CONSOLE_ACTIONS_ENABLED=1",
                    status_code=503,
                )
            if self.manager.is_busy():
                raise ControlError(
                    "Console worker is running; wait for it to finish before cleaning up.",
                    status_code=409,
                )
            # Ownership first: a run pointing at another repository must never
            # have its branch or directories deleted from here.
            self._checkpoint_state(run_id)
            report = self._cleaner().clean(run_id)
            self.manager.forget(run_id)
            return CleanupReport(
                run_id=report.run_id,
                removed=[self.scrubber.text(item) for item in report.removed],
                warnings=[self.scrubber.text(item) for item in report.warnings],
            )
        finally:
            self._submission_lock.release()

    def decorate_run(self, run: dict[str, Any]) -> dict[str, Any]:
        return {**run, "runtime_action": self.manager.job_payload(str(run["run_id"]))}

    def shutdown(self) -> None:
        self.manager.shutdown()

    def _require_configured(self) -> None:
        missing = self.config.missing_requirements()
        if missing:
            raise ControlError(
                "Console actions are not configured: " + ", ".join(missing),
                status_code=503,
            )

    def _runner(self) -> PipelineRunner:
        return PipelineRunner(
            workspace_root=self.config.workspace_root,
            target_repo=self.config.target_repo,
            settings=self.config.settings,
        )

    def _checkpoint_state(self, run_id: str) -> PipelineState | None:
        """Load the run's checkpoint, or ``None`` when it has none.

        A foreign target is still a hard refusal: the absence of a checkpoint
        means "nothing to own", not "ownership waived".
        """
        db_path = self.config.workspace_root / self.config.settings.ledger_path
        if not db_path.is_file():
            return None
        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
            row = conn.execute(
                "SELECT state_json FROM checkpoints WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        if row is None:
            return None
        state = PipelineState.model_validate_json(row[0])
        stored_target = Path(state.target_repo)
        if not stored_target.is_absolute() or stored_target.resolve() != self.config.target_repo:
            raise ControlError("Run does not belong to the fixed Console target.", status_code=403)
        return state

    def _owned_state(self, run_id: str) -> PipelineState:
        state = self._checkpoint_state(run_id)
        if state is None:
            raise ControlError(f"Unknown run: {run_id}", status_code=404)
        return state

    def _cleaner(self) -> RunCleaner:
        settings = self.config.settings
        return RunCleaner(
            workspace_root=self.config.workspace_root,
            ledger_path=self.config.workspace_root / settings.ledger_path,
            artifacts_dir=self.config.workspace_root / settings.artifacts_dir,
            target_repo=self.config.target_repo,
        )

    def _preflight_new_run(self) -> None:
        target = self.config.target_repo
        git_root = Path(self._git(target, "rev-parse", "--show-toplevel")).resolve()
        target_rel = target.relative_to(git_root)
        dirty = self._git(git_root, "status", "--porcelain", "--", target_rel.as_posix())
        if dirty:
            raise ControlError(
                "toy-service has uncommitted changes; commit or restore them before creating a PR.",
                status_code=409,
            )
        assert self.config.base_ref is not None
        local_sha = self._git(git_root, "rev-parse", self.config.base_ref)
        client = self.github_client_factory(self.config.settings.github_token)
        assert self.config.github_repo is not None
        try:
            branch = client.get_branch(self.config.github_repo, self.config.base_ref)
        except Exception as exc:  # noqa: BLE001 - normalize provider failures for the local API.
            raise ControlError(f"GitHub preflight failed: {exc}", status_code=502) from exc
        remote_sha = str((branch.get("commit") or {}).get("sha") or "")
        if not remote_sha:
            raise ControlError("GitHub base branch did not expose a commit SHA.", status_code=502)
        if local_sha != remote_sha:
            raise ControlError(
                "Local and GitHub base commits differ; sync the configured base before creating a PR.",
                status_code=409,
            )

    @staticmethod
    def _git(cwd: Path, *args: str) -> str:
        proc = subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
        )
        if proc.returncode != 0:
            detail = proc.stderr.strip() or proc.stdout.strip()
            raise ControlError(f"git {' '.join(args)} failed: {detail}", status_code=409)
        return proc.stdout.strip()
