"""Service facade for M9 lab_reading_ledger.

Owns the lifecycle of measured readings per (session, plant). Reporting a reading creates an
ACTIVE row; a lab correction supersedes the prior reading for that metric and invalidates the
disposal receipts that were computed from the stale value so retrieval and the disposal sheet
are recomputed together.
"""

from __future__ import annotations

import json
from typing import Sequence

from ..condition_guard.contracts import MetricReading
from ..core.water_wal_db import WaterWalDatabase
from .contracts import (
    LabReadingRecord,
    ReadingCorrectionResult,
    ReadingValidationError,
    READING_STATUS_ACTIVE,
    READING_STATUS_SUPERSEDED,
)
from .reading_store import (
    fetch_active_readings_conn,
    fetch_reading_history_conn,
    insert_reading_conn,
    make_record,
    supersede_active_for_metric_conn,
)


class LabReadingLedgerService:
    """Records readings, applies corrections, and tracks correction-driven invalidation."""

    def __init__(self, db: WaterWalDatabase | None = None) -> None:
        self._db = db
        # In-memory fallback when no SQLite database is supplied (unit-test / embedded use).
        self._memory: list[LabReadingRecord] = []
        self._invalidated_receipts: dict[str, tuple[str, ...]] = {}

    def _require_db(self) -> WaterWalDatabase:
        if self._db is None:
            raise ReadingValidationError("Lab reading ledger requires a WaterWalDatabase instance")
        return self._db

    def record_reading(
        self,
        session_id: str,
        plant_id: str,
        role_id: str,
        reading: MetricReading,
        query_ts: str,
        is_correction: bool = False,
    ) -> ReadingCorrectionResult:
        """Persist a reading; when correcting, supersede prior values and invalidate receipts."""
        if not session_id or not plant_id:
            raise ReadingValidationError("session_id and plant_id are required")
        if not reading.metric:
            raise ReadingValidationError("reading.metric is required")

        if self._db is not None:
            return self._record_db(session_id, plant_id, role_id, reading, query_ts, is_correction)
        return self._record_memory(session_id, plant_id, role_id, reading, query_ts, is_correction)

    def _build_record(
        self,
        session_id: str,
        plant_id: str,
        role_id: str,
        reading: MetricReading,
        query_ts: str,
        supersedes: str,
    ) -> LabReadingRecord:
        return make_record(
            session_id=session_id,
            plant_id=plant_id,
            role_id=role_id,
            metric=reading.metric,
            canonical_value=reading.value,
            canonical_unit=reading.unit,
            raw_value=reading.raw_value,
            raw_unit=reading.raw_unit,
            source=reading.source,
            query_ts=query_ts,
            supersedes_reading_id=supersedes,
        )

    def _record_db(
        self,
        session_id: str,
        plant_id: str,
        role_id: str,
        reading: MetricReading,
        query_ts: str,
        is_correction: bool,
    ) -> ReadingCorrectionResult:
        db = self._require_db()
        with db.immediate_transaction() as conn:
            previous = (
                supersede_active_for_metric_conn(conn, session_id, plant_id, reading.metric)
                if is_correction
                else []
            )
            supersedes_id = previous[-1].reading_id if previous else ""
            record = self._build_record(session_id, plant_id, role_id, reading, query_ts, supersedes_id)
            insert_reading_conn(conn, record)
            active = fetch_active_readings_conn(conn, session_id, plant_id)

        invalidated = self._invalidate_receipts(session_id, plant_id, reading.metric) if is_correction else ()
        return ReadingCorrectionResult(
            new_reading=record,
            superseded_reading_ids=tuple(r.reading_id for r in previous),
            invalidated_receipt_ids=invalidated,
            active_readings=tuple(active),
        )

    def _record_memory(
        self,
        session_id: str,
        plant_id: str,
        role_id: str,
        reading: MetricReading,
        query_ts: str,
        is_correction: bool,
    ) -> ReadingCorrectionResult:
        previous: list[LabReadingRecord] = []
        if is_correction:
            for index, record in enumerate(self._memory):
                if (
                    record.session_id == session_id
                    and record.plant_id == plant_id
                    and record.metric == reading.metric
                    and record.status == READING_STATUS_ACTIVE
                ):
                    replaced = LabReadingRecord(**{**record.__dict__, "status": READING_STATUS_SUPERSEDED})
                    self._memory[index] = replaced
                    previous.append(replaced)
        supersedes_id = previous[-1].reading_id if previous else ""
        record = self._build_record(session_id, plant_id, role_id, reading, query_ts, supersedes_id)
        self._memory.append(record)
        invalidated = self._invalidate_receipts(session_id, plant_id, reading.metric) if is_correction else ()
        return ReadingCorrectionResult(
            new_reading=record,
            superseded_reading_ids=tuple(r.reading_id for r in previous),
            invalidated_receipt_ids=invalidated,
            active_readings=tuple(self.list_active_readings(session_id, plant_id)),
        )

    def _invalidate_receipts(self, session_id: str, plant_id: str, metric: str) -> tuple[str, ...]:
        """Mark prior disposal receipts for the session as invalidated by a reading correction."""
        if self._db is None:
            key = f"{session_id}|{plant_id}"
            return tuple(self._invalidated_receipts.get(key, ()))

        invalidated: list[str] = []
        with self._db.immediate_transaction() as conn:
            rows = conn.execute(
                "SELECT receipt_id, payload_json FROM water_evidence_ledger "
                "WHERE session_id = ? AND plant_id = ? ORDER BY rowid ASC",
                (session_id, plant_id),
            ).fetchall()
            for row in rows:
                receipt_id = str(row["receipt_id"])
                payload = json.loads(str(row["payload_json"]))
                if payload.get("status") == "SUPERSEDED":
                    continue
                if not self._payload_uses_metric(payload, metric):
                    continue
                payload["status"] = "SUPERSEDED"
                payload["superseded_by_metric"] = metric
                conn.execute(
                    "UPDATE water_evidence_ledger SET status = ?, payload_json = ? WHERE receipt_id = ?",
                    ("SUPERSEDED", json.dumps(payload, ensure_ascii=False, sort_keys=True), receipt_id),
                )
                invalidated.append(receipt_id)
        return tuple(invalidated)

    @staticmethod
    def _payload_uses_metric(payload: dict, metric: str) -> bool:
        """Check whether a receipt payload was grounded in the corrected metric."""
        readings = payload.get("measured_readings", [])
        return any(str(item.get("metric")) == metric for item in readings)

    def list_active_readings(self, session_id: str, plant_id: str) -> list[LabReadingRecord]:
        """Return the current ACTIVE reading per metric for a session."""
        if self._db is not None:
            with self._db.read_connection() as conn:
                return fetch_active_readings_conn(conn, session_id, plant_id)
        return [
            r
            for r in reversed(self._memory)
            if r.session_id == session_id and r.plant_id == plant_id and r.status == READING_STATUS_ACTIVE
        ]

    def active_metric_readings(self, session_id: str, plant_id: str) -> tuple[MetricReading, ...]:
        """Project active readings onto condition-guard value objects."""
        return tuple(record.to_metric_reading() for record in self.list_active_readings(session_id, plant_id))

    def list_history(self, session_id: str, plant_id: str) -> list[LabReadingRecord]:
        """Return the full reading lifecycle including superseded corrections."""
        if self._db is not None:
            with self._db.read_connection() as conn:
                return fetch_reading_history_conn(conn, session_id, plant_id)
        return [r for r in self._memory if r.session_id == session_id and r.plant_id == plant_id]

    def record_many(
        self,
        session_id: str,
        plant_id: str,
        role_id: str,
        readings: Sequence[MetricReading],
        query_ts: str,
        is_correction: bool = False,
    ) -> list[ReadingCorrectionResult]:
        """Convenience batch wrapper for recording or correcting several metrics at once."""
        return [
            self.record_reading(session_id, plant_id, role_id, r, query_ts, is_correction=is_correction)
            for r in readings
        ]
