# Thiết kế: Thống kê Video Creator (View cao nhất) theo Sản phẩm — Hướng A

## Mục tiêu
Hiển thị thông tin video Shopee của nhà sáng tạo nội dung có lượt xem cao nhất (trong tập video đã quét) ngay bên cạnh mỗi sản phẩm trong `shopee-product-crawler`, hỗ trợ lọc, sắp xếp, xuất CSV/JSON và xem danh sách video mẫu gắn sản phẩm đó.

## Giới hạn API đã kiểm chứng
- ChoCode (`shopee-api.chocode.com.vn`) hiện không có endpoint tìm toàn bộ video của mọi creator theo `item_id`. `GET /v1/shopee/get_product_creator_videos` đòi hỏi `user_id` cụ thể (nếu bỏ trống/0 sẽ rơi về mặc định `1094835228`).
- Giải pháp Hướng A quét nguồn video theo chiều ngược lại từ 3 kênh có API hoạt động tốt (`get_common_video_timeline`, `get_hashtag_videos` + `recommend_video_hashtags`, `get_user_most_viewed_videos`), lưu vào SQLite (`creator_videos` + `video_product_links`), rồi tự động đối chiếu (`item_id`) sang bảng `products`.

## Lược đồ SQLite mới (`crawler/db.py`)
1. Bảng `creator_videos`:
   - `post_id TEXT PRIMARY KEY`
   - `user_id INTEGER NOT NULL DEFAULT 0`
   - `user_name TEXT NULL`, `creator_nick TEXT NULL`
   - `views INTEGER NOT NULL DEFAULT 0`, `likes INTEGER NOT NULL DEFAULT 0`, `comments INTEGER NOT NULL DEFAULT 0`
   - `caption TEXT NULL`, `video_url TEXT NULL`, `cover_url TEXT NULL`
   - `source_type TEXT NOT NULL DEFAULT 'timeline'`, `source_ref TEXT NULL`, `fetched_at TEXT NOT NULL`
2. Bảng `video_product_links`:
   - `post_id TEXT NOT NULL REFERENCES creator_videos(post_id) ON DELETE CASCADE`
   - `shop_id INTEGER NOT NULL DEFAULT 0`
   - `item_id INTEGER NOT NULL`
   - `is_anchor INTEGER NOT NULL DEFAULT 0`
   - `PRIMARY KEY (post_id, item_id)`
3. Cột bổ sung trên `products` (migration `ALTER TABLE` tự động nếu chưa có):
   - `max_video_views INTEGER NULL`
   - `sampled_video_count INTEGER NOT NULL DEFAULT 0`
   - `top_video_post_id TEXT NULL`
   - `top_video_creator_id INTEGER NULL`
   - `top_video_creator_name TEXT NULL`
   - `top_video_url TEXT NULL`
   - `top_video_caption TEXT NULL`
   - `video_synced_at TEXT NULL`

## Luồng Worker (`mode = "video_index"`)
- Nhận danh sách `targets` gồm:
  - `{"kind": "timeline"}` -> quét `pages_per_target` trang `POST /v1/shopee/get_common_video_timeline`
  - `{"kind": "hashtag", "hashtag": "<id hoặc từ khoá>"}` -> nếu không phải toàn chữ số, tra `hashtag_id` qua `GET /v1/shopee/recommend_video_hashtags` rồi quét `pages_per_target` trang `GET /v1/shopee/get_hashtag_videos`
  - `{"kind": "creator_batch", "user_ids": [...]}` -> gọi `POST /v1/shopee/get_user_most_viewed_videos` theo lô `req_user_ids`
- Phân tích bài đăng qua helper thống nhất `parse_shopee_video_post`, trích toàn bộ sản phẩm từ `anchor_product` + `item_list`, upsert vào `creator_videos` & `video_product_links`, rồi chạy `sync_product_video_stats()` cập nhật cột thống kê trên `products`.
- Khi `upsert_products()` lưu sản phẩm mới cào, tự động gọi `sync_product_video_stats()` cho các `item_id` vừa lưu để sản phẩm mới tự khớp với video đã index trước đó.
