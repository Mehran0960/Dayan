"""Shared, brand-neutral helpers for Dayan platform upload adapters."""
from __future__ import annotations

import re


def normalize_brand_display_name(value: object) -> str:
    """Collapse whitespace and control characters without relabelling source ownership."""
    text = str(value or "")
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()
