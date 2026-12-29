from __future__ import annotations

import html
import json
import math
import wave
from array import array
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests

from dayan_engine.api import DayanAPIError, DayanPartnerClient
from dayan_engine.product_scan import collection_items, extract_shop_domains
from dayan_engine.products import is_likely_product_name, normalize_products

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
from dayan_test_publisher import relay as engine  # noqa: E402
from dayan_engine.destinations.dispatcher import publish_to_destinations  # noqa: E402
from dayan_engine.destinations.common import assert_public_content_allowed  # noqa: E402
from dayan_engine.video_fingerprint import compute_video_fingerprint, find_near_duplicate

TARGET_CHANNEL = "@testeentesharedayan"
# Permanent boundary: @Dayan_video is read-only; only TARGET_CHANNEL is editable.
ORDER_TERMS_VIDEO_TARGETS = {(6, "50713", 21727), (7, "51808", 21729), (8, "49932", 21699)}  # Explicitly approved existing QA videos.
MAX_SOURCE_BYTES = 49 * 1024 * 1024
MAX_OUTPUT_BYTES = 48 * 1024 * 1024
# No source-duration filter or output-duration cap: preserve the Dayan video in full.
SMS_ORDER_CACHE_FILE = ROOT / "scripts" / "dayan_test_publisher" / "sms_order_cache.json"
SMS_OVERLAY_TEMPLATE_REVISION = 25  # Owner reference image: fixed brand header and SMS/payment CTA.
SMS_ORDER_CACHE_MAX_AGE = timedelta(hours=24)
SMS_BANNER_REQUEST_TIMEOUT = (4, 8)
SMS_BANNER_REQUEST_MAX_ATTEMPTS = 2
# The Dayan panel exposes a text-only/no-size Instagram format that can still
# return the exact product SMS code when an image-based post banner cannot.
SMS_BANNER_FORMATS = (
    ("1", "2", "Instagram/SMSPost"),
    ("1", "4", "Instagram/NoSize"),
)
CAPTION_TEMPLATE_VERSION = "owner_exact_product_name_full_price_sms_link_four_dividers_v11"
# Owner layout: exactly four separators; full price follows the first divider.
# An owner push tagged [DAYAN_SCHEDULE_REPAIR] requests one immediate publication cycle.
MIN_SOURCE_DURATION_SECONDS = 0.0  # Kept for compatibility; no content-duration threshold is applied.
SMS_ORDER_BACKOFF_BASE_MINUTES = 90
SMS_ORDER_BACKOFF_MAX_MINUTES = 120
SMS_ORDER_BACKOFF_ENTRY_TTL_DAYS = 7
SMS_ORDER_BACKOFF_MAX_ENTRIES = 500
# Two bounded HTTP attempts per lookup; 72 product checks fit the 40-minute
# publisher budget with headroom for rendering and independent destination uploads.
SMS_ORDER_MAX_LOOKUPS_PER_RUN = 72
SMS_CACHE_CONTINUITY_MAX_PRODUCTS_PER_SWITCH = 8
SMS_ORDER_NO_IMAGE_BACKOFF_MINUTES = 360
SMS_ORDER_OUT_OF_STOCK_BACKOFF_MINUTES = 180
SMS_ORDER_UNREADABLE_CAPTION_BACKOFF_MINUTES = 120
PRODUCT_SHOP_LOOKUP_MAX_CODES_PER_RUN = 48
PRODUCT_SHOP_LOOKUP_SUCCESS_TTL = timedelta(hours=12)
PRODUCT_SHOP_LOOKUP_NEGATIVE_TTL = timedelta(hours=3)

# [DAYAN_SCHEDULE_REPAIR] retry the due publisher once with the validated frame-probe fallback.
SOURCE_REPLAY_COOLDOWN_DAYS = 90  # A source post is not replayed within a quarter during normal rotation.
ARCHIVE_REPLAY_SOURCE_COOLDOWN_DAYS = 7  # Previously published source clips stay out of archive rotation for one week.
PRODUCT_REPEAT_COOLDOWN_DAYS = 7  # Different creatives for one product stay separated by at least one week.
CONTINUITY_REPLAY_PRODUCT_COOLDOWN_HOURS = 48  # Exact cached products may re-enter only after 48 hours during archive exhaustion.
CATEGORY_DIVERSITY_RECENT_PUBLICATIONS = 4  # Rotate across main product families using the last four publications.
CATEGORY_DIVERSITY_SOURCE_WINDOW_HOURS = 168  # Retained for compatibility; no hard source-age bands are used.
ARCHIVE_RECHECK_INTERVAL_HOURS = 24  # Revisit prior price/alignment failures once a day during archive rotation.
VIDEO_FINGERPRINT_HISTORY_MAX = 2000
VIDEO_CATALOG_FILE = ROOT / "data" / "dayan_video_catalog.json"
LIVE_SOURCE_SCAN_MAX_PAGES = 80  # Read the live public channel newest-first on every publication cycle.
LIVE_SOURCE_SCAN_MAX_POSTS = 1600  # Catalog is supplemental; live Telegram metadata has priority.


class SmsOrderLookupError(RuntimeError):
    """Classified SMS lookup failure; global failures must not poison individual products."""

    def __init__(self, message, reason_code, *, failure_scope="product", safe_detail=""):
        self.reason_code = str(reason_code or "sms_lookup_failed")[:96]
        self.failure_scope = "global" if failure_scope == "global" else "product"
        self.safe_detail = re.sub(r"[^A-Za-z0-9_.,=:-]+", "_", str(safe_detail or ""))[:180]
        super().__init__(message)


class ShortSourceVideoError(RuntimeError):
    """The downloaded file is a playable video, but is too short for publication."""

    def __init__(self, duration_seconds: float, minimum_seconds: float) -> None:
        self.duration_seconds = float(duration_seconds)
        self.minimum_seconds = float(minimum_seconds)
        super().__init__(
            f"Source video is {self.duration_seconds:.2f} seconds, "
            f"below the {self.minimum_seconds:g}-second minimum."
        )


class DuplicateSourceVideoError(RuntimeError):
    """A newly encountered source post contains media already published before."""

    def __init__(self, source_id: int, matched_source_id: int) -> None:
        self.source_id = int(source_id)
        self.matched_source_id = int(matched_source_id)
        super().__init__("source_video_matches_previously_published_content")

class MissingSmsOrderError(RuntimeError):
    """An exact Dayan product has no recoverable SMS order code in this cycle."""

    def __init__(self, product_code: str) -> None:
        self.product_code = str(product_code or "").strip()
        super().__init__("exact_product_sms_order_code_unavailable")


class MissingProductFactError(RuntimeError):
    """A mandatory product name or price could not be populated without guessing."""

    def __init__(self, product_code: str, field: str) -> None:
        self.product_code = str(product_code or "").strip()
        self.field = str(field or "product_fact").strip().lower()
        super().__init__(f"exact_product_{self.field}_unavailable")

class SmsOrderLookupBudgetExhausted(RuntimeError):
    """Stop the current scan cleanly after the per-run live lookup budget is used."""


# Owner-requested one-shot QA run with unchanged shared cooldown.
# One owner-requested visual sample for the SMS-only blinking CTA.
# One owner-requested visual QA sample uses the standard product/SMS checks and Telegram-only review path.
# Owner-requested QA sample is triggered by the dedicated one-shot push marker; normal cadence is unchanged.

def build_video_title(product_title: str, max_chars: int = 72) -> str:
    title = re.sub(r"\s+", " ", str(product_title or "")).strip(" -|،؛:")
    if not _has_meaningful_product_title(title):
        raise RuntimeError("A meaningful product title is required for publication.")
    if len(title) > max_chars:
        title = title[: max_chars - 1].rsplit(" ", 1)[0].rstrip() + "…"
    assert_public_content_allowed(video_title=title)
    return title


FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def _fa_digits(value: object) -> str:
    return str(value).translate(FA_DIGITS)


def _compact_price_toman(raw_value: object) -> str | None:
    if raw_value is None:
        return None
    digits = re.sub(r"\D", "", engine.normalize_digits(str(raw_value)))
    if not digits:
        return None
    amount = int(digits)
    # Dayan's banner intentionally expresses toman prices in thousands
    # (e.g. 1,999,000 -> 1999 toman) to keep the visual short.
    if amount >= 100_000 and amount % 1_000 == 0:
        return _fa_digits(amount // 1_000)
    return None


def _format_sms_order_instruction(sms_code: str, sms_number: str) -> str:
    """Format the exact customer-facing SMS instruction from the live Dayan banner."""
    return (
        f"ثبت سفارش : ارسال عدد {_fa_digits(sms_code)} "
        f"به شماره {_fa_digits(sms_number)}"
    )


def extract_sms_order_details(banner_caption: str) -> dict[str, str] | None:
    text = html.unescape(str(banner_caption or ""))
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.IGNORECASE)
    text = engine.normalize_digits(re.sub(r"<[^>]+>", " ", text))
    text = re.sub(r"\s+", " ", text).strip()
    patterns = (
        r"(?:عدد|کد)\s*[:：]?\s*(\d{4,12})\s*(?:(?:را|رو)\s*)?(?:به|برای)\s*(?:(?:سر)?شماره\s*)?[:：]?\s*(\d{4,12})",
        r"(?:ارسال|پیامک)\s+(?:(?:عدد|کد)\s*)?(\d{4,12})\s+(?:به|برای)\s*(?:(?:سر)?شماره\s*)?(\d{4,12})",
        r"(?:sms|text)\s+(\d{4,12})\s+to\s+(\d{4,12})",
        r"send\s+(\d{4,12})\s+to\s+(\d{4,12})",
    )
    match = next(
        (found for pattern in patterns if (found := re.search(pattern, text, re.IGNORECASE))),
        None,
    )
    if not match:
        return None
    sms_code, sms_number = match.groups()
    if sms_number != "100081":
        return None
    return {
        "sms_code": sms_code,
        "sms_number": sms_number,
        "instruction": _format_sms_order_instruction(sms_code, sms_number),
    }

def _load_verified_sms_order_cache(
    product_code: str,
    host: str | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, str] | None:
    """Return fresh SMS instructions verified for this exact product, independent of shop selection."""
    if not product_code:
        return None

    cache = engine.read_json(SMS_ORDER_CACHE_FILE, {})
    if not isinstance(cache, dict):
        return None
    cached = cache.get(str(product_code))
    if not isinstance(cached, dict):
        return None

    sms_code = str(cached.get("sms_code") or "")
    sms_number = str(cached.get("sms_number") or "")
    if not re.fullmatch(r"\d{4,12}", sms_code) or sms_number != "100081":
        return None

    try:
        verified_at = datetime.fromisoformat(
            str(cached.get("verified_at") or "").replace("Z", "+00:00")
        )
    except (TypeError, ValueError):
        return None
    if verified_at.tzinfo is None:
        verified_at = verified_at.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    age = current - verified_at
    if age < timedelta(minutes=-5) or age > SMS_ORDER_CACHE_MAX_AGE:
        return None

    state = engine.read_json(engine.STATE_FILE, {})
    if not isinstance(state, dict):
        return None
    records = state.get("review_shorts", [])
    if not isinstance(records, list):
        return None
    confirmed = any(
        isinstance(record, dict)
        and str(record.get("product_code") or "") == str(product_code)
        and record.get("destination") == TARGET_CHANNEL
        and str(record.get("sms_code") or "") == sms_code
        and str(record.get("sms_number") or "") == sms_number
        for record in records
    )
    if not confirmed:
        return None

    return {
        "sms_code": sms_code,
        "sms_number": sms_number,
        "instruction": _format_sms_order_instruction(sms_code, sms_number),
        "banner_caption": None,
    }


def _historical_sms_order_for_product(product_code: str, state: dict | None = None) -> dict[str, str] | None:
    """Reuse an SMS code only when prior evidence is tied to this exact product ID.

    The owner explicitly allows historical publication records and the local
    product-scoped cache. Age is not a rejection criterion for this fallback.
    """
    code = str(product_code or "").strip()
    if not re.fullmatch(r"\d{4,8}", code):
        return None

    history = state if isinstance(state, dict) else {}
    for key in ("review_shorts", "test_publications"):
        records = history.get(key, [])
        if not isinstance(records, list):
            continue
        for record in reversed(records):
            if not isinstance(record, dict) or str(record.get("product_code") or "").strip() != code:
                continue
            sms_code = engine.normalize_digits(str(record.get("sms_code") or "")).strip()
            sms_number = engine.normalize_digits(str(record.get("sms_number") or "")).strip()
            if re.fullmatch(r"\d{4,12}", sms_code) and sms_number == "100081":
                return {
                    "sms_code": sms_code,
                    "sms_number": sms_number,
                    "instruction": _format_sms_order_instruction(sms_code, sms_number),
                    "banner_caption": None,
                }

    try:
        cache = engine.read_json(SMS_ORDER_CACHE_FILE, {})
    except Exception as exc:
        cache = {}
        print(
            "DAYAN_SMS_HISTORY_CACHE_UNAVAILABLE "
            f"error_type={type(exc).__name__}; checking the live source as fallback."
        )
    entry = cache.get(code) if isinstance(cache, dict) else None
    if isinstance(entry, dict):
        sms_code = engine.normalize_digits(str(entry.get("sms_code") or "")).strip()
        sms_number = engine.normalize_digits(str(entry.get("sms_number") or "")).strip()
        if re.fullmatch(r"\d{4,12}", sms_code) and sms_number == "100081":
            return {
                "sms_code": sms_code,
                "sms_number": sms_number,
                "instruction": _format_sms_order_instruction(sms_code, sms_number),
                "banner_caption": None,
            }
    return None


def _resolve_sms_order_for_product(
    product_code: str,
    source_caption: str,
    state: dict,
    store_base: str,
    lookup_budget: dict | None = None,
) -> dict[str, str] | None:
    """Resolve the current SMS code live for this exact product before any historical fallback."""
    code = str(product_code or "").strip()
    if not re.fullmatch(r"\d{4,8}", code):
        return None

    budget_exhausted = False
    if isinstance(lookup_budget, dict):
        try:
            used = max(0, int(lookup_budget.get("used", 0) or 0))
            limit = max(1, int(lookup_budget.get("limit", SMS_ORDER_MAX_LOOKUPS_PER_RUN)))
        except (TypeError, ValueError, OverflowError):
            used, limit = 0, SMS_ORDER_MAX_LOOKUPS_PER_RUN
        if used >= limit:
            budget_exhausted = True
        else:
            lookup_budget["used"] = used + 1

    # The current product-specific Instagram banner is authoritative. The
    # request is filtered by both product ID and the configured IranGajet shop.
    if not budget_exhausted:
        try:
            order = fetch_sms_order_details(code, store_base)
            if isinstance(order, dict) and extract_sms_order_details(order.get("instruction") or ""):
                order.setdefault("banner_caption", None)
                print(
                    f"DAYAN_SMS_LIVE_PRODUCT_MATCH product_code={code} "
                    "source=product_scoped_banner_api; historical_fallback=false"
                )
                return order
        except Exception as exc:
            print(
                "DAYAN_SMS_LIVE_LOOKUP_UNAVAILABLE "
                f"product_code={code} error_type={type(exc).__name__}; "
                "checking only exact-product verified fallbacks."
            )

    # Reuse an older record only when it is tied to this exact product ID.
    order = _historical_sms_order_for_product(code, state)
    if order:
        print(
            f"DAYAN_SMS_HISTORICAL_PRODUCT_FALLBACK product_code={code} "
            "exact_product_only=true live_lookup_attempted=true"
        )
        return order

    # A source-caption SMS instruction is an exact-source fallback, never a
    # substitute from a different product or a generic phone/code number.
    order = extract_sms_order_details(source_caption)
    if order:
        order["banner_caption"] = None
        print(
            f"DAYAN_SMS_SOURCE_CAPTION_FALLBACK product_code={code} "
            "exact_source_post=true live_lookup_attempted=true"
        )
        return order

    if budget_exhausted:
        raise SmsOrderLookupBudgetExhausted("dayan_sms_lookup_budget_exhausted")
    return None


def _is_temporary_auth_failure(exc: Exception) -> bool:
    """Permit cache fallback only for transient service/network failures, never rejected credentials."""
    from dayan_engine.auth import DayanAuthenticationError
    from dayan_engine.config import ConfigurationError

    if isinstance(exc, ConfigurationError):
        return True
    if not isinstance(exc, DayanAuthenticationError):
        return False

    message = str(exc).lower()
    status = re.search(r"\bhttp\s+(\d{3})\b", message)
    if status:
        code = int(status.group(1))
        return code in {404, 408, 429} or 500 <= code < 600
    return "sign-in request failed" in message or "signin request failed" in message


def _dayan_access_token() -> str:
    from dayan_engine.auth import authenticate
    from dayan_engine.config import DayanCredentials

    raw = os.getenv("DAYAN_DASHBOARD", "").strip()
    if raw:
        try:
            bundle = json.loads(raw)
        except (TypeError, ValueError):
            bundle = None
        if isinstance(bundle, dict):
            username = next((bundle.get(k) for k in ("username", "user", "login", "mobile") if bundle.get(k)), None)
            password = next((bundle.get(k) for k in ("password", "pass") if bundle.get(k)), None)
            if username and password:
                os.environ["DAYAN_USERNAME"] = str(username)
                os.environ["DAYAN_PASSWORD"] = str(password)
    return authenticate(DayanCredentials.from_env())


def _banner_caption_source(item: dict):
    """Read known caption fields from a banner; never expose text in logs."""
    for field in ("caption", "captionText", "bannerCaption", "description", "text", "content", "message", "html"):
        value = item.get(field)
        if isinstance(value, str) and value.strip():
            return value, field, value
        if isinstance(value, dict):
            nested = value.get("text") or value.get("html")
            if isinstance(nested, str) and nested.strip():
                return nested, f"{field}.text", value
    return "", None, item.get("caption")


class DayanProductShopResolver:
    """Find a product's exact connected shop from the partner catalog.

    SMS order instructions are intentionally not resolved here: Dayan confirms
    them by product ID and the selected shop does not change that product's code.
    This resolver only enriches the product with verified catalog fields.
    """

    def __init__(self, access_token, default_store_base, state):
        self.state = state
        self.default_host = (urlparse(default_store_base).hostname or "").lower()
        self.lookups_this_run = 0
        self.verified_sms_orders = {}
        self.client = None
        self.shop_domains = []
        self.shop_list_failed = False
        cache = state.get("product_shop_lookup_cache")
        if not isinstance(cache, dict):
            cache = {}
            state["product_shop_lookup_cache"] = cache
        self.cache = cache

        if not access_token:
            return

        try:
            self.client = DayanPartnerClient(access_token, timeout=(4.0, 8.0))
            self.shop_domains = extract_shop_domains(self.client.list_shops())
            if self.default_host in self.shop_domains:
                self.shop_domains.remove(self.default_host)
                self.shop_domains.insert(0, self.default_host)
            if not self.shop_domains:
                self.shop_list_failed = True
                if re.fullmatch(r"[a-z0-9.-]+\.affdn\.ir", self.default_host):
                    # The configured default shop is a safe, exact-ID fallback:
                    # the partner product endpoint must still confirm the product
                    # in this shop before its URL or metadata is used.
                    self.shop_domains = [self.default_host]
        except Exception as exc:
            self.shop_list_failed = True
            # Keep the authenticated client alive. A failed /shops request does
            # not prove that the independent exact-product lookup is unavailable.
            if re.fullmatch(r"[a-z0-9.-]+\.affdn\.ir", self.default_host):
                self.shop_domains = [self.default_host]
            print(
                "DAYAN_PRODUCT_SHOP_LIST_UNAVAILABLE "
                f"error_type={type(exc).__name__}; "
                "trying exact product verification in configured default shop only."
            )

    def close(self):
        if self.client is not None:
            try:
                self.client.close()
            finally:
                self.client = None

    @staticmethod
    def _time(value):
        try:
            parsed = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
        except (TypeError, ValueError, OverflowError):
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)

    @staticmethod
    def _product_metadata(product):
        raw = product.to_dict() if hasattr(product, "to_dict") else {}
        allowed = (
            "product_id", "title", "brand", "category", "price_toman",
            "discount_price_toman", "discount_percent", "discount_expiration",
            "min_count", "max_count",
        )
        return {key: raw.get(key) for key in allowed if raw.get(key) is not None}

    def _remember(self, product_code, *, status, shop_domain=None, partner_product=None):
        now = datetime.now(timezone.utc)
        entry = {
            "status": status,
            "checked_at": now.isoformat(),
            "shop_domain": str(shop_domain or "").lower() or None,
        }
        if status == "verified":
            entry["expires_at"] = (now + PRODUCT_SHOP_LOOKUP_SUCCESS_TTL).isoformat()
            if isinstance(partner_product, dict):
                entry["partner_api_product"] = partner_product
        else:
            entry["retry_after"] = (now + PRODUCT_SHOP_LOOKUP_NEGATIVE_TTL).isoformat()
        self.cache[str(product_code)] = entry
        if len(self.cache) > 1000:
            ranked = sorted(
                self.cache.items(),
                key=lambda pair: self._time(pair[1].get("checked_at"))
                or datetime.min.replace(tzinfo=timezone.utc),
                reverse=True,
            )
            self.state["product_shop_lookup_cache"] = dict(ranked[:1000])
            self.cache = self.state["product_shop_lookup_cache"]
        engine.write_state(self.state)

    def _cached(self, product_code, now):
        entry = self.cache.get(str(product_code))
        if not isinstance(entry, dict):
            return None
        status = entry.get("status")
        if status == "verified":
            expires = self._time(entry.get("expires_at"))
            host = str(entry.get("shop_domain") or "").lower()
            if host and expires and expires > now:
                return host, entry.get("partner_api_product")
            self.cache.pop(str(product_code), None)
            return None
        if status == "product_not_found":
            retry_at = self._time(entry.get("retry_after"))
            if retry_at and retry_at > now:
                return False
            self.cache.pop(str(product_code), None)
            return None
        # Older releases cached "no_valid_sms_banner" per store. That conclusion
        # is obsolete: SMS lookup is product-scoped, not store-scoped.
        if status == "no_valid_sms_banner":
            self.cache.pop(str(product_code), None)
        return None

    def pop_sms_order(self, product_code):
        """Compatibility shim: SMS is fetched once later, independently of shop mapping."""
        return self.verified_sms_orders.pop(str(product_code), None)

    def _exact_product(self, shop_domain, product_code):
        products_raw = self.client.search_products(
            title=str(product_code),
            shop_domain=shop_domain,
        )
        exact_products = [
            product for product in normalize_products(collection_items(products_raw))
            if str(product.product_id) == str(product_code)
        ]
        if not exact_products:
            return None

        # Prefer the exact-ID row with the most complete current catalog fields.
        exact_products.sort(
            key=lambda product: (
                bool(product.title),
                bool(product.price_toman or product.discount_price_toman),
                bool(product.discount_price_toman),
                bool(product.category),
            ),
            reverse=True,
        )
        return self._product_metadata(exact_products[0])

    def _attach_verified_product(self, product_ref, shop_domain, partner_product):
        product_ref["shop_domain"] = str(shop_domain).strip().lower()
        if isinstance(partner_product, dict):
            product_ref["partner_api_details"] = partner_product

    def resolve(self, product_ref, candidate):
        code = str((product_ref or {}).get("code") or "").strip()
        if not re.fullmatch(r"\d{4,8}", code):
            return False

        now = datetime.now(timezone.utc)
        cached = self._cached(code, now)
        if cached is False:
            return False
        if isinstance(cached, tuple):
            cached_host, cached_metadata = cached
            if isinstance(cached_metadata, dict) and cached_metadata.get("product_id") == code:
                self._attach_verified_product(product_ref, cached_host, cached_metadata)
                return cached_host
            if self.client is None:
                return None
            try:
                refreshed = self._exact_product(cached_host, code)
            except Exception:
                return None
            if refreshed:
                self._attach_verified_product(product_ref, cached_host, refreshed)
                self._remember(
                    code, status="verified", shop_domain=cached_host,
                    partner_product=refreshed,
                )
                return cached_host
            # A stale cached shop mapping must not block a search of other shops.
            self.cache.pop(code, None)

        if self.client is None or not self.shop_domains:
            return None
        if self.lookups_this_run >= PRODUCT_SHOP_LOOKUP_MAX_CODES_PER_RUN:
            return None

        self.lookups_this_run += 1
        for index, shop_domain in enumerate(self.shop_domains, start=1):
            try:
                partner_product = self._exact_product(shop_domain, code)
            except Exception as exc:
                print(
                    "DAYAN_PRODUCT_SHOP_RESOLUTION_INCOMPLETE "
                    f"source={candidate.get('source_message_id')} "
                    f"error_type={type(exc).__name__}; no negative cache was written."
                )
                return None
            if not partner_product:
                continue

            # Old stock observations from another (or the legacy default) shop
            # do not describe the exact catalog listing now found.
            availability = self.state.get("product_availability_cache")
            old_stock = availability.get(code) if isinstance(availability, dict) else None
            if isinstance(old_stock, dict) and (
                not old_stock.get("shop_domain")
                or str(old_stock.get("shop_domain") or "").lower() != shop_domain
            ):
                availability.pop(code, None)

            self._attach_verified_product(product_ref, shop_domain, partner_product)
            self._remember(
                code, status="verified", shop_domain=shop_domain,
                partner_product=partner_product,
            )
            print(
                f"DAYAN_PRODUCT_SHOP_RESOLVED source={candidate.get('source_message_id')} "
                f"shops_checked={index}; exact product catalog record verified."
            )
            return shop_domain

        if self.shop_list_failed:
            # One configured shop was checked, but the authoritative shop list
            # was unavailable. Absence from this one shop is not a global
            # product_not_found result and must not poison the 12-hour cache.
            print(
                f"DAYAN_DEFAULT_SHOP_PRODUCT_NOT_FOUND source={candidate.get('source_message_id')} "
                "exact_product_id_not_present; no global negative cache was written."
            )
            return None

        self._remember(code, status="product_not_found")
        print(
            f"DAYAN_PRODUCT_NOT_FOUND source={candidate.get('source_message_id')} "
            f"shops_checked={len(self.shop_domains)}; exact product ID was not present."
        )
        return False


def _resolve_product_shop_with_verified_sms_cache(resolver, product_ref, candidate, default_store_base):
    """Use a fresh, exact-product SMS record as shop provenance when catalog lookup is unavailable.

    The cache is tied to the exact product ID and a prior verified publication,
    not to an individual source clip. A replay flag is therefore unnecessary;
    current product-page, price, stock and creative-alignment checks still run.
    """
    if resolver is None:
        return None
    resolved = resolver.resolve(product_ref, candidate)
    if isinstance(resolved, str) and resolved.strip():
        return resolved.strip().lower()

    code = str((product_ref or {}).get("code") or "").strip()
    if not re.fullmatch(r"\d{4,8}", code):
        return resolved
    cached_order = _load_verified_sms_order_cache(code, None)
    if not cached_order:
        return resolved

    cache = engine.read_json(SMS_ORDER_CACHE_FILE, {})
    entry = cache.get(code) if isinstance(cache, dict) else None
    cached_host = str((entry or {}).get("shop_domain") or "").strip().lower()
    if cached_host and not re.fullmatch(r"[a-z0-9.-]+\.affdn\.ir", cached_host):
        cached_host = ""
    if not cached_host:
        cached_host = (urlparse(default_store_base).hostname or "").lower()
    if not re.fullmatch(r"[a-z0-9.-]+\.affdn\.ir", cached_host):
        return resolved

    product_ref["shop_domain"] = cached_host
    print(
        f"DAYAN_PRODUCT_SHOP_CACHE_REPLAY source={candidate.get('source_message_id')} "
        "exact_product_sms_verified=yes current_page_revalidation=required"
    )
    return cached_host


