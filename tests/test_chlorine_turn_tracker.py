"""Unit tests for M1 chlorine_turn_tracker (including  byte-offset preservation)."""

from __future__ import annotations

import unittest

from water_plant_rag.chlorine_turn_tracker import ChlorineTurnTrackerService


class TestChlorineTurnTracker(unittest.TestCase):
    """Independent tests for M1 multi-turn coreference and byte-offset normalization."""

    def setUp(self) -> None:
        self.tracker = ChlorineTurnTrackerService()

    def test_fullwidth_and_subscript_byte_offsets(self) -> None:
        """full-width letters/digits and Unicode subscripts preserve exact UTF-8 byte offsets."""
        raw = "北郊加氯间测得 Ｃｌ₂ 为 ０．３６ ｍｇ／Ｌ，需补投 ＮａＣｌＯ。"
        norm = self.tracker.normalize_only(raw)
        raw_bytes = raw.encode("utf-8")

        self.assertIn("Cl2", norm.normalized_text)
        self.assertIn("NaClO", norm.normalized_text)
        self.assertIn("0.36 mg/L", norm.normalized_text)

        by_val = {e.canonical_value: e for e in norm.entities}
        self.assertIn("Cl2", by_val)
        self.assertIn("NaClO", by_val)
        self.assertIn("0.36 mg/L", by_val)

        for ent in norm.entities:
            sliced_chars = raw[ent.char_start:ent.char_end]
            sliced_bytes = raw_bytes[ent.byte_start:ent.byte_end].decode("utf-8")
            self.assertEqual(sliced_chars, ent.raw_fragment)
            self.assertEqual(sliced_bytes, ent.raw_fragment)
            self.assertGreater(ent.byte_end, ent.byte_start)

    def test_microgram_concentration_normalized_to_milligram(self) -> None:
        """μg/L (incl. full-width) measurements carry an mg/L normalized value with byte offsets."""
        raw = "北郊加氯间测得出厂水余氯 Ｃｌ₂ 为 ４００ ｕｇ／Ｌ，需复核 ＮａＣｌＯ。"
        norm = self.tracker.normalize_only(raw)
        raw_bytes = raw.encode("utf-8")
        measurements = [e for e in norm.entities if e.entity_type == "MEASUREMENT"]
        self.assertTrue(measurements)
        micro = next(e for e in measurements if "ug/L" in e.canonical_value)
        self.assertEqual(micro.normalized_value, "0.4 mg/L")
        # Byte offsets still map exactly back to the original full-width fragment.
        self.assertEqual(
            raw_bytes[micro.byte_start:micro.byte_end].decode("utf-8"),
            "４００ ｕｇ／Ｌ",
        )

        ascii_micro = self.tracker.normalize_only("余氯 360 μg/L")
        ascii_meas = next(e for e in ascii_micro.entities if e.entity_type == "MEASUREMENT")
        self.assertEqual(ascii_meas.normalized_value, "0.36 mg/L")

    def test_superscript_ion_formula_offsets(self) -> None:
        """superscript charge markers such as BrO₃⁻ and ClO₂⁻ map back cleanly."""
        raw = "主臭氧接触池检测到 ＢｒＯ₃⁻ 为 0.008 mg/L，备用厂测得 ＣｌＯ₂⁻ 正常。"
        norm = self.tracker.normalize_only(raw)
        raw_bytes = raw.encode("utf-8")
        vals = {e.canonical_value: e for e in norm.entities}

        self.assertIn("BrO3-", vals)
        self.assertIn("ClO2-", vals)
        self.assertEqual(
            raw_bytes[vals["BrO3-"].byte_start:vals["BrO3-"].byte_end].decode("utf-8"),
            "ＢｒＯ₃⁻",
        )
        self.assertEqual(
            raw_bytes[vals["ClO2-"].byte_start:vals["ClO2-"].byte_end].decode("utf-8"),
            "ＣｌＯ₂⁻",
        )

    def test_multi_turn_coreference_carries_zone_and_chemical(self) -> None:
        """Follow-up turn with pronoun inherits active zone and chemicals from prior turn."""
        t1 = self.tracker.resolve_turn(
            "S-101", "WP-NORTH", "臭氧-活性炭车间主臭氧 O₃ 接近溴酸盐预警线"
        )
        self.assertEqual(t1.inferred_zone_id, "Z-O3BAC")
        self.assertIn("O3", t1.chemicals)

        t2 = self.tracker.resolve_turn("S-101", "WP-NORTH", "它下调后出水浊度怎么控制？")
        self.assertEqual(t2.turn_index, 2)
        self.assertEqual(t2.inferred_zone_id, "Z-O3BAC")
        self.assertIn("O3", t2.chemicals)
        self.assertIn("它", t2.resolved_pronouns)
        self.assertIn("Z-O3BAC", t2.expanded_query)

    def test_session_isolation_across_sessions(self) -> None:
        """Distinct session_ids do not leak chemicals or zone memory between chemists."""
        self.tracker.resolve_turn("S-A", "WP-NORTH", "加氯消毒间 NaClO 泵异常")
        t_other = self.tracker.resolve_turn("S-B", "WP-EAST", "它需要反洗吗？")
        self.assertIsNone(t_other.inferred_zone_id)
        self.assertEqual(t_other.chemicals, ())

    def test_clear_session_resets_turn_history(self) -> None:
        """Clearing a session resets turn counter and stored context."""
        self.tracker.resolve_turn("S-CLR", "WP-NORTH", "沉淀池 PAC 投加不足")
        self.tracker.clear_session("S-CLR")
        fresh = self.tracker.resolve_turn("S-CLR", "WP-NORTH", "当前余氯 Cl2 偏低")
        self.assertEqual(fresh.turn_index, 1)
        self.assertEqual(fresh.inferred_zone_id, "Z-CHL")

    def test_empty_query_raises_value_error(self) -> None:
        """Blank or whitespace-only chemist utterance is rejected explicitly."""
        with self.assertRaises(ValueError):
            self.tracker.resolve_turn("S-ERR", "WP-NORTH", "   \t  ")


if __name__ == "__main__":
    unittest.main()
