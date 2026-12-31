from __future__ import annotations

from pathlib import Path
import sys
import unittest

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from toy_service.api import create_app
from toy_service.models import NoteUpdate, TaskUpdate
from toy_service.service import TaskService


class TaskServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.service = TaskService()

    def test_create_and_get_task(self) -> None:
        task = self.service.create_task("Alpha", "First")
        fetched = self.service.get_task(task.id)
        self.assertIsNotNone(fetched)
        self.assertEqual(task.id, fetched.id)

    def test_list_tasks_returns_all_tasks(self) -> None:
        for index in range(5):
            self.service.create_task(f"Task {index}", f"Body {index}")

        tasks = self.service.list_tasks()

        self.assertEqual(5, len(tasks))
        self.assertEqual("Task 0", tasks[0].title)
        self.assertEqual("Task 4", tasks[4].title)

    def test_count_tasks_returns_total(self) -> None:
        for i in range(3):
            self.service.create_task(f"T{i}", f"B{i}")
        self.assertEqual(3, self.service.count_tasks())

    def test_list_tasks_returns_one_item(self) -> None:
        self.service.create_task("Solo", "Only item")

        tasks = self.service.list_tasks()

        self.assertEqual(1, len(tasks))

    def test_update_and_delete_task(self) -> None:
        task = self.service.create_task("Alpha", "First")
        updated = self.service.update_task(task.id, TaskUpdate(title="Beta", completed=True))
        self.assertIsNotNone(updated)
        self.assertEqual("Beta", updated.title)
        self.assertTrue(updated.completed)
        self.assertTrue(self.service.delete_task(task.id))

    def test_notes_crud(self) -> None:
        note = self.service.create_note("Note", "Body")
        updated = self.service.update_note(note.id, NoteUpdate(content="Updated"))
        self.assertIsNotNone(updated)
        self.assertEqual("Updated", updated.content)
        self.assertTrue(self.service.delete_note(note.id))


class AppTests(unittest.TestCase):
    def test_create_app(self) -> None:
        app = create_app()
        self.assertEqual("toy-service", app.title)

    def test_list_tasks_pagination_validation(self) -> None:
        client = TestClient(create_app())
        bad_limit = client.get("/tasks?limit=0")
        bad_offset = client.get("/tasks?offset=-1")
        over_limit = client.get("/tasks?limit=101")
        self.assertEqual(422, bad_limit.status_code)
        self.assertEqual(422, bad_offset.status_code)
        self.assertEqual(422, over_limit.status_code)

    def test_list_tasks_response_envelope(self) -> None:
        service = TaskService()
        for i in range(15):
            service.create_task(f"T{i}", f"B{i}")
        client = TestClient(create_app(service))
        resp = client.get("/tasks?limit=5&offset=2")
        data = resp.json()
        self.assertIn("items", data)
        self.assertIn("meta", data)
        self.assertEqual(5, len(data["items"]))
        self.assertEqual(5, data["meta"]["limit"])
        self.assertEqual(2, data["meta"]["offset"])
        self.assertEqual(15, data["meta"]["total"])

    def test_frontend_and_paginated_api_shape(self) -> None:
        service = TaskService()
        service.create_task("Alpha", "First")
        service.create_task("Beta", "Second")
        client = TestClient(create_app(service))

        page = client.get("/")
        tasks_resp = client.get("/tasks?limit=1&offset=1")
        data = tasks_resp.json()

        self.assertEqual(200, page.status_code)
        self.assertIn("任务工作台", page.text)
        self.assertIn("items", data)
        self.assertIn("meta", data)
        self.assertEqual(1, len(data["items"]))
        self.assertEqual("Beta", data["items"][0]["title"])
        self.assertEqual(2, data["meta"]["total"])

    def test_frontend_script_loaded_from_assets(self) -> None:
        client = TestClient(create_app())
        js = client.get("/assets/app.js")
        self.assertEqual(200, js.status_code)
        self.assertIn("state.paginated", js.text)

    def test_app_js_pagination_state_computation(self) -> None:
        service = TaskService()
        for i in range(12):
            service.create_task(f"Demo {i:02d}", f"Body {i}")
        client = TestClient(create_app(service))
        resp = client.get("/tasks?limit=5&offset=0")
        data = resp.json()
        self.assertTrue(data["meta"]["total"] >= 12)
        self.assertEqual(5, len(data["items"]))
        self.assertEqual(0, data["meta"]["offset"])
        self.assertEqual(5, data["meta"]["limit"])


if __name__ == "__main__":
    unittest.main()
