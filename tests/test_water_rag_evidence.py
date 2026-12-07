"""Unit tests for M7 water_rag_evidence (including atomic export and  hash check)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from water_plant_rag.core import WaterWalDatabase, load_json_config
from water_plant_rag.plant_zone_acl_filter import PlantZoneAclFilterService
from water_plant_rag.quote_fidelity_auditor import QuoteFidelityAuditorService
from water_plant_rag.sop_effective_timeline import SopEffectiveTimelineService
from water_plant_rag.turbidity_passage_finder import TurbidityPassageFinderService
from water_plant_rag.water_rag_evidence import (
    EvidenceConfigHashMismatchError,
    WaterRagEvidenceService,
)


class TestWaterRagEvidence(unittest.TestCase):
    """Independent tests for provenance receipts, broadcast lineage, and atomic JSON export."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = WaterWalDatabase(db_path=Path(self._tmp.name) / "evd.db")
        policies = load_json_config("configs/water_plant_policies.json")["roles"]
        self.sops = load_json_config("sample_data/water_plant_sops.json")["sops"]
        self.acl = PlantZoneAclFilterService(policies=policies, initial_config_hash="evd-h1", version_seq=1)
        self.timeline = SopEffectiveTimelineService(initial_config_hash="evd-h1", version_seq=1)
        self.finder = TurbidityPassageFinderService()
        self.auditor = QuoteFidelityAuditorService()
        self.evidence = WaterRagEvidenceService(
            db=self.db, initial_config_hash="evd-h1", version_seq=1
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run_sample_chain(self, query: str) -> tuple[object, object, object]:
        acl_dec = self.acl.filter_sops("CHEMIST_NORTH_CHL", "WP-NORTH", self.sops)
        tl_res = self.timeline.filter_by_effective_time(
            list(acl_dec.allowed_sops), "2026-07-15T08:30:00Z"
        )
        ret = self.finder.retrieve(query, list(tl_res.effective_sops))
        audit = self.auditor.build_and_audit(acl_dec, tl_res, ret)
        return acl_dec, tl_res, (ret, audit)

    def test_record_disposal_receipt_persists_acl_and_timeline_proofs(self) -> None:
        """Recorded receipt captures ACL denials, timeline exclusions, and grounded sentences."""
        acl_dec, tl_res, (ret, audit) = self._run_sample_chain("游离余氯 Cl2 低于 0.40 mg/L 如何调 NaClO？")
        receipt = self.evidence.record_disposal_receipt(
            session_id="S-EVD-1",
            raw_query="游离余氯 Cl2 低于 0.40 mg/L 如何调 NaClO？",
            expanded_query="游离余氯 Cl2 低于 0.40 mg/L 如何调 NaClO？",
            acl_decision=acl_dec,
            timeline_result=tl_res,
            audit_report=audit,
            retrieval_status=ret.status,
        )
        self.assertEqual(receipt.status, "DISPOSAL_ISSUED")
        self.assertTrue(receipt.audit_passed)
        denied_ids = {d["sop_id"] for d in receipt.acl_denied_sops}
        self.assertIn("SOP-WP-EAST-MEM-01", denied_ids)
        excluded_ids = {e["sop_id"] for e in receipt.timeline_excluded_sops}
        self.assertIn("SOP-WP-NORTH-CHL-01", excluded_ids)

    def test_recent_receipts_persisted_in_sqlite_wal(self) -> None:
        """Receipts written through evidence journal are readable via SQLite ledger query."""
        acl_dec, tl_res, (ret, audit) = self._run_sample_chain("浊度计 Formazin 校准")
        self.evidence.record_disposal_receipt(
            session_id="S-EVD-2",
            raw_query="浊度计 Formazin 校准",
            expanded_query="浊度计 Formazin 校准",
            acl_decision=acl_dec,
            timeline_result=tl_res,
            audit_report=audit,
            retrieval_status=ret.status,
        )
        recent = self.evidence.list_recent(limit=5)
        self.assertEqual(len(recent), 1)
        self.assertEqual(recent[0]["session_id"], "S-EVD-2")

    def test_atomic_json_export_writes_valid_bundle_without_temp_leftovers(self) -> None:
        """Atomic export creates target JSON cleanly and removes temporary staging files."""
        self.evidence.bind_config_hash("evd-h2", version_seq=2, trigger_action="PUBLISH", sop_id="SOP-WP-NORTH-CHL-02")
        self.acl.bind_config_hash("evd-h2", version_seq=2)
        self.timeline.bind_config_hash("evd-h2", version_seq=2)
        acl_dec, tl_res, (ret, audit) = self._run_sample_chain("NaClO 后加氯稳控")
        self.evidence.record_disposal_receipt(
            session_id="S-EVD-3",
            raw_query="NaClO 后加氯稳控",
            expanded_query="NaClO 后加氯稳控",
            acl_decision=acl_dec,
            timeline_result=tl_res,
            audit_report=audit,
            retrieval_status=ret.status,
        )
        out_path = Path(self._tmp.name) / "exports" / "evidence.json"
        res = self.evidence.export_atomic_json(out_path)
        self.assertTrue(out_path.is_file())
        self.assertEqual(res.receipt_count, 1)
        self.assertEqual(res.broadcast_count, 1)
        leftovers = list(out_path.parent.glob("*.tmp"))
        self.assertEqual(leftovers, [])
        loaded = json.loads(out_path.read_text(encoding="utf-8"))
        self.assertEqual(loaded["active_config_hash"], "evd-h2")

    def test_evidence_rejects_stale_config_hash(self) -> None:
        """recording an ACL decision from an older config_hash raises mismatch error."""
        acl_dec, tl_res, (ret, audit) = self._run_sample_chain("Cl2 低于 0.40 mg/L")
        self.evidence.bind_config_hash("evd-h99", version_seq=99, trigger_action="PUBLISH", sop_id="SOP-WP-NORTH-CHL-02")
        with self.assertRaises(EvidenceConfigHashMismatchError):
            self.evidence.record_disposal_receipt(
                session_id="S-STALE",
                raw_query="Cl2 低于 0.40 mg/L",
                expanded_query="Cl2 低于 0.40 mg/L",
                acl_decision=acl_dec,
                timeline_result=tl_res,
                audit_report=audit,
                retrieval_status=ret.status,
            )

    def test_broadcast_event_lineage_recorded(self) -> None:
        """bind_config_hash appends ordered broadcast lineage events."""
        ev1 = self.evidence.bind_config_hash("h-2", 2, trigger_action="PUBLISH", sop_id="SOP-A")
        ev2 = self.evidence.bind_config_hash("h-3", 3, trigger_action="ROLLBACK", sop_id="SOP-A")
        events = self.evidence.list_broadcast_events()
        self.assertEqual(len(events), 2)
        self.assertEqual(ev1.old_config_hash, "evd-h1")
        self.assertEqual(ev2.new_config_hash, "h-3")

    def test_ood_receipt_status_preserved_when_retrieval_rejected(self) -> None:
        """OOD retrieval result is persisted with status=OOD_REJECTED and zero disposal sentences."""
        acl_dec, tl_res, (ret, audit) = self._run_sample_chain("查询明天北京飞上海机票价格与股票推荐")
        receipt = self.evidence.record_disposal_receipt(
            session_id="S-OOD",
            raw_query="查询明天北京飞上海机票价格与股票推荐",
            expanded_query="查询明天北京飞上海机票价格与股票推荐",
            acl_decision=acl_dec,
            timeline_result=tl_res,
            audit_report=audit,
            retrieval_status=ret.status,
        )
        self.assertEqual(receipt.status, "OOD_REJECTED")
        self.assertEqual(receipt.disposal_sentences, ())


if __name__ == "__main__":
    unittest.main()
