"""Read-only diagnostic for Dayan's product-specific SMS summary API.

The only operation allowed is the partner's SmsSummaryByProduct report query.
No SMS is sent, no report records are printed, and no SMS code/message value is
written to logs or files.
"""
from __future__ import annotations

import json
from typing import Any

import requests

from dayan_engine.auth import authenticate
from dayan_engine.config import DayanCredentials


REPORT_URL = (
    "https://dayanaffiliate.com/"
    "panel/actionapi/partners/Sms/SmsSummaryByProduct"
)
PRODUCT_CODES = ("43787", "43509", "43496", "43425", "43084", "43083")
TIMEOUT = (5, 15)


def response_keys(value: Any, *, depth: int = 0) -> list[str]:
    """Return field names only. Never return response values."""
    keys: set[str] = set()
    if depth >= 4:
        return []
    if isinstance(value, dict):
        for key, child in value.items():
            keys.add(str(key)[:80])
            if isinstance(child, (dict, list)):
                keys.update(response_keys(child, depth=depth + 1))
    elif isinstance(value, list):
        for child in value[:3]:
            if isinstance(child, (dict, list)):
                keys.update(response_keys(child, depth=depth + 1))
    return sorted(keys)[:100]


def find_rows(payload: Any) -> list[Any]:
    if not isinstance(payload, dict):
        return []
    data = payload.get("Data", payload.get("data"))
    if not isinstance(data, dict):
        return []
    for key in (
        "SmsSummaryByProductDto",
        "smsSummaryByProductDto",
        "items",
        "rows",
        "list",
    ):
        value = data.get(key)
        if isinstance(value, list):
            return value
    return []


def emit(record: dict[str, Any]) -> None:
    print("DAYAN_PANEL_SMS_DIAG " + json.dumps(record, ensure_ascii=False))


def main() -> int:
    credentials = DayanCredentials.from_env()
    token = authenticate(credentials)
    del credentials
    emit({"event": "authentication", "status": "success"})

    headers = {
        "Accept": "application/json",
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
        "Cookie": f"token={token}",
        "Origin": "https://dayanaffiliate.com",
        "Referer": "https://dayanaffiliate.com/panel/sms@SmsProductDissociation.ds",
        "User-Agent": "Mozilla/5.0 (compatible; DayanReadOnlySMSReport/1.0)",
        "X-Requested-With": "XMLHttpRequest",
    }
    del token

    with requests.Session() as session:
        for code in PRODUCT_CODES:
            variants = (
                (
                    "panel_default",
                    {
                        "Offset": 0,
                        "Fetch": 5,
                        "ProductID": 0,
                        "Title": "",
                        "ShowError": True,
                        "Type": 2,
                    },
                ),
                (
                    "product_id_filter",
                    {
                        "Offset": 0,
                        "Fetch": 5,
                        "ProductID": int(code),
                        "Title": "",
                        "ShowError": True,
                        "Type": 2,
                    },
                ),
                (
                    "title_filter",
                    {
                        "Offset": 0,
                        "Fetch": 5,
                        "ProductID": 0,
                        "Title": code,
                        "ShowError": True,
                        "Type": 2,
                    },
                ),
            )
            for variant_name, body in variants:
                try:
                    response = session.post(
                        REPORT_URL,
                        json=body,
                        headers=headers,
                        timeout=TIMEOUT,
                        allow_redirects=False,
                    )
                except requests.RequestException as exc:
                    emit(
                        {
                            "event": "summary_query",
                            "candidate_product_code": code,
                            "filter": variant_name,
                            "error_type": type(exc).__name__,
                        }
                    )
                    continue

                content_type = response.headers.get("content-type", "").split(";")[0]
                payload = None
                if "json" in content_type.lower():
                    try:
                        payload = response.json()
                    except ValueError:
                        payload = None

                rows = find_rows(payload)
                first_row = rows[0] if rows else None
                first_row_keys = (
                    sorted(str(key) for key in first_row.keys())[:60]
                    if isinstance(first_row, dict)
                    else []
                )
                emit(
                    {
                        "event": "summary_query",
                        "candidate_product_code": code,
                        "filter": variant_name,
                        "http_status": response.status_code,
                        "content_type": content_type,
                        "success": bool(
                            isinstance(payload, dict)
                            and payload.get("Success") is True
                        ),
                        "response_keys": response_keys(payload),
                        "data_type": type(
                            payload.get("Data", payload.get("data"))
                            if isinstance(payload, dict)
                            else None
                        ).__name__,
                        "data_is_null": (
                            payload.get("Data", payload.get("data")) is None
                            if isinstance(payload, dict)
                            else True
                        ),
                        "data_keys": response_keys(
                            payload.get("Data", payload.get("data"))
                            if isinstance(payload, dict)
                            else None
                        ),
                        "row_count": len(rows),
                        "first_row_keys": first_row_keys,
                        "has_sms_code_field": any(
                            "sms" in key.lower() and "code" in key.lower()
                            for key in first_row_keys
                        ),
                        "has_product_field": any(
                            "product" in key.lower() or "unique" in key.lower()
                            for key in first_row_keys
                        ),
                    }
                )
                response.close()

    emit(
        {
            "event": "completed",
            "read_only": True,
            "only_endpoint": "SmsSummaryByProduct",
            "sent_sms": False,
            "printed_sms_values": False,
        }
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
