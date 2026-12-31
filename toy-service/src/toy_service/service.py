from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from uuid import uuid4

from .models import Note, NoteUpdate, Task, TaskUpdate


@dataclass
class TaskService:
    _tasks: dict[str, Task] = field(default_factory=dict)
    _notes: dict[str, Note] = field(default_factory=dict)

    def create_task(self, title: str, body: str) -> Task:
        task = Task(id=uuid4().hex[:12], title=title, body=body)
        self._tasks[task.id] = task
        return task

    def list_tasks(self, limit: int | None = None, offset: int = 0) -> list[Task]:
        tasks = list(self._tasks.values())
        if limit is None:
            return tasks
        return tasks[offset : offset + limit]

    def count_tasks(self) -> int:
        """Return total number of tasks."""
        return len(self._tasks)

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
