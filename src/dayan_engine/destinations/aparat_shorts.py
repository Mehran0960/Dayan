"""Read-only client for verifying a public Aparat channel's Shorts feed."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

import requests

APARAT_ORIGIN = "https://www.aparat.com"
SHORTS_ORIGIN = "https://shorts.aparat.com"
USER_INFO_URL = f"{APARAT_ORIGIN}/api/fa/v1/user/user/information/username"
SHORTS_PROFILE_URL = f"{SHORTS_ORIGIN}/api/v1/profile"
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{2,64}$")


class AparatShortsReadError(RuntimeError):
    """Raised when a public Shorts profile cannot be read safely."""


def _normalise_username(username: str) -> str:
    value = str(username or "").strip().lstrip("@")
    if not _USERNAME_RE.fullmatch(value):
        raise ValueError("Invalid Aparat channel username.")
    return value


def _session(session: requests.Session | None) -> requests.Session:
    client = session or requests.Session()
    client.headers.setdefault("User-Agent", USER_AGENT)
    client.headers.setdefault("Accept", "application/json, text/plain, */*")
    client.headers.setdefault("Accept-Language", "fa-IR,fa;q=0.9,en;q=0.7")
    client.headers.setdefault("Referer", f"{APARAT_ORIGIN}/shorts")
    client.headers.setdefault("Origin", APARAT_ORIGIN)
    client.headers.setdefault("Cache-Control", "no-cache")
    return client


def _json(response: Any, operation: str) -> dict[str, Any]:
    try:
        response.raise_for_status()
        payload = response.json()
    except requests.RequestException as exc:
        raise AparatShortsReadError(
            f"Aparat Shorts {operation} request failed ({type(exc).__name__})."
        ) from exc
    except (ValueError, TypeError, AttributeError) as exc:
        raise AparatShortsReadError(
            f"Aparat Shorts {operation} response was not valid JSON."
        ) from exc
    if not isinstance(payload, dict):
        raise AparatShortsReadError(
            f"Aparat Shorts {operation} response had an unexpected shape."
        )
    return payload


def _channel_id(
    username: str,
    *,
    client: requests.Session,
    timeout: tuple[float, float],
) -> str:
    payload = _json(
        client.get(f"{USER_INFO_URL}/{username}", timeout=timeout),
        "channel lookup",
    )
    data = payload.get("data")
    attrs = data.get("attributes") if isinstance(data, dict) else None
    if not isinstance(attrs, dict):
        raise AparatShortsReadError("Aparat did not return public channel details.")

    actual_username = str(attrs.get("username") or "").strip()
    if actual_username.casefold() != username.casefold():
        raise AparatShortsReadError("Aparat returned a different channel identity.")

    channel_id = str(attrs.get("id") or "").strip()
    if not channel_id.isdigit():
        raise AparatShortsReadError("Aparat returned an invalid channel identifier.")
    return channel_id


def _public_post(post: Any, channel_id: str) -> dict[str, Any] | None:
    if not isinstance(post, dict):
        return None

    user = post.get("user")
    if isinstance(user, dict):
        author_id = str(user.get("id") or "").strip()
        if author_id and author_id != channel_id:
            return None

    short_videos = post.get("short_videos")
    if not isinstance(short_videos, list):
        short_videos = []

    videos: list[dict[str, Any]] = []
    for video in short_videos:
        if not isinstance(video, dict):
            continue
        try:
            duration = float(video.get("duration") or 0)
        except (TypeError, ValueError, OverflowError):
            duration = 0.0
        if duration < 0:
            duration = 0.0
        videos.append(
            {
                "id": str(video.get("id") or "").strip(),
                "duration_seconds": duration,
                "ratio": str(video.get("ratio") or "").strip(),
            }
        )

    post_id = str(post.get("id") or "").strip()
    if not post_id:
        return None

    try:
        created_at = int(post.get("created_at") or 0)
    except (TypeError, ValueError, OverflowError):
        created_at = 0

    stats = post.get("stats") if isinstance(post.get("stats"), dict) else {}
    try:
        views = max(0, int(stats.get("views") or 0))
    except (TypeError, ValueError, OverflowError):
        views = 0

    return {
        "post_id": post_id,
        "video_ids": [video["id"] for video in videos if video["id"]],
        "videos": videos,
        "description": str(post.get("description") or ""),
        "created_at": created_at,
        "views": views,
        "author_username": str(user.get("username") or "") if isinstance(user, dict) else "",
    }


def list_channel_shorts(
    channel_username: str,
    *,
    count: int = 20,
    from_: int = 1,
    session: requests.Session | None = None,
    timeout: tuple[float, float] = (10, 30),
) -> dict[str, Any]:
    """Read the first or next page of a channel's public Shorts feed."""
    username = _normalise_username(channel_username)
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 50:
        raise ValueError("count must be an integer between 1 and 50.")
    if isinstance(from_, bool) or not isinstance(from_, int) or from_ < 1:
        raise ValueError("from_ must be a positive integer.")

    client = _session(session)
    channel_id = _channel_id(username, client=client, timeout=timeout)
    payload = _json(
        client.get(
            f"{SHORTS_PROFILE_URL}/{channel_id}/posts",
            params={"from": from_, "count": count},
            timeout=timeout,
        ),
        "profile Shorts listing",
    )

    if str(payload.get("status") or "").lower() != "ok":
        raise AparatShortsReadError("Aparat did not confirm the Shorts listing request.")

    data = payload.get("data")
    if not isinstance(data, dict):
        raise AparatShortsReadError("Aparat Shorts listing data was missing.")
    raw_posts = data.get("posts")
    if not isinstance(raw_posts, list):
        raise AparatShortsReadError("Aparat Shorts posts were missing or malformed.")

    posts = []
    for raw_post in raw_posts:
        parsed = _public_post(raw_post, channel_id)
        if parsed is not None:
            posts.append(parsed)

    try:
        returned_from = int(data.get("from") or from_)
        returned_count = int(data.get("count") or len(posts))
    except (TypeError, ValueError, OverflowError):
        returned_from, returned_count = from_, len(posts)

    return {
        "channel_username": username,
        "channel_id": channel_id,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "from": returned_from,
        "count": returned_count,
        "posts": posts,
        "load_more": str(data.get("load_more") or ""),
        "has_more": bool(data.get("load_more")),
    }


def diff_channel_shorts(
    before: dict[str, Any],
    after: dict[str, Any],
) -> dict[str, Any]:
    """Identify new Shorts entries between two read-only channel snapshots."""
    for field in ("channel_username", "channel_id"):
        if before.get(field) != after.get(field):
            raise ValueError("Cannot compare Shorts snapshots from different channels.")

    before_ids = {
        str(post.get("post_id"))
        for post in before.get("posts", [])
        if isinstance(post, dict) and post.get("post_id")
    }
    new_posts = [
        post
        for post in after.get("posts", [])
        if isinstance(post, dict)
        and post.get("post_id")
        and str(post["post_id"]) not in before_ids
    ]
    return {
        "channel_username": after["channel_username"],
        "channel_id": after["channel_id"],
        "new_shorts_detected": bool(new_posts),
        "new_posts": new_posts,
        "before_count": len(before.get("posts", [])),
        "after_count": len(after.get("posts", [])),
        "exact_upload_verified": False,
    }
