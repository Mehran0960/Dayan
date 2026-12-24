"""Read-only diagnostic of the Dayan panel's Instagram/SMS product lookup flow."""
from __future__ import annotations

import json
import os
import re
from urllib.parse import urlparse

from dayan_engine.api import DayanPartnerClient
from dayan_engine.auth import authenticate
from dayan_engine.config import DayanCredentials
from dayan_engine.product_scan import collection_items, extract_shop_domains
from dayan_engine.products import normalize_products


def label_fields(value):
    if not isinstance(value, dict):
        return {}
    result = {}
    for key in ("value", "name", "title", "label", "displayName", "display_name", "description"):
        item = value.get(key)
        if isinstance(item, (str, int, float)) and str(item).strip():
            result[key] = str(item)[:100]
    return result


def sms_present(value):
    raw = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value or "")
    text = re.sub(r"<[^>]+>", " ", raw)
    text = re.sub(r"\\s+", " ", text)
    return bool(
        re.search(r"(?:عدد|کد)\\s*[:：]?\\s*\\d{4,12}.*?(?:به|برای).*?100081", text)
        or re.search(r"(?:ارسال|پیامک)\\s+\\d{4,12}\\s+(?:به|برای).*?100081", text)
        or re.search(r"(?:sms|text)\\s+\\d{4,12}\\s+to\\s+100081", text, re.I)
    )


def item_summary(item):
    if not isinstance(item, dict):
        return {"type": type(item).__name__}
    product_id = item.get("productId") or item.get("product_id") or item.get("id")
    errors = item.get("errors") if isinstance(item.get("errors"), list) else []
    error_labels = []
    for error in errors[:5]:
        if isinstance(error, dict):
            label = str(error.get("title") or error.get("message") or error.get("code") or "")
        else:
            label = str(error)
        label = re.sub(r"\\d{4,}", "[code]", label)
        error_labels.append(label[:120])
    text_fields = []
    for key in ("caption", "captionText", "bannerCaption", "description", "text", "content", "message", "html"):
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            text_fields.append(key)
        elif isinstance(val, dict) and any(isinstance(val.get(k), str) and val.get(k).strip() for k in ("text", "html")):
            text_fields.append(f"{key}.nested")
    return {
        "product_id_match": str(product_id or "") in {"39981", "41183", "48457"},
        "has_errors": bool(errors),
        "error_labels": error_labels,
        "text_fields": text_fields,
        "sms_pattern_present": sms_present(item),
        "field_names": sorted(item.keys())[:30],
    }


def run():
    credentials = DayanCredentials.from_env()
    token = authenticate(credentials)
    del credentials
    client = DayanPartnerClient(token, timeout=(5.0, 15.0))
    del token
    try:
        shops_raw = client.list_shops()
        shops = extract_shop_domains(shops_raw)
        preferred = (urlparse(os.getenv("DAYAN_STORE_HOST", "https://irangajet.affdn.ir")).hostname or "irangajet.affdn.ir").lower()
        shop = preferred if preferred in shops else (shops[0] if shops else preferred)

        configs = client.get_advertise_configs()
        config_rows = []
        filters = []
        for config in collection_items(configs):
            if not isinstance(config, dict):
                continue
            area = config.get("advertiseArea")
            kinds = config.get("advertiseKinds")
            if not isinstance(area, dict) or not isinstance(kinds, list):
                continue
            for kind in kinds:
                if not isinstance(kind, dict) or area.get("value") is None or kind.get("value") is None:
                    continue
                pair = (str(area.get("value")), str(kind.get("value")))
                if pair not in filters:
                    filters.append(pair)
                config_rows.append({
                    "area": label_fields(area),
                    "kind": label_fields(kind),
                    "pair": list(pair),
                })

        codes = ["39981", "41183", "48457"]
        products = {}
        for code in codes:
            raw = client.search_products(title=code, shop_domain=shop)
            matches = normalize_products(collection_items(raw))
            exact = [p for p in matches if p.product_id == code]
            products[code] = {
                "search_result_count": len(matches),
                "exact_id_match": bool(exact),
                "returned_product_ids": [p.product_id for p in matches[:5]],
                "returned_titles": [p.title for p in matches[:5]],
            }

        banner_results = []
        relevant_filters = []
        for row in config_rows:
            text_blob = " ".join(
                str(v).casefold() for part in (row["area"], row["kind"])
                for v in part.values()
            )
            if "instagram" in text_blob or "sms" in text_blob or "post" in text_blob:
                relevant_filters.append(tuple(row["pair"]))
        test_filters = list(dict.fromkeys(relevant_filters or filters))[:8]

        for code in codes:
            for area, kind in test_filters:
                try:
                    response = client.get_banners(
                        advertise_area=area,
                        advertise_kind=kind,
                        shop_domain=shop,
                        product_ids=[code],
                    )
                    items = collection_items(response)
                    banner_results.append({
                        "input_code": code,
                        "area_kind": [area, kind],
                        "row_count": len(items),
                        "rows": [item_summary(item) for item in items[:3]],
                    })
                except Exception as exc:
                    label = type(exc).__name__
                    match = re.search(r"HTTP (\\d{3})", str(exc), re.I)
                    banner_results.append({
                        "input_code": code,
                        "area_kind": [area, kind],
                        "error_type": label,
                        "http_status": match.group(1) if match else None,
                    })

        return {
            "status": "ok",
            "store_context_used": "preferred_store" if preferred == shop else "first_available_store",
            "configured_store_is_connected": preferred in shops,
            "connected_shop_count": len(shops),
            "connected_shop_hostnames_redacted": len(shops),
            "advertise_configs": config_rows,
            "tested_filters": [list(x) for x in test_filters],
            "product_search": products,
            "banner_lookup": banner_results,
            "privacy": "SMS values, credentials, full shop list and raw response bodies are not logged",
        }
    finally:
        client.close()


if __name__ == "__main__":
    try:
        print(json.dumps(run(), ensure_ascii=False))
    except Exception as exc:
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__}, ensure_ascii=False))
        raise SystemExit(1)
