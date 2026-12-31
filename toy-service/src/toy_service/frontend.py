from __future__ import annotations

from pathlib import Path
from typing import Any

try:
    from fastapi.responses import FileResponse
    from fastapi.staticfiles import StaticFiles
except Exception:  # pragma: no cover - keeps offline imports dependency-light
    FileResponse = None  # type: ignore[assignment,misc]
    StaticFiles = None  # type: ignore[assignment,misc]


STATIC_DIR = Path(__file__).resolve().parent / "static"


def register_frontend(app: Any) -> None:
    """Attach the dependency-free demo UI without changing the API contract."""

    if StaticFiles is not None and hasattr(app, "mount"):
        app.mount("/assets", StaticFiles(directory=STATIC_DIR), name="toy-service-assets")

    @app.get("/", include_in_schema=False)
    def frontend() -> Any:
        index_path = STATIC_DIR / "index.html"
        if FileResponse is None:
            return index_path.read_text(encoding="utf-8")
        return FileResponse(index_path, media_type="text/html")
