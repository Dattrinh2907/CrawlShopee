"""Integration tests for FastAPI backend & Web UI (`crawler/app.py`)."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from crawler.app import create_app
from crawler.client import CrawlerClient


class MockApiBackend:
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
        if req.url.path == "/v1/shopee/get_category_tree":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "category_list": [
                            {
                                "catid": 100,
                                "parent_catid": 0,
                                "name": "Men Clothes",
                                "display_name": "Thời Trang Nam",
                                "level": 1,
                                "children": [
                                    {
                                        "catid": 101,
                                        "parent_catid": 100,
                                        "name": "T-Shirts",
                                        "display_name": "Áo Thun",
                                        "level": 2,
                                    }
                                ],
                            },
                            {
                                "catid": 200,
                                "parent_catid": 0,
                                "name": "Beauty",
                                "display_name": "Sắc Đẹp",
                                "level": 1,
                                "children": [],
                            },
                        ]
                    }
                },
            )
        if req.url.path == "/v1/shopee/get_user_video_history_vv":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "suggested_creators": [
                            {"user_id": 1595427490, "username": "phcuy738", "shopee_nick_name": "Phúc", "post_count": 12}
                        ]
                    },
                },
            )
        return httpx.Response(404, json={"detail": "Not Found"})


class ApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.mock = MockApiBackend()
        self.app = create_app(
            db_path=Path(self.tmp.name) / "api.db",
            default_api_key="tk_live_secret_default_9999",
            client_factory=self.mock.make_client,
            start_worker=False,
        )
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.client.close()
        self.tmp.cleanup()

    def test_health_and_settings_mask_api_key_and_reclassify_on_update(self) -> None:
        h = self.client.get("/api/health").json()
        self.assertTrue(h["ok"])
        self.assertTrue(h["has_api_key"])

        s_res = self.client.put(
            "/api/settings",
            json={"api_key": "tk_live_custom_8888", "requests_per_minute": 12, "best_seller_min_sold": 250},
        )
        self.assertEqual(s_res.status_code, 200)
        cfg = s_res.json()["settings"]
        self.assertNotIn("tk_live_custom_8888", json.dumps(cfg))
        self.assertEqual(cfg["requests_per_minute"], 12)
        self.assertEqual(cfg["best_seller_min_sold"], 250)

        get_s = self.client.get("/api/settings").json()["settings"]
        self.assertNotIn("api_key", get_s)
        self.assertNotIn("tk_live_custom_8888", json.dumps(get_s))

    def test_categories_sync_and_tree_endpoint(self) -> None:
        sync = self.client.post("/api/categories/sync")
        self.assertEqual(sync.status_code, 200)
        self.assertEqual(sync.json()["synced"], 3)

        tree = self.client.get("/api/categories").json()["categories"]
        self.assertEqual(len(tree), 2)
        self.assertEqual({c["display_name"] for c in tree}, {"Sắc Đẹp", "Thời Trang Nam"})

    def test_create_crawl_job_categories_all_categories_and_keywords(self) -> None:
        self.client.post("/api/categories/sync")

        j_all = self.client.post(
            "/api/crawl-jobs",
            json={"name": "All L1", "mode": "all_categories", "pages_per_target": 1},
        )
        self.assertEqual(j_all.status_code, 200)
        self.assertEqual(j_all.json()["job"]["total_targets"], 2)

        j_cat = self.client.post(
            "/api/crawl-jobs",
            json={"name": "Selected", "mode": "categories", "catids": [101], "pages_per_target": 2},
        )
        self.assertEqual(j_cat.status_code, 200)
        self.assertEqual(j_cat.json()["job"]["targets"][0]["keyword"], "Áo Thun")

        j_kw = self.client.post(
            "/api/crawl-jobs",
            json={"name": "Niche", "mode": "keywords", "keywords": ["sáp thơm", "đèn ngủ"], "pages_per_target": 2},
        )
        self.assertEqual(j_kw.status_code, 200)
        self.assertEqual(j_kw.json()["job"]["total_targets"], 2)

    def test_products_filter_sort_and_csv_json_export(self) -> None:
        db = self.app.state.db
        now = int(time.time())
        db.upsert_products(
            [
                {
                    "shop_id": 1,
                    "item_id": 101,
                    "name": "Niche item",
                    "price_vnd": 150000.0,
                    "comm_rate_bps": 12000,
                    "comm_percent": 12.0,
                    "historical_sold": 80,
                    "stock": 40,
                    "ctime": now - 4 * 86400,
                    "product_url": "https://shopee.vn/product/1/101",
                },
                {
                    "shop_id": 2,
                    "item_id": 202,
                    "name": "Expensive item",
                    "price_vnd": 950000.0,
                    "comm_rate_bps": 3000,
                    "comm_percent": 3.0,
                    "historical_sold": 900,
                    "stock": 200,
                    "ctime": now - 90 * 86400,
                    "product_url": "https://shopee.vn/product/2/202",
                },
            ]
        )

        res = self.client.get("/api/products", params={"price_min": 100000, "price_max": 300000, "comm_min": 10})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["total"], 1)
        self.assertEqual(res.json()["items"][0]["item_id"], 101)

        csv_res = self.client.get("/api/products/export", params={"format": "csv", "segment": "niche"})
        self.assertEqual(csv_res.status_code, 200)
        self.assertIn("Niche item", csv_res.text)
        self.assertNotIn("Expensive item", csv_res.text)

        json_res = self.client.get("/api/products/export", params={"format": "json", "segment": "best_seller"})
        self.assertEqual(json_res.status_code, 200)
        self.assertEqual(len(json_res.json()["items"]), 1)

        multi_res = self.client.get("/api/products", params={"segments": "niche,best_seller"})
        self.assertEqual(multi_res.status_code, 200)
        self.assertEqual(multi_res.json()["total"], 2)

    def test_enrich_selected_enqueues_async_job(self) -> None:
        db = self.app.state.db
        db.upsert_products([{"shop_id": 1, "item_id": 101, "name": "A", "price_vnd": 100000.0}])
        pid = db.query_products()["items"][0]["id"]
        res = self.client.post("/api/products/enrich-selected", json={"product_ids": [pid]})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["job"]["mode"], "enrich_detail")
        self.assertEqual(res.json()["job"]["total_targets"], 1)

    def test_static_web_ui_served_and_safe_dialog_js(self) -> None:
        root = self.client.get("/")
        self.assertEqual(root.status_code, 200)
        self.assertIn('<meta name="color-scheme" content="light dark">', root.text)
        css = self.client.get("/static/styles.css")
        self.assertEqual(css.status_code, 200)
        js = self.client.get("/static/app.js")
        self.assertEqual(js.status_code, 200)
        self.assertIn("Array.isArray(data.detail)", js.text)
        self.assertIn("selectedCatIds", js.text)
        self.assertIn("syncCheckAllHeader", js.text)
        self.assertIn("product-videos-dialog", root.text)
        self.assertIn("btn-copy-selected-products", root.text)
        self.assertIn("btn-copy-selected-videos", root.text)
        self.assertIn("openProductVideos", js.text)
        self.assertIn("copySelectedUrls", js.text)
        self.assertIn("renderCopyButton", js.text)
        self.assertIn("data-sort-col=", root.text)
        self.assertIn("syncSortHeaders", js.text)
        self.assertIn('name="seg-filter"', root.text)
        self.assertIn("c-crawl-source", root.text)
        self.assertIn("c-filter-on-save", root.text)
        self.assertIn("btn-delete-selected", root.text)
        self.assertIn("btn-delete-all", root.text)
        self.assertIn("profile-dialog", root.text)
        self.assertIn("api-key-banner", root.text)
        self.assertIn("internal-login-form", root.text)
        self.assertIn("internal-username-input", root.text)
        self.assertNotIn("data-pick-profile", root.text)
        self.assertNotIn("trung123", root.text)
        self.assertNotIn("dat999", root.text)
        self.assertNotIn("tai333", root.text)
        self.assertNotIn("trung123", js.text)
        self.assertNotIn("dat999", js.text)
        self.assertNotIn("tai333", js.text)
        self.assertIn("X-Profile-Id", js.text)
        self.assertIn("X-API-Key", js.text)
        self.assertIn("/api/crawl/step", js.text)
        self.assertIn("runServerlessJob", js.text)

    def test_video_index_job_product_videos_filters_and_suggested_creators(self) -> None:
        h = self.client.get("/api/health").json()
        self.assertIn("videos_total", h)
        self.assertIn("products_with_video", h)

        # Reject empty video_index job
        bad = self.client.post(
            "/api/crawl-jobs",
            json={"name": "Empty Video Job", "mode": "video_index", "include_timeline": False},
        )
        self.assertEqual(bad.status_code, 400)

        good = self.client.post(
            "/api/crawl-jobs",
            json={
                "name": "Scan Video",
                "mode": "video_index",
                "include_timeline": True,
                "hashtags": ["#dogiadung"],
                "creator_user_ids": [1595427490, 1094835228],
                "pages_per_target": 2,
            },
        )
        self.assertEqual(good.status_code, 200)
        job = good.json()["job"]
        self.assertEqual(job["mode"], "video_index")
        self.assertEqual([t["kind"] for t in job["targets"]], ["timeline", "hashtag", "creator_batch"])

        db = self.app.state.db
        db.upsert_products(
            [
                {"shop_id": 10, "item_id": 555, "name": "Có video", "price_vnd": 100000.0},
                {"shop_id": 20, "item_id": 666, "name": "Chưa có video", "price_vnd": 100000.0},
            ]
        )
        db.upsert_creator_videos(
            [
                {
                    "post_id": "v_555",
                    "user_id": 1595427490,
                    "creator_nick": "Phúc",
                    "views": 500000,
                    "likes": 200,
                    "comments": 10,
                    "caption": "Clip hay",
                    "video_url": "https://cdn.example/555.mp4",
                    "products": [{"shop_id": 10, "item_id": 555, "is_anchor": True}],
                }
            ]
        )
        p_res = self.client.get(
            "/api/products",
            params={"has_video": "true", "video_views_min": 100000, "sort_by": "max_video_views"},
        )
        self.assertEqual(p_res.status_code, 200)
        self.assertEqual(p_res.json()["total"], 1)
        pid = p_res.json()["items"][0]["id"]

        v_res = self.client.get(f"/api/products/{pid}/videos")
        self.assertEqual(v_res.status_code, 200)
        self.assertEqual(v_res.json()["videos"][0]["post_id"], "v_555")

        sugg = self.client.get("/api/video-index/suggested-creators")
        self.assertEqual(sugg.status_code, 200)
        self.assertEqual(sugg.json()["creators"][0]["user_id"], 1595427490)

    def test_delete_selected_and_all_products_endpoints(self) -> None:
        db = self.app.state.db
        db.upsert_products(
            [
                {"shop_id": 1, "item_id": 101, "name": "SP 1", "price_vnd": 100000.0},
                {"shop_id": 2, "item_id": 102, "name": "SP 2", "price_vnd": 150000.0},
                {"shop_id": 3, "item_id": 103, "name": "SP 3", "price_vnd": 200000.0},
            ]
        )
        items = self.client.get("/api/products").json()["items"]
        self.assertEqual(len(items), 3)

        del_sel = self.client.post("/api/products/delete-selected", json={"product_ids": [items[0]["id"]]})
        self.assertEqual(del_sel.status_code, 200)
        self.assertEqual(del_sel.json()["deleted"], 1)
        self.assertEqual(self.client.get("/api/products").json()["total"], 2)

        del_all = self.client.delete("/api/products")
        self.assertEqual(del_all.status_code, 200)
        self.assertEqual(del_all.json()["deleted"], 2)
        self.assertEqual(self.client.get("/api/products").json()["total"], 0)

    def test_boots_without_api_key_and_accepts_user_key_in_settings(self) -> None:
        fresh_app = create_app(
            db_path=Path(self.tmp.name) / "fresh.db",
            default_api_key="",
            client_factory=self.mock.make_client,
            start_worker=False,
        )
        with TestClient(fresh_app) as fresh_client:
            h0 = fresh_client.get("/api/health").json()
            self.assertTrue(h0["ok"])
            self.assertFalse(h0["has_api_key"])

            up = fresh_client.put("/api/settings", json={"api_key": "tk_live_user_supplied_1234"})
            self.assertEqual(up.status_code, 200)
            self.assertTrue(up.json()["settings"]["has_effective_api_key"])
            self.assertTrue(fresh_client.get("/api/health").json()["has_api_key"])

    def test_serverless_mode_accounts_trung_dat_tai_isolation_and_steps(self) -> None:
        # Extend MockApiBackend temporarily via app with serverless=True
        def handler(req: httpx.Request) -> httpx.Response:
            if req.url.path == "/v1/shopee/unisearch":
                return httpx.Response(
                    200,
                    json={
                        "error": 0,
                        "data": {
                            "total": 1,
                            "offset": 1,
                            "has_more": False,
                            "search_result": [
                                {
                                    "item_info": {
                                        "shop_id": 777,
                                        "item_id": 8888,
                                        "name": "SP Vercel Test",
                                        "price": 120000 * 100000,
                                        "sold": 10,
                                        "affiliate": {"comm_rate": 10000, "has_extra_commission": True},
                                    }
                                }
                            ],
                        },
                    },
                )
            return httpx.Response(404, json={"detail": "Not Found"})

        def make_srv_client(api_key: str, base_url: str, rpm: int) -> CrawlerClient:
            return CrawlerClient(
                api_key=api_key,
                base_url=base_url,
                requests_per_minute=0,
                rate_limit_retry_wait=0.0,
                client=httpx.Client(base_url=base_url, transport=httpx.MockTransport(handler)),
            )

        srv_app = create_app(
            db_path=Path(self.tmp.name) / "srv.db",
            default_api_key="should-not-be-used-on-vercel",
            client_factory=make_srv_client,
            start_worker=False,
            serverless=True,
        )
        with TestClient(srv_app) as c:
            prof = c.get("/api/profiles").json()
            self.assertEqual(prof["deployment_mode"], "serverless")
            self.assertEqual(prof["internal_login_mode"], "exact_match")
            self.assertNotIn("accounts", prof)

            # Wrong internal username must fail with 403; exact names must succeed
            self.assertEqual(c.post("/api/profiles/login", json={"username": "trung"}).status_code, 403)
            for valid_name in ("trung123", "dat999", "tai333"):
                login_res = c.post("/api/profiles/login", json={"username": valid_name})
                self.assertEqual(login_res.status_code, 200)
                self.assertEqual(login_res.json()["profile_id"], valid_name)

            # Must not expose host default_api_key in serverless mode
            h_trung = c.get("/api/health", headers={"X-Profile-Id": "trung123"}).json()
            self.assertFalse(h_trung["has_api_key"])

            # Without X-API-Key, crawl/step must reject cleanly with 400
            fail_step = c.post(
                "/api/crawl/step",
                headers={"X-Profile-Id": "trung123"},
                json={"keyword": "test", "crawl_source": "unisearch", "enrich_affiliate": False},
            )
            self.assertEqual(fail_step.status_code, 400)

            # With user-supplied X-API-Key, trung123 crawls 1 item cleanly; dat999 stays isolated at 0
            ok_step = c.post(
                "/api/crawl/step",
                headers={"X-Profile-Id": "trung123", "X-API-Key": "tk_trung_own_key"},
                json={"keyword": "test", "crawl_source": "unisearch", "enrich_affiliate": False},
            )
            self.assertEqual(ok_step.status_code, 200)
            self.assertEqual(ok_step.json()["saved"], 1)
            self.assertEqual(ok_step.json()["items"][0]["comm_percent"], 10.0)

            self.assertEqual(c.get("/api/products", headers={"X-Profile-Id": "trung123"}).json()["total"], 1)
            self.assertEqual(c.get("/api/products", headers={"X-Profile-Id": "dat999"}).json()["total"], 0)
            self.assertEqual(c.get("/api/products", headers={"X-Profile-Id": "tai333"}).json()["total"], 0)
            self.assertEqual(c.get("/api/products", headers={"X-Profile-Id": "guest_99"}).json()["total"], 0)

            # Category-mode step where frontend omits/nulls keyword & cursor must succeed
            cat_step = c.post(
                "/api/crawl/step",
                headers={"X-Profile-Id": "dat999", "X-API-Key": "tk_dat_key"},
                json={"keyword": None, "catid": 100001, "cat_name": "Thời trang", "cursor": None, "crawl_source": "unisearch", "enrich_affiliate": False},
            )
            self.assertEqual(cat_step.status_code, 200)
            self.assertEqual(cat_step.json()["saved"], 1)

    def test_vercel_entrypoint_restores_rewritten_paths(self) -> None:
        from api.index import VercelPathRestoreMiddleware

        wrapped = VercelPathRestoreMiddleware(self.app)
        with TestClient(wrapped) as c:
            home = c.get("/api/index?__vercel_path=/")
            self.assertEqual(home.status_code, 200)
            self.assertIn("Shopee Product Crawler", home.text)

            direct_index = c.get("/api/index")
            self.assertEqual(direct_index.status_code, 200)
            self.assertIn("Shopee Product Crawler", direct_index.text)

            js = c.get("/api/index?__vercel_path=/static/app.js")
            self.assertEqual(js.status_code, 200)
            self.assertIn("runServerlessJob", js.text)

            prods = c.get("/api/index?__vercel_path=/api/products&sort_by=price_vnd")
            self.assertEqual(prods.status_code, 200)
            self.assertIn("items", prods.json())


if __name__ == "__main__":
    unittest.main()
