"""Unit tests for the rate-limited ChoCode crawler client (`crawler/client.py`)."""

from __future__ import annotations

import json
import unittest
from typing import List

import httpx

from crawler.client import ChoCodeAPIError, CrawlerClient, RateLimiter


class ClientTests(unittest.TestCase):
    def test_client_raises_on_error_and_code_nonzero(self) -> None:
        def handler(req: httpx.Request) -> httpx.Response:
            if req.url.path == "/v1/shopee/get_category_tree":
                return httpx.Response(200, json={"error": 500, "message": "Upstream error"})
            return httpx.Response(200, json={"code": 211, "msg": "ERROR_SP_SERVICE"})

        http = httpx.Client(base_url="https://shopee-api.chocode.com.vn", transport=httpx.MockTransport(handler))
        with CrawlerClient(api_key="test-key", client=http, requests_per_minute=0, rate_limit_retry_wait=0.0) as c:
            with self.assertRaises(ChoCodeAPIError):
                c.get_category_tree()
            with self.assertRaises(ChoCodeAPIError):
                c.search_item_for_clip("áo")

    def test_client_retries_on_429_rate_limit_and_throttle(self) -> None:
        calls = {"n": 0}

        def handler(_req: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] == 1:
                return httpx.Response(429, json={"detail": "Rate limit of 10 calls per minute reached (free plan)."})
            if calls["n"] == 2:
                return httpx.Response(429, json={"error": 90309999, "throttled": True, "message": "HTTP 418"})
            return httpx.Response(200, json={"data": {"category_list": [{"catid": 1, "display_name": "Test"}]}})

        http = httpx.Client(base_url="https://shopee-api.chocode.com.vn", transport=httpx.MockTransport(handler))
        with CrawlerClient(
            api_key="test-key",
            client=http,
            requests_per_minute=0,
            rate_limit_retry_wait=0.01,
            rate_limit_retries=2,
        ) as c:
            res = c.get_category_tree()
        self.assertEqual(calls["n"], 3)
        self.assertEqual(res["data"]["category_list"][0]["catid"], 1)

    def test_rate_limiter_spaces_requests_beyond_rpm_window(self) -> None:
        now = {"t": 100.0}
        sleeps: List[float] = []

        def fake_clock() -> float:
            return now["t"]

        def fake_sleep(sec: float) -> None:
            sleeps.append(sec)
            now["t"] += sec

        limiter = RateLimiter(requests_per_minute=2, clock=fake_clock, sleeper=fake_sleep)
        limiter.acquire()  # t=100.0
        limiter.acquire()  # t=100.0 (2nd in window)
        limiter.acquire()  # 3rd must sleep ~60s until t=160.0
        self.assertEqual(len(sleeps), 1)
        self.assertAlmostEqual(sleeps[0], 60.0, places=2)

    def test_search_item_for_clip_and_query_affiliate_items_payloads(self) -> None:
        seen = []

        def handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content.decode("utf-8")) if req.content else {}
            seen.append((req.url.path, body))
            return httpx.Response(200, json={"code": 0, "data": {}})

        http = httpx.Client(base_url="https://shopee-api.chocode.com.vn", transport=httpx.MockTransport(handler))
        with CrawlerClient(api_key="k", client=http, requests_per_minute=0) as c:
            c.search_item_for_clip("son môi", limit=20, page_context="CAM=")
            c.query_affiliate_items([(10, 20), (30, 40)])

        self.assertEqual(seen[0], ("/v1/shopee/search_item_for_clip", {"keyword": "son môi", "limit": 20, "page_context": "CAM="}))
        self.assertEqual(seen[1], ("/v1/shopee/query_affiliate_items", {"items": [[10, 20], [30, 40]], "need_item_info": True}))

    def test_client_429_backoff_aborts_immediately_on_cancel(self) -> None:
        sleeps: List[float] = []
        checks = {"n": 0}

        def fake_sleep(sec: float) -> None:
            sleeps.append(sec)

        def cancel_after_first_sleep() -> bool:
            checks["n"] += 1
            return len(sleeps) >= 1

        def handler(_req: httpx.Request) -> httpx.Response:
            return httpx.Response(429, json={"detail": "Rate limit"})

        limiter = RateLimiter(requests_per_minute=0, sleeper=fake_sleep)
        http = httpx.Client(base_url="https://shopee-api.chocode.com.vn", transport=httpx.MockTransport(handler))
        with CrawlerClient(
            api_key="test-key",
            client=http,
            rate_limiter=limiter,
            rate_limit_retry_wait=20.0,
            rate_limit_retries=2,
        ) as c:
            with self.assertRaises(InterruptedError):
                c.get_category_tree(cancel_check=cancel_after_first_sleep)
        self.assertEqual(sleeps, [1.0])

    def test_video_index_endpoints_payloads(self) -> None:
        seen = []

        def handler(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content.decode("utf-8")) if req.content else None
            seen.append((req.method, req.url.path, dict(req.url.params), body))
            return httpx.Response(200, json={"code": 0, "data": {}})

        http = httpx.Client(base_url="https://shopee-api.chocode.com.vn", transport=httpx.MockTransport(handler))
        with CrawlerClient(api_key="k", client=http, requests_per_minute=0) as c:
            c.get_common_video_timeline(limit=15, page_no=2, page_context="ctx1")
            c.get_hashtag_videos("114326", limit=20, page_context="ctx2")
            c.recommend_video_hashtags(content="dogiadung", limit=10)
            c.get_user_most_viewed_videos([111, 222], limit=12, user_id=111)
            c.get_user_video_history_vv(limit=8)
            c.search_items("bình giữ nhiệt", limit=20, offset=20, sort_by="sales", order="desc")
            c.unisearch("áo thun nữ", limit=50, offset=0)

        self.assertEqual(seen[0], ("POST", "/v1/shopee/get_common_video_timeline", {}, {"limit": 15, "page_no": 2, "page_context": "ctx1"}))
        self.assertEqual(seen[1], ("GET", "/v1/shopee/get_hashtag_videos", {"hashtag_id": "114326", "limit": "20", "page_context": "ctx2"}, None))
        self.assertEqual(seen[2], ("GET", "/v1/shopee/recommend_video_hashtags", {"content": "dogiadung", "limit": "10"}, None))
        self.assertEqual(seen[3], ("POST", "/v1/shopee/get_user_most_viewed_videos", {}, {"user_id": 111, "req_user_ids": "111,222", "limit": 12}))
        self.assertEqual(seen[4], ("GET", "/v1/shopee/get_user_video_history_vv", {"limit": "8"}, None))
        self.assertEqual(seen[5], ("GET", "/v1/shopee/search_items", {"keyword": "bình giữ nhiệt", "limit": "20", "offset": "20", "sort_by": "sales", "order": "desc"}, None))
        self.assertEqual(seen[6], ("POST", "/v1/shopee/unisearch", {}, {"keyword": "áo thun nữ", "data": {"limit": 50, "offset": 0}}))


if __name__ == "__main__":
    unittest.main()
