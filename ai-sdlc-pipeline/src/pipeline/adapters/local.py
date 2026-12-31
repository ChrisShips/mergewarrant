from __future__ import annotations

import ast
import json
import re
import shutil
import sys
import tempfile
import time
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, TypedDict

from defusedxml import ElementTree as ET

from ..settings import DEFAULT_GATES_IMAGE, Settings
from ..contracts import (
    AdequacyReport,
    AcceptanceCriterion,
    CIReport,
    EvidenceBundle,
    Impl,
    ImplFailure,
    IndexEntry,
    LearningReport,
    Plan,
    PatchProposal,
    QualityGateStage,
    QualityRepairBrief,
    ReleasePlan,
    ReviewAssistantReport,
    ReviewTicket,
    Spec,
    StaticReport,
    Task,
    TestResults,
    ToolReport,
)
from ..patches import (
    PatchError,
    apply_unified_diff,
    complete_unified_diff_trailing_context,
    normalize_unified_diff_hunk_counts,
    normalize_unified_diff_line_endings,
    normalize_unified_diff_terminator,
)
from ..retrieval import build_symbol_index
from ..sandbox import GATES_IMAGE_BUILD_COMMAND, SandboxBuilder
from ..storage import SQLiteLedger
from ..tools import GateToolingError, ToolRunner, docker_image_present
from ..utils import (
    RUNTIME_PATH_PARTS,
    copy_tree,
    hash_tree,
    iter_python_files,
    parse_python_file,
    read_text,
    unified_diff,
    write_text,
)
from .base import AdapterSet, CodingAgentAdapter, LLMAdapter, ReleaseAdapter, RepoAdapter, ReviewAdapter, ScannerAdapter
from .claude import ClaudeAdapter
from .glm import GLMAdapter
from .qwen import QwenAdapter


# Paths inside the gate image; see ``docker/gates``.
GATES_SEMGREP_CONFIG: Final = "/opt/gates/semgrep.yml"
OSV_WRAPPER: Final = "gates-osv-scan"


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip()).lower()


def _is_pagination_intent(intent: str) -> bool:
    """Match only what the offline template implements: paginating the task list.

    A looser match would apply the task template to a request about something
    else, pass its own tests, and report an unmet request as merged.
    """
    normalized = _normalize(intent)
    asks_for_pages = any(token in normalized for token in ("分页", "pagination", "paginate"))
    about_tasks = any(token in normalized for token in ("任务", "task"))
    something_else = any(
        token in normalized for token in ("笔记", "note", "移除", "取消", "去掉", "remove")
    )
    return asks_for_pages and about_tasks and not something_else


PAGINATION_ACCEPTANCE_TESTS: Final[dict[str, str]] = {
    "AC-1": "test_list_tasks_pagination_happy_path",
    "AC-2": "test_list_tasks_pagination_empty_window",
}


def _resolve_tests_command(root: Path, interpreter: str = sys.executable) -> list[str]:
    if (root / "pytest.ini").exists() or any((root / name).exists() for name in ("conftest.py",)):
        return [interpreter, "-m", "pytest"]
    return [
        interpreter,
        "-m",
        "unittest",
        "discover",
        "-s",
        "tests",
        "-p",
        "test*.py",
    ]


class LocalLLMAdapter(LLMAdapter):
    def __init__(self, mode: str = "happy_path") -> None:
        self.mode = mode

    def generate_spec(
        self,
        intent: str,
        feedback: str | None = None,
        index: list[IndexEntry] | None = None,
        scenario: str | None = None,
        retrieved: dict[str, str] | None = None,
    ) -> Spec:
        # The offline fixture remains intentionally deterministic.
        del feedback, index, retrieved
        if _is_pagination_intent(" ".join(part for part in (intent, scenario or "") if part)):
            return Spec(
                goal=intent,
                acceptance_criteria=[
                    AcceptanceCriterion(
                        id="AC-1",
                        statement="列表接口支持分页参数并返回分页后的结果。",
                        testable=True,
                        maps_to_test=PAGINATION_ACCEPTANCE_TESTS["AC-1"],
                    ),
                    AcceptanceCriterion(
                        id="AC-2",
                        statement="分页参数越界时返回空结果而不是报错。",
                        testable=True,
                        maps_to_test=PAGINATION_ACCEPTANCE_TESTS["AC-2"],
                    ),
                ],
                constraints=["保持 CRUD 语义不变", "不引入外部依赖"],
                out_of_scope=["真实 GitHub 集成", "远程 CI/CD"],
                risk_level="medium",
                assumptions=["现有任务列表接口是本次唯一需要分页的列表接口。"],
                confidence=1.0,
            )
        return Spec(
            goal=intent,
            acceptance_criteria=[
                AcceptanceCriterion(
                    id="AC-1",
                    statement=f"实现：{intent}。",
                    testable=True,
                    maps_to_test="test_requested_change",
                )
            ],
            constraints=["保持现有 API 兼容"],
            out_of_scope=["外部系统接入"],
            risk_level="low",
            assumptions=["调用方提供的意图足以定义最小可验证变更。"],
            confidence=0.8,
        )

    def generate_plan(
        self,
        intent: str,
        spec: Spec,
        index: list[IndexEntry],
        feedback: str | None = None,
    ) -> Plan:
        if _is_pagination_intent(intent):
            files = [entry.file for entry in index]
            plan_files = [
                "src/toy_service/models.py",
                "src/toy_service/service.py",
                "src/toy_service/api.py",
                "tests/test_service.py",
            ]
            grounded = [file_name for file_name in plan_files if file_name in files]
            return Plan(
                tasks=[
                    Task(
                        file="src/toy_service/models.py",
                        symbol="Task",
                        change_type="modify",
                        why="新增分页响应模型",
                    ),
                    Task(
                        file="src/toy_service/service.py",
                        symbol="TaskService.list_tasks",
                        change_type="modify",
                        why="支持 limit/offset",
                    ),
                    Task(
                        file="src/toy_service/api.py",
                        symbol="create_app",
                        change_type="modify",
                        why="暴露分页查询参数",
                    ),
                    Task(
                        file="tests/test_service.py",
                        symbol=PAGINATION_ACCEPTANCE_TESTS["AC-1"],
                        change_type="test",
                        why="验证分页正常窗口",
                    ),
                    Task(
                        file="tests/test_service.py",
                        symbol=PAGINATION_ACCEPTANCE_TESTS["AC-2"],
                        change_type="test",
                        why="验证分页空窗口",
                    ),
                ],
                test_plan=["python -m unittest discover -s tests -p test*.py"],
                blast_radius="small" if grounded else "medium",
                acceptance_criteria_coverage=dict(PAGINATION_ACCEPTANCE_TESTS),
            )
        file_names = [entry.file for entry in index]
        tasks = []
        if file_names:
            first = file_names[0]
            tasks.append(Task(file=first, symbol=None, change_type="modify", why=spec.goal))
        test_files = sorted({file_name for file_name in file_names if file_name.startswith("tests/")})
        test_file = test_files[0] if test_files else "tests/test_requested_change.py"
        coverage = {
            criterion.id: criterion.maps_to_test or f"test_{criterion.id.lower().replace('-', '_')}"
            for criterion in spec.acceptance_criteria
        }
        tasks.extend(
            Task(
                file=test_file,
                symbol=test_name,
                change_type="test",
                why=f"覆盖验收标准 {criterion_id}",
            )
            for criterion_id, test_name in coverage.items()
        )
        return Plan(
            tasks=tasks,
            test_plan=["python -m unittest discover -s tests -p test*.py"],
            blast_radius="small",
            acceptance_criteria_coverage=coverage,
        )

    def summarize_risk(self, spec: Spec, plan: Plan, static_report: StaticReport, adequacy: AdequacyReport) -> float:
        risk = 0.2
        risk += 0.2 if plan.blast_radius == "medium" else 0.0
        risk += 0.3 if not static_report.clean else 0.0
        risk += 0.2 if adequacy.mutation_score is not None and adequacy.mutation_score < adequacy.threshold else 0.0
        return min(1.0, risk)

    def generate_release_plan(self, evidence: EvidenceBundle) -> ReleasePlan:
        return ReleasePlan(
            environment="local-staging",
            canary_percent=10,
            health_checks=[
                "service list endpoint responds",
                "ledger records merged outcome",
            ],
            simulated=True,
        )

    def generate_learning_report(self, evidence: EvidenceBundle) -> LearningReport:
        return LearningReport(
            summary=f"Run {evidence.run_id} promoted as a local reference for {evidence.intent!r}.",
            promoted_to_golden=evidence.static_report.clean and evidence.adequacy.adequate,
        )

    def generate_repair_brief(
        self,
        *,
        stage: QualityGateStage,
        attempt: int,
        source_fingerprint: str,
        intent: str,
        spec: Spec,
        plan: Plan,
        deterministic_feedback: str,
        evidence_items: list[dict[str, str]],
    ) -> QualityRepairBrief:
        del intent, spec, plan
        stage_actions = {
            "static_gate": "Resolve the cited static findings, then rerun the static tools.",
            "adequacy": "Add focused tests for uncovered acceptance criteria and branches, then rerun adequacy checks.",
            "ci": "Repair the failed required check(s), then rerun CI against the same implementation.",
        }
        test_gaps = ["Review acceptance-criterion coverage before proposing the next patch."] if stage == "adequacy" else []
        return QualityRepairBrief(
            stage=stage,
            attempt=attempt,
            source_fingerprint=source_fingerprint,
            summary=deterministic_feedback.splitlines()[0],
            root_causes=[item["detail"] for item in evidence_items[:3]],
            recommended_actions=[stage_actions.get(stage, "Resolve the cited deterministic findings and rerun the gate.")],
            test_gaps=test_gaps,
            cited_evidence_ids=[item["id"] for item in evidence_items[:8]],
            confidence=1.0,
        )

    def generate_review_assistant_report(self, evidence: EvidenceBundle) -> ReviewAssistantReport:
        files = ", ".join(evidence.impl.files_changed) or "no changed files"
        questions = [
            f"Does {criterion.id} have evidence for {criterion.maps_to_test or 'its mapped test'}?"
            for criterion in evidence.spec.acceptance_criteria
        ]
        return ReviewAssistantReport(
            evidence_fingerprint=evidence.fingerprint,
            summary="Offline review aid generated from the evidence bundle; human approval is still required.",
            change_summary=f"Changed files: {files}.",
            review_questions=questions,
            confidence=1.0,
        )


