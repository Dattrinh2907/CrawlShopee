"""Asyncio background worker for rate-limited product crawling and detail enrichment."""

from __future__ import annotations

import asyncio
import sqlite3
from typing import Any, Callable, Dict, List, Optional, Tuple

from crawler.client import DEFAULT_BASE_URL, CrawlerClient, RateLimiter
from crawler.db import Database


def _cdn_image_url(val: Optional[str]) -> Optional[str]:
    if not val:
        return None
    if val.startswith("http://") or val.startswith("https://"):
        return val
    return f"https://down-vn.img.susercontent.com/file/{val}"


def _passes_prefilter(product: Dict[str, Any], pre_filter: Dict[str, Any]) -> bool:
    if not pre_filter:
        return True
    price_min = pre_filter.get("price_min")
    price_max = pre_filter.get("price_max")
    min_comm = pre_filter.get("min_comm")
    min_stock = pre_filter.get("min_stock")
    if price_min is not None and float(product.get("price_vnd") or 0) < float(price_min):
        return False
    if price_max is not None and float(product.get("price_vnd") or 0) > float(price_max):
        return False
    if min_comm is not None and float(product.get("comm_percent") or 0) < float(min_comm):
        return False
    if min_stock is not None and int(product.get("stock") or 0) < int(min_stock):
        return False
    return True


