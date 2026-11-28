"""The service's own database (writable). Never SAP, never the reporting snapshot.

Every change to a quote and its audit row are written in one transaction, so the
audit log cannot miss a change. The audit table is append-only (triggers block
UPDATE and DELETE).
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .duplicates import SeenDraft
from .models import AuditEntry, Draft, Quote, QuoteSummary
from .workflow import current_step

SCHEMA = """
CREATE TABLE IF NOT EXISTS quotes (
    draft_id         TEXT PRIMARY KEY,
    rfq_id           TEXT NOT NULL,
    customer_id      TEXT NOT NULL,
    created_at       TEXT NOT NULL,      -- draft created_at, ISO 8601 with offset
    created_at_utc   TEXT NOT NULL,      -- for duplicate window queries
    line_signature   TEXT NOT NULL,
    duplicate_of     TEXT,
    status           TEXT NOT NULL,
    current_assignee TEXT,               -- approver_id of the pending step, for inbox queries
    version          INTEGER NOT NULL,
    draft_json       TEXT NOT NULL,      -- the draft exactly as received
    quote_json       TEXT NOT NULL,      -- pricing, routing and step decisions
    received_at      TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_quotes_rfq ON quotes (rfq_id, created_at_utc);
CREATE INDEX IF NOT EXISTS ix_quotes_status ON quotes (status);
CREATE INDEX IF NOT EXISTS ix_quotes_assignee ON quotes (current_assignee);

CREATE TABLE IF NOT EXISTS audit_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    at            TEXT NOT NULL,         -- wall-clock UTC time of the action
    user_id       TEXT NOT NULL,
    action        TEXT NOT NULL,
    draft_id      TEXT NOT NULL,
    status_before TEXT,
    status_after  TEXT,
    details       TEXT NOT NULL          -- JSON: step, comment, before/after of edited fields
);
CREATE INDEX IF NOT EXISTS ix_audit_draft ON audit_log (draft_id, id);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
"""


def _utc(dt: datetime) -> str:
    if dt.tzinfo is None:
        raise ValueError("timestamps must carry a UTC offset")
    return dt.astimezone(timezone.utc).isoformat()


def _wall_clock() -> datetime:
    return datetime.now(timezone.utc)


class ConcurrentUpdate(Exception):
    """The quote changed since it was read (HTTP 409)."""


class QuoteStore:
    def __init__(self, db_path: Path, wall_clock=_wall_clock):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(db_path, check_same_thread=False, isolation_level=None)
        self._con.row_factory = sqlite3.Row
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.executescript(SCHEMA)
        self.wall_clock = wall_clock
        self.lock = threading.RLock()   # serialises writers within this process

    def close(self) -> None:
        self._con.close()

    # ---- reads ----

    def get(self, draft_id: str) -> Quote | None:
        r = self._con.execute("SELECT quote_json FROM quotes WHERE draft_id=?", (draft_id,)).fetchone()
        return Quote.model_validate_json(r["quote_json"]) if r else None

    def list(self, status: str | None = None, assignee: str | None = None) -> list[QuoteSummary]:
        sql, args = "SELECT quote_json, updated_at FROM quotes WHERE 1=1", []
        if status:
            sql += " AND status=?"
            args.append(status)
        if assignee:
            sql += " AND current_assignee=?"
            args.append(assignee)
        sql += " ORDER BY created_at_utc"
        return [_summary(Quote.model_validate_json(r["quote_json"]), datetime.fromisoformat(r["updated_at"]))
                for r in self._con.execute(sql, args).fetchall()]

    def recent_for_rfq(self, rfq_id: str, before: datetime, window: timedelta) -> list[SeenDraft]:
        rows = self._con.execute(
            "SELECT draft_id, rfq_id, created_at, line_signature, duplicate_of FROM quotes "
            "WHERE rfq_id=? AND created_at_utc BETWEEN ? AND ?",
            (rfq_id, _utc(before - window), _utc(before)),
        ).fetchall()
        return [SeenDraft(r["draft_id"], r["rfq_id"], datetime.fromisoformat(r["created_at"]),
                          r["line_signature"], r["duplicate_of"]) for r in rows]

    def audit_for(self, draft_id: str) -> list[AuditEntry]:
        rows = self._con.execute("SELECT * FROM audit_log WHERE draft_id=? ORDER BY id", (draft_id,)).fetchall()
        return [AuditEntry(id=r["id"], at=datetime.fromisoformat(r["at"]), user_id=r["user_id"],
                           action=r["action"], draft_id=r["draft_id"], status_before=r["status_before"],
                           status_after=r["status_after"], details=json.loads(r["details"])) for r in rows]

    # ---- writes ----

    def insert(self, draft: Draft, seen: SeenDraft, quote: Quote, *, user_id: str, details: dict) -> None:
        now = _utc(self.wall_clock())
        with self.lock, self._tx():
            self._con.execute(
                "INSERT INTO quotes VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (quote.draft_id, quote.rfq_id, quote.customer_id, seen.created_at.isoformat(),
                 _utc(seen.created_at), seen.line_signature, quote.duplicate_of, quote.status.value,
                 _assignee(quote), quote.version, draft.model_dump_json(), quote.model_dump_json(), now, now))
            self._audit(now, user_id, "received", quote.draft_id, None, quote.status.value, details)

    def update(self, before: Quote, after: Quote, *, user_id: str, action: str, details: dict) -> None:
        """Save `after` only if the stored quote is still at `before.version`."""
        now = _utc(self.wall_clock())
        with self.lock, self._tx():
            cur = self._con.execute(
                "UPDATE quotes SET status=?, current_assignee=?, version=?, quote_json=?, updated_at=? "
                "WHERE draft_id=? AND version=?",
                (after.status.value, _assignee(after), after.version, after.model_dump_json(), now,
                 after.draft_id, before.version))
            if cur.rowcount != 1:
                raise ConcurrentUpdate(f"quote {after.draft_id} was changed by someone else; reload and retry")
            self._audit(now, user_id, action, after.draft_id, before.status.value, after.status.value, details)

    def record(self, *, user_id: str, action: str, draft_id: str, status: str | None, details: dict) -> None:
        """Audit an action that did not change the quote (e.g. a refused approval)."""
        now = _utc(self.wall_clock())
        with self.lock, self._tx():
            self._audit(now, user_id, action, draft_id, status, status, details)

    def _audit(self, at, user_id, action, draft_id, before, after, details) -> None:
        self._con.execute(
            "INSERT INTO audit_log (at, user_id, action, draft_id, status_before, status_after, details) "
            "VALUES (?,?,?,?,?,?,?)",
            (at, user_id, action, draft_id, before, after, json.dumps(details, default=str)))

    @contextmanager
    def _tx(self):
        self._con.execute("BEGIN IMMEDIATE")
        try:
            yield
        except BaseException:
            self._con.execute("ROLLBACK")
            raise
        self._con.execute("COMMIT")


def _assignee(q: Quote) -> str | None:
    cur = current_step(q)
    if cur is None or cur[1].assigned_approver is None:
        return None
    return cur[1].assigned_approver.approver_id


def _summary(q: Quote, updated_at: datetime) -> QuoteSummary:
    cur = current_step(q)
    return QuoteSummary(
        draft_id=q.draft_id, rfq_id=q.rfq_id, customer_id=q.customer_id,
        customer_name=q.pricing.customer_name if q.pricing else None,
        status=q.status, duplicate_of=q.duplicate_of,
        tier=q.routing.tier if q.routing else None,
        net_total=q.pricing.net_total if q.pricing else None,
        effective_discount_pct=q.pricing.effective_discount_pct if q.pricing else None,
        current_step=cur[1].kind if cur else None,
        current_assignee=_assignee(q),
        updated_at=updated_at,
    )
