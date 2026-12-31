from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINE_SRC = REPO_ROOT / "ai-sdlc-pipeline" / "src"
if PIPELINE_SRC.is_dir() and str(PIPELINE_SRC) not in sys.path:
    sys.path.insert(0, str(PIPELINE_SRC))

from pipeline.runner import PipelineRunner  # noqa: E402

from .control import ConsoleConfig  # noqa: E402
from .scrub import Scrubber  # noqa: E402


def _payload() -> dict[str, Any]:
    if sys.stdin.isatty():
        return {}
    raw = sys.stdin.read()
    return json.loads(raw) if raw.strip() else {}


def _owned_runner(config: ConsoleConfig, run_id: str) -> PipelineRunner:
    runner = PipelineRunner(
        workspace_root=config.workspace_root,
        target_repo=config.target_repo,
        settings=config.settings,
    )
    state = runner.status(run_id)
    if state is None:
        raise ValueError(f"Unknown run: {run_id}")
    stored_target = Path(state.target_repo)
    if not stored_target.is_absolute() or stored_target.resolve() != config.target_repo:
        raise ValueError("Run does not belong to the fixed Console target.")
    return runner


def run_action(action: str, run_id: str, payload: dict[str, Any]) -> None:
    workspace = Path(os.environ.get("CONSOLE_WORKSPACE", REPO_ROOT)).resolve()
    config = ConsoleConfig.from_env(workspace)
    if config.missing_requirements():
        raise ValueError("Console worker configuration is incomplete.")
    runner = _owned_runner(config, run_id)
    if action == "run" or action == "resume":
        runner.resume_run(run_id)
    elif action == "clarify":
        clarification = str(payload.get("clarification") or "").strip()
        if not clarification:
            raise ValueError("Specification clarification cannot be empty.")
        runner.resume_spec(run_id, clarification=clarification)
    elif action == "sync-review":
        runner.resume_review(run_id, approved=True, reason="github-review-synced-from-console")
    else:
        raise ValueError(f"Unknown worker action: {action}")


def main() -> int:
    if len(sys.argv) != 3:
        sys.stderr.write("usage: worker <action> <run_id>\n")
        return 2
    action, run_id = sys.argv[1:]
    try:
        run_action(action, run_id, _payload())
    except Exception as exc:  # noqa: BLE001 - worker must return a bounded operator error.
        workspace = Path(os.environ.get("CONSOLE_WORKSPACE", REPO_ROOT)).resolve()
        detail = Scrubber(workspace).text(f"{type(exc).__name__}: {exc}")
        sys.stderr.write(detail[:2000] + "\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
