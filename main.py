"""Optional CLI entrypoint for syncing categories, exporting CSV, or launching the Web UI."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
from typing import List, Optional

import uvicorn
from dotenv import load_dotenv

from crawler.client import DEFAULT_BASE_URL, CrawlerClient
from crawler.db import Database

PROJECT_ROOT = Path(__file__).resolve().parent


def main(argv: Optional[List[str]] = None) -> int:
    load_dotenv(PROJECT_ROOT / ".env")
    parser = argparse.ArgumentParser(prog="shopee-crawler", description="Shopee Product Crawler CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_serve = sub.add_parser("serve", help="Chạy Web UI ở cổng 1235")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=int(os.getenv("PORT", "1235")))

    sub.add_parser("sync-categories", help="Đồng bộ cây ngành hàng Shopee về SQLite")

    p_exp = sub.add_parser("export", help="Xuất sản phẩm đã cào ra file CSV")
    p_exp.add_argument("--out", default="exports/products.csv")
    p_exp.add_argument("--segment", default="all")
    p_exp.add_argument("--price-min", type=float)
    p_exp.add_argument("--price-max", type=float)
    p_exp.add_argument("--comm-min", type=float)
    p_exp.add_argument("--sold-min", type=int)
    p_exp.add_argument("--stock-min", type=int)

    args = parser.parse_args(argv)
    db = Database(PROJECT_ROOT / "data" / "crawler.db")
    db.init_schema()

    if args.cmd == "serve":
        uvicorn.run("crawler.app:app", host=args.host, port=args.port, reload=False)
        return 0

    if args.cmd == "sync-categories":
        cfg = db.get_settings(mask_secret_key=False)
        key = (os.getenv("SHOPEE_API_KEY", "").strip() or str(cfg.get("api_key") or "").strip())
        if not key:
            raise SystemExit("Thiếu SHOPEE_API_KEY trong .env hoặc tab Cài đặt trên Web UI.")
        with CrawlerClient(key, os.getenv("SHOPEE_API_BASE_URL", DEFAULT_BASE_URL)) as client:
            resp = client.get_category_tree()
        count = db.upsert_categories((resp.get("data") or {}).get("category_list") or [])
        print(f"Synced {count} categories.")
        return 0

    if args.cmd == "export":
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        csv_text = db.export_products_csv(
            segment=args.segment,
            price_min=args.price_min,
            price_max=args.price_max,
            comm_min=args.comm_min,
            sold_min=args.sold_min,
            stock_min=args.stock_min,
        )
        out_path.write_text(csv_text, encoding="utf-8")
        print(f"Exported to {out_path}")
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
