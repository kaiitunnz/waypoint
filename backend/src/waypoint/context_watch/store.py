"""Durable context watches.

Shares the one :class:`~waypoint.storage.Storage` sqlite connection and lock,
mirroring :class:`~waypoint.telemetry.store.TelemetryStore`. The public summary
of each watch is kept in memory so ``Storage`` can attach it to a session record
without a query.
"""

import logging
import sqlite3
import threading
from datetime import UTC, datetime

from pydantic import ValidationError

from waypoint.context_watch.contracts import WatchConfig, WatchRecord, WatchState
from waypoint.schemas import ContextWatchSummary

log = logging.getLogger(__name__)


class ContextWatchStore:
    """Owns the ``context_watches`` table."""

    def __init__(self, conn: sqlite3.Connection, lock: threading.RLock) -> None:
        self._conn = conn
        self._lock = lock
        self.summaries: dict[str, ContextWatchSummary] = {}

    def init_schema(self) -> None:
        with self._lock:
            self._conn.executescript("""
                CREATE TABLE IF NOT EXISTS context_watches (
                  target_id  TEXT PRIMARY KEY,
                  lead_id    TEXT NOT NULL,
                  config     TEXT NOT NULL,
                  state      TEXT NOT NULL,
                  created_at TEXT NOT NULL,
                  updated_at TEXT NOT NULL
                );
                """)
            self._conn.commit()
        self.summaries = {r.target_id: r.summary() for r in self.load_all()}

    @staticmethod
    def _from_row(row: sqlite3.Row) -> WatchRecord:
        return WatchRecord(
            target_id=row["target_id"],
            config=WatchConfig.model_validate_json(row["config"]),
            state=WatchState.model_validate_json(row["state"]),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )

    def load_all(self) -> list[WatchRecord]:
        """Every watch; a row that no longer parses is skipped, not fatal."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM context_watches ORDER BY created_at, target_id"
            ).fetchall()
        records = []
        for row in rows:
            try:
                records.append(self._from_row(row))
            except (ValidationError, ValueError):
                log.warning(
                    "skipping unreadable context watch", extra={"id": row["target_id"]}
                )
        return records

    def get(self, target_id: str) -> WatchRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM context_watches WHERE target_id = ?", (target_id,)
            ).fetchone()
        return None if row is None else self._from_row(row)

    def save(self, record: WatchRecord) -> None:
        """Insert or replace a watch and refresh its in-memory summary."""
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO context_watches
                    (target_id, lead_id, config, state, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(target_id) DO UPDATE SET
                    lead_id = excluded.lead_id,
                    config = excluded.config,
                    state = excluded.state,
                    updated_at = excluded.updated_at
                """,
                (
                    record.target_id,
                    record.config.lead_id,
                    record.config.model_dump_json(),
                    record.state.model_dump_json(),
                    record.created_at.isoformat(),
                    record.updated_at.isoformat(),
                ),
            )
            self._conn.commit()
            self.summaries[record.target_id] = record.summary()

    def delete(self, target_id: str) -> bool:
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM context_watches WHERE target_id = ?", (target_id,)
            )
            self._conn.commit()
            self.summaries.pop(target_id, None)
            return bool(cursor.rowcount)

    def compaction_noted_at(
        self, session_id: str, note: str, after: float
    ) -> datetime | None:
        """When the newest system note starting with ``note`` was recorded after
        wall time ``after``, or ``None``."""
        escaped = note.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        with self._lock:
            row = self._conn.execute(
                """
                SELECT ts FROM events
                WHERE session_id = ? AND kind = 'system_note'
                  AND text LIKE ? ESCAPE '\\' AND ts > ?
                ORDER BY id DESC LIMIT 1
                """,
                (
                    session_id,
                    f"{escaped}%",
                    datetime.fromtimestamp(after, UTC).isoformat(),
                ),
            ).fetchone()
        return None if row is None else datetime.fromisoformat(row["ts"])

    def delete_session(self, session_id: str) -> None:
        """Drop a deleted session's watch; the caller owns the transaction."""
        self._conn.execute(
            "DELETE FROM context_watches WHERE target_id = ?", (session_id,)
        )
        self.summaries.pop(session_id, None)
