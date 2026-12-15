"""Manual, read-only smoke test for the Dayan account and public content feed.

Only sanitized counts/status are printed. Credentials, bearer tokens, account
fields, store domains, signed media URLs, and response bodies are never logged.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .api import DayanPartnerClient
from .auth import authenticate
from .config import DayanCredentials
from .telegram import TelegramFeedError, fetch_public_channel_posts


def _collection_count(value: Any) -> int | None:
    if isinstance(value, list):
        return len(value)
    if isinstance(value, dict):
        for key in ("items", "results", "rows"):
            nested = value.get(key)
            if isinstance(nested, list):
                return len(nested)
    return None


def run_diagnostics() -> dict[str, Any]:
    credentials = DayanCredentials.from_env()
    token = authenticate(credentials)
    del credentials

    client = DayanPartnerClient(token)
    del token
    try:
        account = client.get_account()
        shops = client.list_shops()
        configs = client.get_advertise_configs()
    finally:
        client.close()

    summary: dict[str, Any] = {
        "dayan_authentication": "success",
        "account_endpoint": "success" if account is not None else "empty",
        "account_fields_count": len(account) if isinstance(account, dict) else None,
        "shops_endpoint": "success",
        "shops_count": _collection_count(shops),
        "advertise_configs_endpoint": "success",
        "advertise_configs_count": _collection_count(configs),
    }

    try:
        posts = fetch_public_channel_posts("Dayan_video")
        summary["telegram_feed"] = "success"
        summary["telegram_visible_posts"] = len(posts)
        summary["telegram_video_posts"] = sum(post.media_type == "video" for post in posts)
        summary["telegram_posts_with_product_text"] = sum(bool(post.text) for post in posts)
    except TelegramFeedError:
        summary["telegram_feed"] = "unavailable"

    return summary


def main() -> int:
    try:
        summary = run_diagnostics()
    except Exception as exc:
        # Do not log exception text from HTTP libraries or remote responses.
        error_type = type(exc).__name__
        print(json.dumps({"status": "failed", "error_type": error_type}, ensure_ascii=False))
        return 1

    summary["status"] = "success"
    serialized = json.dumps(summary, ensure_ascii=False, indent=2)
    print(serialized)

    summary_path = os.getenv("GITHUB_STEP_SUMMARY")
    if summary_path:
        Path(summary_path).write_text(
            "## Dayan read-only connection check\n\n```json\n"
            + serialized
            + "\n```\n",
            encoding="utf-8",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
