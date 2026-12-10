"""Rate-limited ChoCode Shopee API client for product discovery and enrichment."""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

import httpx


DEFAULT_BASE_URL = "https://shopee-api.chocode.com.vn"


class ChoCodeAPIError(RuntimeError):
    """Raised when ChoCode returns an HTTP or business-level error."""

    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        payload: Optional[Dict[str, Any]] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload or {}


class RateLimiter:
    """Thread-safe sliding-window rate limiter (requests per 60 seconds)."""

    def __init__(
        self,
        requests_per_minute: int = 8,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.requests_per_minute = max(0, int(requests_per_minute))
        self._clock = clock
        self._sleeper = sleeper
        self._timestamps: Deque[float] = deque()
        self._lock = threading.Lock()

    def update_rpm(self, rpm: int) -> None:
        with self._lock:
            self.requests_per_minute = max(0, int(rpm))

    def acquire(self, cancel_check: Optional[Callable[[], bool]] = None) -> None:
        """Block until a request slot is available inside the 60s window."""
        while True:
            if cancel_check and cancel_check():
                raise InterruptedError("Rate limiter interrupted by job pause/cancel.")
            with self._lock:
                rpm = self.requests_per_minute
                if rpm <= 0:
                    return
                now = self._clock()
                while self._timestamps and (now - self._timestamps[0]) >= 60.0:
                    self._timestamps.popleft()
                if len(self._timestamps) < rpm:
                    self._timestamps.append(now)
                    return
                wait_sec = max(0.05, 60.0 - (now - self._timestamps[0]))
            step = min(wait_sec, 1.0) if cancel_check else wait_sec
            self._sleeper(step)


class CrawlerClient:
    """HTTP wrapper for ChoCode category, clip search, affiliate batch, and detail endpoints."""

    def __init__(
        self,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
        *,
        requests_per_minute: int = 8,
        timeout: float = 60.0,
        rate_limit_retry_wait: float = 20.0,
        rate_limit_retries: int = 2,
        rate_limiter: Optional[RateLimiter] = None,
        client: Optional[httpx.Client] = None,
    ) -> None:
        if not api_key or not api_key.strip():
            raise ValueError("SHOPEE_API_KEY is required.")
        self.api_key = api_key.strip()
        self.base_url = base_url.rstrip("/")
        self.rate_limit_retry_wait = rate_limit_retry_wait
        self.rate_limit_retries = rate_limit_retries
        self.rate_limiter = rate_limiter or RateLimiter(requests_per_minute=requests_per_minute)
        self._owns_client = client is None
        self._client = client or httpx.Client(
            base_url=self.base_url,
            headers={"X-API-Key": self.api_key},
            timeout=timeout,
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> "CrawlerClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _sleep_backoff(
        self,
        total_wait: float,
        cancel_check: Optional[Callable[[], bool]],
    ) -> None:
        remaining = float(total_wait)
        while remaining > 0:
            if cancel_check and cancel_check():
                raise InterruptedError("HTTP 429 backoff interrupted by job pause/cancel.")
            step = min(remaining, 1.0)
            self.rate_limiter._sleeper(step)
            remaining -= step
        if cancel_check and cancel_check():
            raise InterruptedError("HTTP 429 backoff interrupted by job pause/cancel.")

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        headers = {"X-API-Key": self.api_key}
        response: Optional[httpx.Response] = None
        for attempt in range(self.rate_limit_retries + 1):
            self.rate_limiter.acquire(cancel_check=cancel_check)
            response = self._client.request(
                method,
                path,
                params=params,
                json=json_body,
                headers=headers,
            )
            if response.status_code == 429 and attempt < self.rate_limit_retries:
                if self.rate_limit_retry_wait > 0:
                    self._sleep_backoff(self.rate_limit_retry_wait * (attempt + 1), cancel_check)
                continue
            break

        assert response is not None
        try:
            payload = response.json()
        except ValueError as exc:
            raise ChoCodeAPIError(
                f"{method} {path} returned non-JSON (HTTP {response.status_code}): {response.text[:300]}",
                status_code=response.status_code,
            ) from exc

        if response.status_code >= 400:
            if isinstance(payload, dict):
                detail = payload.get("detail") or payload.get("message") or payload.get("msg") or response.text
                err_payload = payload
            else:
                detail = response.text
                err_payload = {}
            raise ChoCodeAPIError(
                f"{method} {path} failed (HTTP {response.status_code}): {detail}",
                status_code=response.status_code,
                payload=err_payload,
            )

        if isinstance(payload, dict):
            error_val = payload.get("error")
            code_val = payload.get("code")
            if error_val not in (None, 0):
                msg = payload.get("message") or payload.get("msg") or f"error={error_val}"
                raise ChoCodeAPIError(f"{method} {path} business error: {msg}", response.status_code, payload)
            if code_val not in (None, 0):
                msg = payload.get("msg") or payload.get("message") or f"code={code_val}"
                raise ChoCodeAPIError(f"{method} {path} business error: {msg}", response.status_code, payload)

        return payload

    def get_category_tree(self, cancel_check: Optional[Callable[[], bool]] = None) -> Dict[str, Any]:
        """Fetch Shopee Vietnam level 1-3 category tree."""
        return self._request("GET", "/v1/shopee/get_category_tree", cancel_check=cancel_check)

    def search_item_for_clip(
        self,
        keyword: str,
        limit: int = 20,
        page_context: str = "0",
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """Discover Shopee Video-eligible items with affiliate commission rates."""
        return self._request(
            "POST",
            "/v1/shopee/search_item_for_clip",
            json_body={"keyword": keyword, "limit": limit, "page_context": page_context},
            cancel_check=cancel_check,
        )

    def search_items(
        self,
        keyword: str,
        limit: int = 20,
        offset: int = 0,
        sort_by: str = "relevancy",
        order: str = "desc",
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """Search all general Shopee marketplace products by keyword."""
        return self._request(
            "GET",
            "/v1/shopee/search_items",
            params={
                "keyword": keyword,
                "limit": int(limit),
                "offset": int(offset),
                "sort_by": sort_by,
                "order": order,
            },
            cancel_check=cancel_check,
        )

    def unisearch(
        self,
        keyword: str,
        limit: int = 50,
        offset: int = 0,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """WAF-free global Shopee search returning up to 50-100 items with affiliate rates."""
        return self._request(
            "POST",
            "/v1/shopee/unisearch",
            json_body={"keyword": keyword, "data": {"limit": int(limit), "offset": int(offset)}},
            cancel_check=cancel_check,
        )

    def query_affiliate_items(
        self,
        items: List[Tuple[int, int]],
        need_item_info: bool = True,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """Batch-enrich stock, historical_sold, ctime, price, and discount for up to 20 items."""
        return self._request(
            "POST",
            "/v1/shopee/query_affiliate_items",
            json_body={
                "items": [[int(sid), int(iid)] for sid, iid in items],
                "need_item_info": need_item_info,
            },
            cancel_check=cancel_check,
        )

    def get_item_detail(
        self,
        shop_id: int,
        item_id: int,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """Fetch full product detail including category breadcrumbs, monthly_sold, and ratings."""
        return self._request(
            "GET",
            "/v1/shopee/get_item_detail",
            params={"shop_id": int(shop_id), "item_id": int(item_id)},
            cancel_check=cancel_check,
        )

    def get_common_video_timeline(
        self,
        limit: int = 20,
        page_no: int = 1,
        page_context: str = "",
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """Fetch trending Shopee Video timeline feed with views and tagged products."""
        return self._request(
            "POST",
            "/v1/shopee/get_common_video_timeline",
            json_body={"limit": int(limit), "page_no": int(page_no), "page_context": page_context},
            cancel_check=cancel_check,
        )

    def get_hashtag_videos(
        self,
        hashtag_id: str,
        limit: int = 20,
        page_context: str = "",
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """Fetch Shopee Video posts for a specific hashtag ID."""
        return self._request(
            "GET",
            "/v1/shopee/get_hashtag_videos",
            params={"hashtag_id": str(hashtag_id), "limit": int(limit), "page_context": page_context},
            cancel_check=cancel_check,
        )

    def recommend_video_hashtags(
        self,
        content: str = "shopee",
        limit: int = 20,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """Search trending Shopee Video hashtags and resolve numeric hashtag IDs."""
        return self._request(
            "GET",
            "/v1/shopee/recommend_video_hashtags",
            params={"content": content, "limit": int(limit)},
            cancel_check=cancel_check,
        )

    def get_user_most_viewed_videos(
        self,
        req_user_ids: List[int] | str,
        limit: int = 20,
        user_id: Optional[int] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """Fetch highest-view Shopee Video posts for one or more creator user IDs."""
        if isinstance(req_user_ids, (list, tuple)):
            uid_list = [int(u) for u in req_user_ids]
            ids_str = ",".join(str(u) for u in uid_list)
            primary_uid = int(user_id) if user_id is not None else (uid_list[0] if uid_list else 0)
        else:
            ids_str = str(req_user_ids).strip()
            first_part = next((p.strip() for p in ids_str.split(",") if p.strip().isdigit()), "0")
            primary_uid = int(user_id) if user_id is not None else int(first_part)
        return self._request(
            "POST",
            "/v1/shopee/get_user_most_viewed_videos",
            json_body={"user_id": primary_uid, "req_user_ids": ids_str, "limit": int(limit)},
            cancel_check=cancel_check,
        )

    def get_user_video_history_vv(
        self,
        limit: int = 20,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """Fetch suggested popular Shopee Video creators."""
        return self._request(
            "GET",
            "/v1/shopee/get_user_video_history_vv",
            params={"limit": int(limit)},
            cancel_check=cancel_check,
        )
