"""Extract conservative product and campaign signals from Dayan captions.

This module does not claim that a product is available or its price/commission
is current. It extracts only explicitly stated information for later matching
against the authenticated partner API.
"""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable

from .telegram import TelegramPost


_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_DIGIT = r"0-9۰-۹٠-٩"


def normalize_digits(value: str) -> str:
    return value.translate(_DIGITS)


@dataclass(frozen=True)
class PriceMention:
    amount: int
    currency: str


@dataclass(frozen=True)
class ContentCandidate:
    post_id: str
    permalink: str | None
    posted_at: str | None
    views: int | None
    media_type: str | None
    product_codes: tuple[str, ...]
    campaign_slugs: tuple[str, ...]
    price_mentions: tuple[PriceMention, ...]
    discount_percentages: tuple[int, ...]
    category: str | None
    has_purchase_call_to_action: bool
    has_urgency_language: bool


_CATEGORY_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("footwear", ("کفش", "نیم بوت", "بوت", "صندل")),
    ("clothing", ("کاپشن", "پافر", "لباس", "هودی", "شلوار", "پیراهن", "کت چرمی")),
    ("electronics", ("پاوربانک", "گجت", "شارژر", "هندزفری", "هدفون", "بلوتوث")),
    ("home", ("خانه", "آشپزخانه", "ظرف", "نظافت", "مبل")),
    ("health", ("فشارسنج", "ماساژور", "سلامتی", "بهداشتی")),
    ("tools", ("آچار", "جعبه ابزار", "دریل", "ابزار")),
)

_CALL_TO_ACTIONS = (
    "ثبت سفارش",
    "سفارش بده",
    "سفارش بدین",
    "مشاهده قیمت",
    "برای خرید",
    "خرید کن",
    "خرید کنید",
)

_URGENCY_MARKERS = (
    "فقط تا پایان",
    "فرصت محدوده",
    "فرصت محدود",
    "تا پایان امروز",
    "همین امروز",
    "قبل از تموم شدن",
    "قبل از تمام شدن",
)


def _unique(values: Iterable[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(value for value in values if value))


def extract_product_codes(text: str) -> tuple[str, ...]:
    """Extract 4–8 digit codes only when explicitly tied to a code label."""
    normalized = normalize_digits(text)
    pattern = re.compile(
        rf"(?:لینک\s*)?کد(?:\s*محصول)?\s*(?:[:：-]\s*)?([{_DIGIT}]{{4,8}})",
        flags=re.IGNORECASE,
    )
    return _unique(match.group(1) for match in pattern.finditer(normalized))


def extract_campaign_slugs(text: str) -> tuple[str, ...]:
    """Extract public campaign list slugs without retaining tracking URLs."""
    normalized = text.replace("\\_", "_")
    pattern = re.compile(r"(?:productsList/)([A-Za-z0-9_-]{3,100})", re.IGNORECASE)
    return _unique(match.group(1) for match in pattern.finditer(normalized))


def extract_price_mentions(text: str) -> tuple[PriceMention, ...]:
    normalized = normalize_digits(text).replace("٬", ",")
    pattern = re.compile(
        rf"(?:(?:قیمت|فقط|تنها)\s*[:：]?\s*)?"
        rf"([{_DIGIT}][{_DIGIT},.\s]{{2,15}})\s*(تومان|تومن|ریال)",
        flags=re.IGNORECASE,
    )
    mentions: list[PriceMention] = []
    for match in pattern.finditer(normalized):
        raw = re.sub(r"[^0-9]", "", match.group(1))
        if not raw:
            continue
        amount = int(raw)
        if amount <= 0:
            continue
        currency = "IRR" if match.group(2) == "ریال" else "TOMAN"
        price = PriceMention(amount=amount, currency=currency)
        if price not in mentions:
            mentions.append(price)
    return tuple(mentions)


def extract_discounts(text: str) -> tuple[int, ...]:
    normalized = normalize_digits(text)
    pattern = re.compile(rf"تخفیف(?:\s+تا)?\s*([{_DIGIT}]{{1,3}})\s*%")
    values = []
    for match in pattern.finditer(normalized):
        percentage = int(match.group(1))
        if 1 <= percentage <= 100:
            values.append(str(percentage))
    return tuple(int(v) for v in _unique(values))


def classify_category(text: str) -> str | None:
    for category, keywords in _CATEGORY_KEYWORDS:
        if any(keyword in text for keyword in keywords):
            return category
    return None


def candidate_from_post(post: TelegramPost) -> ContentCandidate:
    text = post.text or ""
    return ContentCandidate(
        post_id=post.post_id or "",
        permalink=post.permalink,
        posted_at=post.posted_at,
        views=post.views,
        media_type=post.media_type,
        product_codes=extract_product_codes(text),
        campaign_slugs=extract_campaign_slugs(text),
        price_mentions=extract_price_mentions(text),
        discount_percentages=extract_discounts(text),
        category=classify_category(text),
        has_purchase_call_to_action=any(marker in text for marker in _CALL_TO_ACTIONS),
        has_urgency_language=any(marker in text for marker in _URGENCY_MARKERS),
    )


def build_candidates(posts: Iterable[TelegramPost]) -> list[ContentCandidate]:
    return [candidate_from_post(post) for post in posts if post.post_id]