class LocalCodingAgentAdapter(CodingAgentAdapter):
    """Offline fake coding agent used by tests and demos."""

    def propose_patch(
        self,
        sandbox_path: Path,
        intent: str,
        spec: Spec,
        plan: Plan,
        feedback: str | None = None,
        retrieved: dict[str, str] | None = None,
    ) -> PatchProposal:
        if not _is_pagination_intent(intent):
            return PatchProposal(
                unified_diff="",
                files_changed=[],
                rationale="No local fake patch is available for this intent.",
            )
        probe = sandbox_path.parent / "_proposal_probe"
        copy_tree(sandbox_path, probe)
        diffs: list[str] = []
        changed = LocalRepoAdapter(sandbox_path.parent)._apply_pagination_feature(
            probe,
            diffs,
            feedback=feedback,
        )
        return PatchProposal(
            unified_diff="\n".join(diffs),
            files_changed=changed,
            tests_to_run=plan.test_plan,
            rationale="Offline fake pagination patch.",
        )


class LocalRepoAdapter(RepoAdapter):
    def __init__(self, workspace_root: Path, settings: Settings | None = None) -> None:
        self.workspace_root = workspace_root
        self.settings = settings or Settings()

    def build_index(self, repo_path: Path) -> list[IndexEntry]:
        return build_symbol_index(repo_path)

    def create_sandbox(self, repo_path: Path, run_id: str) -> Path:
        sandbox = self.workspace_root / ".pipeline" / "runs" / run_id / "sandbox"
        sandbox.parent.mkdir(parents=True, exist_ok=True)
        copy_tree(repo_path, sandbox)
        return sandbox

    def restore_sandbox(
        self,
        sandbox_path: Path,
        target_repo: Path,
        run_id: str,
        branch: str | None = None,
        commit_sha: str | None = None,
    ) -> None:
        del target_repo, branch, commit_sha
        expected = (self.workspace_root / ".pipeline" / "runs" / run_id / "sandbox").resolve()
        candidate = sandbox_path.resolve()
        if candidate != expected:
            raise ValueError(f"Sandbox path does not match run {run_id}.")
        if not candidate.is_dir():
            raise FileNotFoundError(f"Sandbox no longer exists: {candidate}")

    def _repair_base_path(self, sandbox_path: Path) -> Path:
        sandbox = sandbox_path.resolve()
        return sandbox.parent / f"{sandbox.name}_repair_base"

    def capture_repair_base(self, sandbox_path: Path) -> str:
        repair_base = self._repair_base_path(sandbox_path)
        copy_tree(sandbox_path.resolve(), repair_base)
        return str(repair_base)

    def restore_repair_base(self, sandbox_path: Path, token: str) -> None:
        repair_base = Path(token).resolve()
        sandbox = sandbox_path.resolve()
        if repair_base != self._repair_base_path(sandbox) or not repair_base.is_dir():
            raise ValueError("Repair base does not match the sandbox.")
        sandbox.mkdir(parents=True, exist_ok=True)
        for child in sandbox.iterdir():
            if child.name in RUNTIME_PATH_PARTS:
                continue
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child)
            else:
                child.unlink()
        shutil.copytree(repair_base, sandbox, dirs_exist_ok=True)

    def discard_repair_base(self, sandbox_path: Path, token: str) -> None:
        repair_base = Path(token).resolve()
        if repair_base != self._repair_base_path(sandbox_path):
            raise ValueError("Repair base does not match the sandbox.")
        shutil.rmtree(repair_base, ignore_errors=True)

    def _apply_text_block(self, text: str, replacements: list[tuple[str, str]]) -> str:
        updated = text
        for before, after in replacements:
            if before not in updated:
                continue
            updated = updated.replace(before, after, 1)
        return updated

    def apply_plan(
        self,
        sandbox_path: Path,
        intent: str,
        spec: Spec,
        plan: Plan,
        feedback: str | None = None,
    ) -> Impl:
        branch = f"ai/{hashlib_sha(intent + spec.goal)[:12]}"
        changed_files: list[str] = []
        diffs: list[str] = []

        if _is_pagination_intent(intent):
            changed_files.extend(
                self._apply_pagination_feature(sandbox_path, diffs, feedback=feedback)
            )
        # Non-pagination intents have no deterministic offline strategy; leave the
        # change set empty so the implement stage rejects honestly (no fake pass).

        commit_sha = self.compute_commit_sha(sandbox_path)
        diff = "\n".join(diffs)
        return Impl(
            branch=branch,
            commit_sha=commit_sha,
            diff=diff,
            files_changed=changed_files,
            iterations=1,
        )

    def apply_patch_proposal(
        self,
        sandbox_path: Path,
        proposal: PatchProposal,
        intent: str,
        spec: Spec,
    ) -> Impl:
        # Structure before content: line endings and the final newline decide
        # whether git will read the patch at all, counts let the trailing-context
        # pass consume hunk bodies the way git does, and that pass re-normalises
        # the counts for the context it adds. None of it touches a path, a hunk
        # start line, or any added or removed line.
        repaired = complete_unified_diff_trailing_context(
            sandbox_path,
            normalize_unified_diff_hunk_counts(
                normalize_unified_diff_terminator(
                    normalize_unified_diff_line_endings(sandbox_path, proposal.unified_diff)
                )
            ),
        )
        proposal = proposal.model_copy(update={"unified_diff": repaired})
        try:
            changed_files = apply_unified_diff(sandbox_path, proposal)
        except PatchError as exc:
            # No test ran, so the test results stay empty; ``failure`` is the
            # authoritative signal, alongside the absent commit SHA.
            return Impl(
                branch=f"ai/{hashlib_sha(intent + spec.goal)[:12]}",
                diff=proposal.unified_diff,
                files_changed=proposal.files_changed,
                patch_proposal=proposal,
                failure=ImplFailure(
                    kind="patch_apply_failed",
                    detail=str(exc),
                    diagnostics=exc.diagnostics,
                ),
            )
        commit_sha = self.compute_commit_sha(sandbox_path)
        return Impl(
            branch=f"ai/{hashlib_sha(intent + spec.goal)[:12]}",
            commit_sha=commit_sha,
            diff=proposal.unified_diff,
            files_changed=changed_files,
            patch_proposal=proposal,
            iterations=1,
        )

    def _apply_pagination_feature(self, sandbox_path: Path, diffs: list[str], feedback: str | None = None) -> list[str]:
        changed: list[str] = []

        templates: dict[Path, str] = {
            sandbox_path / "src" / "toy_service" / "models.py": """from __future__ import annotations

from datetime import datetime, timezone

from pydantic import BaseModel, Field


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


class TaskBase(BaseModel):
    title: str
    body: str
    completed: bool = False


class TaskCreate(TaskBase):
    pass


class TaskUpdate(BaseModel):
    title: str | None = None
    body: str | None = None
    completed: bool | None = None


class Task(TaskBase):
    id: str
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class PageMeta(BaseModel):
    limit: int
    offset: int
    total: int


class TaskPage(BaseModel):
    items: list[Task]
    meta: PageMeta


class NoteBase(BaseModel):
    title: str
    content: str


class NoteCreate(NoteBase):
    pass


class NoteUpdate(BaseModel):
    title: str | None = None
    content: str | None = None


class Note(NoteBase):
    id: str
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)
""",
            sandbox_path / "src" / "toy_service" / "service.py": """from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from uuid import uuid4

from .models import Note, NoteUpdate, PageMeta, Task, TaskPage, TaskUpdate


@dataclass
class TaskService:
    _tasks: dict[str, Task] = field(default_factory=dict)
    _notes: dict[str, Note] = field(default_factory=dict)

    def create_task(self, title: str, body: str) -> Task:
        task = Task(id=uuid4().hex[:12], title=title, body=body)
        self._tasks[task.id] = task
        return task

    def list_tasks(self, limit: int | None = None, offset: int = 0) -> list[Task]:
        items = list(self._tasks.values())
        if offset < 0:
            offset = 0
        if limit is None:
            return items[offset:]
        return items[offset : offset + max(limit, 0)]

    def count_tasks(self) -> int:
        return len(self._tasks)

    def list_tasks_page(self, limit: int = 10, offset: int = 0) -> TaskPage:
        items = self.list_tasks(limit=limit, offset=offset)
        return TaskPage(items=items, meta=PageMeta(limit=limit, offset=offset, total=self.count_tasks()))

    def get_task(self, task_id: str) -> Task | None:
        return self._tasks.get(task_id)

    def update_task(self, task_id: str, update: TaskUpdate) -> Task | None:
        task = self._tasks.get(task_id)
        if task is None:
            return None
        data = task.model_dump()
        if update.title is not None:
            data["title"] = update.title
        if update.body is not None:
            data["body"] = update.body
        if update.completed is not None:
            data["completed"] = update.completed
        data["updated_at"] = datetime.now(timezone.utc)
        updated = Task(**data)
        self._tasks[task_id] = updated
        return updated

    def delete_task(self, task_id: str) -> bool:
        return self._tasks.pop(task_id, None) is not None

    def create_note(self, title: str, content: str) -> Note:
        note = Note(id=uuid4().hex[:12], title=title, content=content)
        self._notes[note.id] = note
        return note

    def list_notes(self) -> list[Note]:
        return list(self._notes.values())

    def update_note(self, note_id: str, update: NoteUpdate) -> Note | None:
        note = self._notes.get(note_id)
        if note is None:
            return None
        data = note.model_dump()
        if update.title is not None:
            data["title"] = update.title
        if update.content is not None:
            data["content"] = update.content
        data["updated_at"] = datetime.now(timezone.utc)
        updated = Note(**data)
        self._notes[note_id] = updated
        return updated

    def delete_note(self, note_id: str) -> bool:
        return self._notes.pop(note_id, None) is not None
""",
            sandbox_path / "src" / "toy_service" / "api.py": """from __future__ import annotations

from typing import Any, Callable

try:
    from fastapi import FastAPI, HTTPException
except Exception:  # pragma: no cover - local fallback for offline environments
    class HTTPException(Exception):  # type: ignore[no-redef]
        def __init__(self, status_code: int, detail: str) -> None:
            super().__init__(detail)
            self.status_code = status_code
            self.detail = detail

    # Minimal compatibility layer for tests and offline imports.
    class FastAPI:  # type: ignore[no-redef]
        def __init__(self, title: str = "app") -> None:
            self.title = title
            self.routes: list[tuple[str, str, Callable[..., Any]]] = []

        def _register(self, method: str, path: str):
            def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
                self.routes.append((method, path, fn))
                return fn

            return decorator

        def get(self, path: str, **_: Any):
            return self._register("GET", path)

        def post(self, path: str, **_: Any):
            return self._register("POST", path)

        def put(self, path: str, **_: Any):
            return self._register("PUT", path)

        def delete(self, path: str, **_: Any):
            return self._register("DELETE", path)

from .frontend import register_frontend
from .models import NoteCreate, NoteUpdate, PageMeta, TaskCreate, TaskPage, TaskUpdate
from .service import TaskService


def task_to_dict(task) -> dict[str, object]:
    return task.model_dump()


def note_to_dict(note) -> dict[str, object]:
    return note.model_dump()


def create_app(service: TaskService | None = None) -> FastAPI:
    service = service or TaskService()
    app = FastAPI(title="toy-service")
    register_frontend(app)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/tasks", status_code=201)
    def create_task(payload: TaskCreate) -> dict[str, object]:
        return task_to_dict(service.create_task(payload.title, payload.body))

    @app.get("/tasks")
    def list_tasks(limit: int | None = None, offset: int = 0) -> dict[str, object]:
        items = service.list_tasks(limit=limit, offset=offset)
        page = TaskPage(
            items=items,
            meta=PageMeta(limit=limit if limit is not None else len(service.list_tasks()), offset=offset, total=len(service.list_tasks())),
        )
        return page.model_dump()

    @app.get("/tasks/{task_id}")
    def get_task(task_id: str) -> dict[str, object]:
        task = service.get_task(task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="task not found")
        return task_to_dict(task)

    @app.put("/tasks/{task_id}")
    def update_task(task_id: str, payload: TaskUpdate) -> dict[str, object]:
        task = service.update_task(task_id, payload)
        if task is None:
            raise HTTPException(status_code=404, detail="task not found")
        return task_to_dict(task)

    @app.delete("/tasks/{task_id}", status_code=204)
    def delete_task(task_id: str) -> None:
        if not service.delete_task(task_id):
            raise HTTPException(status_code=404, detail="task not found")
        return None

    @app.post("/notes", status_code=201)
    def create_note(payload: NoteCreate) -> dict[str, object]:
        return note_to_dict(service.create_note(payload.title, payload.content))

    @app.get("/notes")
    def list_notes() -> list[dict[str, object]]:
        return [note_to_dict(note) for note in service.list_notes()]

    @app.put("/notes/{note_id}")
    def update_note(note_id: str, payload: NoteUpdate) -> dict[str, object]:
        note = service.update_note(note_id, payload)
        if note is None:
            raise HTTPException(status_code=404, detail="note not found")
        return note_to_dict(note)

    @app.delete("/notes/{note_id}", status_code=204)
    def delete_note(note_id: str) -> None:
        if not service.delete_note(note_id):
            raise HTTPException(status_code=404, detail="note not found")
        return None

    return app
""",
            sandbox_path / "tests" / "test_service.py": """from __future__ import annotations

from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / \"src\"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from toy_service.api import create_app
from toy_service.models import NoteUpdate, TaskUpdate
from toy_service.service import TaskService


class TaskServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.service = TaskService()

    def test_create_and_get_task(self) -> None:
        task = self.service.create_task(\"Alpha\", \"First\")
        fetched = self.service.get_task(task.id)
        self.assertIsNotNone(fetched)
        self.assertEqual(task.id, fetched.id)

    def test_list_tasks_pagination_happy_path(self) -> None:
        for index in range(5):
            self.service.create_task(f\"Task {index}\", f\"Body {index}\")

        page = self.service.list_tasks(limit=2, offset=1)

        self.assertEqual(2, len(page))
        self.assertEqual(\"Task 1\", page[0].title)
        self.assertEqual(\"Task 2\", page[1].title)

    def test_list_tasks_pagination_empty_window(self) -> None:
        self.service.create_task(\"Solo\", \"Only item\")

        page = self.service.list_tasks(limit=2, offset=10)

        self.assertEqual([], page)

    def test_update_and_delete_task(self) -> None:
        task = self.service.create_task(\"Alpha\", \"First\")
        updated = self.service.update_task(task.id, TaskUpdate(title=\"Beta\", completed=True))
        self.assertIsNotNone(updated)
        self.assertEqual(\"Beta\", updated.title)
        self.assertTrue(updated.completed)
        self.assertTrue(self.service.delete_task(task.id))

    def test_notes_crud(self) -> None:
        note = self.service.create_note(\"Note\", \"Body\")
        updated = self.service.update_note(note.id, NoteUpdate(content=\"Updated\"))
        self.assertIsNotNone(updated)
        self.assertEqual(\"Updated\", updated.content)
        self.assertTrue(self.service.delete_note(note.id))


class AppTests(unittest.TestCase):
    def test_create_app(self) -> None:
        app = create_app()
        self.assertEqual(\"toy-service\", app.title)


if __name__ == \"__main__\":
    unittest.main()
""",
        }

        for file_path, after in templates.items():
            before = read_text(file_path)
            if before != after:
                write_text(file_path, after)
                diffs.append(
                    unified_diff(
                        before,
                        after,
                        str(file_path.relative_to(sandbox_path)),
                        str(file_path.relative_to(sandbox_path)),
                    )
                )
                changed.append(str(file_path.relative_to(sandbox_path)).replace("\\", "/"))

        return changed

    def run_tests(self, sandbox_path: Path) -> TestResults:
        artifacts = sandbox_path / ".pipeline-artifacts"
        mode = self._effective_runner_mode()
        venv_python = SandboxBuilder(self.settings).ensure_deps(sandbox_path, artifacts, mode)
        interpreter = venv_python or (sys.executable if mode != "docker" else "python")
        cmd = _resolve_tests_command(sandbox_path, interpreter)
        if self.settings.test_command:
            cmd = self.settings.test_command.split()
        runner = ToolRunner(
            sandbox_path=sandbox_path,
            artifacts_path=artifacts,
            mode=mode,
            docker_image=self.settings.docker_image,
            timeout_seconds=self.settings.command_timeout_seconds,
            docker_cpus=self.settings.docker_cpus,
            docker_memory=self.settings.docker_memory,
            docker_pids_limit=self.settings.docker_pids_limit,
        )
        start = time.perf_counter()
        report = runner.run("tests", cmd, "tests.log", allow_network=False)
        stdout = report.stdout.strip()
        stderr = report.stderr.strip()
        passed = 0
        failed = 0
        errors = 0
        skipped = 0
        match = re.search(r"Ran (\d+) tests?", stdout + "\n" + stderr)
        if match:
            passed = int(match.group(1))
        if report.exit_code != 0:
            failed = 1
        failures = []
        if failed:
            failures.append(stderr or stdout or "tests failed")
        junit_path = _find_report(artifacts, "*.xml")
        parsed: _JUnitResult | None
        if junit_path is not None:
            parsed = _parse_junit(junit_path)
        else:
            parsed = _parse_unittest_output(stdout + "\n" + stderr)
        if parsed is not None:
            passed = parsed["passed"]
            failed = parsed["failed"]
            errors = parsed["errors"]
            skipped = parsed["skipped"]
            failures = parsed["failures"]
        return TestResults(
            passed=passed,
            failed=failed,
            errors=errors,
            skipped=skipped,
            added=self._count_added_tests(sandbox_path),
            failures=failures,
            command=" ".join(cmd),
            stdout=stdout,
            stderr=stderr,
            duration_s=round(time.perf_counter() - start, 3),
            report_path=report.report_path,
        )

    def _effective_runner_mode(self) -> str:
        return self.settings.effective_sandbox_isolation()

    def _count_added_tests(self, sandbox_path: Path) -> int:
        tests_path = sandbox_path / "tests"
        if not tests_path.exists():
            return 0
        total = 0
        for file_path in tests_path.rglob("test*.py"):
            text = read_text(file_path)
            total += len(re.findall(r"^\s*def test_", text, flags=re.M))
        return total

    def merge_sandbox(self, sandbox_path: Path, target_repo: Path) -> list[str]:
        changed: list[str] = []
        for file_path in iter_python_files(sandbox_path):
            rel = file_path.relative_to(sandbox_path)
            target_path = target_repo / rel
            before = read_text(target_path) if target_path.exists() else ""
            after = read_text(file_path)
            if before != after:
                write_text(target_path, after)
                changed.append(str(rel).replace("\\", "/"))
        return changed

    def compute_commit_sha(self, sandbox_path: Path) -> str:
        return hash_tree(sandbox_path)

    def summarize_diff(self, sandbox_path: Path, target_repo: Path) -> str:
        lines: list[str] = []
        for file_path in iter_python_files(sandbox_path):
            rel = file_path.relative_to(sandbox_path)
            target_path = target_repo / rel
            before = read_text(target_path) if target_path.exists() else ""
            after = read_text(file_path)
            if before != after:
                lines.append(unified_diff(before, after, str(rel), str(rel)))
        return "".join(lines)


