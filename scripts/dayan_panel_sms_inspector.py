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
            if method in {"GET", "HEAD", "OPTIONS"}:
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
            "allowed_browser_methods": ["GET", "HEAD", "OPTIONS"],
        }
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
