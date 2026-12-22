"""Shared, brand-neutral helpers for Dayan platform upload adapters."""
from __future__ import annotations

import html
import re
import unicodedata


class PublicContentPolicyError(ValueError):
    """Raised when a customer-visible text field violates the publishing policy."""


_PUBLIC_COPY_BLOCK_PATTERNS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"پور\s*سانت(?:ی)?",
        r"کمیسیون|کمسیون|کميسيون",
        r"همکاری\s*(?:در\s*)?فروش",
        r"افیلیت(?:\s*مارکتینگ)?|افلیت(?:\s*مارکتینگ)?",
        r"بازاریابی\s*(?:وابسته|مشارکتی|پورسانتی)",
        r"(?:درصد|سهم)\s*(?:از\s*)?فروش",
        r"حق\s*العمل",
        r"(?:کد|لینک)\s*معرف",
        r"\baffiliate(?:\s+marketing|\s+program|\s+link)?\b",
        r"\bcommissions?\b",
        r"\breferrals?(?:\s+program|\s+link)?\b",
        r"\bpartner[\s-]+program\b",
        r"\brevenue[\s-]*share\b",
    )
)


def _normalize_public_copy(value: object) -> str:
    text = html.unescape(str(value or ""))
    text = unicodedata.normalize("NFKC", text)
    text = text.translate(str.maketrans({
        "ك": "ک",
        "ي": "ی",
        "ى": "ی",
        "ۀ": "ه",
        "ة": "ه",
    }))
    text = re.sub(r"<[^>]*>", " ", text)
    text = re.sub(r"[\u0640\u064b-\u065f\u0670]", "", text)
    text = text.replace("\u200c", " ").replace("\u200d", " ").replace("\ufeff", " ")
    return re.sub(r"\s+", " ", text).strip().casefold()


def assert_public_content_allowed(**fields: object) -> None:
    """Reject restricted language in any text destined for a public surface.

    The exception intentionally reports no matched phrase and never echoes the
    supplied copy, preventing restricted wording from leaking into logs.
    """
    for value in fields.values():
        candidates = value if isinstance(value, (list, tuple, set)) else (value,)
        for candidate in candidates:
            normalized = _normalize_public_copy(candidate)
            if normalized and any(
                pattern.search(normalized)
                for pattern in _PUBLIC_COPY_BLOCK_PATTERNS
            ):
                raise PublicContentPolicyError("public_copy_blocked")


def normalize_brand_display_name(value: object) -> str:
    """Remove unsafe control characters while preserving deliberate caption newlines."""
    text = str(value or "")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
