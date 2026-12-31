from __future__ import annotations

from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from pipeline.contracts import ReviewTicket, StageAttempt
from pipeline.settings import Settings
from pipeline.state import PipelineState
from pipeline.storage import SQLiteLedger

from console.server import main
from console.server.cleanup import CleanupReport, GitResult, RunCleaner
from console.server.control import ConsoleConfig, ConsoleControl, ControlError, WorkerManager
from console.server.ledger import ConsoleLedger
from console.server.scrub import Scrubber


class FakeProcess:
    def __init__(self, *_args, **kwargs) -> None:
        self.pid = 4321
        self.returncode: int | None = None
        self.stdin = StringIO() if kwargs.get("stdin") == subprocess.PIPE else None
        self.stderr = StringIO()

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        del timeout
        self.returncode = 0 if self.returncode is None else self.returncode
        return self.returncode

    def kill(self) -> None:
        self.returncode = -9


class FakeManager:
    def __init__(self, busy: bool = False) -> None:
        self.busy = busy
        self.forgotten: list[str] = []

    def is_busy(self) -> bool:
        return self.busy

    def active_payload(self):
        return None

    def job_payload(self, _run_id: str):
        return None

    def forget(self, run_id: str) -> None:
        self.forgotten.append(run_id)

    def shutdown(self) -> None:
        return None


class RecordingManager(FakeManager):
    def __init__(self) -> None:
        super().__init__()
        self.actions: list[tuple[str, str, dict | None]] = []

    def start(self, action: str, run_id: str, payload=None):
        self.actions.append((action, run_id, payload))
        return SimpleNamespace(run_id=run_id, action=action, status="running")


class FakeApiControl:
    def __init__(self) -> None:
        self.action_token = "test-action-token"
        self.scrubber = main.control.scrubber
        self.created: list[str] = []
        self.actions: list[tuple[str, str, dict | None]] = []
        self.cleaned: list[str] = []

    def verify_token(self, token: str | None) -> bool:
        return token == self.action_token

    def public_status(self):
        return {
            "action_token": self.action_token,
            "actions_enabled": True,
            "configured": True,
            "missing": [],
            "target": "toy-service",
            "github_repo": "owner/repo",
            "base_ref": "main",
            "model": "glm-test",
            "sandbox_isolation": "process",
            "required_checks": ["quality"],
            "toy_service_url": "http://127.0.0.1:8000",
            "active_worker": None,
        }

    def create_run(self, intent: str):
        self.created.append(intent)
        return SimpleNamespace(run_id="run-created", action="run", status="running")

    def start_action(self, action: str, run_id: str, payload=None):
        self.actions.append((action, run_id, payload))
        return SimpleNamespace(run_id=run_id, action=action, status="running")

    def cleanup_run(self, run_id: str):
        self.cleaned.append(run_id)
        return CleanupReport(
            run_id=run_id,
            removed=["worktree", "sandbox", "artifacts", "ledger:checkpoints"],
            warnings=[],
        )

    def decorate_run(self, run):
        return {**run, "runtime_action": None}

    def shutdown(self) -> None:
        return None


