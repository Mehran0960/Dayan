"""Sanitized, read-only smoke tests for the Dayan account and public content feed."""

from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path
import re
import time
from typing import Any, Callable

import requests

from .api import DayanAPIError, DayanPartnerClient
from .auth import DayanAuthenticationError, authenticate
from .catalog import build_candidates
from .config import DayanCredentials, ConfigurationError
from .product_scan import scan_product_catalog
from .product_priority import build_product_priority_queue
from .telegram import TelegramFeedError, fetch_public_channel_posts

CATALOG_LEDGER_URL = "https://dayan-private-ledger.m-hoseyni-6966.workers.dev/catalog/ingest"
OIDC_AUDIENCE = "dayan-private-ledger"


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



def _store_catalog_scan(scan: dict[str, Any]) -> dict[str, Any]:
    """Store a catalog sample through GitHub OIDC without exposing product links."""
    oidc_url = os.getenv("ACTIONS_ID_TOKEN_REQUEST_URL")
    oidc_request_token = os.getenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if not oidc_url or not oidc_request_token:
        return {"status": "missing_oidc_environment", "products_stored": 0}

    session = requests.Session()
    try:
        try:
            token_response = session.get(
                oidc_url,
                params={"audience": OIDC_AUDIENCE},
                headers={
                    "Authorization": f"Bearer {oidc_request_token}",
                    "Accept": "application/json",
                },
                timeout=(5, 15),
            )
        except requests.RequestException:
            return {"status": "oidc_request_failed", "products_stored": 0}
        if token_response.status_code != 200:
            return {"status": "oidc_unavailable", "products_stored": 0}
        oidc_token = token_response.json().get("value")
        if not isinstance(oidc_token, str) or not oidc_token:
            return {"status": "oidc_token_missing", "products_stored": 0}

        try:
            response = session.post(
                CATALOG_LEDGER_URL,
                json={"scan": scan},
                headers={
                    "Authorization": f"Bearer {oidc_token}",
                    "Accept": "application/json",
                },
                timeout=(10, 40),
            )
        except requests.RequestException:
            return {"status": "private_ledger_request_failed", "products_stored": 0}
        if response.status_code != 200:
            return {"status": f"private_ledger_http_{response.status_code}", "products_stored": 0}
        receipt = response.json()
        if receipt.get("ok") is not True or receipt.get("stored") is not True:
            return {"status": "private_ledger_rejected", "products_stored": 0}
        return {
            "status": "stored",
            "products_stored": int(receipt.get("products_stored") or 0),
        }
    finally:
        session.close()