class CrawlerWorker:
    """Runs crawl and detail-enrichment jobs sequentially under a shared RPM governor."""

    def __init__(
        self,
        db: Database,
        *,
        default_api_key: str = "",
        base_url: str = DEFAULT_BASE_URL,
        client_factory: Optional[Callable[[str, str, int], CrawlerClient]] = None,
        poll_interval_sec: float = 2.0,
    ) -> None:
        self.db = db
        self.default_api_key = default_api_key.strip()
        self.base_url = base_url
        self.client_factory = client_factory
        self.poll_interval_sec = poll_interval_sec

        initial_rpm = int(self.db.get_settings().get("requests_per_minute") or 8)
        self.rate_limiter = RateLimiter(requests_per_minute=initial_rpm)

        self._loop_task: Optional[asyncio.Task[None]] = None
        self._stop_event = asyncio.Event()
        self._wake_event = asyncio.Event()

    def _build_client(self, api_key: str, rpm: int) -> CrawlerClient:
        self.rate_limiter.update_rpm(rpm)
        if self.client_factory is not None:
            return self.client_factory(api_key, self.base_url, rpm)
        return CrawlerClient(
            api_key=api_key,
            base_url=self.base_url,
            requests_per_minute=rpm,
            rate_limiter=self.rate_limiter,
        )

    def _effective_api_key_and_rpm(self) -> Tuple[str, int]:
        cfg = self.db.get_settings(mask_secret_key=False)
        api_key = (str(cfg.get("api_key") or "") or self.default_api_key).strip()
        if not api_key:
            raise ValueError("Chưa cấu hình SHOPEE_API_KEY trong .env hoặc Cài đặt.")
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
        try:
            api_key, rpm = self._effective_api_key_and_rpm()
        except ValueError as exc:
            self._safe_log(job_id, "ERROR", str(exc))
            self.db.set_job_status(job_id, "failed", error_message=str(exc), allowed_from=["running"])
            return

        cancel_check = lambda: self._is_job_interrupted(job_id)
        try:
            with self._build_client(api_key, rpm) as client:
                if job["mode"] == "enrich_detail":
                    self._run_enrich_detail(client, job, cancel_check)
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

    def _run_enrich_detail(
        self,
        client: CrawlerClient,
        job: Dict[str, Any],
        cancel_check: Callable[[], bool],
    ) -> None:
        job_id = job["id"]
        targets = job["targets"]
        start_idx = int(job.get("completed_targets") or 0)
        saved_count = int(job.get("items_saved") or 0)
        self._safe_log(job_id, "INFO", f"Làm giàu chi tiết {len(targets) - start_idx} sản phẩm...")

        for idx in range(start_idx, len(targets)):
            if cancel_check():
                return
            t = targets[idx]
            sid, iid = int(t["shop_id"]), int(t["item_id"])
            try:
                det = client.get_item_detail(sid, iid, cancel_check=cancel_check)
                record = {
                    "shop_id": sid,
                    "item_id": iid,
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
                    "product_url": det.get("url_product") or f"https://shopee.vn/product/{sid}/{iid}",
                    "detail_enriched": True,
                }
                saved_count += self.db.upsert_products([record])
            except InterruptedError:
                raise
            except Exception as exc:
                self._safe_log(job_id, "WARN", f"Bỏ qua item {iid}: {exc}")

            self.db.update_crawl_progress(
                job_id,
                completed_targets=idx + 1,
                items_found=idx + 1,
                items_saved=saved_count,
            )

    def _enrich_and_save_page(
        self,
        client: CrawlerClient,
        job_id: int,
        page_items: List[Dict[str, Any]],
        enrich_detail: bool,
        pre_filter: Dict[str, Any],
        cancel_check: Callable[[], bool],
    ) -> int:
        if not page_items:
            return 0

        enriched_map: Dict[Tuple[int, int], Dict[str, Any]] = {}
        for offset in range(0, len(page_items), 20):
            if cancel_check():
                return 0
            chunk = page_items[offset : offset + 20]
            pairs = [(it["shop_id"], it["item_id"]) for it in chunk]
            aff_resp = client.query_affiliate_items(pairs, need_item_info=True, cancel_check=cancel_check)
            raw_aff = (aff_resp.get("data") or {}).get("items") or []
            for entry in raw_aff:
                if not isinstance(entry, dict):
                    continue
                aitem = entry.get("item") if isinstance(entry.get("item"), dict) else entry
                if not isinstance(aitem, dict) or not aitem.get("shop_id") or not aitem.get("item_id"):
                    continue
                enriched_map[(int(aitem["shop_id"]), int(aitem["item_id"]))] = aitem

        merged_items: List[Dict[str, Any]] = []
        for base in page_items:
            aitem = enriched_map.get((base["shop_id"], base["item_id"]))
            if aitem:
                if aitem.get("price") is not None:
                    base["price_vnd"] = round(float(aitem["price"]) / 100000.0, 0)
                base["stock"] = int(aitem.get("stock") or 0)
                base["sold"] = int(aitem.get("sold") or base["sold"])
                base["historical_sold"] = int(aitem.get("historical_sold") or base["sold"])
                base["ctime"] = aitem.get("ctime")
                base["discount"] = aitem.get("discount")
            merged_items.append(base)

        if enrich_detail:
            for base in merged_items:
                if cancel_check():
                    break
                if not _passes_prefilter(base, pre_filter):
                    continue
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
                    self._safe_log(job_id, "WARN", f"Bỏ qua detail item {base['item_id']}: {exc}")

        return self.db.upsert_products(merged_items)

    def _run_discovery_crawl(
        self,
        client: CrawlerClient,
        job: Dict[str, Any],
        cancel_check: Callable[[], bool],
    ) -> None:
        job_id = job["id"]
        targets = job["targets"]
        start_idx = int(job.get("completed_targets") or 0)
        pages_limit = max(1, int(job.get("pages_per_target") or 1))
        enrich_detail = bool(job.get("enrich_detail"))
        pre_filter = job.get("pre_filter") or {}

        total_found = int(job.get("items_found") or 0)
        total_saved = int(job.get("items_saved") or 0)

        for idx in range(start_idx, len(targets)):
            if cancel_check():
                return
            t = targets[idx]
            keyword = str(t.get("keyword") or "").strip()
            catid = t.get("catid")
            cat_name = t.get("cat_name") or keyword
            if not keyword:
                self.db.update_crawl_progress(job_id, completed_targets=idx + 1)
                continue

            self._safe_log(job_id, "INFO", f"[{idx + 1}/{len(targets)}] Đang cào từ khoá/ngành: '{keyword}'...")
            cursor = "0"
            seen_in_target: set[Tuple[int, int]] = set()
            target_saved = 0

            for _page in range(pages_limit):
                if cancel_check():
                    return
                resp = client.search_item_for_clip(
                    keyword=keyword,
                    limit=20,
                    page_context=cursor,
                    cancel_check=cancel_check,
                )
                data = resp.get("data") or {}
                raw_results = data.get("search_result") or []
                page_items: List[Dict[str, Any]] = []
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
                    page_items.append(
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

                if page_items:
                    total_found += len(page_items)
                    saved_now = self._enrich_and_save_page(
                        client,
                        job_id,
                        page_items,
                        enrich_detail,
                        pre_filter,
                        cancel_check,
                    )
                    target_saved += saved_now
                    total_saved += saved_now
                    self.db.update_crawl_progress(
                        job_id,
                        items_found=total_found,
                        items_saved=total_saved,
                    )

                if not data.get("has_more") or not data.get("next_page_context"):
                    break
                cursor = str(data["next_page_context"])

            self.db.update_crawl_progress(
                job_id,
                completed_targets=idx + 1,
                items_found=total_found,
                items_saved=total_saved,
            )
            self._safe_log(
                job_id,
                "INFO",
                f"      Lưu {target_saved} sản phẩm cho '{keyword}'.",
            )
