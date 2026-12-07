"""Unit tests for M3 sop_effective_timeline."""

from __future__ import annotations

import unittest

from water_plant_rag.core import load_json_config
from water_plant_rag.sop_effective_timeline import (
    InvalidTimelineWindowError,
    SopEffectiveTimelineService,
    TimelineConfigHashMismatchError,
    TimelineOverlapError,
)


class TestSopEffectiveTimeline(unittest.TestCase):
    """Independent tests for half-open [valid_from, valid_to) filtering and overlap detection."""

    def setUp(self) -> None:
        self.sops = load_json_config("sample_data/water_plant_sops.json")["sops"]
        self.timeline = SopEffectiveTimelineService(initial_config_hash="tl-hash-1", version_seq=1)

    def test_half_open_boundary_excludes_valid_to_and_includes_valid_from(self) -> None:
        """exactly at 2026-06-01T00:00:00Z, CHL-02 is active and CHL-01 is excluded."""
        res = self.timeline.filter_by_effective_time(self.sops, "2026-06-01T00:00:00Z")
        eff_ids = set(res.effective_sop_ids())
        self.assertIn("SOP-WP-NORTH-CHL-02", eff_ids)
        self.assertNotIn("SOP-WP-NORTH-CHL-01", eff_ids)

    def test_exact_valid_to_boundary_on_active_sop_is_expired(self) -> None:
        """querying at exact valid_to of an ACTIVE SOP excludes it under [from, to)."""
        active_sample = [
            {
                "sop_id": "SOP-TEST-EDGE",
                "plant_id": "WP-NORTH",
                "zone_id": "Z-CHL",
                "process_code": "EDGE_PROC",
                "status": "ACTIVE",
                "valid_from": "2026-01-01T00:00:00Z",
                "valid_to": "2026-06-01T00:00:00Z",
            }
        ]
        at_start = self.timeline.filter_by_effective_time(active_sample, "2026-01-01T00:00:00Z")
        self.assertEqual(at_start.effective_sop_ids(), ("SOP-TEST-EDGE",))

        at_end = self.timeline.filter_by_effective_time(active_sample, "2026-06-01T00:00:00Z")
        self.assertEqual(at_end.effective_sop_ids(), ())
        self.assertEqual(at_end.excluded_records[0].reason_code, "EXPIRED_HALF_OPEN_BOUNDARY")

    def test_overlapping_active_windows_rejected(self) -> None:
        """two ACTIVE SOPs for the same (plant_id, process_code) with overlap raise error."""
        overlapping = [
            {
                "sop_id": "SOP-OV-1",
                "plant_id": "WP-NORTH",
                "zone_id": "Z-CHL",
                "process_code": "CHL_POST_DOSING",
                "status": "ACTIVE",
                "valid_from": "2026-01-01T00:00:00Z",
                "valid_to": "2026-08-01T00:00:00Z",
            },
            {
                "sop_id": "SOP-OV-2",
                "plant_id": "WP-NORTH",
                "zone_id": "Z-CHL",
                "process_code": "CHL_POST_DOSING",
                "status": "ACTIVE",
                "valid_from": "2026-07-01T00:00:00Z",
                "valid_to": "2026-12-31T00:00:00Z",
            },
        ]
        with self.assertRaises(TimelineOverlapError):
            self.timeline.filter_by_effective_time(overlapping, "2026-07-15T00:00:00Z")

    def test_adjacent_half_open_windows_allowed(self) -> None:
        """contiguous [t0, t1) and [t1, t2) active windows do not overlap."""
        adjacent = [
            {
                "sop_id": "SOP-ADJ-1",
                "plant_id": "WP-NORTH",
                "zone_id": "Z-CHL",
                "process_code": "CHL_POST_DOSING",
                "status": "ACTIVE",
                "valid_from": "2026-01-01T00:00:00Z",
                "valid_to": "2026-06-01T00:00:00Z",
            },
            {
                "sop_id": "SOP-ADJ-2",
                "plant_id": "WP-NORTH",
                "zone_id": "Z-CHL",
                "process_code": "CHL_POST_DOSING",
                "status": "ACTIVE",
                "valid_from": "2026-06-01T00:00:00Z",
                "valid_to": "2027-01-01T00:00:00Z",
            },
        ]
        res = self.timeline.filter_by_effective_time(adjacent, "2026-06-01T00:00:00Z")
        self.assertEqual(res.effective_sop_ids(), ("SOP-ADJ-2",))

    def test_inverted_window_raises_invalid_timeline_error(self) -> None:
        """Window with valid_from >= valid_to raises InvalidTimelineWindowError."""
        bad = [
            {
                "sop_id": "SOP-BAD-WIN",
                "plant_id": "WP-NORTH",
                "zone_id": "Z-CHL",
                "process_code": "BAD",
                "status": "ACTIVE",
                "valid_from": "2026-06-01T00:00:00Z",
                "valid_to": "2026-06-01T00:00:00Z",
            }
        ]
        with self.assertRaises(InvalidTimelineWindowError):
            self.timeline.filter_by_effective_time(bad, "2026-06-01T00:00:00Z")

    def test_timeline_config_hash_mismatch(self) -> None:
        """timeline rejects stale expected_config_hash after bind_config_hash update."""
        self.timeline.bind_config_hash("tl-hash-2", version_seq=2)
        with self.assertRaises(TimelineConfigHashMismatchError):
            self.timeline.filter_by_effective_time(
                self.sops, "2026-07-01T00:00:00Z", expected_config_hash="tl-hash-1"
            )


if __name__ == "__main__":
    unittest.main()
