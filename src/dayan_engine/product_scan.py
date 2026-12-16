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
from urllib.parse import urlsplit

from .api import DayanAPIError, DayanPartnerClient
from .catalog import extract_product_codes
from .products import ProductRecord, normalize_products
from .telegram import TelegramPost

SCAN_INTERVAL_SECONDS = 3 * 60 * 60
SHOPS_PER_SCAN = 3
MAX_PRODUCTS_PER_SCAN = 500
REQUEST_PAUSE_SECONDS = 0.35
MAX_BANNER_FILTERS_PER_SHOP = 8
MAX_CAMPAIGN_CODE_SEARCHES = 6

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


def build_direct_affiliate_url(shop_domain: str, product_id: str) -> str | None:
    """Build a direct FastCart link from a trusted connected-shop domain and product ID."""
    domain = str(shop_domain or "").strip().lower()
    identifier = str(product_id or "").strip()
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", domain):
        return None
    if ".." in domain or len(domain) > 253:
        return None
    if not re.fullmatch(r"[0-9]{1,20}", identifier):
        return None
    return f"https://{domain}/fastcart/{identifier}"


def _direct_affiliate_link_summary(products: Iterable[dict[str, Any]]) -> dict[str, Any]:
    rows = list(products)
    generated = sum(
        bool(build_direct_affiliate_url(row.get("shop_domain", ""), row.get("product_id", "")))
        for row in rows
    )
    return {
        "status": "direct_fastcart_links_ready" if generated else "no_valid_product_ids",
        "method": "https://{shop_domain}/fastcart/{product_id}",
        "banner_requests": 0,
        "links_generated": generated,
        "direct_links_generated": generated,
    }


