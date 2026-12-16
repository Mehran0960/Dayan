"""Bounded rotating product discovery across Dayan partner shops.

Only observed product fields are retained. Commission and sales are never
inferred from price, discount, views, or historical Divar listings.
"""
from __future__ import annotations

from datetime import datetime, timezone
import math
import re
import time
from typing import Any, Callable, Iterable

from .api import DayanAPIError, DayanPartnerClient
from .catalog import extract_product_codes
from .products import ProductRecord, normalize_products
from .telegram import TelegramPost

SCAN_INTERVAL_SECONDS = 3 * 60 * 60
SHOPS_PER_SCAN = 3
MAX_PRODUCTS_PER_SCAN = 500
REQUEST_PAUSE_SECONDS = 0.35

SEARCH_TERMS: tuple[tuple[str, str], ...] = (
    ("footwear", "کفش"),
    ("apparel", "لباس"),
    ("electronics", "پاوربانک"),
    ("home_kitchen", "آشپزخانه"),
    ("health_beauty", "آرایشی"),
    ("tools", "ابزار"),
    ("automotive", "لوازم خودرو"),
    ("toys", "اسباب بازی"),
)
_RETRYABLE_HTTP = {408, 425, 429, 500, 502, 503, 504}


def collection_items(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        for key in ("items", "results", "rows", "Products", "products", "Data"):
            nested = value.get(key)
            if isinstance(nested, list):
                return nested
            if isinstance(nested, dict):
                found = collection_items(nested)
                if found:
                    return found
    return []


def extract_shop_domains(value: Any) -> list[str]:
    domains: set[str] = set()
    for shop in collection_items(value):
        if not isinstance(shop, dict):
            continue
        raw = shop.get("domain") or shop.get("shopDomain")
        if not isinstance(raw, str):
            continue
        domain = raw.strip().lower()
        if (
            domain and len(domain) <= 253
            and re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", domain)
            and ".." not in domain
        ):
            domains.add(domain)
    return sorted(domains)


def select_shop_batch(
    shop_domains: Iterable[str],
    *,
    slot_number: int,
    batch_size: int = SHOPS_PER_SCAN,
) -> list[str]:
    """Rotate through shops deterministically; consecutive slots cover all shops."""
    domains = sorted(set(d.strip().lower() for d in shop_domains if d.strip()))
    if not domains:
        return []
    if not isinstance(slot_number, int) or isinstance(slot_number, bool) or slot_number < 0:
        raise ValueError("slot_number must be a non-negative integer.")
    if not isinstance(batch_size, int) or isinstance(batch_size, bool) or batch_size < 1:
        raise ValueError("batch_size must be a positive integer.")
    count = min(batch_size, len(domains))
    start = (slot_number * batch_size) % len(domains)
    return [domains[(start + offset) % len(domains)] for offset in range(count)]


def merge_product_candidate(
    products_by_key: dict[str, dict[str, Any]],
    *,
    shop_domain: str,
    category: str,
    product: ProductRecord,
    campaign_codes: set[str],
) -> None:
    key = f"{shop_domain}:{product.product_id}"
    existing = products_by_key.get(key)
    if existing is None:
        row = product.to_dict()
        row.pop("url_title", None)
        row.pop("full_url_title", None)
        row.update({
            "shop_domain": shop_domain,
            "search_categories": [category],
            "campaign_code_match": product.product_id in campaign_codes,
            "commission_toman": None,
            "commission_status": "unknown",
            "sales_attribution_status": "not_available",
        })
        products_by_key[key] = row
        return

    categories = set(existing.get("search_categories") or [])
    categories.add(category)
    existing["search_categories"] = sorted(categories)
    existing["campaign_code_match"] = bool(
        existing.get("campaign_code_match") or product.product_id in campaign_codes
    )
    for field in (
        "title", "brand", "category", "price_toman", "discount_price_toman",
        "discount_percent", "discount_expiration", "min_count", "max_count",
    ):
        if existing.get(field) is None and getattr(product, field) is not None:
            existing[field] = getattr(product, field)


def _search_with_retries(
    client: DayanPartnerClient,
    *,
    title: str,
    shop_domain: str,
    sleep_fn: Callable[[float], None],
) -> tuple[Any, str]:
    for attempt in range(3):
        try:
            return client.search_products(title=title, shop_domain=shop_domain), "success"
        except DayanAPIError as exc:
            message = str(exc).lower()
            match = re.search(r"http (\d{3})", message)
            status = int(match.group(1)) if match else None
            transient = (
                "request failed." in message or status in _RETRYABLE_HTTP
                or (status is not None and 500 <= status < 600)
            )
            if transient and attempt < 2:
                sleep_fn(float(2 ** attempt))
                continue
            if status == 429:
                return None, "rate_limited"
            return None, "failed"
    return None, "failed"


def scan_product_catalog(
    client: DayanPartnerClient,
    *,
    now: datetime | None = None,
    posts: Iterable[TelegramPost] = (),
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Collect a rotating sample of products from all partner shops."""
    captured_at = now or datetime.now(timezone.utc)
    if captured_at.tzinfo is None:
        raise ValueError("now must be timezone-aware.")
    captured_at = captured_at.astimezone(timezone.utc).replace(microsecond=0)

    all_domains = extract_shop_domains(client.list_shops())
    if not all_domains:
        raise RuntimeError("Dayan did not return any valid shop domains.")

    slot_number = int(captured_at.timestamp() // SCAN_INTERVAL_SECONDS)
    slot_start = datetime.fromtimestamp(
        slot_number * SCAN_INTERVAL_SECONDS, tz=timezone.utc
    ).replace(microsecond=0)
    window_id = slot_start.strftime("%Y%m%dT%H%MZ")
    selected_domains = select_shop_batch(
        all_domains, slot_number=slot_number, batch_size=SHOPS_PER_SCAN
    )
    campaign_codes = {
        code for post in posts for code in extract_product_codes(post.text or "")
    }

    products_by_key: dict[str, dict[str, Any]] = {}
    queries_attempted = queries_completed = queries_failed = result_rows_count = 0
    stop_reason: str | None = None

    for domain in selected_domains:
        for category, term in SEARCH_TERMS:
            queries_attempted += 1
            result, status = _search_with_retries(
                client, title=term, shop_domain=domain, sleep_fn=sleep_fn
            )
            if status == "rate_limited":
                queries_failed += 1
                stop_reason = "rate_limited"
                break
            if status != "success":
                queries_failed += 1
                continue

            queries_completed += 1
            items = collection_items(result)
            result_rows_count += len(items)
            for product in normalize_products(items):
                merge_product_candidate(
                    products_by_key,
                    shop_domain=domain,
                    category=category,
                    product=product,
                    campaign_codes=campaign_codes,
                )
            sleep_fn(REQUEST_PAUSE_SECONDS)
        if stop_reason == "rate_limited":
            break

    all_products = list(products_by_key.values())
    all_products.sort(key=lambda row: (
        not bool(row.get("campaign_code_match")),
        row.get("shop_domain") or "",
        row.get("product_id") or "",
    ))
    products_truncated = len(all_products) > MAX_PRODUCTS_PER_SCAN
    stored_products = all_products[:MAX_PRODUCTS_PER_SCAN]
    cycle_slots = math.ceil(len(all_domains) / SHOPS_PER_SCAN)

    return {
        "scan_id": f"catalog:{window_id}",
        "captured_at": captured_at.isoformat(),
        "window_id": window_id,
        "total_shop_count": len(all_domains),
        "scanned_shop_count": len(selected_domains),
        "selected_shops": selected_domains,
        "query_count": queries_attempted,
        "queries_completed": queries_completed,
        "queries_failed": queries_failed,
        "result_rows_count": result_rows_count,
        "unique_products_count": len(products_by_key),
        "products": stored_products,
        "quality": {
            "stop_reason": stop_reason,
            "products_truncated": products_truncated,
            "legacy_sales_used": False,
            "commission_status": "unknown_until_panel_field_mapping",
            "sales_attribution_status": "not_available_from_product_search",
            "campaign_code_matches": sum(
                1 for row in stored_products if row.get("campaign_code_match")
            ),
            "shop_coverage_percent": round(
                100 * len(selected_domains) / len(all_domains), 2
            ),
            "full_shop_cycle_slots": cycle_slots,
            "full_shop_cycle_estimated_hours": cycle_slots * 3,
        },
    }
