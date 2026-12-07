"""Unit tests for M6 water_sop_registry_db."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from water_plant_rag.core import OptimisticLockError, WaterWalDatabase, load_json_config
from water_plant_rag.plant_zone_acl_filter import PlantZoneAclFilterService
from water_plant_rag.sop_effective_timeline import SopEffectiveTimelineService, TimelineOverlapError
from water_plant_rag.water_rag_evidence import WaterRagEvidenceService
from water_plant_rag.water_sop_registry_db import SopNotFoundError, WaterSopRegistryService


class TestWaterSopRegistryDb(unittest.TestCase):
    """Independent tests for SQLite WAL optimistic-lock SOP lifecycle and config_hash broadcast."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "registry_test.db"
        self.db = WaterWalDatabase(db_path=self.db_path)
        policies = load_json_config("configs/water_plant_policies.json")["roles"]
        self.acl = PlantZoneAclFilterService(policies=policies)
        self.timeline = SopEffectiveTimelineService()
        self.evidence = WaterRagEvidenceService(db=self.db)
        self.registry = WaterSopRegistryService(
            db=self.db,
            acl_service=self.acl,
            timeline_service=self.timeline,
            evidence_service=self.evidence,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_wal_journal_mode_enabled(self) -> None:
        """SQLite database operates in WAL journal_mode."""
        self.assertEqual(self.db.get_journal_mode(), "wal")
        snap = self.registry.get_snapshot()
        self.assertGreaterEqual(snap.sop_count, 8)

    def test_optimistic_lock_conflict_on_stale_revision(self) -> None:
        """concurrent/stale expected_revision raises OptimisticLockError under BEGIN IMMEDIATE."""
        pub = self.registry.publish_revision(
            sop_id="SOP-WP-NORTH-CHL-02",
            expected_revision=1,
            operator_id="CHIEF_AUDITOR",
            change_summary="Revision 2 update",
        )
        self.assertEqual(pub.new_revision, 2)
        with self.assertRaises(OptimisticLockError):
            self.registry.publish_revision(
                sop_id="SOP-WP-NORTH-CHL-02",
                expected_revision=1,
                operator_id="CHIEF_AUDITOR",
                change_summary="Stale write attempt",
            )

    def test_config_hash_broadcast_across_three_modules(self) -> None:
        """publish_revision broadcasts updated config_hash to ACL, timeline, and evidence."""
        old_hash = self.registry.get_snapshot().config_hash
        res = self.registry.publish_revision(
            sop_id="SOP-WP-NORTH-LAB-01",
            expected_revision=1,
            operator_id="CHIEF_AUDITOR",
            change_summary="更新 DPD 校准频率",
        )
        self.assertNotEqual(res.new_config_hash, old_hash)
        self.assertEqual(set(res.broadcast_modules), {"plant_zone_acl_filter", "sop_effective_timeline", "water_rag_evidence"})
        self.assertEqual(self.acl.bound_config_hash, res.new_config_hash)
        self.assertEqual(self.timeline.bound_config_hash, res.new_config_hash)
        self.assertEqual(self.evidence.bound_config_hash, res.new_config_hash)

    def test_deprecate_and_rollback_maintain_monotonic_revisions(self) -> None:
        """ & deprecate sets status=DEPRECATED and rollback restores ACTIVE with new hash."""
        dep = self.registry.deprecate_sop(
            sop_id="SOP-WP-NORTH-FLOC-01",
            expected_revision=1,
            operator_id="CHIEF_AUDITOR",
            reason="汛期结束暂停高浊投加",
        )
        self.assertEqual(dep.status, "DEPRECATED")
        self.assertEqual(dep.new_revision, 2)

        rb = self.registry.rollback_sop(
            sop_id="SOP-WP-NORTH-FLOC-01",
            target_revision=1,
            expected_revision=2,
            operator_id="CHIEF_AUDITOR",
            reason="强降雨复发恢复规程",
        )
        self.assertEqual(rb.status, "ACTIVE")
        self.assertEqual(rb.new_revision, 3)
        self.assertEqual(self.acl.bound_config_hash, rb.new_config_hash)
        history = self.registry.get_revision_history("SOP-WP-NORTH-FLOC-01")
        self.assertEqual([h["revision"] for h in history], [1, 2, 3])

    def test_publish_overlap_with_active_sibling_rejected(self) -> None:
        """Activating CHL-01 with overlapping interval against CHL-02 is rolled back by overlap check."""
        with self.assertRaises(TimelineOverlapError):
            self.registry.publish_revision(
                sop_id="SOP-WP-NORTH-CHL-01",
                expected_revision=1,
                operator_id="CHIEF_AUDITOR",
                change_summary="尝试非法重激活旧版前加氯规程",
                new_valid_from="2026-05-01T00:00:00Z",
                new_valid_to="2026-09-01T00:00:00Z",
                status="ACTIVE",
            )

    def test_unknown_sop_raises_not_found(self) -> None:
        """Publishing or rolling back an unknown sop_id raises SopNotFoundError."""
        with self.assertRaises(SopNotFoundError):
            self.registry.publish_revision(
                sop_id="SOP-DOES-NOT-EXIST",
                expected_revision=1,
                operator_id="CHIEF_AUDITOR",
                change_summary="N/A",
            )


if __name__ == "__main__":
    unittest.main()
