"""Index ready-made Dayan affiliate marketing assets without copying media files.

The durable record keeps public post metadata and a sanitized caption template.
Signed Telegram CDN URLs and third-party campaign links are never persisted.
"""
from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Iterable, Any

from .catalog import candidate_from_post
from .telegram import TelegramPost

_URL_PATTERN = re.compile(r"https?://\\S+|www\\.\\S+", re.IGNORECASE)
_DOMAIN_PATH_PATTERN = re.compile(
    r"(?<![\\w@])(?:[a-z0-9-]+\\.)+(?:ir|com|net|org|shop|co)(?:/\\S*)?",
    re.IGNORECASE,
)
_SEASONAL_MARKERS = (
    "بلک‌فرایدی", "بلک فرایدی", "black friday", "روز مادر",
    "روز پدر", "شب یلدا", "نوروز", "ولنتاین", "عید",
)


def sanitize_caption(text: str) -> str:
    """Remove external destinations so another marketer's tracking link is not reused."""
    value = _URL_PATTERN.sub("[لینک حذف شد؛ لینک اختصاصی حساب خودتان را بسازید]", text or "")
    value = _DOMAIN_PATH_PATTERN.sub("[لینک حذف شد؛ لینک اختصاصی حساب خودتان را بسازید]", value)
    value = re.sub(r"\\s+", " ", value).strip()
    return value[:5000]


def _is_old_or_time_sensitive(posted_at: str | None, now: datetime, urgency: bool, text: str) -> bool:
    if urgency or any(marker.casefold() in (text or "").casefold() for marker in _SEASONAL_MARKERS):
        return True
    if not posted_at:
        return True
    try:
        posted = datetime.fromisoformat(posted_at.replace("Z", "+00:00"))
        if posted.tzinfo is None:
            posted = posted.replace(tzinfo=timezone.utc)
        age_days = (now - posted.astimezone(timezone.utc)).total_seconds() / 86400
        return age_days > 30 or age_days < -1
    except (TypeError, ValueError):
        return True


def build_content_asset_records(
    posts: Iterable[TelegramPost],
    *,
    captured_at: datetime | None = None,
) -> list[dict[str, Any]]:
    """Build safe, searchable catalogue records; never persist signed media URLs."""
    now = captured_at or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("captured_at must be timezone-aware.")
    now = now.astimezone(timezone.utc).replace(microsecond=0)
    captured = now.isoformat()

    records: list[dict[str, Any]] = []
    for post in posts:
        if not post.post_id:
            continue
        candidate = candidate_from_post(post)
        caption = sanitize_caption(post.text)
        has_codes = bool(candidate.product_codes or candidate.campaign_slugs)
        time_sensitive = _is_old_or_time_sensitive(
            post.posted_at, now, candidate.has_urgency_language, post.text
        )
        records.append({
            "channel": "Dayan_video",
            "post_id": str(post.post_id),
            "permalink": post.permalink or f"https://t.me/Dayan_video/{post.post_id}",
            "posted_at": post.posted_at,
            "captured_at": captured,
            "media_type": post.media_type or "unknown",
            "views": post.views,
            "caption_template": caption,
            "product_codes": list(candidate.product_codes),
            "campaign_slugs": list(candidate.campaign_slugs),
            "category": candidate.category,
            "price_mentions": [
                {"amount": item.amount, "currency": item.currency}
                for item in candidate.price_mentions
            ],
            "commission_mentions": [
                {"amount": item.amount, "currency": item.currency}
                for item in candidate.commission_mentions
            ],
            "discount_percentages": list(candidate.discount_percentages),
            "campaign_flags": {
                "has_purchase_call_to_action": candidate.has_purchase_call_to_action,
                "has_urgency_language": candidate.has_urgency_language,
                "time_sensitive_or_old": time_sensitive,
                "product_code_or_campaign_found": has_codes,
                "product_match_status": "unverified",
                "commission_status": "unverified",
                "price_and_stock_check_required": True,
                "personal_referral_link_required": True,
                "sales_attribution_status": "not_available",
                "reuse_status": "review_required",
                "media_file_downloaded": False,
                "media_access_method": "open_original_telegram_post",
            },
        })
    return records
