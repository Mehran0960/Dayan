"""YouTube Data API v3 uploader for Dayan's vertical product Shorts."""
from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path
from typing import Mapping
from zoneinfo import ZoneInfo

import requests
from dayan_engine.destinations.common import assert_public_content_allowed, normalize_brand_display_name

YOUTUBE_TOKEN_URL = "https://oauth2.googleapis.com/token"
YOUTUBE_UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
YOUTUBE_UPLOAD_SCOPE = "https://www.googleapis.com/auth/youtube.force-ssl"


class YouTubeDailyUploadLimitError(requests.HTTPError):
    """The channel or videos.insert daily quota has been reached."""

    code = "youtube_daily_upload_limit_reached"

    def __init__(self, message, *, response=None, retry_after_seconds=86400):
        super().__init__(message, response=response)
        self.retry_after_seconds = max(60, min(86400, int(retry_after_seconds)))


def _raise_for_youtube_http_error(response, operation: str) -> None:
    """Raise an HTTP error with Google's safe, concise reason/message for diagnostics.

    Never include the request URL or headers: they may contain sensitive values.
    """
    status_code = getattr(response, "status_code", None)
    try:
        status_code = int(status_code) if status_code is not None else None
    except (TypeError, ValueError, OverflowError):
        status_code = None

    if status_code is None or status_code < 400:
        response.raise_for_status()
        return

    payload = {}
    try:
        candidate = response.json()
        if isinstance(candidate, dict):
            payload = candidate
    except (ValueError, TypeError, AttributeError):
        pass

    raw_error = payload.get("error", {})
    error = raw_error if isinstance(raw_error, dict) else {}
    errors = error.get("errors", [])
    first_detail = next((item for item in errors if isinstance(item, dict)), {})
    reason = str(
        first_detail.get("reason")
        or error.get("status")
        or (raw_error if isinstance(raw_error, str) else "")
        or payload.get("error_description")
        or ""
    ).strip()
    message = str(
        first_detail.get("message")
        or error.get("message")
        or payload.get("error_description")
        or ""
    )
    message = " ".join(message.split())[:200]
    detail = f"YouTube {operation} HTTP {status_code}"
    if reason:
        detail += f" reason={reason[:80]}"
    if message:
        detail += f" message={message}"
    normalized_reason = reason.lower()
    normalized_message = message.lower()
    if status_code == 403 and (
        normalized_reason in {"uploadlimitexceeded", "dailylimitexceeded", "quotaexceeded"}
        or "daily upload limit" in normalized_message
    ):
        # Channel-level daily upload limits should be retried after 24 hours.
        # The API project's videos.insert quota resets at midnight Pacific Time.
        retry_after_seconds = 86400
        if normalized_reason == "quotaexceeded":
            pacific = ZoneInfo("America/Los_Angeles")
            now_pacific = datetime.now(pacific)
            next_reset = (now_pacific + timedelta(days=1)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            retry_after_seconds = max(60, int((next_reset - now_pacific).total_seconds()))
        raise YouTubeDailyUploadLimitError(
            detail + " (destination-only upload hold)",
            response=response,
            retry_after_seconds=retry_after_seconds,
        )
    raise requests.HTTPError(detail, response=response)


def youtube_credentials_available(env: Mapping[str, str] | None = None) -> bool:
    source = env if env is not None else os.environ
    return all(str(source.get(name, "")).strip() for name in (
        "YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN"
    ))


def _youtube_access_token(session, env: Mapping[str, str]) -> str:
    if not youtube_credentials_available(env):
        raise RuntimeError("YouTube OAuth secrets are not configured")
    response = session.post(
        YOUTUBE_TOKEN_URL,
        data={
            "client_id": env["YOUTUBE_CLIENT_ID"],
            "client_secret": env["YOUTUBE_CLIENT_SECRET"],
            "refresh_token": env["YOUTUBE_REFRESH_TOKEN"],
            "grant_type": "refresh_token",
        },
        timeout=(10, 30),
    )
    _raise_for_youtube_http_error(response, "OAuth token refresh")
    payload = response.json()
    token = str(payload.get("access_token") or "").strip()
    if not token:
        raise RuntimeError("Google OAuth token refresh returned no access token")
    return token


def upload_youtube_video(
    video_path: str | Path,
    title: str,
    discount_percent: object = None,
    *,
    description: str | None = None,
    session=None,
    env: Mapping[str, str] | None = None,
) -> dict:
    """Upload a short through YouTube Data API v3 with a refresh-token OAuth credential."""
    assert_public_content_allowed(title=title, description=description or '')
    source = env if env is not None else os.environ
    http = session or requests.Session()
    token = _youtube_access_token(http, source)
    path = Path(video_path)
    if not path.is_file() or path.stat().st_size <= 0:
        raise RuntimeError("YouTube upload file does not exist or is empty")

    title_clean = normalize_brand_display_name(str(title or "پیشنهاد ویژه دایان").strip())
    suffix = ""
    try:
        discount = int(discount_percent)
        if 0 < discount <= 100:
            suffix = f" | {discount}٪ تخفیف"
    except (TypeError, ValueError, OverflowError):
        pass
    video_title = (title_clean + suffix)[:100]
    description_text = str(description or "")
    if not description_text.strip():
        description_text = (
            "ویدئوهای معرفی محصول و پیشنهادهای منتخب دایان.\n\n"
            "اطلاعات سفارش و لینک اختصاصی خرید در توضیحات ویدئو درج می‌شود."
        )
    video = {
        "snippet": {
            "title": video_title,
            "description": description_text,
            "tags": ["دایان", "پیشنهاد ویژه", "محصول کاربردی", "خرید"],
            "categoryId": "22",
            "defaultLanguage": "fa",
        },
        "status": {
            "privacyStatus": str(source.get("YOUTUBE_PRIVACY_STATUS", "public")).strip().lower(),
            "selfDeclaredMadeForKids": False,
        },
    }
    if video["status"]["privacyStatus"] not in {"public", "unlisted", "private"}:
        raise RuntimeError("YOUTUBE_PRIVACY_STATUS must be public, unlisted, or private")

    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json; charset=UTF-8",
        "X-Upload-Content-Type": "video/mp4",
        "X-Upload-Content-Length": str(path.stat().st_size),
    }
    init = http.post(
        YOUTUBE_UPLOAD_URL,
        params={"uploadType": "resumable", "part": "snippet,status", "notifySubscribers": "false"},
        json=video,
        headers=headers,
        timeout=(10, 45),
    )
    _raise_for_youtube_http_error(init, "resumable upload initialization")
    upload_url = str(init.headers.get("Location") or "").strip()
    if not upload_url.startswith("https://www.googleapis.com/upload/youtube/"):
        raise RuntimeError("YouTube did not return a safe resumable-upload URL")

    upload_headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "video/mp4",
        "Content-Length": str(path.stat().st_size),
    }
    with path.open("rb") as handle:
        uploaded = http.put(upload_url, data=handle, headers=upload_headers, timeout=(30, 240))
    _raise_for_youtube_http_error(uploaded, "video content upload")
    result = uploaded.json()
    video_id = str(result.get("id") or "").strip()
    if not video_id:
        raise RuntimeError("YouTube upload response did not contain a video ID")
    return {"video_id": video_id, "title": video_title, "url": f"https://www.youtube.com/shorts/{video_id}"}


