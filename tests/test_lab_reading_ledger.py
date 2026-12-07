"""Unit tests for M9 lab_reading_ledger and correction-driven disposal invalidation."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from water_plant_rag.cli import WaterPlantRagPipeline
from water_plant_rag.core import WaterWalDatabase, load_json_config
from water_plant_rag.lab_reading_ledger import (
    LabReadingLedgerService,
    ReadingValidationError,
    READING_STATUS_ACTIVE,
    READING_STATUS_SUPERSEDED,
)
from water_plant_rag.condition_guard import normalize_reading


class TestLabReadingLedger(unittest.TestCase):
    """Reading lifecycle, supersession, and invalidation bookkeeping."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db = WaterWalDatabase(db_path=Path(self._tmp.name) / "reading.db")
        self.ledger = LabReadingLedgerService(db=self.db)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _cl(self, value: float, unit: str, metric: str = "余氯"):
        return normalize_reading(metric, value, unit)

    def test_record_and_correct_supersedes_prior_reading(self) -> None:
        """A correction marks the prior metric reading SUPERSEDED and keeps the new one ACTIVE."""
        first = self.ledger.record_reading(
            "S-1", "WP-NORTH", "CHEMIST_NORTH_CHL", self._cl(0.34, "mg/L"), "2026-07-15T08:30:00Z"
        )
        self.assertEqual(first.new_reading.status, READING_STATUS_ACTIVE)

        correction = self.ledger.record_reading(
            "S-1", "WP-NORTH", "CHEMIST_NORTH_CHL",
            self._cl(0.25, "mg/L"), "2026-07-15T09:00:00Z", is_correction=True,
        )
        self.assertEqual(correction.superseded_reading_ids, (first.new_reading.reading_id,))
        history = self.ledger.list_history("S-1", "WP-NORTH")
        statuses = {h.reading_id: h.status for h in history}
        self.assertEqual(statuses[first.new_reading.reading_id], READING_STATUS_SUPERSEDED)
        self.assertEqual(statuses[correction.new_reading.reading_id], READING_STATUS_ACTIVE)

    def test_microgram_correction_canonicalizes_to_milligram(self) -> None:
        """A correction reported in μg/L is stored canonically in mg/L."""
        result = self.ledger.record_reading(
            "S-2", "WP-NORTH", "CHEMIST_NORTH_CHL", self._cl(400.0, "μg/L"),
            "2026-07-15T08:30:00Z", is_correction=True,
        )
        self.assertEqual(result.new_reading.unit, "mg/L")
        self.assertAlmostEqual(result.new_reading.value, 0.4)
        self.assertEqual(result.new_reading.raw_unit, "μg/L")

    def test_active_readings_one_per_metric(self) -> None:
        """Only the latest ACTIVE reading per metric is exposed for condition evaluation."""
        self.ledger.record_reading("S-3", "WP-NORTH", "R", self._cl(0.36, "mg/L"), "t1")
        self.ledger.record_reading("S-3", "WP-NORTH", "R",
                                   normalize_reading("浊度", 0.34, "NTU"), "t1")
        self.ledger.record_reading("S-3", "WP-NORTH", "R", self._cl(0.42, "mg/L"),
                                   "t2", is_correction=True)
        active = {r.metric: r for r in self.ledger.list_active_readings("S-3", "WP-NORTH")}
        self.assertAlmostEqual(active["余氯"].value, 0.42)
        self.assertAlmostEqual(active["浊度"].value, 0.34)

    def test_blank_identifier_raises(self) -> None:
        """Malformed correction input is rejected explicitly."""
        with self.assertRaises(ReadingValidationError):
            self.ledger.record_reading("", "WP-NORTH", "R", self._cl(0.3, "mg/L"), "t1")


class TestCorrectionRecomputePipeline(unittest.TestCase):
    """End-to-end: corrected reading invalidates old advice and recomputes retrieval+sheet."""

    def test_correction_invalidates_receipt_and_recomputes_sheet(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            pipe = WaterPlantRagPipeline(db_path=Path(tmpdir) / "e2e_corr.db")
            first = pipe.ask(
                role_id="CHEMIST_NORTH_CHL",
                plant_id="WP-NORTH",
                raw_query="出厂水游离余氯 Cl2 为 0.36 mg/L，滤后浊度 0.34 NTU，怎么调 NaClO？",
                query_ts="2026-07-15T08:30:00Z",
                session_id="S-CORR-E2E",
            )
            self.assertIn("P-NORTH-CHL-02-B",
                          [s["cited_passage_id"] for s in first["disposal_sheet"]["sentences"]])

            corrected = pipe.correct_reading(
                role_id="CHEMIST_NORTH_CHL",
                plant_id="WP-NORTH",
                session_id="S-CORR-E2E",
                query_ts="2026-07-15T09:00:00Z",
                corrected_readings=[{"metric": "浊度", "value": 0.25, "unit": "NTU"}],
            )
            # Old receipt invalidated; new recomputed sheet must not recommend dosing.
            self.assertIn(first["receipt_id"], corrected["correction"]["invalidated_receipt_ids"])
            self.assertEqual(
                [s["cited_passage_id"] for s in corrected["disposal_sheet"]["sentences"]],
                [],
            )
            self.assertIn("P-NORTH-CHL-02-B",
                          [s["cited_passage_id"] for s in corrected["disposal_sheet"]["reference_sentences"]])

            ledger_rows = pipe.evidence_journal.list_recent(limit=10)
            by_id = {row["receipt_id"]: row["status"] for row in ledger_rows}
            self.assertEqual(by_id[first["receipt_id"]], "SUPERSEDED")
            self.assertEqual(by_id[corrected["recomputed_receipt_id"]], "DISPOSAL_ISSUED")

    def test_equivalent_unit_queries_return_same_clauses(self) -> None:
        """μg/L and mg/L reporting of equivalent values retrieve and recommend identically."""
        with tempfile.TemporaryDirectory() as tmpdir:
            pipe = WaterPlantRagPipeline(db_path=Path(tmpdir) / "unit_e2e.db")
            common = dict(role_id="CHEMIST_NORTH_CHL", plant_id="WP-NORTH",
                          query_ts="2026-07-15T08:30:00Z")
            r_mg = pipe.ask(raw_query="出厂水游离余氯 Cl2 为 0.36 mg/L，滤后浊度 0.34 NTU，怎么调 NaClO？",
                            session_id="S-UNIT-MG", **common)
            r_ug = pipe.ask(raw_query="出厂水游离余氯 Cl2 为 360 μg/L，滤后浊度 0.34 NTU，怎么调 NaClO？",
                            session_id="S-UNIT-UG", **common)
            mg_hits = sorted(p["passage_id"] for p in r_mg["condition_guard"]["verdicts"])
            ug_hits = sorted(p["passage_id"] for p in r_ug["condition_guard"]["verdicts"])
            self.assertEqual(mg_hits, ug_hits)
            self.assertEqual(
                [s["cited_passage_id"] for s in r_mg["disposal_sheet"]["sentences"]],
                [s["cited_passage_id"] for s in r_ug["disposal_sheet"]["sentences"]],
            )
            mg_values = {r["metric"]: r["value"] for r in r_mg["measured_readings"]}
            ug_values = {r["metric"]: r["value"] for r in r_ug["measured_readings"]}
            self.assertEqual(mg_values, ug_values)


if __name__ == "__main__":
    unittest.main()
