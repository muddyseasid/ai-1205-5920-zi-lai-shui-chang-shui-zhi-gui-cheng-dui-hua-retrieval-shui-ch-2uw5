"""Unit tests for M2 plant_zone_acl_filter (including  config_hash binding)."""

from __future__ import annotations

import unittest

from water_plant_rag.core import load_json_config
from water_plant_rag.plant_zone_acl_filter import (
    AclConfigHashMismatchError,
    PlantZoneAclFilterService,
)


class TestPlantZoneAclFilter(unittest.TestCase):
    """Independent tests for plant/zone ACL pruning and config_hash cache invalidation."""

    def setUp(self) -> None:
        policies = load_json_config("configs/water_plant_policies.json")["roles"]
        self.sops = load_json_config("sample_data/water_plant_sops.json")["sops"]
        self.acl = PlantZoneAclFilterService(
            policies=policies,
            initial_config_hash="hash-v1",
            version_seq=1,
        )

    def test_cross_plant_sops_isolated_for_north_chemist(self) -> None:
        """North plant chemist cannot retrieve East or South plant SOPs."""
        decision = self.acl.filter_sops("CHEMIST_NORTH_CHL", "WP-NORTH", self.sops)
        allowed = set(decision.allowed_sop_ids())
        self.assertNotIn("SOP-WP-EAST-MEM-01", allowed)
        self.assertNotIn("SOP-WP-EAST-CHL-01", allowed)
        self.assertNotIn("SOP-WP-SOUTH-EMERG-01", allowed)
        self.assertIn("SOP-WP-NORTH-CHL-02", allowed)

    def test_zone_restriction_blocks_o3bac_for_chlorine_operator(self) -> None:
        """Chlorine-room operator lacks Z-O3BAC and Z-FLOC zone permissions."""
        decision = self.acl.filter_sops("CHEMIST_NORTH_CHL", "WP-NORTH", self.sops)
        allowed = set(decision.allowed_sop_ids())
        self.assertNotIn("SOP-WP-NORTH-O3BAC-01", allowed)
        self.assertNotIn("SOP-WP-NORTH-FLOC-01", allowed)
        denied_codes = {d.sop_id: d.reason_code for d in decision.denied_records}
        self.assertEqual(denied_codes["SOP-WP-NORTH-O3BAC-01"], "ZONE_ACL_DENIED")

    def test_senior_chemist_accesses_all_north_zones(self) -> None:
        """Senior chemist at WP-NORTH can access Z-O3BAC, Z-FLOC, Z-CHL, and Z-LAB."""
        decision = self.acl.filter_sops("CHEMIST_NORTH_FULL", "WP-NORTH", self.sops)
        allowed = set(decision.allowed_sop_ids())
        self.assertIn("SOP-WP-NORTH-O3BAC-01", allowed)
        self.assertIn("SOP-WP-NORTH-FLOC-01", allowed)
        self.assertIn("SOP-WP-NORTH-CHL-02", allowed)

    def test_requested_cross_plant_scope_denied_completely(self) -> None:
        """North chemist requesting WP-EAST directly receives zero allowed SOPs."""
        decision = self.acl.filter_sops("CHEMIST_NORTH_FULL", "WP-EAST", self.sops)
        self.assertEqual(decision.allowed_sops, ())
        self.assertTrue(all(d.reason_code == "PLANT_ROLE_FORBIDDEN" for d in decision.denied_records))

    def test_unknown_role_denied_safely(self) -> None:
        """Unregistered role_id returns empty allowed set with UNKNOWN_ROLE audit records."""
        decision = self.acl.filter_sops("UNKNOWN_VISITOR", "WP-NORTH", self.sops)
        self.assertEqual(decision.allowed_sops, ())
        self.assertEqual(len(decision.denied_records), len(self.sops))
        self.assertEqual(decision.denied_records[0].reason_code, "UNKNOWN_ROLE")

    def test_config_hash_mismatch_and_cache_invalidation(self) -> None:
        """stale config_hash raises mismatch and bind_config_hash invalidates cache."""
        first = self.acl.filter_sops("CHEMIST_NORTH_CHL", "WP-NORTH", self.sops, expected_config_hash="hash-v1")
        second = self.acl.filter_sops("CHEMIST_NORTH_CHL", "WP-NORTH", self.sops, expected_config_hash="hash-v1")
        self.assertFalse(first.cache_hit)
        self.assertTrue(second.cache_hit)

        self.acl.bind_config_hash("hash-v2", version_seq=2)
        with self.assertRaises(AclConfigHashMismatchError):
            self.acl.filter_sops("CHEMIST_NORTH_CHL", "WP-NORTH", self.sops, expected_config_hash="hash-v1")

        refreshed = self.acl.filter_sops("CHEMIST_NORTH_CHL", "WP-NORTH", self.sops, expected_config_hash="hash-v2")
        self.assertFalse(refreshed.cache_hit)
        self.assertEqual(refreshed.config_hash, "hash-v2")


if __name__ == "__main__":
    unittest.main()
