"""Collect read-only Dayan order and wallet aggregates and store them privately.

No order rows, customer names, phone numbers, order IDs, bank details, credentials,
or raw API responses are persisted or printed. Only aggregate metrics and
non-identifying field names are sent to the private Cloudflare ledger.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
import re
import sys
import time
from typing import Any
from urllib.parse import urlencode

import requests

from dayan_engine.auth import authenticate
from dayan_engine.config import DayanCredentials


LOGIN_URL = "https://dayanaffiliate.com/panel/login"
DASHBOARD_URL = "https://dayanaffiliate.com/panel/dashboard"
ORDERS_SEARCH = "/panel/actionapi/partners/PartnerOrders/search"
WALLET_REPORT = "/panel//actionapi/partners/PersonWallet/TransactionReport"
WALLET_LIST = "/panel//actionapi/partners/PersonWallet/TransactionReportList"
WALLET_DAILY = "/panel//actionapi/partners/PersonWallet/Last10DaysPayTransactions"
WALLET_BALANCE = "/panel//actionapi/partners/PersonWallet/UserBalanceWithAccountBank"
LEDGER_URL = "https://dayan-private-ledger.m-hoseyni-6966.workers.dev/ingest"
OIDC_AUDIENCE = "dayan-private-ledger"
HISTORY_START = datetime(2024, 1, 1, tzinfo=timezone.utc)
PAGE_SIZE = 5
MAX_PAGES_PER_PERIOD = 100
MAX_WALLET_PAGES = 150
MAX_TOTAL_ORDER_ROWS = 30_000
MAX_TOTAL_WALLET_ROWS = 30_000

AMOUNT_KEY = re.compile(
    r"(amount|price|commission|share|porsant|deposit|withdraw|balance|"
    r"penalty|refund|payout|profit|fee|revenue|income|sum|total|credit)",
    re.I,
)
EXCLUDED_AMOUNT_KEY = re.compile(
    r"(count|percent|percentage|rate|ratio|id|code|number|qty|quantity|"
    r"page|status|type|date|time|phone|mobile|account|walletid)",
    re.I,
)
STATUS_KEY = re.compile(r"(status|substatus|state)", re.I)
PRODUCT_ID_KEYS = ("productid", "product_id", "productId", "ProductId", "ProductID")
PRODUCT_TITLE_KEYS = ("producttitle", "product_title", "productTitle", "ProductTitle", "title", "Title", "name", "Name")
ORDER_ID_KEYS = ("orderid", "order_id", "OrderID", "OrderId", "id", "Id")
ITEMS_KEYS = ("items", "Items", "orderItems", "OrderItems", "products", "Products")

TRANSFER_TYPE_LABELS = {
    "1": "advance_commission",
    "2": "final_commission",
    "3": "full_commission",
    "4": "referral_advance_commission",
    "5": "referral_final_commission",
    "6": "referral_full_commission",
    "7": "returned_order_penalty",
    "9": "discount",
    "11": "warranty_adjustment",
    "98": "adjustment",
    "100": "withdrawal",
}


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _response_data(payload: Any) -> dict[str, Any]:
    body = _as_dict(payload)
    return _as_dict(body.get("Data"))


def _numeric(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        normalized = value.strip().replace(",", "").replace("٬", "").replace(" ", "")
        if not normalized:
            return None
        if normalized.startswith("(") and normalized.endswith(")"):
            normalized = "-" + normalized[1:-1]
        try:
            return float(normalized)
        except ValueError:
            return None
    return None


def _key_is_amount(key: Any) -> bool:
    name = str(key)
    return bool(AMOUNT_KEY.search(name)) and not bool(EXCLUDED_AMOUNT_KEY.search(name))


def _aggregate_numeric_fields(rows: list[Any]) -> dict[str, dict[str, float | int]]:
    totals: dict[str, dict[str, float | int]] = {}
    def walk(value: Any, depth: int = 0) -> None:
        if depth > 5:
            return
        if isinstance(value, dict):
            for key, child in value.items():
                if _key_is_amount(key):
                    amount = _numeric(child)
                    if amount is not None:
                        name = str(key)[:80]
                        current = totals.setdefault(name, {"sum": 0.0, "count": 0})
                        current["sum"] = float(current["sum"]) + amount
                        current["count"] = int(current["count"]) + 1
                if isinstance(child, (dict, list)):
                    walk(child, depth + 1)
        elif isinstance(value, list):
            for child in value:
                if isinstance(child, (dict, list)):
                    walk(child, depth + 1)
    for row in rows:
        walk(row)
    for stats in totals.values():
        summed = float(stats["sum"])
        stats["sum"] = int(summed) if summed.is_integer() else round(summed, 2)
    return dict(sorted(totals.items()))


def _aggregate_statuses(rows: list[Any]) -> dict[str, int]:
    counts: Counter[str] = Counter()
    def walk(value: Any, depth: int = 0) -> None:
        if depth > 5:
            return
        if isinstance(value, dict):
            for key, child in value.items():
                if STATUS_KEY.search(str(key)) and child is not None and not isinstance(child, (dict, list)):
                    label = str(child).strip()[:100]
                    if label:
                        counts[f"{str(key)[:40]}={label}"] += 1
                if isinstance(child, (dict, list)):
                    walk(child, depth + 1)
        elif isinstance(value, list):
            for child in value:
                if isinstance(child, (dict, list)):
                    walk(child, depth + 1)
    for row in rows:
        walk(row)
    return dict(sorted(counts.items()))


def _first_value(item: dict[str, Any], keys: tuple[str, ...]) -> Any:
    lowered = {str(key).casefold(): value for key, value in item.items()}
    for key in keys:
        if key in item and item[key] not in (None, ""):
            return item[key]
        candidate = lowered.get(key.casefold())
        if candidate not in (None, ""):
            return candidate
    return None


def _aggregate_products(rows: list[Any]) -> dict[str, dict[str, Any]]:
    products: dict[str, dict[str, Any]] = {}
    for order in rows:
        if not isinstance(order, dict):
            continue
        items = _first_value(order, ITEMS_KEYS)
        if isinstance(items, list) and items:
            source_items = [item for item in items if isinstance(item, dict)]
        else:
            source_items = [order]
        for item in source_items:
            product_id = _first_value(item, PRODUCT_ID_KEYS)
            if product_id is None:
                continue
            product_id = str(product_id)[:100]
            if product_id not in products and len(products) >= 350:
                continue
            entry = products.setdefault(product_id, {"count": 0, "title": None, "amount_fields": {}})
            entry["count"] += 1
            title = _first_value(item, PRODUCT_TITLE_KEYS)
            if title and not entry["title"]:
                entry["title"] = str(title)[:180]
            entry["amount_fields"] = _merge_field_totals(
                entry["amount_fields"], _aggregate_numeric_fields([item])
            )
    return dict(sorted(products.items()))


def _merge_field_totals(
    left: dict[str, Any], right: dict[str, dict[str, float | int]]
) -> dict[str, dict[str, float | int]]:
    merged: dict[str, dict[str, float | int]] = {}
    for key in set(left) | set(right):
        a = left.get(key, {})
        b = right.get(key, {})
        summed = float(a.get("sum", 0)) + float(b.get("sum", 0))
        count = int(a.get("count", 0)) + int(b.get("count", 0))
        merged[key] = {"sum": int(summed) if summed.is_integer() else round(summed, 2), "count": count}
    return dict(sorted(merged.items()))


def _collection(data: dict[str, Any], keys: tuple[str, ...]) -> list[Any]:
    for key in keys:
        value = data.get(key)
        if isinstance(value, list):
            return value
    return []


def _request_in_page(page: Any, path: str, method: str = "GET", body: dict[str, Any] | None = None) -> dict[str, Any]:
    result = page.evaluate(
        """async (args) => {
            try {
                const headers = { "Accept": "application/json" };
                const options = { method: args.method, credentials: "same-origin", headers };
                if (args.method !== "GET") {
                    headers["Content-Type"] = "application/json";
                    options.body = JSON.stringify(args.body || {});
                }
                const response = await fetch(args.path, options);
                const contentType = (response.headers.get("content-type") || "").split(";")[0];
                let payload = null;
                if (contentType.includes("json")) {
                    try { payload = await response.json(); } catch (_) {}
                }
                return { status: response.status, content_type: contentType, payload };
            } catch (error) {
                return { status: 0, content_type: "", error_type: error?.name || "Error" };
            }
        }""",
        {"path": path, "method": method, "body": body or {}},
    )
    if not isinstance(result, dict):
        return {"status": 0, "payload": None}
    return result


def _check_success(result: dict[str, Any]) -> dict[str, Any]:
    status = int(result.get("status") or 0)
    payload = _as_dict(result.get("payload"))
    success = payload.get("Success") is True
    if status < 200 or status >= 300 or not success:
        raise RuntimeError(
            f"Dayan read-only report request failed (HTTP {status}, success={success})."
        )
    return payload


def _periods(start: datetime, end: datetime, chunk_days: int = 27):
    # Collect the newest periods first. Some affiliate panels restrict deep history;
    # this ordering preserves current revenue data even when older dates are blocked.
    cursor = end
    while cursor >= start:
        period_start = max(
            start,
            cursor - timedelta(days=chunk_days) + timedelta(seconds=1),
        )
        yield period_start, cursor
        cursor = period_start - timedelta(seconds=1)


def _collect_orders(page: Any, start: datetime, end: datetime) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    total_count = 0
    periods_attempted = 0
    periods_completed = 0
    periods_with_orders = 0
    truncated = False
    history_stop_reason = None
    returned_period_bounds: list[dict[str, str]] = []

    for period_start, period_end in _periods(start, end):
        periods_attempted += 1
        page_number = 0
        expected_count = None
        period_rows = 0
        seen_page_fingerprints: set[str] = set()
        seen_order_ids: set[str] = set()
        period_has_orders = False

        while page_number < MAX_PAGES_PER_PERIOD and len(rows) < MAX_TOTAL_ORDER_ROWS:
            filter_data = {
                "ShowError": False,
                "DateFrom": period_start.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                "DateTo": period_end.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                "IsExisting": False,
                "SelectedFolder": -1,
                "SelectedStatus": 0,
                "SelectedShop": -1,
                "CustomerId": None,
                "CustomerMobile": "",
                "OrderID": 0,
                "type": -1,
                "PageSize": PAGE_SIZE,
                "PageNumber": page_number,
            }

            try:
                result = _request_in_page(page, ORDERS_SEARCH, "POST", filter_data)
                payload = _check_success(result)
            except Exception as exc:
                if periods_completed == 0:
                    raise
                # Preserve the already-collected newest periods when the panel
                # rejects an older date window. Do not fabricate missing rows.
                truncated = True
                history_stop_reason = "older_period_not_available"
                break

            data = _response_data(payload)
            batch = data.get("Orders")
            if not isinstance(batch, list):
                batch = []

            if page_number == 0:
                try:
                    expected_count = int(data.get("TotalCount") or 0)
                except (TypeError, ValueError):
                    expected_count = 0
                total_count += expected_count
                period_has_orders = bool(batch)
                returned_period_bounds.append({
                    "from": str(data.get("DateFrom") or period_start.isoformat())[:40],
                    "to": str(data.get("DateTo") or period_end.isoformat())[:40],
                })

            if not batch:
                break

            fingerprint = hashlib.sha256(
                json.dumps(batch, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
            ).hexdigest()
            if fingerprint in seen_page_fingerprints:
                if expected_count is not None and period_rows < expected_count:
                    truncated = True
                break
            seen_page_fingerprints.add(fingerprint)

            new_rows = []
            for item in batch:
                if not isinstance(item, dict):
                    continue
                order_id = _first_value(item, ORDER_ID_KEYS)
                if order_id is not None:
                    normalized_id = str(order_id)
                    if normalized_id in seen_order_ids:
                        continue
                    seen_order_ids.add(normalized_id)
                new_rows.append(item)

            if not new_rows:
                break

            rows.extend(new_rows)
            period_rows += len(new_rows)
            if expected_count is not None and period_rows >= expected_count:
                break
            if len(batch) < PAGE_SIZE and expected_count is None:
                break
            page_number += 1

        if period_has_orders:
            periods_with_orders += 1
        periods_completed += 1

        if page_number >= MAX_PAGES_PER_PERIOD or len(rows) >= MAX_TOTAL_ORDER_ROWS:
            truncated = True
            history_stop_reason = "collection_limit_reached"
            break

        if history_stop_reason:
            break

    return rows, {
        "periods_attempted": periods_attempted,
        "periods_completed": periods_completed,
        "periods_with_orders": periods_with_orders,
        "total_count_reported": total_count,
        "rows_collected": len(rows),
        "truncated": truncated,
        "history_stop_reason": history_stop_reason,
        "page_size": PAGE_SIZE,
        "requested_start": start.isoformat(),
        "requested_end": end.isoformat(),
        "returned_period_bounds_sample": returned_period_bounds[:3],
    }


def _collect_wallet_rows(page: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    page_number = 1
    total_count = None
    seen_page_fingerprints: set[str] = set()
    pages_collected = 0
    truncated = False
    while page_number <= MAX_WALLET_PAGES and len(rows) < MAX_TOTAL_WALLET_ROWS:
        payload = {
            "pageID": page_number,
            "pageSize": PAGE_SIZE,
        }
        result = _request_in_page(page, WALLET_LIST, "POST", payload)
        body = _check_success(result)
        data = _response_data(body)
        batch = _collection(data, ("BalanceList", "Data", "data", "items"))
        if page_number == 1 and batch:
            try:
                total_count = int(batch[0].get("CountRow") or 0) if isinstance(batch[0], dict) else None
            except (TypeError, ValueError):
                total_count = None
        if not batch:
            break
        fingerprint = hashlib.sha256(
            json.dumps(batch, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        if fingerprint in seen_page_fingerprints:
            break
        seen_page_fingerprints.add(fingerprint)
        new_rows = [item for item in batch if isinstance(item, dict)]
        if not new_rows:
            break
        rows.extend(new_rows)
        pages_collected += 1
        if total_count is not None and len(rows) >= total_count:
            break
        if len(batch) < PAGE_SIZE and total_count is None:
            break
        page_number += 1
    if len(rows) >= MAX_TOTAL_WALLET_ROWS or page_number > MAX_WALLET_PAGES:
        truncated = total_count is not None and len(rows) < total_count
    elif total_count is not None and len(rows) < total_count:
        truncated = True
    return rows, {
        "pages_collected": pages_collected,
        "rows_collected": len(rows),
        "reported_total_count": total_count,
        "truncated": truncated,
        "page_size": PAGE_SIZE,
        "max_pages": MAX_WALLET_PAGES,
    }


def _selected_balance_fields(payload: Any) -> dict[str, int | None]:
    body = _as_dict(payload)
    data = _as_dict(body.get("Data"))
    balance = _as_dict(data.get("balanceList"))
    if not balance:
        balance = _as_dict(data.get("BalanceList"))
    def first_number(keys: tuple[str, ...]) -> int | None:
        for key in keys:
            number = _numeric(balance.get(key))
            if number is not None:
                return int(number)
        return None
    pending = None
    for key in ("pendingWithdraw", "PendingWithdraw"):
        number = _numeric(data.get(key))
        if number is not None:
            pending = int(number)
            break
    return {
        "wallet_balance_toman": first_number(("TotalBalance", "totalBalance", "Balance")),
        "withdrawable_balance_toman": first_number(("WithdrawableBalance", "withdrawableBalance")),
        "pending_withdraw_toman": pending,
    }


def _wallet_transfer_breakdown(rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        transfer_type = _first_value(row, ("TransferType", "transferType"))
        transaction_type = _first_value(row, ("TransactionType", "transactionType"))
        code = str(transfer_type if transfer_type is not None else "unknown")
        entry = grouped.setdefault(code, {
            "label": TRANSFER_TYPE_LABELS.get(code, "unknown"),
            "count": 0,
            "deposit_toman": 0,
            "withdraw_toman": 0,
            "statuses": {},
        })
        entry["count"] += 1
        entry["deposit_toman"] += int(_numeric(_first_value(row, ("Deposit", "deposit"))) or 0)
        entry["withdraw_toman"] += int(_numeric(_first_value(row, ("Withdraw", "withdraw"))) or 0)
        status = _first_value(row, ("Status", "status", "IsApproved", "isApproved"))
        if status is not None:
            label = str(status)[:80]
            entry["statuses"][label] = int(entry["statuses"].get(label, 0)) + 1
        if transaction_type is not None:
            entry["transaction_type"] = str(transaction_type)[:40]
    return dict(sorted(grouped.items()))


def _get_oidc_token() -> str:
    url = os.getenv("ACTIONS_ID_TOKEN_REQUEST_URL")
    request_token = os.getenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if not url or not request_token:
        raise RuntimeError("GitHub OIDC is not available for this workflow run.")
    parsed = requests.get(
        url,
        params={"audience": OIDC_AUDIENCE},
        headers={"Authorization": f"Bearer {request_token}", "Accept": "application/json"},
        timeout=(5, 15),
    )
    if parsed.status_code != 200:
        raise RuntimeError(f"GitHub OIDC token request failed (HTTP {parsed.status_code}).")
    value = parsed.json().get("value")
    if not isinstance(value, str) or not value:
        raise RuntimeError("GitHub OIDC did not return a token.")
    return value


def run_sync() -> dict[str, Any]:
    stage = "credentials"
    credentials = DayanCredentials.from_env()
    stage = "authentication"
    token = authenticate(credentials)
    del credentials

    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        raise RuntimeError("Browser dependency is unavailable.") from None

    captured_at = datetime.now(timezone.utc).replace(microsecond=0)
    browser_error = None
    order_rows: list[dict[str, Any]] = []
    wallet_rows: list[dict[str, Any]] = []
    wallet_report_data: dict[str, Any] = {}
    daily_data: list[Any] = []
    balance_fields: dict[str, int | None] = {
        "wallet_balance_toman": None,
        "withdrawable_balance_toman": None,
        "pending_withdraw_toman": None,
    }

    stage = "browser_launch"
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
        context = browser.new_context()
        page = context.new_page()
        try:
            stage = "dashboard_login"
            page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=45_000)
            page.evaluate(
                """(value) => {
                    localStorage.setItem("affiliatePanel:ACCESS_TOKEN", value);
                    document.cookie = "token=" + encodeURIComponent(value) + "; path=/; Secure; SameSite=Lax";
                }""",
                token,
            )
            stage = "dashboard_home"
            page.goto(DASHBOARD_URL, wait_until="domcontentloaded", timeout=45_000)
            page.wait_for_timeout(900)
            if "/panel/login" in page.url.lower():
                raise RuntimeError("Authenticated dashboard could not be opened.")

            stage = "orders_history"
            order_rows, order_quality = _collect_orders(page, HISTORY_START, captured_at)
            stage = "wallet_transactions"
            wallet_rows, wallet_quality = _collect_wallet_rows(page)

            wallet_report_status = "unavailable"
            wallet_report_data = {}
            stage = "wallet_summary"
            try:
                report_result = _request_in_page(page, WALLET_REPORT)
                wallet_report_payload = _check_success(report_result)
                wallet_report_value = _as_dict(wallet_report_payload).get("Data")
                wallet_report_data = _as_dict(wallet_report_value)
                if isinstance(wallet_report_value, list) and wallet_report_value:
                    wallet_report_data = _as_dict(wallet_report_value[0])
                wallet_report_status = "success"
            except Exception:
                wallet_report_status = "unavailable"

            daily_status = "unavailable"
            daily_data = []
            stage = "daily_balance"
            try:
                daily_result = _request_in_page(page, WALLET_DAILY)
                daily_payload = _check_success(daily_result)
                daily_value = _as_dict(daily_payload).get("Data")
                daily_data = daily_value if isinstance(daily_value, list) else _collection(_as_dict(daily_value), ("Data", "data", "items"))
                daily_status = "success"
            except Exception:
                daily_status = "unavailable"

            balance_status = "unavailable"
            stage = "wallet_balance"
            try:
                balance_result = _request_in_page(page, WALLET_BALANCE)
                balance_payload = _check_success(balance_result)
                balance_fields = _selected_balance_fields(balance_payload)
                balance_status = "success"
            except Exception:
                balance_status = "unavailable"
        except Exception as exc:
            browser_error = type(exc).__name__
            error_detail = str(exc)
            if error_detail.startswith("Dayan read-only report request failed (HTTP "):
                safe_detail = error_detail[:140]
            else:
                safe_detail = browser_error
            raise RuntimeError(
                f"Dayan private report collection failed at {stage}: {safe_detail}."
            ) from None
        finally:
            context.close()
            browser.close()

    order_field_totals = _aggregate_numeric_fields(order_rows)
    wallet_field_totals = _aggregate_numeric_fields(wallet_rows)
    order_status_breakdown = _aggregate_statuses(order_rows)
    product_breakdown = _aggregate_products(order_rows)
    transfer_breakdown = _wallet_transfer_breakdown(wallet_rows)

    # The panel labels "سهم شما" as the partner's share, but the backend
    # property name has not yet been independently mapped. Do not book a
    # commission figure until a property-to-label mapping is confirmed.
    snapshot_id = "dayan:" + captured_at.strftime("%Y%m%dT%H%M%SZ")
    wallet_row_count = len(wallet_rows)
    snapshot = {
        "snapshot_id": snapshot_id,
        "captured_at": captured_at.isoformat(),
        "period_from": HISTORY_START.isoformat(),
        "period_to": captured_at.isoformat(),
        "orders_total_count": int(order_quality["total_count_reported"]),
        "orders_rows_count": len(order_rows),
        "orders_gross_toman": 0,
        "commission_confirmed_toman": 0,
        "commission_pending_toman": 0,
        "commission_advance_toman": 0,
        "refund_penalty_toman": 0,
        "withdrawal_toman": int(transfer_breakdown.get("100", {}).get("withdraw_toman", 0)),
        "wallet_balance_toman": balance_fields["wallet_balance_toman"],
        "withdrawable_balance_toman": balance_fields["withdrawable_balance_toman"],
        "pending_withdraw_toman": balance_fields["pending_withdraw_toman"],
        "wallet_rows_count": wallet_row_count,
        "status_breakdown": order_status_breakdown,
        "transaction_breakdown": transfer_breakdown,
        "product_breakdown": product_breakdown,
        "quality": {
            "order_report": order_quality,
            "wallet_report": wallet_quality,
            "order_numeric_field_names": sorted(order_field_totals)[:100],
            "wallet_numeric_field_names": sorted(wallet_field_totals)[:100],
            "order_status_field_values": list(order_status_breakdown)[:100],
            "wallet_transaction_types": list(transfer_breakdown),
            "daily_balance_points": len(daily_data),
            "wallet_report_status": wallet_report_status,
            "daily_balance_status": daily_status,
            "wallet_balance_status": balance_status,
            "wallet_report_field_names": sorted(str(k) for k in wallet_report_data)[:100],
            "commission_property_mapping_confirmed": False,
            "legacy_sales_context": "manual_divar_single_product_listings",
            "legacy_sales_forecast_eligible": False,
            "legacy_sales_training_eligible": False,
            "new_system_attribution_status": "not_started",
            "customer_data_persisted": False,
            "order_ids_persisted": False,
            "bank_data_persisted": False,
        },
        "analytics": {
            "order_numeric_field_totals": order_field_totals,
            "wallet_numeric_field_totals": wallet_field_totals,
            "wallet_summary_numeric_field_totals": _aggregate_numeric_fields([wallet_report_data]),
            "daily_balance_points_count": len(daily_data),
            "wallet_report_status": wallet_report_status,
            "daily_balance_status": daily_status,
            "wallet_balance_status": balance_status,
            "wallet_summary_field_names": sorted(str(k) for k in wallet_report_data)[:100],
        },
    }

    oidc_token = _get_oidc_token()
    response = requests.post(
        LEDGER_URL,
        json={"snapshot": snapshot},
        headers={"Authorization": f"Bearer {oidc_token}", "Accept": "application/json"},
        timeout=(10, 30),
    )
    if response.status_code != 200:
        raise RuntimeError(f"Private revenue ledger rejected the report (HTTP {response.status_code}).")
    receipt = response.json()
    if receipt.get("ok") is not True or receipt.get("stored") is not True:
        raise RuntimeError("Private revenue ledger did not confirm storage.")

    return {
        "status": "stored",
        "snapshot_id": snapshot_id,
        "order_rows_collected": len(order_rows),
        "wallet_rows_collected": wallet_row_count,
        "order_periods_attempted": order_quality["periods_attempted"],
        "order_periods_with_orders": order_quality["periods_with_orders"],
        "commission_mapping": "pending_field_verification",
    }


def main() -> int:
    try:
        result = run_sync()
    except Exception as exc:
        # Only known, deliberately sanitized status messages may enter public logs.
        message = str(exc)
        safe_prefixes = (
            "Dayan sign-in",
            "Browser dependency",
            "Dayan private report collection failed at",
            "GitHub OIDC",
            "Private revenue ledger",
            "Dayan read-only report request failed",
        )
        safe_error = message[:180] if message.startswith(safe_prefixes) else type(exc).__name__
        print(json.dumps({"status": "failed", "error": safe_error}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
