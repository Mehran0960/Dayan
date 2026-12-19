#!/usr/bin/env python3
"""Read-only check for a Rubika channel post after an ambiguous upload result."""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from typing import Any

from dayan_rubika_channel_discovery import _post, normalize_username, resolve_channel_id


def _timestamp(value: Any) -> int:
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return result // 1000 if result > 10_000_000_000 else result


def main() -> int:
    token = os.environ.get("RUBIKA_BOT_TOKEN", "").strip()
    username = normalize_username(os.environ.get("RUBIKA_CHANNEL_USERNAME", "offerchin"))
    started_at = str(os.environ.get("RUBIKA_TEST_STARTED_AT", "")).strip()
    source_id = str(os.environ.get("RUBIKA_TEST_SOURCE_ID", "")).strip()
    product_code = str(os.environ.get("RUBIKA_TEST_PRODUCT_CODE", "")).strip()

    if not token or not username or not started_at:
        print("RUBIKA_VERIFY_CONFIG_INVALID")
        return 2

    try:
        started = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
        if started.tzinfo is None:
            started = started.replace(tzinfo=timezone.utc)
        min_timestamp = int(started.astimezone(timezone.utc).timestamp())
        channel_id, _ = resolve_channel_id(token, username)
        update_data = _post(token, "getUpdates", {"limit": 100})
    except (RuntimeError, ValueError):
        print("RUBIKA_VERIFY_API_UNAVAILABLE; no resend attempted")
        return 0

    updates = update_data.get("updates")
    if not isinstance(updates, list):
        updates = []

    matches: list[dict[str, Any]] = []
    channel_updates = 0
    for update in updates:
        if not isinstance(update, dict):
            continue
        message = update.get("new_message")
        if not isinstance(message, dict):
            continue
        update_chat = str(update.get("chat_id") or message.get("chat_id") or "").strip()
        if update_chat != channel_id:
            continue
        channel_updates += 1
        message_time = _timestamp(message.get("time"))
        file_data = message.get("file")
        if message_time < min_timestamp or not isinstance(file_data, dict):
            continue
        matches.append(
            {
                "message_id": str(message.get("message_id") or "").strip(),
                "time": message_time,
                "sender_type": str(message.get("sender_type") or "").strip(),
                "sender_id": str(message.get("sender_id") or "").strip(),
                "file_id_present": bool(str(file_data.get("file_id") or "").strip()),
                "file_name": str(file_data.get("file_name") or "").strip(),
            }
        )

    if matches:
        for item in matches:
            print(
                "RUBIKA_VERIFY_MATCH "
                f"message_id={item['message_id'] or 'unknown'} "
                f"time={item['time']} sender_type={item['sender_type'] or 'unknown'} "
                f"file_id_present={'yes' if item['file_id_present'] else 'no'} "
                f"file_name_present={'yes' if item['file_name'] else 'no'} "
                f"source={source_id or 'unknown'} product={product_code or 'unknown'}"
            )
        return 0

    print(
        "RUBIKA_VERIFY_NO_MATCH "
        f"updates={len(updates)} channel_updates={channel_updates}; "
        "this does not prove that the post is absent because Rubika only returns "
        "channel messages visible to the bot; no resend attempted"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
