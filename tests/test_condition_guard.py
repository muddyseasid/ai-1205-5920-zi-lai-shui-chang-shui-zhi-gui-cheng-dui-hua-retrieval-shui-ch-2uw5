"""Unit tests for M8 condition_guard (unit equivalence, strict boundaries, action/reference split)."""

from __future__ import annotations

import unittest

from water_plant_rag.condition_guard import (
    ConditionGuardService,
    canonicalize_query_measurements,
    canonicalize_unit,
    extract_measured_readings,
    normalize_reading,
)
from water_plant_rag.core import load_json_config
from water_plant_rag.turbidity_passage_finder import TurbidityPassageFinderService


class TestReadingNormalization(unittest.TestCase):
    """μg/L <-> mg/L canonical conversion and measurement extraction."""

    def test_microgram_to_milligram_equivalence(self) -> None:
        """400 μg/L and 0.40 mg/L normalize to the identical canonical reading."""
        micro = normalize_reading("余氯", 400.0, "μg/L")
        milli = normalize_reading("余氯", 0.40, "mg/L")
        self.assertEqual(micro.unit, "mg/L")
        self.assertEqual(milli.unit, "mg/L")
        self.assertAlmostEqual(micro.value, milli.value)
        self.assertAlmostEqual(micro.value, 0.4)
        self.assertEqual(micro.raw_value, 400.0)
        self.assertEqual(micro.raw_unit, "μg/L")

    def test_unit_spelling_variants_all_canonicalize(self) -> None:
        """Greek μ, micro-sign µ, ASCII u, and full-width ｕ prefixes all convert 1000:1."""
        for unit in ("μg/L", "µg/L", "ug/L", "ｕg/L"):
            canonical, factor = canonicalize_unit(unit)
            self.assertEqual(canonical, "mg/L")
            self.assertAlmostEqual(factor, 0.001)
        canonical, factor = canonicalize_unit("mg/L")
        self.assertEqual((canonical, factor), ("mg/L", 1.0))
        self.assertEqual(canonicalize_unit("NTU"), ("NTU", 1.0))

    def test_extract_measured_readings_ignores_threshold_mentions(self) -> None:
        """Values preceded by comparison markers are thresholds, not measured readings."""
        text = "出厂水游离余氯 Cl2 为 0.36 mg/L，阈值低于 0.40 mg/L，滤后浊度 0.34 NTU"
        readings = extract_measured_readings(text)
        metrics = {r.metric: r for r in readings}
        self.assertAlmostEqual(metrics["余氯"].value, 0.36)
        self.assertAlmostEqual(metrics["浊度"].value, 0.34)
        self.assertEqual(len(readings), 2)

    def test_canonical_query_rewrite_makes_units_equivalent(self) -> None:
        """Equivalent μg/L and mg/L queries rewrite to the same canonical retrieval text."""
        mg = canonicalize_query_measurements("余氯 Cl2 为 0.40 mg/L")
        ug = canonicalize_query_measurements("余氯 Cl2 为 400 μg/L")
        # mg/L is already canonical and stays untouched; μg/L is rewritten to the same value.
        self.assertIn("0.40 mg/L", mg)
        self.assertIn("0.4 mg/L", ug)
        self.assertNotIn("μg", ug)
        mg_readings = extract_measured_readings(mg)
        ug_readings = extract_measured_readings(ug)
        self.assertAlmostEqual(mg_readings[0].value, ug_readings[0].value)


