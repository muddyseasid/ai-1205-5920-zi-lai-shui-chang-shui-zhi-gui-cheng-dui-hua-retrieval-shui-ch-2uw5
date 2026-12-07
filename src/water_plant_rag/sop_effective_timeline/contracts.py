"""Data contracts for M3 sop_effective_timeline."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any


class InvalidTimelineWindowError(ValueError):
    """Raised when an SOP effective interval [valid_from, valid_to) is malformed or empty."""


class TimelineOverlapError(ValueError):
    """Raised when two active SOPs for the same plant and process overlap in time."""


class TimelineConfigHashMismatchError(RuntimeError):
    """Raised when caller config_hash disagrees with bound SOP registry config_hash."""


@dataclass(frozen=True)
class HalfOpenTimeWindow:
    """Validated half-open effective time window [valid_from, valid_to)."""

    sop_id: str
    plant_id: str
    process_code: str
    valid_from: datetime
    valid_to: datetime

    def contains(self, instant: datetime) -> bool:
        """Check half-open membership: valid_from <= instant < valid_to."""
        return self.valid_from <= instant < self.valid_to


@dataclass(frozen=True)
class TimelineExcludedRecord:
    """Audit detail for an SOP masked out due to status or effective interval."""

    sop_id: str
    status: str
    valid_from: str
    valid_to: str
    reason_code: str
    reason_detail: str


@dataclass(frozen=True)
class TimelineFilterResult:
    """Result of half-open timeline filtering and conflict validation."""

    query_ts: str
    config_hash: str
    version_seq: int
    effective_sops: tuple[dict[str, Any], ...]
    excluded_records: tuple[TimelineExcludedRecord, ...]
    overlap_checked_count: int

    def effective_sop_ids(self) -> tuple[str, ...]:
        """Return tuple of effective SOP identifiers."""
        return tuple(str(item["sop_id"]) for item in self.effective_sops)
