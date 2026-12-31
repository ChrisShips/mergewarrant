from __future__ import annotations

from typing import Any, Callable

try:
    from fastapi import FastAPI, HTTPException, Query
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
from .models import NoteCreate, NoteUpdate, TaskCreate, TaskUpdate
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
    def list_tasks(
        limit: int = Query(default=10, ge=1, le=100),
        offset: int = Query(default=0, ge=0),
    ) -> dict[str, object]:
        items = [task_to_dict(t) for t in service.list_tasks(limit=limit, offset=offset)]
        return {
            "items": items,
            "meta": {"limit": limit, "offset": offset, "total": service.count_tasks()},
        }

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
