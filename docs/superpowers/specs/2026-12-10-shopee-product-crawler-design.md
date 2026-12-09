# Design Document: Shopee Affiliate & Niche Product Crawler Dashboard

**Date:** 2026-12-10
**Project:** `/Users/datflex/.gemini/antigravity/scratch/shopee-product-crawler` (Standalone project, port `1235`)
**Status:** Ready for User Approval

---

## 1. Intent & Why

Build a standalone, local-first product research & crawling dashboard using ChoCode's Shopee API (`https://shopee-api.chocode.com.vn`) so the user can systematically discover, enrich, filter, classify, and export Shopee products by:
- **Sales volume** (`historical_sold`, `sold`, `monthly_sold`)
- **New products** (by item creation time `ctime`)
- **Niche products** (moderate demand, low saturation, healthy commission & stock)
- **Affiliate commission %** (`comm_rate`)
- **Price range** (`min -> max` VNĐ)
- **Inventory stock** (`stock`)
- **Category** (single category, multiple selected categories, or all categories from Shopee's category tree)

---

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
- **Category-driven & niche-keyword crawling:** Fetch Shopee's category tree (`GET /v1/shopee/get_category_tree`) and crawl across 1, many, or all level-1/level-2 categories, plus user-supplied niche keywords.
- **Multi-step data enrichment within rate limits:** Combine `search_item_for_clip` (commission % + discovery) with batched `query_affiliate_items` (`stock`, `historical_sold`, `ctime`, `price`, `discount`) and optional `get_item_detail` (`categories` breadcrumb, `monthly_sold`, `rating_star`, `rev_true`).
- **Configurable rate-limit governor:** Respect ChoCode's 10 req/min free-plan limit by default (configurable RPM in UI/DB) with pause/resume/cancel controls and automatic HTTP 429 backoff.
- **Instant local filtering & classification:** Persist all crawled items in SQLite (`data/crawler.db`) so changing price, sales, commission, newness, stock, or segment filters runs instantaneously without extra API calls.
- **Automatic segmentation & export:** Tag every product (`best_seller`, `new_product`, `niche`, `high_commission`) using configurable thresholds and export filtered tables to UTF-8-BOM CSV (Excel-ready) or JSON.

### Non-Goals
- Posting or scheduling Shopee Videos (handled separately by `shopee-video-automation` on port `1234`).
- Headless browser scraping of `shopee.vn` (uses ChoCode REST API exclusively).
- Multi-user authentication or SaaS billing.

### Anti-Goals
- **Relying on `search_items` server-side sorting:** Observed live that `GET /v1/shopee/search_items` ignores `sort_by=sales` / `sort_by=ctime` and returns `sold=0` with empty `categories`. All sorting/filtering MUST happen on enriched local SQLite data.
- **Calling blocked WAF endpoints in the main crawler:** Never depend on `get_affiliate_product_offers` or `get_flash_sale_items` (both observed returning `HTTP 429 / 90309999` Shopee anti-abuse throttle).
- **Wasting quota with 1-by-1 item enrichment:** Always batch up to 20 `(shop_id, item_id)` pairs per `POST /v1/shopee/query_affiliate_items` call.

---

## 3. Observed ChoCode API Constraints, Auth & Data Mapping

1. **Auth & Error Contract:**
   - All ChoCode requests send header `X-API-Key: <SHOPEE_API_KEY>`.
   - Read-only discovery/enrichment endpoints (`get_category_tree`, `search_item_for_clip`, `query_affiliate_items`, `get_item_detail`) work with `X-API-Key` alone (using ChoCode's `default_server` session or any existing Firebase cookie already bound to that key) — no cookie management UI is required in this standalone crawler.
   - Business errors are raised when `error` is present and `!= 0` OR `code` is present and `!= 0`. HTTP `429` (`Rate limit` or `90309999` throttle) triggers backoff & retry inside the rate-limit governor.
2. **`GET /v1/shopee/get_category_tree`**
   - Works live. Observed **27 level-1 categories** and **286 level-2 subcategories** (`catid`, `parent_catid`, `name`, `display_name`, `level`, `children[]`).
   - Because `search_item_for_clip` searches by `keyword` rather than server-side `catid`, category-driven crawls use each selected category's `display_name` (and optional sub-keywords) as the search keyword. In `all_categories` mode, the crawler targets the **27 level-1 categories** by default (configurable to include level-2 subcategories when desired, avoiding multi-hour 286-category runs at 8 RPM).
3. **`POST /v1/shopee/search_item_for_clip`** (standardized discovery endpoint)
   - Works live. Body: `{"keyword": str, "limit": 20, "page_context": str}` (`"0"` initially, then `data.next_page_context`).
   - Returns `data.search_result[].item_info` with `item_id`, `shop_id`, `name`, `image` (CDN ID), `price` (`10^5`-scaled VNĐ), and `affiliate.comm_rate` (`10^3`-scaled %, e.g. `8000` → `8.0%`).
   - Returns `has_more` and `next_page_context` for pagination. Missing/zeroed fields on search: `sold=0`, no `stock`, no `ctime`, no `categories`.
4. **`POST /v1/shopee/query_affiliate_items`**
   - Works live. Body: `{"items": [[shop_id, item_id], ...], "need_item_info": true}` (batched up to 20 pairs per call).
   - Returns `data.items[].item` containing **`stock`**, **`sold`**, **`historical_sold`**, **`ctime`**, **`price`** (`10^5`-scaled), **`discount`**, `name`, `image`.
5. **`GET /v1/shopee/get_item_detail?shop_id=...&item_id=...`**
   - Works live. Returns **`categories`** (actual Shopee breadcrumb array, e.g. `["Sắc Đẹp", "Chăm sóc tóc", "Dầu gội"]`), **`monthly_sold`**, **`rating_star`**, **`rating_count`**, **`shop_location`**, **`rev_true`**, **`url_product`**.
   - Costs 1 API call per item, so it is optional (`enrich_detail: bool`, default `False` during crawl) or triggered asynchronously via `POST /api/products/enrich-selected`.
6. **Rate Limit:** ChoCode free plan enforces **10 requests/minute** (`HTTP 429`), so the client enforces a sliding-window / min-interval governor (default `8 req/min`, configurable in Settings).

---

## 4. Architecture & Data Model

### 4.1 Project Structure (`/Users/datflex/.gemini/antigravity/scratch/shopee-product-crawler`)
- `pyproject.toml` (`fastapi`, `uvicorn[standard]`, `httpx`, `python-dotenv`, Python >= 3.9)
- `.env.example`, `.gitignore`
- `crawler/`
  - `crawler/__init__.py`
  - `crawler/client.py` — ChoCode API client (`get_category_tree`, `search_item_for_clip`, `query_affiliate_items`, `get_item_detail`) with sliding-window / min-interval rate limiter + HTTP 429 backoff.
  - `crawler/classifier.py` — Pure deterministic product scoring & segmentation (`classify_product(product, thresholds)` -> tags, `niche_score`).
  - `crawler/db.py` — SQLite WAL persistence (`categories`, `crawl_jobs`, `products`, `crawl_logs`, `settings`), fast SQL filtering/sorting, CSV/JSON export queries.
  - `crawler/worker.py` — Background asyncio crawl worker with Pause / Resume / Cancel support and crash recovery.
  - `crawler/app.py` — FastAPI app + REST API + static SPA serving on port `1235`.
  - `crawler/static/index.html`, `styles.css`, `app.js` — Modern Web UI.
- `main.py` — Optional CLI runner (`sync-categories`, `crawl`, `export`, `serve`).
- `tests/` — Unit & integration tests (`test_classifier.py`, `test_db.py`, `test_worker.py`, `test_api.py`).

### 4.2 SQLite Schema (`data/crawler.db`)

1. **`settings`** (`key TEXT PRIMARY KEY`, `value TEXT NOT NULL`, `updated_at TEXT NOT NULL`)
   - Stores configurable `requests_per_minute` (default `8`), `batch_size` (`20`), and classification thresholds (`best_seller_min_sold=500`, `new_days=30`, `niche_min_sold=10`, `niche_max_sold=300`, `niche_min_comm=5.0`, `niche_min_stock=10`, `high_comm_min=10.0`).
2. **`categories`**
   - `catid` INTEGER PRIMARY KEY
   - `parent_catid` INTEGER NOT NULL DEFAULT 0
   - `name` TEXT NOT NULL
   - `display_name` TEXT NOT NULL
   - `level` INTEGER NOT NULL
   - `updated_at` TEXT NOT NULL
3. **`crawl_jobs`**
   - `id` INTEGER PRIMARY KEY AUTOINCREMENT
   - `name` TEXT NOT NULL
   - `mode` TEXT NOT NULL (`categories` | `all_categories` | `keywords` | `enrich_detail`)
   - `targets_json` TEXT NOT NULL (list of `{catid, keyword}` for discovery modes, or `{product_id, shop_id, item_id}` for `enrich_detail`)
   - `pages_per_target` INTEGER NOT NULL DEFAULT 2
   - `enrich_detail` INTEGER NOT NULL DEFAULT 0
   - `pre_filter_json` TEXT NOT NULL DEFAULT `'{}'` (optional `price_min`, `price_max`, `min_comm`, `min_stock` to skip detail calls on non-matching items)
   - `status` TEXT NOT NULL (`pending` | `running` | `paused` | `completed` | `failed` | `cancelled`)
   - `total_targets` INTEGER NOT NULL DEFAULT 0
   - `completed_targets` INTEGER NOT NULL DEFAULT 0
   - `items_found` INTEGER NOT NULL DEFAULT 0
   - `items_saved` INTEGER NOT NULL DEFAULT 0
   - `error_message` TEXT NULL
   - `created_at` TEXT NOT NULL, `updated_at` TEXT NOT NULL, `finished_at` TEXT NULL
4. **`products`**
   - `id` INTEGER PRIMARY KEY AUTOINCREMENT
   - `shop_id` INTEGER NOT NULL
   - `item_id` INTEGER NOT NULL
   - `name` TEXT NOT NULL
   - `price_vnd` REAL NOT NULL
   - `discount` INTEGER NULL
   - `comm_rate_bps` INTEGER NOT NULL DEFAULT 0
   - `comm_percent` REAL NOT NULL DEFAULT 0.0
   - `has_extra_commission` INTEGER NOT NULL DEFAULT 0
   - `sold` INTEGER NOT NULL DEFAULT 0
   - `historical_sold` INTEGER NOT NULL DEFAULT 0
   - `monthly_sold` INTEGER NULL
   - `stock` INTEGER NOT NULL DEFAULT 0
   - `ctime` INTEGER NULL (Unix epoch seconds; normalized if ms)
   - `rating_star` REAL NULL
   - `rating_count` INTEGER NULL
   - `shop_location` TEXT NULL
   - `source_catid` INTEGER NULL (crawl target category ID; kept separate from verified `categories_json` breadcrumbs because keyword-based discovery may include adjacent items)
   - `source_category_name` TEXT NULL
   - `categories_json` TEXT NOT NULL DEFAULT `'[]'` (verified Shopee breadcrumb from `get_item_detail`)
   - `image_url` TEXT NULL
   - `product_url` TEXT NOT NULL
   - `source_keyword` TEXT NULL
   - `tags_json` TEXT NOT NULL DEFAULT `'[]'` (computed segments)
   - `niche_score` REAL NOT NULL DEFAULT 0.0
   - `detail_enriched` INTEGER NOT NULL DEFAULT 0
   - `last_crawled_at` TEXT NOT NULL
   - UNIQUE(`shop_id`, `item_id`)
5. **`crawl_logs`**
   - `id` INTEGER PRIMARY KEY AUTOINCREMENT
   - `job_id` INTEGER NOT NULL REFERENCES `crawl_jobs(id)` ON DELETE CASCADE
   - `level` TEXT NOT NULL, `message` TEXT NOT NULL, `created_at` TEXT NOT NULL

### 4.3 Classification & Niche Scoring
- On every upsert (and whenever thresholds are saved in Settings, re-compute in DB):
  - `best_seller`: `historical_sold >= best_seller_min_sold`
  - `new_product`: `ctime` is non-null and `(now_epoch - ctime) <= new_days * 86400`
  - `niche`: `niche_min_sold <= historical_sold <= niche_max_sold` AND `comm_percent >= niche_min_comm` AND `stock >= niche_min_stock`
  - `high_commission`: `comm_percent >= high_comm_min`
- `niche_score` (0..100 heuristic for sorting niche gems): rewards higher `comm_percent`, sweet-spot `historical_sold` (not 0 and not hyper-saturated), and healthy `stock`.

### 4.4 REST API Endpoints & Web UI (`127.0.0.1:1235`)
- `GET /api/health`
- `GET /api/categories` & `POST /api/categories/sync`
- `POST /api/crawl-jobs`, `GET /api/crawl-jobs`, `GET /api/crawl-jobs/{id}/logs`, `POST /api/crawl-jobs/{id}/{pause,resume,cancel}`, `DELETE /api/crawl-jobs/{id}`
- `GET /api/products` — Supports query filters: `q`, `catid`, `category_text`, `segment`, `price_min`, `price_max`, `comm_min`, `comm_max`, `sold_min`, `sold_max`, `stock_min`, `new_within_days`, `sort_by`, `order`, `limit`, `offset`.
- `POST /api/products/enrich-selected` — Enqueues an async `crawl_job` (`mode='enrich_detail'`) on the shared `CrawlerWorker` so enriching large selections never times out HTTP requests and respects the global RPM governor (returns `{job}`).
- `GET /api/products/export?format=csv|json&...` — Export matching products using the exact active filter query.
- `GET/PUT /api/settings` — Update rate limit RPM, API key (masked on GET), and classification thresholds.

---

## 5. What's Left to the Builder

- Visual layout & CSS tokens (Modern Web Guidance: `color-scheme: light dark`, responsive tables, native `<dialog>`).
- Exact `niche_score` formula weights.
- Batching cursor resumption details when a paused crawl job resumes.
