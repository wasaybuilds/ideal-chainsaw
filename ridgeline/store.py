"""The service's own database (writable). Never SAP, never the reporting snapshot."""
from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .duplicates import SeenDraft
from .models import ProcessedDraft

SCHEMA = """
CREATE TABLE IF NOT EXISTS received_drafts (
    draft_id       TEXT PRIMARY KEY,
    rfq_id         TEXT NOT NULL,
    created_at     TEXT NOT NULL,      -- ISO 8601 with offset
    created_at_utc TEXT NOT NULL,      -- for range queries
    line_signature TEXT NOT NULL,
    duplicate_of   TEXT,
    status         TEXT NOT NULL,
    result_json    TEXT NOT NULL,
    received_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_received_rfq ON received_drafts (rfq_id, created_at_utc);
"""


def _utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        raise ValueError("timestamps must carry a UTC offset")
    return dt.astimezone(timezone.utc).isoformat()


class QuoteStore:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(db_path, check_same_thread=False)
        self._con.row_factory = sqlite3.Row
        self._con.executescript(SCHEMA)
        self.lock = threading.Lock()   # held by the caller across check-then-insert

    def close(self) -> None:
        self._con.close()

    def get(self, draft_id: str) -> ProcessedDraft | None:
        r = self._con.execute("SELECT result_json FROM received_drafts WHERE draft_id=?", (draft_id,)).fetchone()
        return ProcessedDraft.model_validate_json(r["result_json"]) if r else None

    def recent_for_rfq(self, rfq_id: str, before: datetime, window: timedelta) -> list[SeenDraft]:
        rows = self._con.execute(
            "SELECT draft_id, rfq_id, created_at, line_signature, duplicate_of FROM received_drafts "
            "WHERE rfq_id=? AND created_at_utc BETWEEN ? AND ?",
            (rfq_id, _utc(before - window), _utc(before)),
        ).fetchall()
        return [SeenDraft(r["draft_id"], r["rfq_id"], datetime.fromisoformat(r["created_at"]),
                          r["line_signature"], r["duplicate_of"]) for r in rows]

    def save(self, seen: SeenDraft, result: ProcessedDraft, received_at: datetime) -> None:
        with self._con:
            self._con.execute(
                "INSERT INTO received_drafts VALUES (?,?,?,?,?,?,?,?,?)",
                (seen.draft_id, seen.rfq_id, seen.created_at.isoformat(), _utc(seen.created_at),
                 seen.line_signature, seen.duplicate_of, result.status.value,
                 result.model_dump_json(), received_at.isoformat()),
            )
