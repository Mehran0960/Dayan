from __future__ import annotations

import json
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

from dayan_engine.auth import authenticate
from dayan_engine.config import DayanCredentials


ORIGIN = "https://dayanaffiliate.com"
ROUTES = (
    "/panel/createBanner",
    "/panel/sms@SmsProductDissociation.ds",
    "/panel/sms@GeneralReport.ds",
    "/panel/AdvertMsg@PartnerSMSList.ds/",
    "/panel/AdvertMsg@PartnerSMSGroup.dn/",
)
ALLOWED_HOSTS = {
    "dayanaffiliate.com",
    "newapi.dayanaffiliate.com",
    "apipro.dayano.com",
}


def response_shape(value: object) -> dict:
    """Describe response structure only; never emit payload values or SMS codes."""
    if isinstance(value, dict):
        return {
            "kind": "object",
            "keys": sorted(str(key) for key in value.keys())[:60],
            "list_counts": {
                str(key): len(item)
                for key, item in value.items()
                if isinstance(item, list)
            },
            "nested_object_keys": {
                str(key): sorted(str(child) for child in item.keys())[:30]
                for key, item in value.items()
                if isinstance(item, dict)
            },
        }
    if isinstance(value, list):
        sample_keys = sorted(
            {
                str(key)
                for item in value[:5]
                if isinstance(item, dict)
                for key in item.keys()
            }
        )[:60]
        return {
            "kind": "array",
            "length": len(value),
            "sample_item_keys": sample_keys,
        }
    return {"kind": type(value).__name__}


def safe_location(url: str) -> dict[str, str]:
    parsed = urlsplit(url)
    return {
        "host": (parsed.hostname or "").lower(),
        "path": parsed.path,
    }


def emit(record: dict) -> None:
    print("DAYAN_PANEL_SMS_DIAG " + json.dumps(record, ensure_ascii=False))


