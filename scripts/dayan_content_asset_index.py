"""Index public, ready-made Dayan marketing posts into the private content ledger."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os

import requests

from dayan_engine.content_assets import build_content_asset_records
from dayan_engine.telegram import fetch_public_channel_posts

LEDGER_URL = "https://dayan-private-ledger.m-hoseyni-6966.workers.dev/content/ingest"
OIDC_AUDIENCE = "dayan-private-ledger"
MAX_PAGES = 100
MAX_BATCH_SIZE = 50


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


def _positive_int(name: str, default: int, maximum: int) -> int:
    raw = os.getenv(name, str(default))
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise RuntimeError(f"{name} must be an integer.") from None
    if not 1 <= value <= maximum:
        raise RuntimeError(f"{name} must be between 1 and {maximum}.")
    return value


def run() -> dict:
    max_pages = _positive_int("DAYAN_CONTENT_MAX_PAGES", 100, MAX_PAGES)
    batch_size = _positive_int("DAYAN_CONTENT_BATCH_SIZE", 40, MAX_BATCH_SIZE)
    captured_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()

    posts = fetch_public_channel_posts("Dayan_video", max_pages=max_pages)
    assets = build_content_asset_records(posts, captured_at=datetime.now(timezone.utc))
    if not assets:
        raise RuntimeError("No parseable public Dayan posts were returned.")

    batches = [assets[index:index + batch_size] for index in range(0, len(assets), batch_size)]
    stored = 0
    session = requests.Session()
    try:
        for index, batch in enumerate(batches, start=1):
            payload = {
                "captured_at": captured_at,
                "batch_index": index,
                "batch_count": len(batches),
                "assets": batch,
            }
            try:
                response = session.post(
                    LEDGER_URL,
                    json=payload,
                    headers={
                        "Authorization": f"Bearer {get_oidc_token()}",
                        "Accept": "application/json",
                    },
                    timeout=(10, 45),
                )
            except requests.RequestException:
                raise RuntimeError("Private content ledger request failed.") from None

            if response.status_code != 200:
                raise RuntimeError(
                    f"Private content ledger rejected batch {index} (HTTP {response.status_code})."
                )
            receipt = response.json()
            if receipt.get("ok") is not True or receipt.get("stored") is not True:
                raise RuntimeError(f"Private content ledger did not confirm batch {index}.")
            stored += int(receipt.get("assets_stored") or 0)
    finally:
        session.close()

    return {
        "status": "stored",
        "channel": "Dayan_video",
        "pages_requested": max_pages,
        "posts_returned": len(posts),
        "assets_submitted": len(assets),
        "assets_stored": stored,
        "batches": len(batches),
        "signed_media_urls_persisted": False,
        "third_party_campaign_links_reused": False,
        "binary_media_archived": False,
    }


def main() -> int:
    try:
        result = run()
    except Exception as exc:
        # Never log signed Telegram media URLs, OIDC tokens, or request bodies.
        safe_types = ("TelegramFeedError",)
        error = str(exc)[:160] if type(exc).__name__ in safe_types else type(exc).__name__
        print(json.dumps({"status": "failed", "error": error}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
