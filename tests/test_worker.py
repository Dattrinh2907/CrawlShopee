"""Unit tests for the asyncio crawl & enrich background worker (`crawler/worker.py`)."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from crawler.client import CrawlerClient
from crawler.db import Database
from crawler.worker import CrawlerWorker


class MockCrawlerServer:
    def __init__(self, *, total_search_items: int = 25, partial_enrich: bool = False) -> None:
        self.total_search_items = total_search_items
        self.partial_enrich = partial_enrich
        self.batch_sizes: List[int] = []
        self.detail_calls: List[Tuple[int, int]] = []
        self.pause_hook = None

    def make_client(self, api_key: str, base_url: str, rpm: int) -> CrawlerClient:
        http = httpx.Client(base_url=base_url, transport=httpx.MockTransport(self._handler))
        return CrawlerClient(
            api_key=api_key,
            base_url=base_url,
            requests_per_minute=0,
            rate_limit_retry_wait=0.0,
            client=http,
        )

    def _handler(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        body = json.loads(req.content.decode("utf-8")) if req.content else {}

        if path == "/v1/shopee/search_items":
            kw = req.url.params.get("keyword") or ""
            offset = int(req.url.params.get("offset") or 0)
            if "Máy xay, ép" in kw:
                return httpx.Response(200, json={"error": 0, "total_count": 0, "nomore": True, "items": []})
            if kw == "paginated10":
                total_pool = 15
                end = min(total_pool, offset + 10)
                items = [
                    {
                        "shop_id": 7000 + i,
                        "item_id": 80000 + i,
                        "name": f"SP trang {i}",
                        "price_vnd": 100000.0,
                        "stock": 20,
                        "sold": 5,
                        "historical_sold": 50 + i,
                        "url_product": f"https://shopee.vn/product/{7000 + i}/{80000 + i}",
                    }
                    for i in range(offset, end)
                ]
                return httpx.Response(
                    200,
                    json={"error": 0, "total_count": total_pool, "nomore": end >= total_pool, "items": items},
                )
            items = [
                {
                    "shop_id": 5001,
                    "item_id": 60001 + offset,
                    "name": f"SP thường cũ {offset}",
                    "price_vnd": 120000.0,
                    "stock": 45,
                    "sold": 10,
                    "historical_sold": 300,
                    "rating_star": 4.8,
                    "rating_count": 50,
                    "shop_location": "TP.HCM",
                    "image": "https://down-vn.img.susercontent.com/file/normal-old",
                    "url_product": f"https://shopee.vn/product/5001/{60001 + offset}",
                },
                {
                    "shop_id": 5002,
                    "item_id": 60002 + offset,
                    "name": f"SP thường mới {offset}",
                    "price_vnd": 99000.0,
                    "stock": 25,
                    "sold": 5,
                    "historical_sold": 15,
                    "rating_star": 5.0,
                    "rating_count": 3,
                    "shop_location": "Hà Nội",
                    "image": "https://down-vn.img.susercontent.com/file/normal-new",
                    "url_product": f"https://shopee.vn/product/5002/{60002 + offset}",
                },
            ]
            return httpx.Response(
                200,
                json={"error": 0, "total_count": 2, "nomore": True, "items": items},
            )

        if path == "/v1/shopee/unisearch":
            data_req = body.get("data") or {}
            offset = int(data_req.get("offset") or 0)
            limit = int(data_req.get("limit") or 50)
            total_pool = 60
            end = min(total_pool, offset + limit)
            results = []
            for idx in range(offset, end):
                results.append(
                    {
                        "item_info": {
                            "shop_id": 9000 + idx,
                            "item_id": 90000 + idx,
                            "name": f"SP Unisearch {idx}",
                            "image": f"uni-{idx}",
                            "price": 150000 * 100000,
                            "sold": 25,
                            "affiliate": {"comm_rate": 8000, "has_extra_commission": True},
                        }
                    }
                )
            return httpx.Response(
                200,
                json={
                    "error": 0,
                    "data": {
                        "total": total_pool,
                        "offset": end,
                        "has_more": end < total_pool,
                        "search_result": results,
                    },
                },
            )

        if path == "/v1/shopee/search_item_for_clip":
            if self.pause_hook:
                self.pause_hook()
            cursor = body.get("page_context") or "0"
            start = 0 if cursor == "0" else int(cursor)
            end = min(self.total_search_items, start + 20)
            results = []
            for idx in range(start, end):
                results.append(
                    {
                        "item_info": {
                            "shop_id": 1000 + idx,
                            "item_id": 20000 + idx,
                            "name": f"SP mẫu {idx}",
                            "image": f"img-{idx}",
                            "price": (100000 + idx * 10000) * 100000,
                            "affiliate": {"comm_rate": (5000 + (idx % 10) * 1000), "has_extra_commission": idx % 2 == 0},
                        }
                    }
                )
            has_more = end < self.total_search_items
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "has_more": has_more,
                        "next_page_context": str(end) if has_more else "",
                        "search_result": results,
                    },
                },
            )

        if path == "/v1/shopee/query_affiliate_items":
            pairs = body.get("items") or []
            self.batch_sizes.append(len(pairs))
            if self.partial_enrich:
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "data": {
                            "items": [
                                None,
                                "bad-entry",
                                {
                                    "item": {
                                        "shop_id": pairs[0][0],
                                        "item_id": pairs[0][1],
                                        "price": 120000 * 100000,
                                        "stock": 30,
                                        "historical_sold": 90,
                                        "sold": 90,
                                        "ctime": int(time.time()) - 86400,
                                    }
                                },
                            ]
                        },
                    },
                )
            now = int(time.time())
            items = []
            for sid, iid in pairs:
                idx = iid - 20000
                items.append(
                    {
                        "item": {
                            "shop_id": sid,
                            "item_id": iid,
                            "name": f"SP mẫu {idx}",
                            "price": (100000 + idx * 10000) * 100000,
                            "stock": 0 if idx == 0 else 50,
                            "historical_sold": 100 + idx,
                            "sold": 100 + idx,
                            "ctime": now - 5 * 86400,
                            "discount": 10,
                        }
                    }
                )
            return httpx.Response(200, json={"code": 0, "data": {"items": items}})

        if path == "/v1/shopee/get_item_detail":
            sid = int(req.url.params["shop_id"])
            iid = int(req.url.params["item_id"])
            self.detail_calls.append((sid, iid))
            if iid == 999:
                return httpx.Response(404, json={"detail": "Item deleted"})
            return httpx.Response(
                200,
                json={
                    "shop_id": sid,
                    "item_id": iid,
                    "name": f"Chi tiết {iid}",
                    "stock": 40,
                    "historical_sold": 200,
                    "monthly_sold": 35,
                    "rating_star": 4.9,
                    "rating_count": 20,
                    "shop_location": "Hà Nội",
                    "categories": ["Sắc Đẹp", "Chăm sóc da"],
                    "price_vnd": 180000.0,
                    "url_product": f"https://shopee.vn/product/{sid}/{iid}",
                },
            )

        if path == "/v1/shopee/get_common_video_timeline":
            biz = {
                "meta": {
                    "post_id": "tl_post_1",
                    "user_id": 7001,
                    "user_name": "tl_user",
                    "shopee_nick_name": "Timeline Creator",
                    "count_info": {"views": 250000, "likes": 1200, "comments": 45},
                },
                "content": {
                    "caption": "Video xu hướng gắn SP 20001",
                    "video": {"url": "https://cdn.example/tl1.mp4", "cover": "cov-tl1"},
                    "products": {
                        "anchor_product": {"shop_id": 1001, "item_id": 20001},
                        "item_list": [{"shop_id": 1002, "item_id": 20002}],
                    },
                },
            }
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "list": [{"biz_data": json.dumps(biz, ensure_ascii=False)}],
                        "page": {"has_more": False, "page_context": ""},
                    },
                },
            )

        if path == "/v1/shopee/recommend_video_hashtags":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {"list": [{"hashtag_id": "999888", "content": req.url.params.get("content", "tag")}]},
                },
            )

        if path == "/v1/shopee/get_hashtag_videos":
            hid = req.url.params.get("hashtag_id", "")
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "has_more": False,
                        "list": [
                            {
                                "meta": {
                                    "post_id": f"ht_{hid}_1",
                                    "user_id": 7002,
                                    "user_name": "ht_user",
                                    "shopee_nick_name": "Hashtag KOC",
                                    "count_info": {"views": 480000, "likes": 900, "comments": 30},
                                },
                                "content": {
                                    "caption": "Review hashtag viral",
                                    "video": {"url": "https://cdn.example/ht1.mp4", "cover": "cov-ht1"},
                                    "products": {"anchor_product": {"shop_id": 1001, "item_id": 20001}},
                                },
                            }
                        ],
                    },
                },
            )

        if path == "/v1/shopee/get_user_most_viewed_videos":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "list": [
                            {
                                "user_id": 1595427490,
                                "posts": [
                                    {
                                        "meta": {
                                            "post_id": "cr_top_1",
                                            "user_id": 1595427490,
                                            "user_name": "phcuy738",
                                            "shopee_nick_name": "Phúc",
                                            "count_info": {"views": 934070, "likes": 537, "comments": 34},
                                        },
                                        "content": {
                                            "caption": "Top KOC review",
                                            "video": {"url": "https://cdn.example/cr1.mp4", "cover": "cov-cr1"},
                                            "products": {"item_list": [{"shop_id": 1002, "item_id": 20002}]},
                                        },
                                    }
                                ],
                            }
                        ]
                    },
                },
            )

        return httpx.Response(404, json={"detail": "Not Found"})


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "worker.db")
        self.db.init_schema()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    async def test_crawl_job_discovers_batches_20_enriches_and_saves_products(self) -> None:
        mock = MockCrawlerServer(total_search_items=25)
        job = self.db.create_crawl_job(
            name="Crawl 25 SP",
            mode="keywords",
            targets=[{"catid": 100, "cat_name": "Thời Trang Nam", "keyword": "áo thun"}],
            pages_per_target=2,
        )
        worker = CrawlerWorker(self.db, default_api_key="test-key", client_factory=mock.make_client)
        ran = await worker.process_next_job_once()
        self.assertTrue(ran)

        self.assertEqual(mock.batch_sizes, [20, 5])
        reloaded = self.db.get_crawl_job(job["id"])
        self.assertEqual(reloaded["status"], "completed")
        self.assertEqual(reloaded["items_found"], 25)
        self.assertEqual(reloaded["items_saved"], 25)

        q = self.db.query_products(limit=50)
        self.assertEqual(q["total"], 25)

    async def test_crawl_job_with_enrich_detail_and_prefilter_skips_non_matching(self) -> None:
        mock = MockCrawlerServer(total_search_items=3)
        # Item 0 has stock=0, Item 1 comm=6%, Item 2 comm=7% and stock=50
        self.db.create_crawl_job(
            name="Crawl detail prefilter",
            mode="keywords",
            targets=[{"catid": None, "keyword": "test"}],
            pages_per_target=1,
            enrich_detail=True,
            pre_filter={"min_stock": 10, "min_comm": 7.0},
        )
        worker = CrawlerWorker(self.db, default_api_key="test-key", client_factory=mock.make_client)
        await worker.process_next_job_once()

        self.assertEqual(mock.detail_calls, [(1002, 20002)])
        p2 = self.db.query_products(q="20002")["items"][0]
        self.assertTrue(p2["detail_enriched"])
        self.assertEqual(p2["categories"], ["Sắc Đẹp", "Chăm sóc da"])

    async def test_partial_or_malformed_query_affiliate_items_does_not_crash_batch(self) -> None:
        mock = MockCrawlerServer(total_search_items=3, partial_enrich=True)
        job = self.db.create_crawl_job(
            name="Partial enrich",
            mode="keywords",
            targets=[{"catid": None, "keyword": "test"}],
            pages_per_target=1,
        )
        worker = CrawlerWorker(self.db, default_api_key="test-key", client_factory=mock.make_client)
        await worker.process_next_job_once()

        reloaded = self.db.get_crawl_job(job["id"])
        self.assertEqual(reloaded["status"], "completed")
        self.assertEqual(reloaded["items_saved"], 3)

    async def test_enrich_detail_mode_updates_categories_and_monthly_sold(self) -> None:
        self.db.upsert_products(
            [
                {
                    "shop_id": 555,
                    "item_id": 777,
                    "name": "SP cũ",
                    "price_vnd": 150000.0,
                    "comm_rate_bps": 9000,
                    "comm_percent": 9.0,
                    "historical_sold": 100,
                    "stock": 20,
                }
            ]
        )
        prod = self.db.query_products()["items"][0]
        job = self.db.create_crawl_job(
            name="Enrich 1 item",
            mode="enrich_detail",
            targets=[{"product_id": prod["id"], "shop_id": 555, "item_id": 777}],
        )
        mock = MockCrawlerServer()
        worker = CrawlerWorker(self.db, default_api_key="test-key", client_factory=mock.make_client)
        await worker.process_next_job_once()

        reloaded = self.db.get_crawl_job(job["id"])
        self.assertEqual(reloaded["status"], "completed")
        updated = self.db.query_products()["items"][0]
        self.assertEqual(updated["categories"], ["Sắc Đẹp", "Chăm sóc da"])
        self.assertEqual(updated["monthly_sold"], 35)
        self.assertEqual(updated["comm_percent"], 9.0)  # preserved!

    async def test_pause_interrupts_running_job_cleanly(self) -> None:
        mock = MockCrawlerServer(total_search_items=40)
        job = self.db.create_crawl_job(
            name="Pause test",
            mode="keywords",
            targets=[
                {"catid": 1, "keyword": "kw1"},
                {"catid": 2, "keyword": "kw2"},
            ],
            pages_per_target=1,
        )

        def pause_mid_run() -> None:
            self.db.set_job_status(job["id"], "paused")

        mock.pause_hook = pause_mid_run
        worker = CrawlerWorker(self.db, default_api_key="test-key", client_factory=mock.make_client)
        await worker.process_next_job_once()

        reloaded = self.db.get_crawl_job(job["id"])
        self.assertEqual(reloaded["status"], "paused")

    async def test_pause_followed_by_immediate_resume_stops_stale_worker_cleanly(self) -> None:
        mock = MockCrawlerServer(total_search_items=20)
        job = self.db.create_crawl_job(
            name="Pause Resume Race",
            mode="keywords",
            targets=[{"catid": 1, "keyword": "kw1"}],
            pages_per_target=1,
        )

        def pause_and_resume_mid_flight() -> None:
            self.db.set_job_status(job["id"], "paused")
            self.db.set_job_status(job["id"], "pending")

        mock.pause_hook = pause_and_resume_mid_flight
        worker = CrawlerWorker(self.db, default_api_key="test-key", client_factory=mock.make_client)
        await worker.process_next_job_once()

        reloaded = self.db.get_crawl_job(job["id"])
        self.assertEqual(reloaded["status"], "pending")

    async def test_delete_paused_job_mid_unwind_does_not_crash_worker(self) -> None:
        mock = MockCrawlerServer(total_search_items=20)
        job = self.db.create_crawl_job(
            name="Pause Delete Race",
            mode="keywords",
            targets=[{"catid": 1, "keyword": "kw1"}],
            pages_per_target=1,
        )

        def pause_and_delete() -> None:
            self.db.set_job_status(job["id"], "paused")
            self.db.delete_crawl_job(job["id"])

        mock.pause_hook = pause_and_delete
        worker = CrawlerWorker(self.db, default_api_key="test-key", client_factory=mock.make_client)
        await worker.process_next_job_once()
        self.assertIsNone(self.db.get_crawl_job(job["id"]))

    async def test_enrich_detail_skips_failing_item_and_completes_remaining(self) -> None:
        self.db.upsert_products(
            [
                {"shop_id": 1, "item_id": 999, "name": "Missing", "price_vnd": 100000.0},
                {"shop_id": 2, "item_id": 888, "name": "Valid", "price_vnd": 120000.0},
            ]
        )
        items = self.db.query_products(sort_by="price_vnd", order="asc")["items"]
        job = self.db.create_crawl_job(
            name="Enrich partial fail",
            mode="enrich_detail",
            targets=[
                {"product_id": items[0]["id"], "shop_id": 1, "item_id": 999},
                {"product_id": items[1]["id"], "shop_id": 2, "item_id": 888},
            ],
        )
        mock = MockCrawlerServer()
        worker = CrawlerWorker(self.db, default_api_key="test-key", client_factory=mock.make_client)
        await worker.process_next_job_once()

        reloaded = self.db.get_crawl_job(job["id"])
        self.assertEqual(reloaded["status"], "completed")
        self.assertEqual(reloaded["completed_targets"], 2)
        self.assertEqual(reloaded["items_saved"], 1)

    async def test_worker_exposes_shared_rate_limiter_for_default_clients(self) -> None:
        worker = CrawlerWorker(self.db, default_api_key="test-key")
        self.assertIsNotNone(worker.rate_limiter)
        c1 = worker._build_client("test-key", 5)
        c2 = worker._build_client("test-key", 12)
        try:
            self.assertIs(c1.rate_limiter, worker.rate_limiter)
            self.assertIs(c2.rate_limiter, worker.rate_limiter)
            self.assertEqual(worker.rate_limiter.requests_per_minute, 12)
        finally:
            c1.close()
            c2.close()

    async def test_video_index_mode_scans_timeline_hashtag_and_creators(self) -> None:
        self.db.upsert_products(
            [
                {"shop_id": 1001, "item_id": 20001, "name": "SP 1", "price_vnd": 100000.0},
                {"shop_id": 1002, "item_id": 20002, "name": "SP 2", "price_vnd": 200000.0},
            ]
        )
        job = self.db.create_crawl_job(
            name="Index Video Creator",
            mode="video_index",
            targets=[
                {"kind": "timeline"},
                {"kind": "hashtag", "hashtag": "dogiadung"},
                {"kind": "creator_batch", "user_ids": [1595427490]},
            ],
            pages_per_target=1,
        )
        mock = MockCrawlerServer()
        worker = CrawlerWorker(self.db, default_api_key="test-key", client_factory=mock.make_client)
        await worker.process_next_job_once()

        reloaded = self.db.get_crawl_job(job["id"])
        self.assertEqual(reloaded["status"], "completed")
        self.assertEqual(reloaded["completed_targets"], 3)
        self.assertEqual(reloaded["items_saved"], 3)

        items = {it["item_id"]: it for it in self.db.query_products()["items"]}
        self.assertEqual(items[20001]["max_video_views"], 480000)
        self.assertEqual(items[20001]["sampled_video_count"], 2)
        self.assertEqual(items[20001]["top_video_creator_name"], "Hashtag KOC")
        self.assertEqual(items[20002]["max_video_views"], 934070)
        self.assertEqual(items[20002]["sampled_video_count"], 2)
        self.assertEqual(items[20002]["top_video_creator_name"], "Phúc")

    async def test_general_search_items_crawls_all_products_and_supports_optional_save_filter(self) -> None:
        mock = MockCrawlerServer()

        # 1) Normal crawl of all products without affiliate/save filtering
        job_all = self.db.create_crawl_job(
            name="Cào mọi SP",
            mode="keywords",
            targets=[{"catid": None, "keyword": "áo thun"}],
            pages_per_target=1,
            pre_filter={"crawl_source": "all", "enrich_affiliate": False},
        )
        worker = CrawlerWorker(self.db, default_api_key="test-key", client_factory=mock.make_client)
        await worker.process_next_job_once()

        reloaded_all = self.db.get_crawl_job(job_all["id"])
        self.assertEqual(reloaded_all["status"], "completed")
        self.assertEqual(reloaded_all["items_saved"], 2)
        self.assertEqual(mock.batch_sizes, [])

        # 2) Optional save-time filter (e.g. only stock >= 40)
        job_filtered = self.db.create_crawl_job(
            name="Cào có lọc tồn kho",
            mode="keywords",
            targets=[{"catid": None, "keyword": "áo thun lọc"}],
            pages_per_target=1,
            pre_filter={"crawl_source": "all", "enrich_affiliate": False, "filter_on_save": True, "min_stock": 40},
        )
        # Clear table first to isolate second run count
        with self.db._write_lock, self.db._connect() as conn:
            conn.execute("DELETE FROM products")
        await worker.process_next_job_once()

        reloaded_f = self.db.get_crawl_job(job_filtered["id"])
        self.assertEqual(reloaded_f["status"], "completed")
        self.assertEqual(reloaded_f["items_saved"], 1)
        saved_items = self.db.query_products()["items"]
        self.assertEqual(saved_items[0]["item_id"], 60001)

    async def test_search_items_paginates_10_per_page_and_splits_empty_category_name(self) -> None:
        mock = MockCrawlerServer()
        worker = CrawlerWorker(self.db, default_api_key="test-key", client_factory=mock.make_client)

        job = self.db.create_crawl_job(
            name="Paginate 10 & Cat Fallback",
            mode="categories",
            targets=[
                {"catid": 1, "cat_name": "Test10", "keyword": "paginated10"},
                {"catid": 2, "cat_name": "Máy xay, ép, máy đánh trứng", "keyword": "Máy xay, ép, máy đánh trứng"},
            ],
            pages_per_target=3,
            pre_filter={"crawl_source": "all", "enrich_affiliate": False},
        )
        await worker.process_next_job_once()
        reloaded = self.db.get_crawl_job(job["id"])
        self.assertEqual(reloaded["status"], "completed")
        # 15 items from paginated10 (10 on p1 + 5 on p2) + 2 items from fallback "Máy xay"
        self.assertEqual(reloaded["items_saved"], 17)

    async def test_unisearch_crawl_source_fetches_50_per_page_with_commission(self) -> None:
        mock = MockCrawlerServer()
        worker = CrawlerWorker(self.db, default_api_key="test-key", client_factory=mock.make_client)

        job = self.db.create_crawl_job(
            name="Unisearch Comm Crawl",
            mode="keywords",
            targets=[{"catid": None, "keyword": "áo thun"}],
            pages_per_target=2,
            pre_filter={"crawl_source": "unisearch", "enrich_affiliate": False},
        )
        await worker.process_next_job_once()
        reloaded = self.db.get_crawl_job(job["id"])
        self.assertEqual(reloaded["status"], "completed")
        self.assertEqual(reloaded["items_saved"], 60)
        res = self.db.query_products(comm_min=5.0)
        self.assertEqual(res["total"], 60)
        self.assertEqual(res["items"][0]["comm_percent"], 8.0)

    async def test_max_items_quota_overrides_page_limit_and_stops_when_reached(self) -> None:
        mock = MockCrawlerServer()
        worker = CrawlerWorker(self.db, default_api_key="test-key", client_factory=mock.make_client)

        # Quota 60 with pages_per_target=1: must keep paging past page limit until source is exhausted
        job = self.db.create_crawl_job(
            name="Quota Overrides Pages",
            mode="keywords",
            targets=[{"catid": None, "keyword": "áo thun"}],
            pages_per_target=1,
            pre_filter={"crawl_source": "unisearch", "enrich_affiliate": False, "max_items": 60},
        )
        await worker.process_next_job_once()
        reloaded = self.db.get_crawl_job(job["id"])
        self.assertEqual(reloaded["status"], "completed")
        self.assertEqual(reloaded["items_saved"], 60)

        # Quota 50 stops after the first 50-item page even though more pages exist
        self.db.delete_all_products()
        job2 = self.db.create_crawl_job(
            name="Quota Stops Early",
            mode="keywords",
            targets=[{"catid": None, "keyword": "áo thun"}],
            pages_per_target=10,
            pre_filter={"crawl_source": "unisearch", "enrich_affiliate": False, "max_items": 50},
        )
        await worker.process_next_job_once()
        reloaded2 = self.db.get_crawl_job(job2["id"])
        self.assertEqual(reloaded2["status"], "completed")
        self.assertEqual(reloaded2["items_saved"], 50)
        self.assertEqual(reloaded2["completed_targets"], 1)

    def test_step_methods_isolate_owners_for_serverless_execution(self) -> None:
        mock = MockCrawlerServer()
        worker = CrawlerWorker(
            self.db,
            default_api_key="host-key-unused",
            allow_default_api_key=False,
            client_factory=mock.make_client,
        )
        # No key saved for trung -> must raise ValueError unless override key is passed
        with self.assertRaises(ValueError):
            worker.run_crawl_step(owner_id="trung", keyword="áo thun", crawl_source="unisearch")

        step_res = worker.run_crawl_step(
            owner_id="trung",
            override_api_key="trung-key-123",
            keyword="áo thun",
            crawl_source="unisearch",
            enrich_affiliate=False,
        )
        self.assertEqual(step_res["saved"], 50)
        self.assertTrue(step_res["has_more"])
        self.assertEqual(step_res["next_offset"], 50)
        self.assertEqual(self.db.query_products(owner_id="trung")["total"], 50)
        self.assertEqual(self.db.query_products(owner_id="dat")["total"], 0)

        vid_res = worker.run_video_index_step(
            owner_id="trung",
            override_api_key="trung-key-123",
            kind="timeline",
            page_no=1,
        )
        self.assertEqual(vid_res["videos_saved"], 1)
        self.assertEqual(self.db.get_video_index_stats(owner_id="trung")["videos_total"], 1)
        self.assertEqual(self.db.get_video_index_stats(owner_id="dat")["videos_total"], 0)

        det_res = worker.run_detail_step(
            owner_id="trung",
            override_api_key="trung-key-123",
            items=[{"shop_id": 9000, "item_id": 90000}],
        )
        self.assertEqual(det_res["saved"], 1)
        self.assertTrue(det_res["items"][0]["detail_enriched"])


if __name__ == "__main__":
    unittest.main()
