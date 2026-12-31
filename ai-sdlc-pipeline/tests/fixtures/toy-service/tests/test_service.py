from toy_service.service import TaskService


def test_list_tasks_returns_all_tasks() -> None:
    service = TaskService()
    for index in range(5):
        service.create_task(f"Task {index}", f"Body {index}")
    assert len(service.list_tasks()) == 5


def test_list_tasks_returns_empty_collection_when_no_tasks() -> None:
    assert TaskService().list_tasks() == []
