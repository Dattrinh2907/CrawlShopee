from __future__ import annotations

import sys
from pathlib import Path
from urllib.parse import parse_qsl, urlencode

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from crawler.app import create_app  # noqa: E402


class VercelPathRestoreMiddleware:
    """Restore original request path when Vercel rewrites `/(.*)` to `/api/index`."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") in ("http", "websocket"):
            raw_qs = scope.get("query_string", b"").decode("latin-1")
            pairs = parse_qsl(raw_qs, keep_blank_values=True)
            restored_path = None
            kept_pairs = []
            for k, v in pairs:
                if k == "__vercel_path" and restored_path is None:
                    restored_path = v
                else:
                    kept_pairs.append((k, v))

            current_path = scope.get("path", "/")
            if restored_path is not None:
                if not restored_path.startswith("/"):
                    restored_path = f"/{restored_path}"
                scope = dict(scope)
                scope["path"] = restored_path
                scope["raw_path"] = restored_path.encode("utf-8")
                scope["query_string"] = urlencode(kept_pairs).encode("latin-1")
            elif current_path in ("/api/index", "/api/index.py"):
                scope = dict(scope)
                scope["path"] = "/"
                scope["raw_path"] = b"/"

        await self.app(scope, receive, send)


fastapi_app = create_app(serverless=True)
app = VercelPathRestoreMiddleware(fastapi_app)

__all__ = ["app", "fastapi_app", "VercelPathRestoreMiddleware"]