class WorkerManagerTests(unittest.TestCase):
    def test_worker_rejects_concurrent_action_and_records_completion(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            processes: list[FakeProcess] = []

            def factory(*args, **kwargs):
                process = FakeProcess(*args, **kwargs)
                processes.append(process)
                return process

            manager = WorkerManager(Path(tmp), Scrubber(Path(tmp)), popen_factory=factory)
            first = manager.start("resume", "run-1")

            self.assertEqual("running", first.status)
            with self.assertRaisesRegex(ControlError, "busy"):
                manager.start("resume", "run-2")

            processes[0].returncode = 0
            manager.refresh()

            self.assertFalse(manager.is_busy())
            self.assertEqual("succeeded", manager.job_payload("run-1")["status"])


class ConsoleControlTests(unittest.TestCase):
    @staticmethod
    def configured(workspace: Path) -> ConsoleConfig:
        workspace = workspace.resolve()
        target = (workspace / "toy-service").resolve()
        target.mkdir(exist_ok=True)
        return ConsoleConfig(
            workspace_root=workspace,
            target_repo=target,
            actions_enabled=True,
            github_repo="owner/repo",
            base_ref="main",
            toy_service_url="http://127.0.0.1:8000",
            allowed_origins=("http://127.0.0.1:5173",),
            settings=Settings(
                mode="github-pr",
                github_token="github-secret",
                glm_api_key="model-secret",
                github_repo="owner/repo",
                base_ref="main",
                sandbox_mode="process",
            ),
        )

    def test_public_status_is_redacted_and_requires_explicit_configuration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            config = self.configured(workspace)
            control = ConsoleControl(config, manager=FakeManager())  # type: ignore[arg-type]

            payload = control.public_status()
            serialized = json.dumps(payload)

            self.assertTrue(payload["configured"])
            self.assertNotIn("github-secret", serialized)
            self.assertNotIn("model-secret", serialized)
            self.assertTrue(control.verify_token(payload["action_token"]))

    def test_preflight_rejects_dirty_target_and_base_sha_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            config = self.configured(workspace)
            remote_sha = "remote-sha"
            github = SimpleNamespace(
                get_branch=lambda _repo, _base: {"commit": {"sha": remote_sha}}
            )
            control = ConsoleControl(
                config,
                manager=FakeManager(),  # type: ignore[arg-type]
                github_client_factory=lambda _token: github,  # type: ignore[arg-type]
            )

            def dirty_git(_cwd: Path, *args: str) -> str:
                if args == ("rev-parse", "--show-toplevel"):
                    return str(config.workspace_root)
                if args[:2] == ("status", "--porcelain"):
                    return " M toy-service/src/example.py"
                return "local-sha"

            with patch.object(control, "_git", side_effect=dirty_git):
                with self.assertRaisesRegex(ControlError, "uncommitted changes"):
                    control._preflight_new_run()

            def clean_git(_cwd: Path, *args: str) -> str:
                if args == ("rev-parse", "--show-toplevel"):
                    return str(config.workspace_root)
                if args[:2] == ("status", "--porcelain"):
                    return ""
                return "local-sha"

            with patch.object(control, "_git", side_effect=clean_git):
                with self.assertRaisesRegex(ControlError, "base commits differ"):
                    control._preflight_new_run()

    def test_control_rejects_missing_configuration_and_foreign_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            (workspace / "toy-service").mkdir()
            incomplete = ConsoleConfig(
                workspace_root=workspace,
                target_repo=workspace / "toy-service",
                actions_enabled=False,
                github_repo=None,
                base_ref=None,
                toy_service_url="http://127.0.0.1:8000",
                allowed_origins=("http://127.0.0.1:5173",),
                settings=Settings(mode="github-pr", sandbox_mode="process"),
            )
            control = ConsoleControl(incomplete, manager=FakeManager())  # type: ignore[arg-type]
            with self.assertRaisesRegex(ControlError, "not configured"):
                control.create_run("demo")

            configured = self.configured(workspace)
            foreign = PipelineState(
                intent="demo",
                target_repo=str((workspace / "another-repo").resolve()),
                run_id="foreign",
                status="running",
                current_stage="plan",
            )
            SQLiteLedger(workspace / ".pipeline" / "ledger.sqlite3").save_state(foreign)
            control = ConsoleControl(configured, manager=FakeManager())  # type: ignore[arg-type]
            with self.assertRaisesRegex(ControlError, "fixed Console target"):
                control._owned_state(foreign.run_id)

    def test_actions_enforce_checkpoint_stage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            config = self.configured(workspace)
            state = PipelineState(
                intent="demo",
                target_repo=str(config.target_repo.resolve()),
                run_id="clarify-me",
                status="awaiting_human",
                current_stage="spec",
            )
            SQLiteLedger(workspace / ".pipeline" / "ledger.sqlite3").save_state(state)
            manager = RecordingManager()
            control = ConsoleControl(config, manager=manager)  # type: ignore[arg-type]

            control.start_action("clarify", state.run_id, {"clarification": "keep CRUD"})
            with self.assertRaisesRegex(ControlError, "not eligible"):
                control.start_action("sync-review", state.run_id)

            self.assertEqual([("clarify", state.run_id, {"clarification": "keep CRUD"})], manager.actions)

    def test_ledger_exposes_pr_metadata_and_checkpoint_feedback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            db_path = workspace / ".pipeline" / "ledger.sqlite3"
            store = SQLiteLedger(db_path)
            state = PipelineState(
                intent="demo",
                target_repo=str((workspace / "toy-service").resolve()),
                run_id="run-pr",
                status="awaiting_human",
                current_stage="review",
                last_feedback="Awaiting human review.",
            )
            store.save_state(state)
            ticket = ReviewTicket(
                fingerprint="fp",
                evidence_summary="summary",
                provider="github",
                repo="owner/repo",
                pr_number=7,
                pr_url="https://github.example/owner/repo/pull/7",
                base_ref="main",
                head_ref="ai/run-pr",
                head_sha="abc123",
            )
            with sqlite3.connect(db_path) as conn:
                conn.execute(
                    "INSERT INTO reviews(run_id, evidence_json, ticket_json, fingerprint, approved, reason, updated_at) "
                    "VALUES(?, '{}', ?, ?, NULL, NULL, CURRENT_TIMESTAMP)",
                    (state.run_id, ticket.model_dump_json(), ticket.fingerprint),
                )
                conn.commit()

            run = ConsoleLedger(workspace).get_run(state.run_id)

            self.assertIsNotNone(run)
            assert run is not None
            self.assertEqual(ticket.pr_url, run["review"]["pr_url"])
            self.assertEqual(["Awaiting human review."], run["failure_reasons"])
            self.assertRegex(run["updated_at"], r"^\d{4}-\d{2}-\d{2}T.*Z$")
            self.assertRegex(run["created_at"], r"^\d{4}-\d{2}-\d{2}T.*Z$")
            self.assertRegex(run["review"]["updated_at"], r"^\d{4}-\d{2}-\d{2}T.*Z$")

    def test_ledger_explains_a_blocked_run_without_recorded_feedback(self) -> None:
        """A failed run must never render without a reason.

        Older checkpoints lost the stage feedback, but the blocking attempt in
        ``execution_history`` still names the failure class, and the console has
        to show that rather than an unexplained "needs attention" run.
        """
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            state = PipelineState(
                intent="remove pagination",
                target_repo=str((workspace / "toy-service").resolve()),
                run_id="run-blocked",
                status="failed",
                current_stage="failed",
                execution_history=[
                    StageAttempt(
                        stage="implement",
                        attempt=1,
                        outcome="rejected",
                        route="fail",
                        failure_class="repair_budget_exhausted",
                        duration_s=113.678,
                    )
                ],
            )
            SQLiteLedger(workspace / ".pipeline" / "ledger.sqlite3").save_state(state)

            run = ConsoleLedger(workspace).get_run(state.run_id)
            summary = ConsoleLedger(workspace).list_runs()[0]

            assert run is not None
            self.assertEqual(["repair_budget_exhausted"], run["failure_reasons"])
            self.assertEqual(["repair_budget_exhausted"], summary["failure_reasons"])
            implement = next(stage for stage in run["stages"] if stage["name"] == "implement")
            self.assertEqual("failed", implement["status"])
            self.assertEqual("repair_budget_exhausted", implement["failure_class"])

    def test_ledger_does_not_report_a_shipped_run_as_blocked(self) -> None:
        """``last_feedback`` on a shipped run is the review reason.

        Replaying it as a failure reason makes a delivered run render its own
        approval as a gate finding.
        """
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            state = PipelineState(
                intent="add pagination",
                target_repo=str((workspace / "toy-service").resolve()),
                run_id="run-shipped",
                status="ready_to_merge",
                current_stage="done",
                last_feedback="github-review-synced-from-console",
            )
            SQLiteLedger(workspace / ".pipeline" / "ledger.sqlite3").save_state(state)

            run = ConsoleLedger(workspace).get_run(state.run_id)

            assert run is not None
            self.assertEqual([], run["failure_reasons"])
            self.assertEqual("github-review-synced-from-console", run["last_feedback"])

    def test_ledger_reads_are_empty_before_the_first_run_writes_it(self) -> None:
        """A wiped or brand-new ``.pipeline/`` must not break the console.

        Reads have to degrade to an empty overview instead of raising, or the
        UI cannot load its control status and the operator can never start the
        first run that would create the ledger.
        """
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp)
            ledger = ConsoleLedger(workspace)

            self.assertFalse(ledger.db_path.exists())
            self.assertEqual([], ledger.list_runs())
            self.assertIsNone(ledger.get_run("missing-run"))
            self.assertEqual(0, ledger.stats()["total_runs"])
            self.assertIsNone(ledger.stats()["ship_rate"])


