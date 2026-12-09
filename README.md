# Shopee Product Crawler (Standalone)

Công cụ độc lập cào, làm giàu dữ liệu, phân loại và xuất sản phẩm Shopee Affiliate qua **ChoCode Shopee API** (`https://shopee-api.chocode.com.vn`), mặc định chạy tại `http://127.0.0.1:1235`.

## Tính năng chính
- **Đồng bộ cây ngành hàng Shopee** (`GET /v1/shopee/get_category_tree`) gồm 27 ngành cấp 1 và 286 ngành con cấp 2.
- **Cào & làm giàu hàng loạt tiết kiệm quota:** Tìm sản phẩm + `% hoa hồng` (`search_item_for_clip`) rồi gom lô 20 SP/request qua `query_affiliate_items` để lấy **tồn kho (`stock`)**, **lượt bán (`historical_sold`)**, **ngày tạo (`ctime`)**, giá và chiết khấu; có điều tiết tốc độ (mặc định 8 request/phút) và hỗ trợ Tạm dừng / Tiếp tục / Huỷ.
- **Làm giàu chi tiết theo nhu cầu (`get_item_detail`):** Lấy thêm breadcrumb ngành hàng chi tiết (`categories`), lượt bán tháng (`monthly_sold`), đánh giá & vị trí shop.
- **Lọc & Phân loại tức thì trên SQLite:**
  - Lượt bán (`min → max`), sản phẩm mới (`ctime` trong N ngày), sản phẩm ngách (`niche_score`), `% hoa hồng`, khoảng giá `min → max` (VNĐ), tồn kho tối thiểu, ngành hàng.
  - Tự động gắn nhãn: `Bán chạy`, `Sản phẩm mới`, `Sản phẩm ngách`, `Hoa hồng cao` (có thể chỉnh ngưỡng trong tab Cài đặt).
- **Xuất dữ liệu:** Tải trực tiếp file **CSV (UTF-8 BOM mở chuẩn bằng Excel)** hoặc **JSON** theo bộ lọc đang chọn.

## Khởi chạy Web UI

```bash
cd /Users/datflex/.gemini/antigravity/scratch/shopee-product-crawler
uv sync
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
