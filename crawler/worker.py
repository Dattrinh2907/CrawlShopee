"""Asyncio background worker for rate-limited product crawling and detail enrichment."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Dict, List, Optional, Tuple

from crawler.classifier import classify_product
from crawler.client import DEFAULT_BASE_URL, CrawlerClient, RateLimiter
from crawler.db import DEFAULT_OWNER_ID, Database, normalize_owner_id


def _cdn_image_url(val: Optional[str]) -> Optional[str]:
    if not val:
        return None
    if val.startswith("http://") or val.startswith("https://"):
        return val
    return f"https://down-vn.img.susercontent.com/file/{val}"


def parse_shopee_video_post(
    raw_entry: Any,
    *,
    source_type: str = "timeline",
    source_ref: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Normalize a Shopee Video post from timeline/hashtag/creator APIs into video + linked items."""
    if not isinstance(raw_entry, dict):
        return None
    post = raw_entry
    if "biz_data" in raw_entry and isinstance(raw_entry["biz_data"], str):
        try:
            post = json.loads(raw_entry["biz_data"])
        except ValueError:
            return None
    if not isinstance(post, dict):
        return None

    meta = post.get("meta") or {}
    post_id = str(meta.get("post_id") or raw_entry.get("biz_id") or "").strip()
    if not post_id:
        return None

    count_info = meta.get("count_info") or {}
    content = post.get("content") or {}
    video_info = content.get("video") or {}
    products_block = content.get("products") or {}

    linked_by_item: Dict[int, Dict[str, Any]] = {}
    anchor = products_block.get("anchor_product")
    if isinstance(anchor, dict) and anchor.get("item_id"):
        iid = int(anchor["item_id"])
        linked_by_item[iid] = {
            "shop_id": int(anchor.get("shop_id") or 0),
            "item_id": iid,
            "is_anchor": True,
        }
    for entry in products_block.get("item_list") or []:
        if not isinstance(entry, dict) or not entry.get("item_id"):
            continue
        iid = int(entry["item_id"])
        sid = int(entry.get("shop_id") or 0)
        if iid in linked_by_item:
            if sid and not linked_by_item[iid]["shop_id"]:
                linked_by_item[iid]["shop_id"] = sid
        else:
            linked_by_item[iid] = {"shop_id": sid, "item_id": iid, "is_anchor": False}

    return {
        "post_id": post_id,
        "user_id": int(meta.get("user_id") or 0),
        "user_name": str(meta.get("user_name") or "").strip() or None,
        "creator_nick": str(meta.get("shopee_nick_name") or "").strip() or None,
        "views": int(count_info.get("views") or 0),
        "likes": int(count_info.get("likes") or 0),
        "comments": int(count_info.get("comments") or 0),
        "caption": content.get("caption") or None,
        "video_url": video_info.get("url") or None,
        "cover_url": _cdn_image_url(video_info.get("cover")),
        "source_type": source_type,
        "source_ref": source_ref,
        "products": list(linked_by_item.values()),
    }


def _extract_search_result_items(
    raw_results: List[Any],
    seen_in_target: set[Tuple[int, int]],
    *,
    catid: Any,
    cat_name: str,
    keyword: str,
) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for entry in raw_results:
        if not isinstance(entry, dict):
            continue
        info = entry.get("item_info") or {}
        if not info.get("item_id") or not info.get("shop_id"):
            continue
        aff = info.get("affiliate") or {}
        sid = int(info["shop_id"])
        iid = int(info["item_id"])
        if (sid, iid) in seen_in_target:
            continue
        seen_in_target.add((sid, iid))
        comm_bps = int(aff.get("comm_rate") or 0)
        raw_price = info.get("price") or 0
        items.append(
            {
                "shop_id": sid,
                "item_id": iid,
                "name": info.get("name") or f"Item {iid}",
                "price_vnd": round(float(raw_price) / 100000.0, 0),
                "comm_rate_bps": comm_bps,
                "comm_percent": round(comm_bps / 1000.0, 2),
                "has_extra_commission": bool(aff.get("has_extra_commission")),
                "sold": int(info.get("sold") or 0),
                "image_url": _cdn_image_url(info.get("image")),
                "product_url": f"https://shopee.vn/product/{sid}/{iid}",
                "source_catid": int(catid) if catid is not None else None,
                "source_category_name": cat_name,
                "source_keyword": keyword,
            }
        )
    return items


def _fallback_subkeywords(keyword: str) -> List[str]:
    """Extract shorter fallback search phrases for multi-clause category names."""
    parts: List[str] = []
    for chunk in keyword.replace("&", ",").replace("/", ",").split(","):
        cleaned = chunk.strip()
        if len(cleaned) >= 2 and cleaned.lower() != keyword.strip().lower() and cleaned not in parts:
            parts.append(cleaned)
    # Prefer multi-word or substantial phrases first, preserving order for ties
    substantial = [p for p in parts if len(p) >= 4]
    return (substantial or parts)[:2]


