"""Deterministic product classification and niche scoring."""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Tuple, Union


@dataclass
class ClassificationThresholds:
    best_seller_min_sold: int = 500
    new_days: int = 30
    niche_min_sold: int = 10
    niche_max_sold: int = 300
    niche_min_comm: float = 5.0
    niche_min_stock: int = 10
    high_comm_min: float = 10.0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def normalize_ctime_seconds(raw_ctime: Optional[Union[int, float]]) -> Optional[int]:
    """Normalize Unix epoch timestamps (seconds or milliseconds) into integer seconds."""
    if raw_ctime is None:
        return None
    try:
        val = int(float(raw_ctime))
    except (TypeError, ValueError):
        return None
    if val <= 0:
        return None
    # Anything > 10^11 is in milliseconds (post-1973 ms timestamps).
    if val > 100_000_000_000:
        val //= 1000
    return val


def classify_product(
    product: Dict[str, Any],
    thresholds: ClassificationThresholds,
    *,
    now_epoch: Optional[int] = None,
) -> Tuple[List[str], float]:
    """Return `(tags, niche_score)` for a normalized product record."""
    now_ts = now_epoch if now_epoch is not None else int(time.time())
    hist_sold = max(0, int(product.get("historical_sold") or 0))
    comm = max(0.0, float(product.get("comm_percent") or 0.0))
    stock = max(0, int(product.get("stock") or 0))
    ctime = normalize_ctime_seconds(product.get("ctime"))

    tags: List[str] = []
    if hist_sold >= thresholds.best_seller_min_sold:
        tags.append("best_seller")

    is_new = ctime is not None and 0 <= (now_ts - ctime) <= thresholds.new_days * 86400
    if is_new:
        tags.append("new_product")

    if (
        thresholds.niche_min_sold <= hist_sold <= thresholds.niche_max_sold
        and comm >= thresholds.niche_min_comm
        and stock >= thresholds.niche_min_stock
    ):
        tags.append("niche")

    if comm >= thresholds.high_comm_min:
        tags.append("high_commission")

    # Heuristic niche_score (0..100):
    # - Commission up to 40 pts (15%+ -> 40)
    # - Demand sweet spot up to 35 pts (inside [niche_min_sold..niche_max_sold] scores highest)
    # - Healthy stock up to 15 pts (50+ -> 15)
    # - Freshness bonus 10 pts if new_product
    comm_score = min(40.0, (comm / 15.0) * 40.0)
    if hist_sold <= 0:
        demand_score = 0.0
    elif hist_sold < thresholds.niche_min_sold:
        demand_score = (hist_sold / max(1, thresholds.niche_min_sold)) * 18.0
    elif hist_sold <= thresholds.niche_max_sold:
        mid = (thresholds.niche_min_sold + thresholds.niche_max_sold) / 2.0
        span = max(1.0, (thresholds.niche_max_sold - thresholds.niche_min_sold) / 2.0)
        closeness = max(0.0, 1.0 - abs(hist_sold - mid) / span)
        demand_score = 25.0 + 10.0 * closeness
    else:
        demand_score = max(12.0, 25.0 - min(13.0, (hist_sold - thresholds.niche_max_sold) / 200.0))

    stock_score = min(15.0, (stock / 50.0) * 15.0) if stock > 0 else 0.0
    freshness_score = 10.0 if is_new else 0.0
    niche_score = round(min(100.0, comm_score + demand_score + stock_score + freshness_score), 2)

    return tags, niche_score