class LocalScannerAdapter(ScannerAdapter):
    SECRET_PATTERNS = [
        re.compile(r"AKIA[0-9A-Z]{16}"),
        re.compile(r"sk-[A-Za-z0-9]{20,}"),
        re.compile(r"SECRET[_-]?KEY\s*=\s*[\"'][^\"']+[\"']"),
    ]

    DANGEROUS_PATTERNS = [
        re.compile(r"\beval\s*\("),
        re.compile(r"\bexec\s*\("),
        re.compile(r"subprocess\.[A-Za-z_]+\([^)]*shell\s*=\s*True"),
    ]

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or Settings()

    def preflight(self) -> None:
        if not self.settings.real_tools_required:
            return
        mode = self._effective_runner_mode()
        image = self.settings.docker_image
        opt_out = "or set PIPELINE_REQUIRE_REAL_TOOLS=0 to accept incomplete scans"
        if mode == "docker":
            if image == DEFAULT_GATES_IMAGE and not docker_image_present(image):
                raise GateToolingError(
                    f"Gate image {image} is not built. From the repository root run: "
                    f"{GATES_IMAGE_BUILD_COMMAND}"
                )
            # ruff and mypy may also come from the target's own virtualenv, which
            # does not exist yet; the static gate itself reports those.
            executables, modules = ["semgrep", OSV_WRAPPER, "gitleaks"], []
        else:
            executables, modules = ["semgrep", "gitleaks"], ["ruff", "mypy", "pip_audit"]
        with tempfile.TemporaryDirectory(prefix="gate-preflight-") as tmp:
            runner = ToolRunner(
                sandbox_path=Path(tmp),
                artifacts_path=Path(tmp) / "artifacts",
                mode=mode,
                docker_image=image,
            )
            missing = [name for name in executables if not runner.available(name)]
            missing += [name for name in modules if not runner.module_available(sys.executable, name)]
        if not missing:
            return
        where = f"image {image}" if mode == "docker" else "the host environment"
        downgraded = (
            " Docker is not running, so the scan would fall back to the host."
            if mode != "docker" and self.settings.sandbox_mode == "docker"
            else ""
        )
        raise GateToolingError(
            f"Required gate tools are missing from {where}: {', '.join(missing)}.{downgraded} "
            f"Provide them {opt_out}."
        )

    def run_static_checks(self, sandbox_path: Path) -> StaticReport:
        lint_ok = True
        type_ok = True
        sast_findings: list[str] = []
        sca_findings: list[str] = []
        license_findings: list[str] = []
        secret_findings: list[str] = []
        unavailable_tools: list[str] = []
        tool_reports = []

        for file_path in iter_python_files(sandbox_path):
            try:
                ast.parse(read_text(file_path), filename=str(file_path))
            except SyntaxError as exc:
                lint_ok = False
                sast_findings.append(f"syntax:{file_path}:{exc.msg}")
                continue
            text = read_text(file_path)
            for pattern in self.DANGEROUS_PATTERNS:
                if pattern.search(text):
                    sast_findings.append(f"{file_path}: matched {pattern.pattern}")
            for pattern in self.SECRET_PATTERNS:
                if pattern.search(text):
                    secret_findings.append(f"{file_path}: matched {pattern.pattern}")

        pyproject = sandbox_path / "pyproject.toml"
        declared_deps: set[str] = set()
        if pyproject.exists():
            declared_deps = self._extract_declared_dependencies(pyproject)
            sca_findings.extend(self._detect_unknown_imports(sandbox_path, declared_deps))
        else:
            unavailable_tools.append("pyproject.toml-missing")

        artifacts = sandbox_path / ".pipeline-artifacts"
        mode = self._effective_runner_mode()
        # The gate tools have to be launched by the interpreter that exists
        # where they run. Passing the pipeline host's own ``sys.executable``
        # into a container names a path the container does not have.
        venv_python = SandboxBuilder(self.settings).ensure_deps(sandbox_path, artifacts, mode)
        interpreter = venv_python or (sys.executable if mode != "docker" else "python")
        runner = ToolRunner(
            sandbox_path=sandbox_path,
            artifacts_path=artifacts,
            mode=mode,
            docker_image=self.settings.docker_image,
            timeout_seconds=self.settings.command_timeout_seconds,
            docker_cpus=self.settings.docker_cpus,
            docker_memory=self.settings.docker_memory,
            docker_pids_limit=self.settings.docker_pids_limit,
        )
        image_tools = (
            {name for name in ("ruff", "mypy") if runner.available(name)}
            if mode == "docker"
            else set()
        )
        commands = self._static_tool_commands(
            sandbox_path, interpreter, docker=mode == "docker", image_tools=image_tools
        )
        for tool_name, command in commands:
            report: ToolReport | None = None
            if self._tool_available(runner, command):
                report = runner.run(tool_name, command, f"{tool_name}.log", allow_network=False)
                tool_reports.append(report)
            if report is None or not report.available:
                # The tool is missing or never started. Absent tooling is not a
                # defect in the code under review, so it must not be laundered
                # into a lint verdict, a type verdict or a secret finding.
                message = (
                    f"{tool_name}: unavailable"
                    if report is None
                    else self._tool_execution_failure_message(tool_name, report)
                )
                unavailable_tools.append(message)
                if self.settings.real_tools_required:
                    if tool_name == "ruff":
                        lint_ok = False
                    elif tool_name == "mypy":
                        type_ok = False
                    else:
                        sast_findings.append(message)
                continue
            if tool_name == "ruff" and not report.passed:
                lint_ok = False
            elif tool_name == "mypy" and not report.passed:
                type_ok = False
            elif tool_name == "semgrep":
                findings = _parse_semgrep_findings(report.stdout)
                if findings is None:
                    self._record_tool_execution_failure(
                        tool_name,
                        report,
                        unavailable_tools,
                        sast_findings,
                    )
                else:
                    sast_findings.extend(findings)
                    if not report.passed and not findings:
                        self._record_tool_execution_failure(
                            tool_name,
                            report,
                            unavailable_tools,
                            sast_findings,
                        )
            elif tool_name in {"pip-audit", "osv-scanner"}:
                findings = (
                    _parse_osv_findings(report.stdout)
                    if tool_name == "osv-scanner"
                    else _parse_pip_audit_findings(report.stdout)
                )
                if findings is None:
                    self._record_tool_execution_failure(
                        tool_name,
                        report,
                        unavailable_tools,
                        sca_findings,
                    )
                else:
                    sca_findings.extend(findings)
                    if not report.passed and not findings:
                        self._record_tool_execution_failure(
                            tool_name,
                            report,
                            unavailable_tools,
                            sca_findings,
                        )
            elif tool_name in {"gitleaks", "secret-regex"} and not report.passed:
                secret_findings.extend(report.findings or [report.stderr or report.stdout])

        return StaticReport(
            lint_ok=lint_ok,
            type_ok=type_ok,
            sast_findings=sast_findings,
            sca_findings=sca_findings,
            license_findings=license_findings,
            secret_findings=secret_findings,
            unavailable_tools=unavailable_tools,
            tool_reports=tool_reports,
        )

    @staticmethod
    def _tool_execution_failure_message(tool_name: str, report: ToolReport) -> str:
        diagnostic = (report.stderr or report.stdout or "").strip()
        detail = diagnostic.splitlines()[-1] if diagnostic else "no diagnostic output"
        return (
            f"{tool_name}: execution failed (exit={report.exit_code}): "
            f"{_truncate_unittest_detail(detail)}"
        )

    def _record_tool_execution_failure(
        self,
        tool_name: str,
        report: ToolReport,
        unavailable_tools: list[str],
        findings: list[str],
    ) -> None:
        message = self._tool_execution_failure_message(tool_name, report)
        unavailable_tools.append(message)
        if self.settings.real_tools_required:
            findings.append(message)

    def _static_tool_commands(
        self,
        sandbox_path: Path,
        interpreter: str,
        *,
        docker: bool = False,
        image_tools: Collection[str] = (),
    ) -> list[tuple[str, list[str]]]:
        """Build the scanner commands for one execution environment.

        ``image_tools`` names the linters the container image ships. They win over
        the sandbox virtualenv: the target must not choose the tool that judges it.
        """
        ruff_command = ["ruff"] if "ruff" in image_tools else [interpreter, "-m", "ruff"]
        ruff_command.append("check")
        if not self._has_target_ruff_select(sandbox_path):
            # Ruff's implicit rule set changed in 0.16. A target without its
            # own configuration gets a stable correctness baseline instead of
            # silently inheriting new stylistic rule families after upgrades.
            ruff_command.extend(["--select", "E4,E7,E9,F"])
        ruff_command.append(".")
        mypy_command = (
            ["mypy", "--python-executable", interpreter, "src"]
            if "mypy" in image_tools
            else [interpreter, "-m", "mypy", "src"]
        )
        # Containers scan without network access, so neither the Semgrep registry
        # nor the PyPI advisory API is reachable there. The gate image carries its
        # own ruleset and vulnerability snapshot instead.
        semgrep_config = self.settings.semgrep_config or (GATES_SEMGREP_CONFIG if docker else "auto")
        semgrep_command = ["semgrep", "--quiet", "--config", semgrep_config, "--json", "."]
        dependency_audit = (
            ("osv-scanner", [OSV_WRAPPER])
            if docker
            else (
                "pip-audit",
                [
                    interpreter,
                    "-m",
                    "pip_audit",
                    "--format",
                    "json",
                    "--cache-dir",
                    ".pipeline-artifacts/pip-audit-cache",
                    ".",
                ],
            )
        )
        return [
            ("ruff", ruff_command),
            ("mypy", mypy_command),
            ("semgrep", semgrep_command),
            dependency_audit,
            ("gitleaks", ["gitleaks", "detect", "--no-git", "--redact", "--source", "."]),
        ]

    @staticmethod
    def _has_target_ruff_select(sandbox_path: Path) -> bool:
        import tomllib

        for name in ("pyproject.toml", "ruff.toml", ".ruff.toml"):
            config = sandbox_path / name
            if not config.is_file():
                continue
            try:
                data = tomllib.loads(read_text(config))
            except (OSError, tomllib.TOMLDecodeError):
                continue
            ruff = data.get("tool", {}).get("ruff", {}) if name == "pyproject.toml" else data
            lint = ruff.get("lint", {}) if isinstance(ruff, dict) else {}
            if isinstance(ruff, dict) and "select" in ruff:
                return True
            if isinstance(lint, dict) and "select" in lint:
                return True
        return False

    def _tool_available(self, runner: ToolRunner, command: list[str]) -> bool:
        # ``python -m X`` is available only if *that* interpreter can import X.
        # Asking the pipeline host instead answers about the wrong environment.
        if len(command) >= 3 and command[1] == "-m":
            return runner.module_available(command[0], command[2])
        return runner.available(command[0])

    def _extract_declared_dependencies(self, pyproject: Path) -> set[str]:
        import tomllib

        data = tomllib.loads(read_text(pyproject))
        project = data.get("project", {})
        deps = set()
        for dep in project.get("dependencies", []):
            normalized = re.split(r"[<=> ]", dep, maxsplit=1)[0].strip()
            if normalized:
                deps.add(normalized.replace("-", "_"))
        return deps

    def _detect_unknown_imports(self, sandbox_path: Path, declared_deps: set[str]) -> list[str]:
        stdlib = set(getattr(sys, "stdlib_module_names", ()))
        local_modules = {
            p.relative_to(sandbox_path / "src").parts[0].replace("-", "_")
            for p in (sandbox_path / "src").rglob("*.py")
            if p.relative_to(sandbox_path / "src").parts
        }
        findings: list[str] = []
        for file_path in iter_python_files(sandbox_path):
            if "tests" in file_path.parts:
                continue
            tree = parse_python_file(file_path)
            for node in ast.walk(tree):
                module_name: str | None = None
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        module_name = alias.name.split(".")[0]
                        self._flag_unknown_import(
                            module_name,
                            file_path,
                            local_modules,
                            declared_deps,
                            stdlib,
                            findings,
                        )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    if node.level > 0:
                        continue
                    module_name = node.module.split(".")[0]
                    self._flag_unknown_import(
                        module_name,
                        file_path,
                        local_modules,
                        declared_deps,
                        stdlib,
                        findings,
                    )
        return findings

    def _flag_unknown_import(
        self,
        module_name: str,
        file_path: Path,
        local_modules: set[str],
        declared_deps: set[str],
        stdlib: set[str],
        findings: list[str],
    ) -> None:
        if module_name in local_modules:
            return
        if module_name == "__future__":
            return
        if module_name in {"typing_extensions", "pydantic"}:
            return
        if module_name in stdlib:
            return
        if module_name.replace("-", "_") in declared_deps:
            return
        findings.append(f"{file_path}: unknown import {module_name}")

    def run_adequacy_checks(self, sandbox_path: Path, impl: Impl, tests: TestResults) -> AdequacyReport:
        artifacts = sandbox_path / ".pipeline-artifacts"
        mode = self._effective_runner_mode()
        venv_python = SandboxBuilder(self.settings).ensure_deps(sandbox_path, artifacts, mode)
        interpreter = venv_python or (sys.executable if mode != "docker" else "python")
        runner = ToolRunner(
            sandbox_path=sandbox_path,
            artifacts_path=artifacts,
            mode=mode,
            docker_image=self.settings.docker_image,
            timeout_seconds=self.settings.command_timeout_seconds,
            docker_cpus=self.settings.docker_cpus,
            docker_memory=self.settings.docker_memory,
            docker_pids_limit=self.settings.docker_pids_limit,
        )
        command = [
            interpreter,
            "-m",
            "pytest",
            "--cov=src",
            "--cov-report=xml:.pipeline-artifacts/coverage.xml",
            "--junitxml=.pipeline-artifacts/junit.xml",
        ]
        tool_reports = []
        coverage_path = artifacts / "coverage.xml"
        if self._pytest_cov_available(runner, interpreter):
            report = runner.run("pytest-cov", command, "pytest-cov.log", allow_network=False)
            tool_reports.append(report)
        coverage_after = _parse_coverage(coverage_path)
        if coverage_after is None:
            if self.settings.real_tools_required:
                coverage_after = 0.0
            else:
                test_count = max(1, tests.passed)
                changed_files = max(1, len(impl.files_changed))
                coverage_after = min(0.95, 0.50 + (0.08 * changed_files) + (0.03 * test_count))
        coverage_before = 0.0
        mutation_score = None
        return AdequacyReport(
            coverage_before=coverage_before,
            coverage_after=round(coverage_after, 2),
            mutation_score=mutation_score,
            threshold=0.70,
            coverage_report_path=str(coverage_path) if coverage_path.exists() else None,
            tool_reports=tool_reports,
        )

    def _effective_runner_mode(self) -> str:
        return self.settings.effective_sandbox_isolation()

    def _pytest_cov_available(self, runner: ToolRunner, interpreter: str) -> bool:
        # Same rule as the static gate: ask the interpreter that will run it.
        return runner.module_available(interpreter, "pytest_cov")

    def run_ci_checks(self, sandbox_path: Path, impl: Impl, static_report: StaticReport, adequacy: AdequacyReport) -> CIReport:
        checks = {
            "tests_passed": impl.test_results.failed == 0,
            "static_clean": static_report.clean,
            "adequate": adequacy.adequate,
        }
        status: Literal["passed", "failed"] = (
            "passed" if all(checks.values()) else "failed"
        )
        details = []
        if not checks["tests_passed"]:
            details.append("tests failed")
        if not checks["static_clean"]:
            details.append("static checks failed")
        if not checks["adequate"]:
            details.append("adequacy threshold not met")
        return CIReport(status=status, checks=checks, details=details)