class FakeGit:
    """Record git invocations and answer them the way a real checkout would."""

    def __init__(self, git_root: Path, refs: tuple[str, ...] = ()) -> None:
        self.git_root = git_root
        self.refs = set(refs)
        self.calls: list[tuple[str, ...]] = []
        self.worktree_remove_fails = False
        # Bound now, so a test that patches ``shutil.rmtree`` to fail is
        # exercising the cleaner rather than this stand-in for git.
        self._rmtree = shutil.rmtree

    def __call__(self, cwd: Path, args: tuple[str, ...]) -> GitResult:
        del cwd
        self.calls.append(args)
        if args[:2] == ("rev-parse", "--show-toplevel"):
            return GitResult(0, str(self.git_root))
        if args[:2] == ("worktree", "remove"):
            if self.worktree_remove_fails:
                return GitResult(1, "fatal: worktree is dirty")
            self._rmtree(args[-1], ignore_errors=True)
            return GitResult(0, "")
        if args[0] == "show-ref":
            return GitResult(0 if args[-1] in self.refs else 1, "")
        if args[:2] == ("branch", "-D"):
            self.refs.discard(f"refs/heads/{args[-1]}")
            return GitResult(0, f"Deleted branch {args[-1]}")
        return GitResult(0, "")


def seed_run(workspace: Path, run_id: str, target: Path) -> Path:
    """Give a run rows in every ledger table plus artifacts and a worktree."""
    db_path = workspace / ".pipeline" / "ledger.sqlite3"
    store = SQLiteLedger(db_path)
    store.save_state(
        PipelineState(
            intent="demo",
            target_repo=str(target.resolve()),
            run_id=run_id,
            status="awaiting_human",
            current_stage="review",
        )
    )
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO run_records(run_id, record_json, updated_at) "
            "VALUES(?, '{}', CURRENT_TIMESTAMP)",
            (run_id,),
        )
        conn.execute(
            "INSERT INTO reviews(run_id, evidence_json, fingerprint, updated_at) "
            "VALUES(?, '{}', 'fp', CURRENT_TIMESTAMP)",
            (run_id,),
        )
        conn.execute(
            "INSERT INTO artifacts(run_id, manifest_json, updated_at) "
            "VALUES(?, '{}', CURRENT_TIMESTAMP)",
            (run_id,),
        )
        conn.commit()

    worktree = workspace / ".pipeline" / "runs" / run_id / "worktree" / "toy-service"
    worktree.mkdir(parents=True)
    (worktree / "api.py").write_text("print('sandboxed')", encoding="utf-8")
    artifacts = workspace / ".pipeline" / "artifacts" / run_id
    artifacts.mkdir(parents=True)
    (artifacts / "spec.json").write_text("{}", encoding="utf-8")
    return db_path


