from __future__ import annotations

import json
import os
import re
import time
from typing import Any

from dayan_engine.api import DayanAPIError, DayanPartnerClient
from dayan_engine.auth import authenticate
from dayan_engine.config import DayanCredentials
from dayan_engine.product_scan import collection_items, extract_shop_domains


STOCK_FIELD = re.compile(
    r"(^|_)(stock|inventory|availability|available|quantity|qty|warehouse|sellable|"
    r"remaining|inStock|outOfStock|isAvailable|canOrder|productStatus|status)($|_)",
    re.I,
)
SENSITIVE_FIELD = re.compile(r"token|auth|cookie|session|password|secret|email|phone|address|bank", re.I)


def safe_scalar(value: Any):
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value[:100]
    return f"[{type(value).__name__}]"


def product_id(item: dict[str, Any]) -> str | None:
    value = item.get("id") or item.get("productId") or item.get("product_id")
    return str(value).strip() if value is not None else None


def main():
    request_path = ".github/dayan-product-stock-api-request.json"
    with open(request_path, encoding="utf-8") as stream:
        request = json.load(stream)
    codes = request.get("product_codes", [])
    if not isinstance(codes, list) or not codes:
        raise RuntimeError("No product codes supplied.")
    codes = [str(value) for value in codes if re.fullmatch(r"\d{4,8}", str(value))]
    credentials = DayanCredentials.from_env()
    token = authenticate(credentials)
    del credentials

    client = DayanPartnerClient(token)
    del token
    try:
        shops = extract_shop_domains(client.list_shops())
        if not shops:
            raise RuntimeError("Dayan partner API returned no valid shop domains.")
        print(f"Authenticated Dayan catalog lookup: {len(shops)} partner shops.")
        for code in codes:
            matches = []
            rows_seen = 0
            requests_failed = 0
            for domain in shops:
                try:
                    response = client.search_products(title=code, shop_domain=domain)
                except DayanAPIError:
                    requests_failed += 1
                    time.sleep(0.25)
                    continue
                items = collection_items(response)
                rows_seen += len(items)
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    if product_id(item) == code:
                        keys = sorted(
                            str(key) for key in item
                            if not SENSITIVE_FIELD.search(str(key))
                        )
                        explicit_stock = {}
                        for key, value in item.items():
                            if SENSITIVE_FIELD.search(str(key)):
                                continue
                            if STOCK_FIELD.search(str(key)):
                                explicit_stock[str(key)] = safe_scalar(value)
                        matches.append({
                            "field_names": keys[:100],
                            "explicit_stock_fields": explicit_stock,
                            "minCount": safe_scalar(item.get("minCount")),
                            "maxCount": safe_scalar(item.get("maxCount")),
                        })
                time.sleep(0.25)
            stock_signal_count = sum(bool(item["explicit_stock_fields"]) for item in matches)
            print(json.dumps({
                "product_code": code,
                "exact_catalog_matches": len(matches),
                "search_rows": rows_seen,
                "shops_with_request_errors": requests_failed,
                "matches_with_explicit_stock_fields": stock_signal_count,
                "product_records": matches[:5],
            }, ensure_ascii=False))
    finally:
        client.close()


if __name__ == "__main__":
    main()