def _passes_prefilter(
    product: Dict[str, Any],
    pre_filter: Dict[str, Any],
    *,
    thresholds: Any = None,
) -> bool:
    if not pre_filter:
        return True
    price_min = pre_filter.get("price_min")
    price_max = pre_filter.get("price_max")
    min_comm = pre_filter.get("min_comm")
    min_stock = pre_filter.get("min_stock")
    sold_min = pre_filter.get("sold_min")
    sold_max = pre_filter.get("sold_max")
    if price_min is not None and float(product.get("price_vnd") or 0) < float(price_min):
        return False
    if price_max is not None and float(product.get("price_vnd") or 0) > float(price_max):
        return False
    if min_comm is not None and float(product.get("comm_percent") or 0) < float(min_comm):
        return False
    if min_stock is not None and int(product.get("stock") or 0) < int(min_stock):
        return False
    if sold_min is not None and int(product.get("historical_sold") or 0) < int(sold_min):
        return False
    if sold_max is not None and int(product.get("historical_sold") or 0) > int(sold_max):
        return False
    req_segments = [s for s in (pre_filter.get("required_segments") or []) if s]
    if req_segments and thresholds is not None:
        tags, _ = classify_product(product, thresholds)
        if not any(seg in tags for seg in req_segments):
            return False
    return True


DEFAULT_PARALLEL_WORKERS = 10


