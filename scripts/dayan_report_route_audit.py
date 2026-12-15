"""Discover Dayan report-page read APIs without exposing account data.

This script logs in through the official panel and visits report pages only.
It records route paths, HTTP status, table header labels and JSON schema keys.
It never prints table rows, response values, customer data, order IDs, amounts,
cookies, tokens, local storage or complete request URLs.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any
from urllib.parse import urlparse

from dayan_engine.auth import authenticate
from dayan_engine.config import DayanCredentials


LOGIN_URL = "https://dayanaffiliate.com/panel/login"
DASHBOARD_URL = "https://dayanaffiliate.com/panel/dashboard"
REPORT_ROUTES = (
    "/panel/orders@list.ds",
    "/panel/orders@ListByStatus",
    "/panel/orders@ListByProduct.ds",
    "/panel/orders@reportChart.ds",
    "/panel/orders@reportPieChart.ds",
    "/panel/wallet@wallet.ds",
    "/panel/wallet@transactions.ds",
)
ALLOWED_HOSTS = {
    "dayanaffiliate.com",
    "www.dayanaffiliate.com",
    "apipro.dayano.com",
    "dayano.com",
    "newapi.dayanaffiliate.com",
}


def _schema_keys(value: Any, *, depth: int = 0, max_depth: int = 4) -> list[str]:
    """Return field names only; never return field values."""
    keys: set[str] = set()
    if depth >= max_depth:
        return []
    if isinstance(value, dict):
        for key, child in value.items():
            keys.add(str(key)[:80])
            if isinstance(child, (dict, list)):
                keys.update(_schema_keys(child, depth=depth + 1, max_depth=max_depth))
    elif isinstance(value, list):
        for child in value[:3]:
            if isinstance(child, (dict, list)):
                keys.update(_schema_keys(child, depth=depth + 1, max_depth=max_depth))
    return sorted(keys)[:80]


def _safe_header_labels(labels: list[str]) -> list[str]:
    result = []
    for label in labels[:40]:
        normalized = re.sub(r"\s+", " ", label).strip()
        if normalized:
            result.append(normalized[:80])
    return result


def main() -> int:
    username = os.getenv("USERNAME") or os.getenv("DAYAN_USERNAME")
    password = os.getenv("PASSWORD") or os.getenv("DAYAN_PASSWORD")
    if not username or not password:
        print(json.dumps({"status": "skipped", "reason": "missing_runtime_secrets"}))
        return 0

    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        print(json.dumps({"status": "unavailable", "reason": "browser_dependency_missing"}))
        return 0

    results: list[dict[str, Any]] = []
    api_route_summary: dict[str, dict[str, Any]] = {}

    try:
        credentials = DayanCredentials(username=username, password=password)
        token = authenticate(credentials)
        del credentials

        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
            context = browser.new_context()
            page = context.new_page()

            # Use the same token storage contract observed in Dayan's own frontend.
            # The token exists only in this ephemeral browser context and is never logged.
            page.goto(LOGIN_URL, wait_until="domcontentloaded", timeout=45_000)
            page.evaluate(
                """(token) => {
                    localStorage.setItem("affiliatePanel:ACCESS_TOKEN", token);
                    document.cookie = "token=" + encodeURIComponent(token) + "; path=/; Secure; SameSite=Lax";
                }""",
                token,
            )
            del token

            page.goto(DASHBOARD_URL, wait_until="domcontentloaded", timeout=45_000)
            page.wait_for_timeout(1200)
            if urlparse(page.url).path.endswith("/panel/login"):
                raise RuntimeError("authenticated_dashboard_not_reached")

            for route in REPORT_ROUTES:
                captured: dict[str, dict[str, Any]] = {}

                def on_response(response: Any) -> None:
                    try:
                        request = response.request
                        if request.method.upper() != "GET":
                            return
                        parsed = urlparse(response.url)
                        host = (parsed.hostname or "").lower()
                        if host not in ALLOWED_HOSTS:
                            return
                        path = parsed.path
                        if not any(term in path.lower() for term in ("order", "wallet", "transaction", "report")):
                            return

                        key = f"{host}{path}"
                        entry = {
                            "host": host,
                            "path": path,
                            "status": int(response.status),
                            "content_type": str(response.headers.get("content-type", "")).split(";")[0],
                            "schema_keys": [],
                        }
                        if "json" in entry["content_type"].lower():
                            try:
                                entry["schema_keys"] = _schema_keys(response.json())
                            except Exception:
                                pass
                        captured[key] = entry
                    except Exception:
                        # Network callbacks must never include raw URLs or values in logs.
                        return

                page.on("response", on_response)
                response = None
                navigation_error = None
                try:
                    response = page.goto(
                        "https://dayanaffiliate.com" + route,
                        wait_until="domcontentloaded",
                        timeout=35_000,
                    )
                    page.wait_for_timeout(1800)
                except Exception as exc:
                    navigation_error = type(exc).__name__

                final_path = urlparse(page.url).path
                redirected_to_login = final_path.endswith("/panel/login")
                headers: list[str] = []
                if not redirected_to_login:
                    try:
                        headers = _safe_header_labels(
                            page.locator("table thead th").all_text_contents()
                        )
                        if not headers:
                            headers = _safe_header_labels(
                                page.locator('[role="columnheader"]').all_text_contents()
                            )
                    except Exception:
                        headers = []

                page.remove_listener("response", on_response)
                results.append(
                    {
                        "requested_route": route,
                        "http_status": int(response.status) if response else None,
                        "final_path": final_path,
                        "redirected_to_login": redirected_to_login,
                        "navigation_error_type": navigation_error,
                        "title": (page.title() or "")[:100],
                        "table_header_labels": headers,
                        "api_get_routes": sorted(captured.values(), key=lambda item: item["path"]),
                    }
                )
                for item in captured.values():
                    api_route_summary[f'{item["host"]}{item["path"]}'] = item

            # Execute only explicitly read-only report/search routes. The browser
            # inspects response shape inside the page and returns field names only.
            report_api_checks = page.evaluate(
                """async () => {
                    const getKeys = (value, depth = 0) => {
                        const keys = new Set();
                        if (depth >= 4 || value == null) return [];
                        if (Array.isArray(value)) {
                            for (const item of value.slice(0, 2)) {
                                for (const key of getKeys(item, depth + 1)) keys.add(key);
                            }
                        } else if (typeof value === "object") {
                            for (const [key, child] of Object.entries(value)) {
                                keys.add(String(key).slice(0, 80));
                                if (child && typeof child === "object") {
                                    for (const nested of getKeys(child, depth + 1)) keys.add(nested);
                                }
                            }
                        }
                        return [...keys].sort().slice(0, 100);
                    };

                    const check = async (path, method = "GET", body = undefined) => {
                        try {
                            const response = await fetch(path, {
                                method,
                                credentials: "same-origin",
                                headers: method === "POST"
                                    ? {"Content-Type": "application/json", "Accept": "application/json"}
                                    : {"Accept": "application/json"},
                                body: body === undefined ? undefined : JSON.stringify(body)
                            });
                            const contentType = (response.headers.get("content-type") || "").split(";")[0];
                            let payload = null;
                            if (contentType.includes("json")) {
                                try { payload = await response.json(); } catch (_) {}
                            }
                            const data = payload && typeof payload === "object" ? payload.Data : null;
                            const collections = [];
                            if (Array.isArray(data)) collections.push(data);
                            if (data && typeof data === "object") {
                                for (const key of ["Orders", "BalanceList", "data", "Data"]) {
                                    if (Array.isArray(data[key])) collections.push(data[key]);
                                }
                            }
                            const nonEmptyCollection = collections.find(items => items.length > 0);
                            const firstRowKeys = nonEmptyCollection
                                ? getKeys(nonEmptyCollection[0])
                                : [];
                            return {
                                path,
                                method,
                                http_status: response.status,
                                content_type: contentType,
                                success: Boolean(payload && payload.Success === true),
                                response_fields: getKeys(payload),
                                data_fields: getKeys(data),
                                record_collection_present: collections.length > 0,
                                non_empty_record_collection: Boolean(nonEmptyCollection),
                                record_field_names: firstRowKeys
                            };
                        } catch (error) {
                            return {path, method, error_type: error?.name || "Error"};
                        }
                    };

                    const now = new Date();
                    const from = new Date(now.getTime() - 30 * 24 * 60 * 60 * 1000);
                    const orderFilter = {
                        ShowError: false,
                        DateFrom: from,
                        DateTo: now,
                        IsExisting: false,
                        SelectedFolder: -1,
                        SelectedStatus: 0,
                        SelectedShop: -1,
                        CustomerId: null,
                        CustomerMobile: "",
                        OrderID: 0,
                        type: -1,
                        PageSize: 1,
                        PageNumber: 0
                    };
                    const walletFilter = {
                        fromDate: from,
                        toDate: now,
                        transactionType: 0,
                        transferType: 0,
                        pageID: 1,
                        pageSize: 1
                    };

                    return await Promise.all([
                        check("/panel/actionapi/partners/PartnerOrders/search", "POST", orderFilter),
                        check("/panel//actionapi/partners/PersonWallet/TransactionReport"),
                        check("/panel//actionapi/partners/PersonWallet/Last10DaysPayTransactions"),
                        check("/panel//actionapi/partners/PersonWallet/TransactionReportList", "POST", walletFilter)
                    ]);
                }"""
            )

            context.close()
            browser.close()

    except Exception as exc:
        # Never expose exception messages, which may contain URLs or remote text.
        print(
            json.dumps(
                {
                    "status": "partial",
                    "error_type": type(exc).__name__,
                    "reports_checked": len(results),
                    "results": results,
                    "api_route_schemas": sorted(api_route_summary.values(), key=lambda item: item["path"]),
                    "report_api_checks": locals().get("report_api_checks", []),
                },
                ensure_ascii=False,
            )
        )
        return 0

    payload = {
        "status": "success",
        "reports_checked": len(results),
        "results": results,
        "api_route_schemas": sorted(api_route_summary.values(), key=lambda item: item["path"]),
        "report_api_checks": report_api_checks,
        "privacy": "No order rows, customer details, order identifiers, monetary values, cookies or tokens were printed.",
    }
    serialized = json.dumps(payload, ensure_ascii=False, indent=2)
    print(serialized)

    summary_path = os.getenv("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as handle:
            handle.write("## Dayan report-route schema audit\n\n")
            handle.write("```json\n" + serialized + "\n```\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
