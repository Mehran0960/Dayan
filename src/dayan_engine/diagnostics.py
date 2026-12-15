"""Sanitized, read-only smoke tests for the Dayan account and public content feed."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable

from .api import DayanAPIError, DayanPartnerClient
from .auth import DayanAuthenticationError, authenticate
from .config import DayanCredentials, ConfigurationError
from .telegram import TelegramFeedError, fetch_public_channel_posts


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


def _safe_call(call: Callable[[], Any]) -> tuple[Any, str, str | None]:
    try:
        return call(), "success", None
    except DayanAPIError as exc:
        # DayanAPIError contains only a generic message and HTTP status.
        return None, "unavailable", str(exc)


def run_diagnostics() -> dict[str, Any]:
    credentials = DayanCredentials.from_env()
    token = authenticate(credentials)
    del credentials

    client = DayanPartnerClient(token)
    del token
    warnings: list[str] = []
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

        product_matches = 0
        product_search_successes = 0
        product_ids: list[str] = []
        product_fields: list[str] = []
        product_shop_domain: str | None = None
        product_status = "skipped"
        product_error: str | None = None

        if shops_status == "success" and shop_domains:
            product_status = "unavailable"
            for domain in shop_domains:
                products, status, error = _safe_call(
                    lambda domain=domain: client.search_products(
                        title="کفش",
                        shop_domain=domain,
                    )
                )
                if status != "success":
                    product_error = error
                    # Stop after rate-limit or server errors; do not hammer the API.
                    if error and ("429" in error or "5" in error):
                        break
                    continue

                product_search_successes += 1
                product_status = "success"
                product_shop_domain = domain
                product_matches = _collection_count(products) or 0
                product_fields = _first_item_fields(products)
                for item in _collection_items(products):
                    product_id = _first_value(item, ("id", "productId", "product_id"))
                    if product_id and product_id not in product_ids:
                        product_ids.append(product_id)
                    if len(product_ids) >= 5:
                        break
                break

        if product_error:
            warnings.append(f"product_search: {product_error}")

        banner_status = "skipped"
        banner_count = None
        banner_fields: list[str] = []
        banner_error: str | None = None
        banner_filter = _first_banner_filter(configs)
        if banner_filter and product_shop_domain and product_ids:
            banners, banner_status, banner_error = _safe_call(
                lambda: client.get_banners(
                    advertise_area=banner_filter[0],
                    advertise_kind=banner_filter[1],
                    shop_domain=product_shop_domain,
                    product_ids=product_ids[:5],
                )
            )
            if banner_status == "success":
                banner_count = _collection_count(banners)
                banner_fields = _first_item_fields(banners)
            elif banner_error:
                warnings.append(f"banners: {banner_error}")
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
        "product_search_endpoint": product_status,
        "product_shops_queried": product_search_successes,
        "product_matches": product_matches,
        "product_sample_fields": product_fields,
        "banner_endpoint": banner_status,
        "banner_count": banner_count,
        "banner_sample_fields": banner_fields,
    }

    try:
        posts = fetch_public_channel_posts("Dayan_video")
        summary["telegram_feed"] = "success"
        summary["telegram_visible_posts"] = len(posts)
        summary["telegram_video_posts"] = sum(post.media_type == "video" for post in posts)
        summary["telegram_posts_with_product_text"] = sum(bool(post.text) for post in posts)
    except TelegramFeedError as exc:
        summary["telegram_feed"] = "unavailable"
        warnings.append(f"telegram_feed: {str(exc)}")

    required_ok = account_status == "success"
    all_ok = (
        required_ok
        and shops_status == "success"
        and configs_status == "success"
        and product_status == "success"
        and banner_status in {"success", "skipped"}
        and summary.get("telegram_feed") == "success"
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