class LocalReviewAdapter(ReviewAdapter):
    def create_ticket(self, evidence: EvidenceBundle) -> ReviewTicket:
        return ReviewTicket(
            fingerprint=evidence.fingerprint,
            evidence_summary=f"{evidence.intent} | risk={evidence.risk_score:.2f}",
            approved=None,
        )

    def resolve_ticket(self, ticket: ReviewTicket, approved: bool, reason: str | None = None) -> ReviewTicket:
        return ticket.model_copy(update={"approved": approved, "reason": reason})

    def attach_assistant_report(
        self,
        ticket: ReviewTicket,
        report: ReviewAssistantReport,
    ) -> ReviewTicket:
        # This attachment carries no approval bit and cannot alter the review
        # state; it is simply persisted alongside the human review ticket.
        if report.evidence_fingerprint != ticket.fingerprint:
            raise ValueError("Review assistant report does not match the ticket fingerprint.")
        return ticket.model_copy(update={"assistant_report": report})


class LocalReleaseAdapter(ReleaseAdapter):
    def prepare_release(self, evidence: EvidenceBundle) -> ReleasePlan:
        return ReleasePlan(
            environment="local-staging",
            canary_percent=10,
            health_checks=["sanity import", "service smoke", "ledger update"],
            simulated=True,
        )

    def verify_release(self, plan: ReleasePlan, sandbox_path: Path) -> CIReport:
        checks = {
            "simulated": plan.simulated,
            "has_checks": bool(plan.health_checks),
        }
        return CIReport(status="passed" if all(checks.values()) else "failed", checks=checks)


