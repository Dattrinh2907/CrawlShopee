"""Unit tests for SQLite storage, filtering, reclassification, and CSV export (`crawler/db.py`)."""

from __future__ import annotations

import csv
import io
import tempfile
import time
import unittest
from pathlib import Path

from crawler.db import Database


class DatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "crawler.db")
        self.db.init_schema()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_categories_upsert_and_tree_listing(self) -> None:
        count = self.db.upsert_categories(
            [
                {
                    "catid": 100,
                    "parent_catid": 0,
                    "name": "Men Clothes",
                    "display_name": "Thời Trang Nam",
                    "level": 1,
                    "children": [
                        {"catid": 101, "parent_catid": 100, "name": "T-Shirts", "display_name": "Áo Thun", "level": 2}
                    ],
                }
            ]
        )
        self.assertEqual(count, 2)
        tree = self.db.list_categories()
        self.assertEqual(len(tree), 1)
        self.assertEqual(tree[0]["display_name"], "Thời Trang Nam")
        self.assertEqual(tree[0]["children"][0]["display_name"], "Áo Thun")

    def test_products_upsert_filter_price_comm_sold_stock_new_and_segment(self) -> None:
        now = int(time.time())
        self.db.upsert_products(
            [
                {
                    "shop_id": 1,
                    "item_id": 10,
                    "name": "Áo thun niche mới",
                    "price_vnd": 150000.0,
                    "comm_rate_bps": 12000,
                    "comm_percent": 12.0,
                    "sold": 80,
                    "historical_sold": 80,
                    "stock": 50,
                    "ctime": (now - 3 * 86400) * 1000,  # ms timestamp!
                    "source_catid": 100,
                    "source_category_name": "Thời Trang Nam",
                    "categories": ["Thời Trang Nam", "Áo Thun"],
                    "product_url": "https://shopee.vn/product/1/10",
                },
                {
                    "shop_id": 2,
                    "item_id": 20,
                    "name": "Quần jean bán chạy",
                    "price_vnd": 450000.0,
                    "comm_rate_bps": 4000,
                    "comm_percent": 4.0,
                    "sold": 1200,
                    "historical_sold": 1200,
                    "stock": 5,
                    "ctime": now - 120 * 86400,
                    "source_catid": 100,
                    "source_category_name": "Thời Trang Nam",
                    "categories": ["Thời Trang Nam", "Quần Jeans"],
                    "product_url": "https://shopee.vn/product/2/20",
                },
            ]
        )

        # Price range filter
        res_price = self.db.query_products(price_min=100000, price_max=200000)
        self.assertEqual(res_price["total"], 1)
        self.assertEqual(res_price["items"][0]["item_id"], 10)

        # Commission + stock + new_within_days filter
        res_niche = self.db.query_products(comm_min=10.0, stock_min=10, new_within_days=7, segment="niche")
        self.assertEqual(res_niche["total"], 1)
        self.assertEqual(res_niche["items"][0]["item_id"], 10)

        # Best seller filter + category text filter
        res_best = self.db.query_products(segment="best_seller", category_text="Quần Jeans", sold_min=500)
        self.assertEqual(res_best["total"], 1)
        self.assertEqual(res_best["items"][0]["item_id"], 20)

    def test_reclassify_all_products_after_threshold_change(self) -> None:
        now = int(time.time())
        self.db.upsert_products(
            [
                {
                    "shop_id": 1,
                    "item_id": 99,
                    "name": "SP mẫu",
                    "price_vnd": 100000.0,
                    "comm_rate_bps": 6000,
                    "comm_percent": 6.0,
                    "historical_sold": 150,
                    "stock": 20,
                    "ctime": now - 10 * 86400,
                    "product_url": "https://shopee.vn/product/1/99",
                }
            ]
        )
        before = self.db.query_products(segment="best_seller")["total"]
        self.assertEqual(before, 0)

        self.db.update_settings({"best_seller_min_sold": 100})
        updated_count = self.db.reclassify_all_products()
        self.assertEqual(updated_count, 1)

        after = self.db.query_products(segment="best_seller")["total"]
        self.assertEqual(after, 1)

    def test_export_csv_utf8_bom_and_quoting(self) -> None:
        self.db.upsert_products(
            [
                {
                    "shop_id": 1,
                    "item_id": 33,
                    "name": 'Áo "xịn", nhiều màu\nmới',
                    "price_vnd": 199000.0,
                    "comm_rate_bps": 8000,
                    "comm_percent": 8.0,
                    "historical_sold": 45,
                    "stock": 30,
                    "product_url": "https://shopee.vn/product/1/33",
                }
            ]
        )
        csv_text = self.db.export_products_csv()
        self.assertTrue(csv_text.startswith("\ufeff"))
        rows = list(csv.reader(io.StringIO(csv_text.lstrip("\ufeff"))))
        self.assertEqual(len(rows), 2)
        self.assertIn('Áo "xịn", nhiều màu\nmới', rows[1])

    def test_recover_stale_running_jobs_marks_paused(self) -> None:
        job = self.db.create_crawl_job(
            name="Crawl Test",
            mode="keywords",
            targets=[{"catid": None, "keyword": "áo thun"}],
        )
        self.assertTrue(self.db.set_job_status(job["id"], "running"))
        recovered = self.db.recover_stale_running_jobs()
        self.assertEqual(recovered, 1)
        reloaded = self.db.get_crawl_job(job["id"])
        self.assertEqual(reloaded["status"], "paused")


if __name__ == "__main__":
    unittest.main()
