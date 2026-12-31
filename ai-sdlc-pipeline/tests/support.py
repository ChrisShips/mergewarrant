from __future__ import annotations

from pathlib import Path
import shutil
import sys

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from pipeline.runner import PipelineRunner  # noqa: E402
from pipeline.settings import Settings  # noqa: E402


FIXTURE_TOY_SERVICE = Path(__file__).resolve().parent / "fixtures" / "toy-service"


def copy_toy_service(destination: Path) -> Path:
    """Copy the immutable pre-pagination target used by pipeline tests."""

    target = destination / "toy-service"
    shutil.copytree(
        FIXTURE_TOY_SERVICE,
        target,
        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", ".mypy_cache"),
    )
    return target


def process_runner(workspace: Path, target_repo: Path) -> PipelineRunner:
    """Build a runner that needs neither Docker nor the gate image on the host."""
    return PipelineRunner(
        workspace_root=workspace,
        target_repo=target_repo,
        settings=Settings(sandbox_mode="process"),
    )
