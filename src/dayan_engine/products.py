"""Normalize public product records returned by Dayan's partner API.

Only fields observed in the live product response are mapped. Commission is
not inferred from price or discount; it remains unknown unless provided by a
separate verified campaign or order source.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import html
import re
from typing import Any, Iterable


def _integer(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        # API amounts are numeric strings or JSON numbers in Toman fields.
        return int(float(str(value).replace(",", "").strip()))
    except (TypeError, ValueError, OverflowError):
        return None


@dataclass(frozen=True)
class ProductRecord:
    product_id: str
    title: str | None
    brand: str | None
    category: str | None
    price_toman: int | None
    discount_price_toman: int | None
    discount_percent: int | None
    discount_expiration: str | None
    min_count: int | None
    max_count: int | None
    url_title: str | None
    full_url_title: str | None

    @property
    def has_discount(self) -> bool:
        return bool(
            self.discount_price_toman is not None
            and self.discount_price_toman > 0
            and (
                self.price_toman is None
                or self.discount_price_toman < self.price_toman
            )
        )

    @property
    def commission_toman(self) -> None:
        """Commission is deliberately unknown in the observed product schema."""
        return None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def normalize_product(item: dict[str, Any]) -> ProductRecord | None:
    product_id = item.get("id") or item.get("productId") or item.get("product_id")
    if product_id is None or not str(product_id).strip():
        return None

    discount_percent = _integer(item.get("discountPercent"))
    if discount_percent is not None and not 0 <= discount_percent <= 100:
        discount_percent = None

    return ProductRecord(
        product_id=str(product_id),
        title=str(item["title"]) if item.get("title") is not None else None,
        brand=str(item["brandTitle"]) if item.get("brandTitle") is not None else None,
        category=str(item["categoryTitle"]) if item.get("categoryTitle") is not None else None,
        price_toman=_integer(item.get("priceToman") or item.get("priceTomanTemp")),
        discount_price_toman=_integer(
            item.get("discountPriceToman") or item.get("discountPriceTomanTemp")
        ),
        discount_percent=discount_percent,
        discount_expiration=(
            str(item.get("discountExpirationDate"))
            if item.get("discountExpirationDate") is not None
            else None
        ),
        min_count=_integer(item.get("minCount")),
        max_count=_integer(item.get("maxCount")),
        url_title=str(item["urlTitle"]) if item.get("urlTitle") is not None else None,
        full_url_title=(
            str(item["fullUrlTitle"]) if item.get("fullUrlTitle") is not None else None
        ),
    )


def normalize_products(items: Iterable[Any]) -> list[ProductRecord]:
    normalized: list[ProductRecord] = []
    for item in items:
        if isinstance(item, dict):
            product = normalize_product(item)
            if product is not None:
                normalized.append(product)
    return normalized



def is_likely_product_name(value: Any, *, max_length: int = 85) -> bool:
    """Reject conversational hooks/benefit claims before treating text as a product identity."""
    raw = html.unescape(str(value or "")).strip()
    if not raw or "\n" in raw or "\r" in raw:
        return False

    text = raw.translate(str.maketrans({"ي": "ی", "ك": "ک"}))
    text = re.sub(r"[\u200c\u200e\u200f]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text or len(text) > max(1, int(max_length)):
        return False

    if re.search(r"[؟?]", text) or re.search(r"[!！。]\s*$", text):
        return False
    if re.search(r"(?:^|\s)#|https?://|www\.", text, re.IGNORECASE):
        return False

    if re.search(
        r"(?:^|\s)(?:شما|تو|آیا|چرا|چطور|چگونه|کِی|کجا|همین\s+الان|"
        r"مثل\s+خیلی|like\s+you|you\s+all|are\s+you|do\s+you)(?:\s|$)",
        text,
        re.IGNORECASE,
    ):
        return False

    if re.search(
        r"(?:^|\s)(?:می|نمی)\s*(?:کنید|کنی|کنم|کنیم|کنند|کند|شوید|شوی|شوند|خواهید|دارید)\b"
        r"|(?:سپری\s+می\s+کنید|استفاده\s+می\s+کنید|"
        r"می\s+گذرانید|می\s+کنید|می\s+کنی|می\s+شوید)\s*$",
        text,
    ):
        return False

    if re.search(
        r"(?:^|\s)(?:تمام\s+روز|روز\s+را|از\s+کمردرد|"
        r"خسته\s+شدید|دنبال\s+این\s+هستید)(?:\s|$)",
        text,
    ):
        return False

    return True
