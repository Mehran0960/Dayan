"""Read-only Dayan product and SMS-banner probe for selected market candidates.

Only GETs partner product/banner endpoints. It never creates a banner, order,
or SMS, and never publishes to Telegram.
"""
from __future__ import annotations

import html
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlencode, urlparse

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from dayan_engine.auth import authenticate  # noqa: E402
from dayan_engine.config import DayanCredentials  # noqa: E402

API_BASE = "https://newapi.dayanaffiliate.com/api/partner/v1/"
CANDIDATE_CODES = ["46287", "41669", "45636", "39833", "50428"]


def credentials_from_env() -> DayanCredentials:
    """Support the existing dashboard JSON bundle or the existing username/password secrets."""
    raw = os.getenv("DAYAN_DASHBOARD", "").strip()
    if raw:
        try:
            bundle = json.loads(raw)
        except (TypeError, ValueError):
            bundle = None
        if isinstance(bundle, dict):
            username = next(
                (bundle.get(key) for key in ("username", "user", "login", "mobile") if bundle.get(key)),
                None,
            )
            password = next(
                (bundle.get(key) for key in ("password", "pass") if bundle.get(key)),
                None,
            )
            if username and password:
                os.environ["DAYAN_USERNAME"] = str(username)
                os.environ["DAYAN_PASSWORD"] = str(password)
    return DayanCredentials.from_env()


def personal_store_host() -> str:
    raw = os.getenv("DAYAN_STORE_HOST", "").strip()
    if not raw:
        raise RuntimeError("Missing DAYAN_STORE_HOST secret.")
    parsed = urlparse(raw if "://" in raw else "https://" + raw)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not (
        host.endswith(".affdn.ir") or host.endswith(".affdn.com")
    ):
        raise RuntimeError("DAYAN_STORE_HOST is not a supported personal affiliate host.")
    if parsed.username or parsed.password or parsed.port or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise RuntimeError("DAYAN_STORE_HOST must contain only the personal hostname.")
    return host


def collection_items(value):
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        for key in ("items", "results", "rows", "Products", "products", "Data", "data"):
            nested = value.get(key)
            if isinstance(nested, list):
                return nested
            if isinstance(nested, dict):
                found = collection_items(nested)
                if found:
                    return found
    return []


def unwrap_payload(payload):
    data = payload.get("data") if isinstance(payload, dict) else payload
    if isinstance(data, dict) and isinstance(data.get("data"), (list, dict)):
        data = data.get("data")
    return data


def parse_sms_instruction(caption: str) -> dict | None:
    value = html.unescape(str(caption or ""))
    value = re.sub(r"<br\\s*/?>", " ", value, flags=re.IGNORECASE)
    value = re.sub(r"<[^>]+>", " ", value)
    digit_map = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    value = value.translate(digit_map)
    value = re.sub(r"\\s+", " ", value).strip()
    patterns = (
        r"(?:عدد|کد)\\s*[:：]?\\s*(\\d{4,12})\\s*(?:را\\s*)?به\\s*(?:سر)?شماره\\s*[:：]?\\s*(\\d{4,12})",
        r"(?:ثبت\\s*سفارش\\s*[:：]?\\s*)?ارسال\\s+(?:(?:عدد|کد)\\s*)?(\\d{4,12})\\s+به\\s+(?:(?:سر)?شماره\\s*)?(\\d{4,12})",
    )
    for pattern in patterns:
        match = re.search(pattern, value)
        if match:
            sms_code, sms_number = match.groups()
            to_fa = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")
            return {
                "sms_code": sms_code,
                "sms_number": sms_number,
                "instruction": (
                    "ثبت سفارش : ارسال عدد "
                    + sms_code.translate(to_fa)
                    + " به سرشماره "
                    + sms_number.translate(to_fa)
                ),
            }
    return None


def main() -> int:
    store_host = personal_store_host()
    token = authenticate(credentials_from_env())
    session = requests.Session()
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
        "Origin": "https://dayanaffiliate.com",
        "Referer": "https://dayanaffiliate.com/panel/createBanner",
        "User-Agent": "Mozilla/5.0 (compatible; DayanReadOnlyProductProbe/1.0)",
    }

    print("PROBE_STORE_HOST=" + store_host)
    print("PROBE_CANDIDATE_CODES=" + ",".join(CANDIDATE_CODES))
    for code in CANDIDATE_CODES:
        for kind, params in (
            ("PRODUCT", {"title": code, "shopDomain": store_host}),
            (
                "SMS_BANNER",
                {
                    "advertiseArea": "1",
                    "advertiseKind": "2",
                    "shopDomain": store_host,
                    "productIds": code,
                },
            ),
        ):
            url = API_BASE + ("products" if kind == "PRODUCT" else "banners") + "?" + urlencode(params)
            try:
                response = session.get(url, headers=headers, timeout=(10, 25))
                print(f"PROBE_HTTP kind={kind} code={code} status={response.status_code}")
                response.raise_for_status()
                payload = response.json()
                data = unwrap_payload(payload)
                items = collection_items(data)
                if kind == "PRODUCT":
                    safe = []
                    for item in items[:10]:
                        safe.append({
                            "id": item.get("id"),
                            "productId": item.get("productId"),
                            "title": item.get("title"),
                            "priceTomanTemp": item.get("priceTomanTemp"),
                            "discountPriceTomanTemp": item.get("discountPriceTomanTemp"),
                            "discountPercent": item.get("discountPercent"),
                            "stock": item.get("stock"),
                            "quantity": item.get("quantity"),
                            "available": item.get("available"),
                        })
                    print(
                        "PROBE_PRODUCT_RESULT code="
                        + code
                        + " "
                        + json.dumps(safe, ensure_ascii=False, default=str)
                    )
                else:
                    safe = []
                    for item in items[:10]:
                        caption = str(item.get("caption") or "")
                        instruction = parse_sms_instruction(caption)
                        safe.append({
                            "productId": item.get("productId") or item.get("product_id"),
                            "sms": instruction,
                            "hasCaption": bool(caption),
                            "errors": item.get("errors"),
                        })
                    print(
                        "PROBE_SMS_RESULT code="
                        + code
                        + " "
                        + json.dumps(safe, ensure_ascii=False, default=str)
                    )
            except requests.RequestException as exc:
                print(f"PROBE_FAILED kind={kind} code={code} error={type(exc).__name__}")
            except ValueError:
                print(f"PROBE_FAILED kind={kind} code={code} error=NonJsonResponse")
    session.close()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        # Never print exception text that could contain a request URL or credential.
        print("PROBE_ABORTED=" + type(exc).__name__)
        raise SystemExit(1)
