from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .scrub import Scrubber

# Canonical stage order, mirroring the graph in ``pipeline.runner``. The console
# renders every stage even when a run never reached it, so a blocked run shows
# the remaining pipeline greyed out instead of simply ending early.
STAGES: tuple[str, ...] = (
    "spec",
    "plan",
    "implement",
    "static_gate",
    "adequacy",
    "assemble",
    "review",
    "ci",
    "release",
    "learn",
)

# Outcomes that mean the change did not ship. Used to decide whether the last
# stage a run reached should render as a failure or as work still in flight.
BLOCKED_OUTCOMES = frozenset({"failed", "rejected", "reverted", "incident"})


def _sqlite_utc_iso(value: str) -> str:
    """Make SQLite CURRENT_TIMESTAMP explicit UTC for browser date parsing."""
    if value.endswith("Z") or "+" in value[10:]:
        return value
    return value.replace(" ", "T", 1) + "Z"


@dataclass(frozen=True)
class Stage:
    """One stage as the timeline should draw it."""

    name: str
    status: str  # passed | retried | failed | waiting | not_reached
    attempts: int
    duration_s: float
    failure_class: str | None
    feedback: str | None
    has_artifact: bool


class ConsoleLedger:
    """Read-only view over ``.pipeline/``.

    Opens its own ``mode=ro`` connection rather than reusing ``SQLiteLedger``:
    the console must not be able to mutate run history even by accident, and
    ``src/pipeline`` stays untouched by this feature.
    """

    def __init__(self, workspace_root: Path) -> None:
        self.workspace_root = workspace_root.resolve()
        self.pipeline_dir = self.workspace_root / ".pipeline"
        self.db_path = self.pipeline_dir / "ledger.sqlite3"
        self.artifacts_dir = self.pipeline_dir / "artifacts"
        self.scrub = Scrubber(self.workspace_root)

    # ------------------------------------------------------------------ io

    def _connect(self) -> sqlite3.Connection:
        if not self.db_path.exists():
            raise FileNotFoundError(f"ledger not found: {self.db_path}")
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        return conn

    def _rows(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        # A fresh workspace has no ledger until the first run writes one. Read
        # as "no rows yet" so the console renders its empty state and can still
        # start that first run, instead of failing every query.
        if not self.db_path.exists():
            return []
        with self._connect() as conn:
            return list(conn.execute(sql, params))

    def _state(self, run_id: str) -> dict[str, Any]:
        rows = self._rows("SELECT state_json FROM checkpoints WHERE run_id = ?", (run_id,))
        return json.loads(rows[0]["state_json"]) if rows else {}

    def _checkpoint_updated_at(self, run_id: str) -> str | None:
        rows = self._rows("SELECT updated_at FROM checkpoints WHERE run_id = ?", (run_id,))
        return _sqlite_utc_iso(str(rows[0]["updated_at"])) if rows else None

    def _record(self, run_id: str) -> dict[str, Any]:
        rows = self._rows("SELECT record_json FROM run_records WHERE run_id = ?", (run_id,))
        return json.loads(rows[0]["record_json"]) if rows else {}

    # --------------------------------------------------------------- reads

    def list_runs(self) -> list[dict[str, Any]]:
        """Summarise every run, newest first.

        A run appears as soon as it has a checkpoint, so runs that crashed
        before writing a ``run_record`` are still visible instead of silently
        missing from the console.
        """
        run_ids: dict[str, None] = {}
        for table in ("run_records", "checkpoints"):
            for row in self._rows(f"SELECT run_id FROM {table}"):
                run_ids.setdefault(row["run_id"], None)

        summaries = [self._summarise(run_id) for run_id in run_ids]
        summaries.sort(key=lambda item: item["created_at"] or "", reverse=True)
        return summaries

    def _summarise(self, run_id: str) -> dict[str, Any]:
        record = self._record(run_id)
        state = self._state(run_id)
        stages = self._stages(run_id, record, state)
        reached = [stage for stage in stages if stage.status != "not_reached"]
        outcome = self._outcome(record, state)

        return self.scrub.obj(
            {
                "run_id": run_id,
                "intent": record.get("intent") or state.get("intent") or "(no intent recorded)",
                "outcome": outcome,
                "model": record.get("model"),
                "created_at": record.get("created_at") or self._checkpoint_updated_at(run_id),
                "duration_s": round(sum(stage.duration_s for stage in stages), 3),
                "stages_reached": len(reached),
                "stages_total": len(STAGES),
                "retries": sum(max(stage.attempts - 1, 0) for stage in stages),
                "failure_reasons": self._failure_reasons(record, state, stages, outcome),
                "sandbox_isolation": record.get("sandbox_isolation")
                or state.get("sandbox_isolation"),
                "has_record": bool(record),
            }
        )

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        record = self._record(run_id)
        state = self._state(run_id)
        if not record and not state:
            return None

        stages = self._stages(run_id, record, state)
        review = self.get_review(run_id)
        outcome = self._outcome(record, state)

        return self.scrub.obj(
            {
                "run_id": run_id,
                "intent": record.get("intent") or state.get("intent") or "(no intent recorded)",
                "outcome": outcome,
                "current_stage": state.get("current_stage"),
                "model": record.get("model"),
                "prompt_version": record.get("prompt_version"),
                "created_at": record.get("created_at") or self._checkpoint_updated_at(run_id),
                "updated_at": self._checkpoint_updated_at(run_id),
                "cost_usd": record.get("cost_usd"),
                "token_usage": record.get("token_usage") or {},
                "sandbox_isolation": record.get("sandbox_isolation")
                or state.get("sandbox_isolation"),
                "failure_reasons": self._failure_reasons(record, state, stages, outcome),
                "last_feedback": state.get("last_feedback"),
                "open_questions": (state.get("spec") or {}).get("open_questions") or [],
                "duration_s": round(sum(stage.duration_s for stage in stages), 3),
                "stages": [stage.__dict__ for stage in stages],
                "review": review,
                "artifacts": self.list_artifacts(run_id),
                "has_diff": (self.artifacts_dir / run_id / "diff.patch").exists(),
                "has_record": bool(record),
            }
        )

    @staticmethod
    def _failure_reasons(
        record: dict[str, Any],
        state: dict[str, Any],
        stages: list[Stage],
        outcome: str,
    ) -> list[str]:
        """Say why a run stopped, from whatever the ledger actually kept.

        A blocked run that renders without a reason is indistinguishable from a
        console bug, so the record and the checkpoint are both consulted before
        falling back to the stage the timeline already marks as failed.
        """
        reasons = [str(reason) for reason in (record.get("failure_reasons") or []) if reason]
        if reasons:
            return reasons
        # A run that shipped has no failure to report: its ``last_feedback`` is
        # the review reason, which must not be replayed as a gate finding.
        if outcome in {"merged", "ready_to_merge"}:
            return []
        if state.get("last_feedback"):
            return [str(state["last_feedback"])]
        for stage in stages:
            if stage.status == "failed":
                detail = stage.feedback or stage.failure_class
                if detail:
                    return [detail]
        return []

    def get_review(self, run_id: str) -> dict[str, Any] | None:
        review_columns = {row["name"] for row in self._rows("PRAGMA table_info(reviews)")}
        ticket_column = "ticket_json" if "ticket_json" in review_columns else "NULL AS ticket_json"
        rows = self._rows(
            f"SELECT fingerprint, approved, reason, updated_at, {ticket_column} "
            "FROM reviews WHERE run_id = ?",  # noqa: S608 - column is selected from a fixed allowlist.
            (run_id,),
        )
        if not rows:
            return None
        row = rows[0]
        approved = row["approved"]
        ticket = json.loads(row["ticket_json"]) if row["ticket_json"] else {}
        return {
            "fingerprint": row["fingerprint"],
            # NULL means the ticket was raised but nobody has ruled on it yet,
            # which is a different state from an explicit rejection.
            "approved": None if approved is None else bool(approved),
            "reason": row["reason"],
            "updated_at": _sqlite_utc_iso(str(row["updated_at"])),
            "provider": ticket.get("provider"),
            "repo": ticket.get("repo"),
            "pr_number": ticket.get("pr_number"),
            "pr_url": ticket.get("pr_url"),
            "base_ref": ticket.get("base_ref"),
            "head_ref": ticket.get("head_ref"),
            "head_sha": ticket.get("head_sha"),
        }

    def list_artifacts(self, run_id: str) -> list[str]:
        run_dir = self.artifacts_dir / run_id
        if not run_dir.is_dir():
            return []
        return sorted(path.name for path in run_dir.iterdir() if path.is_file())

    def read_stage(self, run_id: str, stage: str) -> Any:
        path = self._artifact_path(run_id, f"{stage}.json")
        if path is None:
            return None
        return self.scrub.obj(json.loads(path.read_text(encoding="utf-8")))

    def read_diff(self, run_id: str) -> str | None:
        path = self._artifact_path(run_id, "diff.patch")
        if path is None:
            return None
        return self.scrub.text(path.read_text(encoding="utf-8"))

    def _artifact_path(self, run_id: str, name: str) -> Path | None:
        """Resolve an artifact, refusing anything that escapes the run directory."""
        run_dir = (self.artifacts_dir / run_id).resolve()
        if not run_dir.is_dir() or not run_dir.is_relative_to(self.artifacts_dir.resolve()):
            return None
        path = (run_dir / name).resolve()
        if not path.is_relative_to(run_dir) or not path.is_file():
            return None
        return path

    # ------------------------------------------------------------ timeline

    def _outcome(self, record: dict[str, Any], state: dict[str, Any]) -> str:
        if record.get("outcome"):
            return str(record["outcome"])
        # No run_record yet: fall back to the checkpoint so an interrupted run
        # reports "running" rather than looking like a completed unknown.
        status = state.get("status")
        return str(status) if status else "running"

    def _stages(self, run_id: str, record: dict[str, Any], state: dict[str, Any]) -> list[Stage]:
        """Build the timeline from ``execution_history`` where possible.

        ``execution_history`` records the real outcome and routing decision of
        every graph-node execution, so it is preferred over ``per_stage_timing``
        and ``attempts``, which only survive as aggregates and cannot say *why*
        a stage was re-entered.
        """
        history: list[dict[str, Any]] = state.get("execution_history") or []
        by_stage: dict[str, list[dict[str, Any]]] = {}
        for entry in history:
            by_stage.setdefault(str(entry.get("stage")), []).append(entry)

        timings: dict[str, float] = record.get("per_stage_timing") or state.get(
            "per_stage_timing"
        ) or {}
        attempt_counts: dict[str, int] = record.get("attempts") or state.get("attempts") or {}
        outcome = self._outcome(record, state)
        reached = [
            stage for stage in STAGES if stage in by_stage or stage in timings or stage in attempt_counts
        ]
        last_reached = reached[-1] if reached else None

        stages: list[Stage] = []
        for name in STAGES:
            entries = by_stage.get(name, [])
            attempts = len(entries) or int(attempt_counts.get(name, 0))
            duration = (
                sum(float(entry.get("duration_s") or 0.0) for entry in entries)
                if entries
                else float(timings.get(name, 0.0))
            )
            last = entries[-1] if entries else None
            stages.append(
                Stage(
                    name=name,
                    status=self._stage_status(name, last, attempts, outcome, last_reached),
                    attempts=attempts,
                    duration_s=round(duration, 3),
                    failure_class=(last or {}).get("failure_class"),
                    feedback=(last or {}).get("feedback"),
                    has_artifact=self._artifact_path(run_id, f"{name}.json") is not None,
                )
            )
        return stages

    def _stage_status(
        self,
        name: str,
        last: dict[str, Any] | None,
        attempts: int,
        outcome: str,
        last_reached: str | None,
    ) -> str:
        if attempts == 0:
            return "not_reached"
        if last is not None:
            entry_outcome = str(last.get("outcome") or "")
            if entry_outcome in {"rejected", "exception"}:
                return "failed"
            if entry_outcome == "waiting":
                return "waiting"
        elif name == last_reached and outcome in BLOCKED_OUTCOMES:
            # No per-attempt history for this run; the stage it stopped on is
            # the one that blocked it.
            return "failed"
        return "retried" if attempts > 1 else "passed"

    # ----------------------------------------------------------------- agg

    def stats(self) -> dict[str, Any]:
        details = [detail for detail in (self.get_run(run["run_id"]) for run in self.list_runs()) if detail]
        total = len(details)
        shipped = sum(1 for run in details if run["outcome"] in {"merged", "ready_to_merge"})
        blocked = sum(1 for run in details if run["outcome"] in BLOCKED_OUTCOMES)

        stage_totals: dict[str, dict[str, float]] = {
            name: {"duration_s": 0.0, "retries": 0, "failures": 0} for name in STAGES
        }
        for run in details:
            for stage in run["stages"]:
                bucket = stage_totals[stage["name"]]
                bucket["duration_s"] = round(bucket["duration_s"] + stage["duration_s"], 3)
                bucket["retries"] += max(stage["attempts"] - 1, 0)
                bucket["failures"] += 1 if stage["status"] == "failed" else 0

        return {
            "total_runs": total,
            "shipped": shipped,
            "blocked": blocked,
            "ship_rate": round(shipped / total, 3) if total else None,
            "stage_totals": stage_totals,
            # Surfaced so the UI can label cost as unavailable instead of
            # rendering a confident zero: token accounting is only populated
            # when a real model adapter runs.
            "cost_tracked": any(run["token_usage"] for run in details),
        }
