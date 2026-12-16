"""Index public, ready-made Dayan marketing posts into the private content ledger."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os

import requests

from dayan_engine.content_assets import build_content_asset_records
from dayan_engine.telegram import fetch_public_channel_batch

LEDGER_URL = "https://dayan-private-ledger.m-hoseyni-6966.workers.dev/content/ingest"
STATE_URL = "https://dayan-private-ledger.m-hoseyni-6966.workers.dev/content/state"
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


def _read_index_state() -> dict | None:
    try:
        response = requests.get(
            STATE_URL,
            headers={
                "Authorization": f"Bearer {get_oidc_token()}",
                "Accept": "application/json",
            },
            timeout=(10, 25),
        )
    except requests.RequestException:
        raise RuntimeError("Private content index state request failed.") from None
    if response.status_code != 200:
        raise RuntimeError(
            f"Private content index state rejected the request (HTTP {response.status_code})."
        )
    body = response.json()
    if body.get("ok") is not True:
        raise RuntimeError("Private content index state was not returned.")
    state = body.get("state")
    return state if isinstance(state, dict) else None


def _merge_posts(*batches):
    merged = {}
    for batch in batches:
        for post in batch.posts:
            if post.post_id:
                merged[post.post_id] = post
    return list(merged.values())


def run() -> dict:
    max_pages = _positive_int("DAYAN_CONTENT_MAX_PAGES", 100, MAX_PAGES)
    batch_size = _positive_int("DAYAN_CONTENT_BATCH_SIZE", 40, MAX_BATCH_SIZE)
    captured_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    state = _read_index_state()

    pages_recent = 0
    pages_historical = 0
    if state is None:
        # Bootstrap: build the first large, bounded slice from the newest page.
        initial = fetch_public_channel_batch("Dayan_video", max_pages=max_pages)
        posts = initial.posts
        next_before = initial.next_before
        pages_historical = initial.pages_fetched
        pages_scanned_total = pages_historical
    elif state.get("backfill_complete") is True or not state.get("next_before"):
        # Once the old archive is exhausted, keep the index fresh.
        recent = fetch_public_channel_batch("Dayan_video", max_pages=max_pages)
        posts = recent.posts
        next_before = None
        pages_recent = recent.pages_fetched
        pages_scanned_total = int(state.get("pages_scanned") or 0)
    else:
        # During backfill, refresh two newest pages and continue six (or more
        # on manual dispatch) older pages from the saved cursor.
        pages_recent_target = min(2, max(0, max_pages - 1))
        pages_historical_target = max_pages - pages_recent_target
        recent = (
            fetch_public_channel_batch("Dayan_video", max_pages=pages_recent_target)
            if pages_recent_target else None
        )
        historical = fetch_public_channel_batch(
            "Dayan_video",
            max_pages=pages_historical_target,
            before=str(state["next_before"]),
        )
        posts = _merge_posts(*([recent] if recent is not None else []), historical)
        next_before = historical.next_before
        pages_recent = recent.pages_fetched if recent is not None else 0
        pages_historical = historical.pages_fetched
        pages_scanned_total = int(state.get("pages_scanned") or 0) + pages_historical

    assets = build_content_asset_records(posts, captured_at=datetime.now(timezone.utc))
    if not assets:
        raise RuntimeError("No parseable public Dayan posts were returned.")

    backfill_complete = next_before is None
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
            if index == len(batches):
                payload["index_state"] = {
                    "next_before": next_before,
                    "backfill_complete": backfill_complete,
                    "pages_scanned": pages_scanned_total,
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
        "pages_recent": pages_recent,
        "pages_historical": pages_historical,
        "pages_scanned_total": pages_scanned_total,
        "posts_returned": len(posts),
        "assets_submitted": len(assets),
        "assets_stored": stored,
        "batches": len(batches),
        "historical_backfill_complete": backfill_complete,
        "next_page_cursor_saved": next_before is not None,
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
