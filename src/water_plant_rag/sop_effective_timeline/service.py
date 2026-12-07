"""Service facade for M3 sop_effective_timeline with config_hash binding."""

from __future__ import annotations

from typing import Any

from .contracts import (
    HalfOpenTimeWindow,
    TimelineConfigHashMismatchError,
    TimelineFilterResult,
)
from .timeline_filter import (
    build_half_open_window,
    evaluate_effective_sops,
    validate_no_overlapping_windows,
)


class SopEffectiveTimelineService:
    """Filters SOPs by half-open effective time windows and validates active overlap constraints."""

    def __init__(
        self,
        initial_config_hash: str = "bootstrap-unversioned",
        version_seq: int = 0,
    ) -> None:
        self._bound_config_hash = initial_config_hash
        self._version_seq = version_seq
        self._window_cache: dict[str, HalfOpenTimeWindow] = {}

    @property
    def bound_config_hash(self) -> str:
        """Return currently bound SOP library config_hash."""
        return self._bound_config_hash

    @property
    def version_seq(self) -> int:
        """Return broadcast sequence number associated with bound config_hash."""
        return self._version_seq

    def bind_config_hash(self, new_config_hash: str, version_seq: int) -> None:
        """Bind updated config_hash from registry and clear cached parsed time windows."""
        if new_config_hash != self._bound_config_hash or version_seq != self._version_seq:
            self._bound_config_hash = new_config_hash
            self._version_seq = version_seq
            self._window_cache.clear()

    def validate_candidate_schedule(self, sops: list[dict[str, Any]]) -> int:
        """Validate that all candidate SOPs have well-formed and non-overlapping active intervals."""
        for sop in sops:
            sop_id = str(sop.get("sop_id", ""))
            self._window_cache[sop_id] = build_half_open_window(sop)
        return validate_no_overlapping_windows(sops)

    def filter_by_effective_time(
        self,
        sops: list[dict[str, Any]],
        query_ts: str,
        expected_config_hash: str | None = None,
    ) -> TimelineFilterResult:
        """Filter SOPs active at query_ts under [valid_from, valid_to) and verify config_hash."""
        if expected_config_hash is not None and expected_config_hash != self._bound_config_hash:
            raise TimelineConfigHashMismatchError(
                f"Timeline config_hash mismatch: expected={expected_config_hash}, active={self._bound_config_hash}"
            )
        effective, excluded, checked = evaluate_effective_sops(sops, query_ts)
        return TimelineFilterResult(
            query_ts=query_ts,
            config_hash=self._bound_config_hash,
            version_seq=self._version_seq,
            effective_sops=tuple(effective),
            excluded_records=tuple(excluded),
            overlap_checked_count=checked,
        )
