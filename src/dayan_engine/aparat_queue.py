"""Deterministic queue planning for Dayan's Aparat Shorts rollout.

This module only chooses eligible archive records and publication timing.
It does not sign in to Aparat, download media, or publish anything.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from typing import Any, Iterable, Mapping, Sequence

DEFAULT_APARAT_INTERVAL_MINUTES = 50
MAX_APARAT_INTERVAL_MINUTES = 59
DEFAULT_PRODUCT_SPACING_POSTS = 5


@dataclass(frozen=True)
class QueueSelection:
    """One selected archive item and the cycle/spacing decisions."""

    asset: Mapping[str, Any]
    cycle_restarted: bool
    product_spacing_relaxed: bool


def _parse_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _codes(value: Any) -> frozenset[str]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (TypeError, ValueError):
            value = [value]
    if not isinstance(value, (list, tuple, set)):
        return frozenset()
    return frozenset(
        str(item).strip()
        for item in value
        if str(item).strip().isdigit() and 4 <= len(str(item).strip()) <= 8
    )


def order_video_assets(assets: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """Return well-formed video records newest-first; preserve distinct post IDs."""
    valid: list[tuple[datetime, tuple[int, str], Mapping[str, Any]]] = []
    seen_ids: set[str] = set()
    for asset in assets:
        if not isinstance(asset, Mapping) or asset.get("media_type") != "video":
            continue
        post_id = str(asset.get("post_id") or "").strip()
        posted_at = _parse_datetime(asset.get("posted_at"))
        if not post_id or posted_at is None or post_id in seen_ids:
            continue
        seen_ids.add(post_id)
        tie_break = (0, f"{int(post_id):020d}") if post_id.isdigit() else (1, post_id)
        valid.append((posted_at, tie_break, asset))
    valid.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [item[2] for item in valid]


def select_next_video(
    assets: Iterable[Mapping[str, Any]],
    *,
    published_this_cycle: Iterable[str] = (),
    recent_product_codes_by_post: Sequence[Iterable[str]] = (),
    product_spacing_posts: int = DEFAULT_PRODUCT_SPACING_POSTS,
) -> QueueSelection | None:
    """Choose newest available video, interleaving products where possible.

    A source post is used once per cycle. When the current cycle is exhausted,
    the cycle resets and the newest archive video becomes eligible immediately:
    there is deliberately no per-video 30-day or other repeat cooldown.
    Product spacing is a preference, not a blocking rule: if no alternative
    product is available, the next item is selected rather than starving the queue.
    """
    if (
        not isinstance(product_spacing_posts, int)
        or isinstance(product_spacing_posts, bool)
        or product_spacing_posts < 0
    ):
        raise ValueError("product_spacing_posts must be a non-negative integer.")

    ordered = order_video_assets(assets)
    if not ordered:
        return None

    published_ids = {str(value).strip() for value in published_this_cycle if str(value).strip()}
    candidates = [asset for asset in ordered if str(asset["post_id"]) not in published_ids]
    cycle_restarted = not candidates
    if cycle_restarted:
        candidates = ordered

    recent = recent_product_codes_by_post[-product_spacing_posts:] if product_spacing_posts else []
    recent_codes = set().union(*(_codes(codes) for codes in recent)) if recent else set()
    spaced = [
        asset for asset in candidates
        if not (_codes(asset.get("product_codes", asset.get("product_codes_json"))) & recent_codes)
    ]
    if spaced:
        return QueueSelection(spaced[0], cycle_restarted, False)
    return QueueSelection(candidates[0], cycle_restarted, bool(recent_codes))


def next_aparat_publish_at(
    last_successful_publish: str | datetime | None,
    *,
    now: datetime | None = None,
    interval_minutes: int = DEFAULT_APARAT_INTERVAL_MINUTES,
) -> datetime:
    """Return the next permitted slot, with a configurable interval below one hour."""
    if (
        not isinstance(interval_minutes, int)
        or isinstance(interval_minutes, bool)
        or not 1 <= interval_minutes <= MAX_APARAT_INTERVAL_MINUTES
    ):
        raise ValueError("interval_minutes must be between 1 and 59.")
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)

    if last_successful_publish is None:
        return current
    last = (
        _parse_datetime(last_successful_publish)
        if isinstance(last_successful_publish, str)
        else last_successful_publish
    )
    if last is None:
        raise ValueError("last_successful_publish must be a valid ISO timestamp.")
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    due = last.astimezone(timezone.utc) + timedelta(minutes=interval_minutes)
    return max(current, due)