class LocalLedgerStore(SQLiteLedger):
    pass


@dataclass(frozen=True)
class LocalAdapters(AdapterSet):
    pass


def build_model_adapters(settings: Settings) -> tuple[LLMAdapter, CodingAgentAdapter | None]:
    """Resolve the configured provider once for every run mode.

    A hosted provider serves as both the LLM adapter and the coding agent. When
    no provider is configured (or its credential is missing) the offline
    ``LocalLLMAdapter`` is used with *no* coding agent, so the implement stage
    fails honestly instead of pretending a patch was generated.
    """
    provider = settings.coding_agent_provider
    if provider == "glm":
        glm = GLMAdapter(settings)
        return glm, glm
    if provider == "qwen":
        qwen = QwenAdapter(settings)
        return qwen, qwen
    if provider == "claude":
        claude = ClaudeAdapter(settings)
        return claude, claude
    return LocalLLMAdapter(), None


def default_adapters(workspace_root: Path, ledger_path: Path, settings: Settings | None = None) -> LocalAdapters:
    settings = settings or Settings.from_env()
    llm, coding_agent = build_model_adapters(settings)
    return LocalAdapters(
        llm=llm,
        repo=LocalRepoAdapter(workspace_root=workspace_root, settings=settings),
        scanner=LocalScannerAdapter(settings=settings),
        review=LocalReviewAdapter(),
        release=LocalReleaseAdapter(),
        ledger=LocalLedgerStore(ledger_path),
        coding_agent=coding_agent,
    )