class TestConditionGuard(unittest.TestCase):
    """Combined-condition gating, strict endpoints, and reference clause separation."""

    def setUp(self) -> None:
        self.sops = load_json_config("sample_data/water_plant_sops.json")["sops"]
        self.north_active = [s for s in self.sops if s["plant_id"] == "WP-NORTH" and s["status"] == "ACTIVE"]
        self.finder = TurbidityPassageFinderService()
        self.guard = ConditionGuardService()

    def _retrieve(self, query: str):
        return self.finder.retrieve(query, self.north_active, top_k=4)

    def test_combined_conditions_satisfied_allows_dosing(self) -> None:
        """Cl2 0.36 < 0.40 AND turbidity 0.34 > 0.30 promotes the NaClO dosing clause."""
        outcome = self._retrieve("出厂水游离余氯 Cl2 低于 0.40 mg/L 且滤后浊度超过 0.30 NTU 怎么调 NaClO")
        readings = (
            normalize_reading("余氯", 0.36, "mg/L"),
            normalize_reading("浊度", 0.34, "NTU"),
        )
        result = self.guard.evaluate(outcome, readings)
        self.assertTrue(result.evaluated)
        self.assertIn("P-NORTH-CHL-02-B", result.actionable_passage_ids)
        self.assertNotIn("P-NORTH-CHL-02-B", result.suppressed_dosing_passage_ids)

    def test_strict_lower_bound_equality_blocks_dosing(self) -> None:
        """Cl2 exactly 0.40 does not satisfy strict '< 0.40', so dosing must be suppressed."""
        outcome = self._retrieve("余氯 Cl2 怎么调 NaClO，浊度 0.34 NTU")
        readings = (
            normalize_reading("余氯", 0.40, "mg/L"),
            normalize_reading("浊度", 0.34, "NTU"),
        )
        result = self.guard.evaluate(outcome, readings)
        self.assertNotIn("P-NORTH-CHL-02-B", result.actionable_passage_ids)
        self.assertIn("P-NORTH-CHL-02-B", result.suppressed_dosing_passage_ids)
        verdict = result.verdict_by_passage()["P-NORTH-CHL-02-B"]
        self.assertEqual(verdict.reason_code, "COMBINED_CONDITION_NOT_MET")

    def test_strict_upper_bound_equality_blocks_dosing(self) -> None:
        """Turbidity exactly 0.30 does not satisfy strict '> 0.30', so dosing must be suppressed."""
        outcome = self._retrieve("余氯 Cl2 0.36 mg/L，滤后浊度怎么调 NaClO")
        readings = (
            normalize_reading("余氯", 0.36, "mg/L"),
            normalize_reading("浊度", 0.30, "NTU"),
        )
        result = self.guard.evaluate(outcome, readings)
        self.assertNotIn("P-NORTH-CHL-02-B", result.actionable_passage_ids)
        self.assertIn("P-NORTH-CHL-02-B", result.reference_passage_ids)

    def test_unmet_combined_conditions_never_recommend_dosing(self) -> None:
        """Neither condition met: the dosing clause is reference-only and never actionable."""
        outcome = self._retrieve("余氯 Cl2 和浊度都正常时怎么调 NaClO")
        readings = (
            normalize_reading("余氯", 0.50, "mg/L"),
            normalize_reading("浊度", 0.20, "NTU"),
        )
        result = self.guard.evaluate(outcome, readings)
        self.assertEqual(
            [pid for pid in result.actionable_passage_ids if pid == "P-NORTH-CHL-02-B"],
            [],
        )

    def test_target_range_and_calibration_clauses_are_reference_only(self) -> None:
        """Control targets and lab calibration clauses never enter the actionable sheet."""
        outcome = self._retrieve("余氯 Cl2 控制目标与浊度计 Formazin 校准要求")
        readings = (normalize_reading("余氯", 0.36, "mg/L"),)
        result = self.guard.evaluate(outcome, readings)
        for pid in ("P-NORTH-CHL-02-A", "P-NORTH-LAB-01-A", "P-NORTH-LAB-01-B"):
            if pid in result.verdict_by_passage():
                verdict = result.verdict_by_passage()[pid]
                self.assertEqual(verdict.clause_kind, "REFERENCE")
                self.assertFalse(verdict.actionable)

    def test_approaching_warning_line_band(self) -> None:
        """Bromate inside the 90% approach band triggers the ozone reduction; below it stays reference."""
        outcome = self._retrieve("主臭氧 O3 接触池溴酸盐 BrO3- 接近 0.008 mg/L 警戒线")
        below = self.guard.evaluate(outcome, (normalize_reading("溴酸盐", 0.005, "mg/L"),))
        inside = self.guard.evaluate(outcome, (normalize_reading("溴酸盐", 0.0075, "mg/L"),))
        self.assertNotIn("P-NORTH-O3-01-B", below.actionable_passage_ids)
        self.assertIn("P-NORTH-O3-01-B", inside.actionable_passage_ids)

    def test_missing_reading_marks_insufficient_evidence(self) -> None:
        """An action clause whose metric was not measured is withheld, not blindly recommended."""
        outcome = self._retrieve("溴酸盐 BrO3- 警戒线附近如何调整 O3")
        result = self.guard.evaluate(outcome, ())
        # No readings at all -> guard disabled, legacy passthrough.
        self.assertFalse(result.evaluated)
        result_with_other = self.guard.evaluate(
            outcome, (normalize_reading("余氯", 0.36, "mg/L"),)
        )
        if "P-NORTH-O3-01-B" in result_with_other.verdict_by_passage():
            verdict = result_with_other.verdict_by_passage()["P-NORTH-O3-01-B"]
            self.assertEqual(verdict.reason_code, "INSUFFICIENT_READINGS")
            self.assertFalse(verdict.actionable)

    def test_equivalent_units_produce_identical_guard_partition(self) -> None:
        """400 μg/L vs 0.40 mg/L readings yield the same actionable/reference partition."""
        outcome = self._retrieve("出厂水余氯 Cl2 与滤后浊度怎么调 NaClO")
        micro = self.guard.evaluate(
            outcome,
            (normalize_reading("余氯", 400.0, "μg/L"), normalize_reading("浊度", 0.34, "NTU")),
        )
        milli = self.guard.evaluate(
            outcome,
            (normalize_reading("余氯", 0.40, "mg/L"), normalize_reading("浊度", 0.34, "NTU")),
        )
        self.assertEqual(
            set(micro.actionable_passage_ids), set(milli.actionable_passage_ids)
        )
        self.assertEqual(
            set(micro.reference_passage_ids), set(milli.reference_passage_ids)
        )


if __name__ == "__main__":
    unittest.main()
