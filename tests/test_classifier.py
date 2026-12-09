"""Unit tests for product classification and niche scoring (`crawler/classifier.py`)."""

from __future__ import annotations

import unittest

from crawler.classifier import ClassificationThresholds, classify_product, normalize_ctime_seconds


class ClassifierTests(unittest.TestCase):
    def test_normalize_ctime_handles_ms_seconds_and_none(self) -> None:
        self.assertEqual(normalize_ctime_seconds(1790042630864), 1790042630)
        self.assertEqual(normalize_ctime_seconds(1790042630), 1790042630)
        self.assertIsNone(normalize_ctime_seconds(None))
        self.assertIsNone(normalize_ctime_seconds(0))
        self.assertIsNone(normalize_ctime_seconds(-10))

    def test_classify_product_assigns_multi_tags_correctly(self) -> None:
        now = 1796800000
        thresholds = ClassificationThresholds()

        # New + Niche + High commission
        p1 = {
            "historical_sold": 85,
            "comm_percent": 12.0,
            "stock": 40,
            "ctime": now - 5 * 86400,
        }
        tags1, score1 = classify_product(p1, thresholds, now_epoch=now)
        self.assertEqual(set(tags1), {"new_product", "niche", "high_commission"})
        self.assertGreater(score1, 50.0)

        # Best seller + High commission (not niche because sold > 300, not new because 90 days old)
        p2 = {
            "historical_sold": 2500,
            "comm_percent": 11.0,
            "stock": 200,
            "ctime": now - 90 * 86400,
        }
        tags2, _ = classify_product(p2, thresholds, now_epoch=now)
        self.assertEqual(set(tags2), {"best_seller", "high_commission"})

        # Out-of-stock item should not be tagged niche
        p3 = {
            "historical_sold": 50,
            "comm_percent": 10.0,
            "stock": 0,
            "ctime": None,
        }
        tags3, _ = classify_product(p3, thresholds, now_epoch=now)
        self.assertNotIn("niche", tags3)
        self.assertIn("high_commission", tags3)

    def test_niche_score_ranks_sweet_spot_higher_than_zero_sales(self) -> None:
        now = 1796800000
        thresholds = ClassificationThresholds()
        sweet_spot = {"historical_sold": 120, "comm_percent": 12.0, "stock": 60, "ctime": now - 10 * 86400}
        zero_sales = {"historical_sold": 0, "comm_percent": 12.0, "stock": 60, "ctime": now - 10 * 86400}
        _, s_sweet = classify_product(sweet_spot, thresholds, now_epoch=now)
        _, s_zero = classify_product(zero_sales, thresholds, now_epoch=now)
        self.assertGreater(s_sweet, s_zero)


if __name__ == "__main__":
    unittest.main()