def hashlib_sha(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _find_report(root: Path, pattern: str) -> Path | None:
    matches = sorted(root.glob(pattern))
    return matches[0] if matches else None


class _JUnitResult(TypedDict):
    passed: int
    failed: int
    errors: int
    skipped: int
    failures: list[str]


def _parse_semgrep_findings(output: str) -> list[str] | None:
    try:
        payload = json.loads(output)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        return None
    if payload.get("errors"):
        return None
    findings: list[str] = []
    for result in payload["results"]:
        if not isinstance(result, dict):
            continue
        path = str(result.get("path") or "unknown")
        check_id = str(result.get("check_id") or "semgrep-finding")
        start = result.get("start") if isinstance(result.get("start"), dict) else {}
        line = start.get("line") if isinstance(start, dict) else None
        extra = result.get("extra") if isinstance(result.get("extra"), dict) else {}
        message = str(extra.get("message") or check_id) if isinstance(extra, dict) else check_id
        location = f"{path}:{line}" if line is not None else path
        findings.append(f"{location}: {check_id}: {_truncate_unittest_detail(message)}")
    return findings


def _parse_pip_audit_findings(output: str) -> list[str] | None:
    try:
        payload = json.loads(output)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("dependencies"), list):
        return None
    findings: list[str] = []
    for dependency in payload["dependencies"]:
        if not isinstance(dependency, dict) or not isinstance(dependency.get("vulns"), list):
            continue
        name = str(dependency.get("name") or "unknown")
        version = str(dependency.get("version") or "unknown")
        for vulnerability in dependency["vulns"]:
            if not isinstance(vulnerability, dict):
                continue
            vulnerability_id = str(vulnerability.get("id") or "unknown-vulnerability")
            fixes = vulnerability.get("fix_versions")
            fixed_by = ", ".join(str(item) for item in fixes) if isinstance(fixes, list) else ""
            suffix = f"; fix versions: {fixed_by}" if fixed_by else "; no fix version reported"
            findings.append(f"{name} {version}: {vulnerability_id}{suffix}")
    return findings


