"""Run one private, read-only Dayan product-catalog discovery scan."""
from __future__ import annotations

import json
import os

import requests

from dayan_engine.api import DayanPartnerClient
from dayan_engine.auth import authenticate
from dayan_engine.config import DayanCredentials
from dayan_engine.product_scan import scan_product_catalog
from dayan_engine.telegram import TelegramFeedError, fetch_public_channel_posts

LEDGER_URL = "https://dayan-private-ledger.m-hoseyni-6966.workers.dev/catalog/ingest"
OIDC_AUDIENCE = "dayan-private-ledger"


def get_oidc_token() -> str:
    url = os.getenv("ACTIONS_ID_TOKEN_REQUEST_URL")
    request_token = os.getenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
    if not url or not request_token:
        raise RuntimeError("GitHub OIDC is not available for this workflow run.")
    response = requests.get(
        url,
        params={"audience": OIDC_AUDIENCE},
        headers={"Authorization": f"Bearer {request_token}", "Accept": "application/json"},
        timeout=(5, 15),
    )
    if response.status_code != 200:
        raise RuntimeError("GitHub OIDC token request failed.")
    value = response.json().get("value")
    if not isinstance(value, str) or not value:
        raise RuntimeError("GitHub OIDC did not return a token.")
    return value


def run() -> dict:
    credentials = DayanCredentials.from_env()
    token = authenticate(credentials)
    del credentials
    client = DayanPartnerClient(token)
    del token
    try:
        try:
            posts = fetch_public_channel_posts("Dayan_video", max_pages=8)
        except TelegramFeedError:
            posts = []
        scan = scan_product_catalog(client, posts=posts)
    finally:
        client.close()

    if scan["queries_completed"] <= 0:
        raise RuntimeError("No product search query completed successfully.")

    try:
        response = requests.post(
            LEDGER_URL,
            json={"scan": scan},
            headers={
                "Authorization": f"Bearer {get_oidc_token()}",
                "Accept": "application/json",
            },
            timeout=(10, 30),
        )
    except requests.RequestException:
        raise RuntimeError("Private catalog ledger request failed.") from None

    if response.status_code != 200:
        raise RuntimeError(
            f"Private catalog ledger rejected the scan (HTTP {response.status_code})."
        )
    receipt = response.json()
    if receipt.get("ok") is not True or receipt.get("stored") is not True:
        raise RuntimeError("Private catalog ledger did not confirm storage.")

    return {
        "status": "stored",
        "scan_id": scan["scan_id"],
        "shops_scanned": scan["scanned_shop_count"],
        "shops_total": scan["total_shop_count"],
        "queries_completed": scan["queries_completed"],
        "queries_failed": scan["queries_failed"],
        "result_rows": scan["result_rows_count"],
        "unique_products": scan["unique_products_count"],
        "code_matches": scan["quality"]["campaign_code_matches"],
        "personal_links_generated": scan["quality"]["personal_affiliate_links"]["links_generated"],
        "personal_link_status": scan["quality"]["personal_affiliate_links"]["status"],
        "products_truncated": scan["quality"]["products_truncated"],
    }


def main() -> int:
    try:
        result = run()
    except Exception as exc:
        # Never log credentials, response bodies, product values or request URLs.
        safe_types = ("DayanAuthenticationError", "ConfigurationError", "DayanAPIError")
        error = str(exc)[:160] if type(exc).__name__ in safe_types else type(exc).__name__
        print(json.dumps({"status": "failed", "error": error}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