class CrawlerWorker:
    """Runs crawl and detail-enrichment jobs with up to 10 parallel worker threads under a shared RPM governor."""

    def __init__(
        self,
        db: Database,
        *,
        default_api_key: str = "",
        allow_default_api_key: bool = True,
        base_url: str = DEFAULT_BASE_URL,
        client_factory: Optional[Callable[[str, str, int], CrawlerClient]] = None,
        poll_interval_sec: float = 2.0,
        max_workers: int = DEFAULT_PARALLEL_WORKERS,
    ) -> None:
        self.db = db
        self.default_api_key = default_api_key.strip()
        self.allow_default_api_key = allow_default_api_key
        self.base_url = base_url
        self.client_factory = client_factory
        self.poll_interval_sec = poll_interval_sec
        self.max_workers = max(1, int(max_workers))

        initial_rpm = int(self.db.get_settings().get("requests_per_minute") or 300)
        self.rate_limiter = RateLimiter(requests_per_minute=initial_rpm)

        self._loop_task: Optional[asyncio.Task[None]] = None
        self._stop_event = asyncio.Event()
        self._wake_event = asyncio.Event()

    def _build_client(self, api_key: str, rpm: int, *, fast_step: bool = False) -> CrawlerClient:
        self.rate_limiter.update_rpm(rpm)
        if self.client_factory is not None:
            return self.client_factory(api_key, self.base_url, rpm)
        if fast_step:
            return CrawlerClient(
                api_key=api_key,
                base_url=self.base_url,
                requests_per_minute=0,
                timeout=8.5,
                rate_limit_retries=0,
                rate_limiter=self.rate_limiter,
            )
        return CrawlerClient(
            api_key=api_key,
            base_url=self.base_url,
            requests_per_minute=rpm,
            rate_limiter=self.rate_limiter,
        )

    def _effective_api_key_and_rpm(
        self,
        owner_id: str = DEFAULT_OWNER_ID,
        override_api_key: Optional[str] = None,
    ) -> Tuple[str, int]:
        oid = normalize_owner_id(owner_id)
        cfg = self.db.get_settings(mask_secret_key=False, owner_id=oid)
        fallback = self.default_api_key if self.allow_default_api_key else ""
        api_key = ((override_api_key or "").strip() or str(cfg.get("api_key") or "").strip() or fallback).strip()
        if not api_key:
            raise ValueError("Chưa nạp ChoCode API Key cho tài khoản này.")
        rpm = int(cfg.get("requests_per_minute") or 8)
        return api_key, rpm

    def _safe_log(self, job_id: int, level: str, message: str) -> None:
        try:
            if self.db.get_crawl_job(job_id) is None:
                return
            self.db.append_log(job_id, level, message)
        except sqlite3.IntegrityError:
            pass

    async def start(self) -> None:
        self.db.recover_stale_running_jobs()
        self._stop_event.clear()
        if self._loop_task is None or self._loop_task.done():
            self._loop_task = asyncio.create_task(self._poll_loop())

    async def stop(self) -> None:
        self._stop_event.set()
        self._wake_event.set()
        if self._loop_task is not None:
            try:
                await self._loop_task
            except asyncio.CancelledError:
                pass
            self._loop_task = None

    def wake(self) -> None:
        self._wake_event.set()

    async def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            self._wake_event.clear()
            try:
                ran = await self.process_next_job_once()
                if ran:
                    continue
            except Exception:
                pass

            if self._stop_event.is_set():
                break
            try:
                await asyncio.wait_for(self._wake_event.wait(), timeout=self.poll_interval_sec)
            except asyncio.TimeoutError:
                continue

    def _is_job_interrupted(self, job_id: int) -> bool:
        if self._stop_event.is_set():
            return True
        job = self.db.get_crawl_job(job_id)
        return not job or job["status"] != "running"

    async def process_next_job_once(self) -> bool:
        """Claim and execute the next pending crawl job synchronously in a worker thread."""
        job = self.db.get_next_pending_job()
        if not job:
            return False
        if not self.db.set_job_status(job["id"], "running", allowed_from=["pending"]):
            return False

        await asyncio.to_thread(self._run_job_sync, job["id"])
        return True

    def _run_job_sync(self, job_id: int) -> None:
        job = self.db.get_crawl_job(job_id)
        if not job:
            return
        owner_id = normalize_owner_id(job.get("owner_id"))
        try:
            api_key, rpm = self._effective_api_key_and_rpm(owner_id=owner_id)
        except ValueError as exc:
            self._safe_log(job_id, "ERROR", str(exc))
            self.db.set_job_status(job_id, "failed", error_message=str(exc), allowed_from=["running"])
            return

        cancel_check = lambda: self._is_job_interrupted(job_id)
        try:
            with self._build_client(api_key, rpm) as client:
                if job["mode"] == "enrich_detail":
                    self._run_enrich_detail(client, job, cancel_check)
                elif job["mode"] == "video_index":
                    self._run_video_index(client, job, cancel_check)
                else:
                    self._run_discovery_crawl(client, job, cancel_check)

            if not self._is_job_interrupted(job_id):
                if self.db.set_job_status(job_id, "completed", allowed_from=["running"]):
                    self._safe_log(job_id, "INFO", "Hoàn tất tác vụ crawl.")
            else:
                latest = self.db.get_crawl_job(job_id)
                if latest:
                    self._safe_log(job_id, "WARN", f"Tác vụ đã dừng ở trạng thái '{latest['status']}'.")
        except InterruptedError:
            self._safe_log(job_id, "WARN", "Tác vụ đã tạm dừng/huỷ theo yêu cầu.")
        except Exception as exc:
            err = str(exc).strip() or exc.__class__.__name__
            self._safe_log(job_id, "ERROR", err)
            if not self._is_job_interrupted(job_id):
                self.db.set_job_status(job_id, "failed", error_message=err, allowed_from=["running"])

    @staticmethod
    def _fetch_detail_record(
        client: CrawlerClient,
        shop_id: int,
        item_id: int,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        det = client.get_item_detail(shop_id, item_id, cancel_check=cancel_check)
        return {
            "shop_id": int(shop_id),
            "item_id": int(item_id),
            "name": det.get("name"),
            "price_vnd": det.get("price_vnd"),
            "sold": det.get("sold"),
            "historical_sold": det.get("historical_sold"),
            "monthly_sold": det.get("monthly_sold"),
            "stock": det.get("stock"),
            "rating_star": det.get("rating_star"),
            "rating_count": det.get("rating_count"),
            "shop_location": det.get("shop_location"),
            "categories": det.get("categories") or [],
            "image_url": _cdn_image_url(det.get("image")),
            "product_url": det.get("url_product") or f"https://shopee.vn/product/{int(shop_id)}/{int(item_id)}",
            "detail_enriched": True,
        }

    def _run_enrich_detail(
        self,
        client: CrawlerClient,
        job: Dict[str, Any],
        cancel_check: Callable[[], bool],
    ) -> None:
        job_id = job["id"]
        owner_id = normalize_owner_id(job.get("owner_id"))
        targets = job["targets"]
        start_idx = int(job.get("completed_targets") or 0)
        remaining = targets[start_idx:]
        if not remaining:
            return
        completed_count = start_idx
        found_count = int(job.get("items_found") or start_idx)
        saved_count = int(job.get("items_saved") or 0)
        progress_lock = threading.Lock()
        workers = min(self.max_workers, len(remaining))
        self._safe_log(job_id, "INFO", f"Làm giàu chi tiết {len(remaining)} sản phẩm ({workers} luồng song song)...")

        def _enrich_one(t: Dict[str, Any]) -> None:
            nonlocal completed_count, found_count, saved_count
            if cancel_check():
                return
            sid, iid = int(t["shop_id"]), int(t["item_id"])
            saved_delta = 0
            try:
                record = self._fetch_detail_record(client, sid, iid, cancel_check)
                saved_delta = self.db.upsert_products([record], owner_id=owner_id)
            except InterruptedError:
                raise
            except Exception as exc:
                self._safe_log(job_id, "WARN", f"Bỏ qua item {iid}: {exc}")

            with progress_lock:
                completed_count += 1
                found_count += 1
                saved_count += saved_delta
                self.db.update_crawl_progress(
                    job_id,
                    completed_targets=completed_count,
                    items_found=found_count,
                    items_saved=saved_count,
                )

        if workers <= 1:
            for t in remaining:
                if cancel_check():
                    return
                _enrich_one(t)
            return

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(_enrich_one, t) for t in remaining]
            for fut in as_completed(futures):
                fut.result()

    def _enrich_and_save_page(
        self,
        client: CrawlerClient,
        job_id: Optional[int],
        page_items: List[Dict[str, Any]],
        enrich_detail: bool,
        pre_filter: Dict[str, Any],
        cancel_check: Callable[[], bool],
        *,
        owner_id: str = DEFAULT_OWNER_ID,
    ) -> List[Dict[str, Any]]:
        if not page_items:
            return []
        oid = normalize_owner_id(owner_id)

        crawl_source = str(pre_filter.get("crawl_source") or "affiliate_clip")
        enrich_affiliate = pre_filter.get("enrich_affiliate", True)
        enriched_map: Dict[Tuple[int, int], Dict[str, Any]] = {}
        if enrich_affiliate:
            chunks = [page_items[i : i + 20] for i in range(0, len(page_items), 20)]

            def _fetch_aff_chunk(chunk: List[Dict[str, Any]]) -> Dict[Tuple[int, int], Dict[str, Any]]:
                if cancel_check():
                    return {}
                pairs = [(it["shop_id"], it["item_id"]) for it in chunk]
                try:
                    aff_resp = client.query_affiliate_items(pairs, need_item_info=True, cancel_check=cancel_check)
                    raw_aff = (aff_resp.get("data") or {}).get("items") or []
                except InterruptedError:
                    raise
                except Exception as exc:
                    if crawl_source != "all":
                        raise
                    if job_id is not None:
                        self._safe_log(job_id, "WARN", f"Bỏ qua query_affiliate_items cho lô {len(pairs)} SP: {exc}")
                    raw_aff = []
                out: Dict[Tuple[int, int], Dict[str, Any]] = {}
                for entry in raw_aff:
                    if not isinstance(entry, dict):
                        continue
                    aitem = entry.get("item") if isinstance(entry.get("item"), dict) else entry
                    if not isinstance(aitem, dict) or not aitem.get("shop_id") or not aitem.get("item_id"):
                        continue
                    out[(int(aitem["shop_id"]), int(aitem["item_id"]))] = aitem
                return out

            aff_workers = min(self.max_workers, len(chunks))
            if aff_workers <= 1:
                for ch in chunks:
                    enriched_map.update(_fetch_aff_chunk(ch))
            else:
                with ThreadPoolExecutor(max_workers=aff_workers) as pool:
                    futures = [pool.submit(_fetch_aff_chunk, ch) for ch in chunks]
                    for fut in as_completed(futures):
                        enriched_map.update(fut.result())

        merged_items: List[Dict[str, Any]] = []
        for base in page_items:
            aitem = enriched_map.get((base["shop_id"], base["item_id"]))
            if aitem:
                if aitem.get("price") is not None:
                    base["price_vnd"] = round(float(aitem["price"]) / 100000.0, 0)
                if crawl_source != "all" or aitem.get("stock") is not None:
                    aff_stock = int(aitem.get("stock") or 0)
                    if crawl_source != "all" or aff_stock > 0 or not base.get("stock"):
                        base["stock"] = aff_stock
                if aitem.get("sold") is not None:
                    base["sold"] = int(aitem.get("sold") or base.get("sold") or 0)
                if aitem.get("historical_sold") is not None:
                    aff_hist = int(aitem.get("historical_sold") or 0)
                    base["historical_sold"] = aff_hist if (crawl_source != "all" or aff_hist > 0) else (base.get("historical_sold") or base.get("sold") or 0)
                elif "historical_sold" not in base:
                    base["historical_sold"] = base.get("sold") or 0
                base["ctime"] = aitem.get("ctime")
                base["discount"] = aitem.get("discount")
            elif "historical_sold" not in base:
                base["historical_sold"] = base.get("sold") or 0
            merged_items.append(base)

        thresholds = self.db.get_thresholds(owner_id=oid) if (enrich_detail or pre_filter.get("filter_on_save")) else None

        if pre_filter.get("filter_on_save"):
            merged_items = [
                item for item in merged_items if _passes_prefilter(item, pre_filter, thresholds=thresholds)
            ]

        if enrich_detail:
            detail_candidates = [
                base
                for base in merged_items
                if pre_filter.get("filter_on_save") or _passes_prefilter(base, pre_filter, thresholds=thresholds)
            ]

            def _enrich_one_detail(base: Dict[str, Any]) -> None:
                if cancel_check():
                    return
                try:
                    det = client.get_item_detail(base["shop_id"], base["item_id"], cancel_check=cancel_check)
                    base["monthly_sold"] = det.get("monthly_sold")
                    base["rating_star"] = det.get("rating_star")
                    base["rating_count"] = det.get("rating_count")
                    base["shop_location"] = det.get("shop_location")
                    base["categories"] = det.get("categories") or []
                    base["detail_enriched"] = True
                except InterruptedError:
                    raise
                except Exception as exc:
                    if job_id is not None:
                        self._safe_log(job_id, "WARN", f"Bỏ qua detail item {base['item_id']}: {exc}")

            det_workers = min(self.max_workers, len(detail_candidates))
            if det_workers <= 1:
                for base in detail_candidates:
                    if cancel_check():
                        break
                    _enrich_one_detail(base)
            else:
                with ThreadPoolExecutor(max_workers=det_workers) as pool:
                    futures = [pool.submit(_enrich_one_detail, base) for base in detail_candidates]
                    for fut in as_completed(futures):
                        fut.result()

        if not merged_items:
            return []
        self.db.upsert_products(merged_items, owner_id=oid)
        return self.db.get_products_by_shop_items(
            [(int(it["shop_id"]), int(it["item_id"])) for it in merged_items],
            owner_id=oid,
        )

    def _fetch_single_search_page(
        self,
        client: CrawlerClient,
        *,
        keyword: str,
        catid: Any,
        cat_name: str,
        crawl_source: str,
        search_sort_by: str,
        cursor: str,
        offset: int,
        seen_in_target: set[Tuple[int, int]],
        cancel_check: Callable[[], bool],
    ) -> Tuple[List[Dict[str, Any]], bool, str, int]:
        page_items: List[Dict[str, Any]] = []
        if crawl_source == "all":
            resp = client.search_items(
                keyword=keyword,
                limit=20,
                offset=offset,
                sort_by=search_sort_by,
                cancel_check=cancel_check,
            )
            raw_items = resp.get("items") or (resp.get("data") or {}).get("items") or []
            for info in raw_items:
                if not isinstance(info, dict) or not info.get("item_id") or not info.get("shop_id"):
                    continue
                sid = int(info["shop_id"])
                iid = int(info["item_id"])
                if (sid, iid) in seen_in_target:
                    continue
                seen_in_target.add((sid, iid))
                price_vnd = info.get("price_vnd")
                if price_vnd is None:
                    price_vnd = round(float(info.get("price") or 0) / 100000.0, 0)
                page_items.append(
                    {
                        "shop_id": sid,
                        "item_id": iid,
                        "name": info.get("name") or f"Item {iid}",
                        "price_vnd": float(price_vnd or 0),
                        "comm_rate_bps": 0,
                        "comm_percent": 0.0,
                        "has_extra_commission": False,
                        "sold": int(info.get("sold") or 0),
                        "historical_sold": int(info.get("historical_sold") or info.get("sold") or 0),
                        "stock": int(info.get("stock") or 0),
                        "rating_star": info.get("rating_star"),
                        "rating_count": info.get("rating_count"),
                        "shop_location": info.get("shop_location"),
                        "categories": info.get("categories") or [],
                        "image_url": _cdn_image_url(info.get("image")),
                        "product_url": info.get("url_product") or f"https://shopee.vn/product/{sid}/{iid}",
                        "source_catid": int(catid) if catid is not None else None,
                        "source_category_name": cat_name,
                        "source_keyword": keyword,
                    }
                )
            next_offset = offset + len(raw_items)
            has_more_page = not bool(resp.get("nomore")) and len(raw_items) > 0
            return page_items, has_more_page, cursor, next_offset

        if crawl_source == "unisearch":
            resp = client.unisearch(
                keyword=keyword,
                limit=50,
                offset=offset,
                cancel_check=cancel_check,
            )
            data = resp.get("data") or {}
            raw_results = data.get("search_result") or []
            page_items = _extract_search_result_items(
                raw_results,
                seen_in_target,
                catid=catid,
                cat_name=cat_name,
                keyword=keyword,
            )
            next_off = data.get("offset")
            next_offset = int(next_off) if next_off is not None else (offset + len(raw_results))
            has_more_page = bool(data.get("has_more")) and len(raw_results) > 0
            return page_items, has_more_page, cursor, next_offset

        resp = client.search_item_for_clip(
            keyword=keyword,
            limit=20,
            page_context=cursor,
            cancel_check=cancel_check,
        )
        data = resp.get("data") or {}
        raw_results = data.get("search_result") or []
        page_items = _extract_search_result_items(
            raw_results,
            seen_in_target,
            catid=catid,
            cat_name=cat_name,
            keyword=keyword,
        )
        has_more_page = bool(data.get("has_more") and data.get("next_page_context"))
        next_cursor = str(data.get("next_page_context") or "")
        return page_items, has_more_page, next_cursor, offset

    def _crawl_keyword_pages(
        self,
        client: CrawlerClient,
        job_id: int,
        *,
        owner_id: str,
        keyword: str,
        catid: Any,
        cat_name: str,
        pages_limit: int,
        enrich_detail: bool,
        pre_filter: Dict[str, Any],
        seen_in_target: set[Tuple[int, int]],
        total_found: int,
        total_saved: int,
        cancel_check: Callable[[], bool],
        on_page_saved: Optional[Callable[[int, int], None]] = None,
        should_stop: Optional[Callable[[], bool]] = None,
    ) -> Tuple[int, int, int]:
        crawl_source = str(pre_filter.get("crawl_source") or "affiliate_clip")
        search_sort_by = str(pre_filter.get("search_sort_by") or "relevancy")
        cursor = "0"
        offset = 0
        target_saved = 0

        for _page in range(pages_limit):
            if cancel_check() or (should_stop is not None and should_stop()):
                return total_found, total_saved, target_saved
            page_items, has_more_page, cursor, offset = self._fetch_single_search_page(
                client,
                keyword=keyword,
                catid=catid,
                cat_name=cat_name,
                crawl_source=crawl_source,
                search_sort_by=search_sort_by,
                cursor=cursor,
                offset=offset,
                seen_in_target=seen_in_target,
                cancel_check=cancel_check,
            )

            if page_items:
                found_now = len(page_items)
                total_found += found_now
                saved_items = self._enrich_and_save_page(
                    client,
                    job_id,
                    page_items,
                    enrich_detail,
                    pre_filter,
                    cancel_check,
                    owner_id=owner_id,
                )
                saved_now = len(saved_items)
                target_saved += saved_now
                total_saved += saved_now
                if on_page_saved is not None:
                    on_page_saved(found_now, saved_now)
                else:
                    self.db.update_crawl_progress(
                        job_id,
                        items_found=total_found,
                        items_saved=total_saved,
                    )

            if not has_more_page:
                break

        return total_found, total_saved, target_saved

    def _run_discovery_crawl(
        self,
        client: CrawlerClient,
        job: Dict[str, Any],
        cancel_check: Callable[[], bool],
    ) -> None:
        job_id = job["id"]
        owner_id = normalize_owner_id(job.get("owner_id"))
        targets = job["targets"]
        start_idx = int(job.get("completed_targets") or 0)
        remaining = targets[start_idx:]
        if not remaining:
            return
        pages_limit = max(1, int(job.get("pages_per_target") or 1))
        enrich_detail = bool(job.get("enrich_detail"))
        pre_filter = job.get("pre_filter") or {}
        max_items = max(0, int(pre_filter.get("max_items") or 0))
        if max_items:
            pages_limit = 5000

        progress_lock = threading.Lock()
        completed_count = start_idx
        total_found = int(job.get("items_found") or 0)
        total_saved = int(job.get("items_saved") or 0)
        workers = min(self.max_workers, len(remaining))
        crawl_source = str(pre_filter.get("crawl_source") or "affiliate_clip")
        self._safe_log(
            job_id,
            "INFO",
            f"Bắt đầu cào {len(remaining)} mục tiêu ({crawl_source}) bằng {workers} luồng song song...",
        )

        def _reached_quota() -> bool:
            return bool(max_items) and total_saved >= max_items

        def _on_page_saved(found_delta: int, saved_delta: int) -> None:
            nonlocal total_found, total_saved
            with progress_lock:
                total_found += found_delta
                total_saved += saved_delta
                self.db.update_crawl_progress(
                    job_id,
                    items_found=total_found,
                    items_saved=total_saved,
                )

        def _process_target(idx: int, t: Dict[str, Any]) -> None:
            nonlocal completed_count
            if cancel_check() or _reached_quota():
                return
            keyword = str(t.get("keyword") or "").strip()
            catid = t.get("catid")
            cat_name = t.get("cat_name") or keyword
            if not keyword:
                with progress_lock:
                    completed_count += 1
                    self.db.update_crawl_progress(job_id, completed_targets=completed_count)
                return

            self._safe_log(job_id, "INFO", f"[{idx + 1}/{len(targets)}] Đang cào ({crawl_source}): '{keyword}'...")
            seen_in_target: set[Tuple[int, int]] = set()
            _, _, target_saved = self._crawl_keyword_pages(
                client,
                job_id,
                owner_id=owner_id,
                keyword=keyword,
                catid=catid,
                cat_name=cat_name,
                pages_limit=pages_limit,
                enrich_detail=enrich_detail,
                pre_filter=pre_filter,
                seen_in_target=seen_in_target,
                total_found=0,
                total_saved=0,
                cancel_check=cancel_check,
                on_page_saved=_on_page_saved,
                should_stop=_reached_quota,
            )

            if target_saved == 0 and not seen_in_target and not cancel_check():
                for sub_kw in _fallback_subkeywords(keyword):
                    self._safe_log(job_id, "INFO", f"      Không thấy kết quả cho '{keyword}', thử tách từ khoá '{sub_kw}'...")
                    _, _, sub_saved = self._crawl_keyword_pages(
                        client,
                        job_id,
                        owner_id=owner_id,
                        keyword=sub_kw,
                        catid=catid,
                        cat_name=cat_name,
                        pages_limit=pages_limit,
                        enrich_detail=enrich_detail,
                        pre_filter=pre_filter,
                        seen_in_target=seen_in_target,
                        total_found=0,
                        total_saved=0,
                        cancel_check=cancel_check,
                        on_page_saved=_on_page_saved,
                        should_stop=_reached_quota,
                    )
                    target_saved += sub_saved
                    if target_saved > 0:
                        break

            if cancel_check():
                return
            with progress_lock:
                completed_count += 1
                self.db.update_crawl_progress(
                    job_id,
                    completed_targets=completed_count,
                    items_found=total_found,
                    items_saved=total_saved,
                )
            self._safe_log(job_id, "INFO", f"      Lưu {target_saved} sản phẩm cho '{keyword}'.")
            if _reached_quota():
                self._safe_log(job_id, "INFO", f"Đã đạt chỉ tiêu {max_items} SP, dừng cào.")

        if workers <= 1:
            for offset_idx, t in enumerate(remaining):
                if cancel_check():
                    return
                _process_target(start_idx + offset_idx, t)
            return

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(_process_target, start_idx + offset_idx, t) for offset_idx, t in enumerate(remaining)]
            for fut in as_completed(futures):
                fut.result()
        if _reached_quota() and not cancel_check():
            self.db.update_crawl_progress(job_id, completed_targets=len(targets))

    def _run_video_index(
        self,
        client: CrawlerClient,
        job: Dict[str, Any],
        cancel_check: Callable[[], bool],
    ) -> None:
        """Scan Shopee Video feeds/hashtags/creators and sync max-view stats onto products."""
        job_id = job["id"]
        owner_id = normalize_owner_id(job.get("owner_id"))
        targets = job["targets"]
        start_idx = int(job.get("completed_targets") or 0)
        pages_limit = max(1, int(job.get("pages_per_target") or 1))
        total_videos = int(job.get("items_found") or 0)
        total_saved = int(job.get("items_saved") or 0)

        for idx in range(start_idx, len(targets)):
            if cancel_check():
                return
            t = targets[idx]
            kind = str(t.get("kind") or "timeline")
            batch_videos: List[Dict[str, Any]] = []

            try:
                if kind == "timeline":
                    self._safe_log(job_id, "INFO", f"[{idx + 1}/{len(targets)}] Đang quét bảng tin Shopee Video ({pages_limit} trang)...")
                    page_ctx = ""
                    for page_no in range(1, pages_limit + 1):
                        if cancel_check():
                            return
                        vids, has_more, page_ctx, _ = self._fetch_video_step_with_client(
                            client, kind="timeline", page_no=page_no, page_context=page_ctx, cancel_check=cancel_check
                        )
                        batch_videos.extend(vids)
                        if not has_more:
                            break

                elif kind == "hashtag":
                    raw_tag = str(t.get("hashtag") or t.get("hashtag_id") or "").strip().lstrip("#")
                    if raw_tag:
                        hid = raw_tag
                        page_ctx = ""
                        for page_idx in range(pages_limit):
                            if cancel_check():
                                return
                            vids, has_more, page_ctx, resolved_hid = self._fetch_video_step_with_client(
                                client,
                                kind="hashtag",
                                hashtag=hid,
                                page_context=page_ctx,
                                cancel_check=cancel_check,
                            )
                            if not resolved_hid:
                                if page_idx == 0:
                                    self._safe_log(job_id, "WARN", f"Không tìm thấy hashtag_id cho '#{raw_tag}'.")
                                break
                            if page_idx == 0:
                                hid = resolved_hid
                                self._safe_log(job_id, "INFO", f"[{idx + 1}/{len(targets)}] Đang quét hashtag #{raw_tag} (ID {hid})...")
                            batch_videos.extend(vids)
                            if not has_more or not page_ctx:
                                break

                elif kind == "creator_batch":
                    raw_ids = [int(u) for u in (t.get("user_ids") or []) if str(u).strip().isdigit()]
                    if raw_ids:
                        self._safe_log(job_id, "INFO", f"[{idx + 1}/{len(targets)}] Đang quét top video của {len(raw_ids)} creator ({raw_ids})...")
                        vids, _, _, _ = self._fetch_video_step_with_client(
                            client, kind="creator_batch", user_ids=raw_ids, cancel_check=cancel_check
                        )
                        batch_videos.extend(vids)
            except InterruptedError:
                raise
            except Exception as exc:
                self._safe_log(job_id, "WARN", f"Bỏ qua nguồn video '{kind}': {exc}")

            if batch_videos:
                total_videos += len(batch_videos)
                saved_v, matched_p = self.db.upsert_creator_videos(batch_videos, owner_id=owner_id)
                total_saved += saved_v
                self._safe_log(
                    job_id,
                    "INFO",
                    f"      Đã lưu {saved_v} video (cập nhật khớp {matched_p} sản phẩm trong kho).",
                )

            self.db.update_crawl_progress(
                job_id,
                completed_targets=idx + 1,
                items_found=total_videos,
                items_saved=total_saved,
            )

    @staticmethod
    def _fetch_video_step_with_client(
        client: CrawlerClient,
        *,
        kind: str,
        hashtag: str = "",
        user_ids: Optional[List[int]] = None,
        page_no: int = 1,
        page_context: str = "",
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Tuple[List[Dict[str, Any]], bool, str, str]:
        videos: List[Dict[str, Any]] = []
        if kind == "timeline":
            resp = client.get_common_video_timeline(
                limit=20, page_no=page_no, page_context=page_context, cancel_check=cancel_check
            )
            data = resp.get("data") or {}
            for raw in data.get("list") or []:
                parsed = parse_shopee_video_post(raw, source_type="timeline", source_ref=f"page:{page_no}")
                if parsed:
                    videos.append(parsed)
            page_info = data.get("page") or {}
            return videos, bool(page_info.get("has_more")), str(page_info.get("page_context") or ""), ""

        if kind == "hashtag":
            raw_tag = str(hashtag or "").strip().lstrip("#")
            if not raw_tag:
                return [], False, "", ""
            hid = raw_tag
            if not raw_tag.isdigit():
                rec = client.recommend_video_hashtags(content=raw_tag, limit=5, cancel_check=cancel_check)
                tag_list = (rec.get("data") or {}).get("list") or []
                if tag_list and tag_list[0].get("hashtag_id"):
                    hid = str(tag_list[0]["hashtag_id"])
                else:
                    return [], False, "", ""
            resp = client.get_hashtag_videos(
                hashtag_id=hid, limit=20, page_context=page_context, cancel_check=cancel_check
            )
            data = resp.get("data") or {}
            for raw in data.get("list") or []:
                parsed = parse_shopee_video_post(raw, source_type="hashtag", source_ref=hid)
                if parsed:
                    videos.append(parsed)
            next_ctx = str(data.get("next_page_context") or data.get("page_context") or "")
            return videos, bool(data.get("has_more") and next_ctx), next_ctx, hid

        raw_ids = [int(u) for u in (user_ids or []) if str(u).strip().isdigit()]
        if not raw_ids:
            return [], False, "", ""
        resp = client.get_user_most_viewed_videos(raw_ids, limit=20, cancel_check=cancel_check)
        for user_entry in (resp.get("data") or {}).get("list") or []:
            if not isinstance(user_entry, dict):
                continue
            uid = user_entry.get("user_id")
            for raw in user_entry.get("posts") or []:
                parsed = parse_shopee_video_post(raw, source_type="creator", source_ref=str(uid or ""))
                if parsed:
                    videos.append(parsed)
        return videos, False, "", ""

    # --- Synchronous Single-Step Methods (Vercel Serverless Compatible) ---

    def run_crawl_step(
        self,
        *,
        owner_id: str,
        override_api_key: Optional[str] = None,
        keyword: str,
        catid: Any = None,
        cat_name: Optional[str] = None,
        cursor: str = "0",
        offset: int = 0,
        crawl_source: str = "unisearch",
        enrich_affiliate: bool = True,
        enrich_detail: bool = False,
        pre_filter: Optional[Dict[str, Any]] = None,
        is_first_page: bool = True,
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(owner_id)
        api_key, _ = self._effective_api_key_and_rpm(owner_id=oid, override_api_key=override_api_key)
        pf = dict(pre_filter or {})
        pf["crawl_source"] = crawl_source
        pf["enrich_affiliate"] = enrich_affiliate
        active_kw = keyword.strip()
        resolved_cat_name = (cat_name or active_kw).strip()
        seen: set[Tuple[int, int]] = set()
        noop_cancel = lambda: False

        with self._build_client(api_key, 0, fast_step=True) as client:
            page_items, has_more, next_cursor, next_offset = self._fetch_single_search_page(
                client,
                keyword=active_kw,
                catid=catid,
                cat_name=resolved_cat_name,
                crawl_source=crawl_source,
                search_sort_by=str(pf.get("search_sort_by") or "relevancy"),
                cursor=cursor,
                offset=offset,
                seen_in_target=seen,
                cancel_check=noop_cancel,
            )
            if is_first_page and not page_items:
                for sub_kw in _fallback_subkeywords(active_kw)[:1]:
                    sub_items, has_more, next_cursor, next_offset = self._fetch_single_search_page(
                        client,
                        keyword=sub_kw,
                        catid=catid,
                        cat_name=resolved_cat_name,
                        crawl_source=crawl_source,
                        search_sort_by=str(pf.get("search_sort_by") or "relevancy"),
                        cursor="0",
                        offset=0,
                        seen_in_target=seen,
                        cancel_check=noop_cancel,
                    )
                    if sub_items:
                        page_items = sub_items
                        active_kw = sub_kw
                        break
            saved_items = self._enrich_and_save_page(
                client,
                None,
                page_items,
                enrich_detail,
                pf,
                noop_cancel,
                owner_id=oid,
            )
        return {
            "items": saved_items,
            "found": len(page_items),
            "saved": len(saved_items),
            "has_more": has_more,
            "next_cursor": next_cursor,
            "next_offset": next_offset,
            "active_keyword": active_kw,
        }

    def run_video_index_step(
        self,
        *,
        owner_id: str,
        override_api_key: Optional[str] = None,
        kind: str = "timeline",
        hashtag: str = "",
        user_ids: Optional[List[int]] = None,
        page_no: int = 1,
        page_context: str = "",
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(owner_id)
        api_key, _ = self._effective_api_key_and_rpm(owner_id=oid, override_api_key=override_api_key)
        with self._build_client(api_key, 0, fast_step=True) as client:
            videos, has_more, next_ctx, resolved_hid = self._fetch_video_step_with_client(
                client,
                kind=kind,
                hashtag=hashtag,
                user_ids=user_ids,
                page_no=page_no,
                page_context=page_context,
                cancel_check=lambda: False,
            )
        saved_v, matched_p = self.db.upsert_creator_videos(videos, owner_id=oid) if videos else (0, 0)
        affected_items: List[Dict[str, Any]] = []
        if videos:
            pairs = [
                (int(link.get("shop_id") or 0), int(link["item_id"]))
                for v in videos
                for link in (v.get("products") or [])
                if link.get("item_id")
            ]
            # Fetch any matching products in owner's DB so client workspace can sync updated max_video_views
            if pairs:
                affected_items = self.db.query_products(owner_id=oid, limit=500)["items"]
        return {
            "videos": videos,
            "videos_saved": saved_v,
            "matched_products": matched_p,
            "affected_items": affected_items,
            "has_more": has_more,
            "next_page_context": next_ctx,
            "next_page_no": page_no + 1,
            "resolved_hashtag_id": resolved_hid,
        }

    def run_detail_step(
        self,
        *,
        owner_id: str,
        override_api_key: Optional[str] = None,
        items: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(owner_id)
        api_key, _ = self._effective_api_key_and_rpm(owner_id=oid, override_api_key=override_api_key)
        records: List[Dict[str, Any]] = []
        errors: List[str] = []
        with self._build_client(api_key, 0, fast_step=True) as client:
            for entry in items[:10]:
                sid = int(entry["shop_id"])
                iid = int(entry["item_id"])
                try:
                    records.append(self._fetch_detail_record(client, sid, iid))
                except Exception as exc:
                    errors.append(f"{iid}: {exc}")
        if records:
            self.db.upsert_products(records, owner_id=oid)
        saved_items = self.db.get_products_by_shop_items(
            [(int(r["shop_id"]), int(r["item_id"])) for r in records],
            owner_id=oid,
        )
        return {"items": saved_items, "saved": len(saved_items), "errors": errors}

    def run_affiliate_step(
        self,
        *,
        owner_id: str,
        override_api_key: Optional[str] = None,
        items: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(owner_id)
        api_key, _ = self._effective_api_key_and_rpm(owner_id=oid, override_api_key=override_api_key)
        batch = items[:20]
        if not batch:
            return {"items": [], "saved": 0}
        with self._build_client(api_key, 0, fast_step=True) as client:
            records = client.query_affiliate_items(batch)
        merged: List[Dict[str, Any]] = []
        by_key = {(int(r["shop_id"]), int(r["item_id"])): r for r in records}
        for raw in batch:
            key = (int(raw.get("shop_id") or 0), int(raw.get("item_id") or 0))
            rec = dict(raw)
            if key in by_key:
                for k, v in by_key[key].items():
                    if v is not None and v != "" and v != []:
                        rec[k] = v
            merged.append(rec)
        if merged:
            self.db.upsert_products(merged, owner_id=oid)
        saved_items = self.db.get_products_by_shop_items(
            [(int(r["shop_id"]), int(r["item_id"])) for r in merged],
            owner_id=oid,
        )
        return {"items": saved_items, "saved": len(saved_items)}
