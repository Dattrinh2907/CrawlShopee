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

        # Multi-segment checkbox filter (OR across checked tags; empty = all)
        res_multi = self.db.query_products(segments=["best_seller", "niche"])
        self.assertEqual(res_multi["total"], 2)
        res_empty = self.db.query_products(segments=[])
        self.assertEqual(res_empty["total"], 2)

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

    def test_creator_videos_upsert_sync_product_stats_filter_sort_and_csv(self) -> None:
        self.db.upsert_products(
            [
                {
                    "shop_id": 10,
                    "item_id": 1001,
                    "name": "Máy khoan",
                    "price_vnd": 300000.0,
                    "comm_rate_bps": 8000,
                    "comm_percent": 8.0,
                    "historical_sold": 120,
                    "stock": 30,
                    "product_url": "https://shopee.vn/product/10/1001",
                },
                {
                    "shop_id": 20,
                    "item_id": 2002,
                    "name": "SP chưa có video",
                    "price_vnd": 150000.0,
                    "comm_rate_bps": 10000,
                    "comm_percent": 10.0,
                    "historical_sold": 50,
                    "stock": 15,
                    "product_url": "https://shopee.vn/product/20/2002",
                },
            ]
        )

        # Two videos link item 1001, plus a future item 3003 crawled later
        saved_v, synced_p = self.db.upsert_creator_videos(
            [
                {
                    "post_id": "p_low",
                    "user_id": 501,
                    "user_name": "koc_low",
                    "creator_nick": "KOC Low",
                    "views": 12000,
                    "likes": 100,
                    "comments": 5,
                    "caption": "Review nhẹ",
                    "video_url": "https://cdn.example/low.mp4",
                    "source_type": "timeline",
                    "products": [{"shop_id": 10, "item_id": 1001, "is_anchor": True}],
                },
                {
                    "post_id": "p_viral",
                    "user_id": 502,
                    "user_name": "koc_viral",
                    "creator_nick": "Phúc Viral",
                    "views": 934070,
                    "likes": 537,
                    "comments": 34,
                    "caption": "Test khoan cực mạnh",
                    "video_url": "https://cdn.example/viral.mp4",
                    "source_type": "creator",
                    "products": [
                        {"shop_id": 10, "item_id": 1001, "is_anchor": True},
                        {"shop_id": 30, "item_id": 3003, "is_anchor": False},
                    ],
                },
            ]
        )
        self.assertEqual(saved_v, 2)
        self.assertEqual(synced_p, 1)

        # Upserting item 3003 later should automatically inherit max_video_views=934070
        self.db.upsert_products(
            [
                {
                    "shop_id": 30,
                    "item_id": 3003,
                    "name": "SP crawl sau",
                    "price_vnd": 220000.0,
                    "comm_rate_bps": 7000,
                    "comm_percent": 7.0,
                    "historical_sold": 25,
                    "stock": 40,
                    "product_url": "https://shopee.vn/product/30/3003",
                }
            ]
        )

        # Filter has_video=True & video_views_min & sort_by=max_video_views
        res = self.db.query_products(has_video=True, video_views_min=100000, sort_by="max_video_views", order="desc")
        self.assertEqual(res["total"], 2)
        item1 = next(it for it in res["items"] if it["item_id"] == 1001)
        self.assertEqual(item1["max_video_views"], 934070)
        self.assertEqual(item1["sampled_video_count"], 2)
        self.assertEqual(item1["top_video_creator_name"], "Phúc Viral")
        self.assertEqual(item1["top_video_post_id"], "p_viral")
        self.assertEqual(item1["top_video_url"], "https://cdn.example/viral.mp4")

        vids = self.db.get_videos_for_item(1001)
        self.assertEqual([v["post_id"] for v in vids], ["p_viral", "p_low"])

        stats = self.db.get_video_index_stats()
        self.assertEqual(stats["videos_total"], 2)
        self.assertEqual(stats["products_with_video"], 2)

        csv_text = self.db.export_products_csv(has_video=True)
        rows = list(csv.reader(io.StringIO(csv_text.lstrip("\ufeff"))))
        self.assertIn("max_video_views", rows[0])
        self.assertIn("934070", rows[1])

        # Sorting max_video_views ASC keeps non-null items first, NULLs last
        asc_res = self.db.query_products(sort_by="max_video_views", order="asc")
        self.assertEqual({it["item_id"] for it in asc_res["items"][:2]}, {1001, 3003})
        self.assertIsNone(asc_res["items"][-1]["max_video_views"])

        # Sorting by product name & category works
        name_res = self.db.query_products(sort_by="name", order="asc")
        self.assertEqual(len(name_res["items"]), 3)

        # Delete selected and delete all products
        p_ids = [it["id"] for it in name_res["items"][:1]]
        deleted_one = self.db.delete_products_by_ids(p_ids)
        self.assertEqual(deleted_one, 1)
        self.assertEqual(self.db.query_products()["total"], 2)

        deleted_rest = self.db.delete_all_products()
        self.assertEqual(deleted_rest, 2)
        self.assertEqual(self.db.query_products()["total"], 0)


if __name__ == "__main__":
    unittest.main()
