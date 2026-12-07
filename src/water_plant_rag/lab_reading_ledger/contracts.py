"""Data contracts for M9 lab_reading_ledger.

The ledger keeps every reported lab measurement with a lifecycle status. When the lab
corrects a reading, the previous reading for the same (session, plant, metric) is moved to
SUPERSEDED and every disposal receipt derived from it is invalidated, forcing retrieval and
the disposal sheet to be recomputed together.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from ..condition_guard.contracts import MetricReading

READING_STATUS_ACTIVE = "ACTIVE"
READING_STATUS_SUPERSEDED = "SUPERSEDED"


class ReadingValidationError(ValueError):
    """Raised when a submitted reading/correction is malformed or references unknown metrics."""


@dataclass(frozen=True)
class LabReadingRecord:
    """One persisted lab measurement with lifecycle lineage."""

    reading_id: str
    session_id: str
    plant_id: str
    role_id: str
    metric: str
    value: float
    unit: str
    raw_value: float
    raw_unit: str
    source: str
    status: str
    supersedes_reading_id: str
    recorded_at: str
    query_ts: str

    def to_metric_reading(self) -> MetricReading:
        """Project the persisted row onto the condition-guard MetricReading value object."""
        return MetricReading(
            metric=self.metric,
            value=self.value,
            unit=self.unit,
            raw_value=self.raw_value,
            raw_unit=self.raw_unit,
            source=self.source,
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a JSON-compatible dictionary."""
        return asdict(self)


@dataclass(frozen=True)
class ReadingCorrectionResult:
    """Outcome of applying a lab correction: new reading, invalidated readings and receipts."""

    new_reading: LabReadingRecord
    superseded_reading_ids: tuple[str, ...]
    invalidated_receipt_ids: tuple[str, ...]
    active_readings: tuple[LabReadingRecord, ...]

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a JSON-compatible dictionary."""
        return {
            "new_reading": self.new_reading.to_dict(),
            "superseded_reading_ids": list(self.superseded_reading_ids),
            "invalidated_receipt_ids": list(self.invalidated_receipt_ids),
            "active_readings": [r.to_dict() for r in self.active_readings],
        }