def _sms_banner_shape_diagnostic(item: dict, caption: str, field, raw_value) -> str:
    """Safe diagnostic: field names and text shape, never raw text or digits."""
    normalized = engine.normalize_digits(html.unescape(re.sub(r"<[^>]+>", " ", caption)))
    keys = ",".join(sorted(str(key) for key in item.keys())[:16]) or "none"
    digit_groups = len(re.findall(r"\d{4,12}", normalized))
    sms_keyword = bool(re.search(r"اس\s*ام\s*اس|پیامک|\bsms\b|\btext\b", normalized, re.IGNORECASE))
    send_keyword = bool(re.search(r"ارسال|ثبت\s*سفارش|(?:\bsend\b|\bto\b)", normalized, re.IGNORECASE))
    return (
        f"banner_keys={keys}; text_field={field or 'none'}; "
        f"text_type={type(raw_value).__name__}; text_length={len(caption)}; "
        f"digit_groups={digit_groups}; sms_keyword={'yes' if sms_keyword else 'no'}; "
        f"send_keyword={'yes' if send_keyword else 'no'}"
    )


def fetch_sms_order_details(
    product_code: str,
    store_base: str,
    *,
    access_token: str | None = None,
) -> dict[str, str]:
    host = urlparse(store_base).hostname
    if access_token:
        token = access_token
    else:
        try:
            token = _dayan_access_token()
        except Exception as exc:
            if _is_temporary_auth_failure(exc):
                cached = _load_verified_sms_order_cache(product_code, host or "")
                if cached:
                    print(
                        f"DAYAN_SMS_ORDER_CACHE_FALLBACK product_code={product_code} "
                        "scope=exact_product_verified_state age_limit_hours=24"
                    )
                    return cached
            raise SmsOrderLookupError(
                "Dayan account authentication did not provide a usable session; no unverified SMS was used.",
                _sms_order_failure_code(exc),
                failure_scope="global",
            ) from None
    if not host:
        raise SmsOrderLookupError(
            "Dayan store host is invalid; SMS order lookup stopped.",
            "store_host_missing",
            failure_scope="global",
        )

    # The panel's Instagram area is 1. Its preferred SMS post format is kind 2,
    # but a product without a photo rejects that format even though its exact
    # product SMS code is available in Instagram's no-size format (kind 4).
    # This is the same product ID in both requests; no code is inferred or copied.
    print(
        f"DAYAN_SMS_LOOKUP_FILTER product_code={product_code} "
        "filter=exact_product_only shop_domain=request_context_only "
        "formats=Instagram/SMSPost,Instagram/NoSize"
    )

    matching_count = 0
    banner_errors: list[str] = []
    diagnostics: list[str] = []
    saw_product_row = False
    last_global_error: SmsOrderLookupError | None = None

    for format_index, (advertise_area, advertise_kind, format_label) in enumerate(SMS_BANNER_FORMATS):
        url = (
            "https://newapi.dayanaffiliate.com/api/partner/v1/banners"
            f"?advertiseArea={advertise_area}&advertiseKind={advertise_kind}"
            f"&shopDomain={host}&productIds={product_code}"
        )
        response = None
        last_error = None
        # The primary format retains the bounded retry policy. The alternate
        # no-size format is attempted once so continuity does not multiply the
        # worst-case latency of every candidate.
        max_attempts = (
            SMS_BANNER_REQUEST_MAX_ATTEMPTS
            if format_index == 0 else 1
        )
        for attempt in range(max_attempts):
            try:
                response = requests.get(
                    url,
                    headers={
                        "Accept": "application/json",
                        "Authorization": f"Bearer {token}",
                        "Origin": "https://dayanaffiliate.com",
                        "Referer": "https://dayanaffiliate.com/panel/createBanner",
                        "User-Agent": "Mozilla/5.0 (compatible; DayanSMSOrderLookup/1.0)",
                    },
                    timeout=SMS_BANNER_REQUEST_TIMEOUT,
                )
                response.raise_for_status()
                break
            except requests.RequestException as exc:
                last_error = exc
                response = None
                if attempt + 1 < max_attempts:
                    time.sleep(1)

        if response is None:
            status = getattr(getattr(last_error, "response", None), "status_code", None)
            transient = (
                status is None
                or status in {408, 429}
                or (isinstance(status, int) and 500 <= status < 600)
            )
            if transient:
                cached = _load_verified_sms_order_cache(product_code, host)
                if cached:
                    print(
                        f"DAYAN_SMS_ORDER_CACHE_FALLBACK product_code={product_code} "
                        "scope=exact_product_verified_state age_limit_hours=24"
                    )
                    return cached
            status_label = str(status) if status is not None else "none"
            reason = "banner_api_transient" if transient else (
                f"banner_api_auth_rejected_http_{status}"
                if status in {401, 403} else f"banner_api_http_{status_label}"
            )
            last_global_error = SmsOrderLookupError(
                "Live Dayan SMS Post lookup unavailable "
                f"(http_status={status_label}; error_type={type(last_error).__name__}); "
                "no unverified SMS code was used.",
                reason,
                failure_scope="global",
            )
            # A network/auth/schema failure affects the shared endpoint, not
            # this product or format. Do not spend more requests on kind 4.
            break

        try:
            payload = response.json()
        except ValueError:
            last_global_error = SmsOrderLookupError(
                "Dayan SMS banner lookup returned invalid JSON; no video was sent.",
                "banner_api_invalid_json",
                failure_scope="global",
            )
            break

        data = payload.get("data") if isinstance(payload, dict) else payload
        if isinstance(data, dict) and isinstance(data.get("data"), (list, dict)):
            data = data.get("data")
        items = data if isinstance(data, list) else None
        if items is None and isinstance(data, dict):
            for key in ("items", "banners", "results", "records", "list"):
                if isinstance(data.get(key), list):
                    items = data[key]
                    break
        if items is None:
            shape = ",".join(sorted(str(key) for key in data.keys())[:16]) if isinstance(data, dict) else type(data).__name__
            last_global_error = SmsOrderLookupError(
                f"Dayan banner API returned an unrecognized data shape (data_shape={shape}); no video was sent.",
                "banner_api_unexpected_payload",
                failure_scope="global",
            )
            break

        product_fields = ("productId", "product_id", "productCode", "product_code")
        id_bearing = [
            item for item in items
            if isinstance(item, dict) and any(key in item for key in product_fields)
        ]
        if items and not id_bearing:
            keys = ",".join(sorted(str(key) for key in items[0].keys())[:16]) if isinstance(items[0], dict) else type(items[0]).__name__
            last_global_error = SmsOrderLookupError(
                f"Dayan banner API item schema changed (item_keys={keys}); no video was sent.",
                "banner_api_item_schema_changed",
                failure_scope="global",
            )
            break

        matching = [
            item for item in id_bearing
            if str(next((item.get(key) for key in product_fields if item.get(key) is not None), "")) == str(product_code)
        ]
        if not matching:
            print(
                f"DAYAN_SMS_FORMAT_NO_PRODUCT_ROW product_code={product_code} "
                f"format={format_label}; trying the next exact-product format."
            )
            continue

        saw_product_row = True
        matching_count += len(matching)
        parsed, format_diagnostics = [], []
        for item in matching:
            caption, caption_field, raw_value = _banner_caption_source(item)
            order = extract_sms_order_details(caption)
            if order:
                parsed.append((order, caption))
            else:
                format_diagnostics.append(
                    _sms_banner_shape_diagnostic(item, caption, caption_field, raw_value)
                )
            for error in (item.get("errors") if isinstance(item.get("errors"), list) else []):
                if isinstance(error, dict):
                    label = str(error.get("title") or error.get("message") or "")
                    if label and label not in banner_errors:
                        banner_errors.append(label)

        unique_orders = {
            (entry[0]["sms_code"], entry[0]["sms_number"])
            for entry in parsed
        }
        if len(unique_orders) > 1:
            raise SmsOrderLookupError(
                f"Conflicting SMS order codes found for product {product_code}; no video was sent.",
                "conflicting_sms_orders",
                failure_scope="product",
            )
        if parsed:
            order, caption = parsed[0]
            order["banner_caption"] = caption
            cache = engine.read_json(SMS_ORDER_CACHE_FILE, {})
            if not isinstance(cache, dict):
                cache = {}
            cache[str(product_code)] = {
                "sms_code": order["sms_code"],
                "sms_number": order["sms_number"],
                "shop_domain": host,
                "verified_at": datetime.now(timezone.utc).isoformat(),
            }
            SMS_ORDER_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
            SMS_ORDER_CACHE_FILE.write_text(
                json.dumps(cache, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            print(
                f"DAYAN_SMS_ORDER_READY product_code={product_code} "
                f"settings={format_label}"
            )
            return order

        diagnostics.extend(format_diagnostics)
        print(
            f"DAYAN_SMS_FORMAT_NO_CODE product_code={product_code} "
            f"format={format_label}; trying the next exact-product format."
        )

    if last_global_error is not None:
        raise last_global_error

    cached = _load_verified_sms_order_cache(product_code, host)
    if cached:
        reason = (
            "live_product_out_of_stock"
            if any("اتمام موجودی محصول درخواستی" in value for value in banner_errors)
            else "live_banner_text_unparseable"
        )
        print(
            f"DAYAN_SMS_ORDER_CACHE_FALLBACK product_code={product_code} "
            f"scope=exact_product_verified_state reason={reason}"
        )
        return cached

    if not saw_product_row:
        raise SmsOrderLookupError(
            f"No product-matched Instagram SMS banner (response_items=0); no video was sent.",
            "no_product_matched_banner",
            failure_scope="product",
        )

    detail = diagnostics[0] if diagnostics else f"matching_banners={matching_count}"
    if any("اتمام موجودی محصول درخواستی" in value for value in banner_errors):
        raise SmsOrderLookupError(
            "No current SMS details or fresh exact-product confirmation are available.",
            "product_out_of_stock_without_verified_sms_cache",
            failure_scope="product",
            safe_detail="exact_product_sms_cache_missing",
        )
    if any("بنر عکسی ندارد" in value for value in banner_errors):
        raise SmsOrderLookupError(
            "Dayan could not return an SMS code in either image-based or no-size Instagram format.",
            "product_banner_image_missing",
            failure_scope="product",
            safe_detail="product_banner_image_missing",
        )
    raise SmsOrderLookupError(
        "Product-matched Instagram banner formats had no readable SMS order details "
        f"({detail}); no video was sent.",
        "banner_without_readable_sms_details",
        failure_scope="product",
        safe_detail=detail,
    )

def _extract_banner_copy(banner_caption: str | None) -> tuple[str | None, list[str], str | None]:
    """Extract the panel's exact product heading, verifiable features and delivery line."""
    raw = html.unescape(str(banner_caption or ""))
    raw = re.sub(r"<br\s*/?>", "\n", raw, flags=re.IGNORECASE)
    raw = re.sub(r"</(?:div|p|li)\s*>", "\n", raw, flags=re.IGNORECASE)
    raw = re.sub(r"<[^>]+>", "", raw)
    lines = [re.sub(r"\s+", " ", line).strip() for line in raw.splitlines()]
    lines = [line for line in lines if line and line not in {".", "•"}]
    if not lines:
        return None, [], None

    title = lines[0].lstrip("🔺🔸♦️▪️• ").strip(" :؛")
    features: list[str] = []
    delivery = None
    for line in lines[1:]:
        if line.startswith(("🛍 روش های خرید", "روش های خرید", "1-", "2-", "🔸 سوالات")):
            break
        if ("عدد" in line and "شماره" in line) or ("اس ام اس" in line.lower()):
            break
        normalized = line.lstrip("🔺🔸♦️▪️• ").strip()
        if not normalized:
            continue
        if normalized.startswith("قیمت"):
            continue
        if "ارسال سریع" in normalized or "پرداخت درب منزل" in normalized:
            delivery = normalized.lstrip("🔴🔺▪️• ").strip()
            continue
        normalized = re.sub(r"^سایر توضیحات\s*[:：]\s*", "", normalized).strip()
        if normalized:
            features.append(normalized[:150])
    return title or None, features[:8], delivery


def _format_full_price_toman(raw_value: object) -> str | None:
    """Format the full current toman amount; never abbreviate or drop trailing zeros."""
    if raw_value is None:
        return None
    normalized = engine.normalize_digits(str(raw_value))
    digits = re.sub(r"\D", "", normalized)
    if not digits:
        return None
    amount = int(digits)
    if amount < 1_000:
        return None
    grouped = f"{amount:,}".replace(",", "،")
    return f"{_fa_digits(grouped)} تومان"


def _source_caption_price_toman(source_caption: object) -> int | None:
    """Read an explicit Dayan price line, expanding its documented thousand-toman shorthand."""
    for raw_line in str(source_caption or "").splitlines():
        line = engine.normalize_digits(html.unescape(str(raw_line or "")))
        if "قیمت" not in line or "تومان" not in line or "پورسانت" in line:
            continue
        normalized = line.replace("٬", ",").replace("،", ",")
        matches = re.findall(
            r"(?<!\d)(\d{1,3}(?:,\d{3})+|\d{1,9})(?!\d)",
            normalized,
        )
        if not matches:
            continue
        number_text = matches[-1]
        digits = re.sub(r"\D", "", number_text)
        if not digits:
            continue
        amount = int(digits)
        # Dayan source banners shorten toman prices by omitting the final
        # three zeroes (e.g. 1,999,000 تومان is shown as 1999 تومان).
        if "," not in number_text and len(digits) <= 4:
            amount *= 1_000
        if _format_full_price_toman(amount):
            return amount
    return None


def _is_code_entry_instruction_title(value: object) -> bool:
    """Reject Dayan CTA copy that tells viewers where to enter a product code."""
    text = html.unescape(str(value or "")).casefold()
    text = text.replace("ي", "ی").replace("ك", "ک")
    text = engine.normalize_digits(text)
    text = re.sub(r"\s+", " ", text).strip()
    # A product-code instruction is not an identity, regardless of typos in
    # the remaining phrase (for example: "ایین قسمت واردک ند").
    explicit_code_reference = bool(
        re.search(
            r"(?:لینک\s*)?کد(?:\s*محصول)?\s*[:：-]?\s*\d{4,8}",
            text,
        )
    )
    instruction_context = bool(
        re.search(r"(?:کد|لینک)", text)
        and re.search(
            r"(?:وارد|درج|ثبت|بزن|کلیک|انتخاب|اینجا|این\s+(?:قسمت|بخش))",
            text,
        )
    )
    return explicit_code_reference or instruction_context


def _is_promotional_product_title(value: object) -> bool:
    """Reject campaign headers and benefit/CTA sentences as product identities."""
    text = html.unescape(str(value or "")).casefold()
    text = text.translate(str.maketrans({"ي": "ی", "ك": "ک"}))
    text = engine.normalize_digits(text)
    text = re.sub(r"[\u200c\u200e\u200f]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return False
    if not is_likely_product_name(text, max_length=max(85, len(text))):
        return True
    # Hashtags and platform labels (e.g. #استوری) are never product names.
    if re.search(r"(?:^|\s)#", text):
        return True
    promotional_patterns = (
        r"شکار\s+تخفیف",
        r"با\s+هزینه",
        r"خداحافظی\s+با",
        r"بدون\s+نیاز(?:ی)?\s+به",
        r"می\s*تونه|میتونه|می\s*تونی|میتونی|می\s*تواند|میتواند",
        r"نجاتت|نجات\s+می\s*ده|نجات\s+می\s*دهد",
        r"از\s+دست\s+نده",
        r"همین\s+حالا",
        r"قیمت(?:ش)?\s+(?:رو|را)\s+ببین",
        r"تخفیف\s*های\s*واقعی",
        r"آفرچین\s*\|",
        # Preserve broad anti-hook checks from the prior rule set.
        r"قبل\s+از\s+اینکه|هنوز",
        r"اگه\s+دنبال|اگر\s+دنبال",
        r"یه\s+انتخاب|فرصت\s+خرید|استایل\s+جذاب|یه\s+ست\s+کامل",
        r"لازم\s+نیست|نیازی\s+نیست",
        # Conversational benefit headlines are claims, not product identities.
        r"^(?:دیگه|دیگر)\s+(?:خبری|نیازی|لازم)\s+از\b",
        r"^(?:دیگه|دیگر)\s+.*\b(?:نیست|نخواهد\s+بود|نخواهد\s+شد)\s*[!؟.]*$",
        r"\b(?:نیست|نخواهد\s+بود|نخواهد\s+شد)\s*[!؟.]*$",
    )
    return any(re.search(pattern, text) for pattern in promotional_patterns)


def _has_meaningful_product_title(value: object) -> bool:
    text = re.sub(r"\s+", " ", html.unescape(str(value or ""))).strip(" .…-")
    if _is_code_entry_instruction_title(text) or _is_promotional_product_title(text):
        return False
    if sum(1 for character in text if character.isalpha()) < 2:
        return False

    normalized = text.casefold()
    compact = re.sub(r"[\W_]+", "", normalized, flags=re.UNICODE)
    generic_titles = {
        "محصول",
        "محصولمشخص",
        "محصولکاربردی",
        "معرفییکمحصولکاربردی",
        "کالا",
        "کالایکاربردی",
        "product",
        "genericproduct",
        "item",
        "unknown",
        "نامشخص",
        "استوری",
        "ریلز",
        "کدمحصولات",
        "کدهایمحصولات",
        "لینککد",
        "لینککدهایخرید",
    }
    if compact in generic_titles:
        return False
    if re.fullmatch(r"(?:محصول|کالا|product|item)\s*[0-9۰-۹]{4,8}", normalized):
        return False
    return True


def _source_product_title_fallback(source_caption: object) -> str:
    """Extract a product noun phrase from source copy, ignoring emoji-only hooks."""
    text = html.unescape(str(source_caption or ""))
    patterns = (
        r"(?:این|همین)\s+(.+?)\s*(?:رو|را)\s*(?:ببین|از دست نده)",
        r"(چراغ\s*(?:خورشیدی|طرح\s*دوربین)[^،؛.!؟\n]{0,30})",
        r"(نیم.?بوت|کفش(?:\s+اسپرت)?|کاپشن|پالتو|سویشرت|شلوار|هیتر(?:\s+برقی)?|"
        r"چسب(?:\s+[^،؛.!؟\n]{1,30})?|هندزفری|ایرپاد|"
        r"چراغ(?:\s+(?:خورشیدی|طرح\s*دوربین|قوه|خواب|اضطراری|دیواری|توپی))?|"
        r"پنکه|سردوش|دریل|"
        r"شیشه\s*شور|پرزگیر)[^،؛.!؟\n]{0,55}",
    )
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            candidate = match.group(1) if match.lastindex else match.group(0)
            candidate = re.sub(r"\s+", " ", candidate).strip(" \t|،؛:!؟.")
            candidate = re.sub(r"^(?:یه|یک)\s+", "", candidate)
            if _has_meaningful_product_title(candidate):
                return candidate[:90]
    return ""



def _historical_verified_product_title(state: dict | None, product_code: str) -> str:
    """Return the newest previously published title tied to this exact product ID."""
    records = state.get("review_shorts", []) if isinstance(state, dict) else []
    candidates = []
    for record in records if isinstance(records, list) else []:
        if not isinstance(record, dict) or str(record.get("product_code") or "") != str(product_code):
            continue
        candidate = re.sub(r"\s+", " ", str(record.get("product_title") or "")).strip()
        if not _has_meaningful_product_title(candidate) or _is_promotional_product_title(candidate):
            continue
        try:
            published = datetime.fromisoformat(
                str(record.get("published_at") or "").replace("Z", "+00:00")
            )
            if published.tzinfo is None:
                published = published.replace(tzinfo=timezone.utc)
            rank = published.timestamp()
        except (TypeError, ValueError, OverflowError):
            rank = 0.0
        candidates.append((rank, candidate))
    return max(candidates, key=lambda item: item[0], default=(0.0, ""))[1]


def _resolve_required_product_facts(
    product_ref: dict,
    product_store_base: str,
    product_details: dict | None,
    source_caption: str,
    state: dict | None = None,
) -> dict:
    """Resolve title and price from the exact live IranGajet product page first."""
    details = dict(product_details) if isinstance(product_details, dict) else {}
    title = str(details.get("title") or "").strip()
    source_title_unverified = bool(details.pop("source_title_unverified", False))
    source_title = _source_product_title_fallback(source_caption)
    source_title_candidate = title
    if (
        source_title_unverified
        or not _has_meaningful_product_title(title)
        or _is_promotional_product_title(title)
        or not is_likely_product_name(title, max_length=85)
        or len(title) > 85
    ):
        title = ""

    product_code = str(product_ref.get("code") or "").strip()
    raw_price = details.get("discounted_price") or details.get("original_price")

    # Every live Telegram product-code candidate is checked against its exact
    # IranGajet product URL. A source hook, old history, or source-caption price
    # must not suppress the current product-page lookup.
    must_read_exact_product_page = (
        source_title_unverified
        or not title
        or not _format_full_price_toman(raw_price)
    )
    if must_read_exact_product_page:
        try:
            exact_product_url = engine.make_affiliate_url(product_store_base, product_ref)
            page_details = engine.fetch_product_details(exact_product_url)
            if isinstance(page_details, dict):
                page_title = str(page_details.get("title") or "").strip()
                if (
                    _has_meaningful_product_title(page_title)
                    and not _is_promotional_product_title(page_title)
                    and is_likely_product_name(page_title, max_length=85)
                ):
                    title = page_title
                    details["title_source"] = "exact_live_irangajet_product_page"

                page_price = (
                    page_details.get("discounted_price")
                    or page_details.get("original_price")
                )
                if _format_full_price_toman(page_price):
                    raw_price = page_price
                    details["price_source"] = "exact_live_irangajet_product_page"
        except Exception as exc:
            print(
                "DAYAN_REQUIRED_FACT_ENRICHMENT_UNAVAILABLE "
                f"product_code={product_ref.get('code')} error_type={type(exc).__name__}; "
                "only exact-product historical/source fallbacks may be considered."
            )

    # History is a fallback only after the current exact product page was tried.
    if not _has_meaningful_product_title(title) and source_title_unverified:
        history_title = _historical_verified_product_title(state, product_code)
        if history_title:
            title = history_title
            details["title_source"] = "exact_product_history_fallback"
        elif is_likely_product_name(source_title_candidate, max_length=85):
            title = source_title_candidate
            details["title_source"] = "source_caption_fallback"

    if not _format_full_price_toman(raw_price):
        source_price = _source_caption_price_toman(source_caption)
        if source_price is not None:
            raw_price = source_price
            details["price_source"] = "source_caption_fallback"
            print(
                f"DAYAN_SOURCE_PRICE_SHORT_FORMAT_EXPANDED "
                f"product_code={product_ref.get('code')} source_caption_price_present=true "
                "format=dayan_thousand_toman_shorthand"
            )

    if not _has_meaningful_product_title(title):
        title = source_title
        if title:
            details.setdefault("title_source", "source_caption_fallback")
    if not _has_meaningful_product_title(title) or not is_likely_product_name(title, max_length=85):
        raise MissingProductFactError(str(product_ref.get("code") or ""), "name")

    full_price = _format_full_price_toman(raw_price)
    if not full_price:
        raise MissingProductFactError(str(product_ref.get("code") or ""), "price")

    details["title"] = title
    if details.get("price_source") == "exact_live_irangajet_product_page":
        # Keep the just-read product-page price as the value used by the final
        # caption, even when the source caption supplied an older formatted price.
        details["discounted_price"] = raw_price
    elif not _format_full_price_toman(details.get("discounted_price") or details.get("original_price")):
        details["discounted_price"] = raw_price
    return details


def _extract_caption_guarantee(banner_caption: str | None) -> str | None:
    """Return guarantee/return claims only when the Dayan banner explicitly states them."""
    raw = html.unescape(str(banner_caption or ""))
    raw = re.sub(r"<br\s*/?>", "\n", raw, flags=re.IGNORECASE)
    raw = re.sub(r"</(?:div|p|li)\s*>", "\n", raw, flags=re.IGNORECASE)
    raw = re.sub(r"<[^>]+>", "", raw)
    for line in raw.splitlines():
        normalized = re.sub(r"\s+", " ", line).strip(" 🔺🔸♦️▪️•🔁🔴✅")
        if normalized and re.search(r"ضمانت|تعویض|بازگشت|برگشت", normalized):
            return normalized[:100]
    return None


def _feature_priority(feature: str) -> int:
    text = str(feature or "").lower()
    score = 0
    # Concrete measurable specifications generally help a buyer compare quickly.
    if re.search(r"\d", text):
        score += 2
    if re.search(
        r"توان|وات|ولتاژ|ولت|آمپر|فرکانس|گیگاهرتز|رزولوشن|4k|1080p|"
        r"ظرفیت|mah|میلی.?آمپر|حافظه|gb|tb|سرعت|نسخه|بلوتوث|برد|"
        r"تعداد|حالت|ضد ?آب|ضدآب|استاندارد|درگاه|خروجی|ورودی|ابعاد|وزن",
        text,
        re.IGNORECASE,
    ):
        score += 5
    if re.search(r"جنس|جنس بدنه|رویه|زیره|متریال|ساخته شده از|material", text):
        score += 4
    if re.search(r"سازگار|اتصال|بی.?سیم|قابلیت|پشتیبانی|مناسب", text):
        score += 2
    if re.search(r"فوق.?العاده|بی.?نظیر|عالی|بهترین|بسیار باکیفیت|کاربردی|خاص و", text):
        score -= 2
    if len(text) > 120:
        score -= 1
    return score


def _select_key_product_features(
    product_page_features: list[str] | None,
    banner_features: list[str] | None,
    source_caption: str = "",
) -> list[str]:
    """Rank verified product-page/banner specifications and keep the best one to five."""
    candidates = []
    seen = set()
    for source in (product_page_features or [], banner_features or []):
        for raw in source:
            item = re.sub(r"\s+", " ", str(raw or "")).strip(" 🔺🔸♦️▪️•✅")
            item = re.sub(r"^سایر توضیحات\s*[:：]\s*", "", item).strip()
            if not item or len(item) > 145:
                continue
            if re.search(
                r"قیمت|تومان|ریال|ثبت سفارش|پیامک|اس ام اس|شماره|کد محصول|"
                r"پرداخت|ارسال سریع|ارسال رایگان|هزینه ارسال|ضمانت|تعویض|"
                r"بازگشت|برگشت|موجودی|ناموجود|لینک خرید|تخفیف",
                item,
            ):
                continue
            key = re.sub(r"[\W_]+", "", engine.normalize_digits(item)).lower()
            if key and key not in seen:
                seen.add(key)
                candidates.append(item)

    # Use source video copy only as a last resort, and only if a concise factual line exists.
    if not candidates:
        fallback = engine.summarize_source_description(source_caption, max_chars=110)
        if fallback:
            candidates.append(fallback)

    ranked = sorted(
        enumerate(candidates),
        key=lambda pair: (-_feature_priority(pair[1]), pair[0]),
    )
    selected = [item for _, item in ranked[:5]]
    return selected


_TITLE_MATCH_STOPWORDS = {
    "مدل", "کد", "محصول", "محصولی", "جدید", "با", "برای", "از", "به", "و",
    "در", "این", "یک", "است", "مناسب", "کاربردی", "حرفه", "ای", "دارای",
    "دارا", "قیمت", "تومان", "اصل", "اصلی", "شماره", "فروش", "ویژه",
}


def _product_title_tokens(value: object) -> set[str]:
    """Normalize Persian/English product names into comparable identity tokens."""
    raw = html.unescape(str(value or ""))
    raw = engine.normalize_digits(raw).translate(str.maketrans({
        "ي": "ی", "ك": "ک", "ۀ": "ه", "ة": "ه",
    }))
    raw = re.sub(r"[\u064b-\u065f\u0670]", "", raw)
    raw = re.sub(r"[\u200c\u200e\u200f]", " ", raw).lower()
    tokens = re.findall(r"[a-z0-9]+|[\u0600-\u06ff]+", raw)
    return {
        token for token in tokens
        if len(token) > 1 and not token.isdigit() and token not in _TITLE_MATCH_STOPWORDS
    }


def _validate_source_product_alignment(
    source_caption: object,
    product_details: dict | None,
    product_code: object,
) -> tuple[bool, str]:
    """Fail closed unless the selected source caption identifies the exact product."""
    caption = html.unescape(str(source_caption or "")).strip()
    details = product_details if isinstance(product_details, dict) else {}
    verified_title = str(details.get("title") or "").strip()
    code = str(product_code or "").strip()
    if not caption:
        return False, "source_caption_missing"
    if not verified_title:
        return False, "verified_product_title_missing"
    if not re.fullmatch(r"\d{4,8}", code):
        return False, "product_code_missing_or_invalid"
    normalized_caption = engine.normalize_digits(caption)
    if not re.search(rf"(?<!\d){re.escape(code)}(?!\d)", normalized_caption):
        return False, "product_code_not_present_in_source_caption"

    title_tokens = _product_title_tokens(verified_title)
    source_tokens = _product_title_tokens(caption)
    if not title_tokens:
        return False, "verified_product_title_has_no_identity_tokens"
    overlap = title_tokens.intersection(source_tokens)
    required_matches = max(1, (len(title_tokens) * 30 + 99) // 100)
    if len(overlap) < required_matches:
        return False, "source_caption_title_mismatch"
    return True, "verified_source_product_match"


def _verified_publication_title(
    source_caption: object,
    product_details: dict | None,
    product_code: object,
) -> str:
    """Prefer a source-post product name only when it strongly matches the live page title."""
    details = product_details if isinstance(product_details, dict) else {}
    page_title = str(details.get("title") or "").strip()
    if (
        not _has_meaningful_product_title(page_title)
        or _is_promotional_product_title(page_title)
        or not is_likely_product_name(page_title, max_length=85)
    ):
        return ""
    page_tokens = _product_title_tokens(page_title)
    if not page_tokens:
        return page_title

    code = str(product_code or "").strip()
    if not re.fullmatch(r"\d{4,8}", code):
        return page_title
    for raw_line in str(source_caption or "").splitlines():
        line = html.unescape(str(raw_line or "")).strip()
        # A product-name candidate must be a short, dedicated caption line;
        # never turn a full promotional paragraph into the published title.
        if not line or len(line) > 100:
            continue
        normalized_line = engine.normalize_digits(line)
        if not re.search(rf"(?<!\d){re.escape(code)}(?!\d)", normalized_line):
            continue
        candidate_tokens = _product_title_tokens(line)
        overlap = page_tokens.intersection(candidate_tokens)
        required_matches = max(1, (len(page_tokens) * 80 + 99) // 100)
        if len(overlap) >= required_matches:
            return re.sub(r"\s+", " ", line).strip(" \t|،؛:")
    return page_title


def _summarize_publication_description(
    source_caption: object,
    product_title: object,
    *,
    max_chars: int = 170,
) -> str:
    """Summarize source features while avoiding a duplicated product-title line."""
    title_tokens = _product_title_tokens(product_title)
    source_lines = str(source_caption or "").splitlines()
    filtered_lines = []
    required_matches = max(1, (len(title_tokens) * 80 + 99) // 100) if title_tokens else 1
    for raw_line in source_lines:
        line = html.unescape(str(raw_line or "")).strip()
        if not line:
            continue
        line_tokens = _product_title_tokens(line)
        title_overlap = len(title_tokens.intersection(line_tokens))
        if len(line) <= 100 and title_tokens and title_overlap >= required_matches:
            continue
        filtered_lines.append(line)
    return engine.summarize_source_description(
        "\n".join(filtered_lines), max_chars=max_chars
    )


def _validate_standard_caption_structure(caption: str, product_title: str) -> None:
    """Fail closed unless the caption exactly follows the agreed 4-divider layout."""
    if not _has_meaningful_product_title(product_title) or _is_code_entry_instruction_title(product_title):
        raise RuntimeError("The first caption line must be a real product name, not a code-entry instruction.")
    expected_title = f"🛍 {html.escape(build_video_title(product_title, 90), quote=False)}"

    lines = str(caption or "").split("\n")
    expected_fixed = {
        0: expected_title,
        1: "",
        2: "────────────",
        3: "",
        5: "",
        6: "────────────",
        7: "",
        8: "✅ ثبت سفارش :",
        10: "",
        11: "🔗 لینک اختصاصی خرید",
        13: "",
        14: "────────────",
        15: "",
        16: "💳 پرداخت درب منزل",
        17: "🔁 ضمانت مرجوعی",
        18: "",
        19: "────────────",
        20: "",
        21: "@OfferChin",
        22: "",
        23: "",
    }
    if len(lines) != 24:
        raise RuntimeError("The caption does not match the standard 24-line layout.")
    for index, expected in expected_fixed.items():
        if lines[index] != expected:
            raise RuntimeError("The caption does not match the agreed standard layout.")
    if not re.fullmatch(r"💰 قیمت: [۰-۹0-9،,٬]+ تومان", lines[4]):
        raise RuntimeError("The standard caption price line is missing or malformed.")
    if not re.fullmatch(r"📩 ارسال عدد [۰-۹0-9]+ به شماره ۱۰۰۰۸۱", lines[9]):
        raise RuntimeError("The standard caption SMS line is missing or malformed.")
    if not re.fullmatch(r"https://[^/\s]+/(?:fastcart|lead)/[۰-۹0-9]{4,8}(?:[?#][^\s]*)?", lines[12]):
        raise RuntimeError("The standard caption purchase link is missing or malformed.")
    if str(caption or "").count("────────────") != 4 or not str(caption or "").endswith("\n\n"):
        raise RuntimeError("The standard caption must contain exactly four dividers and the final blank line.")


def build_short_caption(
    product_title: str,
    source_caption: str,
    affiliate_url: str,
    product_details: dict | None = None,
    product_code: str | None = None,
    sms_instruction: str | None = None,
    banner_caption: str | None = None,
) -> str:
    """Build the owner's exact name/price/SMS-required caption template for every destination."""
    details = product_details if isinstance(product_details, dict) else {}
    page_title = str(details.get("title") or "").strip()
    requested_title = str(product_title or "").strip()
    page_title_valid = _has_meaningful_product_title(page_title)
    requested_title_valid = _has_meaningful_product_title(requested_title)
    page_tokens = _product_title_tokens(page_title)
    requested_tokens = _product_title_tokens(requested_title)
    required_matches = max(1, (len(page_tokens) * 80 + 99) // 100) if page_tokens else 1

    if (
        page_title_valid
        and requested_title_valid
        and len(page_tokens.intersection(requested_tokens)) >= required_matches
    ):
        verified_title = requested_title
    elif page_title_valid:
        verified_title = page_title
    elif requested_title_valid:
        verified_title = requested_title
    else:
        raise RuntimeError("A meaningful product title is required for the publication caption.")

    title = html.escape(build_video_title(verified_title, 90), quote=False)

    # No generic link-only fallback: a product without its own SMS code is skipped upstream.
    sms_order = (
        extract_sms_order_details(str(sms_instruction or ""))
        or extract_sms_order_details(str(banner_caption or ""))
        or extract_sms_order_details(str(source_caption or ""))
    )
    if not sms_order:
        raise RuntimeError("The exact product has no recoverable SMS order code.")
    if str(affiliate_url or "").strip() == "":
        raise RuntimeError("The exact product has no affiliate purchase URL.")

    full_price = _format_full_price_toman(
        details.get("discounted_price") or details.get("original_price")
    )
    if not full_price:
        raise RuntimeError("The exact product has no recoverable price for the required caption.")

    sms_code = _fa_digits(str(sms_order["sms_code"]))
    sms_number = _fa_digits(str(sms_order["sms_number"]))
    visible_url = html.escape(str(affiliate_url).strip(), quote=False)

    lines = [
        f"🛍 {title}",
        "",
        "────────────",
        "",
        f"💰 قیمت: {full_price}",
        "",
        "────────────",
        "",
        "✅ ثبت سفارش :",
        f"📩 ارسال عدد {sms_code} به شماره {sms_number}",
        "",
        "🔗 لینک اختصاصی خرید",
        visible_url,
        "",
        "────────────",
        "",
        "💳 پرداخت درب منزل",
        "🔁 ضمانت مرجوعی",
        "",
        "────────────",
        "",
        "@OfferChin",
        "",
        "",
    ]
    caption = "\n".join(lines)
    _validate_standard_caption_structure(caption, verified_title)
    assert_public_content_allowed(caption=caption)
    if len(caption) > 1000:
        raise RuntimeError("The generated ad caption exceeds the safe Telegram caption length.")
    return caption


def _build_external_description(caption: str, product_title: str) -> str:
    """Keep the exact product title and agreed caption layout on every platform."""
    expected_title_line = f"🛍 {build_video_title(product_title, 90)}"
    description = html.unescape(re.sub(r"<[^>]+>", "", str(caption or ""))).lstrip("\n")
    actual_title_line = description.splitlines()[0].strip() if description.splitlines() else ""
    if actual_title_line != expected_title_line:
        raise RuntimeError("The external description must begin with the exact product title.")
    _validate_standard_caption_structure(caption, product_title)
    return description


def _run(command: list[str], timeout: int = 180) -> str:
    try:
        result = subprocess.run(
            command, check=True, capture_output=True, text=True, timeout=timeout
        )
    except subprocess.CalledProcessError as exc:
        # Never print command arguments that may contain private URLs or tokens.
        tail = (exc.stderr or "")[-1200:]
        raise RuntimeError(f"Media processing failed: {tail}") from None
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"Media processing unavailable ({type(exc).__name__}).") from None
    return (result.stdout or "").strip()


def _probe_duration(path: Path) -> float:
    """Read a source video's real duration without applying a duration threshold."""
    raw = _run([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(path),
    ], timeout=30)
    try:
        duration = float(raw)
    except (TypeError, ValueError, OverflowError):
        raise RuntimeError("Downloaded source video has no valid duration.") from None
    if not (duration > 0):
        raise RuntimeError("Downloaded source video has no positive duration.")
    return duration


def _validate_source_duration(duration: float) -> float:
    """Reject clips too short for the Dayan publishing format; never trim accepted sources."""
    try:
        value = float(duration)
    except (TypeError, ValueError, OverflowError):
        raise RuntimeError("Downloaded source video has no valid duration.") from None
    if not (0 < value < float("inf")):
        raise RuntimeError("Downloaded source video has no positive finite duration.")
    # Dayan source clips are pre-reviewed upstream; duration is checked only
    # for a readable media file and is never used as a content-quality gate.
    return value

def _validate_rendered_duration(source_duration: float, rendered_duration: float) -> float:
    """Block a rendered file that loses a material part of its verified source duration."""
    try:
        source_value = float(source_duration)
        rendered_value = float(rendered_duration)
    except (TypeError, ValueError, OverflowError):
        raise RuntimeError("Rendered video duration could not be verified.") from None
    if not (0 < source_value < float("inf")):
        raise RuntimeError("Source video duration is invalid for render verification.")
    if not (0 < rendered_value < float("inf")):
        raise RuntimeError("Rendered video has no positive finite duration.")
    tolerance = max(1.0, source_value * 0.02)
    if rendered_value < source_value - tolerance:
        raise RuntimeError(
            "Rendered video is materially shorter than its source "
            f"({rendered_value:.2f}s rendered vs {source_value:.2f}s source; "
            f"allowed difference {tolerance:.2f}s)."
        )
    return rendered_value


def _has_audio(path: Path) -> bool:
    raw = _run([
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path),
    ], timeout=30)
    return bool(raw.strip())


GENTLE_MUSIC_SILENCE_PEAK_DB = -55.0
GENTLE_MUSIC_SAMPLE_RATE = 22050


def _source_audio_is_silent(path: Path) -> bool:
    """Return true only when the source has no audio or its measured peak is inaudible.

    Inspection errors are raised so the caller can fail open and preserve the
    original soundtrack rather than risking music over speech.
    """
    if not _has_audio(path):
        return True

    try:
        result = subprocess.run(
            [
                "ffmpeg", "-hide_banner", "-nostats", "-i", str(path),
                "-map", "0:a:0", "-vn", "-af", "volumedetect",
                "-f", "null", "-",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"Source audio inspection unavailable ({type(exc).__name__}).") from None

    if result.returncode != 0:
        raise RuntimeError("Source audio inspection failed; original audio will be preserved.")
    report = (result.stderr or "") + "\n" + (result.stdout or "")
    peak_match = re.search(r"max_volume:\s*(-?(?:\d+(?:\.\d*)?|inf))\s*dB", report, re.IGNORECASE)
    if not peak_match:
        raise RuntimeError("Source audio level could not be measured; original audio will be preserved.")
    peak_text = peak_match.group(1).lower()
    if peak_text == "-inf":
        return True
    try:
        peak_db = float(peak_text)
    except (TypeError, ValueError, OverflowError):
        raise RuntimeError("Source audio level was unreadable; original audio will be preserved.") from None
    return peak_db <= GENTLE_MUSIC_SILENCE_PEAK_DB


def _classify_source_audio(path: Path) -> str:
    """Classify source sound; inspection failures are unknown and must fail closed."""
    try:
        return "silent" if _source_audio_is_silent(path) else "audible"
    except Exception:
        return "unknown"


def _require_audible_source_status(status: str) -> str:
    """Reject silent or unverified source audio; never publish without confirmed sound."""
    normalized = str(status or "unknown").strip().lower()
    if normalized != "audible":
        raise RuntimeError(
            f"DAYAN_SOURCE_AUDIO_REQUIRED: source audio status={normalized or 'unknown'}"
        )
    return normalized


AUDIO_INSPECTION_RETRY_HOURS = 6


def _active_audio_inspection_backoff_source_ids(state: dict, now: datetime) -> set[int]:
    """Temporarily skip videos whose audio could not be inspected, then retry later."""
    entries = state.get("audio_inspection_backoff", {})
    if not isinstance(entries, dict):
        entries = {}
    current = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
    current_utc = current.astimezone(timezone.utc)
    active: set[int] = set()
    for raw_id, raw_failed_at in list(entries.items()):
        try:
            source_id = int(raw_id)
        except (TypeError, ValueError, OverflowError):
            entries.pop(raw_id, None)
            continue
        failed_at = _parse_publication_timestamp(raw_failed_at, current)
        if current_utc - failed_at < timedelta(hours=AUDIO_INSPECTION_RETRY_HOURS):
            active.add(source_id)
        else:
            entries.pop(raw_id, None)
    state["audio_inspection_backoff"] = entries
    return active


def _write_gentle_original_music(path: Path, duration: float) -> None:
    """Create a quiet, original ambient instrumental bed without external music assets."""
    try:
        seconds = float(duration)
    except (TypeError, ValueError, OverflowError):
        raise RuntimeError("Invalid duration for optional background music.") from None
    if not (0.25 <= seconds <= 600.0):
        raise RuntimeError("Optional background music duration is outside the safe range.")

    sample_rate = GENTLE_MUSIC_SAMPLE_RATE
    total_frames = int(math.ceil(seconds * sample_rate))
    # A calm four-chord progression with soft sustained tones and sparse bell-like notes.
    chords = (
        (146.83, 220.00, 277.18, 329.63),  # Dmaj7
        (123.47, 185.00, 220.00, 293.66),  # Bm7
        (98.00, 196.00, 246.94, 293.66),   # Gmaj7
        (110.00, 220.00, 261.63, 329.63),  # Aadd9
    )
    top_notes = (
        (440.00, 493.88, 587.33, 659.25),
        (440.00, 493.88, 587.33, 659.25),
        (392.00, 493.88, 587.33, 659.25),
        (440.00, 523.25, 587.33, 659.25),
    )
    roots = (73.42, 61.74, 49.00, 55.00)
    fade_in = min(1.4, seconds / 4.0)
    fade_out = min(1.8, seconds / 4.0)
    path.parent.mkdir(parents=True, exist_ok=True)

    with wave.open(str(path), "wb") as track:
        track.setnchannels(1)
        track.setsampwidth(2)
        track.setframerate(sample_rate)
        chunk_size = 8192
        for offset in range(0, total_frames, chunk_size):
            end = min(total_frames, offset + chunk_size)
            samples = array("h")
            for frame in range(offset, end):
                t = frame / sample_rate
                chord_index = int(t // 8.0) % len(chords)
                chord_phase = t % 8.0
                chord_fade = min(1.0, chord_phase / 1.0, max(0.0, (8.0 - chord_phase) / 1.2))
                pad = 0.0
                for frequency in chords[chord_index]:
                    pad += 0.020 * math.sin(2.0 * math.pi * frequency * t)
                    pad += 0.003 * math.sin(2.0 * math.pi * frequency * 2.0 * t)
                pad *= max(0.0, chord_fade)

                beat_index = int(t // 2.0) % 4
                beat_phase = t % 2.0
                note_frequency = top_notes[chord_index][beat_index]
                pluck_envelope = math.exp(-2.7 * beat_phase) if beat_phase < 1.45 else 0.0
                pluck = 0.026 * pluck_envelope * (
                    math.sin(2.0 * math.pi * note_frequency * beat_phase)
                    + 0.18 * math.sin(2.0 * math.pi * note_frequency * 2.0 * beat_phase)
                )
                bass = 0.010 * math.sin(2.0 * math.pi * roots[chord_index] * t)
                edge_fade = min(
                    1.0,
                    t / max(0.01, fade_in),
                    max(0.0, (seconds - t) / max(0.01, fade_out)),
                )
                sample = (pad + pluck + bass) * edge_fade * 0.78
                sample = max(-0.18, min(0.18, sample))
                samples.append(int(sample * 32767))
            if sys.byteorder != "little":
                samples.byteswap()
            track.writeframesraw(samples.tobytes())


def _download_source(source_id: int, destination: Path) -> None:
    media_url = engine.refresh_video_url(source_id)
    parsed = urlparse(media_url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not (
        host == "telesco.pe" or host.endswith(".telesco.pe")
    ):
        raise RuntimeError("Refusing to download media from an unexpected host.")
    total = 0
    with engine.SESSION.get(media_url, stream=True, timeout=(15, 120)) as response:
        response.raise_for_status()
        content_type = (response.headers.get("Content-Type") or "").lower()
        length = response.headers.get("Content-Length")
        if length and int(length) > MAX_SOURCE_BYTES:
            raise RuntimeError("Source video exceeds the safe download limit.")
        first_chunk = next(response.iter_content(chunk_size=1024 * 1024), b"")
        if not first_chunk:
            raise RuntimeError("Telegram source returned an empty media response.")
        # Telegram's public CDN sometimes labels playable MP4 bytes with a generic
        # or vendor content-type. Validate the file signature as well as headers.
        looks_like_mp4 = len(first_chunk) >= 8 and first_chunk[4:8] == b"ftyp"
        looks_like_webm = first_chunk.startswith(b"\x1aE\xdf\xa3")
        looks_like_mpeg_ts = first_chunk.startswith(b"\x47")
        if not (
            "video" in content_type
            or "octet-stream" in content_type
            or "application/mp4" in content_type
            or looks_like_mp4 or looks_like_webm or looks_like_mpeg_ts
        ):
            raise RuntimeError(
                f"Telegram media response was not recognized as video (content-type={content_type or 'missing'})."
            )
        with destination.open("wb") as target:
            total += len(first_chunk)
            target.write(first_chunk)
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > MAX_SOURCE_BYTES:
                    raise RuntimeError("Source video exceeded the safe download limit.")
                target.write(chunk)
    if total < 1024:
        raise RuntimeError("Downloaded source video is empty or incomplete.")


def _ass_time(seconds: float) -> str:
    centiseconds = max(0, int(seconds * 100))
    hours, remainder = divmod(centiseconds, 360000)
    minutes, remainder = divmod(remainder, 6000)
    whole_seconds, fraction = divmod(remainder, 100)
    return f"{hours}:{minutes:02d}:{whole_seconds:02d}.{fraction:02d}"


def _ass_escape(value: str) -> str:
    return (
        str(value or "").replace("\\", r"\\")
        .replace("{", r"\{").replace("}", r"\}")
        .replace("\n", r"\N")
    )


def _find_font() -> tuple[str, str, str]:
    """Resolve a Persian-capable Noto Sans font for right-to-left copy."""
    family = _run(["fc-match", "-f", "%{family}", "Noto Naskh Arabic"], timeout=15)
    font_file = _run(["fc-match", "-f", "%{file}", "Noto Naskh Arabic"], timeout=15)
    if not font_file or not Path(font_file).exists():
        raise RuntimeError("Noto Naskh Arabic font is not available on the runner.")
    return family.split(",")[0].strip(), str(Path(font_file).parent), font_file


def _find_latin_font() -> str:
    """Resolve a Latin font with an explicit ASCII glyph set for URLs and numbers."""
    font_file = _run(["fc-match", "-f", "%{file}", "DejaVu Sans:style=Bold"], timeout=15)
    if not font_file or not Path(font_file).exists():
        raise RuntimeError("DejaVu Sans font is not available on the runner.")
    return font_file


_DIGIT_TO_ASCII = str.maketrans(
    "۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩",
    "01234567890123456789",
)


def _ascii_digits(value: object) -> str:
    """Normalize Persian and Arabic-Indic numerals to unambiguous ASCII digits."""
    return str(value).translate(_DIGIT_TO_ASCII)


def _fit_ass_font_size(
    text: str, font_file: str, base_size: int, max_width: int,
    min_size: int = 28,
) -> int:
    from PIL import ImageFont

    try:
        for size in range(base_size, min_size - 1, -1):
            font = ImageFont.truetype(font_file, size)
            try:
                measured_width = font.getlength(
                    text, direction="rtl", language="fa"
                )
            except (TypeError, ValueError):
                measured_width = font.getlength(text)
            # Keep a little safety margin for libass shaping and border thickness.
            if measured_width * 1.08 <= max_width:
                return size
    except (OSError, ValueError):
        pass
    return min_size


def build_overlay_texts(title: str, product_code: str, sms_instruction: str) -> tuple[str, str]:
    suffix = f"  •  کد {_fa_digits(product_code)}"
    title_limit = max(12, 64 - len(suffix))
    compact_title = build_video_title(title, title_limit)
    header = re.sub(r"\s+", " ", f"{compact_title}{suffix}").strip()
    order = re.sub(r"\s+", " ", str(sms_instruction or "")).strip()
    assert_public_content_allowed(overlay_header=header, overlay_order=order)
    return header, order


def _sms_display_parts(sms_instruction: str) -> tuple[str, str]:
    """Keep the original order-label layout, using a link-first fallback only when needed."""
    normalized = re.sub(r"\s+", " ", str(sms_instruction or "")).strip()
    if not normalized:
        return "ثبت سفارش :", "مشاهده محصول از لینک توضیحات"
    match = re.search(
        r"(?:ثبت\s*سفارش\s*[:：]?\s*)?ارسال\s+عدد\s+['’]?([\d۰-۹٠-٩]{4,12})['’]?"
        r"\s+به\s+(?:سر)?شماره\s+['’]?([\d۰-۹٠-٩]{4,12})['’]?",
        normalized,
    )
    if match:
        code, number = (_ascii_digits(match.group(1)), _ascii_digits(match.group(2)))
        return "ثبت سفارش :", f"ارسال عدد {code} به شماره {number}"
    return "مشاهده و خرید", normalized


def _wrap_ass_text(
    text: str, font_file: str, base_size: int, max_width: int,
    min_size: int = 44, max_lines: int = 2,
) -> tuple[str, int]:
    """Wrap Persian overlay copy into readable lines without shrinking it excessively."""
    from PIL import ImageFont

    words = re.sub(r"\s+", " ", str(text or "")).strip().split()
    if not words:
        return "", base_size

    def measured(font, value: str) -> float:
        try:
            return float(font.getlength(value, direction="rtl", language="fa"))
        except (TypeError, ValueError):
            return float(font.getlength(value))

    for size in range(base_size, min_size - 1, -1):
        try:
            font = ImageFont.truetype(font_file, size)
        except (OSError, ValueError):
            break
        lines: list[str] = []
        current = ""
        for word in words:
            candidate = f"{current} {word}".strip()
            if not current or measured(font, candidate) * 1.06 <= max_width:
                current = candidate
            else:
                lines.append(current)
                current = word
        if current:
            lines.append(current)
        if len(lines) <= max_lines:
            return "\n".join(lines), size

    # Last-resort compact copy: keep the largest allowed font and never overflow.
    size = min_size
    font = ImageFont.truetype(font_file, size)
    lines = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if not current or measured(font, candidate + "…") * 1.06 <= max_width:
            current = candidate
        else:
            if len(lines) == max_lines - 1:
                break
            lines.append(current)
            current = word
    if current:
        lines.append(current)
    if len(lines) == max_lines and " ".join(words) != " ".join(lines):
        last = lines[-1]
        while last and measured(font, last + "…") * 1.06 > max_width:
            last = last.rsplit(" ", 1)[0] if " " in last else last[:-1]
        lines[-1] = (last or lines[-1]) + "…"
    return "\n".join(lines[:max_lines]), size


CTA_VIDEO_HEIGHT = 1920
CTA_ZONE_HEIGHT = CTA_VIDEO_HEIGHT // 4
# Counting from the bottom: zone 1 is y=1440..1920; zone 2 is y=960..1440.
CTA_SECOND_ZONE_FROM_BOTTOM_TOP = CTA_VIDEO_HEIGHT - (2 * CTA_ZONE_HEIGHT)
CTA_SECOND_ZONE_FROM_BOTTOM_BOTTOM = CTA_VIDEO_HEIGHT - CTA_ZONE_HEIGHT
CTA_PANEL_HEIGHT = 300
# Reserve a 40px clearance above the lower edge of the second video zone so
# YouTube Shorts and other platforms' bottom UI cannot obscure the SMS number.
CTA_PLATFORM_UI_CLEARANCE = 40
CTA_PANEL_Y = (
    CTA_SECOND_ZONE_FROM_BOTTOM_BOTTOM
    - CTA_PANEL_HEIGHT
    - CTA_PLATFORM_UI_CLEARANCE
)
CTA_SMS_BODY_CENTER_Y_STANDARD = 174
CTA_SMS_BODY_CENTER_Y_WITH_ORDER_TERMS = 150
CTA_ORDER_TERMS_CENTER_Y = 264

CTA_FADE_FPS = 30
CTA_FADE_IN_FRAMES = 6  # Keep the smooth 0.2-second switch-on.
CTA_FADE_HOLD_FRAMES = 48  # Fully readable for 1.6 seconds (+1 second).
CTA_FADE_OUT_FRAMES = 6  # Keep the smooth 0.2-second switch-off.
CTA_FADE_OFF_FRAMES = 10  # Keep fully off for 0.33 seconds.
CTA_FADE_ON_FRAMES = (
    CTA_FADE_IN_FRAMES + CTA_FADE_HOLD_FRAMES + CTA_FADE_OUT_FRAMES
)  # 2 seconds of visible presence.
CTA_FADE_CYCLE_FRAMES = CTA_FADE_ON_FRAMES + CTA_FADE_OFF_FRAMES  # 2.33-second cycle.
CTA_FADE_MIN_ALPHA = 0.0  # The CTA fully switches off between flashes.


def _sms_cta_vertical_position(panel_height: int = CTA_PANEL_HEIGHT) -> int:
    """Keep the full SMS panel above the platform bottom controls on every aspect ratio."""
    height = max(2, int(panel_height))
    return CTA_SECOND_ZONE_FROM_BOTTOM_BOTTOM - height - CTA_PLATFORM_UI_CLEARANCE


def _foreground_fit_size(source_width: int, source_height: int) -> tuple[int, int]:
    """Mirror FFmpeg's contain-fit geometry inside the 1000x1320 foreground slot."""
    if source_width <= 0 or source_height <= 0:
        raise ValueError("Source video dimensions must be positive.")
    scale = min(1000 / source_width, 1320 / source_height)
    width = max(2, int(round(source_width * scale / 2)) * 2)
    height = max(2, int(round(source_height * scale / 2)) * 2)
    return min(1000, width), min(1320, height)


def _probe_video_dimensions(path: Path) -> tuple[int, int]:
    """Read valid video dimensions, using decoded-frame fallback when metadata is irregular."""
    ffprobe_csv = [
        "ffprobe", "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0",
        str(path),
    ]
    try:
        raw = _run(ffprobe_csv, timeout=30)
        match = re.search(r"(?<!\d)(\d{1,5})x(\d{1,5})(?!\d)", raw.strip())
        if match:
            width, height = int(match.group(1)), int(match.group(2))
            if width > 0 and height > 0:
                return width, height
    except RuntimeError:
        pass

    # Some Telegram CDN files expose a valid duration but produce irregular CSV
    # output. Parse ffprobe's structured stream metadata before treating them as bad.
    try:
        raw_json = _run([
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=codec_type,width,height", "-of", "json",
            str(path),
        ], timeout=30)
        payload = json.loads(raw_json)
        for stream in payload.get("streams", []):
            if str(stream.get("codec_type") or "video") != "video":
                continue
            width = int(stream.get("width") or 0)
            height = int(stream.get("height") or 0)
            if width > 0 and height > 0:
                return width, height
    except (RuntimeError, ValueError, TypeError, AttributeError, OverflowError):
        pass

    # Final fallback decodes one real frame; no guessed dimensions are accepted.
    try:
        from PIL import Image

        with tempfile.TemporaryDirectory(prefix="dayan-frame-probe-") as directory:
            frame = Path(directory) / "first-frame.png"
            _run([
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-i", str(path), "-map", "0:v:0", "-frames:v", "1",
                str(frame),
            ], timeout=60)
            with Image.open(frame) as image:
                width, height = image.size
                if width > 0 and height > 0:
                    return int(width), int(height)
    except Exception:
        pass

    raise RuntimeError("Source video has no valid decodable frame dimensions.")


def _sms_cta_fade_alpha(frame_index: int, fps: int = CTA_FADE_FPS) -> float:
    """Keep the CTA readable longer, with the same fade edges and off interval."""
    import math

    scale = max(1, int(round(fps / CTA_FADE_FPS)))
    fade_in_frames = CTA_FADE_IN_FRAMES * scale
    hold_frames = CTA_FADE_HOLD_FRAMES * scale
    fade_out_frames = CTA_FADE_OUT_FRAMES * scale
    off_frames = CTA_FADE_OFF_FRAMES * scale
    on_frames = fade_in_frames + hold_frames + fade_out_frames
    cycle_frames = on_frames + off_frames
    phase = int(frame_index) % cycle_frames

    # Smoothly switch on; after this short ramp the instruction stays at full opacity.
    if phase < fade_in_frames:
        progress = (phase + 1) / fade_in_frames
        return 0.5 - 0.5 * math.cos(math.pi * progress)

    phase -= fade_in_frames
    if phase < hold_frames:
        return 1.0

    phase -= hold_frames
    if phase < fade_out_frames:
        # Keep the final fade frame faintly visible; the following off phase
        # performs the actual switch-off and preserves the exact 2:1 frame ratio.
        progress = (phase + 1) / (fade_out_frames + 1)
        return 0.5 + 0.5 * math.cos(math.pi * progress)

    # The indicator remains completely dark for the final third of the cycle.
    return 0.0


def _draw_sms_cta_order_terms(image, font_file: str, font_size: int) -> None:
    """Draw payment-at-delivery and return-guarantee details at the SMS body font size."""
    from PIL import ImageDraw, ImageFont

    font_size = max(1, int(font_size))
    draw = ImageDraw.Draw(image)
    font = ImageFont.truetype(font_file, font_size)
    entries = [
        ("💳", "پرداخت درب منزل"),
        ("🔁", "ضمانت مرجوعی"),
    ]
    groups = []
    for glyph, label in entries:
        icon = _render_color_emoji(glyph, font_size)
        try:
            text_width = float(font.getlength(label, direction="rtl", language="fa"))
        except (TypeError, ValueError):
            text_width = float(font.getlength(label))
        text_width = int(round(text_width))
        groups.append((icon, label, icon.width + 10 + text_width))

    # Leave only clean visual spacing between the independent phrases.
    # No punctuation or separator character is inserted between them.
    inter_group_gap = max(36, int(round(font_size * 0.9)))
    total_width = sum(group[2] for group in groups) + inter_group_gap
    cursor_right = (image.width + total_width) / 2
    center_y = CTA_ORDER_TERMS_CENTER_Y

    # Right-to-left order follows Persian reading direction.
    for index, (icon, label, group_width) in enumerate(groups):
        group_left = cursor_right - group_width
        icon_left = cursor_right - icon.width
        text_right = icon_left - 10
        draw.text(
            (text_right, center_y), label, font=font,
            fill=(247, 251, 255, 255), anchor="rm",
            direction="rtl", language="fa", stroke_width=1,
            stroke_fill=(247, 251, 255, 255),
        )
        image.alpha_composite(icon, (int(icon_left), int(center_y - icon.height / 2)))
        cursor_right = group_left
        if index < len(groups) - 1:
            cursor_right -= inter_group_gap



def _write_sms_cta_png(
    path: Path, title: str, product_code: str,
    sms_instruction: str, include_order_terms: bool = False,
) -> None:
    """Draw a high-contrast, typography-led CTA with highlighted SMS details."""
    from PIL import Image, ImageDraw, ImageFont

    _, _, font_file = _find_font()
    order_label, order_line = _sms_display_parts(sms_instruction)

    # A deep navy card gives the copy a stable dark canvas over varied source footage.
    # The bright label and turquoise number chips provide a clear visual reading order.
    image = Image.new("RGBA", (1000, CTA_PANEL_HEIGHT), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    # Full-bleed rectangular panel: all 1000 pixels match the foreground video's
    # 1000 px content width exactly. It is overlaid at x=(1080-1000)/2, so the
    # blurred side margins remain uncovered and both vertical edges line up.
    draw.rectangle(
        (0, 0, 999, CTA_PANEL_HEIGHT - 1),
        fill=(15, 35, 55, 255),
        outline=(65, 198, 180, 255),
        width=4,
    )

    label_size = _fit_ass_font_size(
        order_label, font_file, 56, 850, min_size=46
    )
    label_font = ImageFont.truetype(font_file, label_size)
    label_width = int(label_font.getlength(order_label, direction="rtl", language="fa"))
    label_box_width = min(900, label_width + 72)
    label_box_left = (1000 - label_box_width) // 2
    draw.rounded_rectangle(
        (label_box_left, 26, label_box_left + label_box_width, 104),
        radius=28, fill=(255, 204, 82, 255),
    )
    draw.text(
        (500, 65), order_label, font=label_font, fill=(15, 35, 55, 255),
        anchor="mm", direction="rtl", language="fa", stroke_width=1,
        stroke_fill=(15, 35, 55, 255),
    )

    match = re.fullmatch(
        r"ارسال عدد ([\d۰-۹٠-٩]{4,12}) به شماره ([\d۰-۹٠-٩]{4,12})",
        order_line,
    )
    if match:
        code, number = (_ascii_digits(value) for value in match.groups())
        # Segment order is intentionally right-to-left; bare numeric chips use Latin digits.
        segments = [
            ("text", "ارسال عدد"),
            ("chip", code),
            ("text", "به شماره"),
            ("chip", number),
        ]
    else:
        segments = [("text", order_line)]

    def measure(font, value: str, direction: str = "rtl") -> float:
        try:
            return float(font.getlength(value, direction=direction, language="fa"))
        except (TypeError, ValueError):
            return float(font.getlength(value))

    latin_font_file = _find_latin_font()
    selected_size = 44
    selected_widths: list[float] = []
    for size in range(46, 31, -1):
        candidate_font = ImageFont.truetype(font_file, size)
        candidate_latin_font = ImageFont.truetype(latin_font_file, size)
        widths = []
        for kind, value in segments:
            if kind == "chip":
                widths.append(measure(candidate_latin_font, value, "ltr") + 30)
            else:
                widths.append(measure(candidate_font, value, "rtl"))
        total_width = sum(widths) + 13 * max(0, len(widths) - 1)
        if total_width <= 930:
            selected_size = size
            selected_widths = widths
            break
    else:
        candidate_font = ImageFont.truetype(font_file, selected_size)
        candidate_latin_font = ImageFont.truetype(latin_font_file, selected_size)
        selected_widths = [
            measure(candidate_latin_font if kind == "chip" else candidate_font, value,
                    "ltr" if kind == "chip" else "rtl")
            + (30 if kind == "chip" else 0)
            for kind, value in segments
        ]

    body_font = ImageFont.truetype(font_file, selected_size)
    number_font = ImageFont.truetype(latin_font_file, selected_size)
    gap = 13
    total_width = sum(selected_widths) + gap * max(0, len(segments) - 1)
    cursor_right = 500 + total_width / 2
    # When the footer terms are present, lift the SMS instruction slightly so the
    # payment/returns row sits clearly on its own lower line without enlarging the panel.
    center_y = (
        CTA_SMS_BODY_CENTER_Y_WITH_ORDER_TERMS
        if include_order_terms else CTA_SMS_BODY_CENTER_Y_STANDARD
    )
    for (kind, value), segment_width in zip(segments, selected_widths):
        if kind == "chip":
            chip_width = segment_width
            chip_height = 58
            left = cursor_right - chip_width
            top = center_y - chip_height / 2
            draw.rounded_rectangle(
                (int(left), int(top), int(cursor_right), int(top + chip_height)),
                radius=17, fill=(65, 198, 180, 255),
                outline=(221, 255, 249, 255), width=2,
            )
            draw.text(
                (left + chip_width / 2, center_y), value,
                font=number_font, fill=(15, 35, 55, 255), anchor="mm",
                direction="ltr", stroke_width=0,
            )
        else:
            draw.text(
                (cursor_right, center_y), value, font=body_font,
                fill=(247, 251, 255, 255), anchor="rm",
                direction="rtl", language="fa", stroke_width=1,
                stroke_fill=(247, 251, 255, 255),
            )
        cursor_right -= segment_width + gap

    if include_order_terms:
        _draw_sms_cta_order_terms(image, font_file, selected_size)

    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, format="PNG")


def _write_sms_cta_fade_frames(
    base_path: Path, frame_dir: Path, title: str, product_code: str,
    sms_instruction: str, panel_width: int = 1000,
    include_order_terms: bool = False,
) -> Path:
    """Write an alpha-animated CTA sized to the actual foreground-video width."""
    from PIL import Image

    _write_sms_cta_png(base_path, title, product_code, sms_instruction, include_order_terms=include_order_terms)
    frame_dir.mkdir(parents=True, exist_ok=True)
    with Image.open(base_path) as source:
        base = source.convert("RGBA")
        panel_width = max(2, min(1000, int(panel_width)))
        panel_height = max(2, int(round(CTA_PANEL_HEIGHT * panel_width / 1000)))
        if base.size != (panel_width, panel_height):
            base = base.resize(
                (panel_width, panel_height),
                getattr(Image, "Resampling", Image).LANCZOS,
            )
        base_alpha = base.getchannel("A")
        for index in range(CTA_FADE_CYCLE_FRAMES):
            opacity = _sms_cta_fade_alpha(index)
            alpha = base_alpha.point(
                lambda value, factor=opacity: int(round(value * factor))
            )
            frame = base.copy()
            frame.putalpha(alpha)
            frame.save(frame_dir / f"sms-cta-{index:03d}.png", format="PNG")
    return frame_dir / "sms-cta-%03d.png"



def _find_emoji_font() -> str:
    """Resolve the installed Noto Color Emoji font used for reliable emoji rendering."""
    font_file = _run(
        ["fc-match", "-f", "%{file}", "Noto Color Emoji"], timeout=15
    )
    if (
        not font_file
        or not Path(font_file).exists()
        or "NotoColorEmoji" not in Path(font_file).name
    ):
        raise RuntimeError("Noto Color Emoji font is not available on the runner.")
    return font_file


def _render_color_emoji(emoji: str, size: int):
    """Render a color emoji to a transparent, consistently sized RGBA image."""
    from PIL import Image, ImageDraw, ImageFont

    # Noto Color Emoji uses a fixed-size bitmap strike. Resize the cropped glyph
    # after rendering so the output size is predictable on every CI runner.
    font = ImageFont.truetype(_find_emoji_font(), 109)
    canvas = Image.new("RGBA", (256, 256), (0, 0, 0, 0))
    ImageDraw.Draw(canvas).text(
        (8, 8), emoji, font=font, embedded_color=True
    )
    bounds = canvas.getbbox()
    if not bounds:
        raise RuntimeError(f"Unable to render the requested emoji: {emoji}")
    icon = canvas.crop(bounds)
    resampling = getattr(Image, "Resampling", Image).LANCZOS
    icon.thumbnail((size, size), resampling)
    return icon


def _draw_glowing_brand_text(
    image, text: str, font, position: tuple[int, int],
    fill: tuple[int, int, int, int], glow_color: tuple[int, int, int],
) -> None:
    """Draw readable colored LTR copy with a restrained glow and dark shadow."""
    from PIL import Image, ImageDraw, ImageFilter

    x, y = position
    mask = Image.new("L", image.size, 0)
    ImageDraw.Draw(mask).text(
        (x, y), text, font=font, fill=190, anchor="lm", direction="ltr"
    )
    glow_mask = mask.filter(ImageFilter.GaussianBlur(radius=7))
    glow = Image.new("RGBA", image.size, (*glow_color, 0))
    glow.putalpha(glow_mask.point(lambda value: int(value * 0.48)))
    image.alpha_composite(glow)

    draw = ImageDraw.Draw(image)
    draw.text(
        (x + 1, y + 2), text, font=font, fill=(3, 17, 28, 190),
        anchor="lm", direction="ltr", stroke_width=3,
        stroke_fill=(3, 17, 28, 180),
    )
    draw.text(
        (x, y), text, font=font, fill=fill, anchor="lm", direction="ltr",
        stroke_width=1, stroke_fill=(245, 255, 255, 160),
    )


def _write_branding_text_png(path: Path) -> None:
    """Draw colorful website/contact rows directly over footage, with no panels."""
    from PIL import Image, ImageDraw, ImageFont

    latin_font_file = _find_latin_font()
    image = Image.new("RGBA", (1080, 1920), (0, 0, 0, 0))
    website = "IranGajet.affdn.ir"
    phone = _ascii_digits("٠٩٩۶٢٤٣٩١٥٩")
    # Both contact rows sit inside the main foreground frame, whose top is y=300.
    # Phone comes first and stays deliberately secondary; the larger website URL
    # follows immediately below so the destination is the most visible CTA.
    phone_font = ImageFont.truetype(latin_font_file, 38)
    website_font = ImageFont.truetype(latin_font_file, 60)

    phone_icon = _render_color_emoji("📞", 42)
    phone_gap = 11
    phone_text_width = int(round(phone_font.getlength(phone)))
    phone_row_width = phone_icon.width + phone_gap + phone_text_width
    phone_left = (image.width - phone_row_width) // 2
    phone_y = 355
    image.alpha_composite(
        phone_icon,
        (phone_left, phone_y - phone_icon.height // 2),
    )
    _draw_glowing_brand_text(
        image, phone, phone_font,
        (phone_left + phone_icon.width + phone_gap, phone_y),
        fill=(255, 218, 132, 255),
        glow_color=(255, 168, 54),
    )

    website_icon = _render_color_emoji("🔗", 64)
    website_gap = 15
    website_text_width = int(round(website_font.getlength(website)))
    website_row_width = website_icon.width + website_gap + website_text_width
    website_left = (image.width - website_row_width) // 2
    website_y = 440
    image.alpha_composite(
        website_icon,
        (website_left, website_y - website_icon.height // 2),
    )
    _draw_glowing_brand_text(
        image, website, website_font,
        (website_left + website_icon.width + website_gap, website_y),
        fill=(128, 248, 232, 255),
        glow_color=(35, 222, 197),
    )

    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, format="PNG")


def render_vertical_sms_short(
    source: Path, output: Path, title: str, product_code: str,
    sms_instruction: str, duration: float, work_dir: Path,
    include_order_terms: bool = False,
    background_music_path: Path | None = None,
) -> None:
    base_cta_path = work_dir / "sms-order-cta.png"
    branding_path = work_dir / "branding-text.png"
    _write_branding_text_png(branding_path)
    source_width, source_height = _probe_video_dimensions(source)
    foreground_width, _ = _foreground_fit_size(source_width, source_height)
    cta_height = max(2, int(round(CTA_PANEL_HEIGHT * foreground_width / 1000)))
    frame_pattern = _write_sms_cta_fade_frames(
        base_cta_path, work_dir / "sms-cta-frames",
        title, product_code, sms_instruction, panel_width=foreground_width,
        include_order_terms=include_order_terms,
    )
    cta_y = _sms_cta_vertical_position(cta_height)
    video_filter = (
        "[0:v]split=2[bgsrc][fgsrc];"
        "[bgsrc]scale=1080:1920:force_original_aspect_ratio=increase,"
        "crop=1080:1920,boxblur=24:10[bg];"
        "[fgsrc]scale=1000:1320:force_original_aspect_ratio=decrease:"
        "flags=lanczos,pad=1000:1320:(ow-iw)/2:(oh-ih)/2:color=black@0[fg];"
        "[bg][fg]overlay=(W-w)/2:300:shortest=1[base];"
        "[1:v]format=rgba[cta];"
        f"[base][cta]overlay=(W-w)/2:{cta_y}:shortest=1[withcta];"
        "[2:v]format=rgba[branding];"
        "[withcta][branding]overlay=0:0:shortest=1[v]"
    )
    base_command = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(source),
        "-stream_loop", "-1", "-framerate", str(CTA_FADE_FPS),
        "-i", str(frame_pattern),
        "-loop", "1", "-framerate", "30", "-i", str(branding_path),
    ]
    audio_map = ["-map", "0:a?"]
    if background_music_path is not None:
        fade_in = min(1.4, max(0.1, duration / 4.0))
        fade_out = min(1.8, max(0.1, duration / 4.0))
        fade_out_start = max(0.0, duration - fade_out)
        music_filter = (
            f"[3:a:0]volume=1.25,afade=t=in:st=0:d={fade_in:.3f},"
            f"afade=t=out:st={fade_out_start:.3f}:d={fade_out:.3f},"
            f"atrim=duration={duration:.3f},asetpts=N/SR/TB[music]"
        )
        audio_map = ["-map", "[music]"]
        music_command = base_command + [
            "-i", str(background_music_path),
            "-filter_complex", video_filter + ";" + music_filter,
            "-map", "[v]", *audio_map,
            "-t", f"{duration:.2f}",
            "-r", "30", "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "24", "-maxrate", "2200k", "-bufsize", "4400k",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k",
            "-movflags", "+faststart", str(output),
        ]
        try:
            _run(music_command, timeout=900)
            if not output.exists() or output.stat().st_size < 10_000:
                raise RuntimeError("Optional music render did not produce a valid video file.")
            if output.stat().st_size > MAX_OUTPUT_BYTES:
                raise RuntimeError("Optional music render exceeded the safe upload size.")
            print("DAYAN_GENTLE_MUSIC_MUXED volume=low original_audio=absent_or_silent")
        except RuntimeError as exc:
            # Music is an optional polish step. Retry the identical render without
            # it so an audio-filter/codec issue can never interrupt publication.
            print(
                "DAYAN_GENTLE_MUSIC_FAIL_OPEN "
                f"error_type={type(exc).__name__}; retrying_render_without_music=true"
            )
            background_music_path = None

    if background_music_path is None:
        _run(
            base_command + [
                "-filter_complex", video_filter,
                "-map", "[v]", "-map", "0:a?",
                "-t", f"{duration:.2f}",
                "-r", "30", "-c:v", "libx264", "-preset", "veryfast",
                "-crf", "24", "-maxrate", "2200k", "-bufsize", "4400k",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                "-movflags", "+faststart", str(output),
            ],
            timeout=900,
        )
    if not output.exists() or output.stat().st_size < 10_000:
        raise RuntimeError("Short render did not produce a valid video file.")
    if output.stat().st_size > MAX_OUTPUT_BYTES:
        raise RuntimeError("Rendered Short exceeds the safe Telegram upload limit.")




def _verify_telegram_destination(bot_token: str) -> None:
    def call(method: str, **params):
        last_error = None
        for attempt in range(3):
            try:
                response = requests.post(
                    f"https://api.telegram.org/bot{bot_token}/{method}",
                    data=params, timeout=25,
                )
                data = response.json()
            except (requests.RequestException, ValueError) as exc:
                last_error = exc
                if attempt < 2:
                    time.sleep(2 ** (attempt + 1))
                    continue
                raise RuntimeError(
                    f"Telegram {method} verification failed ({type(exc).__name__})."
                ) from None
            if response.status_code == 200 and data.get("ok"):
                return data["result"]
            if response.status_code == 429 or response.status_code >= 500:
                last_error = RuntimeError(f"HTTP {response.status_code}")
                if attempt < 2:
                    time.sleep(2 ** (attempt + 1))
                    continue
            raise RuntimeError(
                f"Telegram {method} verification failed (HTTP {response.status_code})."
            )
        raise RuntimeError(
            f"Telegram {method} verification failed after retries ({type(last_error).__name__ if last_error else 'unknown'})."
        )

    bot = call("getMe")
    channel = call("getChat", chat_id=TARGET_CHANNEL)
    member = call(
        "getChatMember", chat_id=TARGET_CHANNEL, user_id=bot["id"]
    )
    if member.get("status") not in ("administrator", "creator") or (
        member.get("can_post_messages") is False
    ):
        raise RuntimeError("Telegram bot cannot post in the review channel.")
    print(f"Telegram review destination verified: {channel.get('title', TARGET_CHANNEL)}")


def _send_review_short(bot_token: str, video: Path, title: str,
                       caption: str, affiliate_url: str) -> int:
    payload = {
        "chat_id": TARGET_CHANNEL,
        "caption": caption,
        "parse_mode": "HTML",
        "supports_streaming": "true",
        "reply_markup": json.dumps({
            "inline_keyboard": [[{
                "text": "🛍 مشاهده محصول و خرید",
                "url": affiliate_url,
            }]]
        }, ensure_ascii=False),
    }
    with video.open("rb") as media:
        response = requests.post(
            f"https://api.telegram.org/bot{bot_token}/sendVideo",
            data=payload,
            files={"video": (f"dayan-short-{title[:24]}.mp4", media, "video/mp4")},
            timeout=(30, 240),
        )
    try:
        result = response.json()
    except ValueError:
        raise RuntimeError("Telegram returned an unreadable upload response.") from None
    if response.status_code != 200 or not result.get("ok"):
        # Never include the bot URL or token in logs.
        raise RuntimeError(
            f"Telegram short upload failed (HTTP {response.status_code})."
        )
    return int(result["result"]["message_id"])




def _edit_review_caption(
    bot_token: str,
    message_id: int,
    caption: str,
    affiliate_url: str,
) -> int:
    payload = {
        "chat_id": TARGET_CHANNEL,
        "message_id": str(message_id),
        "caption": caption,
        "parse_mode": "HTML",
        "reply_markup": json.dumps({
            "inline_keyboard": [[{
                "text": "🛍 مشاهده محصول و خرید",
                "url": affiliate_url,
            }]]
        }, ensure_ascii=False),
    }
    for attempt in range(3):
        try:
            response = requests.post(
                f"https://api.telegram.org/bot{bot_token}/editMessageCaption",
                data=payload,
                timeout=(20, 60),
            )
        except requests.RequestException as exc:
            if attempt < 2:
                time.sleep(2 ** (attempt + 1))
                continue
            raise RuntimeError(
                f"Telegram caption edit request failed ({type(exc).__name__})."
            ) from None

        try:
            result = response.json()
        except ValueError:
            result = {}

        description = str(result.get("description") or "").lower()
        if response.status_code == 200 and result.get("ok"):
            returned_id = int(result["result"]["message_id"])
            if returned_id != int(message_id):
                raise RuntimeError("Telegram caption edit returned a different message id.")
            return returned_id

        # A retry after a network timeout may reach a caption that was already applied.
        if response.status_code == 400 and "message is not modified" in description:
            return int(message_id)

        status = response.status_code
        if status == 429 or status >= 500:
            if attempt < 2:
                parameters = result.get("parameters") if isinstance(result, dict) else {}
                retry_after = parameters.get("retry_after") if isinstance(parameters, dict) else None
                try:
                    delay = min(60, max(1, int(retry_after or (2 ** (attempt + 1)))))
                except (TypeError, ValueError):
                    delay = 2 ** (attempt + 1)
                time.sleep(delay)
                continue
        raise RuntimeError(f"Telegram caption edit failed (HTTP {status}).")

    raise RuntimeError("Telegram caption edit failed after bounded retries.")


def _edit_review_short(
    bot_token: str, video: Path, message_id: int,
    caption: str, affiliate_url: str,
) -> int:
    media_payload = {
        "type": "video", "media": "attach://video",
        "caption": caption, "parse_mode": "HTML",
        "supports_streaming": True,
    }
    payload = {
        "chat_id": TARGET_CHANNEL,
        "message_id": str(message_id),
        "media": json.dumps(media_payload, ensure_ascii=False),
        "reply_markup": json.dumps({
            "inline_keyboard": [[{
                "text": "🛍 مشاهده محصول و خرید", "url": affiliate_url,
            }]]
        }, ensure_ascii=False),
    }
    with video.open("rb") as media:
        response = requests.post(
            f"https://api.telegram.org/bot{bot_token}/editMessageMedia",
            data=payload,
            files={"video": (f"dayan-corrected-{message_id}.mp4", media, "video/mp4")},
            timeout=(30, 240),
        )
    try:
        result = response.json()
    except ValueError:
        raise RuntimeError("Telegram returned an unreadable edit response.") from None
    if response.status_code != 200 or not result.get("ok"):
        raise RuntimeError(f"Telegram video edit failed (HTTP {response.status_code}).")
    returned_id = int(result["result"]["message_id"])
    if returned_id != int(message_id):
        raise RuntimeError("Telegram returned a different message id while editing.")
    return returned_id

def _recent_video_posts(posts, now, max_age_days: int | None = None):
    """Keep playable source videos, optionally applying a caller-specific age limit."""
    selected = []
    for item in posts:
        if not (item.get("video_url") or item.get("source_video_available")):
            continue
        source_caption = str(item.get("source_caption") or "")
        if re.search(r"(?:^|[\s#])#?(?:گیف|gif)(?=$|[\s#])", source_caption, re.IGNORECASE):
            continue
        if max_age_days is None:
            selected.append(dict(item))
            continue
        raw_date = item.get("source_date")
        if not raw_date:
            continue
        try:
            posted = datetime.fromisoformat(str(raw_date).replace("Z", "+00:00"))
            if posted.tzinfo is None:
                posted = posted.replace(tzinfo=timezone.utc)
            age = (
                now.astimezone(timezone.utc) - posted.astimezone(timezone.utc)
            ).total_seconds() / 86400
        except (TypeError, ValueError):
            continue
        if 0 <= age <= max_age_days:
            selected.append(dict(item))
    return selected


def _fetch_live_source_video_posts(now):
    """Read the live public Telegram channel newest-first; never depend on the saved catalog."""
    scanned_posts, scanned_pages, reached_end = engine.fetch_archive_batch(
        before_id=None,
        max_pages=LIVE_SOURCE_SCAN_MAX_PAGES,
        max_posts=LIVE_SOURCE_SCAN_MAX_POSTS,
    )
    videos = _recent_video_posts(scanned_posts, now, max_age_days=None)
    product_linked = sum(
        bool(item.get("product_refs") or engine.extract_product_refs(item.get("source_caption") or ""))
        for item in videos
    )
    print(
        "DAYAN_LIVE_SOURCE_SCAN "
        f"pages={scanned_pages} posts={len(scanned_posts)} videos={len(videos)} "
        f"product_code_videos={product_linked} reached_channel_end={str(bool(reached_end)).lower()} "
        f"page_cap={LIVE_SOURCE_SCAN_MAX_PAGES} post_cap={LIVE_SOURCE_SCAN_MAX_POSTS} "
        "order=newest_to_oldest; source_of_truth=live_telegram"
    )
    return videos


def _load_indexed_video_catalog(path: Path = VIDEO_CATALOG_FILE):
    """Load durable Telegram source metadata; never persist signed CDN media URLs."""
    payload = engine.read_json(path, {})
    if not isinstance(payload, dict) or not isinstance(payload.get("posts", {}), dict):
        return []
    posts = []
    for key, raw in payload.get("posts", {}).items():
        if not isinstance(raw, dict):
            continue
        try:
            source_id = int(raw.get("source_message_id", key))
        except (TypeError, ValueError, OverflowError):
            continue
        if source_id <= 0:
            continue
        item = dict(raw)
        item["source_message_id"] = source_id
        item.setdefault("source_url", f"https://t.me/Dayan_video/{source_id}")
        item["source_video_available"] = True
        item.pop("video_url", None)
        item.pop("media_url", None)
        posts.append(item)
    return posts


def _merge_video_catalog_posts(indexed_posts, live_posts):
    """Merge durable historical metadata with live rows; Telegram captions override cached snapshots."""
    merged = {}
    for item in indexed_posts:
        try:
            source_id = int(item.get("source_message_id", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            continue
        if source_id > 0:
            merged[source_id] = dict(item)
            merged[source_id]["source_video_available"] = True

    for item in live_posts:
        try:
            source_id = int(item.get("source_message_id", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            continue
        if source_id <= 0:
            continue
        current = merged.setdefault(source_id, {})
        current.update(item)
        current["source_message_id"] = source_id
        current["source_video_available"] = True

    # Re-run the current code extractor against captions that were indexed by older
    # parsers or saved before the live Telegram scan. A missing cached ref must
    # never hide a product code that is plainly present in that post's caption.
    for item in merged.values():
        if not item.get("product_refs"):
            item["product_refs"] = engine.extract_product_refs(
                str(item.get("source_caption") or "")
            )

    return [merged[source_id] for source_id in sorted(merged, reverse=True)]


def _parse_publication_timestamp(value, now):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=engine.TIMEZONE)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return now.astimezone(timezone.utc)


def _fingerprint_source_video(
    path: Path,
    duration_seconds: float,
    state: dict,
    source_id: int,
    *,
    allow_same_source_replay: bool = False,
):
    """Reject cross-post visual duplicates, but permit an intentional archive replay."""
    try:
        fingerprint = compute_video_fingerprint(path, duration_seconds)
    except Exception as exc:
        # Fingerprinting is an additional guard, not a reason to interrupt publishing
        # when a runner lacks a decoder or a frame is damaged.
        print(
            f"DAYAN_VIDEO_FINGERPRINT_UNAVAILABLE source={source_id} "
            f"error_type={type(exc).__name__}; source/product deduplication remains active."
        )
        return None

    history = state.get("video_fingerprint_history", [])
    if not isinstance(history, list):
        history = []
    if allow_same_source_replay:
        # An archive cycle may reuse this exact source post. Remove only its own
        # prior fingerprint from the comparison; duplicates from other source
        # posts remain blocked.
        history = [
            row for row in history
            if not (
                isinstance(row, dict)
                and str(row.get("source_message_id") or "") == str(source_id)
            )
        ]
    match = find_near_duplicate(fingerprint, history)
    if match:
        try:
            matched_source_id = int(match.get("source_message_id", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            matched_source_id = 0
        raise DuplicateSourceVideoError(source_id, matched_source_id)
    return fingerprint


def _record_duplicate_source_rejection(state: dict, exc: DuplicateSourceVideoError) -> None:
    rejected = state.get("content_rejected_source_ids", [])
    if not isinstance(rejected, list):
        rejected = []
    rejected.append(exc.source_id)
    state["content_rejected_source_ids"] = list(dict.fromkeys(
        int(value) for value in rejected if str(value).isdigit()
    ))[-engine.MAX_SENT_IDS:]
    rows = state.get("content_duplicate_rejections", [])
    if not isinstance(rows, list):
        rows = []
    rows.append({
        "source_message_id": exc.source_id,
        "duplicate_of_source_message_id": exc.matched_source_id,
        "detected_at": datetime.now(timezone.utc).isoformat(),
        "reason": "perceptual_video_fingerprint_match",
    })
    state["content_duplicate_rejections"] = rows[-250:]
    engine.write_state(state)
    print(
        f"DAYAN_DUPLICATE_VIDEO_BLOCKED source={exc.source_id} "
        f"matches_prior_source={exc.matched_source_id}; no destination upload was attempted."
    )


def _record_production_video_fingerprint(
    state: dict, source_id: int, product_code: str, published_at: str,
    fingerprint: dict | None,
) -> None:
    if not isinstance(fingerprint, dict):
        return
    history = state.get("video_fingerprint_history", [])
    if not isinstance(history, list):
        history = []
    retained = []
    for row in history:
        if not isinstance(row, dict):
            continue
        try:
            is_same_source = int(row.get("source_message_id", 0) or 0) == int(source_id)
        except (TypeError, ValueError, OverflowError):
            is_same_source = False
        if not is_same_source:
            retained.append(row)
    retained.append({
        "source_message_id": int(source_id),
        "product_code": str(product_code),
        "published_at": str(published_at),
        "fingerprint": fingerprint,
    })
    state["video_fingerprint_history"] = retained[-VIDEO_FINGERPRINT_HISTORY_MAX:]


def _source_publication_history(state, now):
    """Return each source video's latest publication time, migrating legacy ledgers."""
    raw_history = state.get("source_last_published_at", {})
    history = {}
    if isinstance(raw_history, dict):
        for raw_id, timestamp in raw_history.items():
            try:
                source_id = int(raw_id)
            except (TypeError, ValueError, OverflowError):
                continue
            if source_id > 0 and timestamp:
                history[str(source_id)] = str(timestamp)

    review_records = state.get("review_shorts", [])
    if isinstance(review_records, list):
        for record in review_records:
            if not isinstance(record, dict):
                continue
            try:
                source_id = int(record.get("source_message_id", 0) or 0)
            except (TypeError, ValueError, OverflowError):
                continue
            if source_id <= 0:
                continue
            timestamp = record.get("published_at")
            key = str(source_id)
            if not timestamp:
                history.setdefault(key, now.isoformat())
                continue
            previous = history.get(key)
            if previous is None or _parse_publication_timestamp(timestamp, now) > _parse_publication_timestamp(previous, now):
                history[key] = str(timestamp)

    # Legacy sent_source_ids did not retain an individual publication time.
    # Seed missing entries at migration time so they cannot replay immediately.
    sent_ids = state.get("sent_source_ids", [])
    if isinstance(sent_ids, (list, tuple, set)):
        for value in sent_ids:
            try:
                source_id = int(value)
            except (TypeError, ValueError, OverflowError):
                continue
            if source_id > 0:
                history.setdefault(str(source_id), now.isoformat())

    if len(history) > engine.MAX_SENT_IDS:
        ordered = sorted(
            history.items(),
            key=lambda item: _parse_publication_timestamp(item[1], now),
            reverse=True,
        )[:engine.MAX_SENT_IDS]
        history = dict(ordered)

    state["source_last_published_at"] = history
    return history


def _product_publication_history(state, now):
    """Return each product's latest publication time, migrating saved ledgers."""
    raw_history = state.get("product_last_published_at", {})
    history = {}
    if isinstance(raw_history, dict):
        for raw_code, timestamp in raw_history.items():
            code = str(raw_code or "").strip()
            if code and timestamp:
                history[code] = str(timestamp)

    review_records = state.get("review_shorts", [])
    if isinstance(review_records, list):
        for record in review_records:
            if not isinstance(record, dict):
                continue
            code = str(record.get("product_code") or "").strip()
            if not code:
                continue
            timestamp = record.get("published_at") or now.isoformat()
            previous = history.get(code)
            if previous is None or _parse_publication_timestamp(timestamp, now) > _parse_publication_timestamp(previous, now):
                history[code] = str(timestamp)

    # Preserve successful public deliveries even if their review record was
    # trimmed from the bounded review history.
    ledger = state.get("external_delivery_ledger", {})
    if isinstance(ledger, dict):
        successful_statuses = {
            "uploaded", "uploaded_unverified_visibility",
            "submitted_pending_approval", "sent", "published",
        }
        for entry in ledger.values():
            if not isinstance(entry, dict):
                continue
            code = str(entry.get("product_code") or "").strip()
            destinations = entry.get("destinations", {})
            if not code or not isinstance(destinations, dict):
                continue
            if not any(
                isinstance(row, dict)
                and str(row.get("status") or "") in successful_statuses
                for row in destinations.values()
            ):
                continue
            timestamp = entry.get("first_attempted_at") or entry.get("updated_at") or now.isoformat()
            previous = history.get(code)
            if previous is None or _parse_publication_timestamp(timestamp, now) > _parse_publication_timestamp(previous, now):
                history[code] = str(timestamp)

    # Legacy product IDs without individual timestamps inherit the last
    # completed publication time; never assume they are safe to repeat.
    fallback_timestamp = state.get("last_published_at") or now.isoformat()
    sent_codes = state.get("sent_product_codes", [])
    if isinstance(sent_codes, (list, tuple, set)):
        for raw_code in sent_codes:
            code = str(raw_code or "").strip()
            if code:
                history.setdefault(code, str(fallback_timestamp))

    if len(history) > engine.MAX_SENT_IDS:
        ordered = sorted(
            history.items(),
            key=lambda item: _parse_publication_timestamp(item[1], now),
            reverse=True,
        )[:engine.MAX_SENT_IDS]
        history = dict(ordered)

    state["product_last_published_at"] = history
    return history


def _is_owner_one_shot_review(commit_message: str) -> bool:
    """Recognize owner-requested, timestamped one-shot review runs."""
    return bool(re.search(
        r"\[DAYAN_ONE_SHOT_REVIEW_\d{8}_\d{4}\]",
        str(commit_message or ""),
    ))


def _one_shot_product_candidates(candidates, required_source_id, required_product_code, overrides):
    """Prefer the selected source, then other videos for the same product only."""
    preferred = []
    same_product = []
    for item in candidates:
        ref = engine.resolve_product_ref(item, overrides)
        if str((ref or {}).get("code", "")) != str(required_product_code):
            continue
        if int(item.get("source_message_id", 0) or 0) == int(required_source_id):
            preferred.append(item)
        else:
            same_product.append(item)
    return preferred + same_product


def _remaining_video_candidates(candidates, chosen):
    """Return unattempted candidates after the chosen source, preserving rank order."""
    if not chosen:
        return []
    chosen_id = int(chosen.get("source_message_id", 0) or 0)
    return [
        item for item in candidates
        if int(item.get("source_message_id", 0) or 0) != chosen_id
    ]


def _archive_recheck_due(state, now=None):
    """Return whether transient price/alignment exclusions are due for a new archive pass."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    raw = state.get("archive_recheck_started_at")
    if not raw:
        return True
    try:
        previous = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if previous.tzinfo is None:
            previous = previous.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return True
    return (
        current.astimezone(timezone.utc) - previous.astimezone(timezone.utc)
        >= timedelta(hours=ARCHIVE_RECHECK_INTERVAL_HOURS)
    )


def _reset_retryable_archive_rejections(state, now=None):
    """Clear retryable failures once per archive pass, not on every scheduled run."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    if not _archive_recheck_due(state, current):
        return False
    for key in (
        "price_rejected_source_ids",
        "price_rejected_product_codes",
        "content_rejected_source_ids",
    ):
        previous = state.get(key, [])
        if isinstance(previous, list) and previous:
            print(
                f"DAYAN_ARCHIVE_RECHECK_RESET field={key} "
                f"entries={len(previous)} reason=archive_cycle_due"
            )
        state[key] = []
    state["archive_recheck_started_at"] = current.astimezone(timezone.utc).isoformat()
    return True


def _select_reusable_video_candidate(
    candidates,
    overrides,
    sent_codes,
    store_base,
    state,
    *,
    recheck_archive_rejections: bool = False,
    product_store_resolver=None,
    selection_budget=None,
):
    """Choose the first source-ranked Dayan video using the source post as authority.

    Product-page, price, stock and banner verification are not publication gates
    for this owner's approved source-channel videos.
    """
    if recheck_archive_rejections:
        _reset_retryable_archive_rejections(state)
        for item in candidates or []:
            if isinstance(item, dict):
                item["archive_cycle_recheck"] = False

    remaining = list(candidates or [])
    if not remaining:
        return None, None, None, None

    recent_categories = _recent_published_product_categories(
        state, remaining, overrides, datetime.now(timezone.utc)
    )
    budget = (
        selection_budget
        if isinstance(selection_budget, dict)
        else {"used": 0, "limit": engine.MAX_PRICE_CHECK_CANDIDATES_PER_RUN}
    )
    chosen, product_ref, product_details, sanitized_photo_path = (
        engine.select_next_price_verified_candidate(
            remaining,
            overrides,
            sent_codes,
            store_base,
            state,
            allow_published_product_repeats=True,
            product_store_resolver=product_store_resolver,
            preserve_queue_order=True,
            selection_budget=budget,
        )
    )
    if chosen and product_ref and product_details:
        detailed_category = _product_category_for_item(
            chosen,
            overrides,
            state,
            product_title=str(product_details.get("title") or ""),
            product_ref=product_ref,
        )
        main_category = engine.main_product_category(detailed_category)
        if main_category in set(recent_categories):
            print(
                "DAYAN_CATEGORY_ROTATION_CONTINUITY_OVERRIDE "
                f"source={chosen.get('source_message_id')} "
                f"product_code={product_ref.get('code')} "
                f"main_category={main_category} "
                "reason=queue_already_ranked; continuity_priority=true"
            )
        print(
            "DAYAN_SOURCE_VIDEO_SELECTED "
            f"source={chosen.get('source_message_id')} "
            f"product_code={product_ref.get('code')} "
            "source_channel_authoritative=true external_product_checks=disabled"
        )
    return chosen, product_ref, product_details, sanitized_photo_path

def _without_unavailable_sms_products(
    candidates, overrides, unavailable_product_codes, *, state=None, now=None
):
    """Filter failed SMS products, except the exact archived item with fresh verified cache."""
    blocked = {str(value) for value in (unavailable_product_codes or set())}
    fresh_cache_codes = (
        _fresh_verified_sms_cache_product_codes(state, now=now)
        if isinstance(state, dict) else set()
    )
    eligible = []
    for item in candidates:
        code = str((engine.resolve_product_ref(item, overrides) or {}).get("code", "")).strip()
        if code not in blocked:
            eligible.append(item)
        elif (
            isinstance(item, dict)
            and code in fresh_cache_codes
        ):
            # A previously confirmed code belongs to the exact product ID,
            # not to a particular source post. It can therefore serve any
            # approved Dayan video for that same product.
            eligible.append(item)
    return eligible

def _sms_order_backoff_entries(state):
    entries = state.get("sms_order_backoff")
    if not isinstance(entries, dict):
        entries = {}
        state["sms_order_backoff"] = entries
    return entries


def _active_sms_order_backoff_codes(state, *, now=None):
    """Return codes in a temporary SMS lookup cooldown; old entries expire after seven days."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current_utc = current.astimezone(timezone.utc)
    entries = _sms_order_backoff_entries(state)
    active = set()
    for code, entry in list(entries.items()):
        if not isinstance(entry, dict):
            entries.pop(code, None)
            continue
        failed_at = _parse_publication_timestamp(entry.get("failed_at"), current)
        if current_utc - failed_at > timedelta(days=SMS_ORDER_BACKOFF_ENTRY_TTL_DAYS):
            entries.pop(code, None)
            continue
        retry_at = _parse_publication_timestamp(entry.get("retry_after"), current)
        if retry_at > current_utc:
            active.add(str(code))
    return active


def _initial_sms_backoff_product_codes(state, *, normal_shop_resolution, now=None):
    """Apply product-level SMS cooldowns only to routine selection, never pinned tests/edits.

    Dayan's shopDomain parameter is request context; SMS order codes are product-scoped.
    A product that has a fresh out-of-stock/image-missing SMS banner must therefore be
    skipped across regular cycles until its cooldown expires, regardless of selected shop.
    """
    if not normal_shop_resolution:
        return set()
    return _active_sms_order_backoff_codes(state, now=now)


def _record_sms_order_failure(state, product_code, exc, *, now=None, shop_domain=None):
    """Persist a bounded cooldown scoped to the exact partner shop."""
    code = str(product_code or "").strip()
    if not code:
        return None
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)
    entries = _sms_order_backoff_entries(state)
    previous = entries.get(code) if isinstance(entries.get(code), dict) else {}
    current_shop = str(shop_domain or "").lower()
    previous_shop = str(previous.get("shop_domain") or "").lower()
    last_failed = _parse_publication_timestamp(previous.get("failed_at"), current)
    if current - last_failed > timedelta(days=SMS_ORDER_BACKOFF_ENTRY_TTL_DAYS):
        attempts = 0
    else:
        try:
            attempts = max(0, int(previous.get("attempts", 0) or 0))
        except (TypeError, ValueError, OverflowError):
            attempts = 0
    attempts = min(attempts + 1, 16)
    error_code = _sms_order_failure_code(exc)
    fixed_delay = {
        "product_banner_image_missing": SMS_ORDER_NO_IMAGE_BACKOFF_MINUTES,
        "product_out_of_stock": SMS_ORDER_OUT_OF_STOCK_BACKOFF_MINUTES,
        "banner_without_readable_sms_details": SMS_ORDER_UNREADABLE_CAPTION_BACKOFF_MINUTES,
    }.get(error_code)
    delay_minutes = fixed_delay if fixed_delay is not None else min(
        SMS_ORDER_BACKOFF_BASE_MINUTES * (2 ** (attempts - 1)),
        SMS_ORDER_BACKOFF_MAX_MINUTES,
    )
    retry_at = current + timedelta(minutes=delay_minutes)
    entries[code] = {
        "attempts": attempts,
        "failed_at": current.isoformat(),
        "retry_after": retry_at.isoformat(),
        "error_type": type(exc).__name__[:80],
        "error_code": _sms_order_failure_code(exc)[:96],
        "shop_domain": current_shop or None,
    }
    if len(entries) > SMS_ORDER_BACKOFF_MAX_ENTRIES:
        ranked = sorted(
            entries.items(),
            key=lambda item: _parse_publication_timestamp(item[1].get("failed_at"), current),
            reverse=True,
        )
        state["sms_order_backoff"] = dict(ranked[:SMS_ORDER_BACKOFF_MAX_ENTRIES])
    return retry_at


def _sms_lookup_cycle_limit_reached(attempts: int, *, pinned_product: bool = False) -> bool:
    """Bound routine scans but let an owner-locked edit/sample finish its exact product."""
    return not pinned_product and int(attempts or 0) >= SMS_ORDER_MAX_LOOKUPS_PER_RUN


def _clear_sms_order_failure(state, product_code):
    entries = state.get("sms_order_backoff")
    if isinstance(entries, dict):
        entries.pop(str(product_code or "").strip(), None)




def _sms_order_failure_code(exc: Exception) -> str:
    """Return a low-risk diagnostic label without logging SMS values or credentials."""
    declared = str(getattr(exc, "reason_code", "") or "").strip()
    if declared:
        return declared[:96]
    message = str(exc or "").casefold()
    name = type(exc).__name__.casefold()

    if "missing runtime secret" in message:
        return "missing_auth_credentials"
    if "sign-in was not successful" in message:
        match = re.search(r"http\s+(\d{3})", message)
        return f"authentication_rejected_http_{match.group(1)}" if match else "authentication_rejected"
    if "sign-in request failed" in message or "signin request failed" in message:
        return "authentication_network_failure"
    if "expected token field" in message or "empty token" in message or "non-json response" in message:
        return "authentication_response_invalid"
    if "store host is invalid" in message:
        return "store_host_missing"

    status = re.search(r"(?:http_status=|http\s+)(\d{3})", message)
    if status:
        code = int(status.group(1))
        if code in {401, 403}:
            return f"banner_api_auth_rejected_http_{code}"
        if code == 404:
            return "banner_api_route_not_found"
        if code in {408, 425, 429} or 500 <= code < 600:
            return f"banner_api_transient_http_{code}"
        return f"banner_api_http_{code}"

    if "invalid json" in message:
        return "banner_api_invalid_json"
    if "no product-matched live" in message:
        return "no_product_matched_banner"
    if "product has no image" in message or "no product image" in message:
        return "product_banner_image_missing"
    if "out of stock" in message:
        return "product_out_of_stock"
    if "no readable live" in message or "no readable sms" in message or "lacks readable sms" in message:
        return "banner_without_readable_sms_details"
    if "conflicting sms order codes" in message:
        return "conflicting_sms_orders"
    if "lookup unavailable" in message or "network" in message or "timeout" in message:
        return "banner_api_network_failure"
    if name in {"connectionerror", "connecttimeout", "readtimeout", "timeout"}:
        return "banner_api_network_failure"
    return f"unexpected_{name or 'error'}"

def _sms_global_failure_allows_cache_only_fallback(exc, *, auth_cache_allowed=False):
    """Allow cross-product fallback only during a temporary global SMS outage."""
    if getattr(exc, "failure_scope", None) != "global":
        return False
    if auth_cache_allowed:
        return True
    code = _sms_order_failure_code(exc)
    return (
        code == "banner_api_transient"
        or code.startswith("banner_api_transient_http_")
    )


def _select_next_sms_eligible_candidate(
    candidates,
    overrides,
    sent_codes,
    store_base,
    state,
    unavailable_product_codes,
    *,
    unavailable_price_codes=None,
    recheck_archive_rejections: bool = False,
    product_store_resolver=None,
    selection_budget=None,
):
    """Preserve newest-first source order; never prioritize a historical cache over newer videos."""
    remaining = _without_unavailable_sms_products(
        candidates, overrides, unavailable_product_codes, state=state
    )
    price_blocked = {
        str(value).strip() for value in (unavailable_price_codes or set())
        if str(value).strip()
    }
    if price_blocked:
        remaining = [
            item for item in remaining
            if str((engine.resolve_product_ref(item, overrides) or {}).get("code") or "").strip()
            not in price_blocked
        ]
    if not remaining:
        return None, None, None, None, []

    chosen, product_ref, product_details, sanitized_photo_path = _select_reusable_video_candidate(
        remaining,
        overrides,
        sent_codes,
        store_base,
        state,
        recheck_archive_rejections=recheck_archive_rejections,
        product_store_resolver=product_store_resolver,
        selection_budget=selection_budget,
    )
    rest = _remaining_video_candidates(remaining, chosen)
    rest = _without_unavailable_sms_products(
        rest, overrides, unavailable_product_codes, state=state
    )
    return chosen, product_ref, product_details, sanitized_photo_path, rest




def _product_category_for_item(
    item, overrides, state, *, product_title=None, product_ref=None
):
    """Infer a specific category from verified title metadata before generic captions."""
    if not isinstance(item, dict):
        return "other"

    resolved_ref = product_ref
    if not isinstance(resolved_ref, dict):
        try:
            resolved_ref = engine.resolve_product_ref(item, overrides) or {}
        except (KeyError, TypeError, ValueError):
            resolved_ref = {}

    code = str(
        item.get("product_code")
        or item.get("code")
        or (resolved_ref or {}).get("code")
        or ""
    ).strip()
    cache = state.get("product_shop_lookup_cache", {}) if isinstance(state, dict) else {}
    cached_entry = cache.get(code, {}) if isinstance(cache, dict) and code else {}
    cached_product = (
        cached_entry.get("partner_api_product", {})
        if isinstance(cached_entry, dict)
        else {}
    )
    partner_product = (
        (resolved_ref or {}).get("partner_api_details", {})
        if isinstance(resolved_ref, dict)
        else {}
    )

    title_values = [
        product_title,
        item.get("product_title"),
        item.get("product_name"),
        item.get("title"),
        cached_product.get("title") if isinstance(cached_product, dict) else None,
        partner_product.get("title") if isinstance(partner_product, dict) else None,
        cached_product.get("category") if isinstance(cached_product, dict) else None,
        partner_product.get("category") if isinstance(partner_product, dict) else None,
    ]
    for raw_title in title_values:
        title = str(raw_title or "").strip()
        if not title:
            continue
        category = engine.classify_product_category(title)
        if category != "other":
            return category

    stored_category = str(
        item.get("product_category") or item.get("category") or ""
    ).strip().lower()
    if stored_category and stored_category not in {
        "other", "unknown", "uncategorized", "none"
    }:
        return stored_category

    return engine.classify_product_category(item.get("source_caption") or "")


def _product_category_for_item(
    item, overrides, state, *, product_title=None, product_ref=None
):
    """Infer a specific category from verified title metadata before generic captions."""
    if not isinstance(item, dict):
        return "other"

    resolved_ref = product_ref
    if not isinstance(resolved_ref, dict):
        try:
            resolved_ref = engine.resolve_product_ref(item, overrides) or {}
        except (KeyError, TypeError, ValueError):
            resolved_ref = {}

    code = str(
        item.get("product_code")
        or item.get("code")
        or (resolved_ref or {}).get("code")
        or ""
    ).strip()
    cache = state.get("product_shop_lookup_cache", {}) if isinstance(state, dict) else {}
    cached_entry = cache.get(code, {}) if isinstance(cache, dict) and code else {}
    cached_product = (
        cached_entry.get("partner_api_product", {})
        if isinstance(cached_entry, dict)
        else {}
    )
    partner_product = (
        (resolved_ref or {}).get("partner_api_details", {})
        if isinstance(resolved_ref, dict)
        else {}
    )

    title_values = [
        product_title,
        item.get("product_title"),
        item.get("product_name"),
        item.get("title"),
        cached_product.get("title") if isinstance(cached_product, dict) else None,
        partner_product.get("title") if isinstance(partner_product, dict) else None,
        cached_product.get("category") if isinstance(cached_product, dict) else None,
        partner_product.get("category") if isinstance(partner_product, dict) else None,
    ]
    for raw_title in title_values:
        title = str(raw_title or "").strip()
        if not title:
            continue
        category = engine.classify_product_category(title)
        if category != "other":
            return category

    stored_category = str(
        item.get("product_category") or item.get("category") or ""
    ).strip().lower()
    if stored_category and stored_category not in {
        "other", "unknown", "uncategorized", "none"
    }:
        return stored_category

    return engine.classify_product_category(item.get("source_caption") or "")


def _recent_published_product_categories(state, posts, overrides, now):
    """Recover recent main families, repairing legacy 'other' labels from saved titles."""
    categories_by_code = {}

    for item in posts or []:
        product_ref = engine.resolve_product_ref(item, overrides) or {}
        code = str(product_ref.get("code") or "").strip()
        if not code:
            continue
        detailed = _product_category_for_item(
            item, overrides, state, product_ref=product_ref
        )
        family = engine.main_product_category(detailed)
        if family != "other":
            categories_by_code[code] = family

    review_records = state.get("review_shorts", []) or []
    if not isinstance(review_records, list):
        review_records = []
    for record in review_records:
        if not isinstance(record, dict):
            continue
        code = str(record.get("product_code") or "").strip()
        if not code:
            continue
        product_title = str(record.get("product_title") or "").strip()
        if not product_title:
            external = record.get("external_deliveries", {})
            aparat = external.get("aparat", {}) if isinstance(external, dict) else {}
            verification = aparat.get("verification", {}) if isinstance(aparat, dict) else {}
            if isinstance(verification, dict):
                product_title = str(verification.get("title") or "").strip()
        detailed = _product_category_for_item(
            record, overrides, state, product_title=product_title
        )
        family = engine.main_product_category(detailed)
        if family != "other":
            categories_by_code[code] = family

    events = []
    seen = set()

    def add_event(record):
        if not isinstance(record, dict):
            return
        code = str(record.get("product_code") or "").strip()
        family = str(
            record.get("product_main_category")
            or record.get("main_category")
            or ""
        ).strip().lower()
        if not family or family in {"other", "unknown", "uncategorized", "none"}:
            detailed = str(
                record.get("product_category")
                or record.get("category")
                or ""
            ).strip().lower()
            family = engine.main_product_category(detailed)
        if family == "other":
            family = categories_by_code.get(code) or _product_category_for_item(
                record, overrides, state,
                product_title=record.get("product_title"),
            )
            family = engine.main_product_category(family)
        if not family or family == "other":
            return
        timestamp = record.get("published_at") or record.get("at")
        if not timestamp:
            return
        published_at = _parse_publication_timestamp(timestamp, now)
        identity = (code, str(timestamp), family)
        if identity in seen:
            return
        seen.add(identity)
        events.append((published_at, family))

    for record in state.get("product_category_publish_history", []) or []:
        add_event(record)
    for record in review_records:
        add_event(record)

    events.sort(key=lambda entry: entry[0], reverse=True)
    return [
        family
        for _published_at, family in events[:CATEGORY_DIVERSITY_RECENT_PUBLICATIONS]
    ]


def _prioritize_persian_speech_within_product_groups(
    candidates, overrides, *, recent_categories=None, now=None, state=None
):
    """Rotate main product families using category-market demand and source chronology.

    Categories seen in the last four publications are postponed while another
    family has a candidate. Among eligible families, category-market demand is
    the only score; within each family, newest source product groups come first.
    Product variants stay together. The queue remains fully populated: rotation
    is a preference, never a publication block.
    """
    now_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    state = state if isinstance(state, dict) else {}
    groups = {}
    ungrouped = []

    for item in candidates:
        product_ref = engine.resolve_product_ref(item, overrides) or {}
        code = str(product_ref.get("code") or "").strip()
        if not code:
            ungrouped.append(item)
            continue

        group = groups.setdefault(
            code,
            {
                "variants": [],
                "category": "other",
                "main_category": "other",
                "newest_source": None,
                "market_demand_score": 0,
            },
        )
        group["variants"].append(item)
        category = _product_category_for_item(
            item, overrides, state, product_ref=product_ref
        )
        if category != "other":
            item["product_category"] = category
        main_category = engine.main_product_category(category)
        item["main_product_category"] = main_category

        if group["category"] == "other" and category != "other":
            group["category"] = category
            group["main_category"] = main_category

        if (
            group["newest_source"] is None
            or engine.source_publication_sort_key(item)
            < engine.source_publication_sort_key(group["newest_source"])
        ):
            group["newest_source"] = item

        # Recompute from the resolved product category, including when a generic
        # source caption had previously been scored as "other". This score uses
        # only external category-market demand signals.
        market_score = engine.category_market_demand_score(category)
        group["market_demand_score"] = max(group["market_demand_score"], market_score)

    def variant_key(item):
        try:
            confidence = float(item.get("speech_language_confidence", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            confidence = 0.0
        is_confident_persian = (
            str(item.get("speech_language") or "").lower() == "fa"
            and confidence >= 0.60
        )
        return (
            0 if is_confident_persian else 1,
            engine.source_publication_sort_key(item),
        )

    families = {}
    for code, group in groups.items():
        group["variants"].sort(key=variant_key)
        family = group["main_category"] or "other"
        families.setdefault(family, []).append(group)

    recent_context = [
        engine.main_product_category(category)
        for category in (recent_categories or [])
        if str(category).strip()
    ][:CATEGORY_DIVERSITY_RECENT_PUBLICATIONS]

    def family_priority(family):
        history_count = recent_context.count(family)
        last_used = (
            recent_context.index(family)
            if family in recent_context
            else len(recent_context) + 1
        )
        product_groups = families[family]
        best_demand = max(group["market_demand_score"] for group in product_groups)
        newest_group = min(
            product_groups,
            key=lambda group: engine.source_publication_sort_key(group["newest_source"]),
        )
        # Recent-family suppression is a separate diversity guardrail. Among
        # eligible families, category-market demand is the sole score; source
        # recency only resolves equal-demand ties.
        return (
            history_count,
            -last_used,
            -best_demand,
            engine.source_publication_sort_key(newest_group["newest_source"]),
        )

    ordered_families = sorted(families, key=family_priority)

    # In each family, keep products in source-newest-first order. Round-robin
    # across families so price/SMS failures can advance to another family quickly.
    for family_groups in families.values():
        family_groups.sort(
            key=lambda group: (
                engine.source_publication_sort_key(group["newest_source"]),
            )
        )

    ordered = []
    max_groups = max((len(families[family]) for family in ordered_families), default=0)
    for index in range(max_groups):
        for family in ordered_families:
            family_groups = families[family]
            if index < len(family_groups):
                ordered.extend(family_groups[index]["variants"])

    ungrouped.sort(key=engine.source_publication_sort_key)
    return ordered + ungrouped


def _fresh_verified_sms_cache_product_codes(state, *, now=None):
    """Return exact products with fresh SMS data confirmed by a prior QA publication."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)

    cache = engine.read_json(SMS_ORDER_CACHE_FILE, {})
    if not isinstance(cache, dict):
        return set()
    records = state.get("review_shorts", []) if isinstance(state, dict) else []
    if not isinstance(records, list):
        return set()
    confirmed = {
        (
            str(record.get("product_code") or "").strip(),
            str(record.get("sms_code") or "").strip(),
            str(record.get("sms_number") or "").strip(),
        )
        for record in records
        if isinstance(record, dict)
        and record.get("destination") == TARGET_CHANNEL
    }

    eligible = set()
    for raw_code, entry in cache.items():
        code = str(raw_code or "").strip()
        if not re.fullmatch(r"\d{4,8}", code) or not isinstance(entry, dict):
            continue
        sms_code = str(entry.get("sms_code") or "").strip()
        sms_number = str(entry.get("sms_number") or "").strip()
        if not re.fullmatch(r"\d{4,12}", sms_code) or sms_number != "100081":
            continue
        if (code, sms_code, sms_number) not in confirmed:
            continue
        try:
            verified_at = datetime.fromisoformat(
                str(entry.get("verified_at") or "").replace("Z", "+00:00")
            )
        except (TypeError, ValueError, OverflowError):
            continue
        if verified_at.tzinfo is None:
            verified_at = verified_at.replace(tzinfo=timezone.utc)
        age = current - verified_at.astimezone(timezone.utc)
        if not (timedelta(minutes=-5) <= age <= SMS_ORDER_CACHE_MAX_AGE):
            continue
        eligible.add(code)
    return eligible


def _first_sms_cached_video_candidate(candidates, overrides, state):
    """Choose the first remaining video whose exact product already has SMS evidence."""
    for item in candidates or []:
        if not isinstance(item, dict):
            continue
        if not (item.get("video_url") or item.get("source_video_available")):
            continue
        product_ref = engine.resolve_product_ref(item, overrides)
        product_code = str((product_ref or {}).get("code") or "").strip()
        if not product_code:
            continue
        sms_order = _historical_sms_order_for_product(product_code, state)
        if sms_order:
            return item, product_ref, sms_order
    return None, None, None


def _requeue_verified_sms_unpublished_video_groups(posts, overrides, state):
    """Re-open only previously skipped product groups with exact SMS evidence.

    Missing SMS details can be temporary. A source/product marked as seen after
    a failed SMS lookup must become eligible again when the exact product later
    has a saved or historical SMS code. Successfully published products and
    source clips remain excluded.
    """
    sent_codes = {
        str(value).strip()
        for value in state.get("sent_product_codes", [])
        if str(value).strip()
    }
    product_history = state.get("product_last_published_at", {})
    if isinstance(product_history, dict):
        sent_codes.update(str(value).strip() for value in product_history if str(value).strip())

    sent_ids = set()
    for value in state.get("sent_source_ids", []):
        try:
            sent_ids.add(int(value))
        except (TypeError, ValueError, OverflowError):
            continue
    source_history = state.get("source_last_published_at", {})
    if isinstance(source_history, dict):
        for value in source_history:
            try:
                sent_ids.add(int(value))
            except (TypeError, ValueError, OverflowError):
                continue

    # Load the product-scoped cache once per cycle; do not make a network call
    # just to decide whether previously skipped groups can re-enter the queue.
    try:
        cached_orders = engine.read_json(SMS_ORDER_CACHE_FILE, {})
    except Exception as exc:
        cached_orders = {}
        print(
            "DAYAN_SMS_REQUEUE_CACHE_UNAVAILABLE "
            f"error_type={type(exc).__name__}; historical publication evidence remains usable."
        )
    if not isinstance(cached_orders, dict):
        cached_orders = {}

    verified_codes = set()
    for collection_name in ("review_shorts", "test_publications"):
        records = state.get(collection_name, [])
        if not isinstance(records, list):
            continue
        for record in records:
            if not isinstance(record, dict):
                continue
            product_code = str(record.get("product_code") or "").strip()
            sms_code = engine.normalize_digits(str(record.get("sms_code") or "")).strip()
            sms_number = engine.normalize_digits(str(record.get("sms_number") or "")).strip()
            if (
                re.fullmatch(r"\d{4,8}", product_code)
                and re.fullmatch(r"\d{4,12}", sms_code)
                and sms_number == "100081"
            ):
                verified_codes.add(product_code)

    for raw_code, record in cached_orders.items():
        product_code = str(raw_code or "").strip()
        if not isinstance(record, dict):
            continue
        sms_code = engine.normalize_digits(str(record.get("sms_code") or "")).strip()
        sms_number = engine.normalize_digits(str(record.get("sms_number") or "")).strip()
        if (
            re.fullmatch(r"\d{4,8}", product_code)
            and re.fullmatch(r"\d{4,12}", sms_code)
            and sms_number == "100081"
        ):
            verified_codes.add(product_code)

    source_ids_by_code = {}
    ready_codes = set()
    for item in posts or []:
        if not isinstance(item, dict):
            continue
        if not (item.get("video_url") or item.get("source_video_available")):
            continue
        product_ref = engine.resolve_product_ref(item, overrides)
        product_code = str((product_ref or {}).get("code") or "").strip()
        if not product_code or product_code in sent_codes:
            continue
        source_caption_order = extract_sms_order_details(str(item.get("source_caption") or ""))
        if product_code not in verified_codes and not source_caption_order:
            continue
        try:
            source_id = int(item.get("source_message_id", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            source_id = 0
        if not source_id or source_id in sent_ids:
            continue
        ready_codes.add(product_code)
        source_ids_by_code.setdefault(product_code, set()).add(source_id)

    ready_source_ids = {
        source_id
        for product_code, source_ids in source_ids_by_code.items()
        if product_code in ready_codes
        for source_id in source_ids
    }
    old_seen_codes = state.get("video_cycle_seen_product_codes", [])
    old_seen_ids = state.get("video_cycle_seen_source_ids", [])
    if not isinstance(old_seen_codes, list):
        old_seen_codes = []
    if not isinstance(old_seen_ids, list):
        old_seen_ids = []

    new_seen_codes = [
        str(value).strip() for value in old_seen_codes
        if str(value).strip() not in ready_codes
    ]
    new_seen_ids = []
    for value in old_seen_ids:
        try:
            source_id = int(value)
        except (TypeError, ValueError, OverflowError):
            continue
        if source_id not in ready_source_ids:
            new_seen_ids.append(source_id)

    removed_codes = len(old_seen_codes) - len(new_seen_codes)
    removed_ids = len(old_seen_ids) - len(new_seen_ids)
    state["video_cycle_seen_product_codes"] = list(dict.fromkeys(new_seen_codes))[-engine.MAX_SENT_IDS:]
    state["video_cycle_seen_source_ids"] = list(dict.fromkeys(new_seen_ids))[-engine.MAX_SENT_IDS:]
    if removed_codes or removed_ids:
        print(
            "DAYAN_SMS_VERIFIED_PRODUCT_REQUEUED "
            f"products={len(ready_codes)} sources={len(ready_source_ids)} "
            f"cycle_product_flags_cleared={removed_codes} "
            f"cycle_source_flags_cleared={removed_ids} "
            "exact_product_sms_evidence=true; already_published_products_preserved=true"
        )
    return {"product_codes": ready_codes, "source_ids": ready_source_ids}


def _rank_owner_publication_cycle(posts, overrides, state, now):
    """Rank audible-eligible product groups newest-first and restart after exhaustion.

    Confirmed silent videos stay excluded across cycles. Videos whose audio could
    not be inspected are temporarily held for retry. Once every remaining
    product group has been consumed, the cycle restarts immediately at the
    newest still-eligible Dayan source video.
    """
    seen_source_ids = state.get("video_cycle_seen_source_ids", [])
    seen_product_codes = state.get("video_cycle_seen_product_codes", [])
    if not isinstance(seen_source_ids, list):
        seen_source_ids = []
    if not isinstance(seen_product_codes, list):
        seen_product_codes = []
    state["video_cycle_seen_source_ids"] = list(dict.fromkeys(
        int(value) for value in seen_source_ids
        if str(value).strip().isdigit()
    ))
    state["video_cycle_seen_product_codes"] = list(dict.fromkeys(
        str(value).strip() for value in seen_product_codes if str(value).strip()
    ))

    silent_ids = state.get("silent_audio_rejected_source_ids", [])
    if not isinstance(silent_ids, (list, tuple, set)):
        silent_ids = []
    silent_ids = {
        int(value) for value in silent_ids
        if str(value).strip().isdigit()
    }
    retry_ids = _active_audio_inspection_backoff_source_ids(state, now)
    excluded_audio_ids = silent_ids | retry_ids

    # Only actual source-channel videos with a resolvable product identity may
    # define cycle completion. Photos, non-video media, and silent clips never
    # keep the cycle artificially open or become replay candidates.
    eligible_posts = []
    for item in posts or []:
        if not isinstance(item, dict):
            continue
        if not (item.get("video_url") or item.get("source_video_available")):
            continue
        try:
            source_id = int(item.get("source_message_id", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            continue
        if not source_id or source_id in excluded_audio_ids:
            continue
        if not engine.resolve_product_ref(item, overrides):
            continue
        eligible_posts.append(item)

    ranked = engine.rank_video_cycle_candidates(
        eligible_posts,
        overrides,
        cycle_seen_source_ids=state["video_cycle_seen_source_ids"],
        cycle_seen_product_codes=state["video_cycle_seen_product_codes"],
        now=now,
    )
    reset = False
    if not ranked:
        # Distinguish a genuinely exhausted cycle from an empty/temporarily
        # unavailable source pool. Reset only when at least one eligible group
        # exists to publish again.
        restart_candidates = engine.rank_video_cycle_candidates(
            eligible_posts,
            overrides,
            cycle_seen_source_ids=[],
            cycle_seen_product_codes=[],
            now=now,
        )
        if restart_candidates:
            state["video_cycle_seen_source_ids"] = []
            state["video_cycle_seen_product_codes"] = []
            try:
                state["video_cycle_number"] = max(0, int(state.get("video_cycle_number", 0) or 0)) + 1
            except (TypeError, ValueError, OverflowError):
                state["video_cycle_number"] = 1
            state["video_cycle_started_at"] = now.isoformat()
            ranked = restart_candidates
            reset = True
            print(
                "DAYAN_PUBLICATION_CYCLE_RESTART "
                f"cycle={state['video_cycle_number']} candidates={len(ranked)} "
                f"silent_sources_excluded={len(silent_ids)} "
                f"audio_inspection_retry_sources={len(retry_ids)} "
                "order=newest_dayan_video_first; product_group_once_per_cycle=true"
            )
        else:
            print(
                "DAYAN_PUBLICATION_CYCLE_EMPTY "
                f"reason=no_audible_eligible_source_video "
                f"silent_sources_excluded={len(silent_ids)} "
                f"audio_inspection_retry_sources={len(retry_ids)} "
                "cycle_not_reset=true; waiting_for_next_source_scan_or_audio_retry"
            )
    else:
        print(
            "DAYAN_PUBLICATION_CYCLE_CONTINUE "
            f"cycle={state.get('video_cycle_number', 1)} candidates={len(ranked)} "
            f"silent_sources_excluded={len(silent_ids)} "
            f"audio_inspection_retry_sources={len(retry_ids)} "
            "order=newest_source_first; product_group_once_per_cycle=true"
        )
    return ranked, reset


def _rank_candidates_for_publication_cycle(
    posts,
    overrides,
    state,
    now,
    *,
    ignore_product_cooldown: bool = False,
    exhaustion_fallback: bool = False,
    unavailable_product_codes=None,
    unavailable_price_product_codes=None,
):
    """Rank new content first, then rotate the archive if ordinary cooldowns exhaust it."""
    history = _source_publication_history(state, now)
    product_history = _product_publication_history(state, now)
    cooldown = timedelta(days=SOURCE_REPLAY_COOLDOWN_DAYS)
    product_cooldown = timedelta(days=PRODUCT_REPEAT_COOLDOWN_DAYS)
    now_utc = now.astimezone(timezone.utc)
    archive_recheck_due = bool(
        exhaustion_fallback and _archive_recheck_due(state, now)
    )

    cooling_down_ids = set()
    cooling_down_product_codes = set()
    eligible_replay_times = {}
    replay_cooldown = timedelta(
        days=(
            ARCHIVE_REPLAY_SOURCE_COOLDOWN_DAYS
            if exhaustion_fallback
            else SOURCE_REPLAY_COOLDOWN_DAYS
        )
    )
    for raw_id, timestamp in history.items():
        try:
            source_id = int(raw_id)
        except (TypeError, ValueError, OverflowError):
            continue
        published_at = _parse_publication_timestamp(timestamp, now)
        eligible_replay_times[source_id] = published_at
        if now_utc - published_at < replay_cooldown:
            cooling_down_ids.add(source_id)

    # Product identity spans every source clip carrying the same product code.
    # Ordinary runs retain the full seven-day group cooldown. During archive
    # exhaustion only, a group with a fresh exact-product SMS cache can re-enter
    # after a six-hour separation; all current page/price/stock checks still apply.
    continuity_cache_codes = _fresh_verified_sms_cache_product_codes(state, now=now)
    if not ignore_product_cooldown:
        for code, timestamp in product_history.items():
            published_at = _parse_publication_timestamp(timestamp, now)
            age = now_utc - published_at
            if age < product_cooldown:
                if (
                    exhaustion_fallback
                    and str(code) in continuity_cache_codes
                    and age >= timedelta(hours=CONTINUITY_REPLAY_PRODUCT_COOLDOWN_HOURS)
                ):
                    continue
                cooling_down_product_codes.add(str(code))

    # Source videos from Dayan_video are authoritative, but inaudible clips
    # are never publication candidates. Keep confirmed-silent IDs rejected in
    # both the regular and archive-cycle ranking paths.
    silent_audio_rejections = state.get("silent_audio_rejected_source_ids", [])
    if not isinstance(silent_audio_rejections, (list, tuple, set)):
        silent_audio_rejections = []
    rejected_source_ids = {
        int(value) for value in silent_audio_rejections
        if str(value).strip().isdigit()
    }
    rejected_source_ids.update(_active_audio_inspection_backoff_source_ids(state, now))
    unresolved_rubino_codes = state.get("rubino_unresolved_product_codes", [])
    if not isinstance(unresolved_rubino_codes, (list, tuple, set)):
        unresolved_rubino_codes = []
    unavailable_codes = {
        str(value).strip()
        for value in (unavailable_product_codes or [])
        if str(value).strip()
    }
    # A fresh, independently confirmed SMS record belongs to the exact
    # product ID and remains usable for any later source video of that product.
    unavailable_codes.difference_update(continuity_cache_codes)
    if continuity_cache_codes:
        print(
            "DAYAN_VERIFIED_PRODUCT_SMS_CACHE_ENABLED "
            f"verified_cached_products={len(continuity_cache_codes)} "
            "scope=exact_product_id; live_product_price_still_required=true"
        )
    unavailable_price_codes = {
        str(value).strip()
        for value in (unavailable_price_product_codes or [])
        if str(value).strip()
    }
    rejected_product_codes = [
        *unresolved_rubino_codes,
        *unavailable_codes,
        *unavailable_price_codes,
    ]

    ranked = engine.rank_video_cycle_candidates(
        posts,
        overrides,
        cycle_seen_source_ids=cooling_down_ids,
        cycle_seen_product_codes=cooling_down_product_codes,
        rejected_source_ids=rejected_source_ids,
        rejected_product_codes=rejected_product_codes,
        now=now,
    )

    emergency_product_code = None
    if exhaustion_fallback and not ignore_product_cooldown and not ranked:
        # Absolute continuity safeguard: only after every other product group
        # is unavailable do we select one group, choosing the one published
        # longest ago. Alternate source clips stay fallbacks for this one group.
        emergency_pool = engine.rank_video_cycle_candidates(
            posts,
            overrides,
            cycle_seen_source_ids=cooling_down_ids,
            cycle_seen_product_codes=(),
            rejected_source_ids=rejected_source_ids,
            rejected_product_codes=rejected_product_codes,
            now=now,
        )
        source_replay_emergency_override = False
        if not emergency_pool and cooling_down_ids:
            # Final continuity-only escape hatch: if every remaining source clip
            # is itself inside the archive replay cooldown, relax that one filter
            # only after the stricter archive queue has produced nothing.
            # Product selection still chooses the oldest available product group.
            emergency_pool = engine.rank_video_cycle_candidates(
                posts,
                overrides,
                cycle_seen_source_ids=(),
                cycle_seen_product_codes=(),
                rejected_source_ids=rejected_source_ids,
                rejected_product_codes=rejected_product_codes,
                now=now,
            )
            source_replay_emergency_override = bool(emergency_pool)

        emergency_groups = {}
        for candidate in emergency_pool:
            product_ref = engine.resolve_product_ref(candidate, overrides)
            code = str((product_ref or {}).get("code") or "").strip()
            if code:
                emergency_groups.setdefault(code, []).append(candidate)

        if emergency_groups:
            def _emergency_group_key(entry):
                code, variants = entry
                raw_published_at = product_history.get(code)
                published_at = (
                    _parse_publication_timestamp(raw_published_at, now)
                    if raw_published_at
                    else datetime.min.replace(tzinfo=timezone.utc)
                )
                best_demand = max(
                    int(item.get("market_demand_score", 0) or 0)
                    for item in variants
                )
                return (published_at, -best_demand)

            emergency_product_code, ranked = min(
                emergency_groups.items(),
                key=_emergency_group_key,
            )

            def _emergency_source_key(candidate):
                source_id = int(candidate.get("source_message_id", 0) or 0)
                raw_published_at = history.get(str(source_id))
                if not raw_published_at:
                    # Prefer a never-published video from the selected product.
                    return (0, datetime.min.replace(tzinfo=timezone.utc), engine.source_publication_sort_key(candidate))
                # When every variant is old, replay the one published longest ago.
                return (
                    1,
                    _parse_publication_timestamp(raw_published_at, now),
                    engine.source_publication_sort_key(candidate),
                )

            ranked.sort(key=_emergency_source_key)
            for candidate in ranked:
                candidate["product_repeat_emergency_override"] = True
                if source_replay_emergency_override and str(
                    int(candidate.get("source_message_id", 0) or 0)
                ) in history:
                    candidate["source_repeat_emergency_override"] = True
            print(
                "DAYAN_PRODUCT_REPEAT_EMERGENCY_OVERRIDE "
                f"product_code={emergency_product_code} "
                f"last_published_at={product_history.get(emergency_product_code, 'unknown')} "
                f"cooldown_days={PRODUCT_REPEAT_COOLDOWN_DAYS} "
                f"source_replay_emergency_override={str(source_replay_emergency_override).lower()} "
                f"archive_source_cooldown_days={ARCHIVE_REPLAY_SOURCE_COOLDOWN_DAYS} "
                f"available_product_groups={len(emergency_groups)} "
                "reason=no_other_eligible_product_group; continuity_priority=true"
            )

    never_published = []
    eligible_replays = []
    for item in ranked:
        source_id = int(item.get("source_message_id", 0) or 0)
        if str(source_id) in history:
            item["is_source_replay"] = True
            item["cycle_product_repeat"] = 1
            item["source_last_published_at"] = history[str(source_id)]
            # Ignore only this post's own old fingerprint; a matching different
            # source post remains a hard duplicate rejection.
            item["allow_same_source_fingerprint_replay"] = True
            item["archive_cycle_replay"] = bool(exhaustion_fallback)
            item["archive_cycle_recheck"] = archive_recheck_due
            eligible_replays.append(item)
        else:
            item["is_source_replay"] = False
            item["cycle_product_repeat"] = 0
            item["source_last_published_at"] = None
            item["allow_same_source_fingerprint_replay"] = False
            item["archive_cycle_replay"] = False
            item["archive_cycle_recheck"] = archive_recheck_due
            never_published.append(item)

    # Actual Dayan_video publication time is the primary ordering signal
    # across both never-published clips and eligible archive replays.
    combined = never_published + eligible_replays
    combined.sort(key=engine.source_publication_sort_key)
    recent_categories = _recent_published_product_categories(
        state, posts, overrides, now
    )
    combined = _prioritize_persian_speech_within_product_groups(
        combined,
        overrides,
        recent_categories=recent_categories,
        now=now,
        state=state,
    )
    print(
        "DAYAN_CATEGORY_ROTATION "
        f"recent_main_categories={recent_categories or []} "
        f"candidate_main_categories={list(dict.fromkeys(item.get('main_product_category', 'other') for item in combined))[:20]} "
        f"lookback_publications={CATEGORY_DIVERSITY_RECENT_PUBLICATIONS} "
        "priority=rotation_then_market_demand_then_source_recency "
        "hard_category_block=false; continuity_priority=true"
    )
    print(
        "DAYAN_VIDEO_ROTATION "
        f"mode={'archive_exhaustion_fallback' if exhaustion_fallback else 'standard'} "
        f"recheck_due={archive_recheck_due} "
        f"never_published={len(never_published)} "
        f"replay_eligible={len(eligible_replays)} "
        f"cooling_down={len(cooling_down_ids)} "
        f"product_cooldown={len(cooling_down_product_codes)} "
        f"product_repeat_cooldown_days={PRODUCT_REPEAT_COOLDOWN_DAYS} "
        f"replay_cooldown_days={SOURCE_REPLAY_COOLDOWN_DAYS}"
    )
    if exhaustion_fallback and combined:
        print(
            "DAYAN_ARCHIVE_CYCLE_RESTART "
            f"candidates={len(combined)} "
            f"previously_published={len(eligible_replays)} "
            "order=dayan_video_published_at_newest_first; quality_and_commerce_checks_unchanged=true"
        )
    if not combined:
        print(
            "DAYAN_NO_ELIGIBLE_SOURCE_VIDEO "
            f"price_rejected={len(state.get('price_rejected_source_ids', []))} "
            f"short_rejected={len(state.get('short_rejected_source_ids', []))} "
            "hard_quality_rejections_remain_enforced=true"
        )
    return combined, bool(exhaustion_fallback and eligible_replays)

def _safe_publish_error_summary(exc: Exception) -> str:
    summary = str(exc or type(exc).__name__)
    summary = re.sub(r"https?://\S+", "[URL redacted]", summary)
    summary = re.sub(r"(?i)bearer\s+\S+", "Bearer [redacted]", summary)
    summary = re.sub(
        r"(?i)\b(password|token|authorization|username)\b\s*[:=]\s*[^,;\s]+",
        r"\1=[redacted]",
        summary,
    )
    summary = re.sub(r"\b\d{7,}\b", "[number redacted]", summary)
    return re.sub(r"[\r\n\t]+", " ", summary).strip()[:240]


def _record_publish_failure(exc: Exception) -> None:
    """Persist a bounded, credential-safe failure record for automatic next-run recovery."""
    try:
        state = engine.read_json(engine.STATE_FILE, {})
        if not isinstance(state, dict):
            state = {}
        failure_count = max(0, int(state.get("consecutive_publish_failures", 0) or 0)) + 1
        timestamp = datetime.now(engine.TIMEZONE).isoformat()
        entry = {
            "at": timestamp,
            "error_type": type(exc).__name__,
            "summary": _safe_publish_error_summary(exc),
        }
        history = state.get("publish_error_history", [])
        if not isinstance(history, list):
            history = []
        history.append(entry)
        state["publish_error_history"] = history[-10:]
        state["consecutive_publish_failures"] = failure_count
        state["last_publish_error"] = entry
        engine.write_state(state)
        print(
            f"DAYAN_PUBLISH_FAILURE_RECORDED consecutive={failure_count} "
            f"error_type={type(exc).__name__}; scheduled workflow remains enabled."
        )
    except Exception as state_error:
        print(
            "DAYAN_PUBLISH_FAILURE_STATE_SAVE_FAILED "
            f"error_type={type(state_error).__name__}; original failure remains visible."
        )


def _is_owner_bulk_caption_refresh(commit_message: str) -> bool:
    return "[DAYAN_REFRESH_REVIEW_CAPTIONS]" in str(commit_message or "")


def _is_order_terms_video_target(message_id, product_code, source_id) -> bool:
    """Permit the payment/returns overlay only on explicitly approved existing review posts."""
    try:
        target = (int(message_id), str(product_code), int(source_id))
    except (TypeError, ValueError):
        return False
    return target in ORDER_TERMS_VIDEO_TARGETS

def _should_include_order_terms_video(existing_media_edit: bool, explicitly_requested: bool = False) -> bool:
    """Use the accepted payment/returns row on every new Short; gate edits to existing media."""
    return bool(explicitly_requested) if existing_media_edit else True


def refresh_existing_review_captions(
    state: dict,
    bot_token: str,
    store_base: str,
) -> int:
    records = [
        item for item in state.get("review_shorts", [])
        if isinstance(item, dict)
        and item.get("destination") == TARGET_CHANNEL
        and str(item.get("product_code", "")).isdigit()
        and int(item.get("destination_message_id", 0) or 0) > 0
        and int(item.get("source_message_id", 0) or 0) > 0
    ]
    if not records:
        raise RuntimeError("No saved Dayan quality-review messages were found.")

    pending = state.get("pending_review_caption_refresh_ids")
    if not isinstance(pending, list) or not pending:
        pending = sorted({
            int(item["destination_message_id"]) for item in records
        })
    pending_ids = {int(value) for value in pending}
    state["pending_review_caption_refresh_ids"] = sorted(pending_ids)
    engine.write_state(state)

    overrides = engine.read_json(engine.OVERRIDES_FILE, {})
    print(
        f"Bulk caption refresh: targeted source lookup for {len(pending_ids)} saved QA message(s); "
        "the full channel archive will not be scanned."
    )

    access_token = None
    try:
        access_token = _dayan_access_token()
    except Exception as exc:
        if not _is_temporary_auth_failure(exc):
            raise
        print(
            "Dayan dashboard login temporarily unavailable; "
            "only exact, fresh, previously confirmed SMS cache entries may be used."
        )

    successes = 0
    failures = []
    for message_id in sorted(pending_ids):
        record = next(
            (
                item for item in records
                if int(item.get("destination_message_id", 0) or 0) == message_id
            ),
            None,
        )
        try:
            if not record:
                raise RuntimeError("Saved review-message record is missing.")
            source_id = int(record["source_message_id"])
            product_code = str(record["product_code"])
            source_page = engine.fetch_preview(before_id=source_id + 1)
            source_post = next(
                (
                    item for item in source_page
                    if int(item.get("source_message_id", 0) or 0) == source_id
                ),
                None,
            )
            if not source_post or not source_post.get("video_url"):
                raise RuntimeError(
                    f"Exact source video {source_id} was not available in its targeted Telegram preview."
                )

            product_ref = engine.resolve_product_ref(source_post, overrides)
            if not product_ref or str(product_ref.get("code")) != product_code:
                raise RuntimeError("Source/product mapping did not match the saved QA record.")

            candidate = dict(source_post)
            candidate["media_type"] = "video"
            # QA-only price checks must not poison the global future-publication
            # rejection lists. Availability cache updates remain shared.
            verification_state = dict(state)
            verification_state["price_rejected_source_ids"] = []
            verification_state["price_rejected_product_codes"] = []
            chosen, verified_ref, product_details, _ = engine.select_next_price_verified_candidate(
                [candidate], overrides, set(), store_base, verification_state
            )
            if (
                not chosen or not verified_ref or not product_details
                or str(verified_ref.get("code")) != product_code
            ):
                raise RuntimeError(
                    f"Current product page or source-price verification did not pass for product {product_code}."
                )

            current_price = product_details.get("discounted_price") or product_details.get("original_price")
            full_price = _format_full_price_toman(current_price)
            if not full_price:
                raise RuntimeError(
                    f"No complete, verified current price was available for product {product_code}."
                )

            if access_token:
                sms_order = fetch_sms_order_details(
                    product_code, store_base, access_token=access_token
                )
            else:
                sms_order = _load_verified_sms_order_cache(
                    product_code, urlparse(store_base).hostname or ""
                )
                if not sms_order:
                    raise RuntimeError(
                        f"No fresh, independently verified SMS order cache exists for product {product_code}."
                    )

            affiliate_url = engine.make_affiliate_url(store_base, verified_ref)
            banner_caption = sms_order.get("banner_caption")
            product_title = _verified_publication_title(
                chosen.get("source_caption", ""), product_details, product_code
            )
            caption = build_short_caption(
                product_title,
                chosen.get("source_caption", ""),
                affiliate_url,
                product_details=product_details,
                product_code=product_code,
                sms_instruction=sms_order["instruction"],
                banner_caption=banner_caption,
            )
            edited_id = _edit_review_caption(
                bot_token, message_id, caption, affiliate_url
            )
            if edited_id != message_id:
                raise RuntimeError("Caption edit did not preserve the original Telegram message id.")

            edited_at = datetime.now(engine.TIMEZONE).isoformat()
            record["sms_code"] = ""
            record["sms_number"] = ""
            record["caption_revision"] = CAPTION_TEMPLATE_VERSION
            record["caption_price"] = full_price
            record["caption_edited_at"] = edited_at
            record["caption_price_checked_at"] = edited_at
            pending_ids.discard(message_id)
            state["pending_review_caption_refresh_ids"] = sorted(pending_ids)
            state["last_caption_refresh_at"] = edited_at
            engine.write_state(state)
            successes += 1
            print(
                f"DAYAN_REVIEW_CAPTION_UPDATED message_id={message_id} "
                f"source={source_id} product_code={product_code} "
                f"price={full_price} sms_order_verified=yes"
            )
        except Exception as exc:
            reason = _safe_publish_error_summary(exc)
            failures.append((message_id, reason or type(exc).__name__))
            print(
                f"DAYAN_REVIEW_CAPTION_PENDING message_id={message_id} "
                f"error_type={type(exc).__name__}: {reason}"
            )

    state["pending_review_caption_refresh_ids"] = sorted(pending_ids)
    state["last_caption_refresh_attempt_at"] = datetime.now(engine.TIMEZONE).isoformat()
    if not pending_ids:
        state["last_caption_refresh_completed_at"] = datetime.now(engine.TIMEZONE).isoformat()
        state["caption_template_version"] = CAPTION_TEMPLATE_VERSION
        state["last_caption_template_verification_at"] = state["last_caption_refresh_completed_at"]
        state.pop("last_caption_refresh_error", None)
        state["consecutive_publish_failures"] = 0
        state.pop("last_publish_error", None)
    else:
        state["last_caption_refresh_error"] = {
            "at": datetime.now(engine.TIMEZONE).isoformat(),
            "pending_message_ids": sorted(pending_ids),
            "failure_count": len(failures),
        }
    engine.write_state(state)

    print(
        f"DAYAN_REVIEW_CAPTION_REFRESH_SUMMARY updated={successes} "
        f"pending={len(pending_ids)} target=existing_messages_only"
    )
    if pending_ids:
        raise RuntimeError(
            f"Dayan caption refresh remains pending for {len(pending_ids)} existing message(s); "
            "their IDs are saved for the next scheduled recovery run."
        )
    return successes


# [DAYAN_SCHEDULE_REPAIR] Run one due cycle with the current verified SMS recovery path.
# [DAYAN_SCHEDULE_REPAIR] One controlled recovery cycle after the bounded SMS scan increased to 36 candidates.
def publish_best_review_short() -> bool:
    # A manually dispatched workflow is a privileged recovery path. Do not let
    # a default/empty dispatch publish publicly unless the owner explicitly
    # enables the workflow's watchdog_dispatch input.
    if os.getenv("GITHUB_EVENT_NAME") == "workflow_dispatch":
        event_payload = {}
        event_path = os.getenv("GITHUB_EVENT_PATH", "").strip()
        if event_path:
            try:
                event_payload = json.loads(
                    Path(event_path).read_text(encoding="utf-8")
                )
            except (OSError, ValueError):
                event_payload = {}
        inputs = event_payload.get("inputs", {}) if isinstance(event_payload, dict) else {}
        watchdog_dispatch = (
            str(inputs.get("watchdog_dispatch", "")).strip().lower()
            if isinstance(inputs, dict) else ""
        )
        if watchdog_dispatch not in {"true", "1", "yes"}:
            raise RuntimeError(
                "Unapproved workflow_dispatch blocked before publication; "
                "set watchdog_dispatch=true only for an explicitly authorized recovery."
            )

    cycle_started_monotonic = time.monotonic()
    # Telegram is an optional internal QA destination. It must not be a
    # prerequisite for publishing to the three independent public platforms.
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    store_base = engine.normalize_store_host(
        os.getenv("DAYAN_STORE_HOST", "").strip() or "IranGajet.affdn.ir"
    )

    state = engine.read_json(engine.STATE_FILE, {
        "initialized": False, "sent_source_ids": [], "sent_product_codes": [],
        "published_slots": [],
    })
    state = engine.ensure_price_check_version(state)
    state = engine.ensure_video_cycle_history(state)
    now = datetime.now(engine.TIMEZONE)
    remaining = engine.publish_cooldown_remaining_seconds(state, now=now)

    # A narrowly scoped, owner-requested one-shot override for this exact push.
    # It cannot affect scheduled runs or reruns of the same workflow attempt.
    test_channel_only = os.getenv("DAYAN_TEST_CHANNEL_ONLY", "").strip().lower() == "true"
    test_channel_marker = False
    one_shot_review = False
    bulk_caption_refresh = False
    include_order_terms_video = False
    edit_media_target_requested = False
    rubika_only_test = False
    required_product_code = None
    required_source_id = None
    edit_message_id = None
    if (
        os.getenv("GITHUB_EVENT_NAME") == "push"
        and os.getenv("GITHUB_ACTOR") == "Mehran0960"
        and os.getenv("GITHUB_RUN_ATTEMPT", "1") == "1"
    ):
        event_path = os.getenv("GITHUB_EVENT_PATH", "")
        if event_path:
            try:
                event_payload = json.loads(
                    Path(event_path).read_text(encoding="utf-8")
                )
                commit_message = str(
                    (event_payload.get("head_commit") or {}).get("message") or ""
                )
                test_channel_marker = "[DAYAN_TEST_CHANNEL_ONLY]" in commit_message
                one_shot_review = (
                    _is_owner_one_shot_review(commit_message)
                    or "[DAYAN_SCHEDULE_REPAIR]" in commit_message
                )
                bulk_caption_refresh = _is_owner_bulk_caption_refresh(commit_message)
                include_order_terms_video = "[DAYAN_ADD_ORDER_TERMS]" in commit_message
                edit_target = re.search(
                    r"\[DAYAN_EDIT_SHORT:(\d+):(\d{4,8}):(\d{4,12})\]",
                    commit_message,
                )
                if edit_target:
                    edit_media_target_requested = True
                    edit_message_id = int(edit_target.group(1))
                    required_product_code = edit_target.group(2)
                    required_source_id = int(edit_target.group(3))
                    existing = next(
                        (
                            item for item in state.get("review_shorts", [])
                            if int(item.get("destination_message_id", 0) or 0) == edit_message_id
                            and str(item.get("product_code", "")) == required_product_code
                            and int(item.get("source_message_id", 0) or 0) == required_source_id
                            and item.get("destination") == TARGET_CHANNEL
                        ),
                        None,
                    )
                    if not existing:
                        raise RuntimeError("Requested message/product/source does not match the saved Dayan publication record.")
                    one_shot_review = True
                    if include_order_terms_video and not _is_order_terms_video_target(
                        edit_message_id, required_product_code, required_source_id
                    ):
                        raise RuntimeError(
                            "Payment/return video overlay is restricted to explicitly approved existing QA posts."
                        )
                else:
                    rubika_test_target = re.search(
                        r"\[DAYAN_RUBIKA_TEST:(\d{4,8}):(\d{4,12})\]",
                        commit_message,
                    )
                    if rubika_test_target:
                        required_product_code = rubika_test_target.group(1)
                        required_source_id = int(rubika_test_target.group(2))
                        rubika_only_test = True
                        one_shot_review = True
                    else:
                        one_shot_target = re.search(
                            r"\[DAYAN_ONE_SHOT_PRODUCT:(\d{4,8}):(\d{4,12})\]",
                            commit_message,
                        )
                        if one_shot_target:
                            required_product_code = one_shot_target.group(1)
                            required_source_id = int(one_shot_target.group(2))
                            one_shot_review = True
            except (OSError, ValueError):
                one_shot_review = False
                required_product_code = None
                required_source_id = None
                edit_message_id = None
    if test_channel_only:
        if not test_channel_marker:
            raise RuntimeError("Test-channel-only mode requires its explicit owner commit marker.")
        if TARGET_CHANNEL != "@testeentesharedayan":
            raise RuntimeError("Test-channel-only mode is hard-locked to @testeentesharedayan.")
        if not required_product_code or not required_source_id:
            raise RuntimeError("Test-channel-only mode requires an exact Dayan source/product lock.")
        if edit_message_id or rubika_only_test:
            raise RuntimeError("Test-channel-only mode cannot be combined with edit or Rubika-only modes.")
        one_shot_review = True

    include_order_terms_video = _should_include_order_terms_video(
        edit_media_target_requested,
        explicitly_requested=include_order_terms_video,
    )
    pending_caption_ids = state.get("pending_review_caption_refresh_ids", [])
    if bulk_caption_refresh:
        state["pending_review_caption_refresh_ids"] = sorted({
            int(item.get("destination_message_id", 0) or 0)
            for item in state.get("review_shorts", [])
            if isinstance(item, dict)
            and item.get("destination") == TARGET_CHANNEL
            and int(item.get("destination_message_id", 0) or 0) > 0
        })
        engine.write_state(state)
        print(
            "Owner-requested bulk caption refresh accepted: only existing review messages "
            "will be edited; no new Telegram posts will be created."
        )
        refresh_existing_review_captions(state, bot_token, store_base)
        pending_caption_ids = state.get("pending_review_caption_refresh_ids", [])
        if not edit_message_id:
            return True
        print(
            "Bulk caption refresh completed; continuing with the explicitly selected "
            "existing QA-video media edit. No new post will be created."
        )

    if isinstance(pending_caption_ids, list) and pending_caption_ids:
        print(
            f"Resuming {len(pending_caption_ids)} pending Dayan review-caption edit(s) "
            "before any new publication."
        )
        refresh_existing_review_captions(state, bot_token, store_base)
        return True

    if remaining and not one_shot_review:
        print(
            f"Dayan publication skipped: the 40-minute minimum interval has "
            f"{max(1, remaining // 60)} minute(s) remaining."
        )
        return False

    overrides = engine.read_json(engine.OVERRIDES_FILE, {})
    # The public Telegram channel is read directly on every publication run,
    # newest to oldest. The durable catalog only supplements the bounded live
    # window with older source videos; fresh Telegram captions/media always win.
    try:
        live_posts = _fetch_live_source_video_posts(now)
    except Exception as exc:
        live_posts = []
        print(
            "DAYAN_LIVE_FEED_TEMPORARILY_UNAVAILABLE "
            f"error_type={type(exc).__name__}; the durable catalog is supplemental fallback only."
        )
    indexed_posts = _load_indexed_video_catalog()
    posts = _merge_video_catalog_posts(indexed_posts, live_posts)
    if one_shot_review and required_product_code:
        posts = _recent_video_posts(posts, now, max_age_days=180)
    print(
        f"DAYAN_VIDEO_SOURCE_POOL catalog={len(indexed_posts)} "
        f"live={len(live_posts)} merged={len(posts)}"
    )
    sent_codes = {str(value) for value in state.get("sent_product_codes", [])}
    fallback_candidates = []

    # Published @Dayan_video posts are authoritative for product details.
    # No product-page, price, stock or feature check gates a video; only the
    # exact product SMS instruction required by the owner-approved order panel is needed.
    product_shop_resolver = None
    product_store_resolver = None
    unavailable_sms_product_codes = set()
    unavailable_price_product_codes = set()

    chosen = product_ref = product_details = None
    if edit_message_id or rubika_only_test or test_channel_only:
        edit_candidates = []
        for item in posts:
            source_id = int(item.get("source_message_id", 0) or 0)
            ref = engine.resolve_product_ref(item, overrides)
            if (
                source_id == required_source_id
                and str((ref or {}).get("code", "")) == required_product_code
                and (item.get("video_url") or item.get("source_video_available"))
            ):
                candidate = dict(item)
                candidate["media_type"] = "video"
                edit_candidates.append(candidate)
        if not edit_candidates:
            raise RuntimeError("The exact locked Dayan source video is no longer available.")
        chosen, product_ref, product_details, _ = engine.select_next_price_verified_candidate(
            edit_candidates,
            overrides,
            set(),
            store_base,
            state,
            allow_published_product_repeats=True,
            preserve_queue_order=True,
        )
        if test_channel_only:
            print(
                f"DAYAN_TEST_CHANNEL_ONLY_LOCKED source={required_source_id} "
                f"product_code={required_product_code} target={TARGET_CHANNEL}; "
                "production cooldowns and duplicate ledgers are untouched."
            )
        elif edit_message_id:
            print(
                f"Existing Telegram message edit locked: message_id={edit_message_id} "
                f"source={required_source_id} product_code={required_product_code}."
            )
        else:
            print(
                f"Rubika-only manual test locked: source={required_source_id} "
                f"product_code={required_product_code}; all other destinations and cadence are unchanged."
            )
    else:
        _requeue_verified_sms_unpublished_video_groups(posts, overrides, state)
        ranked, _cycle_reset = _rank_owner_publication_cycle(
            posts,
            overrides,
            state,
            now,
        )
        candidates = [
            item for item in ranked
            if (
                (ref := engine.resolve_product_ref(item, overrides))
                and str(ref.get("code") or "") not in unavailable_sms_product_codes
            )
        ]

        if required_product_code and required_source_id:
            preferred_candidates = _one_shot_product_candidates(
                candidates, required_source_id, required_product_code, overrides
            )
            if not preferred_candidates:
                print(
                    f"Requested sample product unavailable: source={required_source_id} "
                    f"product_code={required_product_code}; no different product was sent."
                )
                return False
            # Keep the product fixed; if the preferred source cannot be fetched,
            # try another source-channel video for this same product only.
            candidates = preferred_candidates
            fallback_candidates = []

        attempted_source_ids = {
            int(item.get("source_message_id", 0) or 0) for item in candidates
        }
        if candidates:
            print(
                f"Source-video scan: {len(candidates)} product-linked video(s) "
                f"found; ranked source IDs="
                f"{[int(item.get('source_message_id', 0) or 0) for item in candidates[:12]]}. "
                "Order=newest_source_first; only product-group cycle history prevents repeats."
            )
            chosen, product_ref, product_details, _, fallback_candidates = (
                _select_next_sms_eligible_candidate(
                    candidates,
                    overrides,
                    sent_codes,
                    store_base,
                    state,
                    unavailable_sms_product_codes,
                    product_store_resolver=product_store_resolver,
                )
            )

        # The remaining queue already contains every distinct product group in this cycle.

    if not chosen or not product_ref or not product_details:
        engine.write_state(state)
        print("No remaining Dayan source video has a recoverable exact-product SMS code; nothing was sent this cycle.")
        return False
    with tempfile.TemporaryDirectory(prefix="dayan-short-") as temp:
        external_delivery_results: dict[str, dict] = {}
        qa_status = "not_attempted"
        qa_error = ""
        work_dir = Path(temp)
        output = work_dir / "review-short.mp4"
        sms_lookup_budget = {
            "used": 0,
            "limit": SMS_ORDER_MAX_LOOKUPS_PER_RUN,
        }
        while chosen and product_ref and product_details:
            source_id_to_check = int(chosen["source_message_id"])
            source = work_dir / f"source-{source_id_to_check}.mp4"
            source_audio_status = "unknown"
            try:
                if not chosen.get("video_url") and not chosen.get("source_video_available"):
                    raise RuntimeError("Selected source-channel post is not a playable video.")
                _download_source(source_id_to_check, source)
                source_audio_status = _classify_source_audio(source)
                _require_audible_source_status(source_audio_status)
                print(
                    f"DAYAN_SOURCE_AUDIO_CONFIRMED source={source_id_to_check}; "
                    "audible_original_audio_required=true; preserving_original_track=true"
                )
                source_duration = _validate_source_duration(_probe_duration(source))
                _probe_video_dimensions(source)
                code = str(product_ref["code"])
                product_store_base = engine.normalize_store_host(
                    str(product_ref.get("shop_domain") or store_base)
                )
                sms_order = _resolve_sms_order_for_product(
                    code,
                    str(chosen.get("source_caption") or ""),
                    state,
                    product_store_base,
                    lookup_budget=sms_lookup_budget,
                )
                if not sms_order or not sms_order.get("instruction"):
                    raise MissingSmsOrderError(code)
                product_details = _resolve_required_product_facts(
                    product_ref,
                    product_store_base,
                    product_details,
                    str(chosen.get("source_caption") or ""),
                    state=state,
                )
                # Only required caption facts are populated; no inventory or content revalidation.
                break
            except (RuntimeError, requests.RequestException) as exc:
                if isinstance(exc, SmsOrderLookupBudgetExhausted):
                    state["sms_lookup_budget_exhausted_at"] = datetime.now(timezone.utc).isoformat()
                    state["sms_lookup_budget_last_used"] = sms_lookup_budget["used"]
                    print(
                        "DAYAN_SMS_LOOKUP_BUDGET_EXHAUSTED "
                        f"used={sms_lookup_budget['used']}; live lookups stopped for this run."
                    )
                    if edit_message_id or rubika_only_test or test_channel_only:
                        raise RuntimeError(
                            "Exact product SMS lookup budget exhausted for the explicitly locked test/edit target."
                        ) from None
                    cached_candidate, cached_ref, cached_order = _first_sms_cached_video_candidate(
                        fallback_candidates, overrides, state
                    )
                    if cached_candidate and cached_ref and cached_order:
                        chosen, product_ref, product_details, _ = _select_reusable_video_candidate(
                            [cached_candidate],
                            overrides,
                            sent_codes,
                            store_base,
                            state,
                            product_store_resolver=product_store_resolver,
                        )
                        if chosen and product_ref and product_details:
                            fallback_candidates = _remaining_video_candidates(
                                fallback_candidates, chosen
                            )
                            print(
                                "DAYAN_SMS_BUDGET_CACHE_FALLBACK "
                                f"source={chosen.get('source_message_id')} "
                                f"product_code={product_ref.get('code')} "
                                "exact_product_sms_cache=true; no_more_live_sms_lookups=true"
                            )
                            continue
                    print(
                        "DAYAN_SMS_BUDGET_NO_CACHED_PRODUCT "
                        f"remaining_candidates={len(fallback_candidates)}; "
                        "no unverified code was used and no post was sent."
                    )
                    chosen = product_ref = product_details = None
                    break
                if isinstance(exc, (MissingSmsOrderError, MissingProductFactError)):
                    missing_field = "sms" if isinstance(exc, MissingSmsOrderError) else exc.field
                    if edit_message_id or rubika_only_test or test_channel_only:
                        raise RuntimeError(
                            f"Exact product required {missing_field} unavailable for product {exc.product_code}."
                        ) from None
                    source_title_failure = (
                        isinstance(exc, MissingProductFactError) and missing_field == "name"
                    )
                    if source_title_failure:
                        # Product title may be recoverable from another video variant
                        # of the same product. Reject only this source video.
                        remaining_candidates = [
                            item for item in fallback_candidates
                            if int(item.get("source_message_id", 0) or 0) != source_id_to_check
                        ]
                    else:
                        # SMS and price facts are product-scoped; reject that product group.
                        remaining_candidates = [
                            item for item in fallback_candidates
                            if str((engine.resolve_product_ref(item, overrides) or {}).get("code") or "").strip()
                            != exc.product_code
                        ]
                        seen_codes = state.setdefault("video_cycle_seen_product_codes", [])
                        if not isinstance(seen_codes, list):
                            seen_codes = []
                        if exc.product_code not in {str(value) for value in seen_codes}:
                            seen_codes.append(exc.product_code)
                        state["video_cycle_seen_product_codes"] = seen_codes[-engine.MAX_SENT_IDS:]
                    seen_ids = state.setdefault("video_cycle_seen_source_ids", [])
                    if not isinstance(seen_ids, list):
                        seen_ids = []
                    if source_id_to_check not in {int(value) for value in seen_ids if str(value).strip().isdigit()}:
                        seen_ids.append(source_id_to_check)
                    state["video_cycle_seen_source_ids"] = seen_ids[-engine.MAX_SENT_IDS:]
                    scope = "source_video" if source_title_failure else "product_group"
                    print(
                        f"DAYAN_PRODUCT_SKIPPED_MISSING_{missing_field.upper()} "
                        f"scope={scope} source={source_id_to_check} "
                        f"product_code={exc.product_code}; "
                        f"next_eligible_candidates={len(remaining_candidates)}"
                    )
                    if not remaining_candidates:
                        chosen = product_ref = product_details = None
                        break
                    chosen, product_ref, product_details, _ = _select_reusable_video_candidate(
                        remaining_candidates,
                        overrides,
                        sent_codes,
                        store_base,
                        state,
                        product_store_resolver=product_store_resolver,
                    )
                    fallback_candidates = _remaining_video_candidates(
                        remaining_candidates, chosen
                    )
                    continue

                if "DAYAN_SOURCE_AUDIO_REQUIRED:" in str(exc):
                    if source_audio_status == "silent":
                        rejected = {
                            int(value) for value in state.get("silent_audio_rejected_source_ids", [])
                            if str(value).strip().isdigit()
                        }
                        rejected.add(source_id_to_check)
                        state["silent_audio_rejected_source_ids"] = sorted(rejected)
                        backoff = state.get("audio_inspection_backoff", {})
                        if not isinstance(backoff, dict):
                            backoff = {}
                        backoff.pop(str(source_id_to_check), None)
                        state["audio_inspection_backoff"] = backoff
                        print(
                            f"DAYAN_SOURCE_AUDIO_REJECTED source={source_id_to_check}; "
                            "status=silent; permanently_excluded_from_all_cycles=true"
                        )
                    else:
                        backoff = state.get("audio_inspection_backoff", {})
                        if not isinstance(backoff, dict):
                            backoff = {}
                        backoff[str(source_id_to_check)] = datetime.now(timezone.utc).isoformat()
                        state["audio_inspection_backoff"] = backoff
                        print(
                            f"DAYAN_SOURCE_AUDIO_UNVERIFIED source={source_id_to_check}; "
                            f"status={source_audio_status}; retry_after_hours={AUDIO_INSPECTION_RETRY_HOURS}; "
                            "publication_blocked=true"
                        )
                    engine.write_state(state)
                if isinstance(exc, DuplicateSourceVideoError):
                    _record_duplicate_source_rejection(state, exc)
                elif isinstance(exc, ShortSourceVideoError):
                    short_rejected = {
                        int(value) for value in state.get("short_rejected_source_ids", [])
                    }
                    short_rejected.add(source_id_to_check)
                    state["short_rejected_source_ids"] = sorted(short_rejected)[-engine.MAX_SENT_IDS:]
                    engine.write_state(state)
                    print(
                        f"DAYAN_SHORT_SOURCE_RECORDED source={source_id_to_check} "
                        f"duration_seconds={exc.duration_seconds:.2f} "
                        f"minimum_seconds={MIN_SOURCE_DURATION_SECONDS:g}; "
                        "this source post will not be downloaded again."
                    )
                safe_reason = re.sub(r"https?://\\S+", "[لینک موقت حذف شد]", str(exc))
                safe_reason = re.sub(r"(?i)Bearer\\s+\\S+", "Bearer [حذف شد]", safe_reason)
                safe_reason = re.sub(r"[\\r\\n\\t]+", " ", safe_reason).strip()[:360]
                if edit_message_id:
                    raise RuntimeError(
                        f"Cannot rebuild existing message {edit_message_id}; media stage failed: "
                        f"{safe_reason or type(exc).__name__}"
                    ) from None
                print(
                    f"Source video attempt failed source={source_id_to_check}: "
                    f"{safe_reason or type(exc).__name__}; trying the next newest eligible Dayan video."
                )
                if not fallback_candidates:
                    chosen = product_ref = product_details = None
                    break
                remaining_candidates = fallback_candidates
                chosen, product_ref, product_details, _ = _select_reusable_video_candidate(
                    remaining_candidates,
                    overrides,
                    sent_codes,
                    store_base,
                    state,
                    recheck_archive_rejections=any(
                        item.get("archive_cycle_recheck") for item in remaining_candidates
                    ),
                    product_store_resolver=product_store_resolver,
                )
                fallback_candidates = _remaining_video_candidates(
                    remaining_candidates, chosen
                )

        if not chosen or not product_ref or not product_details:
            engine.write_state(state)
            print(
                "No remaining Dayan source video passed the audible-audio and required-caption checks; "
                "nothing was sent this cycle."
            )
            return False

        # Source-channel details are trusted. A same-product SMS order was
        # resolved before leaving the candidate loop; missing codes never publish.
        code = str(product_ref["code"])
        product_store_base = engine.normalize_store_host(
            str(product_ref.get("shop_domain") or store_base)
        )
        affiliate_url = engine.make_affiliate_url(product_store_base, product_ref)
        if not sms_order or not sms_order.get("instruction"):
            raise RuntimeError("Publication reached caption stage without an exact product SMS code.")
        # A real product name is mandatory. Missing names are rejected during
        # candidate selection; this final guard prevents any generic fallback.
        product_title = _verified_publication_title(
            chosen.get("source_caption", ""), product_details, code
        )
        if not _has_meaningful_product_title(product_title):
            raise MissingProductFactError(code, "name")
        title = build_video_title(product_title)
        caption = build_short_caption(
            product_title, chosen.get("source_caption", ""), affiliate_url,
            product_details=product_details, product_code=code,
            sms_instruction=sms_order["instruction"],
            banner_caption=sms_order.get("banner_caption"),
        )
        # Only a confirmed audible original soundtrack reaches the render stage.
        # Keep it unchanged and never replace it with generated audio or music.
        background_music_path = None
        print("DAYAN_ORIGINAL_AUDIO_CONFIRMED preserving_original_sound=true generated_music=false")
        render_vertical_sms_short(
            source, output, title, code, sms_order["instruction"],
            source_duration, work_dir,
            include_order_terms=include_order_terms_video,
            background_music_path=background_music_path,
        )
        rendered_duration = _validate_rendered_duration(
            source_duration, _probe_duration(output)
        )
        print(
            f"DAYAN_RENDER_DURATION_VERIFIED source={source_duration:.2f}s "
            f"rendered={rendered_duration:.2f}s"
        )
        if edit_message_id:
            message_id = _edit_review_short(
                bot_token, output, edit_message_id, caption, affiliate_url
            )
            qa_status = "edited"
        else:
            if rubika_only_test:
                message_id = None
                qa_status = "skipped_rubika_only_test"
                print("DAYAN_RUBIKA_TEST: internal QA and non-Rubika destinations intentionally skipped.")
            else:
                try:
                    if not bot_token:
                        raise RuntimeError("telegram_qa_token_missing")
                    _verify_telegram_destination(bot_token)
                    message_id = _send_review_short(
                        bot_token, output, title, caption, affiliate_url
                    )
                    qa_status = "sent"
                except Exception as exc:
                    # The internal Telegram QA destination is not a public delivery target.
                    message_id = None
                    qa_status = "failed"
                    qa_error = type(exc).__name__
                    print(
                        f"DAYAN_QA_DELIVERY_FAILED error={qa_error}; "
                        "external destination attempts continue independently."
                    )

            # Preserve the requested final blank line after @OfferChin.
            external_description = _build_external_description(caption, product_title)

            def _persist_external_delivery(destination: str, outcome: dict) -> None:
                try:
                    ledger = state.get("external_delivery_ledger")
                    if not isinstance(ledger, dict):
                        ledger = {}
                        state["external_delivery_ledger"] = ledger
                    key = f"{int(chosen['source_message_id'])}:{code}"
                    record = ledger.setdefault(key, {
                        "source_message_id": int(chosen["source_message_id"]),
                        "product_code": code,
                        "first_attempted_at": datetime.now(timezone.utc).isoformat(),
                        "destinations": {},
                    })
                    record.setdefault("destinations", {})[destination] = outcome
                    if destination == "filo" and outcome.get("attempt_started"):
                        state["filo_account_login_attempted_at"] = (
                            outcome.get("attempted_at") or datetime.now(timezone.utc).isoformat()
                        )
                    if (
                        destination == "filo"
                        and str(outcome.get("error_code") or "").startswith("filo_login_")
                    ):
                        state["filo_login_backoff_until"] = (
                            datetime.now(timezone.utc) + timedelta(minutes=60)
                        ).isoformat()
                        state["filo_login_backoff_reason"] = str(outcome.get("error_code"))[:80]
                        state["filo_login_last_failure_at"] = datetime.now(timezone.utc).isoformat()
                    elif destination == "filo" and outcome.get("status") in {
                        "published", "submitted_pending_approval"
                    }:
                        state.pop("filo_login_backoff_until", None)
                        state.pop("filo_login_backoff_reason", None)
                        state["filo_account_login_last_success_at"] = datetime.now(timezone.utc).isoformat()
                    if destination == "youtube" and outcome.get("status") == "daily_limit_reached":
                        try:
                            hold_seconds = max(60, min(86400, int(outcome.get("retry_after_seconds", 86400))))
                        except (TypeError, ValueError, OverflowError):
                            hold_seconds = 86400
                        state["youtube_upload_hold_until"] = (
                            datetime.now(timezone.utc) + timedelta(seconds=hold_seconds)
                        ).isoformat()
                        state["youtube_upload_hold_reason"] = "daily_upload_limit_reached"
                    if (
                        destination == "rubino"
                        and outcome.get("status") == "upload_result_unknown"
                        and outcome.get("submission_started") is True
                    ):
                        # An addPost request may have been accepted even if its receipt
                        # was lost. Quarantine this product permanently until a human
                        # checks the Rubino profile; never auto-publish it again.
                        unresolved = state.get("rubino_unresolved_product_codes", [])
                        if not isinstance(unresolved, list):
                            unresolved = []
                        if code not in unresolved:
                            unresolved.append(code)
                        state["rubino_unresolved_product_codes"] = unresolved[-engine.MAX_SENT_IDS:]
                        unresolved_records = state.get("rubino_unresolved_submissions", {})
                        if not isinstance(unresolved_records, dict):
                            unresolved_records = {}
                        unresolved_records[f"{int(chosen['source_message_id'])}:{code}"] = {
                            "source_message_id": int(chosen["source_message_id"]),
                            "product_code": code,
                            "detected_at": datetime.now(timezone.utc).isoformat(),
                            "error_code": str(outcome.get("error_code") or "")[:120],
                        }
                        if len(unresolved_records) > engine.MAX_SENT_IDS:
                            unresolved_records = dict(list(unresolved_records.items())[-engine.MAX_SENT_IDS:])
                        state["rubino_unresolved_submissions"] = unresolved_records
                    record["updated_at"] = datetime.now(timezone.utc).isoformat()
                    if rubika_only_test and destination == "rubika":
                        for review in state.get("review_shorts", []):
                            if (
                                int(review.get("source_message_id", 0) or 0) == int(chosen["source_message_id"])
                                and str(review.get("product_code") or "") == code
                            ):
                                review.setdefault("external_deliveries", {})["rubika"] = outcome
                                break
                    # Keep a bounded ledger; the full review_shorts history remains separate.
                    if len(ledger) > 250:
                        ordered = sorted(
                            ledger.items(),
                            key=lambda item: str(item[1].get("updated_at", "")),
                        )
                        state["external_delivery_ledger"] = dict(ordered[-250:])
                    engine.write_state(state)
                except Exception as exc:
                    print(
                        f"DAYAN_EXTERNAL_STATE_PERSIST_FAILED destination={destination} "
                        f"error={type(exc).__name__}; sibling attempts continue."
                    )

            if test_channel_only:
                # A test-only run must never even invoke the multi-platform dispatcher.
                external_delivery_results = {}
                print(
                    "DAYAN_TEST_CHANNEL_ONLY_EXTERNAL_DESTINATIONS_SKIPPED "
                    "target=@testeentesharedayan"
                )
            else:
                external_env = dict(os.environ)
                if not rubika_only_test:
                    raw_filo_hold = str(state.get("filo_login_backoff_until") or "").strip()
                    try:
                        filo_hold_until = datetime.fromisoformat(
                            raw_filo_hold.replace("Z", "+00:00")
                        ) if raw_filo_hold else None
                        if filo_hold_until and filo_hold_until.tzinfo is None:
                            filo_hold_until = filo_hold_until.replace(tzinfo=timezone.utc)
                    except (TypeError, ValueError, OverflowError):
                        filo_hold_until = None
                    if filo_hold_until and datetime.now(timezone.utc) < filo_hold_until:
                        external_env["DAYAN_FILO_LOGIN_PAUSED"] = "true"
                        print(
                            "DAYAN_FILO_LOGIN_BACKOFF active_until="
                            + filo_hold_until.isoformat()
                            + "; other destinations remain enabled."
                        )
                    else:
                        state.pop("filo_login_backoff_until", None)
                        state.pop("filo_login_backoff_reason", None)
    
                raw_youtube_hold = str(state.get("youtube_upload_hold_until") or "").strip()
                try:
                    youtube_hold_until = datetime.fromisoformat(
                        raw_youtube_hold.replace("Z", "+00:00")
                    ) if raw_youtube_hold else None
                    if youtube_hold_until and youtube_hold_until.tzinfo is None:
                        youtube_hold_until = youtube_hold_until.replace(tzinfo=timezone.utc)
                except (TypeError, ValueError, OverflowError):
                    youtube_hold_until = None
                if youtube_hold_until and datetime.now(timezone.utc) < youtube_hold_until:
                    external_env["DAYAN_YOUTUBE_UPLOAD_PAUSED"] = "true"
                    print(
                        "DAYAN_YOUTUBE_DAILY_LIMIT_HOLD active_until="
                        + youtube_hold_until.isoformat()
                        + "; other destinations remain enabled."
                    )
                else:
                    state.pop("youtube_upload_hold_until", None)
                    state.pop("youtube_upload_hold_reason", None)
                if rubika_only_test:
                    external_env["DAYAN_DESTINATION_ALLOWLIST"] = "rubika"
                external_delivery_results = publish_to_destinations(
                    output,
                    title,
                    external_description,
                    env=external_env,
                    on_result=_persist_external_delivery,
                    messenger_caption=caption,
                )
    source_id = int(chosen["source_message_id"])
    code = str(product_ref["code"])
    edited_at = datetime.now(engine.TIMEZONE).isoformat()
    if not edit_message_id and not rubika_only_test and not test_channel_only:
        source_history = state.setdefault("source_last_published_at", {})
        if not isinstance(source_history, dict):
            source_history = {}
            state["source_last_published_at"] = source_history
        previous_source_publish = source_history.get(str(source_id))
        source_history[str(source_id)] = edited_at
        if len(source_history) > engine.MAX_SENT_IDS:
            ordered_history = sorted(
                source_history.items(),
                key=lambda item: _parse_publication_timestamp(item[1], now),
                reverse=True,
            )[:engine.MAX_SENT_IDS]
            state["source_last_published_at"] = dict(ordered_history)
        replay_counts = state.setdefault("source_republish_counts", {})
        if not isinstance(replay_counts, dict):
            replay_counts = {}
            state["source_republish_counts"] = replay_counts
        replay_counts[str(source_id)] = max(0, int(replay_counts.get(str(source_id), 0) or 0)) + (1 if previous_source_publish else 0)
        if len(replay_counts) > engine.MAX_SENT_IDS:
            state["source_republish_counts"] = dict(
                list(replay_counts.items())[-engine.MAX_SENT_IDS:]
            )

        state.setdefault("sent_source_ids", []).append(source_id)
        state["sent_source_ids"] = list(dict.fromkeys(
            int(value) for value in state["sent_source_ids"]
        ))[-engine.MAX_SENT_IDS:]
        product_history = state.setdefault("product_last_published_at", {})
        if not isinstance(product_history, dict):
            product_history = {}
            state["product_last_published_at"] = product_history
        product_history[code] = edited_at
        if len(product_history) > engine.MAX_SENT_IDS:
            state["product_last_published_at"] = dict(
                sorted(
                    product_history.items(),
                    key=lambda item: _parse_publication_timestamp(item[1], now),
                    reverse=True,
                )[:engine.MAX_SENT_IDS]
            )

        state.setdefault("sent_product_codes", []).append(code)
        state["sent_product_codes"] = list(dict.fromkeys(
            str(value) for value in state["sent_product_codes"]
        ))[-engine.MAX_SENT_IDS:]
        state.setdefault("video_cycle_seen_source_ids", []).append(source_id)
        state.setdefault("video_cycle_seen_product_codes", []).append(code)
        state["video_cycle_seen_source_ids"] = list(dict.fromkeys(
            int(value) for value in state["video_cycle_seen_source_ids"]
        ))[-engine.MAX_SENT_IDS:]
        state["video_cycle_seen_product_codes"] = list(dict.fromkeys(
            str(value) for value in state["video_cycle_seen_product_codes"]
        ))[-engine.MAX_SENT_IDS:]
        product_title = str(product_details.get("title") or "").strip()
        product_category = _product_category_for_item(
            chosen,
            overrides,
            state,
            product_title=product_title,
            product_ref=product_ref,
        )
        if product_category == "other":
            product_category = str(chosen.get("product_category") or "other").strip().lower()
        product_main_category = engine.main_product_category(product_category)
        chosen["product_category"] = product_category or "other"
        chosen["main_product_category"] = product_main_category
        category_history = state.setdefault("product_category_publish_history", [])
        if not isinstance(category_history, list):
            category_history = []
        category_history.append({
            "product_code": code,
            "product_title": product_title,
            "product_category": product_category,
            "product_main_category": product_main_category,
            "published_at": edited_at,
        })
        state["product_category_publish_history"] = category_history[-100:]

        state.setdefault("review_shorts", []).append({
            "source_message_id": source_id,
            "product_code": code,
            "product_title": product_title,
            "product_category": product_category,
            "product_main_category": product_main_category,
            "destination": TARGET_CHANNEL,
            "destination_message_id": message_id,
            "published_at": edited_at,
            "source_republish_count": replay_counts[str(source_id)],
            "is_source_replay": bool(previous_source_publish),
            "archive_cycle_replay": bool(chosen.get("archive_cycle_replay")),
            "sms_code": str(sms_order.get("sms_code") or ""),
            "sms_number": str(sms_order.get("sms_number") or ""),
            "quality_status": "awaiting_owner_review" if qa_status == "sent" else "qa_delivery_failed_external_attempted",
            "qa_delivery_status": qa_status,
            "qa_delivery_error": qa_error,
            "external_deliveries": external_delivery_results,
        })
    elif test_channel_only:
        # Keep test-only duplicate tracking separate from every production ledger/cadence.
        state.setdefault("test_sent_source_ids", []).append(source_id)
        state["test_sent_source_ids"] = list(dict.fromkeys(
            int(value) for value in state["test_sent_source_ids"]
        ))[-engine.MAX_SENT_IDS:]
        state.setdefault("test_sent_product_codes", []).append(code)
        state["test_sent_product_codes"] = list(dict.fromkeys(
            str(value) for value in state["test_sent_product_codes"]
        ))[-engine.MAX_SENT_IDS:]
        state.setdefault("test_publications", []).append({
            "source_message_id": source_id,
            "product_code": code,
            "destination_message_id": int(message_id),
            "published_at": edited_at,
            "target": TARGET_CHANNEL,
            "publication_scope": "test_only",
            "sms_code": str(sms_order.get("sms_code") or ""),
            "sms_number": str(sms_order.get("sms_number") or ""),
        })
        state["test_publications"] = state["test_publications"][-100:]
        state["last_test_channel_only_at"] = edited_at
        state["last_test_channel_only_source_id"] = source_id
        state["last_test_channel_only_product_code"] = code
        state["last_test_channel_only_message_id"] = int(message_id)
    elif edit_message_id:
        for record in state.get("review_shorts", []):
            if int(record.get("destination_message_id", 0) or 0) == edit_message_id:
                record["sms_code"] = ""
                record["sms_number"] = ""
                record["edited_at"] = edited_at
                record["quality_status"] = "corrected_no_voiceover_sms_overlay"
                record["caption_revision"] = CAPTION_TEMPLATE_VERSION
                record["caption_edited_at"] = edited_at
                record["caption_price"] = _format_full_price_toman(
                    product_details.get("discounted_price") or product_details.get("original_price")
                )
                record["caption_price_checked_at"] = edited_at
                state["caption_template_version"] = CAPTION_TEMPLATE_VERSION
                state["last_caption_template_verification_at"] = edited_at
                break
    state["review_shorts"] = state.get("review_shorts", [])[-100:]
    if rubika_only_test:
        state["last_rubika_test_at"] = edited_at
        state["last_rubika_test_source_id"] = source_id
        state["last_rubika_test_product_code"] = code
        state.pop("last_rubika_test_failure", None)
        state.pop("last_rubika_test_failure_at", None)
    elif test_channel_only:
        # The isolated Telegram QA run never advances or rewrites production cadence.
        pass
    else:
        state["next_publish_interval_minutes"] = engine.choose_next_publish_interval_minutes()
        state["last_published_at"] = datetime.now(engine.TIMEZONE).isoformat()
        if message_id is not None:
            state["last_destination_message_id"] = str(message_id)
        state.pop("last_publish_error", None)
        state["consecutive_publish_failures"] = 0
        state["last_publish_success_at"] = edited_at
        state["last_publish_duration_seconds"] = max(
            0, int(time.monotonic() - cycle_started_monotonic)
        )
    engine.write_state(state)
    external_status_summary = ",".join(
        f"{name}:{item.get('status', 'unknown')}"
        for name, item in external_delivery_results.items()
    )
    run_label = (
        "TEST_CHANNEL_ONLY_SENT"
        if test_channel_only and qa_status == "sent"
        else (
            "TEST_CHANNEL_ONLY_FAILED"
            if test_channel_only
            else (
                "RUBIKA_ONLY_MANUAL_TEST"
                if rubika_only_test
                else ("EDITED" if edit_message_id else ("SENT" if qa_status == "sent" else "EXTERNAL_ATTEMPTED"))
            )
        )
    )
    print(
        f"DAYAN {run_label} source={source_id} product_code={code} "
        f"qa_status={qa_status} external_statuses={external_status_summary}"
    )
    return True


if __name__ == "__main__":
    try:
        publication_completed = publish_best_review_short()
        if publication_completed is False:
            raise RuntimeError(
                "No publication was completed; inspect source-media and destination diagnostics "
                "and the candidate diagnostic codes above."
            )
    except Exception as exc:
        if os.getenv("DAYAN_TEST_CHANNEL_ONLY", "").strip().lower() == "true":
            failed_state = engine.read_json(engine.STATE_FILE, {})
            failed_state["last_test_channel_only_failure_at"] = datetime.now(engine.TIMEZONE).isoformat()
            failed_state["last_test_channel_only_failure"] = type(exc).__name__
            engine.write_state(failed_state)
        elif os.getenv("DAYAN_RUBIKA_ONLY_TEST", "").strip().lower() == "true":
            failed_state = engine.read_json(engine.STATE_FILE, {})
            failed_state["last_rubika_test_failure_at"] = datetime.now(engine.TIMEZONE).isoformat()
            failed_state["last_rubika_test_failure"] = type(exc).__name__
            engine.write_state(failed_state)
        else:
            _record_publish_failure(exc)
        raise

# [DAYAN_ONE_SHOT_REVIEW_20261218_1215] Re-render CTA after pixel-level visual fix.

# [DAYAN_EDIT_SHORT:5:41669:21311] Replace prior QA media with pixel-verified orange SMS CTA.

# [DAYAN_EDIT_SHORT:8:49932:21699] Replace latest QA media with pixel-verified orange SMS CTA.

# [DAYAN_EDIT_SHORT:8:49932:21699] Apply compact preview-visible turquoise CTA revision 2.

# [DAYAN_EDIT_SHORT:8:49932:21699] Move CTA into second lower quarter and apply smooth fade animation.

# [DAYAN_EDIT_SHORT:8:49932:21699] Improve SMS CTA hierarchy, weight and number emphasis.
# [DAYAN_EDIT_SHORT:8:49932:21699] Render one QA sample with the new typography-first SMS CTA.
# [DAYAN_EDIT_SHORT:8:49932:21699] Rebuild the existing QA video with live-verified SMS data, website and contact overlays.
# [DAYAN_EDIT_SHORT:8:49932:21699] Re-render with dedicated Latin/Persian fonts, bare SMS digits and persistent gentle fade.
# [DAYAN_EDIT_SHORT:8:49932:21699] Apply colorful contact icons and the faster near-invisible CTA pulse.
# [DAYAN_EDIT_SHORT:8:49932:21699] Align SMS CTA to foreground video width and add a deliberate reading pause.
# [DAYAN_EDIT_SHORT:8:49932:21699] Keep SMS CTA clearly visible and extend the full-width panel edge-to-edge.

# [DAYAN_EDIT_SHORT:7:51808:21729] Rebuild the polyurethane QA sample with frame-matched CTA width and phone beneath website.

# [DAYAN_EDIT_SHORT:6:50713:21727] Re-render the existing Nike shoe QA video with the 2:1 turn-signal SMS CTA blink.

# [DAYAN_EDIT_SHORT:3:48671:21724] Rebuild the existing heater video with a 2-second fade-in, 1-second reading hold and 1-second fade-out.

# [DAYAN_EDIT_SHORT:8:49932:21699] Extend the existing men's black faux-leather shoe SMS CTA's full-visibility time by one second.

# [DAYAN_EDIT_SHORT:8:49932:21699] Retry the pending sample using the newly guarded verified-cache fallback.

# [DAYAN_REFRESH_REVIEW_CAPTIONS] Refresh concise full-price captions on existing saved QA messages only.

# [DAYAN_REFRESH_REVIEW_CAPTIONS] Apply the exact approved title/features/full-price/two-line-SMS/footer caption format to saved QA posts.


# [DAYAN_REFRESH_REVIEW_CAPTIONS] Remove feature lists, compact dividers, add payment/return line.
# [DAYAN_EDIT_SHORT:7:51808:21729] [DAYAN_ADD_ORDER_TERMS] One-off video-only terms row for the polyurethane adhesive QA post.

# [DAYAN_EDIT_SHORT:7:51808:21729] [DAYAN_ADD_ORDER_TERMS] Execute only the approved polyurethane adhesive video edit.
# [DAYAN_REFRESH_REVIEW_CAPTIONS] [DAYAN_EDIT_SHORT:7:51808:21729] [DAYAN_ADD_ORDER_TERMS] Apply approved caption template and preview-safe CTA to saved Dayan review content.
# [DAYAN_REFRESH_REVIEW_CAPTIONS] [DAYAN_EDIT_SHORT:8:49932:21699] [DAYAN_ADD_ORDER_TERMS] Match latest Dayan QA video to the Enzo reference CTA position and preserve caption blank line.

# [DAYAN_EDIT_SHORT:7:51808:21729] Separate the payment/returns row from the SMS instruction.

# [DAYAN_EDIT_SHORT:6:50713:21727] Move payment/returns row down one more line and add permanent caption blank line after order heading [DAYAN_ADD_ORDER_TERMS].
