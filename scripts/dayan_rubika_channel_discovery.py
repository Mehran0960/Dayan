#!/usr/bin/env python3
"""Read-only discovery of the OfferChin Rubika channel ID for Dayan publishing."""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

API_BASE = "https://botapi.rubika.ir/v3"
TIMEOUT_SECONDS = 25
UPDATE_LIMIT = 100


def normalize_username(value: Any) -> str:
    return str(value or "").strip().removeprefix("@").strip().lower()


def extract_chat_ids(updates: list[dict]) -> list[str]:
    """Collect distinct chat IDs from updates without reading or logging message text."""
    seen: set[str] = set()
    result: list[str] = []
    for update in updates:
        if not isinstance(update, dict):
            continue
        nested = update.get("chat")
        chat_id = str(
            update.get("chat_id")
            or (nested.get("chat_id") if isinstance(nested, dict) else "")
            or ""
        ).strip()
        if chat_id and chat_id not in seen:
            seen.add(chat_id)
            result.append(chat_id)
    return result


def _chat_object(payload: dict) -> dict:
    """Accept the documented direct shape and common wrapped API response shapes."""
    current: Any = payload
    for _ in range(3):
        if not isinstance(current, dict):
            return {}
        nested = current.get("chat")
        if isinstance(nested, dict):
            current = nested
            continue
        nested_channel = current.get("channel")
        if isinstance(nested_channel, dict):
            current = nested_channel
            continue
        return current
    return current if isinstance(current, dict) else {}


def _chat_id(payload: dict, chat: dict, fallback: str = "") -> str:
    return str(chat.get("chat_id") or payload.get("chat_id") or fallback or "").strip()


def is_target_channel(chat: dict, expected_username: str) -> bool:
    if not isinstance(chat, dict):
        return False
    chat_type = str(chat.get("chat_type") or "").strip().lower()
    expected = normalize_username(expected_username)
    username = normalize_username(chat.get("username"))
    return bool(expected and chat_type == "channel" and username == expected)


def _post(token: str, method: str, body: dict | None = None) -> dict:
    if not token:
        raise RuntimeError("RUBIKA_BOT_TOKEN is not configured")
    request = urllib.request.Request(
        f"{API_BASE}/{token}/{method}",
        data=json.dumps(body or {}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Rubika {method} HTTP {exc.code}") from None
    except (
        urllib.error.URLError,
        TimeoutError,
        OSError,
        UnicodeDecodeError,
        json.JSONDecodeError,
    ):
        # Never include the request URL or raw exception; the URL contains the bot token.
        raise RuntimeError(f"Rubika {method} request failed") from None

    if not isinstance(payload, dict):
        raise RuntimeError(f"Rubika {method} returned an invalid response")
    status = str(payload.get("status") or "").upper()
    if status not in {"OK", "SUCCESS"}:
        raise RuntimeError(f"Rubika {method} rejected the request")
    data = payload.get("data")
    if not isinstance(data, dict):
        data = payload.get("result")
    if not isinstance(data, dict):
        raise RuntimeError(f"Rubika {method} returned no data object")
    return data


def _verified_chat_id(
    token: str,
    identifier: str,
    expected_username: str,
) -> tuple[str, dict] | None:
    try:
        response = _post(token, "getChat", {"chat_id": identifier})
    except RuntimeError:
        return None
    chat = _chat_object(response)
    if not is_target_channel(chat, expected_username):
        return None
    resolved_id = _chat_id(response, chat)
    if not resolved_id or resolved_id.startswith("@"):
        return None
    return resolved_id, chat


def resolve_channel_id(
    token: str,
    expected_username: str,
    configured_chat_id: str = "",
) -> tuple[str, dict]:
    """Prefer a configured ID, then direct username lookup, then update-based fallback."""
    expected = normalize_username(expected_username)
    if not expected:
        raise RuntimeError("Target Rubika channel username is empty")
    if not token:
        raise RuntimeError("RUBIKA_BOT_TOKEN is not configured")

    bot_data = _post(token, "getMe")
    bot = bot_data.get("bot") if isinstance(bot_data.get("bot"), dict) else bot_data
    bot_username = normalize_username(
        bot.get("username") if isinstance(bot, dict) else ""
    )

    manual_id = str(configured_chat_id or "").strip()
    if manual_id:
        verified = _verified_chat_id(token, manual_id, expected)
        if not verified:
            raise RuntimeError(
                "Configured RUBIKA_CHANNEL_ID did not resolve to the exact public @offerchin channel."
            )
        channel_id, chat = verified
        return channel_id, {
            "bot_username": bot_username,
            "channel_username": normalize_username(chat.get("username")),
            "chat_type": str(chat.get("chat_type") or ""),
            "source": "configured_secret",
            "updates_received": 0,
            "candidate_chats_checked": 1,
        }

    # Try the public username directly; this does not depend on receiving a new channel update.
    for identifier in (f"@{expected}", expected):
        verified = _verified_chat_id(token, identifier, expected)
        if verified:
            channel_id, chat = verified
            return channel_id, {
                "bot_username": bot_username,
                "channel_username": normalize_username(chat.get("username")),
                "chat_type": str(chat.get("chat_type") or ""),
                "source": "username_lookup",
                "updates_received": 0,
                "candidate_chats_checked": 1,
            }

    # Older bot setups may expose the channel only after a channel update is received.
    try:
        update_data = _post(token, "getUpdates", {"limit": UPDATE_LIMIT})
    except RuntimeError:
        update_data = {}
    updates = update_data.get("updates")
    if not isinstance(updates, list):
        updates = []

    matches: dict[str, dict] = {}
    checked = 0
    for candidate_id in extract_chat_ids(updates):
        verified = _verified_chat_id(token, candidate_id, expected)
        if verified:
            resolved_id, chat = verified
            matches[resolved_id] = chat
        checked += 1

    if len(matches) == 1:
        channel_id, chat = next(iter(matches.items()))
        return channel_id, {
            "bot_username": bot_username,
            "channel_username": normalize_username(chat.get("username")),
            "chat_type": str(chat.get("chat_type") or ""),
            "source": "updates_fallback",
            "updates_received": len(updates),
            "candidate_chats_checked": checked,
        }
    if len(matches) > 1:
        raise RuntimeError(
            "More than one chat matched the requested username; refusing an ambiguous channel."
        )

    raise RuntimeError(
        "Could not resolve @offerchin by username and no matching channel update was available. "
        "Add the channel's exact internal ID as the RUBIKA_CHANNEL_ID repository secret, "
        "or enable channel updates for the bot in Rubika BotFather."
    )


def main() -> int:
    token = os.environ.get("RUBIKA_BOT_TOKEN", "").strip()
    username = os.environ.get("RUBIKA_CHANNEL_USERNAME", "offerchin").strip()
    configured_chat_id = os.environ.get("RUBIKA_CHANNEL_ID", "").strip()
    try:
        channel_id, details = resolve_channel_id(token, username, configured_chat_id)
    except RuntimeError as exc:
        print(f"RUBIKA_CHANNEL_DISCOVERY_PENDING: {exc}", file=sys.stderr)
        return 1

    output_path = os.environ.get("GITHUB_OUTPUT", "").strip()
    if output_path:
        with open(output_path, "a", encoding="utf-8") as output:
            output.write(f"channel_id={channel_id}\n")
    print(
        "RUBIKA_CHANNEL_DISCOVERY_OK "
        f"username={details['channel_username']} "
        f"source={details['source']} "
        "channel_id=resolved"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
