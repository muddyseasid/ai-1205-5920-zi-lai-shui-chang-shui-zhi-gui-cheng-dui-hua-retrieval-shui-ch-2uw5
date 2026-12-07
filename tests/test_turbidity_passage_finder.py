"""Unit tests for M4 turbidity_passage_finder."""

from __future__ import annotations

import math
import unittest

from water_plant_rag.core import load_json_config
from water_plant_rag.turbidity_passage_finder import TurbidityPassageFinderService


class TestTurbidityPassageFinder(unittest.TestCase):
    """Independent tests for hybrid retrieval, max-shift Softmax, empty safety, and OOD guard."""

    def setUp(self) -> None:
        all_sops = load_json_config("sample_data/water_plant_sops.json")["sops"]
        self.active_north_sops = [
            s for s in all_sops if s["plant_id"] == "WP-NORTH" and s["status"] == "ACTIVE"
        ]
        self.finder = TurbidityPassageFinderService()

    def test_hybrid_retrieval_ranks_chlorine_turbidity_passage_first(self) -> None:
        """Query on Cl2 drop and turbidity > 0.30 NTU ranks P-NORTH-CHL-02-B at top."""
        outcome = self.finder.retrieve(
            "出厂水游离余氯 Cl2 低于 0.40 mg/L 且滤后浊度超过 0.30 NTU 如何上调 NaClO 隔膜泵？",
            self.active_north_sops,
            top_k=3,
        )
        self.assertEqual(outcome.status, "OK")
        self.assertFalse(outcome.is_ood)
        self.assertGreaterEqual(len(outcome.passages), 1)
        self.assertEqual(outcome.passages[0].passage.passage_id, "P-NORTH-CHL-02-B")
        self.assertGreater(outcome.passages[0].softmax_prob, 0.0)

    def test_max_shift_softmax_numerical_stability(self) -> None:
        """extreme positive and extreme negative logits produce finite normalized probs."""
        huge = self.finder.compute_softmax([1000.0, 999.0, 998.0])
        self.assertEqual(len(huge), 3)
        self.assertTrue(all(math.isfinite(p) for p in huge))
        self.assertAlmostEqual(sum(huge), 1.0, places=6)

        tiny = self.finder.compute_softmax([-1000.0, -1001.0, -1002.0])
        self.assertEqual(len(tiny), 3)
        self.assertTrue(all(math.isfinite(p) for p in tiny))
        self.assertAlmostEqual(sum(tiny), 1.0, places=6)
        self.assertEqual(self.finder.compute_softmax([]), [])

    def test_empty_candidate_pool_safe_return(self) -> None:
        """empty candidate SOP list returns EMPTY_CANDIDATES without division/max errors."""
        outcome = self.finder.retrieve("Cl2 余氯低怎么调节 NaClO？", [], top_k=3)
        self.assertEqual(outcome.status, "EMPTY_CANDIDATES")
        self.assertEqual(outcome.candidate_count, 0)
        self.assertEqual(outcome.passages, ())
        self.assertFalse(outcome.is_ood)

    def test_ood_non_water_query_rejected_by_free_energy(self) -> None:
        """non-water-plant flight/stock query is rejected with OOD_REJECTED."""
        outcome = self.finder.retrieve(
            "请帮我查询明天北京飞上海的机票折扣并推荐几只高股息科技股票",
            self.active_north_sops,
            top_k=3,
        )
        self.assertEqual(outcome.status, "OOD_REJECTED")
        self.assertTrue(outcome.is_ood)
        self.assertEqual(outcome.passages, ())
        self.assertGreater(outcome.calibrated_free_energy, self.finder.ood_energy_threshold)

    def test_in_domain_query_with_zero_hits_returns_no_match(self) -> None:
        """Water-plant query whose target process was pruned returns NO_MATCH rather than OOD."""
        chl_only = [s for s in self.active_north_sops if s["zone_id"] == "Z-CHL"]
        outcome = self.finder.retrieve("超滤膜 UF 跨膜压差 TMP 110 kPa 化学加强反洗 CEB", chl_only, top_k=3)
        self.assertEqual(outcome.status, "NO_MATCH")
        self.assertFalse(outcome.is_ood)
        self.assertEqual(outcome.passages, ())

    def test_ozone_bromate_query_retrieves_o3bac_clause(self) -> None:
        """O3/BrO3- query selects P-NORTH-O3-01-B when Z-O3BAC SOP is eligible."""
        outcome = self.finder.retrieve(
            "主臭氧 O3 接触池溴酸盐 BrO3- 接近 0.008 mg/L 时碳滤池出水浊度如何控制？",
            self.active_north_sops,
            top_k=2,
        )
        self.assertEqual(outcome.status, "OK")
        self.assertEqual(outcome.passages[0].passage.passage_id, "P-NORTH-O3-01-B")


if __name__ == "__main__":
    unittest.main()
