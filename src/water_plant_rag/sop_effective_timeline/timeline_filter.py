"""Half-open interval [valid_from, valid_to) evaluation and overlap conflict validation."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .contracts import (
    HalfOpenTimeWindow,
    InvalidTimelineWindowError,
    TimelineExcludedRecord,
    TimelineOverlapError,
)


def parse_utc_timestamp(ts_value: str) -> datetime:
    """Parse an ISO-8601 timestamp string into a timezone-aware UTC datetime."""
    if not isinstance(ts_value, str) or not ts_value.strip():
        raise InvalidTimelineWindowError("Timestamp must be a non-empty ISO-8601 string")
    normalized = ts_value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise InvalidTimelineWindowError(f"Invalid ISO-8601 timestamp: {ts_value}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def build_half_open_window(sop: dict[str, Any]) -> HalfOpenTimeWindow:
    """Construct and validate half-open [valid_from, valid_to) window for an SOP."""
    sop_id = str(sop.get("sop_id", ""))
    plant_id = str(sop.get("plant_id", ""))
    process_code = str(sop.get("process_code", ""))
    valid_from = parse_utc_timestamp(str(sop.get("valid_from", "")))
    valid_to = parse_utc_timestamp(str(sop.get("valid_to", "")))
    if valid_from >= valid_to:
        raise InvalidTimelineWindowError(
            f"SOP {sop_id} has invalid half-open interval [{valid_from.isoformat()}, {valid_to.isoformat()})"
        )
    return HalfOpenTimeWindow(
        sop_id=sop_id,
        plant_id=plant_id,
        process_code=process_code,
        valid_from=valid_from,
        valid_to=valid_to,
    )


def validate_no_overlapping_windows(sops: list[dict[str, Any]]) -> int:
    """Detect overlapping [valid_from, valid_to) windows among ACTIVE SOPs per (plant_id, process_code)."""
    by_process: dict[tuple[str, str], list[HalfOpenTimeWindow]] = {}
    checked = 0
    for sop in sops:
        window = build_half_open_window(sop)
        if str(sop.get("status", "")).upper() != "ACTIVE":
            continue
        key = (window.plant_id, window.process_code)
        by_process.setdefault(key, []).append(window)
        checked += 1

    for (plant_id, process_code), windows in by_process.items():
        ordered = sorted(windows, key=lambda w: (w.valid_from, w.valid_to, w.sop_id))
        for idx in range(1, len(ordered)):
            prev = ordered[idx - 1]
            curr = ordered[idx]
            if curr.valid_from < prev.valid_to:
                overlap_end = min(prev.valid_to, curr.valid_to)
                raise TimelineOverlapError(
                    f"Overlapping active SOP windows for ({plant_id}, {process_code}): "
                    f"{prev.sop_id} [{prev.valid_from.isoformat()}, {prev.valid_to.isoformat()}) vs "
                    f"{curr.sop_id} [{curr.valid_from.isoformat()}, {curr.valid_to.isoformat()}); "
                    f"overlap=[{curr.valid_from.isoformat()}, {overlap_end.isoformat()})"
                )
    return checked


def evaluate_effective_sops(
    sops: list[dict[str, Any]],
    query_ts: str,
) -> tuple[list[dict[str, Any]], list[TimelineExcludedRecord], int]:
    """Validate non-overlap and filter SOPs effective at query_ts under [valid_from, valid_to)."""
    query_dt = parse_utc_timestamp(query_ts)
    checked = validate_no_overlapping_windows(sops)
    effective: list[dict[str, Any]] = []
    excluded: list[TimelineExcludedRecord] = []

    for sop in sops:
        sop_id = str(sop.get("sop_id", ""))
        status = str(sop.get("status", "")).upper()
        valid_from_str = str(sop.get("valid_from", ""))
        valid_to_str = str(sop.get("valid_to", ""))
        window = build_half_open_window(sop)

        if status != "ACTIVE":
            excluded.append(
                TimelineExcludedRecord(
                    sop_id=sop_id,
                    status=status,
                    valid_from=valid_from_str,
                    valid_to=valid_to_str,
                    reason_code="SOP_STATUS_INACTIVE",
                    reason_detail=f"规程 {sop_id} 状态为 {status}，已屏蔽引用",
                )
            )
            continue

        if query_dt < window.valid_from:
            excluded.append(
                TimelineExcludedRecord(
                    sop_id=sop_id,
                    status=status,
                    valid_from=valid_from_str,
                    valid_to=valid_to_str,
                    reason_code="NOT_YET_EFFECTIVE",
                    reason_detail=f"规程 {sop_id} 尚未生效（valid_from={valid_from_str} > {query_ts}）",
                )
            )
            continue

        if query_dt >= window.valid_to:
            excluded.append(
                TimelineExcludedRecord(
                    sop_id=sop_id,
                    status=status,
                    valid_from=valid_from_str,
                    valid_to=valid_to_str,
                    reason_code="EXPIRED_HALF_OPEN_BOUNDARY",
                    reason_detail=f"规程 {sop_id} 已届满失效（query_ts={query_ts} >= valid_to={valid_to_str}）",
                )
            )
            continue

        effective.append(dict(sop))

    return effective, excluded, checked
