"""SQLite storage, product filtering, reclassification, and CSV export."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from crawler.classifier import ClassificationThresholds, classify_product, normalize_ctime_seconds


DEFAULT_SETTINGS: Dict[str, Any] = {
    "api_key": "",
    "requests_per_minute": 8,
    "best_seller_min_sold": 500,
    "new_days": 30,
    "niche_min_sold": 10,
    "niche_max_sold": 300,
    "niche_min_comm": 5.0,
    "niche_min_stock": 10,
    "high_comm_min": 10.0,
}

SORT_COLUMN_MAP = {
    "historical_sold": "historical_sold",
    "sold": "sold",
    "monthly_sold": "COALESCE(monthly_sold, 0)",
    "ctime": "COALESCE(ctime, 0)",
    "comm_percent": "comm_percent",
    "price_vnd": "price_vnd",
    "stock": "stock",
    "niche_score": "niche_score",
    "last_crawled_at": "last_crawled_at",
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def mask_api_key(val: Optional[str]) -> Optional[str]:
    if not val or not val.strip():
        return None
    s = val.strip()
    if len(s) <= 10:
        return "*" * len(s)
    return f"{s[:6]}...{s[-4:]}"


class Database:
    """Thread-safe SQLite store for categories, crawl jobs, products, and logs."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.Lock()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self._write_lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS categories (
                    catid INTEGER PRIMARY KEY,
                    parent_catid INTEGER NOT NULL DEFAULT 0,
                    name TEXT NOT NULL,
                    display_name TEXT NOT NULL,
                    level INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS crawl_jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    targets_json TEXT NOT NULL,
                    pages_per_target INTEGER NOT NULL DEFAULT 2,
                    enrich_detail INTEGER NOT NULL DEFAULT 0,
                    pre_filter_json TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'pending',
                    total_targets INTEGER NOT NULL DEFAULT 0,
                    completed_targets INTEGER NOT NULL DEFAULT 0,
                    items_found INTEGER NOT NULL DEFAULT 0,
                    items_saved INTEGER NOT NULL DEFAULT 0,
                    error_message TEXT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    finished_at TEXT NULL
                );

                CREATE TABLE IF NOT EXISTS products (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    shop_id INTEGER NOT NULL,
                    item_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    price_vnd REAL NOT NULL DEFAULT 0,
                    discount INTEGER NULL,
                    comm_rate_bps INTEGER NOT NULL DEFAULT 0,
                    comm_percent REAL NOT NULL DEFAULT 0,
                    has_extra_commission INTEGER NOT NULL DEFAULT 0,
                    sold INTEGER NOT NULL DEFAULT 0,
                    historical_sold INTEGER NOT NULL DEFAULT 0,
                    monthly_sold INTEGER NULL,
                    stock INTEGER NOT NULL DEFAULT 0,
                    ctime INTEGER NULL,
                    rating_star REAL NULL,
                    rating_count INTEGER NULL,
                    shop_location TEXT NULL,
                    source_catid INTEGER NULL,
                    source_category_name TEXT NULL,
                    categories_json TEXT NOT NULL DEFAULT '[]',
                    image_url TEXT NULL,
                    product_url TEXT NOT NULL,
                    source_keyword TEXT NULL,
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    niche_score REAL NOT NULL DEFAULT 0,
                    detail_enriched INTEGER NOT NULL DEFAULT 0,
                    last_crawled_at TEXT NOT NULL,
                    UNIQUE(shop_id, item_id)
                );

                CREATE INDEX IF NOT EXISTS idx_products_sold ON products(historical_sold DESC);
                CREATE INDEX IF NOT EXISTS idx_products_comm ON products(comm_percent DESC);
                CREATE INDEX IF NOT EXISTS idx_products_price ON products(price_vnd);
                CREATE INDEX IF NOT EXISTS idx_products_ctime ON products(ctime DESC);
                CREATE INDEX IF NOT EXISTS idx_products_niche ON products(niche_score DESC);

                CREATE TABLE IF NOT EXISTS crawl_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id INTEGER NOT NULL REFERENCES crawl_jobs(id) ON DELETE CASCADE,
                    level TEXT NOT NULL,
                    message TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_crawl_logs_job_id ON crawl_logs(job_id, id);
                """
            )

    # --- Settings & Thresholds ---

    def _raw_settings(self) -> Dict[str, Any]:
        merged = dict(DEFAULT_SETTINGS)
        with self._connect() as conn:
            for row in conn.execute("SELECT key, value FROM settings"):
                k = row["key"]
                if k not in DEFAULT_SETTINGS:
                    continue
                default_val = DEFAULT_SETTINGS[k]
                raw = row["value"]
                if isinstance(default_val, int):
                    merged[k] = int(float(raw))
                elif isinstance(default_val, float):
                    merged[k] = float(raw)
                else:
                    merged[k] = raw
        return merged

    def get_settings(self, *, mask_secret_key: bool = True) -> Dict[str, Any]:
        cfg = self._raw_settings()
        raw_key = str(cfg.get("api_key") or "").strip()
        cfg["has_custom_api_key"] = bool(raw_key)
        cfg["api_key_masked"] = mask_api_key(raw_key)
        if mask_secret_key:
            cfg.pop("api_key", None)
        return cfg

    def update_settings(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        now = utc_now_iso()
        with self._write_lock, self._connect() as conn:
            for k, v in updates.items():
                if k not in DEFAULT_SETTINGS or v is None:
                    continue
                conn.execute(
                    """
                    INSERT INTO settings (key, value, updated_at) VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                    """,
                    (k, str(v), now),
                )
        return self.get_settings(mask_secret_key=True)

    def get_thresholds(self) -> ClassificationThresholds:
        cfg = self._raw_settings()
        return ClassificationThresholds(
            best_seller_min_sold=int(cfg["best_seller_min_sold"]),
            new_days=int(cfg["new_days"]),
            niche_min_sold=int(cfg["niche_min_sold"]),
            niche_max_sold=int(cfg["niche_max_sold"]),
            niche_min_comm=float(cfg["niche_min_comm"]),
            niche_min_stock=int(cfg["niche_min_stock"]),
            high_comm_min=float(cfg["high_comm_min"]),
        )

    # --- Categories ---

    def upsert_categories(self, category_list: List[Dict[str, Any]]) -> int:
        now = utc_now_iso()
        rows_to_save: List[tuple[int, int, str, str, int, str]] = []
        for cat in category_list:
            if not isinstance(cat, dict) or not cat.get("catid"):
                continue
            cid = int(cat["catid"])
            rows_to_save.append(
                (
                    cid,
                    int(cat.get("parent_catid") or 0),
                    str(cat.get("name") or cat.get("display_name") or cid),
                    str(cat.get("display_name") or cat.get("name") or cid),
                    int(cat.get("level") or 1),
                    now,
                )
            )
            for child in cat.get("children") or []:
                if not isinstance(child, dict) or not child.get("catid"):
                    continue
                rows_to_save.append(
                    (
                        int(child["catid"]),
                        int(child.get("parent_catid") or cid),
                        str(child.get("name") or child.get("display_name") or child["catid"]),
                        str(child.get("display_name") or child.get("name") or child["catid"]),
                        int(child.get("level") or 2),
                        now,
                    )
                )

        with self._write_lock, self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO categories (catid, parent_catid, name, display_name, level, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(catid) DO UPDATE SET
                    parent_catid = excluded.parent_catid,
                    name = excluded.name,
                    display_name = excluded.display_name,
                    level = excluded.level,
                    updated_at = excluded.updated_at
                """,
                rows_to_save,
            )
        return len(rows_to_save)

    def list_categories(self) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM categories ORDER BY level ASC, display_name ASC").fetchall()
        roots: Dict[int, Dict[str, Any]] = {}
        flat = [dict(r) for r in rows]
        for row in flat:
            if row["level"] == 1 or row["parent_catid"] == 0:
                node = dict(row)
                node["children"] = []
                roots[row["catid"]] = node
        for row in flat:
            if row["level"] > 1 and row["parent_catid"] in roots:
                roots[row["parent_catid"]]["children"].append(row)
        return list(roots.values())

    def get_categories_by_ids(self, catids: List[int]) -> List[Dict[str, Any]]:
        if not catids:
            return []
        placeholders = ",".join("?" for _ in catids)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM categories WHERE catid IN ({placeholders}) ORDER BY level ASC, catid ASC",
                [int(c) for c in catids],
            ).fetchall()
        return [dict(r) for r in rows]

    # --- Crawl Jobs & Logs ---

    @staticmethod
    def _serialize_job(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["enrich_detail"] = bool(d["enrich_detail"])
        d["targets"] = json.loads(d.pop("targets_json") or "[]")
        d["pre_filter"] = json.loads(d.pop("pre_filter_json") or "{}")
        return d

    def create_crawl_job(
        self,
        *,
        name: str,
        mode: str,
        targets: List[Dict[str, Any]],
        pages_per_target: int = 2,
        enrich_detail: bool = False,
        pre_filter: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        now = utc_now_iso()
        with self._write_lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO crawl_jobs (
                    name, mode, targets_json, pages_per_target, enrich_detail,
                    pre_filter_json, status, total_targets, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)
                """,
                (
                    name.strip(),
                    mode,
                    json.dumps(targets, ensure_ascii=False),
                    int(pages_per_target),
                    int(enrich_detail),
                    json.dumps(pre_filter or {}, ensure_ascii=False),
                    len(targets),
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM crawl_jobs WHERE id = ?", (cur.lastrowid,)).fetchone()
        return self._serialize_job(row)

    def list_crawl_jobs(self, limit: int = 100) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM crawl_jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self._serialize_job(r) for r in rows]

    def get_crawl_job(self, job_id: int) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM crawl_jobs WHERE id = ?", (job_id,)).fetchone()
        return self._serialize_job(row) if row else None

    def get_next_pending_job(self) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM crawl_jobs WHERE status = 'pending' ORDER BY id ASC LIMIT 1"
            ).fetchone()
        return self._serialize_job(row) if row else None

    def set_job_status(
        self,
        job_id: int,
        status: str,
        *,
        error_message: Optional[str] = None,
        allowed_from: Optional[List[str]] = None,
    ) -> bool:
        now = utc_now_iso()
        finished = now if status in ("completed", "failed", "cancelled") else None
        with self._write_lock, self._connect() as conn:
            if allowed_from:
                placeholders = ",".join("?" for _ in allowed_from)
                cur = conn.execute(
                    f"""
                    UPDATE crawl_jobs
                    SET status = ?, error_message = ?, updated_at = ?,
                        finished_at = COALESCE(?, finished_at)
                    WHERE id = ? AND status IN ({placeholders})
                    """,
                    [status, error_message, now, finished, job_id, *allowed_from],
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE crawl_jobs
                    SET status = ?, error_message = ?, updated_at = ?,
                        finished_at = COALESCE(?, finished_at)
                    WHERE id = ?
                    """,
                    (status, error_message, now, finished, job_id),
                )
            return cur.rowcount > 0

    def update_crawl_progress(
        self,
        job_id: int,
        *,
        completed_targets: Optional[int] = None,
        items_found: Optional[int] = None,
        items_saved: Optional[int] = None,
    ) -> None:
        now = utc_now_iso()
        with self._write_lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE crawl_jobs
                SET completed_targets = COALESCE(?, completed_targets),
                    items_found = COALESCE(?, items_found),
                    items_saved = COALESCE(?, items_saved),
                    updated_at = ?
                WHERE id = ?
                """,
                (completed_targets, items_found, items_saved, now, job_id),
            )

    def delete_crawl_job(self, job_id: int) -> bool:
        with self._write_lock, self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM crawl_jobs WHERE id = ? AND status != 'running'",
                (job_id,),
            )
            return cur.rowcount > 0

    def recover_stale_running_jobs(self) -> int:
        now = utc_now_iso()
        with self._write_lock, self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE crawl_jobs
                SET status = 'paused',
                    error_message = 'Paused by server restart; click Resume to continue',
                    updated_at = ?
                WHERE status = 'running'
                """,
                (now,),
            )
            return int(cur.rowcount)

    def append_log(self, job_id: int, level: str, message: str) -> None:
        now = utc_now_iso()
        with self._write_lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO crawl_logs (job_id, level, message, created_at) VALUES (?, ?, ?, ?)",
                (job_id, level.upper(), message, now),
            )

    def get_logs(self, job_id: int) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM crawl_logs WHERE job_id = ? ORDER BY id ASC",
                (job_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    # --- Products, Classification & Export ---

    @staticmethod
    def _serialize_product(row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["has_extra_commission"] = bool(d["has_extra_commission"])
        d["detail_enriched"] = bool(d["detail_enriched"])
        d["categories"] = json.loads(d.pop("categories_json") or "[]")
        d["tags"] = json.loads(d.pop("tags_json") or "[]")
        return d

    def upsert_products(self, items: List[Dict[str, Any]]) -> int:
        if not items:
            return 0
        thresholds = self.get_thresholds()
        now_iso = utc_now_iso()
        now_epoch = int(time.time())
        saved = 0
        with self._write_lock, self._connect() as conn:
            for item in items:
                sid = int(item["shop_id"])
                iid = int(item["item_id"])
                existing_row = conn.execute(
                    "SELECT * FROM products WHERE shop_id = ? AND item_id = ?",
                    (sid, iid),
                ).fetchone()
                existing = dict(existing_row) if existing_row else {}

                comm_bps = int(item.get("comm_rate_bps") if item.get("comm_rate_bps") is not None else (existing.get("comm_rate_bps") or 0))
                comm_pct = float(item.get("comm_percent") if item.get("comm_percent") is not None else (existing.get("comm_percent") or round(comm_bps / 1000.0, 2)))
                hist_sold = int(item.get("historical_sold") if item.get("historical_sold") is not None else (existing.get("historical_sold") or 0))
                sold = int(item.get("sold") if item.get("sold") is not None else (existing.get("sold") or 0))
                monthly_sold = item.get("monthly_sold") if item.get("monthly_sold") is not None else existing.get("monthly_sold")
                stock = int(item.get("stock") if item.get("stock") is not None else (existing.get("stock") or 0))
                ctime = normalize_ctime_seconds(item.get("ctime") if item.get("ctime") is not None else existing.get("ctime"))
                price_vnd = float(item.get("price_vnd") if item.get("price_vnd") is not None else (existing.get("price_vnd") or 0.0))

                cats = item.get("categories")
                if cats is None:
                    cats = json.loads(existing.get("categories_json") or "[]")
                detail_enriched = int(bool(item.get("detail_enriched") or existing.get("detail_enriched")))

                tags, niche_score = classify_product(
                    {
                        "historical_sold": hist_sold,
                        "comm_percent": comm_pct,
                        "stock": stock,
                        "ctime": ctime,
                    },
                    thresholds,
                    now_epoch=now_epoch,
                )

                conn.execute(
                    """
                    INSERT INTO products (
                        shop_id, item_id, name, price_vnd, discount, comm_rate_bps, comm_percent,
                        has_extra_commission, sold, historical_sold, monthly_sold, stock, ctime,
                        rating_star, rating_count, shop_location, source_catid, source_category_name,
                        categories_json, image_url, product_url, source_keyword, tags_json,
                        niche_score, detail_enriched, last_crawled_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(shop_id, item_id) DO UPDATE SET
                        name = excluded.name,
                        price_vnd = excluded.price_vnd,
                        discount = COALESCE(excluded.discount, products.discount),
                        comm_rate_bps = excluded.comm_rate_bps,
                        comm_percent = excluded.comm_percent,
                        has_extra_commission = excluded.has_extra_commission,
                        sold = excluded.sold,
                        historical_sold = excluded.historical_sold,
                        monthly_sold = COALESCE(excluded.monthly_sold, products.monthly_sold),
                        stock = excluded.stock,
                        ctime = COALESCE(excluded.ctime, products.ctime),
                        rating_star = COALESCE(excluded.rating_star, products.rating_star),
                        rating_count = COALESCE(excluded.rating_count, products.rating_count),
                        shop_location = COALESCE(excluded.shop_location, products.shop_location),
                        source_catid = COALESCE(excluded.source_catid, products.source_catid),
                        source_category_name = COALESCE(excluded.source_category_name, products.source_category_name),
                        categories_json = excluded.categories_json,
                        image_url = COALESCE(excluded.image_url, products.image_url),
                        product_url = excluded.product_url,
                        source_keyword = COALESCE(excluded.source_keyword, products.source_keyword),
                        tags_json = excluded.tags_json,
                        niche_score = excluded.niche_score,
                        detail_enriched = excluded.detail_enriched,
                        last_crawled_at = excluded.last_crawled_at
                    """,
                    (
                        sid,
                        iid,
                        str(item.get("name") or existing.get("name") or f"Item {iid}"),
                        price_vnd,
                        item.get("discount") if item.get("discount") is not None else existing.get("discount"),
                        comm_bps,
                        comm_pct,
                        int(bool(item.get("has_extra_commission") or existing.get("has_extra_commission"))),
                        sold,
                        hist_sold,
                        monthly_sold,
                        stock,
                        ctime,
                        item.get("rating_star") if item.get("rating_star") is not None else existing.get("rating_star"),
                        item.get("rating_count") if item.get("rating_count") is not None else existing.get("rating_count"),
                        item.get("shop_location") or existing.get("shop_location"),
                        item.get("source_catid") if item.get("source_catid") is not None else existing.get("source_catid"),
                        item.get("source_category_name") or existing.get("source_category_name"),
                        json.dumps(cats, ensure_ascii=False),
                        item.get("image_url") or existing.get("image_url"),
                        item.get("product_url") or existing.get("product_url") or f"https://shopee.vn/product/{sid}/{iid}",
                        item.get("source_keyword") or existing.get("source_keyword"),
                        json.dumps(tags, ensure_ascii=False),
                        niche_score,
                        detail_enriched,
                        now_iso,
                    ),
                )
                saved += 1
        return saved

    def reclassify_all_products(self) -> int:
        thresholds = self.get_thresholds()
        now_epoch = int(time.time())
        updated = 0
        with self._write_lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, historical_sold, comm_percent, stock, ctime FROM products"
            ).fetchall()
            for r in rows:
                tags, score = classify_product(dict(r), thresholds, now_epoch=now_epoch)
                conn.execute(
                    "UPDATE products SET tags_json = ?, niche_score = ? WHERE id = ?",
                    (json.dumps(tags, ensure_ascii=False), score, r["id"]),
                )
                updated += 1
        return updated

    def _build_product_where(
        self,
        *,
        q: Optional[str] = None,
        catid: Optional[int] = None,
        category_text: Optional[str] = None,
        segment: Optional[str] = None,
        price_min: Optional[float] = None,
        price_max: Optional[float] = None,
        comm_min: Optional[float] = None,
        comm_max: Optional[float] = None,
        sold_min: Optional[int] = None,
        sold_max: Optional[int] = None,
        stock_min: Optional[int] = None,
        new_within_days: Optional[int] = None,
    ) -> tuple[str, List[Any]]:
        clauses: List[str] = []
        params: List[Any] = []
        if q and q.strip():
            like = f"%{q.strip()}%"
            clauses.append("(name LIKE ? OR source_keyword LIKE ? OR source_category_name LIKE ? OR CAST(item_id AS TEXT) LIKE ?)")
            params.extend([like, like, like, like])
        if catid is not None:
            clauses.append("source_catid = ?")
            params.append(int(catid))
        if category_text and category_text.strip():
            like_cat = f"%{category_text.strip()}%"
            clauses.append("(categories_json LIKE ? OR source_category_name LIKE ?)")
            params.extend([like_cat, like_cat])
        if segment and segment.strip() and segment != "all":
            clauses.append("tags_json LIKE ?")
            params.append(f'%"{segment.strip()}"%')
        if price_min is not None:
            clauses.append("price_vnd >= ?")
            params.append(float(price_min))
        if price_max is not None:
            clauses.append("price_vnd <= ?")
            params.append(float(price_max))
        if comm_min is not None:
            clauses.append("comm_percent >= ?")
            params.append(float(comm_min))
        if comm_max is not None:
            clauses.append("comm_percent <= ?")
            params.append(float(comm_max))
        if sold_min is not None:
            clauses.append("historical_sold >= ?")
            params.append(int(sold_min))
        if sold_max is not None:
            clauses.append("historical_sold <= ?")
            params.append(int(sold_max))
        if stock_min is not None:
            clauses.append("stock >= ?")
            params.append(int(stock_min))
        if new_within_days is not None and new_within_days > 0:
            cutoff = int(time.time()) - int(new_within_days) * 86400
            clauses.append("ctime IS NOT NULL AND ctime >= ?")
            params.append(cutoff)

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return where_sql, params

    def query_products(
        self,
        *,
        q: Optional[str] = None,
        catid: Optional[int] = None,
        category_text: Optional[str] = None,
        segment: Optional[str] = None,
        price_min: Optional[float] = None,
        price_max: Optional[float] = None,
        comm_min: Optional[float] = None,
        comm_max: Optional[float] = None,
        sold_min: Optional[int] = None,
        sold_max: Optional[int] = None,
        stock_min: Optional[int] = None,
        new_within_days: Optional[int] = None,
        sort_by: str = "historical_sold",
        order: str = "desc",
        limit: int = 50,
        offset: int = 0,
    ) -> Dict[str, Any]:
        where_sql, params = self._build_product_where(
            q=q,
            catid=catid,
            category_text=category_text,
            segment=segment,
            price_min=price_min,
            price_max=price_max,
            comm_min=comm_min,
            comm_max=comm_max,
            sold_min=sold_min,
            sold_max=sold_max,
            stock_min=stock_min,
            new_within_days=new_within_days,
        )
        sort_expr = SORT_COLUMN_MAP.get(sort_by, "historical_sold")
        dir_sql = "ASC" if str(order).lower() == "asc" else "DESC"

        with self._connect() as conn:
            total_row = conn.execute(f"SELECT COUNT(*) AS cnt FROM products {where_sql}", params).fetchone()
            rows = conn.execute(
                f"SELECT * FROM products {where_sql} ORDER BY {sort_expr} {dir_sql}, id DESC LIMIT ? OFFSET ?",
                [*params, int(limit), int(offset)],
            ).fetchall()

            counts: Dict[str, int] = {"all": 0, "best_seller": 0, "new_product": 0, "niche": 0, "high_commission": 0}
            counts["all"] = int(conn.execute("SELECT COUNT(*) FROM products").fetchone()[0])
            for seg in ("best_seller", "new_product", "niche", "high_commission"):
                counts[seg] = int(
                    conn.execute("SELECT COUNT(*) FROM products WHERE tags_json LIKE ?", (f'%"{seg}"%',)).fetchone()[0]
                )

        return {
            "total": int(total_row["cnt"]),
            "items": [self._serialize_product(r) for r in rows],
            "segment_counts": counts,
        }

    def get_products_by_ids(self, product_ids: List[int]) -> List[Dict[str, Any]]:
        if not product_ids:
            return []
        placeholders = ",".join("?" for _ in product_ids)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM products WHERE id IN ({placeholders})",
                [int(pid) for pid in product_ids],
            ).fetchall()
        return [self._serialize_product(r) for r in rows]

    def export_products_csv(self, **filters: Any) -> str:
        res = self.query_products(**filters, limit=10000, offset=0)
        buf = io.StringIO()
        buf.write("\ufeff")
        writer = csv.writer(buf)
        writer.writerow(
            [
                "shop_id",
                "item_id",
                "name",
                "price_vnd",
                "comm_percent",
                "historical_sold",
                "monthly_sold",
                "stock",
                "ctime_iso",
                "niche_score",
                "segments",
                "source_category",
                "categories",
                "rating_star",
                "shop_location",
                "product_url",
            ]
        )
        for p in res["items"]:
            ctime_iso = (
                datetime.fromtimestamp(p["ctime"], tz=timezone.utc).strftime("%Y-%m-%d")
                if p.get("ctime")
                else ""
            )
            writer.writerow(
                [
                    p["shop_id"],
                    p["item_id"],
                    p["name"],
                    int(round(p["price_vnd"])),
                    p["comm_percent"],
                    p["historical_sold"],
                    p.get("monthly_sold") if p.get("monthly_sold") is not None else "",
                    p["stock"],
                    ctime_iso,
                    p["niche_score"],
                    ",".join(p.get("tags") or []),
                    p.get("source_category_name") or "",
                    " > ".join(p.get("categories") or []),
                    p.get("rating_star") if p.get("rating_star") is not None else "",
                    p.get("shop_location") or "",
                    p["product_url"],
                ]
            )
        return buf.getvalue()
