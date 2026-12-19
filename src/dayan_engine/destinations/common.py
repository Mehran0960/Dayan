"""Shared, brand-neutral helpers for Dayan platform upload adapters."""
from __future__ import annotations

import re


def normalize_brand_display_name(value: object) -> str:
    """Remove unsafe control characters while preserving deliberate caption newlines."""
    text = str(value or "")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
