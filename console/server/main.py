from __future__ import annotations

import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

# The console ships alongside the pipeline rather than inside it, so make the
# pipeline package importable without requiring an editable install first.
_REPO_ROOT = Path(__file__).resolve().parents[2]
_PIPELINE_SRC = _REPO_ROOT / "ai-sdlc-pipeline" / "src"
if _PIPELINE_SRC.is_dir() and str(_PIPELINE_SRC) not in sys.path:
    sys.path.insert(0, str(_PIPELINE_SRC))

from fastapi import Depends, FastAPI, Header, HTTPException, Request  # noqa: E402
from fastapi.middleware.cors import CORSMiddleware  # noqa: E402
from fastapi.responses import PlainTextResponse  # noqa: E402
from fastapi.middleware.trustedhost import TrustedHostMiddleware  # noqa: E402
from pydantic import BaseModel, ConfigDict, Field, field_validator  # noqa: E402

from .control import ConsoleConfig, ConsoleControl, ControlError  # noqa: E402
from .ledger import STAGES, ConsoleLedger  # noqa: E402


def _workspace_root() -> Path:
    return Path(os.environ.get("CONSOLE_WORKSPACE", _REPO_ROOT)).resolve()


workspace_root = _workspace_root()
ledger = ConsoleLedger(workspace_root)
console_config = ConsoleConfig.from_env(workspace_root)
control = ConsoleControl(console_config)


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    control.shutdown()


app = FastAPI(title="MergeWarrant Console", version="0.2.0", lifespan=lifespan)
app.add_middleware(
    TrustedHostMiddleware,
    allowed_hosts=["127.0.0.1", "localhost", "testserver"],
)

# Dev only: Vite serves the UI on 5173 and proxies /api here. A production
# build is served from the same origin, where this middleware is inert.
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(console_config.allowed_origins),
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "X-Console-Action-Token"],
)


class IntentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    intent: str = Field(min_length=1, max_length=2000)

    @field_validator("intent")
    @classmethod
    def normalize_intent(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("intent cannot be blank")
        return value


class ClarificationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    clarification: str = Field(min_length=1, max_length=4000)

    @field_validator("clarification")
    @classmethod
    def normalize_clarification(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("clarification cannot be blank")
        return value


class EmptyActionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


def require_action_token(
    request: Request,
    token: str | None = Header(default=None, alias="X-Console-Action-Token"),
) -> None:
    origin = request.headers.get("origin")
    if origin is not None and origin not in console_config.allowed_origins:
        raise HTTPException(status_code=403, detail="origin is not allowed")
    if not control.verify_token(token):
        raise HTTPException(status_code=403, detail="invalid Console action token")


def _run_control(action) -> dict[str, object]:
    try:
        job = action()
    except ControlError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=control.scrubber.text(exc.detail),
        ) from exc
    return {
        "run_id": job.run_id,
        "action": job.action,
        "status": job.status,
    }


@app.get("/api/health")
def health() -> dict[str, object]:
    return {
        "ok": ledger.db_path.exists(),
        "workspace": str(ledger.workspace_root),
        "ledger": str(ledger.db_path),
        "stages": list(STAGES),
        "actions_configured": not console_config.missing_requirements(),
    }


@app.get("/api/control")
def control_status() -> dict[str, object]:
    return control.public_status()


@app.get("/api/runs")
def list_runs() -> dict[str, object]:
    return {"runs": ledger.list_runs()}


@app.get("/api/stats")
def stats() -> dict[str, object]:
    return ledger.stats()


@app.get("/api/runs/{run_id}")
def get_run(run_id: str) -> dict[str, object]:
    run = ledger.get_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"unknown run: {run_id}")
    return control.decorate_run(run)


@app.post("/api/runs", status_code=202, dependencies=[Depends(require_action_token)])
def create_run(payload: IntentRequest) -> dict[str, object]:
    return _run_control(lambda: control.create_run(payload.intent))


@app.post(
    "/api/runs/{run_id}/clarifications",
    status_code=202,
    dependencies=[Depends(require_action_token)],
)
def clarify_run(run_id: str, payload: ClarificationRequest) -> dict[str, object]:
    return _run_control(
        lambda: control.start_action(
            "clarify",
            run_id,
            {"clarification": payload.clarification.strip()},
        )
    )


@app.post(
    "/api/runs/{run_id}/sync-review",
    status_code=202,
    dependencies=[Depends(require_action_token)],
)
def sync_review(
    run_id: str,
    payload: EmptyActionRequest | None = None,
) -> dict[str, object]:
    del payload
    return _run_control(lambda: control.start_action("sync-review", run_id))


@app.post(
    "/api/runs/{run_id}/resume",
    status_code=202,
    dependencies=[Depends(require_action_token)],
)
def resume_run(
    run_id: str,
    payload: EmptyActionRequest | None = None,
) -> dict[str, object]:
    del payload
    return _run_control(lambda: control.start_action("resume", run_id))


@app.post("/api/runs/{run_id}/cleanup", dependencies=[Depends(require_action_token)])
def cleanup_run(
    run_id: str,
    payload: EmptyActionRequest | None = None,
) -> dict[str, object]:
    """Delete one run and everything it produced locally.

    Synchronous rather than 202: nothing is handed to the worker, so the
    operator gets the actual inventory of what was removed instead of a job to
    poll.
    """
    del payload
    try:
        report = control.cleanup_run(run_id)
    except ControlError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=control.scrubber.text(exc.detail),
        ) from exc
    return {
        "run_id": report.run_id,
        "removed": report.removed,
        "warnings": report.warnings,
    }


@app.get("/api/runs/{run_id}/stages/{stage}")
def get_stage(run_id: str, stage: str) -> dict[str, object]:
    if stage not in STAGES:
        raise HTTPException(status_code=404, detail=f"unknown stage: {stage}")
    payload = ledger.read_stage(run_id, stage)
    if payload is None:
        raise HTTPException(status_code=404, detail=f"no artifact for stage: {stage}")
    return {"run_id": run_id, "stage": stage, "payload": payload}


@app.get("/api/runs/{run_id}/diff", response_class=PlainTextResponse)
def get_diff(run_id: str) -> str:
    diff = ledger.read_diff(run_id)
    if diff is None:
        raise HTTPException(status_code=404, detail="no diff for this run")
    return diff
