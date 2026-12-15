"""Sanitized, read-only smoke tests for the Dayan account and public content feed."""

from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Callable

from .api import DayanAPIError, DayanPartnerClient
from .auth import DayanAuthenticationError, authenticate
from .catalog import build_candidates
from .config import DayanCredentials, ConfigurationError
from .products import normalize_products
from .telegram import TelegramFeedError, fetch_public_channel_posts


_CATEGORY_SEARCH_TERMS = {
    "footwear": "کفش",
    "clothing": "کاپشن",
    "electronics": "پاوربانک",
    "home": "وسایل خانه",
    "health": "فشارسنج",
    "tools": "ابزار",
}


def _collection_items(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        for key in ("items", "results", "rows"):
            nested = value.get(key)
            if isinstance(nested, list):
                return nested
    return []


def _collection_count(value: Any) -> int | None:
    if isinstance(value, list):
        return len(value)
    if isinstance(value, dict):
        for key in ("items", "results", "rows"):
            nested = value.get(key)
            if isinstance(nested, list):
                return len(nested)
    return None


def _first_item_fields(value: Any) -> list[str]:
    items = _collection_items(value)
    if items and isinstance(items[0], dict):
        return sorted(str(key) for key in items[0].keys())[:40]
    return []


def _first_value(item: Any, keys: tuple[str, ...]) -> str | None:
    if not isinstance(item, dict):
        return None
    for key in keys:
        value = item.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return None


def _first_banner_filter(configs: Any) -> tuple[str, str] | None:
    for config in _collection_items(configs):
        if not isinstance(config, dict):
            continue
        area = config.get("advertiseArea")
        kinds = config.get("advertiseKinds")
        if not isinstance(area, dict) or not isinstance(kinds, list) or not kinds:
            continue
        area_value = area.get("value")
        first_kind = kinds[0]
        kind_value = first_kind.get("value") if isinstance(first_kind, dict) else None
        if area_value is not None and kind_value is not None:
            return str(area_value), str(kind_value)
    return None


_RETRYABLE_HTTP_CODES = {408, 425, 429, 500, 502, 503, 504}


def _is_transient_failure(message: str) -> bool:
    if "request failed." in message.lower():
        return True
    match = re.search(r"HTTP (\d{3})", message)
    return bool(match and int(match.group(1)) in _RETRYABLE_HTTP_CODES)


def _authenticate_with_retries(credentials: DayanCredentials) -> str:
    # Bounded retries with increasing backoff for brief network/service outages.
    for attempt in range(4):
        try:
            return authenticate(credentials)
        except DayanAuthenticationError as exc:
            if attempt == 3 or not _is_transient_failure(str(exc)):
                raise
            time.sleep(1.0 * (2 ** attempt))
    raise DayanAuthenticationError("Dayan sign-in failed after transient retries.")


def _safe_call(call: Callable[[], Any]) -> tuple[Any, str, str | None]:
    for attempt in range(4):
        try:
            return call(), "success", None
        except DayanAPIError as exc:
            message = str(exc)
            # Retry only temporary transport, rate-limit and server failures.
            if attempt < 3 and _is_transient_failure(message):
                time.sleep(1.0 * (2 ** attempt))
                continue
            return None, "unavailable", message
    return None, "unavailable", "Dayan API request failed after transient retries."


def run_diagnostics() -> dict[str, Any]:
    warnings: list[str] = []
    posts = []
    try:
        posts = fetch_public_channel_posts("Dayan_video", max_pages=8)
    except TelegramFeedError as exc:
        warnings.append(f"telegram_feed: {str(exc)}")
    candidates = build_candidates(posts)
    category_counts = Counter(
        candidate.category for candidate in candidates if candidate.category
    )
    categories = sorted(category_counts)
    # Search in the order actually represented by the public campaign content.
    queries = [
        (category, _CATEGORY_SEARCH_TERMS[category])
        for category, _count in category_counts.most_common()
        if category in _CATEGORY_SEARCH_TERMS
    ]
    if not queries:
        queries = [("footwear", _CATEGORY_SEARCH_TERMS["footwear"])]

    credentials = DayanCredentials.from_env()
    try:
        token = _authenticate_with_retries(credentials)
    except DayanAuthenticationError as exc:
        # Keep the public-feed report and allow the independent browser audit
        # to run when only the direct API sign-in has a transient outage.
        if not _is_transient_failure(str(exc)):
            raise
        warnings.append("dayan_authentication: temporarily_unavailable")
        return {
            "dayan_authentication": "unavailable",
            "account_endpoint": "skipped",
            "account_fields_count": None,
            "shops_endpoint": "skipped",
            "shops_count": None,
            "advertise_configs_endpoint": "skipped",
            "advertise_configs_count": None,
            "telegram_feed": "success" if posts else "unavailable",
            "telegram_visible_posts": len(posts),
            "telegram_video_posts": sum(post.media_type == "video" for post in posts),
            "telegram_posts_with_product_text": sum(bool(post.text) for post in posts),
            "content_categories_detected": categories,
            "content_category_counts": dict(category_counts),
            "explicit_commission_mentions": sum(
                len(candidate.commission_mentions) for candidate in candidates
            ),
            "product_search_endpoint": "skipped",
            "product_queries_completed": 0,
            "product_shops_queried": 0,
            "product_result_rows": 0,
            "product_unique_id_count": 0,
            "product_code_to_product_id_exact_matches": 0,
            "product_matches_by_category": {},
            "product_sample_fields": [],
            "banner_endpoint": "skipped",
            "banner_requests_completed": 0,
            "banner_count": 0,
            "banner_product_categories": [],
            "banner_sample_fields": [],
            "status": "partial",
            "warnings": warnings,
        }
    finally:
        del credentials

    client = DayanPartnerClient(token)
    del token
    try:
        account, account_status, account_error = _safe_call(client.get_account)
        shops, shops_status, shops_error = _safe_call(client.list_shops)
        configs, configs_status, configs_error = _safe_call(client.get_advertise_configs)

        for name, error in (
            ("account", account_error),
            ("shops", shops_error),
            ("advertise_configs", configs_error),
        ):
            if error:
                warnings.append(f"{name}: {error}")

        shop_items = _collection_items(shops)
        shop_domains: list[str] = []
        for shop in shop_items:
            domain = _first_value(shop, ("domain", "shopDomain"))
            if domain and domain not in shop_domains:
                shop_domains.append(domain)
            if len(shop_domains) >= 3:
                break

        product_result_rows = 0
        product_search_successes = 0
        product_unique_ids: set[str] = set()
        product_ids_by_shop: dict[str, dict[str, list[str]]] = {}
        product_fields: list[str] = []
        product_status = "skipped"
        product_error: str | None = None
        product_matches_by_category: dict[str, int] = {}
        product_code_to_product_id_exact_matches: set[str] = set()
        product_codes = {
            code for candidate in candidates for code in candidate.product_codes
        }
        successful_shop_domains: list[str] = []

        if shops_status == "success" and shop_domains:
            product_status = "unavailable"
            stop_search = False
            # Search all detected categories in up to three available partner shops.
            for domain in shop_domains[:3]:
                domain_category_ids: dict[str, list[str]] = {}
                domain_match_count = 0
                for category, title in queries:
                    products, status, error = _safe_call(
                        lambda domain=domain, title=title: client.search_products(
                            title=title,
                            shop_domain=domain,
                        )
                    )
                    if status != "success":
                        product_error = error
                        if error and ("429" in error or "5" in error):
                            stop_search = True
                            break
                        continue

                    product_search_successes += 1
                    product_status = "success"
                    product_fields = product_fields or _first_item_fields(products)
                    normalized = normalize_products(_collection_items(products))
                    count = len(normalized)
                    product_result_rows += count
                    domain_match_count += count
                    product_matches_by_category[category] = (
                        product_matches_by_category.get(category, 0) + count
                    )

                    representatives: list[str] = []
                    for product in normalized:
                        product_unique_ids.add(product.product_id)
                        if product.product_id in product_codes:
                            product_code_to_product_id_exact_matches.add(product.product_id)
                        # Keep a bounded, per-store sample for the banner endpoint.
                        if len(representatives) < 5 and product.product_id not in representatives:
                            representatives.append(product.product_id)
                    if representatives:
                        domain_category_ids[category] = representatives

                if domain_match_count > 0:
                    successful_shop_domains.append(domain)
                    product_ids_by_shop[domain] = domain_category_ids
                if stop_search:
                    break

        if product_error:
            warnings.append(f"product_search: {product_error}")

        # Request banners with IDs belonging to the matching shop only. One
        # representative from each content category keeps the sample diverse.
        banner_status = "skipped"
        banner_count = 0
        banner_fields: list[str] = []
        banner_errors: list[str] = []
        banner_requests_completed = 0
        banner_category_set: set[str] = set()
        banner_filter = _first_banner_filter(configs)

        if banner_filter:
            for domain in successful_shop_domains:
                domain_ids: list[str] = []
                for category, _title in queries:
                    representatives = product_ids_by_shop.get(domain, {}).get(category, [])
                    if representatives and representatives[0] not in domain_ids:
                        domain_ids.append(representatives[0])
                        banner_category_set.add(category)
                    if len(domain_ids) >= 5:
                        break
                if not domain_ids:
                    continue

                banners, status, error = _safe_call(
                    lambda domain=domain, domain_ids=domain_ids: client.get_banners(
                        advertise_area=banner_filter[0],
                        advertise_kind=banner_filter[1],
                        shop_domain=domain,
                        product_ids=domain_ids,
                    )
                )
                if status == "success":
                    banner_requests_completed += 1
                    banner_status = "success"
                    banner_count += _collection_count(banners) or 0
                    banner_fields = banner_fields or _first_item_fields(banners)
                elif error:
                    banner_errors.append(error)

            if banner_requests_completed == 0 and successful_shop_domains:
                banner_status = "unavailable"
            elif banner_requests_completed == 0 and not successful_shop_domains:
                banner_status = "skipped"

        if banner_errors:
            warnings.append(f"banners: {banner_errors[-1]}")

    finally:
        client.close()

    summary: dict[str, Any] = {
        "dayan_authentication": "success",
        "account_endpoint": account_status,
        "account_fields_count": len(account) if isinstance(account, dict) else None,
        "shops_endpoint": shops_status,
        "shops_count": _collection_count(shops),
        "advertise_configs_endpoint": configs_status,
        "advertise_configs_count": _collection_count(configs),
        "telegram_feed": "success" if posts else "unavailable",
        "telegram_visible_posts": len(posts),
        "telegram_video_posts": sum(post.media_type == "video" for post in posts),
        "telegram_posts_with_product_text": sum(bool(post.text) for post in posts),
        "content_categories_detected": categories,
        "content_category_counts": dict(category_counts),
        "explicit_commission_mentions": sum(
            len(candidate.commission_mentions) for candidate in candidates
        ),
        "product_search_endpoint": product_status,
        "product_queries_completed": product_search_successes,
        "product_shops_queried": len(successful_shop_domains),
        "product_result_rows": product_result_rows,
        "product_unique_id_count": len(product_unique_ids),
        "product_code_to_product_id_exact_matches": len(product_code_to_product_id_exact_matches),
        "product_matches_by_category": product_matches_by_category,
        "product_sample_fields": product_fields,
        "banner_endpoint": banner_status,
        "banner_requests_completed": banner_requests_completed,
        "banner_count": banner_count,
        "banner_product_categories": sorted(banner_category_set),
        "banner_sample_fields": banner_fields,
    }

    all_ok = (
        account_status == "success"
        and shops_status == "success"
        and configs_status == "success"
        and product_status == "success"
        and banner_status in {"success", "skipped"}
        and summary["telegram_feed"] == "success"
    )
    summary["status"] = "success" if all_ok else "partial"
    summary["warnings"] = warnings
    return summary


def main() -> int:
    try:
        summary = run_diagnostics()
    except (DayanAuthenticationError, ConfigurationError, DayanAPIError) as exc:
        # These exception classes use deliberately sanitized messages only.
        payload = {
            "status": "failed",
            "error_type": type(exc).__name__,
            "error": str(exc),
        }
        print(json.dumps(payload, ensure_ascii=False))
        return 1
    except Exception as exc:
        # Unknown exceptions are not printed because libraries may include URLs
        # or response details in their exception messages.
        print(
            json.dumps(
                {"status": "failed", "error_type": type(exc).__name__},
                ensure_ascii=False,
            )
        )
        return 1

    serialized = json.dumps(summary, ensure_ascii=False, indent=2)
    print(serialized)

    summary_path = os.getenv("GITHUB_STEP_SUMMARY")
    if summary_path:
        Path(summary_path).write_text(
            "## Dayan read-only connection check\n\n```json\n"
            + serialized
            + "\n```\n",
            encoding="utf-8",
        )
    # A partial report is a successful diagnostic run, but remains explicitly
    # marked partial so downstream decisions cannot mistake it for full health.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