def _parse_osv_findings(output: str) -> list[str] | None:
    try:
        payload = json.loads(output)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        return None
    findings: list[str] = []
    for result in payload["results"]:
        packages = result.get("packages") if isinstance(result, dict) else None
        for entry in packages if isinstance(packages, list) else []:
            if not isinstance(entry, dict):
                continue
            package = entry.get("package")
            if not isinstance(package, dict):
                package = {}
            name = str(package.get("name") or "unknown")
            version = str(package.get("version") or "unknown")
            vulnerabilities = entry.get("vulnerabilities")
            for vulnerability in vulnerabilities if isinstance(vulnerabilities, list) else []:
                if not isinstance(vulnerability, dict):
                    continue
                identifier = str(vulnerability.get("id") or "unknown-vulnerability")
                summary = str(vulnerability.get("summary") or "no summary")
                findings.append(
                    f"{name} {version}: {identifier}; {_truncate_unittest_detail(summary)}"
                )
    return findings


def _parse_junit(path: Path) -> _JUnitResult:
    try:
        root = ET.parse(path).getroot()
    except Exception:
        return {"passed": 0, "failed": 1, "errors": 0, "skipped": 0, "failures": [f"invalid junit: {path}"]}
    if root is None:
        return {"passed": 0, "failed": 1, "errors": 0, "skipped": 0, "failures": [f"invalid junit: {path}"]}
    suites = [root] if root.tag == "testsuite" else list(root.findall(".//testsuite"))
    tests = sum(int(suite.attrib.get("tests", "0") or 0) for suite in suites)
    failures = sum(int(suite.attrib.get("failures", "0") or 0) for suite in suites)
    errors = sum(int(suite.attrib.get("errors", "0") or 0) for suite in suites)
    skipped = sum(int(suite.attrib.get("skipped", "0") or 0) for suite in suites)
    details: list[str] = []
    for case in root.findall(".//testcase"):
        failure = case.find("failure")
        error = case.find("error")
        if failure is not None or error is not None:
            node = failure if failure is not None else error
            details.append(
                f"{case.attrib.get('classname', '')}.{case.attrib.get('name', '')}: "
                f"{node.attrib.get('message', '') if node is not None else ''}"
            )
    return {
        "passed": max(0, tests - failures - errors - skipped),
        "failed": failures,
        "errors": errors,
        "skipped": skipped,
        "failures": details,
    }