def rows_for(db_path: Path, run_id: str) -> set[str]:
    with sqlite3.connect(db_path) as conn:
        return {
            table
            for table in ("checkpoints", "run_records", "reviews", "artifacts")
            if conn.execute(
                f"SELECT 1 FROM {table} WHERE run_id = ?", (run_id,)  # noqa: S608 - test allowlist.
            ).fetchone()
        }


class RunCleanerTests(unittest.TestCase):
    def cleaner(self, workspace: Path, git: FakeGit) -> RunCleaner:
        return RunCleaner(
            workspace_root=workspace,
            ledger_path=workspace / ".pipeline" / "ledger.sqlite3",
            artifacts_dir=workspace / ".pipeline" / "artifacts",
            target_repo=workspace / "toy-service",
            git_runner=git,
        )

    def test_cleanup_removes_every_artifact_of_one_run_and_spares_the_others(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp).resolve()
            target = workspace / "toy-service"
            target.mkdir()
            db_path = seed_run(workspace, "run-doomed", target)
            seed_run(workspace, "run-kept", target)
            git = FakeGit(workspace, refs=("refs/heads/ai/run-doomed", "refs/heads/ai/run-kept"))

            report = self.cleaner(workspace, git).clean("run-doomed")

            self.assertEqual(
                [
                    "worktree",
                    "branch:ai/run-doomed",
                    "sandbox",
                    "artifacts",
                    "ledger:checkpoints",
                    "ledger:run_records",
                    "ledger:reviews",
                    "ledger:artifacts",
                ],
                report.removed,
            )
            self.assertEqual([], report.warnings)
            self.assertFalse((workspace / ".pipeline" / "runs" / "run-doomed").exists())
            self.assertFalse((workspace / ".pipeline" / "artifacts" / "run-doomed").exists())
            self.assertEqual(set(), rows_for(db_path, "run-doomed"))
            self.assertIn(("worktree", "prune"), git.calls)
            self.assertNotIn(("branch", "-D", "ai/run-kept"), git.calls)

            # The neighbouring run keeps its rows, evidence and sandbox.
            self.assertTrue((workspace / ".pipeline" / "runs" / "run-kept").is_dir())
            self.assertTrue((workspace / ".pipeline" / "artifacts" / "run-kept").is_dir())
            self.assertEqual(
                {"checkpoints", "run_records", "reviews", "artifacts"},
                rows_for(db_path, "run-kept"),
            )

    def test_failed_worktree_removal_is_reported_but_still_cleans_up(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp).resolve()
            (workspace / "toy-service").mkdir()
            db_path = seed_run(workspace, "run-stuck", workspace / "toy-service")
            git = FakeGit(workspace, refs=("refs/heads/ai/run-stuck",))
            git.worktree_remove_fails = True

            report = self.cleaner(workspace, git).clean("run-stuck")

            self.assertIn("sandbox", report.removed)
            self.assertNotIn("worktree", report.removed)
            self.assertTrue(any("worktree is dirty" in warning for warning in report.warnings))
            self.assertIn(("worktree", "prune"), git.calls)
            self.assertEqual(set(), rows_for(db_path, "run-stuck"))

    def test_ledger_rows_survive_a_filesystem_failure(self) -> None:
        """The run must stay listed while its artifacts are still on disk."""
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp).resolve()
            (workspace / "toy-service").mkdir()
            db_path = seed_run(workspace, "run-locked", workspace / "toy-service")
            git = FakeGit(workspace)

            with patch("console.server.cleanup.shutil.rmtree", side_effect=OSError("busy")):
                with self.assertRaisesRegex(ControlError, "Could not remove"):
                    self.cleaner(workspace, git).clean("run-locked")

            self.assertEqual(
                {"checkpoints", "run_records", "reviews", "artifacts"},
                rows_for(db_path, "run-locked"),
            )

    def test_cleanup_rejects_unknown_and_traversing_run_ids(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp).resolve()
            (workspace / "toy-service").mkdir()
            seed_run(workspace, "run-real", workspace / "toy-service")
            secret = workspace / ".pipeline" / "keep-me"
            secret.mkdir()
            cleaner = self.cleaner(workspace, FakeGit(workspace))

            with self.assertRaisesRegex(ControlError, "Not a valid run id"):
                cleaner.clean("../keep-me")
            with self.assertRaisesRegex(ControlError, "Unknown run"):
                cleaner.clean("run-missing")

            self.assertTrue(secret.is_dir())


