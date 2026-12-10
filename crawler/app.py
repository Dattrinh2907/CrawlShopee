"""FastAPI backend and static Web UI host for Shopee Product Crawler."""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from crawler.client import DEFAULT_BASE_URL, ChoCodeAPIError, CrawlerClient
from crawler.db import INTERNAL_ACCOUNT_IDS, Database, normalize_owner_id
from crawler.worker import CrawlerWorker

PROJECT_ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = Path(__file__).resolve().parent / "static"


class ProfileLoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)


class SettingsUpdateRequest(BaseModel):
    api_key: Optional[str] = None
    requests_per_minute: Optional[int] = Field(default=None, ge=0, le=600)
    best_seller_min_sold: Optional[int] = Field(default=None, ge=1)
    new_days: Optional[int] = Field(default=None, ge=1, le=3650)
    niche_min_sold: Optional[int] = Field(default=None, ge=0)
    niche_max_sold: Optional[int] = Field(default=None, ge=1)
    niche_min_comm: Optional[float] = Field(default=None, ge=0.0, le=100.0)
    niche_min_stock: Optional[int] = Field(default=None, ge=0)
    high_comm_min: Optional[float] = Field(default=None, ge=0.0, le=100.0)


class CrawlJobCreateRequest(BaseModel):
    name: str = Field(default="Crawl Shopee", min_length=1, max_length=120)
    mode: Literal["categories", "all_categories", "keywords", "video_index"] = "keywords"
    catids: List[int] = Field(default_factory=list)
    include_subcategories: bool = False
    keywords: List[str] = Field(default_factory=list)
    include_timeline: bool = True
    hashtags: List[str] = Field(default_factory=list)
    creator_user_ids: List[int] = Field(default_factory=list)
    pages_per_target: int = Field(default=2, ge=1, le=50)
    enrich_detail: bool = False
    pre_filter: Dict[str, Any] = Field(default_factory=dict)


class EnrichSelectedRequest(BaseModel):
    product_ids: List[int] = Field(min_length=1)


class CrawlStepRequest(BaseModel):
    keyword: Optional[str] = ""
    catid: Optional[int] = None
    cat_name: Optional[str] = None
    cursor: Optional[str] = "0"
    offset: int = 0
    crawl_source: Literal["unisearch", "affiliate_clip", "all"] = "unisearch"
    enrich_affiliate: bool = True
    enrich_detail: bool = False
    pre_filter: Dict[str, Any] = Field(default_factory=dict)
    is_first_page: bool = True


class VideoIndexStepRequest(BaseModel):
    kind: Literal["timeline", "hashtag", "creator_batch"] = "timeline"
    hashtag: Optional[str] = ""
    user_ids: Optional[List[int]] = Field(default_factory=list)
    page_no: int = 1
    page_context: Optional[Any] = ""


class DetailStepRequest(BaseModel):
    items: List[Dict[str, Any]] = Field(min_length=1)