def _load_view_snapshot_state() -> dict[str, Any]:
    """Load only the public view history committed by the feed monitor."""
    path = Path("data/dayan_video_snapshots.json")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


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
            "product_priority_queue": {
                "status": "authentication_required",
                "selected_products": [],
                "score_is_sales_probability": False,
            },
            "affiliate_link_method": "direct_fastcart",
            "affiliate_links_generated": 0,
            "banner_endpoint": "not_required_direct_fastcart",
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

        catalog_scan: dict[str, Any] | None = None
        catalog_storage = {"status": "skipped", "products_stored": 0}
        product_status = "skipped"
        product_search_successes = 0
        product_result_rows = 0
        product_unique_ids = 0
        product_code_matches = 0
        product_targeted_codes_considered = 0
        product_targeted_code_searches = 0
        product_matches_by_category: dict[str, int] = {}
        banner_status = "skipped"
        banner_requests_completed = 0
        personal_links_generated = 0
        banner_response_diagnostics: dict[str, Any] = {}
        product_priority_queue: dict[str, Any] = {
            "status": "not_ready",
            "selected_products": [],
            "score_is_sales_probability": False,
        }
        preferred_shop_domain = os.getenv(
            "DAYAN_PREFERRED_SHOP_DOMAIN", "irangajet.affdn.ir"
        ).strip().lower()
        product_fields = [
            "id", "title", "brandTitle", "categoryTitle", "priceToman",
            "discountPriceToman", "discountPercent", "affiliate_product_url",
        ]

        if shops_status == "success":
            try:
                # Product IDs are matched to the published video codes. Direct
                # FastCart links are constructed from the connected shop domain;
                # banner generation is not part of this publishing flow.
                catalog_scan = scan_product_catalog(
                    client,
                    posts=posts,
                    shops_response=shops,
                    preferred_shop_domain=preferred_shop_domain,
                )
                product_search_successes = int(catalog_scan["queries_completed"])
                product_result_rows = int(catalog_scan["result_rows_count"])
                product_unique_ids = int(catalog_scan["unique_products_count"])
                product_code_matches = int(catalog_scan["quality"]["campaign_code_matches"])
                product_targeted_codes_considered = int(catalog_scan.get("targeted_codes_considered") or 0)
                product_targeted_code_searches = int(catalog_scan.get("targeted_code_searches") or 0)
                product_status = "success" if product_search_successes else "unavailable"
                for product in catalog_scan["products"]:
                    for category in product.get("search_categories") or []:
                        product_matches_by_category[category] = (
                            product_matches_by_category.get(category, 0) + 1
                        )
                link_quality = catalog_scan["quality"]["personal_affiliate_links"]
                banner_status = "not_required_direct_fastcart"
                banner_requests_completed = 0
                personal_links_generated = int(link_quality.get("direct_links_generated") or link_quality.get("links_generated") or 0)
                banner_response_diagnostics = {
                    "method": link_quality.get("method"),
                    "requests_required": 0,
                    "links_generated": personal_links_generated,
                }
                product_priority_queue = build_product_priority_queue(
                    posts,
                    catalog_scan.get("products") or [],
                    snapshot_state=_load_view_snapshot_state(),
                    preferred_shop_domain=(
                        preferred_shop_domain
                        if catalog_scan.get("preferred_shop_domain") == preferred_shop_domain
                        else None
                    ),
                    limit=8,
                    max_per_category=2,
                )

                if product_search_successes > 0:
                    catalog_storage = _store_catalog_scan(catalog_scan)
                else:
                    catalog_storage = {
                        "status": "no_product_queries_completed",
                        "products_stored": 0,
                    }
            except Exception as exc:
                warnings.append(f"catalog_scan: {type(exc).__name__}")
                product_status = "unavailable"
                catalog_storage = {
                    "status": "scan_failed",
                    "error_type": type(exc).__name__,
                    "products_stored": 0,
                }

        if catalog_storage["status"] != "stored" and shops_status == "success":
            warnings.append(f"catalog_storage: {catalog_storage['status']}")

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
        "product_shops_queried": (
            catalog_scan["scanned_shop_count"] if catalog_scan else 0
        ),
        "product_result_rows": product_result_rows,
        "product_unique_id_count": product_unique_ids,
        "product_targeted_codes_considered": product_targeted_codes_considered,
        "product_targeted_code_searches": product_targeted_code_searches,
        "product_code_to_product_id_exact_matches": product_code_matches,
        "product_matches_by_category": product_matches_by_category,
        "product_sample_fields": product_fields,
        "banner_endpoint": banner_status,
        "banner_requests_completed": banner_requests_completed,
        "banner_count": 0,
        "personal_links_generated": personal_links_generated,
        "affiliate_link_method": "direct_fastcart",
        "affiliate_links_generated": personal_links_generated,
        "banner_response_diagnostics": banner_response_diagnostics,
        "catalog_scan_storage": catalog_storage,
        "product_priority_queue": product_priority_queue,
        "banner_product_categories": sorted(product_matches_by_category),
        "banner_sample_fields": [],
    }

    all_ok = (
        account_status == "success"
        and shops_status == "success"
        and product_status == "success"
        and catalog_storage["status"] == "stored"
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