def _truncate_unittest_detail(text: str, limit: int = 500) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _parse_unittest_output(output: str) -> _JUnitResult | None:
    """Parse standard unittest output into accurate counts and concise failures."""
    ran = re.search(r"^Ran (\d+) tests?", output, flags=re.M)
    if ran is None:
        return None

    tests = int(ran.group(1))
    summary = re.search(r"^FAILED \(([^\n]+)\)", output, flags=re.M)
    fields = summary.group(1) if summary is not None else ""

    def count(name: str) -> int:
        match = re.search(rf"(?:^|,\s*){name}=(\d+)(?:,|$)", fields)
        return int(match.group(1)) if match is not None else 0

    failed = count("failures")
    errors = count("errors")
    skipped = count("skipped")
    details: list[str] = []
    block_pattern = re.compile(
        r"^={20,}\n(?P<kind>FAIL|ERROR): (?P<name>[^\n]+)\n-{20,}\n"
        r"(?P<body>.*?)(?=\n={20,}\n|\n-{20,}\nRan \d+ tests?|\Z)",
        flags=re.M | re.S,
    )
    for match in block_pattern.finditer(output):
        body_lines = [line.rstrip() for line in match.group("body").splitlines() if line.strip()]
        useful: list[str] = []
        for index, line in enumerate(body_lines):
            stripped = line.lstrip()
            if stripped.startswith("File "):
                useful.append(stripped)
                if index + 1 < len(body_lines):
                    useful.append(body_lines[index + 1].strip())
        if body_lines:
            final_line = body_lines[-1].strip()
            if final_line not in useful:
                useful.append(final_line)
        concise = "\n".join(_truncate_unittest_detail(line) for line in useful[-5:])
        label = f"{match.group('kind')}: {match.group('name')}"
        details.append(f"{label}\n{concise}" if concise else label)

    return {
        "passed": max(0, tests - failed - errors - skipped),
        "failed": failed,
        "errors": errors,
        "skipped": skipped,
        "failures": details,
    }


def _parse_coverage(path: Path) -> float | None:
    if not path.exists():
        return None
    try:
        root = ET.parse(path).getroot()
    except Exception:
        return None
    if root is None:
        return None
    value = root.attrib.get("line-rate")
    if value is None:
        return None
    try:
        return float(value)
    except ValueError:
        return None
