"""SQLite WAL persistence for lab readings and correction-driven supersession."""

from __future__ import annotations

import sqlite3
import uuid

from ..water_rag_evidence.evidence_journal import utc_now_iso
from .contracts import LabReadingRecord, READING_STATUS_ACTIVE, READING_STATUS_SUPERSEDED


def _row_to_record(row: sqlite3.Row) -> LabReadingRecord:
    return LabReadingRecord(
        reading_id=str(row["reading_id"]),
        session_id=str(row["session_id"]),
        plant_id=str(row["plant_id"]),
        role_id=str(row["role_id"]),
        metric=str(row["metric"]),
        value=float(row["canonical_value"]),
        unit=str(row["canonical_unit"]),
        raw_value=float(row["raw_value"]),
        raw_unit=str(row["raw_unit"]),
        source=str(row["source"]),
        status=str(row["status"]),
        supersedes_reading_id=str(row["supersedes_reading_id"]),
        recorded_at=str(row["recorded_at"]),
        query_ts=str(row["query_ts"]),
    )


def insert_reading_conn(conn: sqlite3.Connection, record: LabReadingRecord) -> None:
    """Insert a lab reading row inside an already-open WAL transaction."""
    conn.execute(
        """
        INSERT INTO water_lab_readings (
            reading_id, session_id, plant_id, role_id, metric,
            canonical_value, canonical_unit, raw_value, raw_unit, source,
            status, supersedes_reading_id, query_ts, recorded_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            record.reading_id,
            record.session_id,
            record.plant_id,
            record.role_id,
            record.metric,
            record.value,
            record.unit,
            record.raw_value,
            record.raw_unit,
            record.source,
            record.status,
            record.supersedes_reading_id,
            record.query_ts,
            record.recorded_at,
        ),
    )


def supersede_active_for_metric_conn(
    conn: sqlite3.Connection,
    session_id: str,
    plant_id: str,
    metric: str,
) -> list[LabReadingRecord]:
    """Mark all currently ACTIVE readings for a session/metric as SUPERSEDED; return them."""
    rows = conn.execute(
        """
        SELECT * FROM water_lab_readings
        WHERE session_id = ? AND plant_id = ? AND metric = ? AND status = ?
        ORDER BY recorded_at ASC, rowid ASC
        """,
        (session_id, plant_id, metric, READING_STATUS_ACTIVE),
    ).fetchall()
    previous = [_row_to_record(r) for r in rows]
    for record in previous:
        conn.execute(
            "UPDATE water_lab_readings SET status = ? WHERE reading_id = ?",
            (READING_STATUS_SUPERSEDED, record.reading_id),
        )
    return previous


def fetch_active_readings_conn(
    conn: sqlite3.Connection,
    session_id: str,
    plant_id: str,
) -> list[LabReadingRecord]:
    """Return the active reading per metric for a session/plant, newest first."""
    rows = conn.execute(
        """
        SELECT * FROM water_lab_readings
        WHERE session_id = ? AND plant_id = ? AND status = ?
        ORDER BY recorded_at DESC, rowid DESC
        """,
        (session_id, plant_id, READING_STATUS_ACTIVE),
    ).fetchall()
    return [_row_to_record(r) for r in rows]


def fetch_reading_history_conn(
    conn: sqlite3.Connection,
    session_id: str,
    plant_id: str,
) -> list[LabReadingRecord]:
    """Return the full reading lifecycle (including superseded rows) for audit."""
    rows = conn.execute(
        """
        SELECT * FROM water_lab_readings
        WHERE session_id = ? AND plant_id = ?
        ORDER BY recorded_at ASC, rowid ASC
        """,
        (session_id, plant_id),
    ).fetchall()
    return [_row_to_record(r) for r in rows]


def new_reading_id() -> str:
    """Generate a readable reading primary key."""
    return f"RDG-{uuid.uuid4().hex[:12].upper()}"


def make_record(
    session_id: str,
    plant_id: str,
    role_id: str,
    metric: str,
    canonical_value: float,
    canonical_unit: str,
    raw_value: float,
    raw_unit: str,
    source: str,
    query_ts: str,
    supersedes_reading_id: str = "",
) -> LabReadingRecord:
    """Construct a fresh ACTIVE LabReadingRecord with generated id and timestamp."""
    return LabReadingRecord(
        reading_id=new_reading_id(),
        session_id=session_id,
        plant_id=plant_id,
        role_id=role_id,
        metric=metric,
        value=canonical_value,
        unit=canonical_unit,
        raw_value=raw_value,
        raw_unit=raw_unit,
        source=source,
        status=READING_STATUS_ACTIVE,
        supersedes_reading_id=supersedes_reading_id,
        recorded_at=utc_now_iso(),
        query_ts=query_ts,
    )
