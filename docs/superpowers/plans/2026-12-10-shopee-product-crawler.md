# Shopee Affiliate & Niche Product Crawler Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a standalone FastAPI + SQLite + Asyncio Crawler Worker + Modern Web UI SPA on port `1235` at `/Users/datflex/.gemini/antigravity/scratch/shopee-product-crawler` to crawl, batch-enrich, classify, filter, and export Shopee products by sales, newness, niche score, commission %, price range, stock, and category.

**Architecture:** Separate Python project (`crawler/`) using ChoCode's `X-API-Key` endpoints (`get_category_tree`, `search_item_for_clip`, batched `query_affiliate_items`, optional `get_item_detail`), governed by a configurable sliding-window RPM rate limiter. Data persists in SQLite WAL (`data/crawler.db`) so local filtering, classification, and CSV/JSON exports execute instantaneously without re-calling ChoCode.

**Tech Stack:** Python >= 3.9 (`uv`), FastAPI, Uvicorn, `httpx`, `python-dotenv`, SQLite3, Vanilla ES Modules + Modern CSS (`<dialog>`, `color-scheme` + `light-dark()`, `@container` responsive tables).

**Spec:** `docs/superpowers/specs/2026-12-10-shopee-product-crawler-design.md`

## Global Constraints

- Standalone project at `/Users/datflex/.gemini/antigravity/scratch/shopee-product-crawler`, default server port `1235`.
- Base URL default: `https://shopee-api.chocode.com.vn`; auth header: `X-API-Key`.
- Business response check: raise `ChoCodeAPIError` when `error` is present and `!= 0` OR `code` is present and `!= 0`.
- Rate-limit safety: default `requests_per_minute = 8` (below ChoCode's 10 req/min free-plan limit), plus automatic HTTP `429` backoff/retry.
- Price & commission scaling: `search_item_for_clip` and `query_affiliate_items` return `price` scaled by `10^5` (`price_vnd = price / 100000`) and `affiliate.comm_rate` scaled by `10^3` (`comm_percent = comm_rate / 1000`).
- Batch enrichment: always batch up to 20 `(shop_id, item_id)` pairs per `POST /v1/shopee/query_affiliate_items` call.
- Never rely on `GET /v1/shopee/search_items`, `get_affiliate_product_offers`, or `get_flash_sale_items`.
- Never expose raw `api_key` in `GET /api/settings` (return masked preview + `has_api_key` boolean).

## Review Focus

1. **Millisecond vs second `ctime` timestamps & missing `ctime`/`stock`:** Shopee endpoints sometimes return `ctime` in milliseconds (`1790042630864`) or seconds (`1790042630`) or `None`; `new_product` classification and `new_within_days` SQL filter must normalize both accurately without crashing or misclassifying old items as new (tested in Task 2 & Task 3).
2. **Batch partial responses in `query_affiliate_items`:** If Shopee returns fewer items than requested or `None`/`malformed` entries in a batch of 20, the worker must enrich the returned items safely and persist discovered items without crashing the batch (tested in Task 4).
3. **Pause / Resume / Cancel & server restart mid-crawl:** A running crawl job paused by the user or interrupted by server restart (`status='running'` on boot -> reset to `'paused'`) must save progress (`completed_targets`, `items_found`, `items_saved`) and stop cleanly without holding DB locks (tested in Task 3 & Task 4).
4. **CSV export encoding & special characters:** Product names with commas, quotes, Vietnamese diacritics, or newlines must export cleanly as RFC-4180 UTF-8-BOM CSV (tested in Task 3).
5. **Web UI XSS, dialog `returnValue`, and 422 array errors:** Product names/categories/logs must be escaped via `escapeHtml`, `<dialog>` must not wipe `returnValue` in an earlier `close` listener, and `apiJson` must format FastAPI 422 array errors cleanly (tested in Task 5).

---

### Task 1: Project Setup & Rate-Limited ChoCode Crawler Client (`crawler/client.py`)

**Files:**
- Create: `pyproject.toml`, `.env.example`, `.gitignore`
- Create: `crawler/__init__.py`, `crawler/client.py`
- Create: `tests/__init__.py`, `tests/test_client.py`

**Interfaces:**
- Produces:
  - `ChoCodeAPIError(message: str, status_code: Optional[int] = None, payload: Optional[Dict[str, Any]] = None)`
  - `RateLimiter(requests_per_minute: int = 8)` with `acquire() -> None` and `update_rpm(rpm: int) -> None`
  - `CrawlerClient(api_key: str, base_url: str = DEFAULT_BASE_URL, requests_per_minute: int = 8, rate_limit_retry_wait: float = 20.0, rate_limit_retries: int = 2, client: Optional[httpx.Client] = None)`
  - Methods: `get_category_tree()`, `search_item_for_clip(keyword, limit=20, page_context="0")`, `query_affiliate_items(items, need_item_info=True)`, `get_item_detail(shop_id, item_id)`

- [ ] **Step 1: Scaffold `pyproject.toml`, `.env.example`, `.gitignore`, `crawler/__init__.py`, `tests/__init__.py` and run `uv sync`**
- [ ] **Step 2: Write failing tests in `tests/test_client.py`**
  - `test_client_raises_on_error_and_code_nonzero`
  - `test_client_retries_on_429_rate_limit_and_throttle`
  - `test_rate_limiter_spaces_requests_beyond_rpm_window` (with mocked `monotonic`/`sleep` clock)
  - `test_search_item_for_clip_and_query_affiliate_items_normalize_payload`
- [ ] **Step 3: Run tests to verify RED**
  Run: `uv run python -m unittest tests.test_client -v`
  Expected: FAIL (`ModuleNotFoundError: No module named 'crawler.client'`).
- [ ] **Step 4: Implement `crawler/client.py`**
  Implement `ChoCodeAPIError`, thread-safe sliding-window `RateLimiter`, and `CrawlerClient` with automatic HTTP `429` backoff and all 4 endpoint methods.
- [ ] **Step 5: Run tests to verify GREEN**
  Run: `uv run python -m unittest tests.test_client -v`
  Expected: PASS.

---

### Task 2: Product Classifier & Niche Scorer (`crawler/classifier.py`)

**Files:**
- Create: `crawler/classifier.py`
- Create: `tests/test_classifier.py`

**Interfaces:**
- Produces:
  - `ClassificationThresholds` dataclass (`best_seller_min_sold: int = 500`, `new_days: int = 30`, `niche_min_sold: int = 10`, `niche_max_sold: int = 300`, `niche_min_comm: float = 5.0`, `niche_min_stock: int = 10`, `high_comm_min: float = 10.0`)
  - `normalize_ctime_seconds(raw_ctime: Optional[Union[int, float]]) -> Optional[int]`
  - `classify_product(product: Dict[str, Any], thresholds: ClassificationThresholds, now_epoch: Optional[int] = None) -> Tuple[List[str], float]` (returns `(tags, niche_score)`)

- [ ] **Step 1: Write failing tests in `tests/test_classifier.py`**
  - `test_normalize_ctime_handles_ms_seconds_and_none` (verifies `1790042630864` -> `1790042630`, `1790042630` -> `1790042630`, `None`/`0` -> `None`)
  - `test_classify_product_assigns_multi_tags_correctly` (verifies `best_seller`, `new_product`, `niche`, `high_commission`)
  - `test_niche_score_ranks_sweet_spot_commission_and_stock_higher_than_zero_sales`
- [ ] **Step 2: Run tests to verify RED**
  Run: `uv run python -m unittest tests.test_classifier -v`
  Expected: FAIL (`ModuleNotFoundError`).
- [ ] **Step 3: Implement `crawler/classifier.py`**
  Implement `normalize_ctime_seconds`, `ClassificationThresholds`, and `classify_product`.
- [ ] **Step 4: Run tests to verify GREEN**
  Run: `uv run python -m unittest tests.test_classifier -v`
  Expected: PASS.

---

### Task 3: SQLite Storage, Filtering, Reclassification & Export (`crawler/db.py`)

**Files:**
- Create: `crawler/db.py`
- Create: `tests/test_db.py`

**Interfaces:**
- Consumes: `ClassificationThresholds`, `classify_product`, `normalize_ctime_seconds` (`crawler/classifier.py`).
- Produces:
  - `Database(db_path: Path)` with `init_schema()` (WAL once in `init_schema()`, `@contextmanager` closing connections)
  - Settings: `get_settings(mask_api_key: bool = True) -> Dict[str, Any]`, `update_settings(updates: Dict[str, Any]) -> Dict[str, Any]`, `get_thresholds() -> ClassificationThresholds`, `reclassify_all_products() -> int`
  - Categories: `upsert_categories(category_list: List[Dict[str, Any]]) -> int`, `list_categories() -> List[Dict[str, Any]]`
  - Crawl jobs & logs: `create_crawl_job(...) -> Dict[str, Any]`, `list_crawl_jobs() -> List[Dict[str, Any]]`, `get_crawl_job(job_id: int) -> Optional[Dict[str, Any]]`, `update_crawl_job(job_id: int, **fields) -> None`, `set_job_status(job_id: int, status: str, error_message: Optional[str] = None) -> bool`, `delete_crawl_job(job_id: int) -> bool`, `recover_stale_running_jobs() -> int`, `append_log(job_id: int, level: str, message: str) -> None`, `get_logs(job_id: int) -> List[Dict[str, Any]]`
  - Products & Export: `upsert_products(items: List[Dict[str, Any]]) -> int`, `query_products(...) -> Dict[str, Any]` (`items`, `total`, `segment_counts`), `get_products_by_ids(product_ids: List[int]) -> List[Dict[str, Any]]`, `export_products_csv(...) -> str`

- [ ] **Step 1: Write failing tests in `tests/test_db.py`**
  - `test_categories_upsert_and_tree_listing`
  - `test_products_upsert_filter_price_comm_sold_stock_new_and_segment`
  - `test_reclassify_all_products_after_threshold_change`
  - `test_export_csv_utf8_bom_and_quoting`
  - `test_recover_stale_running_jobs_marks_paused`
- [ ] **Step 2: Run tests to verify RED**
  Run: `uv run python -m unittest tests.test_db -v`
  Expected: FAIL (`ModuleNotFoundError`).
- [ ] **Step 3: Implement `crawler/db.py`**
  Implement `Database` with safe SQL parameterization across all filter fields (`q`, `catid`, `category_text`, `segment`, `price_min`, `price_max`, `comm_min`, `comm_max`, `sold_min`, `sold_max`, `stock_min`, `new_within_days`, `sort_by`, `order`, `limit`, `offset`) and UTF-8-BOM CSV generation using Python `csv.writer`.
- [ ] **Step 4: Run tests to verify GREEN**
  Run: `uv run python -m unittest tests.test_db -v`
  Expected: PASS.

---

### Task 4: Asyncio Crawl & Enrich Background Worker (`crawler/worker.py`)

**Files:**
- Create: `crawler/worker.py`
- Create: `tests/test_worker.py`

**Interfaces:**
- Consumes: `Database` (`crawler/db.py`), `CrawlerClient` (`crawler/client.py`).
- Produces:
  - `CrawlerWorker(db: Database, default_api_key: str = "", base_url: str = DEFAULT_BASE_URL, client_factory: Optional[Callable[[str, str, int], CrawlerClient]] = None, poll_interval_sec: float = 2.0)`
  - `async def start() -> None` (recovers stale running jobs to `paused`, spawns loop)
  - `async def stop() -> None`
  - `def wake() -> None`
  - `async def process_next_job_once() -> bool` (deterministic tick for tests)

- [ ] **Step 1: Write failing tests in `tests/test_worker.py`**
  - `test_crawl_job_discovers_batches_20_enriches_and_saves_products`: mock 25 search results -> verifies `query_affiliate_items` is called in batches of `[20, 5]`, `historical_sold`/`stock`/`ctime` are persisted and classified.
  - `test_crawl_job_with_enrich_detail_and_prefilter_skips_non_matching`: verifies `get_item_detail` is only called for items passing `pre_filter` (`min_stock`, `price_min..price_max`, `min_comm`).
  - `test_partial_or_malformed_query_affiliate_items_does_not_crash_batch`
  - `test_enrich_detail_mode_updates_categories_and_monthly_sold`
  - `test_pause_and_cancel_interrupts_running_job_cleanly`
- [ ] **Step 2: Run tests to verify RED**
  Run: `uv run python -m unittest tests.test_worker -v`
  Expected: FAIL (`ModuleNotFoundError`).
- [ ] **Step 3: Implement `crawler/worker.py`**
  Implement `CrawlerWorker` running one job at a time against the shared `CrawlerClient` RPM governor, checking job status (`paused`/`cancelled`) between pages & batches so Pause/Cancel respond immediately.
- [ ] **Step 4: Run tests to verify GREEN**
  Run: `uv run python -m unittest tests.test_worker -v`
  Expected: PASS.

---

### Task 5: FastAPI Backend, CLI & Modern Web UI (`crawler/app.py`, `crawler/static/`, `main.py`, `README.md`)

**Files:**
- Create: `crawler/app.py`, `main.py`, `README.md`
- Create: `crawler/static/index.html`, `crawler/static/styles.css`, `crawler/static/app.js`
- Create: `tests/test_api.py`

**Interfaces:**
- Consumes: `Database`, `CrawlerWorker`, `CrawlerClient`.
- Produces:
  - `create_app(db_path: Optional[Path] = None, default_api_key: Optional[str] = None, base_url: Optional[str] = None, client_factory: Optional[Callable] = None, start_worker: bool = True) -> FastAPI`
  - `app` listening by default on `127.0.0.1:1235`
  - All REST endpoints in Spec §4.4 + Modern Web UI SPA with 3 tabs: **Cào dữ liệu (Crawler)**, **Kho sản phẩm & Phân loại (Explorer)**, **Cài đặt (Settings)**, plus CLI (`sync-categories`, `crawl`, `export`, `serve`).

- [ ] **Step 1: Write failing tests in `tests/test_api.py`**
  - `test_health_and_settings_mask_api_key_and_reclassify_on_update`
  - `test_categories_sync_and_tree_endpoint`
  - `test_create_crawl_job_categories_all_categories_and_keywords`
  - `test_products_filter_sort_and_csv_json_export`
  - `test_enrich_selected_enqueues_async_job`
  - `test_static_web_ui_served_and_safe_dialog_js`
- [ ] **Step 2: Run tests to verify RED**
  Run: `uv run python -m unittest tests.test_api -v`
  Expected: FAIL (`ModuleNotFoundError`).
- [ ] **Step 3: Implement `crawler/app.py`, `main.py`, `crawler/static/*`, and `README.md`**
  Apply Modern Web Guidance (`<meta name="color-scheme" content="light dark">`, `light-dark()` + `prefers-color-scheme` fallback, native `<dialog closedby="any">` + Safari fallback without wiping `returnValue` before `onClose`, `@container` responsive tables, strict `escapeHtml` & URL checks, 422 array error formatting).
- [ ] **Step 4: Run full test suite & live server smoke check on port `1235`**
  Run: `uv run python -m unittest discover -s tests -v`
  Expected: All tests PASS.
