"""Manual, read-only smoke test for the Dayan account and public content feed.

Only sanitized counts/status are printed. Credentials, bearer tokens, account
fields, store domains, product names, signed media URLs, and response bodies
are never logged.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .api import DayanAPIError, DayanPartnerClient
from .auth import authenticate
from .config import DayanCredentials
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


def run_diagnostics() -> dict[str, Any]:
    credentials = DayanCredentials.from_env()
    token = authenticate(credentials)
    del credentials

    client = DayanPartnerClient(token)
    del token
    try:
        account = client.get_account()
        shops = client.list_shops()
        configs = client.get_advertise_configs()

        shop_items = _collection_items(shops)
        shop_domains = []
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
        for domain in shop_domains:
            try:
                products = client.search_products(title="کفش", shop_domain=domain)
                product_search_successes += 1
                product_matches += _collection_count(products) or 0
                product_fields = _first_item_fields(products)
                for item in _collection_items(products):
                    product_id = _first_value(item, ("id", "productId", "product_id"))
                    if product_id and product_id not in product_ids:
                        product_ids.append(product_id)
                    if len(product_ids) >= 5:
                        break
            except DayanAPIError:
                continue
            if product_ids:
                product_shop_domain = domain
                break

        banner_status = "skipped"
        banner_count = None
        banner_fields: list[str] = []
        banner_filter = _first_banner_filter(configs)
        if banner_filter and product_shop_domain and product_ids:
            try:
                banners = client.get_banners(
                    advertise_area=banner_filter[0],
                    advertise_kind=banner_filter[1],
                    shop_domain=product_shop_domain,
                    product_ids=product_ids[:5],
                )
                banner_status = "success"
                banner_count = _collection_count(banners)
                banner_fields = _first_item_fields(banners)
            except DayanAPIError:
                banner_status = "unavailable"
    finally:
        client.close()

    summary: dict[str, Any] = {
        "dayan_authentication": "success",
        "account_endpoint": "success" if account is not None else "empty",
        "account_fields_count": len(account) if isinstance(account, dict) else None,
        "shops_endpoint": "success",
        "shops_count": _collection_count(shops),
        "advertise_configs_endpoint": "success",
        "advertise_configs_count": _collection_count(configs),
        "product_search_endpoint": (
            "success" if product_search_successes else "unavailable"
        ),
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
    except TelegramFeedError:
        summary["telegram_feed"] = "unavailable"

    return summary


def main() -> int:
    try:
        summary = run_diagnostics()
    except Exception as exc:
        # Do not log exception text from HTTP libraries or remote responses.
        error_type = type(exc).__name__
        print(json.dumps({"status": "failed", "error_type": error_type}, ensure_ascii=False))
        return 1

    summary["status"] = "success"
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
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
