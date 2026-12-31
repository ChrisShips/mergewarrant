from __future__ import annotations

from pathlib import Path
from typing import Any

try:
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles
except Exception:  # pragma: no cover
    FileResponse = None  # type: ignore[assignment,misc]
    StaticFiles = None  # type: ignore[assignment,misc]


STATIC_DIR = Path(__file__).resolve().parent / "static"


def register_frontend(app: Any) -> None:
    if StaticFiles is not None and hasattr(app, "mount"):
        app.mount("/assets", StaticFiles(directory=STATIC_DIR), name="toy-service-assets")

    @app.get("/", include_in_schema=False)
    def frontend() -> Any:
        path = STATIC_DIR / "index.html"
        return path.read_text() if FileResponse is None else FileResponse(path)
