# Shopee Product Crawler (Standalone)

Công cụ độc lập cào, làm giàu dữ liệu, phân loại và xuất sản phẩm Shopee kèm thống kê Video Creator qua **ChoCode Shopee API** (`https://shopee-api.chocode.com.vn`), mặc định chạy tại `http://127.0.0.1:1235`.

> Repo này không chứa API Key hay dữ liệu cá nhân (`data/` và `.env` đã nằm trong `.gitignore`). Người dùng mới chỉ cần tạo `.env` từ `.env.example` hoặc nhập API Key trực tiếp trên giao diện Web UI.

## Tính năng chính
- **Đồng bộ cây ngành hàng Shopee** (`GET /v1/shopee/get_category_tree`) gồm 27 ngành cấp 1 và 286 ngành con cấp 2.
- **Đa nguồn cào sản phẩm linh hoạt:**
  - `unisearch` (Mặc định): Toàn cục WAF-Free, 50 SP/trang, trả về đầy đủ `% hoa hồng`.
  - `affiliate_clip` (`search_item_for_clip`): Video Affiliate Clip, 20 SP/trang, có `% hoa hồng`.
  - `all` (`search_items`): Tìm kiếm thường toàn sàn (10 SP/trang, không kèm `% hoa hồng`).
- **Gom lô làm giàu & tiết kiệm quota:** Gọi `query_affiliate_items` (20 SP/lần) lấy tồn kho (`stock`), lượt bán (`historical_sold`), ngày tạo (`ctime`), chiết khấu; tuỳ chọn gọi `get_item_detail` khi cần breadcrumb/đánh giá chi tiết; hỗ trợ Tạm dừng / Tiếp tục / Huỷ và điều tiết tốc độ (mặc định 8 req/phút).
- **Thống kê Video Creator (Max View) cạnh sản phẩm (`video_index`):** Quét bảng tin Shopee Video, hashtag hoặc Watchlist Creator `user_id` rồi tự khớp theo `item_id` để hiển thị video nhiều view nhất kèm link MP4.
- **Lọc, sắp xếp & thao tác nhanh trên SQLite:**
  - Bộ lọc tích hợp: 4 ô tick nhãn (`Bán chạy`, `Sản phẩm mới`, `Sản phẩm ngách`, `Hoa hồng cao` — mặc định bỏ tick để xem mọi SP), lọc giá, % hoa hồng, lượt bán, tồn kho, độ mới, view video creator; mũi tên sắp xếp trên toàn bộ tiêu đề cột.
  - Sao chép nhanh link SP / link video MP4 từng dòng hoặc theo các ô đã tick; xoá SP đã chọn hoặc xoá toàn bộ; xuất **CSV (UTF-8 BOM)** và **JSON**.

## Cài đặt & Nhập API Key cho người dùng mới

```bash
git clone <URL_REPO_CUA_BAN>
cd shopee-product-crawler
uv sync
```

### Chọn 1 trong 2 cách nhập ChoCode API Key:
- **Cách 1 — Qua file `.env` (khuyên dùng):**
  ```bash
  cp .env.example .env
  ```
  Mở `.env` và điền key của bạn vào dòng:
  ```env
  SHOPEE_API_KEY=your_chocode_api_key_here
  ```
- **Cách 2 — Nhập trực tiếp trên Web UI:**
  Chạy server bình thường (không cần tạo `.env` trước), mở `http://127.0.0.1:1235` → vào tab **Cài đặt & Ngưỡng phân loại** → dán **ChoCode API Key** của bạn → bấm **Lưu cài đặt**. Key sẽ được lưu cục bộ trong `data/crawler.db` (đã bị `.gitignore` bỏ qua).

## Khởi chạy Web UI

```bash
uv run python -m crawler.app
```

Mở trình duyệt tại: `http://127.0.0.1:1235`

## CLI phụ trợ

```bash
uv run python main.py sync-categories
uv run python main.py export --segment niche --comm-min 8 --out exports/niche.csv
```

## Chạy test

```bash
uv run python -m unittest discover -s tests -v
```
