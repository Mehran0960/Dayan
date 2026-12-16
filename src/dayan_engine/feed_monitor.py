"""Collect public Dayan Telegram post snapshots for view-velocity analysis.

Only public post metadata and counters are persisted. Signed Telegram media URLs,
raw HTML, media files, account data and credentials are deliberately excluded.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any, Iterable

from .catalog import candidate_from_post
from .scoring import calculate_view_acceleration, calculate_view_velocity
from .ranking import rank_snapshot_posts
from .telegram import TelegramPost, fetch_public_channel_posts


DEFAULT_SNAPSHOT_PATH = Path("data/dayan_video_snapshots.json")
MAX_OBSERVATIONS_PER_POST = 40
MAX_STORED_POSTS = 500
LATEST_FEED_PAGES = 3


class FeedMonitorError(RuntimeError):
    """Sanitized failure in public feed collection or snapshot storage."""


def _parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _velocity_metrics(
    observations: list[dict[str, Any]],
    current_time: datetime,
    current_views: int | None,
) -> tuple[float | None, float | None]:
    if current_views is None or not observations:
        return None, None

    previous = observations[-1]
    previous_views = previous.get("views")
    if previous_views is None:
        return None, None

    previous_time = _parse_time(previous["observed_at"])
    elapsed = (current_time - previous_time).total_seconds() / 3600
    if elapsed <= 0:
        return None, None

    current_velocity = calculate_view_velocity(
        earlier_views=int(previous_views),
        later_views=int(current_views),
        elapsed_hours=elapsed,
    )

    if len(observations) < 2:
        return current_velocity, None

    older = observations[-2]
    older_views = older.get("views")
    if older_views is None:
        return current_velocity, None

    older_time = _parse_time(older["observed_at"])
    prior_elapsed = (previous_time - older_time).total_seconds() / 3600
    if prior_elapsed <= 0:
        return current_velocity, None

    prior_velocity = calculate_view_velocity(
        earlier_views=int(older_views),
        later_views=int(previous_views),
        elapsed_hours=prior_elapsed,
    )
    prior_midpoint = older_time + (previous_time - older_time) / 2
    current_midpoint = previous_time + (current_time - previous_time) / 2
    midpoint_gap = (current_midpoint - prior_midpoint).total_seconds() / 3600
    if midpoint_gap <= 0:
        return current_velocity, None

    acceleration = calculate_view_acceleration(
        earlier_velocity=prior_velocity,
        later_velocity=current_velocity,
        elapsed_between_midpoints_hours=midpoint_gap,
    )
    return current_velocity, acceleration


def update_snapshot_file(
    posts: Iterable[TelegramPost],
    *,
    path: Path = DEFAULT_SNAPSHOT_PATH,
    observed_at: datetime | None = None,
) -> dict[str, Any]:
    """Merge a feed observation into a compact JSON history file."""
    now = observed_at or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("observed_at must be timezone-aware.")
    now = now.astimezone(timezone.utc)
    timestamp = now.isoformat(timespec="seconds")

    materialized = [post for post in posts if post.post_id]
    if not materialized:
        raise FeedMonitorError("The public feed returned no parseable posts.")

    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise FeedMonitorError("The existing snapshot file could not be read.") from None
    else:
        state = {"schema_version": 1, "channel": "Dayan_video", "posts": {}}

    if not isinstance(state, dict) or not isinstance(state.get("posts"), dict):
        raise FeedMonitorError("The existing snapshot file has an invalid structure.")

    records: dict[str, Any] = state["posts"]
    new_posts = 0
    snapshots_written = 0
    velocity_count = 0
    acceleration_count = 0
    videos = 0
    posts_with_codes = 0

    for post in materialized:
        candidate = candidate_from_post(post)
        key = str(candidate.post_id)
        if key not in records:
            records[key] = {
                "post_id": key,
                "permalink": candidate.permalink,
                "first_seen_at": timestamp,
                "observations": [],
            }
            new_posts += 1

        record = records[key]
        observations = record.get("observations")
        if not isinstance(observations, list):
            observations = []
            record["observations"] = observations

        if observations:
            last_time = observations[-1].get("observed_at")
            if last_time:
                elapsed_seconds = (now - _parse_time(last_time)).total_seconds()
                if elapsed_seconds < 60:
                    continue

        velocity, acceleration = _velocity_metrics(
            observations,
            now,
            candidate.views,
        )
        observation = {
            "observed_at": timestamp,
            "views": candidate.views,
            "media_type": candidate.media_type,
            "product_codes": list(candidate.product_codes),
            "campaign_slugs": list(candidate.campaign_slugs),
            "category": candidate.category,
            "discount_percentages": list(candidate.discount_percentages),
            "price_mentions": [
                {"amount": price.amount, "currency": price.currency}
                for price in candidate.price_mentions
            ],
            "commission_mentions": [
                {"amount": commission.amount, "currency": commission.currency}
                for commission in candidate.commission_mentions
            ],
            "has_purchase_call_to_action": candidate.has_purchase_call_to_action,
            "has_urgency_language": candidate.has_urgency_language,
            "views_per_hour": velocity,
            "views_acceleration_per_hour_squared": acceleration,
        }
        observations.append(observation)
        if len(observations) > MAX_OBSERVATIONS_PER_POST:
            del observations[:-MAX_OBSERVATIONS_PER_POST]

        record["permalink"] = candidate.permalink or record.get("permalink")
        record["latest_views"] = candidate.views
        record["latest_observed_at"] = timestamp

        snapshots_written += 1
        velocity_count += velocity is not None
        acceleration_count += acceleration is not None
        videos += candidate.media_type == "video"
        posts_with_codes += bool(candidate.product_codes)

    # Bound repository data growth. Retain the most recently observed posts.
    if len(records) > MAX_STORED_POSTS:
        keep_keys = sorted(
            records,
            key=lambda post_id: records[post_id].get("latest_observed_at", ""),
            reverse=True,
        )[:MAX_STORED_POSTS]
        state["posts"] = {post_id: records[post_id] for post_id in keep_keys}
        records = state["posts"]

    state["updated_at"] = timestamp
    serialized = json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True)
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    try:
        temporary_path.write_text(serialized + "\n", encoding="utf-8")
        temporary_path.replace(path)
    except OSError:
        raise FeedMonitorError("The snapshot file could not be saved.") from None

    return {
        "status": "success",
        "channel": "Dayan_video",
        "visible_posts": len(materialized),
        "new_posts": new_posts,
        "snapshots_written": snapshots_written,
        "video_posts_seen": videos,
        "posts_with_product_codes": posts_with_codes,
        "posts_with_view_velocity": velocity_count,
        "posts_with_view_acceleration": acceleration_count,
        "stored_posts": len(records),
        "top_ranked_posts": rank_snapshot_posts(records.values(), limit=5),
    }


def main() -> int:
    try:
        posts = fetch_public_channel_posts("Dayan_video", max_pages=LATEST_FEED_PAGES)
        summary = update_snapshot_file(posts)
    except FeedMonitorError:
        print(json.dumps({"status": "failed", "error": "feed_or_storage_error"}))
        return 1
    except Exception as exc:
        # Never include exception text: it may contain a signed URL.
        print(json.dumps({"status": "failed", "error_type": type(exc).__name__}))
        return 1

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