def collection_items(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        for key in ("items", "results", "rows", "Products", "products", "Data", "data", "banners", "bannerList", "bannerItems"):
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
            "affiliate_product_url": build_direct_affiliate_url(shop_domain, product.product_id),
            "affiliate_link_status": (
                "generated_direct_fastcart"
                if build_direct_affiliate_url(shop_domain, product.product_id)
                else "invalid_shop_or_product_id"
            ),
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




def _advertise_filters(configs: Any) -> list[tuple[str, str]]:
    """Return every valid area/kind pair exposed by the partner panel."""
    filters: list[tuple[str, str]] = []
    for config in collection_items(configs):
        if not isinstance(config, dict):
            continue
        area = config.get("advertiseArea")
        kinds = config.get("advertiseKinds")
        if not isinstance(area, dict) or not isinstance(kinds, list):
            continue
        area_value = area.get("value")
        if area_value is None:
            continue
        for kind in kinds:
            kind_value = kind.get("value") if isinstance(kind, dict) else None
            if kind_value is None:
                continue
            pair = (str(area_value), str(kind_value))
            if pair not in filters:
                filters.append(pair)
    return filters[:MAX_BANNER_FILTERS_PER_SHOP]


def _safe_https_url(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip() or len(value) > 1024:
        return None
    candidate = value.strip()
    try:
        parsed = urlsplit(candidate)
        if parsed.scheme != "https" or not parsed.hostname:
            return None
        if parsed.username or parsed.password:
            return None
        if parsed.hostname.lower() in {"localhost", "127.0.0.1", "::1"}:
            return None
        return candidate
    except ValueError:
        return None


def _safe_error_labels(value: Any) -> list[str]:
    """Keep useful error wording while stripping identifiers and contact data."""
    if isinstance(value, str):
        raw_values = [value]
    elif isinstance(value, dict):
        raw_values = [
            str(value[key]) for key in ("title", "message", "code", "description")
            if value.get(key) is not None
        ]
    elif isinstance(value, list):
        raw_values = []
        for item in value[:8]:
            if isinstance(item, str):
                raw_values.append(item)
            elif isinstance(item, dict):
                raw_values.extend(
                    str(item[key]) for key in ("title", "message", "code", "description")
                    if item.get(key) is not None
                )
    else:
        raw_values = []

    labels: list[str] = []
    for raw in raw_values:
        label = raw.strip()
        label = re.sub(r"https?://\S+|www\.\S+", "[link]", label, flags=re.IGNORECASE)
        label = re.sub(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", "[email]", label, flags=re.IGNORECASE)
        label = re.sub(r"(?<!\w)\+?[0-9۰-۹٠-٩][0-9۰-۹٠-٩\s()-]{7,}[0-9۰-۹٠-٩](?!\w)", "[phone]", label)
        label = re.sub(r"[0-9۰-۹٠-٩]{4,}", "[number]", label)
        label = re.sub(r"\s+", " ", label).strip()
        if label and label not in labels:
            labels.append(label[:180])
        if len(labels) >= 8:
            break
    return labels


def _generate_personal_banner_links(
    client: DayanPartnerClient,
    products_by_key: dict[str, dict[str, Any]],
    *,
    advertise_configs: Any | None = None,
    sleep_fn: Callable[[float], None],
) -> dict[str, Any]:
    """Request personal links using all bounded area/kind pairs from the panel."""
    for row in products_by_key.values():
        row["affiliate_short_url"] = None
        row["affiliate_link_status"] = "not_generated"

    try:
        configs = advertise_configs if advertise_configs is not None else client.get_advertise_configs()
        banner_filters = _advertise_filters(configs)
    except DayanAPIError:
        return {
            "status": "configs_unavailable",
            "banner_filters_available": 0,
            "banner_requests": 0,
            "links_generated": 0,
        }
    if not banner_filters:
        return {
            "status": "no_supported_advertise_config",
            "banner_filters_available": 0,
            "banner_requests": 0,
            "links_generated": 0,
        }

    links_generated = 0
    requests_completed = 0
    requests_failed = 0
    result_rows = 0
    rows_with_product_id = 0
    rows_with_short_url = 0
    rows_with_errors = 0
    short_url_states = {"missing": 0, "null": 0, "empty": 0, "invalid": 0, "valid": 0}
    safe_error_labels: list[str] = []
    shape_samples: list[dict[str, Any]] = []
    shops = sorted({row["shop_domain"] for row in products_by_key.values()})

    for shop_domain in shops:
        rows = [row for row in products_by_key.values() if row["shop_domain"] == shop_domain]
        # Prioritize exact campaign-code matches, then category diversity.
        rows.sort(key=lambda row: (
            not bool(row.get("campaign_code_match")),
            -len(row.get("search_categories") or []),
            str(row.get("product_id") or ""),
        ))
        selected_ids: list[str] = []
        covered_categories: set[str] = set()
        for row in rows:
            categories = set(row.get("search_categories") or [])
            if categories and covered_categories.intersection(categories):
                continue
            product_id = str(row.get("product_id") or "")
            if product_id and product_id not in selected_ids:
                selected_ids.append(product_id)
                covered_categories.update(categories)
            if len(selected_ids) >= 5:
                break
        if len(selected_ids) < 5:
            for row in rows:
                product_id = str(row.get("product_id") or "")
                if product_id and product_id not in selected_ids:
                    selected_ids.append(product_id)
                if len(selected_ids) >= 5:
                    break
        if not selected_ids:
            continue

        linked_ids: set[str] = set()
        for filter_index, (advertise_area, advertise_kind) in enumerate(banner_filters):
            missing_ids = [product_id for product_id in selected_ids if product_id not in linked_ids]
            if not missing_ids:
                break

            try:
                banners = client.get_banners(
                    advertise_area=advertise_area,
                    advertise_kind=advertise_kind,
                    shop_domain=shop_domain,
                    product_ids=missing_ids,
                )
                requests_completed += 1
            except DayanAPIError as exc:
                message = str(exc).lower()
                match = re.search(r"http (\d{3})", message)
                status = int(match.group(1)) if match else None
                transient = (
                    "request failed." in message or status in _RETRYABLE_HTTP
                    or (status is not None and 500 <= status < 600)
                )
                if transient and filter_index < len(banner_filters) - 1:
                    sleep_fn(float(2 ** min(filter_index, 3)))
                    requests_failed += 1
                    continue
                requests_failed += 1
                continue

            items = collection_items(banners)
            result_rows += len(items)
            first_item_keys = (
                sorted(str(key) for key in items[0].keys())[:24]
                if items and isinstance(items[0], dict) else []
            )
            if len(shape_samples) < 12:
                shape_samples.append({
                    "payload_type": type(banners).__name__,
                    "top_level_keys": (
                        sorted(str(key) for key in banners.keys())[:24]
                        if isinstance(banners, dict) else []
                    ),
                    "row_count": len(items),
                    "row_keys": first_item_keys,
                })

            for banner in items:
                if not isinstance(banner, dict):
                    continue
                product_id = str(
                    banner.get("productId") or banner.get("product_id")
                    or banner.get("productID") or ""
                ).strip()
                if product_id:
                    rows_with_product_id += 1
                errors_value = banner.get("errors")
                if errors_value:
                    rows_with_errors += 1
                    for label in _safe_error_labels(errors_value):
                        if label not in safe_error_labels:
                            safe_error_labels.append(label)
                has_short_url_field = (
                    "fastCartShortUrlAddress" in banner
                    or "fast_cart_short_url_address" in banner
                )
                raw_short_url = (
                    banner.get("fastCartShortUrlAddress")
                    if "fastCartShortUrlAddress" in banner
                    else banner.get("fast_cart_short_url_address")
                )
                if not has_short_url_field:
                    short_url_states["missing"] += 1
                elif raw_short_url is None:
                    short_url_states["null"] += 1
                elif not str(raw_short_url).strip():
                    short_url_states["empty"] += 1
                else:
                    short_url = _safe_https_url(raw_short_url)
                    if short_url:
                        short_url_states["valid"] += 1
                    else:
                        short_url_states["invalid"] += 1
                short_url = _safe_https_url(raw_short_url)
                if short_url:
                    rows_with_short_url += 1
                if not product_id or not short_url or product_id not in missing_ids:
                    continue
                key = f"{shop_domain}:{product_id}"
                row = products_by_key.get(key)
                if row is None:
                    continue
                if not row.get("affiliate_short_url"):
                    row["affiliate_short_url"] = short_url
                    row["affiliate_link_status"] = "generated_by_dayan_banner_endpoint"
                    linked_ids.add(product_id)
                    links_generated += 1
            sleep_fn(REQUEST_PAUSE_SECONDS)

    return {
        "status": "success" if links_generated else (
            "no_personal_links_returned" if requests_completed else "banner_requests_failed"
        ),
        "banner_filters_available": len(banner_filters),
        "banner_requests": requests_completed,
        "banner_requests_failed": requests_failed,
        "banner_rows": result_rows,
        "rows_with_product_id": rows_with_product_id,
        "rows_with_short_url": rows_with_short_url,
        "rows_with_errors": rows_with_errors,
        "short_url_field_states": short_url_states,
        "safe_error_labels": safe_error_labels[:8],
        "response_shapes": shape_samples,
        "links_generated": links_generated,
    }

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
    shops_response: Any | None = None,
    advertise_configs: Any | None = None,
    preferred_shop_domain: str | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Collect a rotating sample of products from all partner shops."""
    captured_at = now or datetime.now(timezone.utc)
    if captured_at.tzinfo is None:
        raise ValueError("now must be timezone-aware.")
    captured_at = captured_at.astimezone(timezone.utc).replace(microsecond=0)

    shops_value = shops_response if shops_response is not None else client.list_shops()
    all_domains = extract_shop_domains(shops_value)
    if not all_domains:
        raise RuntimeError("Dayan did not return any valid shop domains.")

    slot_number = int(captured_at.timestamp() // SCAN_INTERVAL_SECONDS)
    slot_start = datetime.fromtimestamp(
        slot_number * SCAN_INTERVAL_SECONDS, tz=timezone.utc
    ).replace(microsecond=0)
    window_id = slot_start.strftime("%Y%m%dT%H%MZ")
    preferred = (preferred_shop_domain or "").strip().lower()
    has_preferred_shop = bool(preferred and preferred in all_domains)
    rotation_domains = [domain for domain in all_domains if not has_preferred_shop or domain != preferred]
    selected_domains = select_shop_batch(
        rotation_domains, slot_number=slot_number, batch_size=SHOPS_PER_SCAN
    )
    if has_preferred_shop:
        selected_domains = [preferred, *selected_domains]
    posts_list = list(posts)
    campaign_codes_ordered: list[str] = []
    for post in posts_list:
        for code in extract_product_codes(post.text or ""):
            if code not in campaign_codes_ordered:
                campaign_codes_ordered.append(code)
    recent_campaign_codes = list(reversed(campaign_codes_ordered))[:MAX_CAMPAIGN_CODE_SEARCHES]
    campaign_codes = set(campaign_codes_ordered)

    products_by_key: dict[str, dict[str, Any]] = {}
    queries_attempted = queries_completed = queries_failed = result_rows_count = 0
    targeted_code_searches = 0
    stop_reason: str | None = None

    targeted_queries = [("campaign_code", code) for code in recent_campaign_codes]
    all_queries = list(SEARCH_TERMS) + targeted_queries

    for domain in selected_domains:
        for category, term in all_queries:
            if category == "campaign_code":
                targeted_code_searches += 1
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
    link_quality = _direct_affiliate_link_summary(stored_products)
    cycle_slots = math.ceil(len(rotation_domains) / SHOPS_PER_SCAN) if rotation_domains else 1

    return {
        "scan_id": f"catalog:{window_id}",
        "captured_at": captured_at.isoformat(),
        "window_id": window_id,
        "total_shop_count": len(all_domains),
        "scanned_shop_count": len(selected_domains),
        "selected_shops": selected_domains,
        "preferred_shop_domain": preferred if has_preferred_shop else None,
        "query_count": queries_attempted,
        "targeted_code_searches": targeted_code_searches,
        "targeted_codes_considered": len(recent_campaign_codes),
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
            "personal_affiliate_links": link_quality,
            "targeted_codes_considered": len(recent_campaign_codes),
            "targeted_code_searches": targeted_code_searches,
            "campaign_code_matches": sum(
                1 for row in stored_products if row.get("campaign_code_match")
            ),
            "shop_domains": all_domains,
            "shop_coverage_percent": round(
                100 * len(selected_domains) / len(all_domains), 2
            ),
            "full_shop_cycle_slots": cycle_slots,
            "full_shop_cycle_estimated_hours": cycle_slots * 3,
        },
    }