class ConsoleCleanupControlTests(unittest.TestCase):
    def test_cleanup_refuses_a_busy_worker_and_a_foreign_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp).resolve()
            config = ConsoleControlTests.configured(workspace)
            seed_run(workspace, "run-mine", config.target_repo)
            seed_run(workspace, "run-foreign", workspace / "another-repo")

            busy = ConsoleControl(config, manager=FakeManager(busy=True))  # type: ignore[arg-type]
            with self.assertRaisesRegex(ControlError, "worker is running"):
                busy.cleanup_run("run-mine")

            idle_manager = FakeManager()
            control = ConsoleControl(config, manager=idle_manager)  # type: ignore[arg-type]
            with self.assertRaisesRegex(ControlError, "fixed Console target"):
                control.cleanup_run("run-foreign")

            report = control.cleanup_run("run-mine")

            self.assertEqual("run-mine", report.run_id)
            self.assertIn("ledger:checkpoints", report.removed)
            self.assertEqual(["run-mine"], idle_manager.forgotten)
            self.assertTrue((workspace / ".pipeline" / "runs" / "run-foreign").is_dir())

    def test_cleanup_requires_actions_enabled_but_not_model_credentials(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            workspace = Path(tmp).resolve()
            target = (workspace / "toy-service").resolve()
            target.mkdir()
            seed_run(workspace, "run-orphan", target)
            base = ConsoleControlTests.configured(workspace)
            disabled = replace(base, actions_enabled=False)
            uncredentialed = replace(
                base,
                settings=replace(base.settings, github_token=None, glm_api_key=None),
            )

            with self.assertRaisesRegex(ControlError, "CONSOLE_ACTIONS_ENABLED"):
                ConsoleControl(disabled, manager=FakeManager()).cleanup_run("run-orphan")  # type: ignore[arg-type]

            report = ConsoleControl(
                uncredentialed,
                manager=FakeManager(),  # type: ignore[arg-type]
            ).cleanup_run("run-orphan")

            self.assertIn("ledger:checkpoints", report.removed)


class ConsoleApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = FakeApiControl()
        self.control_patch = patch.object(main, "control", self.fake)
        self.control_patch.start()
        self.client = TestClient(main.app)

    def tearDown(self) -> None:
        self.client.close()
        self.control_patch.stop()

    def test_post_requires_same_origin_action_token_and_strict_body(self) -> None:
        no_token = self.client.post("/api/runs", json={"intent": "demo"})
        bad_host = self.client.post(
            "/api/runs",
            json={"intent": "demo"},
            headers={
                "Host": "attacker.example",
                "X-Console-Action-Token": self.fake.action_token,
            },
        )
        bad_origin = self.client.post(
            "/api/runs",
            json={"intent": "demo"},
            headers={
                "Origin": "https://attacker.example",
                "X-Console-Action-Token": self.fake.action_token,
            },
        )
        extra = self.client.post(
            "/api/runs",
            json={"intent": "demo", "target_repo": "/tmp/escape"},
            headers={"X-Console-Action-Token": self.fake.action_token},
        )
        blank = self.client.post(
            "/api/runs",
            json={"intent": "   "},
            headers={"X-Console-Action-Token": self.fake.action_token},
        )
        too_long = self.client.post(
            "/api/runs",
            json={"intent": "x" * 2001},
            headers={"X-Console-Action-Token": self.fake.action_token},
        )

        self.assertEqual(403, no_token.status_code)
        self.assertEqual(400, bad_host.status_code)
        self.assertEqual(403, bad_origin.status_code)
        self.assertEqual(422, extra.status_code)
        self.assertEqual(422, blank.status_code)
        self.assertEqual(422, too_long.status_code)

    def test_create_and_human_actions_have_fixed_semantics(self) -> None:
        headers = {"X-Console-Action-Token": self.fake.action_token}

        created = self.client.post("/api/runs", json={"intent": "Add pagination"}, headers=headers)
        clarified = self.client.post(
            "/api/runs/run-created/clarifications",
            json={"clarification": "Keep the current CRUD contract."},
            headers=headers,
        )
        forged = self.client.post(
            "/api/runs/run-created/sync-review",
            json={"approved": True},
            headers=headers,
        )
        synced = self.client.post("/api/runs/run-created/sync-review", headers=headers)

        self.assertEqual(202, created.status_code)
        self.assertEqual(["Add pagination"], self.fake.created)
        self.assertEqual(202, clarified.status_code)
        self.assertEqual(422, forged.status_code)
        self.assertEqual(202, synced.status_code)
        self.assertEqual("clarify", self.fake.actions[0][0])
        self.assertEqual("sync-review", self.fake.actions[1][0])
        self.assertIsNone(self.fake.actions[1][2])


    def test_cleanup_reports_what_it_removed_and_stays_token_guarded(self) -> None:
        headers = {"X-Console-Action-Token": self.fake.action_token}

        unauthorized = self.client.post("/api/runs/run-created/cleanup")
        extra = self.client.post(
            "/api/runs/run-created/cleanup",
            json={"confirm": True},
            headers=headers,
        )
        cleaned = self.client.post("/api/runs/run-created/cleanup", headers=headers)

        self.assertEqual(403, unauthorized.status_code)
        self.assertEqual(422, extra.status_code)
        self.assertEqual(200, cleaned.status_code)
        self.assertEqual(["run-created"], self.fake.cleaned)
        self.assertEqual("run-created", cleaned.json()["run_id"])
        self.assertIn("worktree", cleaned.json()["removed"])
        self.assertEqual([], cleaned.json()["warnings"])


if __name__ == "__main__":
    unittest.main()
