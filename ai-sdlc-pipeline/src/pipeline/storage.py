from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .contracts import ArtifactManifest, EvidenceBundle, ReviewTicket, RunRecord
from .state import PipelineState


class SQLiteLedger:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        return conn

    def _execute(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        conn = self._connect()
        try:
            cursor = conn.execute(sql, params)
            conn.commit()
            return cursor
        finally:
            conn.close()

    def _fetchone(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Row | None:
        conn = self._connect()
        try:
            return conn.execute(sql, params).fetchone()
        finally:
            conn.close()

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS checkpoints (
                    run_id TEXT PRIMARY KEY,
                    state_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS run_records (
                    run_id TEXT PRIMARY KEY,
                    record_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS reviews (
                    run_id TEXT PRIMARY KEY,
                    evidence_json TEXT NOT NULL,
                    ticket_json TEXT,
                    fingerprint TEXT NOT NULL,
                    approved INTEGER,
                    reason TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS artifacts (
                    run_id TEXT PRIMARY KEY,
                    manifest_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            columns = {row["name"] for row in conn.execute("PRAGMA table_info(reviews)").fetchall()}
            if "ticket_json" not in columns:
                conn.execute("ALTER TABLE reviews ADD COLUMN ticket_json TEXT")
            conn.commit()
        finally:
            conn.close()

    def save_state(self, state: PipelineState) -> None:
        self._execute(
            """
            INSERT INTO checkpoints(run_id, state_json, updated_at)
            VALUES(?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(run_id) DO UPDATE SET
                state_json=excluded.state_json,
                updated_at=CURRENT_TIMESTAMP
            """,
            (state.run_id, state.model_dump_json()),
        )

    def load_state(self, run_id: str) -> PipelineState | None:
        row = self._fetchone(
            "SELECT state_json FROM checkpoints WHERE run_id = ?",
            (run_id,),
        )
        if row is None:
            return None
        return PipelineState.model_validate_json(row["state_json"])

    def save_review(self, run_id: str, evidence: EvidenceBundle, fingerprint: str) -> None:
        self._execute(
            """
            INSERT INTO reviews(run_id, evidence_json, fingerprint, approved, reason, updated_at)
            VALUES(?, ?, ?, NULL, NULL, CURRENT_TIMESTAMP)
            ON CONFLICT(run_id) DO UPDATE SET
                evidence_json=excluded.evidence_json,
                fingerprint=excluded.fingerprint,
                updated_at=CURRENT_TIMESTAMP
            """,
            (run_id, evidence.model_dump_json(), fingerprint),
        )

    def resolve_review(self, run_id: str, approved: bool, reason: str | None = None) -> None:
        self._execute(
            """
            UPDATE reviews
            SET approved = ?, reason = ?, updated_at = CURRENT_TIMESTAMP
            WHERE run_id = ?
            """,
            (1 if approved else 0, reason, run_id),
        )

    def save_review_ticket(self, run_id: str, ticket: ReviewTicket) -> None:
        self._execute(
            """
            UPDATE reviews
            SET ticket_json = ?, updated_at = CURRENT_TIMESTAMP
            WHERE run_id = ?
            """,
            (ticket.model_dump_json(), run_id),
        )

    def clear_review(self, run_id: str) -> None:
        """Invalidate a prior approval after an upstream artifact changes."""
        self._execute("DELETE FROM reviews WHERE run_id = ?", (run_id,))

    def load_review(self, run_id: str) -> dict[str, Any] | None:
        row = self._fetchone(
            "SELECT * FROM reviews WHERE run_id = ?",
            (run_id,),
        )
        if row is None:
            return None
        return dict(row)

    def save_run_record(self, record: RunRecord) -> None:
        self._execute(
            """
            INSERT INTO run_records(run_id, record_json, updated_at)
            VALUES(?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(run_id) DO UPDATE SET
                record_json=excluded.record_json,
                updated_at=CURRENT_TIMESTAMP
            """,
            (record.run_id, record.model_dump_json()),
        )

    def load_run_record(self, run_id: str) -> RunRecord | None:
        row = self._fetchone(
            "SELECT record_json FROM run_records WHERE run_id = ?",
            (run_id,),
        )
        if row is None:
            return None
        return RunRecord.model_validate_json(row["record_json"])

    def save_artifact_manifest(self, run_id: str, manifest: ArtifactManifest) -> None:
        self._execute(
            """
            INSERT INTO artifacts(run_id, manifest_json, updated_at)
            VALUES(?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(run_id) DO UPDATE SET
                manifest_json=excluded.manifest_json,
                updated_at=CURRENT_TIMESTAMP
            """,
            (run_id, manifest.model_dump_json()),
        )

    def load_artifact_manifest(self, run_id: str) -> dict[str, Any] | None:
        row = self._fetchone(
            "SELECT manifest_json FROM artifacts WHERE run_id = ?",
            (run_id,),
        )
        if row is None:
            return None
        return json.loads(row["manifest_json"])