def main() -> int:
    credentials = DayanCredentials.from_env()
    token = authenticate(credentials)
    emit({"event": "authentication", "status": "success"})

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context(ignore_https_errors=False)
        # The panel's route guard reads the "token" cookie through react-cookie.
        # Its login helper also mirrors that token into localStorage, so both
        # representations are set in this temporary context only.
        context.add_cookies(
            [
                {
                    "name": "token",
                    "value": token,
                    "url": ORIGIN + "/",
                    "httpOnly": False,
                    "secure": True,
                    "sameSite": "Lax",
                }
            ]
        )

        # The token exists only in this ephemeral browser context and process.
        # It is never printed, written to disk, or included in diagnostic records.
        def allow_read_only(route):
            method = route.request.method.upper()
            location = safe_location(route.request.url)
            path = location["path"].rstrip("/").lower()
            # SmsSummaryByProduct is the panel's own product-code report query.
            # It is a read operation implemented as POST by the legacy service.
            # All other POST/PUT/PATCH/DELETE requests remain blocked, including
            # SendSmsGroup, manual send, uploads, edits, and mutations.
            safe_sms_query = (
                method == "POST"
                and location["host"] == "dayanaffiliate.com"
                and path == "/panel/actionapi/partners/sms/smssummarybyproduct"
            )
            if method in {"GET", "HEAD", "OPTIONS"} or safe_sms_query:
                route.continue_()
            else:
                route.abort()

        context.route("**/*", allow_read_only)
        page = context.new_page()

        def on_response(response):
            location = safe_location(response.url)
            if location["host"] not in ALLOWED_HOSTS:
                return
            record = {
                "event": "response",
                "method": response.request.method,
                **location,
                "status": response.status,
                "content_type": response.headers.get("content-type", "").split(";")[0],
            }
            if "json" in record["content_type"].lower():
                try:
                    record["shape"] = response_shape(response.json())
                except Exception:
                    record["shape"] = {"kind": "unreadable_json"}
            emit(record)

        page.on("response", on_response)

        try:
            page.goto(
                ORIGIN + "/panel/login",
                wait_until="domcontentloaded",
                timeout=45000,
            )
            page.evaluate(
                "(value) => localStorage.setItem('affiliatePanel:ACCESS_TOKEN', value)",
                token,
            )
            # Hydrate the panel's in-memory auth store from the just-written token.
            page.reload(wait_until="domcontentloaded", timeout=45000)
            page.wait_for_timeout(1500)
            emit(
                {
                    "event": "token_hydrated",
                    "cookie_present": bool(
                        page.evaluate(
                            "() => document.cookie.split(';').some((item) => item.trim().startsWith('token='))"
                        )
                    ),
                    "local_storage_present": bool(
                        page.evaluate(
                            "() => !!localStorage.getItem('affiliatePanel:ACCESS_TOKEN')"
                        )
                    ),
                }
            )

            for route_path in ROUTES:
                status = None
                try:
                    response = page.goto(
                        ORIGIN + route_path,
                        wait_until="domcontentloaded",
                        timeout=45000,
                    )
                    status = response.status if response is not None else None
                    page.wait_for_timeout(5000)
                    labels = page.locator("label, th, legend").all_text_contents()
                    safe_labels = [
                        " ".join(str(item).split())[:80]
                        for item in labels[:40]
                        if str(item).strip()
                    ]
                    emit(
                        {
                            "event": "page",
                            "route": route_path,
                            "status": status,
                            "final_location": safe_location(page.url),
                            "field_labels": safe_labels,
                        }
                    )

                    if route_path == "/panel/sms@SmsProductDissociation.ds":
                        # Probe a small set of real product codes seen in recent
                        # failed cycles. Only response schema/counts are returned;
                        # SMS-code values, message text, and personal data stay in
                        # the browser process and are never logged.
                        probe_codes = ("43787", "43509", "43496", "43425", "43084", "43083")
                        for product_code in probe_codes:
                            try:
                                result = page.evaluate(
                                    """async (productCode) => {
                                        const response = await fetch(
                                            "/panel/actionapi/partners/Sms/SmsSummaryByProduct",
                                            {
                                                method: "POST",
                                                credentials: "same-origin",
                                                headers: {
                                                    "Accept": "application/json",
                                                    "Content-Type": "application/json"
                                                },
                                                body: JSON.stringify({
                                                    Offset: 0,
                                                    Fetch: 10,
                                                    ProductID: Number(productCode),
                                                    Title: "",
                                                    ShowError: false,
                                                    Type: 2
                                                })
                                            }
                                        );
                                        const contentType = (response.headers.get("content-type") || "").split(";")[0];
                                        let payload = null;
                                        if (contentType.includes("json")) {
                                            try { payload = await response.json(); } catch (_) {}
                                        }
                                        const keys = (value, depth = 0) => {
                                            const out = new Set();
                                            if (depth > 4 || value == null) return [];
                                            if (Array.isArray(value)) {
                                                for (const item of value.slice(0, 3)) {
                                                    for (const key of keys(item, depth + 1)) out.add(key);
                                                }
                                            } else if (typeof value === "object") {
                                                for (const [key, child] of Object.entries(value)) {
                                                    out.add(String(key).slice(0, 80));
                                                    if (child && typeof child === "object") {
                                                        for (const nested of keys(child, depth + 1)) out.add(nested);
                                                    }
                                                }
                                            }
                                            return [...out].sort().slice(0, 100);
                                        };
                                        const data = payload && (payload.Data ?? payload.data);
                                        const rows = data && (
                                            data.SmsSummaryByProductDto ??
                                            data.smsSummaryByProductDto ??
                                            data.items ??
                                            data.rows ??
                                            data.list
                                        );
                                        const first = Array.isArray(rows) ? rows[0] : null;
                                        const rowKeys = first && typeof first === "object"
                                            ? Object.keys(first).sort()
                                            : [];
                                        const hasSmsCodeField = rowKeys.some(key =>
                                            /sms.?code|message.?code|order.?code/i.test(key)
                                        );
                                        const hasProductField = rowKeys.some(key =>
                                            /product.?id|product.?code|unique.?id/i.test(key)
                                        );
                                        return {
                                            product_code: String(productCode),
                                            http_status: response.status,
                                            content_type: contentType,
                                            success: Boolean(payload && payload.Success === true),
                                            response_keys: keys(payload),
                                            data_keys: keys(data),
                                            row_count: Array.isArray(rows) ? rows.length : 0,
                                            first_row_keys: rowKeys.slice(0, 40),
                                            has_sms_code_field: hasSmsCodeField,
                                            has_product_field: hasProductField
                                        };
                                    }""",
                                    product_code,
                                )
                                emit({"event": "product_sms_summary_schema", **result})
                            except Exception as exc:
                                emit(
                                    {
                                        "event": "product_sms_summary_error",
                                        "product_code": product_code,
                                        "error_type": type(exc).__name__,
                                    }
                                )
                except Exception as exc:
                    emit(
                        {
                            "event": "page_error",
                            "route": route_path,
                            "status": status,
                            "error_type": type(exc).__name__,
                        }
                    )
        finally:
            context.close()
            browser.close()

    emit(
        {
            "event": "completed",
            "read_only": True,
            "allowed_browser_methods": ["GET", "HEAD", "OPTIONS", "POST:SmsSummaryByProduct-only"],
        }
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
