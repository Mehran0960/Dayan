"""Rank Dayan products for the next publishing round.

The queue uses only exact product-code matches between fresh channel videos
and the authenticated partner catalog. Scores are relative prioritization
signals, never probabilities of a sale.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timezone
import math
from typing import Any, Iterable

from .catalog import candidate_from_post
from .telegram import TelegramPost

MODEL_VERSION = "product-priority-v1"
DEFAULT_LIMIT = 8
DEFAULT_MAX_PER_CATEGORY = 2


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def _latest_snapshot(snapshot_state: dict[str, Any], post_id: str) -> dict[str, Any]:
    posts = snapshot_state.get("posts")
    if not isinstance(posts, dict):
        return {}
    record = posts.get(post_id)
    if not isinstance(record, dict):
        return {}
    observations = record.get("observations")
    if not isinstance(observations, list) or not observations:
        return {}
    latest = observations[-1]
    return latest if isinstance(latest, dict) else {}


def _log_ratio(value: float | None, maximum: float | None, cap: float) -> float:
    if value is None or value <= 0 or maximum is None or maximum <= 0:
        return 0.0
    denominator = math.log1p(maximum)
    if denominator <= 0:
        return 0.0
    return cap * min(1.0, math.log1p(value) / denominator)


def _discount_percent(product: dict[str, Any]) -> int:
    percent = _number(product.get("discount_percent"))
    if percent is not None and 0 <= percent <= 100:
        return int(round(percent))
    price = _number(product.get("price_toman"))
    sale = _number(product.get("discount_price_toman"))
    if price is not None and sale is not None and price > 0 and 0 < sale < price:
        return int(round((price - sale) / price * 100))
    return 0


def _effective_price(product: dict[str, Any], now: datetime) -> int | None:
    price = _number(product.get("price_toman"))
    sale = _number(product.get("discount_price_toman"))
    expiry = _parse_time(product.get("discount_expiration"))
    discount_is_current = expiry is None or expiry >= now
    if discount_is_current and sale is not None and sale > 0 and (price is None or sale < price):
        return int(sale)
    return int(price) if price is not None and price > 0 else None


def _discount_expired(product: dict[str, Any], now: datetime) -> bool:
    expiry = _parse_time(product.get("discount_expiration"))
    return expiry is not None and expiry < now


def _video_signals(
    post: TelegramPost,
    snapshot_state: dict[str, Any],
    now: datetime,
) -> dict[str, Any] | None:
    if post.media_type != "video" or not post.post_id:
        return None
    candidate = candidate_from_post(post)
    if not candidate.product_codes:
        return None

    snapshot = _latest_snapshot(snapshot_state, str(post.post_id))
    views_values = [
        value for value in (post.views, snapshot.get("views"))
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0
    ]
    views = max(views_values) if views_values else 0
    velocity = _number(snapshot.get("views_per_hour"))
    acceleration = _number(snapshot.get("views_acceleration_per_hour_squared"))
    posted_at = _parse_time(post.posted_at)
    age_days = max(0.0, (now - posted_at).total_seconds() / 86400) if posted_at else None

    # Old campaign clips are not promoted just because they once performed well.
    if age_days is not None and age_days > 30:
        return None

    return {
        "post_id": str(post.post_id),
        "permalink": post.permalink or f"https://t.me/Dayan_video/{post.post_id}",
        "posted_at": post.posted_at,
        "product_codes": list(candidate.product_codes),
        "category": candidate.category,
        "views": views,
        "views_per_hour": velocity,
        "views_acceleration_per_hour_squared": acceleration,
        "age_days": age_days,
        "has_purchase_call_to_action": candidate.has_purchase_call_to_action,
        "has_urgency_language": candidate.has_urgency_language,
        "price_mentions": [
            item.amount for item in candidate.price_mentions if item.currency == "TOMAN"
        ],
        "commission_mention_count": len(candidate.commission_mentions),
        "observations_count": len(
            snapshot_state.get("posts", {}).get(str(post.post_id), {}).get("observations", [])
        ) if isinstance(snapshot_state.get("posts"), dict) and
             isinstance(snapshot_state.get("posts", {}).get(str(post.post_id)), dict) and
             isinstance(snapshot_state.get("posts", {}).get(str(post.post_id), {}).get("observations"), list)
        else 0,
    }


def _price_mismatch(video: dict[str, Any], product: dict[str, Any], now: datetime) -> bool:
    source_prices = video.get("price_mentions") or []
    product_price = _effective_price(product, now)
    if not source_prices or product_price is None:
        return False
    closest_ratio = min(
        abs(float(source_price) - product_price) / max(float(source_price), product_price)
        for source_price in source_prices if source_price > 0
    )
    return closest_ratio > 0.20


def _video_score(
    video: dict[str, Any],
    *,
    max_acceleration: float | None,
    max_velocity: float | None,
    max_views: float | None,
) -> tuple[float, str]:
    acceleration = video.get("views_acceleration_per_hour_squared")
    velocity = video.get("views_per_hour")
    views = float(video.get("views") or 0)
    if acceleration is not None and acceleration > 0 and velocity is not None and velocity > 0:
        momentum = _log_ratio(acceleration, max_acceleration, 30)
        signal_type = "acceleration"
    elif velocity is not None and velocity > 0:
        momentum = _log_ratio(velocity, max_velocity, 24)
        signal_type = "velocity"
    else:
        momentum = _log_ratio(views, max_views, 12)
        signal_type = "views"

    age_days = video.get("age_days")
    freshness = 10.0 if age_days is None else 10.0 * math.exp(-max(0.0, age_days) / 14.0)
    views_score = _log_ratio(views, max_views, 10)
    intent = 5.0 if video.get("has_purchase_call_to_action") else 0.0
    commission_hint = 5.0 if video.get("commission_mention_count", 0) else 0.0
    return momentum + freshness + views_score + intent + commission_hint, signal_type


def _category_key(product: dict[str, Any], video: dict[str, Any]) -> str:
    category = video.get("category") or product.get("category")
    if not category:
        categories = product.get("search_categories")
        if isinstance(categories, list) and categories:
            category = categories[0]
    return str(category).strip().casefold() if category else "نامشخص"


def _choose_store_variant(
    variants: list[dict[str, Any]],
    preferred_shop_domain: str | None,
    now: datetime,
) -> dict[str, Any]:
    if preferred_shop_domain:
        preferred = [
            item for item in variants
            if str(item.get("shop_domain", "")).lower() == preferred_shop_domain
        ]
        if preferred:
            variants = preferred
    return min(
        variants,
        key=lambda item: (
            _effective_price(item, now) is None,
            _effective_price(item, now) or 10**18,
            str(item.get("shop_domain") or ""),
        ),
    )


def _diverse_order(
    candidates: list[dict[str, Any]],
    *,
    limit: int,
    max_per_category: int,
) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    selected_keys: set[str] = set()
    category_counts: Counter[str] = Counter()
    brand_counts: Counter[str] = Counter()

    # Relax category and brand caps only when there are not enough genuinely
    # distinct candidates. A narrow or single-brand feed must still fill the queue.
    cap_passes = (
        (max_per_category, 2),
        (max_per_category + 1, 3),
        (None, None),
    )
    for category_cap, brand_cap in cap_passes:
        for item in candidates:
            key = f"{item['product_id']}:{item['shop_domain']}"
            if key in selected_keys:
                continue
            category = item.get("category_key") or "نامشخص"
            brand = str(item.get("brand") or "").strip().casefold()
            if category_cap is not None and category_counts[category] >= category_cap:
                continue
            if brand and brand_cap is not None and brand_counts[brand] >= brand_cap:
                continue
            selected.append(item)
            selected_keys.add(key)
            category_counts[category] += 1
            if brand:
                brand_counts[brand] += 1
            if len(selected) >= limit:
                return selected
    return selected


def build_product_priority_queue(
    posts: Iterable[TelegramPost],
    catalog_products: Iterable[dict[str, Any]],
    *,
    snapshot_state: dict[str, Any] | None = None,
    captured_at: datetime | None = None,
    preferred_shop_domain: str | None = None,
    limit: int = DEFAULT_LIMIT,
    max_per_category: int = DEFAULT_MAX_PER_CATEGORY,
) -> dict[str, Any]:
    """Build a diversified publishing queue from exact video-code/catalog matches."""
    if limit < 1:
        raise ValueError("limit must be positive.")
    if max_per_category < 1:
        raise ValueError("max_per_category must be positive.")
    now = captured_at or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("captured_at must be timezone-aware.")
    now = now.astimezone(timezone.utc)
    preferred = preferred_shop_domain.strip().lower() if preferred_shop_domain else None
    if preferred and ("/" in preferred or "://" in preferred):
        raise ValueError("preferred_shop_domain must be a bare hostname.")

    state = snapshot_state if isinstance(snapshot_state, dict) else {}
    video_rows = [
        row for row in (
            _video_signals(post, state, now)
            for post in posts
        )
        if row is not None
    ]
    if not video_rows:
        return {
            "status": "no_recent_coded_videos",
            "model_version": MODEL_VERSION,
            "generated_at": now.isoformat(),
            "preferred_shop_domain": preferred,
            "matched_products": 0,
            "selected_products": [],
            "score_is_sales_probability": False,
        }

    positive_accelerations = [
        float(row["views_acceleration_per_hour_squared"])
        for row in video_rows
        if row["views_acceleration_per_hour_squared"] is not None
        and row["views_acceleration_per_hour_squared"] > 0
        and row["views_per_hour"] is not None
        and row["views_per_hour"] > 0
    ]
    positive_velocities = [
        float(row["views_per_hour"]) for row in video_rows
        if row["views_per_hour"] is not None and row["views_per_hour"] > 0
    ]
    positive_views = [float(row["views"]) for row in video_rows if row["views"] > 0]
    max_acceleration = max(positive_accelerations) if positive_accelerations else None
    max_velocity = max(positive_velocities) if positive_velocities else None
    max_views = max(positive_views) if positive_views else None

    videos_by_code: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for video in video_rows:
        for code in video["product_codes"]:
            videos_by_code[code].append(video)

    variants_by_id: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in catalog_products:
        if not isinstance(item, dict):
            continue
        product_id = str(item.get("product_id") or "").strip()
        shop_domain = str(item.get("shop_domain") or "").strip().lower()
        if not product_id or not shop_domain or product_id not in videos_by_code:
            continue
        row = dict(item)
        row["product_id"] = product_id
        row["shop_domain"] = shop_domain
        variants_by_id[product_id].append(row)

    selected_variants: list[dict[str, Any]] = []
    for product_id, variants in variants_by_id.items():
        selected_variants.append(_choose_store_variant(variants, preferred, now))

    scored: list[dict[str, Any]] = []
    for product in selected_variants:
        product_id = product["product_id"]
        matching_videos = videos_by_code.get(product_id, [])
        if not matching_videos:
            continue
        video_scores = [
            (*_video_score(
                video,
                max_acceleration=max_acceleration,
                max_velocity=max_velocity,
                max_views=max_views,
            ), video)
            for video in matching_videos
        ]
        best_score, signal_type, best_video = max(
            video_scores, key=lambda row: (row[0], row[2].get("views") or 0)
        )
        discount = _discount_percent(product)
        expired_discount = _discount_expired(product, now)
        discount_score = 0.0 if expired_discount else min(10.0, discount / 40.0 * 10.0)
        exact_match_score = 15.0
        preferred_score = 5.0 if preferred and product["shop_domain"] == preferred else 0.0
        repeat_score = min(5.0, max(0, len({v["post_id"] for v in matching_videos}) - 1) * 2.5)
        price_available_score = 5.0 if _effective_price(product, now) is not None else 0.0
        mismatch = _price_mismatch(best_video, product, now)
        mismatch_penalty = 5.0 if mismatch else 0.0

        total_score = (
            best_score + discount_score + exact_match_score + preferred_score
            + repeat_score + price_available_score - mismatch_penalty
        )
        total_score = max(0.0, min(100.0, total_score))
        category = _category_key(product, best_video)
        product_url = product.get("affiliate_product_url")
        if not isinstance(product_url, str) or not product_url.startswith(
            f"https://{product['shop_domain']}/fastcart/{product_id}"
        ):
            product_url = f"https://{product['shop_domain']}/fastcart/{product_id}"

        reasons: list[str] = ["کد ویدئو با شناسه محصول در کاتالوگ تطبیق دقیق دارد"]
        if signal_type == "acceleration":
            reasons.append("شتاب رشد بازدید ویدئو مثبت است")
        elif signal_type == "velocity":
            reasons.append("سرعت رشد بازدید ویدئو مثبت است")
        elif best_video.get("views"):
            reasons.append("تعداد بازدید ویدئو برای مقایسه ثبت شده است")
        if discount and not expired_discount:
            reasons.append(f"تخفیف فعلی ثبت‌شده: {discount}٪")
        if best_video.get("has_purchase_call_to_action"):
            reasons.append("متن ویدئو دعوت مستقیم به خرید دارد")
        if preferred_score:
            reasons.append("فروشگاه ترجیحی در دسترس است")
        if mismatch:
            reasons.append("قیمت متن ویدئو با قیمت فعلی کاتالوگ اختلاف دارد؛ بازبینی لازم است")
        if expired_discount:
            reasons.append("تخفیف ثبت‌شده منقضی شده؛ قبل از انتشار بازبینی شود")

        observations_count = int(best_video.get("observations_count") or 0)
        confidence = (
            "high" if observations_count >= 3 and
            (best_video.get("views_per_hour") or 0) > 0
            else "medium" if best_video.get("views") or observations_count >= 1
            else "low"
        )
        scored.append({
            "product_id": product_id,
            "title": product.get("title"),
            "brand": product.get("brand"),
            "category": best_video.get("category") or product.get("category"),
            "category_key": category,
            "shop_domain": product["shop_domain"],
            "affiliate_product_url": product_url,
            "price_toman": product.get("price_toman"),
            "discount_price_toman": product.get("discount_price_toman"),
            "discount_percent": discount,
            "discount_expired": expired_discount,
            "priority_score": round(total_score, 1),
            "signal_type": signal_type,
            "confidence": confidence,
            "matched_video_count": len({v["post_id"] for v in matching_videos}),
            "source_video": {
                "post_id": best_video["post_id"],
                "permalink": best_video["permalink"],
                "posted_at": best_video.get("posted_at"),
                "views": best_video.get("views"),
                "views_per_hour": best_video.get("views_per_hour"),
                "views_acceleration_per_hour_squared": best_video.get(
                    "views_acceleration_per_hour_squared"
                ),
            },
            "priority_reasons": reasons,
            "price_stock_check_required": True,
            "price_mismatch": mismatch,
            "commission_status": "not_verified_for_product",
            "sales_probability": None,
        })

    # One row per product ID: prefer the configured store, otherwise the lowest
    # currently observed price. Never duplicate the same product in one round.
    deduplicated: dict[str, dict[str, Any]] = {}
    for item in scored:
        existing = deduplicated.get(item["product_id"])
        if existing is None or (
            preferred and item["shop_domain"] == preferred and existing["shop_domain"] != preferred
        ) or (
            (not preferred or existing["shop_domain"] != preferred)
            and (item.get("discount_price_toman") or item.get("price_toman") or 10**18)
            < (existing.get("discount_price_toman") or existing.get("price_toman") or 10**18)
        ):
            deduplicated[item["product_id"]] = item

    candidates = sorted(
        deduplicated.values(),
        key=lambda item: (
            item["priority_score"],
            item["matched_video_count"],
            item["source_video"].get("views") or 0,
        ),
        reverse=True,
    )
    chosen = _diverse_order(
        candidates,
        limit=limit,
        max_per_category=max_per_category,
    )
    for index, item in enumerate(chosen, start=1):
        item["publication_order"] = index
        item.pop("category_key", None)

    return {
        "status": "ready" if chosen else "no_exact_catalog_matches",
        "model_version": MODEL_VERSION,
        "generated_at": now.isoformat(),
        "preferred_shop_domain": preferred,
        "recent_coded_videos": len(video_rows),
        "matched_products": len(candidates),
        "selected_count": len(chosen),
        "category_count": len({item.get("category") or "نامشخص" for item in chosen}),
        "diversity_rule": {
            "max_per_category": max_per_category,
            "max_per_brand": 2,
            "relax_only_when_fewer_candidates": True,
        },
        "score_is_sales_probability": False,
        "selection_note": (
            "امتیاز، رتبه‌بندی نسبی بر اساس تطبیق دقیق کد، شتاب/سرعت بازدید، "
            "تازگی ویدئو، تخفیف و تنوع است؛ احتمال فروش یا پورسانت قطعی نیست."
        ),
        "selected_products": chosen,
    }