def create_app(
    *,
    db_path: Optional[Path] = None,
    default_api_key: Optional[str] = None,
    base_url: Optional[str] = None,
    client_factory: Optional[Callable[[str, str, int], CrawlerClient]] = None,
    start_worker: bool = True,
    serverless: Optional[bool] = None,
) -> FastAPI:
    load_dotenv(PROJECT_ROOT / ".env")
    is_serverless = bool(os.getenv("VERCEL") or os.getenv("VERCEL_ENV")) if serverless is None else bool(serverless)
    default_db_path = Path("/tmp/shopee_product_crawler.db") if is_serverless else (PROJECT_ROOT / "data" / "crawler.db")
    resolved_db = Path(db_path or default_db_path)
    resolved_key = "" if is_serverless else (default_api_key if default_api_key is not None else os.getenv("SHOPEE_API_KEY", "")).strip()
    resolved_base = (base_url if base_url is not None else os.getenv("SHOPEE_API_BASE_URL", DEFAULT_BASE_URL)).strip()
    allow_host_key = not is_serverless
    effective_start_worker = False if is_serverless else start_worker

    db = Database(resolved_db)
    db.init_schema()
    worker = CrawlerWorker(
        db,
        default_api_key=resolved_key,
        allow_default_api_key=allow_host_key,
        base_url=resolved_base,
        client_factory=client_factory,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if effective_start_worker:
            await worker.start()
        try:
            yield
        finally:
            await worker.stop()

    app = FastAPI(title="Shopee Affiliate & Niche Product Crawler", lifespan=lifespan)
    app.state.db = db
    app.state.worker = worker
    app.state.is_serverless = is_serverless

    def _effective_key(owner_id: str, x_api_key: Optional[str] = None) -> str:
        hdr_key = (x_api_key or "").strip()
        if hdr_key:
            return hdr_key
        cfg = db.get_settings(mask_secret_key=False, owner_id=owner_id)
        host_fallback = resolved_key if allow_host_key else ""
        key = (str(cfg.get("api_key") or "").strip() or host_fallback).strip()
        if not key:
            raise HTTPException(
                status_code=400,
                detail="Tài khoản chưa có ChoCode API Key. Hãy nhập API Key riêng ở góc trên hoặc tab Cài đặt.",
            )
        return key

    # --- Profiles, Health & Settings ---

    @app.get("/api/profiles")
    async def list_profiles() -> Dict[str, Any]:
        return {
            "internal_login_mode": "exact_match",
            "deployment_mode": "serverless" if is_serverless else "local",
        }

    @app.post("/api/profiles/login")
    async def login_internal_profile(payload: ProfileLoginRequest) -> Dict[str, Any]:
        candidate = payload.username.strip().lower()
        if candidate not in INTERNAL_ACCOUNT_IDS:
            raise HTTPException(status_code=403, detail="Tên tài khoản nội bộ không đúng.")
        return {
            "ok": True,
            "profile_id": candidate,
            "role": "internal",
        }

    @app.get("/api/health")
    async def health(
        x_profile_id: Optional[str] = Header(default=None, alias="X-Profile-Id"),
        x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(x_profile_id)
        cfg = db.get_settings(mask_secret_key=False, owner_id=oid)
        host_fallback = resolved_key if allow_host_key else ""
        has_key = bool((x_api_key or "").strip() or str(cfg.get("api_key") or "").strip() or host_fallback)
        stats = db.query_products(owner_id=oid, limit=1, offset=0)
        video_stats = db.get_video_index_stats(owner_id=oid)
        return {
            "ok": True,
            "owner_id": oid,
            "deployment_mode": "serverless" if is_serverless else "local",
            "has_api_key": has_key,
            "base_url": resolved_base,
            "products_total": stats["total"],
            "segment_counts": stats["segment_counts"],
            "categories_count": len(db.list_categories()),
            **video_stats,
        }

    @app.get("/api/settings")
    async def get_settings(
        x_profile_id: Optional[str] = Header(default=None, alias="X-Profile-Id"),
        x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(x_profile_id)
        cfg = db.get_settings(mask_secret_key=True, owner_id=oid)
        host_fallback = resolved_key if allow_host_key else ""
        cfg["has_effective_api_key"] = bool(cfg["has_custom_api_key"] or (x_api_key or "").strip() or host_fallback)
        cfg["owner_id"] = oid
        return {"settings": cfg}

    @app.put("/api/settings")
    async def update_settings(
        payload: SettingsUpdateRequest,
        x_profile_id: Optional[str] = Header(default=None, alias="X-Profile-Id"),
        x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(x_profile_id)
        updates = payload.model_dump(exclude_none=True)
        threshold_keys = {
            "best_seller_min_sold",
            "new_days",
            "niche_min_sold",
            "niche_max_sold",
            "niche_min_comm",
            "niche_min_stock",
            "high_comm_min",
        }
        reclassify = any(k in updates for k in threshold_keys)
        settings = db.update_settings(updates, owner_id=oid)
        if "requests_per_minute" in updates:
            worker.rate_limiter.update_rpm(int(settings["requests_per_minute"]))
        reclassified = db.reclassify_all_products(owner_id=oid) if reclassify else 0
        host_fallback = resolved_key if allow_host_key else ""
        settings["has_effective_api_key"] = bool(
            settings["has_custom_api_key"] or (x_api_key or "").strip() or host_fallback
        )
        settings["owner_id"] = oid
        return {"settings": settings, "reclassified": reclassified}

    # --- Categories ---

    @app.get("/api/categories")
    async def list_categories() -> Dict[str, Any]:
        return {"categories": db.list_categories()}

    @app.post("/api/categories/sync")
    async def sync_categories(
        x_profile_id: Optional[str] = Header(default=None, alias="X-Profile-Id"),
        x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(x_profile_id)
        key = _effective_key(oid, x_api_key)
        rpm = 0 if is_serverless else int(db.get_settings(owner_id=oid)["requests_per_minute"])

        def _sync() -> int:
            with worker._build_client(key, rpm) as client:
                resp = client.get_category_tree()
            cat_list = (resp.get("data") or {}).get("category_list") or []
            return db.upsert_categories(cat_list)

        try:
            synced = await asyncio.to_thread(_sync)
        except ChoCodeAPIError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"synced": synced, "categories": db.list_categories()}

    # --- Crawl Jobs ---

    @app.post("/api/crawl-jobs")
    async def create_crawl_job(
        payload: CrawlJobCreateRequest,
        x_profile_id: Optional[str] = Header(default=None, alias="X-Profile-Id"),
        x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(x_profile_id)
        targets: List[Dict[str, Any]] = []
        if payload.mode == "all_categories":
            tree = db.list_categories()
            if not tree:
                await sync_categories(x_profile_id=oid, x_api_key=x_api_key)
                tree = db.list_categories()
            for root in tree:
                if payload.include_subcategories and root.get("children"):
                    for child in root["children"]:
                        targets.append(
                            {
                                "catid": child["catid"],
                                "cat_name": child["display_name"],
                                "keyword": child["display_name"],
                            }
                        )
                else:
                    targets.append(
                        {
                            "catid": root["catid"],
                            "cat_name": root["display_name"],
                            "keyword": root["display_name"],
                        }
                    )
        elif payload.mode == "categories":
            if not payload.catids:
                raise HTTPException(status_code=400, detail="Cần chọn ít nhất 1 ngành hàng.")
            cats = db.get_categories_by_ids(payload.catids)
            if not cats:
                raise HTTPException(status_code=404, detail="Không tìm thấy ngành hàng đã chọn.")
            for c in cats:
                targets.append(
                    {
                        "catid": c["catid"],
                        "cat_name": c["display_name"],
                        "keyword": c["display_name"],
                    }
                )
        elif payload.mode == "video_index":
            if payload.include_timeline:
                targets.append({"kind": "timeline"})
            seen_tags = set()
            for raw_tag in payload.hashtags:
                clean_tag = str(raw_tag or "").strip().lstrip("#")
                if clean_tag and clean_tag not in seen_tags:
                    seen_tags.add(clean_tag)
                    targets.append({"kind": "hashtag", "hashtag": clean_tag})
            seen_uids: List[int] = []
            uid_set = set()
            for uid in payload.creator_user_ids:
                uid_int = int(uid)
                if uid_int > 0 and uid_int not in uid_set:
                    uid_set.add(uid_int)
                    seen_uids.append(uid_int)
            for offset in range(0, len(seen_uids), 5):
                targets.append({"kind": "creator_batch", "user_ids": seen_uids[offset : offset + 5]})
            if not targets:
                raise HTTPException(
                    status_code=400,
                    detail="Cần chọn Timeline, nhập Hashtag hoặc User ID Creator để quét video.",
                )
        else:
            clean_kws = [k.strip() for k in payload.keywords if k and k.strip()]
            if not clean_kws:
                raise HTTPException(status_code=400, detail="Cần nhập ít nhất 1 từ khoá ngách.")
            for kw in clean_kws:
                targets.append({"catid": None, "cat_name": kw, "keyword": kw})

        if not targets:
            raise HTTPException(status_code=400, detail="Không tạo được mục tiêu crawl nào.")

        job = db.create_crawl_job(
            name=payload.name.strip() or f"Crawl ({payload.mode})",
            mode=payload.mode,
            targets=targets,
            pages_per_target=payload.pages_per_target,
            enrich_detail=payload.enrich_detail,
            pre_filter=payload.pre_filter,
            owner_id=oid,
        )
        if not is_serverless:
            worker.wake()
        return {"job": job}

    @app.post("/api/crawl/step")
    async def crawl_step(
        payload: CrawlStepRequest,
        x_profile_id: Optional[str] = Header(default=None, alias="X-Profile-Id"),
        x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(x_profile_id)
        key = _effective_key(oid, x_api_key)
        effective_kw = (payload.keyword or payload.cat_name or "").strip()
        if not effective_kw and payload.catid is None:
            raise HTTPException(status_code=400, detail="Cần từ khoá hoặc ngành hàng để cào.")
        effective_cursor = str(payload.cursor if payload.cursor is not None else "0")
        try:
            return await asyncio.to_thread(
                worker.run_crawl_step,
                owner_id=oid,
                override_api_key=key,
                keyword=effective_kw,
                catid=payload.catid,
                cat_name=payload.cat_name,
                cursor=effective_cursor,
                offset=payload.offset,
                crawl_source=payload.crawl_source,
                enrich_affiliate=payload.enrich_affiliate,
                enrich_detail=payload.enrich_detail,
                pre_filter=payload.pre_filter,
                is_first_page=payload.is_first_page,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ChoCodeAPIError as exc:
            code = exc.status_code if exc.status_code in (429, 401, 403) else 400
            raise HTTPException(status_code=code, detail=str(exc)) from exc

    @app.post("/api/video-index/step")
    async def video_index_step(
        payload: VideoIndexStepRequest,
        x_profile_id: Optional[str] = Header(default=None, alias="X-Profile-Id"),
        x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(x_profile_id)
        key = _effective_key(oid, x_api_key)
        try:
            return await asyncio.to_thread(
                worker.run_video_index_step,
                owner_id=oid,
                override_api_key=key,
                kind=payload.kind,
                hashtag=payload.hashtag or "",
                user_ids=payload.user_ids or [],
                page_no=payload.page_no,
                page_context=payload.page_context if isinstance(payload.page_context, str) else "",
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ChoCodeAPIError as exc:
            code = exc.status_code if exc.status_code in (429, 401, 403) else 400
            raise HTTPException(status_code=code, detail=str(exc)) from exc

    @app.post("/api/products/detail-step")
    async def detail_step(
        payload: DetailStepRequest,
        x_profile_id: Optional[str] = Header(default=None, alias="X-Profile-Id"),
        x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(x_profile_id)
        key = _effective_key(oid, x_api_key)
        try:
            return await asyncio.to_thread(
                worker.run_detail_step,
                owner_id=oid,
                override_api_key=key,
                items=payload.items,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ChoCodeAPIError as exc:
            code = exc.status_code if exc.status_code in (429, 401, 403) else 400
            raise HTTPException(status_code=code, detail=str(exc)) from exc

    @app.post("/api/products/affiliate-step")
    async def affiliate_step(
        payload: DetailStepRequest,
        x_profile_id: Optional[str] = Header(default=None, alias="X-Profile-Id"),
        x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(x_profile_id)
        key = _effective_key(oid, x_api_key)
        try:
            return await asyncio.to_thread(
                worker.run_affiliate_step,
                owner_id=oid,
                override_api_key=key,
                items=payload.items,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except ChoCodeAPIError as exc:
            code = exc.status_code if exc.status_code in (429, 401, 403) else 400
            raise HTTPException(status_code=code, detail=str(exc)) from exc

    @app.get("/api/crawl-jobs")
    async def list_crawl_jobs(
        x_profile_id: Optional[str] = Header(default=None, alias="X-Profile-Id"),
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(x_profile_id)
        return {"jobs": db.list_crawl_jobs(owner_id=oid)}

    @app.get("/api/crawl-jobs/{job_id}/logs")
    async def get_crawl_logs(
        job_id: int,
        x_profile_id: Optional[str] = Header(default=None, alias="X-Profile-Id"),
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(x_profile_id)
        job = db.get_crawl_job(job_id, owner_id=oid)
        if not job:
            raise HTTPException(status_code=404, detail="Không tìm thấy job.")
        return {"job": job, "logs": db.get_logs(job_id)}

    @app.post("/api/crawl-jobs/{job_id}/pause")
    async def pause_crawl_job(
        job_id: int,
        x_profile_id: Optional[str] = Header(default=None, alias="X-Profile-Id"),
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(x_profile_id)
        if not db.set_job_status(job_id, "paused", allowed_from=["pending", "running"], owner_id=oid):
            raise HTTPException(status_code=400, detail="Chỉ có thể tạm dừng job đang chờ hoặc đang chạy.")
        return {"job": db.get_crawl_job(job_id, owner_id=oid)}

    @app.post("/api/crawl-jobs/{job_id}/resume")
    async def resume_crawl_job(
        job_id: int,
        x_profile_id: Optional[str] = Header(default=None, alias="X-Profile-Id"),
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(x_profile_id)
        if not db.set_job_status(job_id, "pending", allowed_from=["paused", "failed"], owner_id=oid):
            raise HTTPException(status_code=400, detail="Chỉ có thể tiếp tục job đang tạm dừng hoặc lỗi.")
        if not is_serverless:
            worker.wake()
        return {"job": db.get_crawl_job(job_id, owner_id=oid)}

    @app.post("/api/crawl-jobs/{job_id}/cancel")
    async def cancel_crawl_job(
        job_id: int,
        x_profile_id: Optional[str] = Header(default=None, alias="X-Profile-Id"),
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(x_profile_id)
        if not db.set_job_status(job_id, "cancelled", allowed_from=["pending", "running", "paused"], owner_id=oid):
            raise HTTPException(status_code=400, detail="Không thể huỷ job ở trạng thái hiện tại.")
        return {"job": db.get_crawl_job(job_id, owner_id=oid)}

    @app.delete("/api/crawl-jobs/{job_id}")
    async def delete_crawl_job(
        job_id: int,
        x_profile_id: Optional[str] = Header(default=None, alias="X-Profile-Id"),
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(x_profile_id)
        if not db.delete_crawl_job(job_id, owner_id=oid):
            raise HTTPException(status_code=400, detail="Không tìm thấy job hoặc job đang chạy.")
        return {"deleted": True}

    @app.get("/api/video-index/suggested-creators")
    async def suggested_creators(
        limit: int = Query(default=15, ge=1, le=50),
        x_profile_id: Optional[str] = Header(default=None, alias="X-Profile-Id"),
        x_api_key: Optional[str] = Header(default=None, alias="X-API-Key"),
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(x_profile_id)
        key = _effective_key(oid, x_api_key)
        rpm = 0 if is_serverless else int(db.get_settings(owner_id=oid)["requests_per_minute"])

        def _fetch() -> List[Dict[str, Any]]:
            with worker._build_client(key, rpm) as client:
                resp = client.get_user_video_history_vv(limit=limit)
            return list((resp.get("data") or {}).get("suggested_creators") or [])

        try:
            creators = await asyncio.to_thread(_fetch)
        except ChoCodeAPIError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"creators": creators}

    # --- Products Explorer & Export ---

    def _split_segments(raw: Optional[str]) -> Optional[List[str]]:
        if not raw:
            return None
        parsed = [s.strip() for s in raw.split(",") if s and s.strip()]
        return parsed or None

    @app.get("/api/products")
    async def list_products(
        q: Optional[str] = Query(default=None),
        catid: Optional[int] = Query(default=None),
        category_text: Optional[str] = Query(default=None),
        segment: Optional[str] = Query(default=None),
        segments: Optional[str] = Query(default=None),
        price_min: Optional[float] = Query(default=None),
        price_max: Optional[float] = Query(default=None),
        comm_min: Optional[float] = Query(default=None),
        comm_max: Optional[float] = Query(default=None),
        sold_min: Optional[int] = Query(default=None),
        sold_max: Optional[int] = Query(default=None),
        stock_min: Optional[int] = Query(default=None),
        new_within_days: Optional[int] = Query(default=None),
        has_video: Optional[bool] = Query(default=None),
        video_views_min: Optional[int] = Query(default=None),
        sort_by: str = Query(default="historical_sold"),
        order: str = Query(default="desc"),
        limit: int = Query(default=50, ge=1, le=500),
        offset: int = Query(default=0, ge=0),
        x_profile_id: Optional[str] = Header(default=None, alias="X-Profile-Id"),
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(x_profile_id)
        return db.query_products(
            owner_id=oid,
            q=q,
            catid=catid,
            category_text=category_text,
            segment=segment,
            segments=_split_segments(segments),
            price_min=price_min,
            price_max=price_max,
            comm_min=comm_min,
            comm_max=comm_max,
            sold_min=sold_min,
            sold_max=sold_max,
            stock_min=stock_min,
            new_within_days=new_within_days,
            has_video=has_video,
            video_views_min=video_views_min,
            sort_by=sort_by,
            order=order,
            limit=limit,
            offset=offset,
        )

    @app.get("/api/products/{product_id}/videos")
    async def list_product_videos(
        product_id: int,
        x_profile_id: Optional[str] = Header(default=None, alias="X-Profile-Id"),
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(x_profile_id)
        rows = db.get_products_by_ids([product_id], owner_id=oid)
        if not rows:
            raise HTTPException(status_code=404, detail="Không tìm thấy sản phẩm.")
        product = rows[0]
        videos = db.get_videos_for_item(int(product["item_id"]), owner_id=oid)
        return {"product": product, "videos": videos}

    @app.post("/api/products/enrich-selected")
    async def enrich_selected_products(
        payload: EnrichSelectedRequest,
        x_profile_id: Optional[str] = Header(default=None, alias="X-Profile-Id"),
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(x_profile_id)
        items = db.get_products_by_ids(payload.product_ids, owner_id=oid)
        if not items:
            raise HTTPException(status_code=404, detail="Không tìm thấy sản phẩm nào để làm giàu chi tiết.")
        targets = [{"product_id": p["id"], "shop_id": p["shop_id"], "item_id": p["item_id"]} for p in items]
        job = db.create_crawl_job(
            name=f"Làm giàu chi tiết ({len(targets)} SP)",
            mode="enrich_detail",
            targets=targets,
            owner_id=oid,
        )
        if not is_serverless:
            worker.wake()
        return {"job": job}

    @app.post("/api/products/delete-selected")
    async def delete_selected_products(
        payload: EnrichSelectedRequest,
        x_profile_id: Optional[str] = Header(default=None, alias="X-Profile-Id"),
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(x_profile_id)
        deleted = db.delete_products_by_ids(payload.product_ids, owner_id=oid)
        return {"deleted": deleted}

    @app.delete("/api/products")
    async def delete_all_products(
        x_profile_id: Optional[str] = Header(default=None, alias="X-Profile-Id"),
    ) -> Dict[str, Any]:
        oid = normalize_owner_id(x_profile_id)
        deleted = db.delete_all_products(owner_id=oid)
        return {"deleted": deleted}

    @app.get("/api/products/export")
    async def export_products(
        format: Literal["csv", "json"] = Query(default="csv"),
        profile: Optional[str] = Query(default=None),
        q: Optional[str] = Query(default=None),
        catid: Optional[int] = Query(default=None),
        category_text: Optional[str] = Query(default=None),
        segment: Optional[str] = Query(default=None),
        segments: Optional[str] = Query(default=None),
        price_min: Optional[float] = Query(default=None),
        price_max: Optional[float] = Query(default=None),
        comm_min: Optional[float] = Query(default=None),
        comm_max: Optional[float] = Query(default=None),
        sold_min: Optional[int] = Query(default=None),
        sold_max: Optional[int] = Query(default=None),
        stock_min: Optional[int] = Query(default=None),
        new_within_days: Optional[int] = Query(default=None),
        has_video: Optional[bool] = Query(default=None),
        video_views_min: Optional[int] = Query(default=None),
        sort_by: str = Query(default="historical_sold"),
        order: str = Query(default="desc"),
        x_profile_id: Optional[str] = Header(default=None, alias="X-Profile-Id"),
    ) -> Response:
        oid = normalize_owner_id(profile or x_profile_id)
        filters = {
            "owner_id": oid,
            "q": q,
            "catid": catid,
            "category_text": category_text,
            "segment": segment,
            "segments": _split_segments(segments),
            "price_min": price_min,
            "price_max": price_max,
            "comm_min": comm_min,
            "comm_max": comm_max,
            "sold_min": sold_min,
            "sold_max": sold_max,
            "stock_min": stock_min,
            "new_within_days": new_within_days,
            "has_video": has_video,
            "video_views_min": video_views_min,
            "sort_by": sort_by,
            "order": order,
        }
        if format == "json":
            data = db.query_products(**filters, limit=10000, offset=0)
            return JSONResponse(
                content={"total": data["total"], "items": data["items"]},
                headers={"Content-Disposition": 'attachment; filename="shopee_products.json"'},
            )
        csv_text = db.export_products_csv(**filters)
        return Response(
            content=csv_text.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="shopee_products.csv"'},
        )

    # --- Static Web UI ---

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse)
    async def index() -> HTMLResponse:
        idx = STATIC_DIR / "index.html"
        if not idx.is_file():
            raise HTTPException(status_code=404, detail="Web UI chưa sẵn sàng.")
        return HTMLResponse(idx.read_text(encoding="utf-8"))

    return app


app = create_app()


if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("PORT", "1235"))
    uvicorn.run("crawler.app:app", host="127.0.0.1", port=port, reload=False)
