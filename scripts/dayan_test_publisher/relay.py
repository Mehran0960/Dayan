import csv
import html as html_lib
import io
import json
import math
import os
import re
import secrets
import subprocess
import sys
import time
import tempfile
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse
from zoneinfo import ZoneInfo

from PIL import Image, ImageFilter
import requests
from bs4 import BeautifulSoup

from dayan_engine.products import is_likely_product_name

ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / "config"
STATE_FILE = ROOT / "state.json"
OVERRIDES_FILE = CONFIG / "post_overrides.json"

SOURCE_CHANNEL = "Dayan_video"
# Permanent boundary: source is read-only; only the review channel may be edited or published to.
# The owner-confirmed destination for Dayan affiliate publishing.
TARGET_CHANNEL = "@testeentesharedayan"
CHANNEL_FOLLOW_HTML = '<a href="https://t.me/testeentesharedayan">📣 کانال ما | @testeentesharedayan</a>'
SOURCE_URL = f"https://t.me/s/{SOURCE_CHANNEL}"
TIMEZONE = ZoneInfo("Asia/Tehran")
MIN_PUBLISH_INTERVAL_MINUTES = 40
MAX_PUBLISH_INTERVAL_MINUTES = 40
DEFAULT_PUBLISH_INTERVAL_MINUTES = 40
MAX_QUEUE_ITEMS = 500
MAX_SENT_IDS = 10000
MAX_VIDEO_CATALOG_ITEMS = 10000
MAX_VIDEO_BYTES = 49 * 1024 * 1024
MAX_PHOTO_BYTES = 9 * 1024 * 1024
MAX_POLL_PAGES = 56
MAX_ARCHIVE_POSTS = 1000
MAX_PRICE_CHECK_CANDIDATES_PER_RUN = 96
PRICE_CHECK_VERSION = 6
HTTP_TIMEOUT = 25

DIGIT_TRANSLATION = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
# Only extract codes explicitly labeled as a product code; do not mistake
# four-digit prices, model numbers, or sizes for product IDs.
CODE_RE = re.compile(r"(?:کد(?:\s+محصول)?|product\s*code|لینک\s*کد|لینکدک)\s*[:#\-]?\s*(\d{4,8})", re.IGNORECASE)
PATH_CODE_RE = re.compile(r"/(lead|fastcart)/(\d{4,8})", re.IGNORECASE)
URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
HANDLE_RE = re.compile(r"(?<!\w)@[A-Za-z0-9_]{4,}")
SKIP_LINE_TERMS = [
    "کد دریافت محتوا", "نحوه دریافت محتوا", "دیگر محصولات",
    "ربات تلگرامی همکار", "dayanpartnerbot", "dayanaff_pr",
    "dayan_video", "dayanaffiliate.com", "کدهای دریافت",
]

SESSION = requests.Session()
SESSION.headers.update({
    "User-Agent": "Mozilla/5.0 (compatible; DayanAffiliateRelay/1.0; +https://github.com/Mehran0960/ai_news_bot)"
})



def ensure_price_check_version(state):
    """Recheck prior OCR rejections when price-reading rules materially improve."""
    if state.get("price_check_version") != PRICE_CHECK_VERSION:
        state["price_rejected_source_ids"] = []
        state["price_rejected_product_codes"] = []
        state["price_check_version"] = PRICE_CHECK_VERSION
        print(f"Price verifier upgraded to v{PRICE_CHECK_VERSION}; prior OCR exclusions cleared for recheck.")
    return state


def ensure_video_cycle_history(state):
    """Seed the first rotation cycle with media already published by the old relay."""
    if state.get("video_cycle_initialized"):
        return state
    seen_ids = list(state.get("video_cycle_seen_source_ids", []))
    seen_ids.extend(state.get("sent_source_ids", []))
    seen_codes = list(state.get("video_cycle_seen_product_codes", []))
    seen_codes.extend(state.get("sent_product_codes", []))
    state["video_cycle_seen_source_ids"] = list(dict.fromkeys(
        int(value) for value in seen_ids
    ))[-MAX_SENT_IDS:]
    state["video_cycle_seen_product_codes"] = list(dict.fromkeys(
        str(value) for value in seen_codes
    ))[-MAX_SENT_IDS:]
    state.setdefault("video_cycle_number", 1)
    state["video_cycle_initialized"] = True
    print(
        f"Video-cycle history initialized from prior relay records: "
        f"{len(state['video_cycle_seen_source_ids'])} source IDs and "
        f"{len(state['video_cycle_seen_product_codes'])} product codes already visited."
    )
    return state


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Invalid JSON in {path}: {exc}") from exc

def write_state(state):
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

def normalize_digits(text):
    return (text or "").translate(DIGIT_TRANSLATION)

def extract_product_refs(caption):
    text = normalize_digits(caption)
    refs = []
    seen = set()
    route_codes = set()

    for route, code in PATH_CODE_RE.findall(text):
        route = route.lower()
        route_codes.add(code)
        key = (route, code)
        if key not in seen:
            refs.append({"route": route, "code": code})
            seen.add(key)

    for code in CODE_RE.findall(text):
        if code in route_codes:
            continue
        key = ("fastcart", code)
        if key not in seen:
            refs.append({"route": "fastcart", "code": code})
            seen.add(key)

    # Dayan product creatives commonly place the product code on its own final
    # caption line without a "کد" label. Accept only that exact terminal-line
    # pattern; never search arbitrary numeric text that could be a price, model,
    # size, or phone number.
    if not refs:
        caption_lines = [line.strip() for line in text.splitlines() if line.strip()]
        if caption_lines and re.fullmatch(r"\d{5}", caption_lines[-1]):
            code = caption_lines[-1]
            refs.append({"route": "fastcart", "code": code})
    return refs

def clean_caption(text):
    lines = []
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        low = line.lower()
        if any(term in low for term in SKIP_LINE_TERMS):
            continue
        # Do not carry over platform-specific promotional tags from Dayan.
        line = re.sub(r"#(?:اینستاگرام|پیامرسانیداخلی)", "", line, flags=re.IGNORECASE)
        line = URL_RE.sub("", line)
        line = re.sub(
            r"(?:آدرس|ادرس)\s*(?:فروشگا\S*|دامنه)\s*/\s*(?:lead|fastcart)/\d+",
            "",
            line,
            flags=re.IGNORECASE,
        )
        line = HANDLE_RE.sub("", line)
        line = re.sub(r"\s+", " ", line).strip(" \t|،;:")
        if line and line not in lines:
            lines.append(line)
    return "\n".join(lines).strip()

def direct_video_url(element):
    for attr in ("src", "data-src", "data-video"):
        value = (element.get(attr) or "").strip()
        if urlparse(value).scheme in ("http", "https"):
            return value
    return None

def photo_url_from_node(node):
    """Return Telegram's public photo URL from a channel preview message."""
    wrap = node.select_one(".tgme_widget_message_photo_wrap")
    if not wrap:
        return None
    style = wrap.get("style", "")
    match = re.search(r"""(https://[^)'" ]+)""", style, re.IGNORECASE)
    if match:
        value = match.group(1)
        if urlparse(value).scheme == "https":
            return value
    return None

def video_url_from_node(node):
    # Telegram animations/GIFs can be encoded as MP4; their media marker wins.
    if node.select_one(
        ".tgme_widget_message_animation, .tgme_widget_message_gif, "
        "[data-media-type='animation'], [data-content-type='animation']"
    ):
        return None

    caption_node = node.select_one(".tgme_widget_message_text")
    caption_text = caption_node.get_text(" ", strip=True) if caption_node else ""
    if re.search(r"(?:^|[\s#])#?(?:گیف|gif)(?=$|[\s#])", caption_text, re.IGNORECASE):
        return None

    # Only accept a real Telegram video player, not arbitrary video-like elements.
    selectors = [
        "video.tgme_widget_message_video",
        ".tgme_widget_message_video video",
        ".js-video-player video",
        ".tgme_widget_message_video_player video",
    ]
    for selector in selectors:
        element = node.select_one(selector)
        if element:
            url = direct_video_url(element)
            if url:
                return url

    for element in node.select(
        ".tgme_widget_message_video_player[data-video], "
        ".js-video-player[data-video], [data-media-type='video'][data-video]"
    ):
        url = direct_video_url(element)
        if url and any(part in url.lower() for part in (".mp4", "video", "stream")):
            return url
    return None

def parse_preview(html):
    soup = BeautifulSoup(html, "html.parser")
    parsed = []
    seen = set()
    for node in soup.select(".tgme_widget_message"):
        post_ref = node.get("data-post")
        if not post_ref:
            parent = node.find_parent(attrs={"data-post": True})
            post_ref = parent.get("data-post") if parent else None
        if not post_ref:
            for parent in node.parents:
                post_ref = parent.get("data-post")
                if post_ref:
                    break
        if not post_ref or "/" not in post_ref:
            continue
        try:
            _, raw_id = post_ref.rsplit("/", 1)
            message_id = int(raw_id)
        except (ValueError, TypeError):
            continue
        if message_id in seen:
            continue
        seen.add(message_id)

        text_node = node.select_one(".tgme_widget_message_text")
        caption = text_node.get_text("\n", strip=True) if text_node else ""
        media_url = video_url_from_node(node)
        time_node = node.select_one(".tgme_widget_message_date time[datetime]")
        views_node = node.select_one(".tgme_widget_message_views")
        parsed.append({
            "source_message_id": message_id,
            "source_url": f"https://t.me/{SOURCE_CHANNEL}/{message_id}",
            "source_caption": caption,
            "product_refs": extract_product_refs(caption),
            "video_url": media_url,
            "photo_url": photo_url_from_node(node),
            "source_date": time_node.get("datetime") if time_node else None,
            "views": parse_view_count(views_node.get_text(" ", strip=True)) if views_node else None,
        })
    return sorted(parsed, key=lambda item: item["source_message_id"])

def parse_view_count(raw_value):
    """Parse Telegram public-preview view labels such as 1.2K, 345K, or 1.4M."""
    if not raw_value:
        return None
    value = normalize_digits(str(raw_value)).strip().lower()
    value = value.replace(",", "").replace("٬", "").replace("٫", ".")
    match = re.search(r"(\d+(?:\.\d+)?)\s*(k|m|هزار|میلیون)?", value)
    if not match:
        return None
    try:
        count = float(match.group(1))
    except ValueError:
        return None
    unit = match.group(2) or ""
    if unit in ("k", "هزار"):
        count *= 1_000
    elif unit in ("m", "میلیون"):
        count *= 1_000_000
    return max(0, int(count))


def classify_product_category(text):
    """Classify Dayan products into specific use-categories for demand and variety."""
    value = normalize_digits(text or "").lower()
    patterns = [
        ("power_backup", r"پاور\s*بانک|پاوربانک|شارژر|باتری|موتور\s*برق|پنل\s*خورشیدی|برق\s*اضطراری|چراغ\s*اضطراری|\bups\b"),
        ("smartphones", r"گوشی(?:\s*هوشمند)?|موبایل|تلفن\s*همراه|آیفون|iphone|\bsmartphone\b"),
        ("audio_wearables", r"ایرپاد|هندزفری|هدفون|هدست|اسپیکر|ساعت\s*هوشمند|اسمارت\s*واچ|smartwatch|earbuds"),
        ("computer_network", r"لپ\s*تاپ|لپ‌تاپ|لپتاپ|کامپیوتر|تبلت|مودم|روتر|مسیریاب|مانیتور|پروژکتور|تلویزیون|\blaptop\b|\brouter\b"),
        ("gaming", r"گیم|بازی(?:های)?\s*ویدیویی|کنسول|پلی\s*استیشن|پلی‌استیشن|ایکس\s*باکس|xbox|ps[345]|گیم\s*استیک|دسته\s*(?:بازی|بی\s*سیم)"),
        ("digital_accessories", r"کابل|مبدل|تبدیل\s*usb|کیبورد|ماوس|موس|فلش|حافظه|کارت\s*حافظه|پایه\s*موبایل|قاب\s*گوشی|محافظ\s*صفحه|بلوتوث"),
        ("health_medical", r"فشارسنج|فشار\s*خون|تب\s*سنج|تب‌سنج|دماسنج|پالس\s*اکسیمتر|اکسیژن\s*سنج|قند\s*خون|ترازو\s*هوشمند|دستگاه\s*بخ\s*ور"),
        ("kitchen_appliances", r"آشپزخانه|سرخ\s*کن|سرخ‌کن|خردکن|غذاساز|مخلوط\s*کن|آبمیوه\s*گیری|قهوه\s*ساز|چای\s*ساز|توستر|مایکروویو|ظرف\s*شویی|پلوپز|زودپز"),
        ("cleaning", r"نظافت|جارو(?:برقی|شارژی|رباتیک)?|بخارشوی|زمین\s*شوی|تی\s*شوی|شست\s*و\s*شو|کارواش|گردگیری|لکه\s*بر"),
        ("home_living", r"مبل|میز|صندلی|فرش|پرده|لوستر|لامپ|چراغ|دکور|سرویس\s*خواب|تشک|بالش|ملحفه|ارگانایزر|سازماندهی"),
        ("automotive", r"خودرو|ماشین|موتور\s*سیکلت|داشبورد|کمپرسور\s*باد|پمپ\s*باد|دوربین\s*ثبت|لوازم\s*یدکی|شارژر\s*فندکی"),
        ("tools", r"ابزار|دریل|پیچ\s*گوشتی|جوش|متر\s*لیزری|آچار|تراز\s*لیزری|اره\s*برقی|فرز"),
        ("beauty_personal_care", r"آرایش|آرایشی|پوست|مو\b|ریش|اصلاح|ماساژور|دندان|مسواک|بهداشتی|عطر|ادکلن|سشوار|اتو\s*مو|اپیلاتور"),
        ("kids_toys", r"کودک|نوزاد|اسباب\s*بازی|عروسک|لگو|پازل|ماشین\s*بازی|بازیچه|سیسمونی"),
        ("sports_outdoors", r"ورزشی|پیاده\s*روی|دویدن|بدنسازی|دمبل|کش\s*ورزشی|یوگا|کمپینگ|کوهنوردی|دوچرخه|کوله\s*کوهنوردی"),
        ("travel", r"چمدان|ساک\s*سفر|کیف\s*مسافرتی|لوازم\s*سفر|بالش\s*گردنی|تراول\s*ماگ"),
        ("stationery_books", r"کتاب|دفتر|خودکار|روان\s*نویس|مداد|لوازم\s*التحریر|نوشت\s*افزار|جامدادی"),
        ("clothing", r"لباس|پوشاک|کاپشن|پافر|سویشرت|سوییشرت|هودی|شلوار|پیراهن|مانتو|پالتو|کت\s*(?:چرمی|مردانه|زنانه|تک)|تیشرت|تی[\s‌-]?شرت|بلوز|تونیک|بافت|جلیقه|سرهمی|دامن|تاپ|جوراب|لباس\s*زیر"),
        ("footwear", r"کفش|کتونی|نیم\s*بوت|نیم‌بوت|بوت|صندل|دمپایی|اسنیکر|کالج"),
        ("fashion_accessories", r"کیف|کوله|چمدان|ساعت\b|عینک|گردنبند|دستبند|انگشتر|زیورآلات|کمربند|شال|روسری|کلاه|دستکش"),
        # Backward compatibility for categories already saved by older publisher runs.
        ("fashion", r"مد\s*و\s*پوشش|استایل\s*اکسسوری"),
    ]
    for category, pattern in patterns:
        if re.search(pattern, value, re.IGNORECASE):
            return category
    return "other"


_MAIN_PRODUCT_CATEGORY_GROUPS = {
    "technology": {
        "power_backup", "smartphones", "audio_wearables",
        "computer_network", "gaming", "digital_accessories",
    },
    "home_living": {"home", "kitchen_appliances", "cleaning", "home_living"},
    "fashion": {"clothing", "footwear", "fashion_accessories", "fashion"},
    "health": {"health_medical"},
    "personal_care": {"beauty_personal_care", "personal_care"},
    "automotive": {"automotive"},
    "tools": {"tools"},
    "kids_toys": {"kids_toys"},
    "sports_outdoors": {"sports_outdoors", "kids_sports"},
    "travel": {"travel"},
    "stationery_books": {"stationery_books"},
}


def main_product_category(category):
    """Collapse detailed product tags into durable, customer-facing product families."""
    value = str(category or "").strip().lower()
    if not value or value in {"other", "unknown", "uncategorized", "none"}:
        return "other"
    for family, members in _MAIN_PRODUCT_CATEGORY_GROUPS.items():
        if value == family or value in members:
            return family
    return value


def extract_source_price_values(text):
    """Extract likely prices from explicit toman or million-toman price mentions."""
    value = normalize_digits(text or "").replace("٬", ",").replace("،", ",")
    amounts = set()
    for match in re.finditer(r"(?<!\d)(\d{1,2})[.,٫](\d{3})\s*میلیون(?:\s*تومان)?", value):
        try:
            amount = int(match.group(1)) * 1_000_000 + int(match.group(2)) * 1_000
            if amount >= 100_000:
                amounts.add(amount)
        except ValueError:
            pass
    for match in re.finditer(r"(?<!\d)(\d{1,3}(?:,\d{3}){1,2})(?!\d)", value):
        start, end = match.span()
        context = value[max(0, start - 24):min(len(value), end + 18)]
        if "تومان" not in context and not re.search(r"قیمت|فقط|تخفیف|اصلی|قبلی|فروش ویژه", context):
            continue
        digits = re.sub(r"\D", "", match.group(1))
        if digits:
            amount = int(digits)
            if amount >= 100_000:
                amounts.add(amount)
    return sorted(amounts)



IMAGE_PRICE_CUE_RE = re.compile(r"تومان|ریال|قیمت|ق[^\s‌]{0,3}مت|میلیون|هزار|فروش\s*ویژه|تخفیف\s*(?:ویژه|تا|\d)", re.IGNORECASE)
# A generic phrase such as «با قیمتی که فکرشم نمی‌کنی» is not a displayed
# numeric price. Fail closed only when OCR sees an actual price label/value cue.
UNREADABLE_PRICE_CUE_RE = re.compile(
    r"تومان|ریال|قیمت\s*[:：=]|قیمت\s+(?:فقط|اصلی|تخفیفی|نهایی)\s*\d|قیمت\s+\d|فروش\s*ویژه\s*[:：=]|تخفیف\s*[:：=]",
    re.IGNORECASE,
)
INSTALLMENT_CUE_RE = re.compile(r"قسط|اقساط|پیش[\s‌-]*پرداخت|ماهانه|در\s*\d+\s*ماه", re.IGNORECASE)


def extract_image_price_values(text):
    """Extract plausible toman prices recognized by OCR from a product creative."""
    value = normalize_digits(text or "")
    value = value.replace("٬", ",").replace("،", ",").replace("٫", ".").replace("\u00a0", " ")
    amounts = set()
    for match in re.finditer(r"(?<!\d)(\d{1,3}(?:[,. ]\d{3}){1,2})(?!\d)", value):
        start, end = match.span()
        line_start = value.rfind("\n", 0, start) + 1
        line_end = value.find("\n", end)
        if line_end < 0:
            line_end = len(value)
        context = value[max(line_start, start - 28):min(line_end, end + 28)]
        if INSTALLMENT_CUE_RE.search(context):
            continue
        digits = re.sub(r"\D", "", match.group(1))
        if digits and int(digits) >= 100_000:
            amounts.add(int(digits))
    # OCR sometimes reads "۱,۴۱۹" instead of "۱,۴۱۹,۰۰۰".
    # Expand the short form only near a price-related cue to avoid treating model specs as prices.
    for match in re.finditer(r"(?<!\d)(\d{1,3}[,.]\d{3})(?!\d)", value):
        start, end = match.span()
        context = value[max(0, start - 36):min(len(value), end + 36)]
        digits = re.sub(r"\D", "", match.group(1))
        if digits and int(digits) < 100_000 and IMAGE_PRICE_CUE_RE.search(context):
            amount = int(digits) * 1_000
            if amount >= 10_000 and not INSTALLMENT_CUE_RE.search(context):
                amounts.add(amount)

    # Compact prices such as "۲۹ هزار تومان" or "۱,۴۱۹ هزار تومان".
    for match in re.finditer(r"(?<!\d)(\d{1,3}(?:[,. ]\d{3})?)\s*هزار\s*(?:تومان)?", value):
        digits = re.sub(r"\D", "", match.group(1))
        context = value[max(0, match.start() - 24):min(len(value), match.end() + 18)]
        if digits and not INSTALLMENT_CUE_RE.search(context):
            amount = int(digits) * 1_000
            if amount >= 10_000:
                amounts.add(amount)

    for match in re.finditer(r"(?<!\d)(\d{6,9})(?!\d)", value):
        start, end = match.span()
        context = value[max(0, start - 32):min(len(value), end + 32)]
        if IMAGE_PRICE_CUE_RE.search(context) and not INSTALLMENT_CUE_RE.search(context):
            amount = int(match.group(1))
            if amount >= 100_000:
                amounts.add(amount)
    for match in re.finditer(r"(?<!\d)(\d{1,2})[.,](\d{3})\s*میلیون(?:\s*تومان)?", value):
        amount = int(match.group(1)) * 1_000_000 + int(match.group(2)) * 1_000
        if amount >= 100_000:
            amounts.add(amount)
    return sorted(amounts)


def _price_to_integer(raw_value):
    if not raw_value:
        return None
    digits = re.sub(r"\D", "", normalize_digits(str(raw_value)))
    if not digits:
        return None
    try:
        amount = int(digits)
    except ValueError:
        return None
    return amount if amount >= 100_000 else None


def compare_image_prices_to_product(image_text, product_details):
    """Compare detected creative prices to current/original prices from the live product page."""
    text = normalize_digits(image_text or "")
    image_prices = extract_image_price_values(text)
    page_prices = sorted({
        amount for amount in (
            _price_to_integer((product_details or {}).get("discounted_price")),
            _price_to_integer((product_details or {}).get("original_price")),
        ) if amount is not None
    })
    # Match the affiliate's abbreviated format (e.g. «1999 تومان») only when
    # multiplying it by 1,000 exactly equals a live product-page price.
    for match in re.finditer(r"(?<!\d)(\d{3,5})\s*تومان", text):
        short_amount = int(match.group(1))
        implied_prices = [
            amount for amount in page_prices
            if amount >= 100_000 and amount % 1_000 == 0
            and amount // 1_000 == short_amount
        ]
        image_prices.extend(implied_prices)
    image_prices = sorted(set(image_prices))
    if not image_prices:
        # A video/photo that contains no displayed price cannot conflict with
        # the live caption price. But if OCR sees a price cue and cannot recover
        # its amount, fail closed rather than guessing.
        has_price_cue = bool(UNREADABLE_PRICE_CUE_RE.search(text))
        if has_price_cue:
            return {
                "ok": False, "status": "unverifiable",
                "reason": "price cue detected but numeric amount could not be recovered",
                "image_prices": [], "page_prices": page_prices,
            }
        return {
            "ok": True, "status": "no_price_detected",
            "reason": "no displayed price was detected; caption can use live product-page pricing",
            "image_prices": [], "page_prices": page_prices,
        }
    if not page_prices:
        return {"ok": False, "status": "unverifiable", "reason": "live product page did not expose a comparable price", "image_prices": image_prices, "page_prices": []}
    mismatched = [amount for amount in image_prices if amount not in page_prices]
    if mismatched:
        return {"ok": False, "status": "mismatch", "reason": "creative price differs from live product page", "image_prices": image_prices, "page_prices": page_prices, "mismatched_prices": mismatched}
    return {"ok": True, "status": "match", "reason": "all detected prices match the live product page", "image_prices": image_prices, "page_prices": page_prices}


# Demand profile based on published Iranian online-market reports.
# Digikala's 1403 report highlighted mobile phones, audio and wearables among
# its most-searched products. Its 1404 report showed faster growth in searches
# for "cheap" (+44%) and "discount" (+31%), plus a shift during the reported
# crisis period toward power banks, chargers and batteries. These are directional
# market signals, not a guarantee of sales for any individual affiliate product.
# Sources: https://dmboard.media/news/digikala-annual-report-1404/
#          https://digiato.com/iran-technology-news/digikala1403-report-has-been-published
CATEGORY_PRIORS = {
    "smartphones": 35,
    "audio_wearables": 34,
    "digital_accessories": 33,
    "power_backup": 32,
    "computer_network": 30,
    "gaming": 28,
    "kitchen_appliances": 24,
    "cleaning": 24,
    "home_living": 24,
    "home": 24,  # Legacy category.
    "automotive": 20,
    "tools": 18,
    "health_medical": 17,
    "beauty_personal_care": 17,
    "personal_care": 17,  # Legacy category.
    "kids_toys": 16,
    "sports_outdoors": 16,
    "kids_sports": 16,  # Legacy category.
    "travel": 16,
    "stationery_books": 13,
    "clothing": 12,
    "footwear": 12,
    "fashion_accessories": 12,
    "fashion": 12,  # Legacy category.
    "other": 9,
}

# Category trend priors represent external category-market demand signals only.
CATEGORY_TREND_POINTS = {
    "power_backup": 10,
    "smartphones": 7,
    "audio_wearables": 9,
    "digital_accessories": 8,
    "computer_network": 5,
    "gaming": 5,
    "kitchen_appliances": 4,
    "cleaning": 4,
    "home_living": 4,
    "home": 4,
    "automotive": 3,
    "tools": 2,
    "health_medical": 3,
    "beauty_personal_care": 3,
    "personal_care": 3,
    "kids_toys": 2,
    "sports_outdoors": 2,
    "kids_sports": 2,
    "travel": 2,
    "stationery_books": 1,
    "clothing": 1,
    "footwear": 1,
    "fashion_accessories": 1,
    "fashion": 1,
    "other": 1,
}



def category_market_demand_score(category):
    """Return a category-only demand score based on external market signals.

    Source-video engagement, product price, discount, and freshness are
    deliberately excluded. Those may be recorded separately, but they must not
    influence which product family is selected for publication.
    """
    key = str(category or "other").strip().lower() or "other"
    category_points = CATEGORY_PRIORS.get(key, CATEGORY_PRIORS["other"])
    trend_points = CATEGORY_TREND_POINTS.get(key, CATEGORY_TREND_POINTS["other"])
    return min(75, int(category_points) + int(trend_points))


def score_product_potential(item, now=None):
    """
    Explainable 0-100 diagnostic score. The market-demand component uses only
    category-level market signals. Telegram view velocity, affordability,
    discounts, content clarity, and freshness are separate non-market-demand
    diagnostics and are not used to rank alternative product families.
    """
    now = now or datetime.now(timezone.utc)
    caption = str(item.get("source_caption") or "")
    category = classify_product_category(caption)
    category_points = CATEGORY_PRIORS.get(category, CATEGORY_PRIORS["other"])

    view_count = item.get("views")
    age_hours = None
    try:
        published = datetime.fromisoformat(str(item.get("source_date") or "").replace("Z", "+00:00"))
        if published.tzinfo is None:
            published = published.replace(tzinfo=timezone.utc)
        age_hours = max(0.25, (now.astimezone(timezone.utc) - published.astimezone(timezone.utc)).total_seconds() / 3600)
    except (ValueError, TypeError):
        pass
    if view_count is None or age_hours is None:
        # Unknown engagement is neutral; it must not punish an item solely
        # because Telegram did not expose its view count/date in the preview.
        view_points = 10
    else:
        views_per_hour = max(0, float(view_count)) / max(age_hours, 0.25)
        view_points = min(25, round(25 * math.log1p(views_per_hour) / math.log1p(1000)))

    trend_points = CATEGORY_TREND_POINTS.get(category, CATEGORY_TREND_POINTS["other"])
    # The market-demand score is category-market-only: no Telegram views,
    # price/affordability, discount wording, or source freshness is included.
    market_demand_score = category_market_demand_score(category)

    # Keep normalized caption solely for separate price/discount diagnostics.
    normalized_caption = normalize_digits(caption).lower()
    prices = extract_source_price_values(caption)
    price = min(prices) if prices else None
    if price is None:
        affordability_points = 5
    elif price <= 2_000_000:
        affordability_points = 10
    elif price <= 5_000_000:
        affordability_points = 9
    elif price <= 10_000_000:
        affordability_points = 7
    elif price <= 20_000_000:
        affordability_points = 5
    elif price <= 40_000_000:
        affordability_points = 3
    else:
        affordability_points = 1

    discount_points = 0
    percent_match = re.search(r"(?<!\d)(\d{1,2})\s*(?:٪|%)\s*(?:تخفیف)?", normalized_caption)
    if percent_match:
        discount_points = min(10, round(int(percent_match.group(1)) * 0.35))
    elif len(prices) >= 2:
        original, discounted = max(prices), min(prices)
        if original > discounted:
            discount_points = min(10, round(10 * (original - discounted) / original))
    if discount_points == 0 and re.search(r"تخفیف|حراج|فروش\s*ویژه|قیمت\s*استثنایی", normalized_caption):
        discount_points = 3

    content_points = 0
    if len(caption.strip()) >= 50:
        content_points += 1
    if re.search(r"\d|ویژگی|قابلیت|ضد\s*آب|بی\s*سیم|هوشمند|چندکاره|قابل\s*حمل|4k|8k", caption, re.IGNORECASE):
        content_points += 1
    if re.search(r"[!?؟❗🔥😳🤯✨]", caption):
        content_points += 1

    if age_hours is None:
        freshness_points = 1
    else:
        age_days = max(0, age_hours / 24)
        freshness_points = 2 if age_days <= 1 else 1 if age_days <= 7 else 0

    total = min(100, market_demand_score + view_points + affordability_points + discount_points + content_points + freshness_points)
    return {
        "score": int(total),
        "market_demand_score": int(market_demand_score),
        "category": category,
        "category_demand_points": int(category_points),
        "view_points": int(view_points),
        "trend_points": int(trend_points),
        "affordability_points": int(affordability_points),
        "discount_points": int(discount_points),
        "price_toman": price,
    }


def source_publication_sort_key(item):
    """Sort videos by their actual Dayan_video publish time, newest first.

    Telegram message IDs are retained only as a deterministic fallback when
    the public preview does not expose a parseable publication timestamp.
    """
    try:
        message_id = int(item.get("source_message_id", 0) or 0)
    except (TypeError, ValueError, OverflowError):
        message_id = 0

    raw_date = item.get("source_date")
    try:
        published_at = datetime.fromisoformat(
            str(raw_date).strip().replace("Z", "+00:00")
        )
        if published_at.tzinfo is None:
            published_at = published_at.replace(tzinfo=timezone.utc)
        timestamp = published_at.astimezone(timezone.utc).timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return (1, -message_id, 0)

    return (0, -timestamp, -message_id)


def select_next_candidate(queue, overrides, sent_product_codes=None, *, preserve_queue_order=False):
    """Select a product group; optionally preserve the caller's explicit category rotation."""
    sent_codes = {str(code) for code in (sent_product_codes or [])}
    candidates = []
    for item in queue:
        product_ref = resolve_product_ref(item, overrides)
        if not product_ref or str(product_ref.get("code")) in sent_codes:
            continue
        media_type = item.get("media_type") or (
            "video" if item.get("video_url") or item.get("source_video_available") else "photo"
        )
        if media_type != "video":
            continue
        candidates.append((item, product_ref))

    if not candidates:
        return None, None

    def recency_key(candidate):
        item = candidate[0]
        return (
            source_publication_sort_key(item),
            int(item.get("cycle_product_repeat", 0) or 0),
            str(item.get("source_last_published_at") or "9999"),
            -int(item.get("market_demand_score", 0) or 0),
        )

    # The normal default remains newest-source-first. The publisher's category
    # rotation explicitly opts out so that a later sort cannot undo family diversity.
    if not preserve_queue_order:
        candidates.sort(key=recency_key)
    product_groups = {}
    for candidate in candidates:
        item, product_ref = candidate
        code = str(product_ref.get("code") or "").strip()
        group_key = code or f"source:{item.get('source_message_id', '')}"
        product_groups.setdefault(group_key, []).append(candidate)

    # Within one product only, a confidently detected Persian-speaking clip
    # outranks non-Persian, silent, or unclassified alternatives. All variants
    # remain available as fallbacks if the preferred clip fails quality checks.
    ordered = []
    for variants in product_groups.values():
        def variant_key(candidate):
            item = candidate[0]
            try:
                confidence = float(item.get("speech_language_confidence", 0) or 0)
            except (TypeError, ValueError, OverflowError):
                confidence = 0.0
            is_confident_persian = (
                str(item.get("speech_language") or "").lower() == "fa"
                and confidence >= 0.60
            )
            return (0 if is_confident_persian else 1, recency_key(candidate))

        variants.sort(key=variant_key)
        ordered.extend(variants)

    return ordered[0][0], ordered[0][1]
def rank_archive_candidates(posts, overrides, sent_product_codes=None, sent_source_ids=None, now=None,
                            rejected_product_codes=None, rejected_source_ids=None):
    """Score recent archive posts, excluding creatives rejected by the price verifier."""
    sent_codes = {str(code) for code in (sent_product_codes or [])}
    sent_ids = {int(value) for value in (sent_source_ids or [])}
    rejected_codes = {str(code) for code in (rejected_product_codes or [])}
    rejected_ids = {int(value) for value in (rejected_source_ids or [])}
    used_codes = set(sent_codes) | rejected_codes
    prepared_posts = []
    # A video for a product outranks every photo of the same product, even if
    # the photo post is newer. Recency ranks candidates within each media class.
    for item in sorted(
        posts,
        key=lambda post: (
            0 if post.get("video_url") else 1,
            -int(post.get("source_message_id", 0) or 0),
        ),
    ):
        message_id = int(item.get("source_message_id", 0) or 0)
        if message_id in sent_ids or message_id in rejected_ids:
            continue
        media_type = "video" if item.get("video_url") else "photo" if item.get("photo_url") else None
        if media_type is None:
            continue
        product_ref = resolve_product_ref(item, overrides)
        if not product_ref:
            continue
        code = str(product_ref.get("code"))
        if code in used_codes:
            continue
        used_codes.add(code)
        ranking = score_product_potential(item, now=now)
        candidate = dict(item)
        candidate["media_type"] = media_type
        candidate["popularity_score"] = ranking["score"]
        candidate["market_demand_score"] = ranking["market_demand_score"]
        candidate["product_category"] = ranking["category"]
        prepared_posts.append(candidate)
    return prepared_posts


def rank_video_cycle_candidates(posts, overrides, cycle_seen_source_ids=None,
                                cycle_seen_product_codes=None, rejected_source_ids=None,
                                rejected_product_codes=None, now=None):
    """Return unpublished Dayan source videos in strict newest-first order.

    Source-message identity prevents replaying the same clip; product-level
    exclusions prevent different clips for one product from appearing too close
    together. Products become eligible again when the caller's cooldown expires.
    """
    seen_ids = {int(value) for value in (cycle_seen_source_ids or [])}
    seen_codes = {str(value) for value in (cycle_seen_product_codes or [])}
    rejected_ids = {int(value) for value in (rejected_source_ids or [])}
    rejected_codes = {str(value) for value in (rejected_product_codes or [])}
    ranked = []
    for item in posts:
        if not (item.get("video_url") or item.get("source_video_available")):
            continue
        source_id = int(item.get("source_message_id", 0) or 0)
        if not source_id or source_id in seen_ids or source_id in rejected_ids:
            continue
        product_ref = resolve_product_ref(item, overrides)
        if not product_ref:
            continue
        code = str(product_ref.get("code") or "")
        if not code or code in seen_codes or code in rejected_codes:
            continue
        ranking = score_product_potential(item, now=now)
        candidate = dict(item)
        candidate["media_type"] = "video"
        candidate["popularity_score"] = ranking["score"]
        candidate["market_demand_score"] = ranking["market_demand_score"]
        candidate["product_category"] = ranking["category"]
        candidate["price_toman"] = ranking["price_toman"]
        candidate["cycle_product_repeat"] = 0
        ranked.append(candidate)

    ranked.sort(key=lambda item: (
        source_publication_sort_key(item),
        -int(item.get("market_demand_score", 0) or 0),
    ))
    return ranked


def video_catalog_record(item, overrides):
    """Persist durable video metadata but never an expiring Telegram CDN URL."""
    if not (item.get("video_url") or item.get("source_video_available")):
        return None
    source_id = int(item.get("source_message_id", 0) or 0)
    if not source_id:
        return None
    product_ref = resolve_product_ref(item, overrides)
    if not product_ref:
        return None
    return {
        "source_message_id": source_id,
        "source_url": item.get("source_url") or f"https://t.me/{SOURCE_CHANNEL}/{source_id}",
        "source_caption": item.get("source_caption", ""),
        "product_refs": [product_ref],
        "source_date": item.get("source_date"),
        "views": item.get("views"),
        "source_video_available": True,
    }


def _merge_partner_api_product_details(page_details, product_ref):
    """Fill missing title/current price only from an exact product-ID partner record."""
    details = dict(page_details or {})
    partner = (product_ref or {}).get("partner_api_details")
    if not isinstance(partner, dict):
        return details

    partner_title = str(partner.get("title") or "").strip()
    if partner_title and (
        not details.get("title") or is_generic_store_title(details.get("title"))
    ):
        details["title"] = partner_title

    def amount(value):
        try:
            parsed = int(float(str(value).replace(",", "").strip()))
        except (TypeError, ValueError, OverflowError):
            return None
        return parsed if parsed > 0 else None

    original = amount(partner.get("price_toman"))
    discounted = amount(partner.get("discount_price_toman"))
    if original and discounted and discounted < original:
        if not details.get("original_price"):
            details["original_price"] = _format_price(original)
        if not details.get("discounted_price"):
            details["discounted_price"] = _format_price(discounted)
    elif discounted and not details.get("discounted_price"):
        details["discounted_price"] = _format_price(discounted)
    elif original and not details.get("discounted_price") and not details.get("original_price"):
        details["discounted_price"] = _format_price(original)

    details["partner_api_verified"] = bool(
        partner.get("product_id")
        and str(partner.get("product_id")) == str((product_ref or {}).get("code") or "")
        and details.get("title")
        and (details.get("discounted_price") or details.get("original_price"))
    )
    if details["partner_api_verified"]:
        details["partner_api_source"] = "dayan_partner_product_api"
    return details


def select_next_price_verified_candidate(
    queue, overrides, sent_product_codes, store_base, state,
    *, allow_published_product_repeats=False, product_store_resolver=None,
    preserve_queue_order=False, selection_budget=None,
):
    """Select the newest eligible source item without adding product-side video gates.

    Source-channel videos are pre-reviewed upstream and authoritative for
    their product reference and media. Their first caption line is only an
    unverified title candidate, never proof of the product name. Do not require a live price,
    current stock lookup, banner/SMS extraction or creative OCR to publish them.
    The older photo path keeps its independent safeguards.
    """
    stock_skipped_codes = set()
    checks_this_run = 0
    shared_limit = MAX_PRICE_CHECK_CANDIDATES_PER_RUN
    if isinstance(selection_budget, dict):
        try:
            shared_limit = max(
                1,
                min(
                    MAX_PRICE_CHECK_CANDIDATES_PER_RUN,
                    int(selection_budget.get("limit", MAX_PRICE_CHECK_CANDIDATES_PER_RUN)),
                ),
            )
        except (TypeError, ValueError, OverflowError):
            shared_limit = MAX_PRICE_CHECK_CANDIDATES_PER_RUN

    while True:
        shared_used = 0
        if isinstance(selection_budget, dict):
            try:
                shared_used = max(0, int(selection_budget.get("used", 0) or 0))
            except (TypeError, ValueError, OverflowError):
                shared_used = 0
        if checks_this_run >= MAX_PRICE_CHECK_CANDIDATES_PER_RUN or shared_used >= shared_limit:
            if isinstance(selection_budget, dict):
                selection_budget["used"] = shared_used
            print(
                f"::warning::Checked {shared_used if isinstance(selection_budget, dict) else checks_this_run} "
                "candidates without a live product price; remaining candidates will be assessed on a later scheduled run."
            )
            return None, None, None, None

        eligible = []
        for item in queue:
            product_ref = resolve_product_ref(item, overrides)
            code = str(product_ref.get("code")) if product_ref else ""
            if not product_ref or not re.fullmatch(r"\d{4,8}", code):
                continue
            is_video = bool(item.get("video_url") or item.get("source_video_available"))
            if code in stock_skipped_codes:
                continue
            # Stock is not a publication gate for pre-reviewed Dayan source videos.
            if not is_video and availability_cache_is_blocked(state, code):
                stock_skipped_codes.add(code)
                continue
            eligible.append(item)

        blocked_product_codes = (
            set()
            if allow_published_product_repeats
            else set(sent_product_codes or set())
        )
        chosen, product_ref = select_next_candidate(
            eligible,
            overrides,
            blocked_product_codes,
            preserve_queue_order=preserve_queue_order,
        )
        if not chosen or not product_ref:
            return None, None, None, None

        checks_this_run += 1
        if isinstance(selection_budget, dict):
            try:
                selection_budget["used"] = max(
                    0, int(selection_budget.get("used", 0) or 0)
                ) + 1
            except (TypeError, ValueError, OverflowError):
                selection_budget["used"] = checks_this_run
        product_ref = dict(product_ref)
        code = str(product_ref.get("code") or "")
        is_video = bool(chosen.get("video_url") or chosen.get("source_video_available"))

        if is_video:
            source_caption = str(chosen.get("source_caption") or "")
            clean_lines = [
                line.strip()
                for line in clean_caption(source_caption).splitlines()
                if line.strip()
            ]
            title = next(
                (
                    line for line in clean_lines
                    if len(line) <= 100
                    and is_likely_product_name(line, max_length=85)
                    and not URL_RE.search(line)
                    and not re.fullmatch(r"\\d{4,8}", normalize_digits(line))
                    and not re.search(r"قیمت|تومان|ریال|پیامک|ثبت سفارش|ارسال عدد|شماره", line)
                ),
                "",
            )
            source_price = None
            for line in source_caption.splitlines():
                normalized_line = normalize_digits(line).replace("٬", ",").replace("،", ",")
                if "تومان" not in normalized_line:
                    continue
                price_match = re.search(
                    r"(?<!\\d)(\\d{1,3}(?:,\\d{3})+|\\d{5,})(?!\\d)",
                    normalized_line,
                )
                if price_match:
                    source_price = re.sub(r"\\D", "", price_match.group(1))
                    break
            product_details = {
                "title": title or "",
                "discounted_price": source_price,
                "original_price": None,
                "features": [],
                "availability_status": "unknown",
                "availability_source": "dayan_source_channel",
                "page_found": False,
                "source_details_trusted": True,
                "source_title_unverified": True,
                "partner_api_verified": False,
            }
            chosen["stock_confidence"] = "dayan_source_channel_trusted"
            print(
                f"DAYAN_SOURCE_FACTS_ACCEPTED source={int(chosen.get('source_message_id', 0) or 0)} "
                f"product_code={code} price_from_source={'yes' if source_price else 'not_provided'} "
                "external_product_checks=disabled"
            )
            return chosen, product_ref, product_details, None

        if product_store_resolver is not None:
            try:
                resolved_shop = product_store_resolver(product_ref, chosen)
            except Exception as exc:
                resolved_shop = None
                print(
                    "DAYAN_PRODUCT_SHOP_RESOLUTION_INCONCLUSIVE "
                    f"error_type={type(exc).__name__}; using configured store context."
                )
            if resolved_shop is False:
                # The source supplies an exact product ID. A failed auxiliary shop
                # lookup must not veto an otherwise live-priced source video.
                resolved_shop = None
            if isinstance(resolved_shop, str) and resolved_shop.strip():
                product_ref["shop_domain"] = resolved_shop.strip().lower()

        selected_store_base = (
            normalize_store_host(str(product_ref["shop_domain"]))
            if product_ref.get("shop_domain")
            else store_base
        )
        selected_shop_host = (urlparse(selected_store_base).hostname or "").lower()
        affiliate_url = make_affiliate_url(selected_store_base, product_ref)
        sanitized_photo_path = None
        check = {"ok": False, "status": "live_price_missing", "image_prices": [], "page_prices": []}

        try:
            product_details = fetch_product_details(affiliate_url)
            product_details = _merge_partner_api_product_details(product_details, product_ref)
            availability_status = product_details.get("availability_status", "unknown")
            record_product_stock_observation(
                state,
                code,
                availability_status,
                product_details.get("availability_source", "unknown"),
                shop_domain=selected_shop_host,
            )

            if is_video:
                # This is deliberately the only product-side publication gate:
                # a current, product-specific price must be available.
                live_prices = [
                    amount for amount in (
                        _price_to_integer(product_details.get("discounted_price")),
                        _price_to_integer(product_details.get("original_price")),
                    )
                    if amount is not None
                ]
                if live_prices:
                    chosen["stock_confidence"] = "dayan_source_reviewed"
                    check = {
                        "ok": True,
                        "status": "live_price_available",
                        "reason": "exact product URL returned a current price; source video is pre-reviewed",
                        "image_prices": [],
                        "page_prices": sorted(set(live_prices)),
                    }
                else:
                    check = {
                        "ok": False,
                        "status": "live_price_missing",
                        "reason": "the exact product page did not return a current numeric price",
                        "image_prices": [],
                        "page_prices": [],
                    }
            else:
                # Non-video items are not part of the normal Dayan publishing
                # rotation, but preserve their legacy safeguards if encountered.
                if availability_status == "out_of_stock":
                    stock_skipped_codes.add(code)
                    check = {
                        "ok": False, "status": "out_of_stock",
                        "reason": "non-video product is out of stock",
                        "image_prices": [], "page_prices": [],
                    }
                elif availability_status == "unknown" and not (
                    product_details.get("page_found")
                    and (product_details.get("discounted_price") or product_details.get("original_price"))
                ):
                    check = {
                        "ok": False, "status": "live_price_missing",
                        "reason": "non-video item has no verified live price",
                        "image_prices": [], "page_prices": [],
                    }
                else:
                    sanitized_photo_path, check = prepare_price_cropped_photo(chosen, product_details)

        except Exception as exc:
            product_details = None
            check = {
                "ok": False,
                "status": "unverifiable",
                "reason": f"live product lookup raised {type(exc).__name__}",
                "image_prices": [],
                "page_prices": [],
            }

        source_id = int(chosen.get("source_message_id", 0) or 0)
        if check.get("ok"):
            print(
                f"Pre-publication data check passed source={source_id} "
                f"product_code={code} media={'video' if is_video else 'photo'} "
                f"status={check.get('status')} "
                f"live_prices={check.get('page_prices', [])}."
            )
            clear_price_lookup_failure(state, code)
            return chosen, product_ref, product_details, sanitized_photo_path

        if sanitized_photo_path and os.path.exists(sanitized_photo_path):
            os.remove(sanitized_photo_path)
        # A failed current price is product-scoped, not source-post-scoped. Record
        # a short retry window and remove every source variant carrying this code.
        record_price_lookup_failure(state, code, check.get("status", "unverifiable"))
        queue[:] = [
            item for item in queue
            if str((resolve_product_ref(item, overrides) or {}).get("code") or "") != code
        ]
        print(
            f"::warning::Skipping source={source_id}, product_code={code}: "
            f"live_price_check={check.get('status', 'unverifiable')}; "
            "no permanent content rejection was recorded."
        )


def fetch_preview(before_id=None):
    url = SOURCE_URL
    if before_id is not None:
        url += f"?before={int(before_id)}"
    response = SESSION.get(url, timeout=HTTP_TIMEOUT)
    response.raise_for_status()
    if "tgme_widget_message" not in response.text:
        # An older cursor may be beyond the beginning of the channel archive.
        # A normal channel shell without post markup is treated as the end only
        # for paginated historical scans; unexpected latest-page markup still fails closed.
        if before_id is not None and "tgme_channel_info" in response.text:
            return []
        raise RuntimeError("Telegram preview did not contain expected public-channel message markup.")
    return parse_preview(response.text)

def normalize_store_host(value):
    raw = (value or "").strip()
    if not raw:
        raise RuntimeError("Missing DAYAN_STORE_HOST secret. Add your personal Dayan store host from your affiliate panel.")
    if "://" not in raw:
        raw = "https://" + raw
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    supported = host.endswith(".affdn.ir") or host.endswith(".affdn.com")
    if parsed.scheme != "https" or not supported or host in ("affdn.ir", "affdn.com"):
        raise RuntimeError("DAYAN_STORE_HOST must be your personal HTTPS subdomain ending in .affdn.ir or .affdn.com.")
    if parsed.username or parsed.password or parsed.port or parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise RuntimeError("DAYAN_STORE_HOST must contain only your personal hostname, without credentials, a path, query, or port.")
    return f"https://{host}"

def make_affiliate_url(store_base, product_ref):
    if isinstance(product_ref, str):
        product_ref = {"route": "fastcart", "code": product_ref}
    route = str(product_ref.get("route", "fastcart")).lower()
    code = str(product_ref.get("code", "")).strip()
    if route not in ("fastcart", "lead") or not re.fullmatch(r"\d{4,8}", code):
        raise RuntimeError("Refusing to create an affiliate URL from an invalid route or product code.")
    selected_store = (
        normalize_store_host(str(product_ref.get("shop_domain")))
        if product_ref.get("shop_domain")
        else store_base
    )
    return f"{selected_store}/{route}/{code}"

def resolve_product_ref(item, overrides):
    override = overrides.get(str(item["source_message_id"]))
    if isinstance(override, dict):
        code = str(override.get("product_code", override.get("code", ""))).strip()
        route = str(override.get("route", "fastcart")).strip().lower()
        if route in ("fastcart", "lead") and re.fullmatch(r"\d{4,8}", code):
            return {"route": route, "code": code}
        return None
    if override:
        code = str(override).strip()
        if re.fullmatch(r"\d{4,8}", code):
            matches = [ref for ref in item.get("product_refs", []) if str(ref.get("code")) == code]
            if len(matches) == 1:
                return matches[0]
            if not matches:
                return {"route": "fastcart", "code": code}
        return None
    refs = item.get("product_refs", [])
    unique = {(str(ref.get("route", "fastcart")).lower(), str(ref.get("code", ""))) for ref in refs}
    if len(unique) != 1:
        return None
    route, code = next(iter(unique))
    if route not in ("fastcart", "lead") or not re.fullmatch(r"\d{4,8}", code):
        return None
    return {"route": route, "code": code}

def choose_next_publish_interval_minutes():
    """Use the 40-minute minimum successful-publication interval across all schedulers."""
    return MIN_PUBLISH_INTERVAL_MINUTES


def publish_cooldown_remaining_seconds(state, now=None):
    """Return when to start so the next successful post lands about 47 minutes later.

    The next processing cycle starts early by the previous successful cycle's
    duration. All three schedulers use this same compensation.
    """
    now = now or datetime.now(TIMEZONE)
    state = state or {}
    raw = state.get("last_published_at")
    if not raw:
        return 0
    try:
        previous = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        if previous.tzinfo is None:
            previous = previous.replace(tzinfo=TIMEZONE)
        elapsed = (now - previous).total_seconds()
    except (TypeError, ValueError, OverflowError):
        return 0
    try:
        interval_minutes = int(
            state.get("next_publish_interval_minutes", DEFAULT_PUBLISH_INTERVAL_MINUTES)
        )
    except (TypeError, ValueError, OverflowError):
        interval_minutes = DEFAULT_PUBLISH_INTERVAL_MINUTES
    interval_minutes = max(
        MIN_PUBLISH_INTERVAL_MINUTES,
        min(MAX_PUBLISH_INTERVAL_MINUTES, interval_minutes),
    )
    try:
        previous_duration = max(0, int(state.get("last_publish_duration_seconds", 0) or 0))
    except (TypeError, ValueError, OverflowError):
        previous_duration = 0
    dispatch_lead_seconds = min(interval_minutes * 60, previous_duration)
    return max(0, int(interval_minutes * 60 - dispatch_lead_seconds - elapsed))


PRODUCT_PRICE_LOOKUP_BACKOFF_MINUTES = 90
PRODUCT_PRICE_BACKOFF_MAX_ENTRIES = 1200


def record_price_lookup_failure(state, product_code, status, now=None):
    """Temporarily defer one exact product after its live page has no usable price."""
    code = str(product_code or "").strip()
    if not code:
        return None
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)
    entries = state.get("product_price_backoff")
    if not isinstance(entries, dict):
        entries = {}
    retry_at = current + timedelta(minutes=PRODUCT_PRICE_LOOKUP_BACKOFF_MINUTES)
    entries[code] = {
        "failed_at": current.isoformat(),
        "retry_after": retry_at.isoformat(),
        "status": str(status or "unverifiable")[:64],
    }
    if len(entries) > PRODUCT_PRICE_BACKOFF_MAX_ENTRIES:
        ranked = sorted(
            entries.items(),
            key=lambda item: str((item[1] or {}).get("failed_at") or "")
            if isinstance(item[1], dict) else "",
            reverse=True,
        )
        entries = dict(ranked[:PRODUCT_PRICE_BACKOFF_MAX_ENTRIES])
    state["product_price_backoff"] = entries
    return retry_at


def active_price_lookup_backoff_codes(state, now=None):
    """Return products whose failed live-price lookup is still in its retry window."""
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)
    entries = state.get("product_price_backoff")
    if not isinstance(entries, dict):
        return set()
    active = set()
    for code, entry in list(entries.items()):
        if not isinstance(entry, dict):
            entries.pop(code, None)
            continue
        try:
            retry_at = datetime.fromisoformat(str(entry.get("retry_after") or "").replace("Z", "+00:00"))
            if retry_at.tzinfo is None:
                retry_at = retry_at.replace(tzinfo=timezone.utc)
            retry_at = retry_at.astimezone(timezone.utc)
        except (TypeError, ValueError, OverflowError):
            entries.pop(code, None)
            continue
        if retry_at > current:
            active.add(str(code))
        else:
            entries.pop(code, None)
    state["product_price_backoff"] = entries
    return active


def clear_price_lookup_failure(state, product_code):
    entries = state.get("product_price_backoff")
    if isinstance(entries, dict):
        entries.pop(str(product_code or "").strip(), None)


PRODUCT_BENEFITS = [
    "ℹ️ قیمت و موجودی نهایی را هنگام ثبت سفارش در صفحه فروشگاه بررسی کنید.",
]
PRICE_NUMBER_RE = re.compile(r"(?<!\d)(\d{1,3}(?:[,٬،]\d{3})+|\d{4,})(?!\d)")

def _format_price(raw_value):
    if raw_value is None:
        return None
    normalized = normalize_digits(str(raw_value)).replace("٬", ",").replace("،", ",")
    digits = re.sub(r"\D", "", normalized)
    if not digits:
        return None
    try:
        amount = int(digits)
    except ValueError:
        return None
    if amount < 1000:
        return None
    return f"{amount:,} تومان"

def _price_from_text(text):
    normalized = normalize_digits(text or "")
    match = PRICE_NUMBER_RE.search(normalized)
    return _format_price(match.group(1)) if match else None

def _iter_jsonld(value):
    if isinstance(value, list):
        for child in value:
            yield from _iter_jsonld(child)
    elif isinstance(value, dict):
        yield value
        for key in ("@graph", "mainEntity", "itemListElement"):
            if key in value:
                yield from _iter_jsonld(value[key])

def _price_after_label(text, labels):
    normalized = normalize_digits(text or "").replace("٬", ",").replace("،", ",")
    for label in labels:
        for match in re.finditer(re.escape(label), normalized, re.IGNORECASE):
            excerpt = normalized[match.end():match.end() + 100]
            price_match = PRICE_NUMBER_RE.search(excerpt)
            if price_match:
                formatted = _format_price(price_match.group(1))
                if formatted:
                    return formatted
    return None

VIDEO_FILE_RE = re.compile(r"\.(?:mp4|m4v|webm|mov)(?:$|[?#])", re.IGNORECASE)
_MULTI_LABEL_PUBLIC_SUFFIXES = {"co.uk", "com.au", "co.nz", "co.ir", "org.ir", "net.ir", "ac.ir", "gov.ir"}


def _site_suffix(host):
    labels = (host or "").lower().strip(".").split(".")
    if len(labels) < 2:
        return host
    tail2 = ".".join(labels[-2:])
    width = 3 if tail2 in _MULTI_LABEL_PUBLIC_SUFFIXES and len(labels) >= 3 else 2
    return ".".join(labels[-width:])


def safe_product_video_url(raw_url, page_url, explicit_video_source=False):
    """Accept only direct HTTPS video assets on the product site's own domain family."""
    if not raw_url or not page_url:
        return None
    url = urljoin(page_url, str(raw_url).strip())
    try:
        page = urlparse(page_url)
        media = urlparse(url)
    except ValueError:
        return None
    if media.scheme.lower() != "https" or not media.hostname or media.username or media.password:
        return None
    if not explicit_video_source and not VIDEO_FILE_RE.search(media.path or ""):
        return None
    host = media.hostname.lower().rstrip(".")
    page_host = (page.hostname or "").lower().rstrip(".")
    if not host or not page_host:
        return None
    # Product media may use a sibling CDN under the same registered domain;
    # unrelated third-party player pages and arbitrary remote URLs are excluded.
    if _site_suffix(host) != _site_suffix(page_host):
        return None
    if host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
        return None
    return url


def _has_product_video_context(node):
    """Reject site-wide hero/promotional videos unless embedded in product media."""
    for ancestor in [node, *list(node.parents)[:7]]:
        identity = " ".join([
            str(ancestor.get("id", "")),
            " ".join(ancestor.get("class", [])) if isinstance(ancestor.get("class", []), list) else str(ancestor.get("class", "")),
        ]).lower()
        if re.search(r"product|gallery|detail|woocommerce|item-media|product-media", identity):
            return True
    return False


def extract_product_video_url(page_html, page_url):
    """Find a direct, product-associated video source on the affiliate product page."""
    if not page_html or not page_url:
        return None
    soup = BeautifulSoup(page_html, "html.parser")
    page_host = urlparse(page_url).hostname or ""
    route_match = re.search(r"/(?:fastcart|lead)/(\d{4,8})(?:/|$)", urlparse(page_url).path or "")
    product_code = route_match.group(1) if route_match else None
    product_title_node = soup.select_one("h1")
    product_title = product_title_node.get_text(" ", strip=True).lower() if product_title_node else ""
    title_tokens = {token for token in re.findall(r"[a-z0-9\u0600-\u06ff]{3,}", product_title) if token not in {"مدل", "تومان", "محصول", "product"}}

    candidates = []
    for node in soup.select("video[src], video source[src], source[src][type^='video/']"):
        raw_url = node.get("src")
        raw_text = str(raw_url or "")
        code_in_url = bool(product_code and product_code in raw_text)
        if code_in_url or _has_product_video_context(node):
            candidates.append((raw_url, True))

    # Open Graph and Twitter video tags are commonly site-wide defaults.
    # Accept them only when the asset URL itself identifies this product.
    for selector in (
        'meta[property="og:video:secure_url"]',
        'meta[property="og:video:url"]',
        'meta[property="og:video"]',
        'meta[name="twitter:player:stream"]',
    ):
        for node in soup.select(selector):
            value = node.get("content")
            if value and product_code and product_code in str(value):
                candidates.append((value, True))

    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.string or script.get_text())
        except (json.JSONDecodeError, TypeError):
            continue
        for entry in _iter_jsonld(data):
            types = entry.get("@type", [])
            if isinstance(types, str):
                types = [types]
            if "VideoObject" not in types:
                continue
            entry_name = str(entry.get("name", "")).lower()
            entry_tokens = {token for token in re.findall(r"[a-z0-9\u0600-\u06ff]{3,}", entry_name)}
            title_overlap = len(title_tokens & entry_tokens)
            for key in ("contentUrl", "url"):
                raw_url = entry.get(key)
                if raw_url and (
                    (product_code and product_code in str(raw_url))
                    or (title_overlap >= min(2, len(title_tokens)) and title_tokens)
                ):
                    candidates.append((raw_url, True))

    # Loose .mp4 URLs in arbitrary scripts are NOT sufficient by themselves:
    # only accept these when the product code is embedded in the asset URL.
    if product_code:
        for raw_url in re.findall(
            r"""(?i)(?:https?:)?//[^\s"'<>]+?\.mp4(?:\?[^\s"'<>]*)?|(?:/[A-Za-z0-9_./%\-]+)\.mp4(?:\?[^\s"'<>]*)?""",
            page_html,
        ):
            if product_code in raw_url:
                candidates.append((raw_url, False))

    seen = set()
    for raw_url, explicit in candidates:
        if isinstance(raw_url, list):
            raw_url = raw_url[0] if raw_url else None
        url = safe_product_video_url(raw_url, page_url, explicit_video_source=explicit)
        if url and url not in seen:
            return url
        if url:
            seen.add(url)
    return None


def extract_product_availability(page_html):
    """Conservatively classify stock using product structured data and visible stock labels."""
    if not page_html:
        return {"status": "unknown", "source": "no_page"}
    soup = BeautifulSoup(page_html, "html.parser")
    out_markers = (
        "اتمام موجودی", "تمام شده", "ناموجود", "موجود نیست",
        "موجود نمی باشد", "موجود نمی‌باشد", "فعلا موجود نیست",
        "فعلاً موجود نیست", "out of stock", "sold out", "unavailable",
        "discontinued",
    )
    in_markers = (
        "موجود در انبار", "موجود است", "قابل سفارش",
        "in stock", "instock", "available now",
    )

    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.string or script.get_text())
        except (json.JSONDecodeError, TypeError):
            continue
        for entry in _iter_jsonld(data):
            types = entry.get("@type", [])
            if isinstance(types, str):
                types = [types]
            if "Product" not in types and "Offer" not in types:
                continue
            offers = entry.get("offers", [entry]) if "Product" in types else [entry]
            if isinstance(offers, dict):
                offers = [offers]
            for offer in offers if isinstance(offers, list) else []:
                if not isinstance(offer, dict):
                    continue
                value = str(offer.get("availability", "")).lower().rsplit("/", 1)[-1].replace("_", "")
                if value in {"outofstock", "soldout", "discontinued"}:
                    return {"status": "out_of_stock", "source": "schema.org"}
                if value in {"instock", "limitedavailability", "onlineonly"}:
                    return {"status": "in_stock", "source": "schema.org"}

    selectors = (
        '[itemprop="availability"]', "[data-stock]", "[data-availability]",
        '[class*="stock-status"]', '[class*="availability"]',
        '[class*="out-of-stock"]', '[class*="sold-out"]',
    )
    for node in soup.select(", ".join(selectors)):
        attrs = " ".join(str(node.get(k, "")) for k in ("class", "id", "data-stock", "data-availability", "itemprop", "aria-label", "title"))
        signal = (attrs + " " + node.get_text(" ", strip=True)).lower().replace("-", " ").replace("_", " ")
        if any(marker in signal for marker in out_markers):
            return {"status": "out_of_stock", "source": "product_status"}
        if any(marker in signal for marker in in_markers) or signal.strip() in {"in stock", "instock"}:
            return {"status": "in_stock", "source": "product_status"}

    heading = soup.find("h1")
    if heading:
        for ancestor in list(heading.parents)[:5]:
            classes = ancestor.get("class", [])
            identity = " ".join([str(ancestor.get("id", "")), " ".join(classes) if isinstance(classes, list) else str(classes)])
            txt = ancestor.get_text(" ", strip=True)
            if len(txt) > 1800:
                continue
            if any(term in identity.lower() for term in ("product", "detail", "lead-page", "fast-cart")):
                if any(marker in txt.lower() for marker in out_markers):
                    return {"status": "out_of_stock", "source": "product_context"}
                if any(marker in txt.lower() for marker in in_markers):
                    return {"status": "in_stock", "source": "product_context"}

    return {"status": "unknown", "source": "no_reliable_stock_signal"}


STOCK_OUT_TTL_HOURS = 6
STOCK_LONG_TERM_OUT_DAYS = 14
STOCK_LONG_TERM_RECHECK_DAYS = 7
STOCK_UNKNOWN_TTL_MINUTES = 30


def record_product_stock_observation(
    state, product_code, status, source="unknown", now=None, *, shop_domain=None
):
    """Persist explicit stock evidence without turning unknown into out-of-stock.

    A product is considered persistently unavailable only after repeated explicit
    out-of-stock observations spanning 14 days. Such products are rechecked
    weekly; unknown or in-stock observations immediately clear the quarantine.
    """
    now = now or datetime.now(TIMEZONE)
    code = str(product_code)
    cache = state.setdefault("product_availability_cache", {})
    if not isinstance(cache, dict):
        cache = {}
        state["product_availability_cache"] = cache
    previous = cache.get(code, {})
    if not isinstance(previous, dict):
        previous = {}

    normalized_status = str(status or "unknown").strip().lower()
    if normalized_status not in {"in_stock", "out_of_stock", "unknown"}:
        normalized_status = "unknown"

    out_since = None
    confirmations = 0
    long_term = False
    if normalized_status == "out_of_stock":
        previous_since = previous.get("out_of_stock_since")
        if previous.get("status") == "out_of_stock" and previous_since:
            try:
                parsed = datetime.fromisoformat(str(previous_since).replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=TIMEZONE)
                out_since = parsed.astimezone(now.tzinfo or TIMEZONE)
            except (TypeError, ValueError, OverflowError):
                out_since = now
        else:
            out_since = now
        try:
            confirmations = int(previous.get("out_of_stock_confirmations", 0) or 0) + (
                1 if previous.get("status") == "out_of_stock" else 1
            )
        except (TypeError, ValueError, OverflowError):
            confirmations = 1
        elapsed = max(0.0, (now - out_since).total_seconds())
        long_term = (
            confirmations >= 3
            and elapsed >= STOCK_LONG_TERM_OUT_DAYS * 86400
        )

    entry = {
        "status": normalized_status,
        "source": str(source or "unknown")[:80],
        "shop_domain": str(shop_domain or previous.get("shop_domain") or "").lower() or None,
        "checked_at": now.isoformat(),
        "out_of_stock_since": out_since.isoformat() if out_since else None,
        "out_of_stock_confirmations": confirmations,
        "long_term_out_of_stock": long_term,
    }
    cache[code] = entry
    if len(cache) > MAX_VIDEO_CATALOG_ITEMS:
        state["product_availability_cache"] = dict(
            list(cache.items())[-MAX_VIDEO_CATALOG_ITEMS:]
        )
    return entry


def availability_cache_is_blocked(state, product_code, now=None, *, shop_domain=None):
    """Block only products that were explicitly confirmed out of stock.

    An unknown stock signal is not proof of unavailability; it must be
    rechecked against the live product page on each publishing cycle.
    """
    cache = state.get("product_availability_cache", {})
    entry = cache.get(str(product_code), {}) if isinstance(cache, dict) else {}
    if shop_domain:
        observed_shop = str(entry.get("shop_domain") or "").lower()
        # Legacy stock observations were made against the single default store.
        # They must not block a product resolved to a different partner shop.
        if observed_shop and observed_shop != str(shop_domain).lower():
            return False
        if not observed_shop:
            return False
    if entry.get("status") != "out_of_stock" or not entry.get("checked_at"):
        return False
    try:
        checked = datetime.fromisoformat(entry["checked_at"])
        current = now or datetime.now(TIMEZONE)
        if checked.tzinfo is None:
            checked = checked.replace(tzinfo=TIMEZONE)
        age = max(0.0, (current - checked).total_seconds())
    except (TypeError, ValueError):
        return False
    if bool(entry.get("long_term_out_of_stock")):
        ttl_seconds = STOCK_LONG_TERM_RECHECK_DAYS * 86400
    else:
        ttl_seconds = STOCK_OUT_TTL_HOURS * 3600
    return age < ttl_seconds


def _extract_product_features(soup):
    """Extract factual product specifications from tables, feature lists and Product JSON-LD."""
    candidates = []
    skip_re = re.compile(
        r"قیمت|تومان|ریال|ثبت سفارش|پیامک|اس ام اس|شماره|کد محصول|"
        r"پرداخت|پرداخت درب منزل|ارسال سریع|ارسال رایگان|هزینه ارسال|"
        r"ضمانت|تعویض|بازگشت|برگشت|موجودی|ناموجود|افزودن به سبد|"
        r"مشخصات محصول|ویژگی های محصول|ویژگی‌های محصول|توضیحات تکمیلی|"
        r"محصولات مرتبط|پیشنهاد ویژه|خرید اینترنتی",
        re.IGNORECASE,
    )

    def add(label, value=None, *, force=False):
        if value is not None:
            text = f"{label}: {value}"
        else:
            text = str(label or "")
        text = re.sub(r"\s+", " ", html_lib.unescape(text)).strip(" •▪️🔹🔸-–—")
        text = re.sub(r"^(?:سایر توضیحات|ویژگی|مشخصات)\s*[:：]\s*", "", text).strip()
        if not text or len(text) < 5 or len(text) > 180:
            return
        if skip_re.search(text):
            return
        # Avoid prices and links even when a store uses unexpected labels.
        if re.search(r"https?://|www\.|@\w+|\d{1,3}(?:[,،٬]\d{3}){2}", text):
            return
        if not force and ":" not in text and not re.search(
            r"جنس|بدنه|رویه|زیره|توان|ولتاژ|فرکانس|ابعاد|وزن|ظرفیت|باتری|شارژ|"
            r"سرعت|رزولوشن|حافظه|تعداد|حالت|ضد ?آب|بلوتوث|درگاه|سایز|اندازه|"
            r"قابلیت|نوع|قدرت|برد|سازگار|خروجی|ورودی|material|power|voltage|"
            r"capacity|battery|resolution|storage|bluetooth|wireless|waterproof|"
            r"dimensions|weight|speed|frequency|input|output",
            text,
            re.IGNORECASE,
        ):
            return
        key = re.sub(r"[^\wآ-ی]+", "", text).lower()
        if any(re.sub(r"[^\wآ-ی]+", "", item).lower() == key for item in candidates):
            return
        candidates.append(text)

    # Product-specific JSON-LD specifications.
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.string or script.get_text())
        except (json.JSONDecodeError, TypeError):
            continue
        for entry in _iter_jsonld(data):
            properties = entry.get("additionalProperty") or entry.get("properties") or []
            if isinstance(properties, dict):
                properties = [properties]
            if not isinstance(properties, list):
                continue
            for prop in properties:
                if isinstance(prop, dict):
                    label = prop.get("name") or prop.get("propertyID")
                    value = prop.get("value") or prop.get("description")
                    if label and value:
                        add(label, value, force=True)

    # Label/value tables are the most reliable visual specification source.
    for row in soup.select("table tr"):
        cells = row.find_all(["th", "td"], recursive=False)
        if len(cells) >= 2:
            label = cells[0].get_text(" ", strip=True)
            value = " ".join(cell.get_text(" ", strip=True) for cell in cells[1:])
            if label and value:
                add(label, value, force=True)

    # Definition lists used by common product-detail themes.
    for container in soup.select("dl"):
        terms = container.find_all("dt")
        for term in terms:
            value_node = term.find_next_sibling("dd")
            if value_node:
                add(term.get_text(" ", strip=True), value_node.get_text(" ", strip=True), force=True)

    # Product-scoped feature/specification containers; avoid global navigation lists.
    selectors = (
        "[class*='specification'] li, [id*='specification'] li, "
        "[class*='specification'] p, [id*='specification'] p, "
        "[class*='product-spec'] li, [class*='product-spec'] p, "
        "[class*='attribute'] li, [class*='attribute'] p, "
        "[class*='feature'] li, [class*='feature'] p, "
        "[class*='product-detail'] li, [class*='product-detail'] p, "
        ".woocommerce-product-details__short-description li, "
        ".woocommerce-product-details__short-description p"
    )
    for node in soup.select(selectors):
        add(node.get_text(" ", strip=True), force=False)

    # Product description rows often have a labelled value without a dedicated class.
    main = soup.select_one("main") or soup.select_one("article") or soup
    for node in main.select("p, li"):
        text = node.get_text(" ", strip=True)
        if ":" in text or "：" in text:
            add(text, force=False)

    return candidates[:30]


def extract_product_details(page_html, page_url=None):
    """Extract product title/prices and an optional direct video from the affiliate page."""
    soup = BeautifulSoup(page_html or "", "html.parser")
    visible_text = soup.get_text(" ", strip=True)
    availability = extract_product_availability(page_html)
    details = {
        "title": None, "original_price": None, "discounted_price": None,
        "page_found": bool(page_html),
        "availability_status": availability["status"],
        "availability_source": availability["source"],
        "video_url": extract_product_video_url(page_html, page_url),
        "video_page_url": page_url,
        "features": _extract_product_features(soup),
    }

    # Product H1 should outrank Open Graph metadata, which is often only the store name.
    node = soup.select_one("h1")
    if node:
        details["title"] = node.get_text(" ", strip=True)
    if not details["title"]:
        for selector in (
            'meta[property="og:title"]',
            'meta[name="twitter:title"]',
        ):
            node = soup.select_one(selector)
            if node and node.get("content", "").strip():
                details["title"] = node["content"].strip()
                break
    if not details["title"] and soup.title:
        details["title"] = soup.title.get_text(" ", strip=True)

    original_labels = (
        "قیمت اصلی", "قیمت قبل از تخفیف", "قیمت اولیه",
        "قیمت بدون تخفیف", "قیمت قبل تخفیف",
    )
    discounted_labels = (
        "قیمت با تخفیف", "قیمت پس از تخفیف", "قیمت بعد از تخفیف",
        "قیمت تخفیف خورده", "قیمت نهایی", "قیمت فروش ویژه",
    )
    details["original_price"] = _price_after_label(visible_text, original_labels)
    details["discounted_price"] = _price_after_label(visible_text, discounted_labels)

    # Generic product themes often put the original price in <del>/<s> and
    # the live price in a sale/current-price element.
    if not details["original_price"]:
        for node in soup.select("del, s, strike, .old-price, .old_price, .regular-price, [class*='old-price'], [class*='old_price']"):
            value = _price_from_text(node.get_text(" ", strip=True))
            if value:
                details["original_price"] = value
                break
    if not details["discounted_price"]:
        for node in soup.select(".sale-price, .special-price, .current-price, .current_price, .new-price, [class*='sale-price'], [class*='special-price'], [class*='current-price'], [itemprop='price']"):
            value = _price_from_text(node.get("content", "") or node.get_text(" ", strip=True))
            if value:
                details["discounted_price"] = value
                break

    # Prefer a valid Schema.org Product name/offer when visible selectors fail.
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.string or script.get_text())
        except (json.JSONDecodeError, TypeError):
            continue
        for entry in _iter_jsonld(data):
            types = entry.get("@type", [])
            if isinstance(types, str):
                types = [types]
            if "Product" not in types:
                continue
            if not details["title"] and isinstance(entry.get("name"), str):
                details["title"] = entry["name"].strip()
            offers = entry.get("offers", [])
            if isinstance(offers, dict):
                offers = [offers]
            for offer in offers if isinstance(offers, list) else []:
                price = offer.get("price") or offer.get("lowPrice")
                if price and not details["discounted_price"]:
                    details["discounted_price"] = _format_price(price)
                for spec in offer.get("priceSpecification", []) if isinstance(offer.get("priceSpecification", []), list) else [offer.get("priceSpecification")]:
                    if not isinstance(spec, dict):
                        continue
                    raw = spec.get("price")
                    price_type = str(spec.get("priceType", "")).lower()
                    formatted = _format_price(raw)
                    if formatted and ("strike" in price_type or "list" in price_type or "regular" in price_type) and not details["original_price"]:
                        details["original_price"] = formatted
                    elif formatted and not details["discounted_price"]:
                        details["discounted_price"] = formatted

    if details["title"]:
        details["title"] = re.sub(r"\s+", " ", details["title"]).strip()[:180]
    if details["original_price"] == details["discounted_price"]:
        details["original_price"] = None
    return details

def is_generic_store_title(title):
    normalized = re.sub(r"[\s|·\-—_]+", "", str(title or "").lower())
    return normalized in {"ایرانگجت", "irangadget", "iran-gadget", "ایرانگجتفروشگاه"}

# A transient connection failure for one product must not exclude every
# product in the same store for the rest of the publication cycle. Open the
# per-run host circuit only after two distinct product-page lookups fail.
_PRODUCT_PAGE_HOST_FAILURES = {}
_PRODUCT_PAGE_HOST_FAILURE_THRESHOLD = 2
_PRODUCT_PAGE_RETRYABLE_HTTP_STATUSES = {429, 500, 502, 503, 504}


def _product_page_host_circuit_open(host):
    return bool(
        host
        and int(_PRODUCT_PAGE_HOST_FAILURES.get(host, 0) or 0)
        >= _PRODUCT_PAGE_HOST_FAILURE_THRESHOLD
    )


def _record_product_page_host_failure(host):
    if host:
        _PRODUCT_PAGE_HOST_FAILURES[host] = (
            int(_PRODUCT_PAGE_HOST_FAILURES.get(host, 0) or 0) + 1
        )


def _clear_product_page_host_failure(host):
    if host:
        _PRODUCT_PAGE_HOST_FAILURES.pop(host, None)


def _get_product_page_response(url):
    host = (urlparse(url).hostname or "").lower()
    if _product_page_host_circuit_open(host):
        return None

    for attempt in range(2):
        try:
            response = SESSION.get(
                url,
                timeout=(10, 18),
                allow_redirects=True,
            )
            status = int(getattr(response, "status_code", 200) or 200)
            if status in _PRODUCT_PAGE_RETRYABLE_HTTP_STATUSES:
                if attempt == 0:
                    retry_after = None
                    try:
                        retry_after = float((getattr(response, "headers", {}) or {}).get("Retry-After", ""))
                    except (TypeError, ValueError):
                        retry_after = None
                    time.sleep(min(5, max(1, retry_after if retry_after is not None else 1)))
                    continue
                _record_product_page_host_failure(host)
            response.raise_for_status()
            _clear_product_page_host_failure(host)
            return response
        except requests.exceptions.RequestException as exc:
            retryable = isinstance(
                exc,
                (requests.exceptions.Timeout, requests.exceptions.ConnectionError),
            )
            if retryable and attempt == 0:
                time.sleep(1)
                continue
            if retryable:
                _record_product_page_host_failure(host)
            raise
    return None


def fetch_product_details(affiliate_url):
    host = (urlparse(affiliate_url).hostname or "").lower()
    if _product_page_host_circuit_open(host):
        print("Product-page host circuit open; deferring live check to the next scheduled run.")
        return {
            "title": None, "original_price": None, "discounted_price": None,
            "page_found": False, "availability_status": "unknown",
            "availability_source": "page_host_circuit_open",
        }

    try:
        response = _get_product_page_response(affiliate_url)
        if response is None:
            return {
                "title": None, "original_price": None, "discounted_price": None,
                "page_found": False, "availability_status": "unknown",
                "availability_source": "page_host_circuit_open",
            }
        details = extract_product_details(response.text, page_url=response.url)

        # Some FastCart/Lead pages expose only partial metadata. For title or
        # price gaps, try the other route for the same exact product code; keep
        # the user's original affiliate route for purchase/conversion tracking.
        if (
            not details.get("title")
            or is_generic_store_title(details.get("title"))
            or not (details.get("discounted_price") or details.get("original_price"))
        ):
            parsed = urlparse(affiliate_url)
            match = re.fullmatch(r"/(fastcart|lead)/(\d{4,8})/?", parsed.path or "")
            if match and parsed.scheme == "https" and parsed.hostname:
                current_route, code = match.groups()
                alternate_route = "lead" if current_route == "fastcart" else "fastcart"
                metadata_url = f"{parsed.scheme}://{parsed.netloc}/{alternate_route}/{code}"
                try:
                    alternate_response = _get_product_page_response(metadata_url)
                    if alternate_response is not None:
                        alternate = extract_product_details(alternate_response.text, page_url=alternate_response.url)
                        if alternate.get("title") and not is_generic_store_title(alternate["title"]):
                            details["title"] = alternate["title"]
                        for price_key in ("original_price", "discounted_price"):
                            if not details.get(price_key) and alternate.get(price_key):
                                details[price_key] = alternate[price_key]
                        if not details.get("video_url") and alternate.get("video_url"):
                            details["video_url"] = alternate["video_url"]
                            details["video_page_url"] = alternate.get("video_page_url")
                except Exception as exc:
                    print(f"Alternate product metadata unavailable ({type(exc).__name__}); continuing with available details.")

        if is_generic_store_title(details.get("title")):
            details["title"] = None
        found = bool(details.get("title") or details.get("original_price") or details.get("discounted_price"))
        print(
            "Product-page enrichment "
            f"title={'yes' if details.get('title') else 'no'} "
            f"original_price={'yes' if details.get('original_price') else 'no'} "
            f"discounted_price={'yes' if details.get('discounted_price') else 'no'} "
            f"availability={details.get('availability_status', 'unknown')} "
            f"video={'yes' if details.get('video_url') else 'no'}"
        )
        if not found:
            print("Product page loaded but no product-specific title/price fields were recognized; safe fallback caption will be used.")
        return details
    except Exception as exc:
        # Avoid logging the full exception because request exceptions can expose
        # the personal store URL.
        print(f"Product-page enrichment unavailable ({type(exc).__name__}); stock status cannot be confirmed.")
        return {
            "title": None, "original_price": None, "discounted_price": None,
            "page_found": False, "availability_status": "unknown",
            "availability_source": "page_request_failed",
        }



def fill_price_fallback(source_caption, product_details):
    """Use explicit source-caption price pairs only when the product page lacks prices."""
    details = dict(product_details or {})
    if details.get("original_price") and details.get("discounted_price"):
        return details

    text = normalize_digits(source_caption or "")
    amounts = []
    for match in re.finditer(r"(?<!\d)(\d{1,2})[.,٫٬](\d{3})\s*میلیون(?:\s*تومان)?", text):
        amount = int(match.group(1)) * 1_000_000 + int(match.group(2)) * 1_000
        if amount >= 100_000:
            amounts.append(amount)

    # Also handle fully formatted prices such as 7,639,000, but not
    # unrelated one-separator quantities such as "10,000+ games".
    for match in re.finditer(r"(?<!\d)(\d{1,3}(?:[,٬،]\d{3}){2})(?!\d)", text):
        digits = re.sub(r"\D", "", match.group(1))
        if digits:
            amount = int(digits)
            if amount >= 100_000:
                amounts.append(amount)

    unique = sorted(set(amounts))
    sale_cue = "🔥" in text or "تخفیف" in text or "قیمت" in text
    if len(unique) >= 2 and sale_cue:
        if not details.get("original_price"):
            details["original_price"] = _format_price(max(unique))
        if not details.get("discounted_price"):
            details["discounted_price"] = _format_price(min(unique))
    return details


def summarize_source_description(source_caption, original=None, discounted=None, max_chars=150):
    """Return at most one concise feature line rather than repeating sales copy."""
    text = normalize_digits(clean_caption(source_caption))
    if not text:
        return ""

    # Remove source price values when they are already shown in the price block.
    if original and discounted:
        text = re.sub(r"(?<!\w)\d{1,2}[.,٫٬]\d{3}\s*میلیون(?:\s*تومان)?", "", text)
        text = re.sub(r"(?<!\w)\d{1,3}(?:[,٬،]\d{3})+\s*تومان", "", text)
    else:
        # When numeric prices are withheld, do not leak source price claims into
        # the compact descriptive line either.
        text = re.sub(r"(?im)^.*(?:قیمت(?:\s*(?:اصلی|تخفیفی|نهایی))?|تومان|میلیون|\d{1,3}(?:[,٬،]\d{3}){2}).*$", "", text)
        text = re.sub(r"\s*🔥\s*تخفیف[^\n]*", "", text)

    # Highlight a few concrete product specifications, when present.
    features = []
    patterns = [
        (r"(?<!\d)(\d{1,3}(?:[,٬.]\d{3})*\+?)\s*بازی", lambda m: f"🎮 {m.group(1).replace(',', '٬')} بازی"),
        (r"(?:خروجی|رزولوشن)\s*(4k|8k|full\s*hd|1080p|720p)", lambda m: f"📺 خروجی {m.group(1).upper().replace('FULL HD', 'Full HD')}"),
        (r"حافظه\s*(\d+)\s*(gb|tb|گیگابایت|ترابایت)", lambda m: f"💾 حافظه {m.group(1)}{m.group(2).upper() if m.group(2).lower() in ('gb','tb') else m.group(2)}"),
        (r"(\d+)\s*دسته\s*بی[\u200c\s-]*سیم", lambda m: f"🎮 {m.group(1)} دستهٔ بی‌سیم"),
    ]
    for pattern, formatter in patterns:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            feature = formatter(match)
            if feature not in features:
                features.append(feature)
        if len(features) >= 4:
            break
    if features:
        return " | ".join(features)[:max_chars]

    # Generic fallback: strip call-to-action and repeated delivery/payment claims,
    # then retain only a short excerpt, never an entire promotional paragraph.
    text = re.sub(r"(?:👇|⬇️?).*$", "", text)
    text = re.sub(r"پرداخت\s*درب\s*منزل|ارسال(?:\s+\S+){0,4}", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s{2,}", " ", text).strip(" |،;:-")
    if not text:
        return ""
    first = re.split(r"[.!؟\n]", text, maxsplit=1)[0].strip()
    if len(first) > max_chars:
        first = first[:max_chars - 1].rstrip() + "…"
    return first

def build_caption(source_caption, affiliate_url, product_details=None, allow_source_price_fallback=True):
    # The affiliate product page is the current price source of truth.
    # Source creative/caption may be older than the live product listing.
    details = (
        fill_price_fallback(source_caption, product_details)
        if allow_source_price_fallback else dict(product_details or {})
    )
    chunks = []

    title = re.sub(r"\s+", " ", str(details.get("title") or "")).strip()
    if title and not is_generic_store_title(title):
        chunks.append("🛍 " + html_lib.escape(title))

    original = details.get("original_price")
    discounted = details.get("discounted_price")
    if original and discounted and original != discounted:
        chunks.append(f"💸 قیمت اصلی: <s>{html_lib.escape(original)}</s>\n🔥 قیمت تخفیفی: <b>{html_lib.escape(discounted)}</b>")
    elif discounted:
        chunks.append(f"💰 قیمت: <b>{html_lib.escape(str(discounted))}</b>")
    elif original:
        chunks.append(f"💰 قیمت اعلام‌شده: <b>{html_lib.escape(str(original))}</b>")

    intro = summarize_source_description(source_caption, original=original, discounted=discounted)
    if intro:
        chunks.append(html_lib.escape(intro))

    chunks.append("\n".join(PRODUCT_BENEFITS))
    chunks.append("🛍 مشاهده و خرید:\n" + html_lib.escape(affiliate_url, quote=True))
    chunks.append(CHANNEL_FOLLOW_HTML)

    caption = "\n\n".join(chunks)
    if len(caption) > 1024:
        # Preserve product title, price, benefits, purchase URL and channel link.
        fixed_tail = "\n".join(PRODUCT_BENEFITS) + "\n\n🛍 مشاهده و خرید:\n" + html_lib.escape(affiliate_url, quote=True) + "\n\n" + CHANNEL_FOLLOW_HTML
        title_part = ("🛍 " + html_lib.escape(title) + "\n\n") if title and not is_generic_store_title(title) else ""
        price_part = ""
        if original and discounted and original != discounted:
            price_part = f"💸 قیمت اصلی: <s>{html_lib.escape(original)}</s>\n🔥 قیمت تخفیفی: <b>{html_lib.escape(discounted)}</b>\n\n"
        elif discounted:
            price_part = f"💰 قیمت: <b>{html_lib.escape(str(discounted))}</b>\n\n"
        room = max(0, 1024 - len(fixed_tail) - len(title_part) - len(price_part) - 8)
        intro = intro[:room].rstrip()
        caption = title_part + price_part + ((html_lib.escape(intro) + "\n\n") if intro else "") + fixed_tail
        if len(caption) > 1024:
            overflow = len(caption) - 1024
            caption = caption[:max(0, 1024 - overflow - 1)].rstrip() + "…"
    return caption

def refresh_video_url(source_message_id):
    # Telegram CDN URLs may expire; fetch current public preview near publication.
    try:
        current = fetch_preview()
        fresh = next((p for p in current if p["source_message_id"] == source_message_id), None)
    except Exception as exc:
        print(f"Current preview refresh failed: {type(exc).__name__}")
        fresh = None

    if fresh is None:
        try:
            older = fetch_preview(before_id=source_message_id + 1)
            fresh = next((p for p in older if p["source_message_id"] == source_message_id), None)
        except Exception as exc:
            print(f"Historical preview refresh failed: {type(exc).__name__}")

    media_url = fresh.get("video_url") if fresh else None
    parsed = urlparse(media_url or "")
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not (host == "telesco.pe" or host.endswith(".telesco.pe")):
        raise RuntimeError("Refusing to download media from an unexpected host; only HTTPS Telegram telesco.pe media URLs are accepted.")
    return media_url

def send_video(bot_token, item, affiliate_url, product_details=None):
    product_details = product_details if product_details is not None else fetch_product_details(affiliate_url)
    if item.get("product_video_url"):
        media_url = safe_product_video_url(
            item.get("product_video_url"),
            product_details.get("video_page_url") or affiliate_url,
            explicit_video_source=True,
        )
        if not media_url:
            raise RuntimeError("Refusing to publish an unsafe product-page video URL.")
    else:
        media_url = refresh_video_url(int(item["source_message_id"]))
    caption = build_caption(
        item.get("source_caption", ""), affiliate_url,
        product_details=product_details, allow_source_price_fallback=False
    )
    payload = {
        "chat_id": TARGET_CHANNEL,
        "caption": caption,
        "parse_mode": "HTML",
        "supports_streaming": "true",
        "reply_markup": json.dumps({
            "inline_keyboard": [[{"text": "🛍 مشاهده و خرید", "url": affiliate_url}]]
        }, ensure_ascii=False),
    }

    # Download to a temporary file, then upload through Bot API. This avoids
    # depending on Telegram's URL-fetch size/format limitations and never saves
    # the expiring CDN URL in the repository.
    temp_path = None
    try:
        with SESSION.get(media_url, stream=True, timeout=(15, 120)) as media_response:
            media_response.raise_for_status()
            content_type = (media_response.headers.get("Content-Type") or "").lower()
            if "video" not in content_type and "octet-stream" not in content_type:
                raise RuntimeError(f"Source media is not a recognized video (Content-Type={content_type or 'missing'}).")
            length_header = media_response.headers.get("Content-Length")
            if length_header and int(length_header) > MAX_VIDEO_BYTES:
                raise RuntimeError(f"Video exceeds the configured upload limit of {MAX_VIDEO_BYTES // (1024 * 1024)} MiB.")
            total = 0
            with tempfile.NamedTemporaryFile(prefix="dayan-", suffix=".mp4", delete=False) as temp_file:
                temp_path = temp_file.name
                for chunk in media_response.iter_content(chunk_size=1024 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > MAX_VIDEO_BYTES:
                        raise RuntimeError(f"Video exceeds the configured upload limit of {MAX_VIDEO_BYTES // (1024 * 1024)} MiB.")
                    temp_file.write(chunk)
        if not temp_path or os.path.getsize(temp_path) < 1024:
            raise RuntimeError("Downloaded video is empty or unexpectedly small; refusing to publish.")
        with open(temp_path, "rb") as media_file:
            files = {"video": (f"dayan-{item['source_message_id']}.mp4", media_file, "video/mp4")}
            response = SESSION.post(
                f"https://api.telegram.org/bot{bot_token}/sendVideo",
                data=payload,
                files=files,
                timeout=(20, 180),
            )
        try:
            result = response.json()
        except ValueError:
            result = {"description": response.text[:300]}
        if response.status_code != 200 or not result.get("ok"):
            raise RuntimeError(f"Telegram sendVideo failed ({response.status_code}): {result.get('description', 'unknown error')}")
        return result["result"]["message_id"]
    finally:
        if temp_path and os.path.exists(temp_path):
            os.remove(temp_path)

def refresh_photo_url(source_message_id):
    try:
        current = fetch_preview()
        fresh = next((p for p in current if p["source_message_id"] == source_message_id), None)
    except Exception as exc:
        print(f"Current photo preview refresh failed: {type(exc).__name__}")
        fresh = None
    if fresh is None or not fresh.get("photo_url"):
        try:
            older = fetch_preview(before_id=source_message_id + 1)
            fresh = next((p for p in older if p["source_message_id"] == source_message_id), None)
        except Exception as exc:
            print(f"Historical photo preview refresh failed: {type(exc).__name__}")
            fresh = None
    photo_url = fresh.get("photo_url") if fresh else None
    parsed = urlparse(photo_url or "")
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not (host == "telesco.pe" or host.endswith(".telesco.pe")):
        raise RuntimeError("Refusing to download photo from an unexpected host; only HTTPS Telegram telesco.pe media URLs are accepted.")
    return photo_url


def _run_tesseract(image_path):
    """OCR the original and a contrast-enhanced/upscaled variant in multiple layouts."""
    texts = []
    errors = []

    def run_layouts(path, layouts):
        output = []
        for psm in layouts:
            try:
                result = subprocess.run(
                    ["tesseract", str(path), "stdout", "-l", "fas+eng", "--psm", psm],
                    capture_output=True, text=True, timeout=25, check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                errors.append(type(exc).__name__)
                continue
            if result.returncode == 0 and result.stdout and result.stdout.strip():
                output.append(result.stdout)
        return "\n".join(output)

    original_text = run_layouts(image_path, ("11", "6"))
    if original_text:
        texts.append(original_text)

    # Dayan creatives often use small, low-contrast price overlays. Enhance only
    # after the original OCR, so ordinary images don't pay for unnecessary work.
    source_path = Path(image_path)
    enhanced_path = source_path.with_name(source_path.stem + "-ocr-enhanced.png")
    try:
        try:
            result = subprocess.run(
                [
                    "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-i", str(source_path),
                    "-vf", "scale=iw*2:ih*2:flags=lanczos,format=gray,eq=contrast=1.4:brightness=0.02,unsharp=5:5:1.0:5:5:0.0",
                    "-frames:v", "1", str(enhanced_path),
                ],
                capture_output=True, text=True, timeout=30, check=False,
            )
            if result.returncode == 0 and enhanced_path.exists() and enhanced_path.stat().st_size > 512:
                enhanced_text = run_layouts(enhanced_path, ("11", "6"))
                if enhanced_text:
                    texts.append(enhanced_text)
        except (OSError, subprocess.TimeoutExpired) as exc:
            errors.append(type(exc).__name__)
    finally:
        if enhanced_path.exists():
            enhanced_path.unlink()

    if not texts:
        raise RuntimeError("Tesseract could not recover text from the source creative.")
    return "\n".join(texts)


def _run_video_frame_ocr(image_path):
    """Fast single-pass OCR for sampled video frames; unreadable prices fail closed."""
    try:
        result = subprocess.run(
            ["tesseract", str(image_path), "stdout", "-l", "fas+eng", "--psm", "11"],
            capture_output=True, text=True, timeout=12, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"Fast video-frame OCR unavailable ({type(exc).__name__}).") from None
    if result.returncode != 0 or not (result.stdout or "").strip():
        return ""
    return result.stdout


def _ocr_video_frames(video_path):
    try:
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(video_path)],
            capture_output=True, text=True, timeout=15, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"Video-frame inspection unavailable ({type(exc).__name__}).") from None
    try:
        duration = float((probe.stdout or "").strip()) if probe.returncode == 0 else 0.0
    except ValueError:
        duration = 0.0
    if duration <= 0:
        raise RuntimeError("Could not determine video duration for price verification.")

    texts = []
    with tempfile.TemporaryDirectory(prefix="dayan-price-frames-") as frame_dir:
        for index, fraction in enumerate((0.05, 0.25, 0.5, 0.75, 0.95)):
            timestamp = min(duration * fraction, max(0.0, duration - 0.12))
            frame_path = Path(frame_dir) / f"frame-{index}.jpg"
            try:
                result = subprocess.run(
                    ["ffmpeg", "-hide_banner", "-loglevel", "error",
                     "-ss", f"{timestamp:.3f}", "-i", str(video_path),
                     "-frames:v", "1", "-vf", "scale=1600:-1", "-q:v", "3",
                     "-y", str(frame_path)],
                    capture_output=True, text=True, timeout=25, check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise RuntimeError(f"Video frame extraction unavailable ({type(exc).__name__}).") from None
            if result.returncode == 0 and frame_path.exists() and frame_path.stat().st_size > 512:
                texts.append(_run_video_frame_ocr(frame_path))
    if not texts:
        raise RuntimeError("No readable frames could be extracted for price verification.")
    return "\n".join(texts)


def read_source_media_ocr_text(item):
    """Download current source media and OCR the photo or three representative video frames."""
    source_id = int(item["source_message_id"])
    media_type = item.get("media_type") or ("video" if item.get("video_url") else "photo")
    if media_type == "video":
        media_url = refresh_video_url(source_id)
        suffix, max_bytes, allowed_type = ".mp4", MAX_VIDEO_BYTES, ("video/", "application/octet-stream")
        timeout = (15, 120)
    else:
        media_url = refresh_photo_url(source_id)
        suffix, max_bytes, allowed_type = ".jpg", MAX_PHOTO_BYTES, ("image/", "application/octet-stream")
        timeout = (15, 60)

    temp_path = None
    try:
        with SESSION.get(media_url, stream=True, timeout=timeout) as response:
            response.raise_for_status()
            content_type = (response.headers.get("Content-Type") or "").lower()
            if not any(content_type.startswith(prefix) for prefix in allowed_type):
                raise RuntimeError("Source media has an unexpected content type for price verification.")
            length_header = response.headers.get("Content-Length")
            if length_header and int(length_header) > max_bytes:
                raise RuntimeError("Source media exceeds the configured size limit for price verification.")
            total = 0
            with tempfile.NamedTemporaryFile(prefix="dayan-price-check-", suffix=suffix, delete=False) as temp_file:
                temp_path = temp_file.name
                for chunk in response.iter_content(chunk_size=512 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > max_bytes:
                        raise RuntimeError("Source media exceeded the configured size limit during download.")
                    temp_file.write(chunk)

        if not temp_path or os.path.getsize(temp_path) < 512:
            raise RuntimeError("Downloaded source creative is empty or too small for price verification.")
        if media_type == "video":
            return _ocr_video_frames(temp_path)
        return _run_tesseract(temp_path)
    finally:
        if temp_path and os.path.exists(temp_path):
            os.remove(temp_path)


def read_product_page_video_ocr_text(item, product_details):
    """Download a direct video asset from the product page and OCR representative frames."""
    raw_url = item.get("product_video_url")
    page_url = (product_details or {}).get("video_page_url")
    media_url = safe_product_video_url(raw_url, page_url, explicit_video_source=True)
    if not media_url:
        raise RuntimeError("Product-page video URL is not a safe direct HTTPS video asset.")
    temp_path = None
    try:
        with SESSION.get(media_url, stream=True, timeout=(15, 120)) as response:
            response.raise_for_status()
            content_type = (response.headers.get("Content-Type") or "").lower()
            if "video/" not in content_type and "octet-stream" not in content_type:
                raise RuntimeError("Product-page media is not served as a recognized video.")
            length_header = response.headers.get("Content-Length")
            if length_header and int(length_header) > MAX_VIDEO_BYTES:
                raise RuntimeError("Product-page video exceeds the configured upload limit.")
            total = 0
            with tempfile.NamedTemporaryFile(prefix="dayan-site-video-check-", suffix=".mp4", delete=False) as file:
                temp_path = file.name
                for chunk in response.iter_content(chunk_size=1024 * 512):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > MAX_VIDEO_BYTES:
                        raise RuntimeError("Product-page video exceeds the configured upload limit.")
                    file.write(chunk)
        if not temp_path or os.path.getsize(temp_path) < 1024:
            raise RuntimeError("Product-page video is empty or unexpectedly small.")
        return _ocr_video_frames(temp_path)
    finally:
        if temp_path and os.path.exists(temp_path):
            os.remove(temp_path)


def check_source_media_prices(item, product_details):
    """Verify OCR-visible photo/video prices against current prices on the affiliate product page."""
    if item.get("product_video_url"):
        ocr_text = read_product_page_video_ocr_text(item, product_details)
    else:
        ocr_text = read_source_media_ocr_text(item)
    ocr_preview = re.sub(r"\s+", " ", ocr_text or "").strip()[:420]
    print(f"Creative OCR source={item.get('source_message_id')}: {ocr_preview or '[no text recovered]'}")
    if not ocr_text.strip():
        return {
            "ok": False, "status": "unverifiable",
            "reason": "OCR returned no readable text; the creative price cannot be safely checked",
            "image_prices": [],
            "page_prices": sorted({
                amount for amount in (
                    _price_to_integer((product_details or {}).get("discounted_price")),
                    _price_to_integer((product_details or {}).get("original_price")),
                ) if amount is not None
            }),
        }
    return compare_image_prices_to_product(ocr_text, product_details)



PRICE_REGION_CUE_RE = re.compile(
    r"تومان|ریال|قیمت|میلیون|هزار|تخفیف|فروش\s*ویژه",
    re.IGNORECASE,
)


def _tesseract_text_and_price_boxes_single(image_path):
    """Read OCR text and locate lines likely to contain a displayed price."""
    lines_by_key = {}
    all_text = []
    for psm in ("11", "6"):
        try:
            result = subprocess.run(
                ["tesseract", str(image_path), "stdout", "-l", "fas+eng", "--psm", psm, "tsv"],
                capture_output=True, text=True, timeout=30, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode != 0 or not result.stdout.strip():
            continue
        try:
            reader = csv.DictReader(io.StringIO(result.stdout), delimiter="\t")
            rows = list(reader)
        except Exception:
            continue

        grouped = {}
        for row in rows:
            if row.get("level") != "5":
                continue
            word = (row.get("text") or "").strip()
            if not word:
                continue
            try:
                x, y = int(row["left"]), int(row["top"])
                width, height = int(row["width"]), int(row["height"])
            except (KeyError, TypeError, ValueError):
                continue
            key = (row.get("page_num"), row.get("block_num"), row.get("par_num"), row.get("line_num"))
            item = grouped.setdefault(key, {"words": [], "boxes": []})
            item["words"].append((x, word))
            item["boxes"].append((x, y, x + width, y + height))

        for key, data in grouped.items():
            text = " ".join(word for _, word in sorted(data["words"]))
            boxes = data["boxes"]
            box = (
                min(b[0] for b in boxes), min(b[1] for b in boxes),
                max(b[2] for b in boxes), max(b[3] for b in boxes),
            )
            entry = {
                "text": text,
                "box": box,
                "height": max(1, box[3] - box[1]),
                "has_digits": bool(re.search(r"\d", normalize_digits(text))),
                "price_cue": bool(PRICE_REGION_CUE_RE.search(text)),
                "prices": extract_image_price_values(text),
            }
            all_text.append(text)
            # PSM layouts often report the same text with slightly different boxes.
            existing = next((
                line for line in lines_by_key.values()
                if line["text"] == text
                and abs(line["box"][0] - box[0]) <= 18
                and abs(line["box"][1] - box[1]) <= 18
            ), None)
            if existing is None:
                lines_by_key[(psm, key)] = entry
            else:
                existing["box"] = (
                    min(existing["box"][0], box[0]), min(existing["box"][1], box[1]),
                    max(existing["box"][2], box[2]), max(existing["box"][3], box[3]),
                )
                existing["height"] = max(existing["height"], entry["height"])
                existing["price_cue"] = existing["price_cue"] or entry["price_cue"]
                existing["prices"] = sorted(set(existing["prices"] + entry["prices"]))

    lines = list(lines_by_key.values())
    selected = set()
    for index, line in enumerate(lines):
        if line["price_cue"] or line["prices"]:
            selected.add(index)

    # A price number and its "price/toman" label may be separate OCR lines.
    for i, cue_line in enumerate(lines):
        if not cue_line["price_cue"]:
            continue
        x0, y0, x1, y1 = cue_line["box"]
        for j, number_line in enumerate(lines):
            if not number_line["has_digits"] or j in selected:
                continue
            nx0, ny0, nx1, ny1 = number_line["box"]
            vertical_gap = max(0, max(y0, ny0) - min(y1, ny1))
            horizontal_gap = max(0, max(x0, nx0) - min(x1, nx1))
            max_height = max(cue_line["height"], number_line["height"])
            if vertical_gap <= max_height * 2.4 and horizontal_gap <= 0.35 * max(x1, nx1, 1):
                selected.add(j)

    boxes = [lines[index]["box"] for index in selected]
    full_text = "\n".join(all_text)
    return full_text, boxes


def _tesseract_text_and_price_boxes(image_path):
    """Locate price text; if original-resolution TSV misses it, retry on a 2x enhanced image."""
    text, boxes = _tesseract_text_and_price_boxes_single(image_path)
    if boxes:
        return text, boxes

    source_path = Path(image_path)
    enhanced_path = source_path.with_name(source_path.stem + "-boxes-enhanced.png")
    try:
        try:
            result = subprocess.run(
                [
                    "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-i", str(source_path),
                    "-vf", "scale=iw*2:ih*2:flags=lanczos,format=gray,eq=contrast=1.5:brightness=0.02,unsharp=5:5:1.0:5:5:0.0",
                    "-frames:v", "1", str(enhanced_path),
                ],
                capture_output=True, text=True, timeout=30, check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return text, boxes
        if result.returncode != 0 or not enhanced_path.exists() or enhanced_path.stat().st_size <= 512:
            return text, boxes
        enhanced_text, enhanced_boxes = _tesseract_text_and_price_boxes_single(enhanced_path)
        scaled_boxes = [
            (int(x0 / 2), int(y0 / 2), int(x1 / 2), int(y1 / 2))
            for x0, y0, x1, y1 in enhanced_boxes
        ]
        return "\n".join(part for part in (text, enhanced_text) if part), scaled_boxes
    finally:
        if enhanced_path.exists():
            enhanced_path.unlink()


def _merge_price_boxes(boxes, width, height):
    margin = max(8, int(min(width, height) * 0.012))
    prepared = []
    for x0, y0, x1, y1 in boxes:
        box = (
            max(0, int(x0) - margin), max(0, int(y0) - margin),
            min(width, int(x1) + margin), min(height, int(y1) + margin),
        )
        if box[2] > box[0] and box[3] > box[1]:
            prepared.append(box)

    merged = []
    while prepared:
        current = prepared.pop(0)
        changed = True
        while changed:
            changed = False
            kept = []
            for other in prepared:
                near = not (
                    current[2] + 10 < other[0] or other[2] + 10 < current[0]
                    or current[3] + 10 < other[1] or other[3] + 10 < current[1]
                )
                if near:
                    current = (
                        min(current[0], other[0]), min(current[1], other[1]),
                        max(current[2], other[2]), max(current[3], other[3]),
                    )
                    changed = True
                else:
                    kept.append(other)
            prepared = kept
        merged.append(current)
    return merged


def best_price_safe_crop_box(width, height, boxes, min_area_ratio=0.58):
    """Find the largest rectangular crop that excludes every price-text box."""
    if width <= 0 or height <= 0 or not boxes:
        return None
    xs, ys = {0, width}, {0, height}
    for x0, y0, x1, y1 in boxes:
        xs.update((max(0, x0), min(width, x1)))
        ys.update((max(0, y0), min(height, y1)))
    xs, ys = sorted(xs), sorted(ys)
    best, best_area = None, 0
    for left_i, left in enumerate(xs[:-1]):
        for right in xs[left_i + 1:]:
            crop_width = right - left
            if crop_width < width * 0.52:
                continue
            for top_i, top in enumerate(ys[:-1]):
                for bottom in ys[top_i + 1:]:
                    crop_height = bottom - top
                    area = crop_width * crop_height
                    if crop_height < height * 0.52 or area < width * height * min_area_ratio:
                        continue
                    if any(not (right <= x0 or left >= x1 or bottom <= y0 or top >= y1)
                           for x0, y0, x1, y1 in boxes):
                        continue
                    if area > best_area:
                        best, best_area = (left, top, right, bottom), area
    return best


def _remove_price_boxes(input_path, output_path, boxes, force_blur=False):
    """Crop price text out where possible; otherwise blur those exact regions."""
    with Image.open(input_path) as opened:
        source = opened.convert("RGB")
    width, height = source.size
    boxes = _merge_price_boxes(boxes, width, height)
    if not boxes:
        source.save(output_path, format="JPEG", quality=93, optimize=True)
        return "unchanged"

    crop_box = None if force_blur else best_price_safe_crop_box(width, height, boxes)
    if crop_box is not None:
        source.crop(crop_box).save(output_path, format="JPEG", quality=93, optimize=True)
        return "cropped"

    for x0, y0, x1, y1 in boxes:
        region = source.crop((x0, y0, x1, y1))
        blur_radius = max(12, int(min(width, height) * 0.022))
        blurred = region.filter(ImageFilter.GaussianBlur(radius=blur_radius))
        source.paste(blurred, (x0, y0, x1, y1))
    source.save(output_path, format="JPEG", quality=93, optimize=True)
    return "blurred"


def prepare_price_cropped_photo(item, product_details):
    """Create and verify a price-free photo fallback. Returns (path, check)."""
    page_prices = sorted({
        amount for amount in (
            _price_to_integer((product_details or {}).get("discounted_price")),
            _price_to_integer((product_details or {}).get("original_price")),
        ) if amount is not None
    })
    if not page_prices:
        return None, {
            "ok": False, "status": "unverifiable",
            "reason": "live product page did not expose a price for the photo caption",
            "image_prices": [], "page_prices": [],
        }

    photo_url = refresh_photo_url(int(item["source_message_id"]))
    input_path = output_path = None
    keep_output_path = False
    try:
        with SESSION.get(photo_url, stream=True, timeout=(15, 60)) as response:
            response.raise_for_status()
            content_type = (response.headers.get("Content-Type") or "").lower()
            if "image/" not in content_type and "octet-stream" not in content_type:
                raise RuntimeError("Source media is not a recognized image for price cropping.")
            length_header = response.headers.get("Content-Length")
            if length_header and int(length_header) > MAX_PHOTO_BYTES:
                raise RuntimeError("Source image exceeds the configured size limit.")
            total = 0
            with tempfile.NamedTemporaryFile(prefix="dayan-photo-original-", suffix=".jpg", delete=False) as file:
                input_path = file.name
                for chunk in response.iter_content(chunk_size=512 * 1024):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > MAX_PHOTO_BYTES:
                        raise RuntimeError("Source image exceeds the configured size limit.")
                    file.write(chunk)
        if not input_path or os.path.getsize(input_path) < 512:
            raise RuntimeError("Downloaded source image is empty or too small.")

        try:
            ocr_text = _run_tesseract(input_path)
        except Exception as exc:
            return None, {
                "ok": False, "status": "unverifiable",
                "reason": f"image OCR failed ({type(exc).__name__})",
                "image_prices": [], "page_prices": page_prices,
            }
        raw_prices = extract_image_price_values(ocr_text)
        _, boxes = _tesseract_text_and_price_boxes(input_path)
        price_cue = bool(PRICE_REGION_CUE_RE.search(ocr_text))
        if not boxes:
            # Only leave the original alone if OCR can actually read the image
            # and found no displayed-price cue or plausible price amount.
            if not ocr_text.strip() or price_cue or raw_prices:
                return None, {
                    "ok": False, "status": "unverifiable",
                    "reason": "could not locate a price region to safely crop from the photo",
                    "image_prices": raw_prices, "page_prices": page_prices,
                }
            output_file = tempfile.NamedTemporaryFile(prefix="dayan-photo-clean-", suffix=".jpg", delete=False)
            output_path = output_file.name
            output_file.close()
            shutil.copyfile(input_path, output_path)
            keep_output_path = True
            return output_path, {
                "ok": True, "status": "no_price_detected",
                "reason": "OCR found no displayed price; original photo retained",
                "image_prices": [], "page_prices": page_prices, "crop_method": "none",
            }

        output_file = tempfile.NamedTemporaryFile(prefix="dayan-photo-clean-", suffix=".jpg", delete=False)
        output_path = output_file.name
        output_file.close()
        method = _remove_price_boxes(input_path, output_path, boxes)
        try:
            final_ocr = _run_tesseract(output_path)
            remaining_prices = extract_image_price_values(final_ocr)
        except Exception:
            remaining_prices = raw_prices or [1]
        if remaining_prices:
            # If a crop cannot remove an interior price overlay, blur just the
            # detected region and re-run OCR; never publish if a price remains readable.
            method = _remove_price_boxes(input_path, output_path, boxes, force_blur=True)
            try:
                final_ocr = _run_tesseract(output_path)
                remaining_prices = extract_image_price_values(final_ocr)
            except Exception:
                remaining_prices = raw_prices or [1]
        if remaining_prices:
            return None, {
                "ok": False, "status": "unverifiable",
                "reason": "price digits remain readable after cropping/redaction",
                "image_prices": remaining_prices, "page_prices": page_prices,
            }
        keep_output_path = True
        return output_path, {
            "ok": True, "status": "price_removed",
            "reason": "price region was cropped or obscured and post-checked",
            "image_prices": raw_prices, "page_prices": page_prices, "crop_method": method,
        }
    finally:
        if input_path and os.path.exists(input_path):
            os.remove(input_path)
        if not keep_output_path and output_path and os.path.exists(output_path):
            os.remove(output_path)


def send_photo(bot_token, item, affiliate_url, product_details=None, sanitized_photo_path=None):
    product_details = product_details if product_details is not None else fetch_product_details(affiliate_url)
    owns_temp_path = False
    temp_path = sanitized_photo_path
    if not temp_path:
        temp_path, price_check = prepare_price_cropped_photo(item, product_details)
        owns_temp_path = True
        if not price_check.get("ok") or not temp_path:
            if temp_path and os.path.exists(temp_path):
                os.remove(temp_path)
            raise RuntimeError(
                f"Refusing photo publication: safe price cropping failed ({price_check.get('status', 'unverifiable')})."
            )
    if not os.path.exists(temp_path):
        raise RuntimeError("Verified/cropped photo file no longer exists; refusing publication.")

    caption = build_caption(
        item.get("source_caption", ""), affiliate_url,
        product_details=product_details, allow_source_price_fallback=False
    )
    payload = {
        "chat_id": TARGET_CHANNEL,
        "caption": caption,
        "parse_mode": "HTML",
        "reply_markup": json.dumps({
            "inline_keyboard": [[{"text": "🛍 مشاهده و خرید", "url": affiliate_url}]]
        }, ensure_ascii=False),
    }

    try:
        with open(temp_path, "rb") as media_file:
            files = {"photo": (f"dayan-{item['source_message_id']}.jpg", media_file, "image/jpeg")}
            response = SESSION.post(
                f"https://api.telegram.org/bot{bot_token}/sendPhoto",
                data=payload,
                files=files,
                timeout=(20, 120),
            )
        try:
            result = response.json()
        except ValueError:
            result = {"description": response.text[:300]}
        if response.status_code != 200 or not result.get("ok"):
            raise RuntimeError(f"Telegram sendPhoto failed ({response.status_code}): {result.get('description', 'unknown error')}")
        print(
            f"Photo price handling source={item['source_message_id']}: "
            f"sent price-cropped image (media file verified before upload)."
        )
        return result["result"]["message_id"]
    finally:
        if owns_temp_path and temp_path and os.path.exists(temp_path):
            os.remove(temp_path)



def fetch_posts_since(last_seen_id, max_pages=MAX_POLL_PAGES):
    """Fetch all preview pages newer than the cursor, up to a safe page cap."""
    first_page = fetch_preview()
    collected = {int(item["source_message_id"]): item for item in first_page}
    if last_seen_id is None or not first_page:
        return sorted(collected.values(), key=lambda item: item["source_message_id"])

    page = first_page
    pages = 1
    while page and pages < max_pages:
        oldest_id = min(int(item["source_message_id"]) for item in page)
        if oldest_id <= int(last_seen_id):
            break
        next_page = fetch_preview(before_id=oldest_id)
        new_items = []
        for item in next_page:
            item_id = int(item["source_message_id"])
            if item_id not in collected:
                collected[item_id] = item
                new_items.append(item)
        if not new_items:
            break
        page = next_page
        pages += 1
    if pages >= max_pages:
        print(f"Warning: reached MAX_POLL_PAGES={max_pages}; unusually high source volume may require a larger page cap.")
    return sorted(collected.values(), key=lambda item: item["source_message_id"])


def fetch_archive_batch(before_id=None, max_pages=MAX_POLL_PAGES, max_posts=MAX_ARCHIVE_POSTS):
    """Fetch one chronological archive segment and report whether the channel history ended."""
    page = fetch_preview(before_id=before_id) if before_id is not None else fetch_preview()
    if not page:
        return [], 0, True
    collected = {int(item["source_message_id"]): item for item in page}
    pages = 1
    reached_end = False
    while page and pages < max_pages and len(collected) < max_posts:
        oldest_id = min(int(item["source_message_id"]) for item in page)
        next_page = fetch_preview(before_id=oldest_id)
        if not next_page:
            reached_end = True
            break
        new_items = []
        for item in next_page:
            item_id = int(item["source_message_id"])
            if item_id not in collected:
                collected[item_id] = item
                new_items.append(item)
        if not new_items:
            reached_end = True
            break
        collected.update({int(item["source_message_id"]): item for item in new_items})
        page = next_page
        pages += 1
    ordered = sorted(collected.values(), key=lambda item: item["source_message_id"])
    if len(ordered) > max_posts:
        ordered = ordered[-max_posts:]
    print(
        f"Archive segment scan: collected {len(ordered)} posts across {pages} page(s), "
        f"before_id={before_id if before_id is not None else 'latest'}, "
        f"reached_end={reached_end}."
    )
    return ordered, pages, reached_end


def fetch_recent_archive(max_pages=MAX_POLL_PAGES, max_posts=MAX_ARCHIVE_POSTS):
    """Fetch a wide, bounded window of recent public-channel archive posts."""
    ordered, pages, _ = fetch_archive_batch(
        before_id=None, max_pages=max_pages, max_posts=max_posts
    )
    print(f"Archive scan: collected {len(ordered)} posts across {pages} page(s), max_posts={max_posts}.")
    return ordered


def inspect_source_message(source_message_id):
    response = SESSION.get(SOURCE_URL, timeout=HTTP_TIMEOUT)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")
    for node in soup.select(".tgme_widget_message"):
        post_ref = node.get("data-post")
        if not post_ref:
            parent = node.find_parent(attrs={"data-post": True})
            post_ref = parent.get("data-post") if parent else None
        if not post_ref:
            for parent in node.parents:
                post_ref = parent.get("data-post")
                if post_ref:
                    break
        if not post_ref or not post_ref.endswith("/" + str(source_message_id)):
            continue

        text_node = node.select_one(".tgme_widget_message_text")
        caption = text_node.get_text("\n", strip=True) if text_node else ""
        short_caption = re.sub(r"\s+", " ", caption)[:500]
        print(f"Source post: https://t.me/{SOURCE_CHANNEL}/{source_message_id}")
        print("Caption: " + (short_caption or "(empty)"))
        print(f"Message classes: {node.get('class', [])}")
        media_count = 0
        for element in node.select("video, source, img, .tgme_widget_message_photo_wrap, a.tgme_widget_message_document_wrap"):
            attrs = {}
            for attr in ("src", "data-src", "href", "type", "class", "style"):
                value = element.get(attr)
                if value:
                    attrs[attr] = value[:400] if isinstance(value, str) else value
            if attrs:
                print("Media element: " + json.dumps(attrs, ensure_ascii=False))
                media_count += 1
                if media_count >= 12:
                    break
        print(f"Media elements found: {media_count}")
        return
    # Historical archive posts are not necessarily included in the newest page.
    historical = fetch_preview(before_id=int(source_message_id) + 1)
    item = next((p for p in historical if int(p["source_message_id"]) == int(source_message_id)), None)
    if item:
        print(f"Source post: {item['source_url']}")
        short_caption = re.sub(r"\s+", " ", item.get("source_caption", ""))[:500]
        print("Caption: " + (short_caption or "(empty)"))
        print(f"Photo URL available: {'yes' if item.get('photo_url') else 'no'}")
        print(f"Video URL available: {'yes' if item.get('video_url') else 'no'}")
        print(f"Product refs: {item.get('product_refs', [])}")
        return
    raise RuntimeError(f"Source message {source_message_id} was not found in the current or historical public preview.")



def debug_stock_page(route_and_code):
    """Inspect real product-page stock controls without sending a Telegram post."""
    match = re.fullmatch(r"(lead|fastcart):(\d{4,8})", route_and_code.strip().lower())
    if not match:
        raise RuntimeError("Usage: relay_botapi.py --debug-stock-page <lead|fastcart>:<product_code>")
    requested_route, code = match.groups()
    store_base = normalize_store_host(os.getenv("DAYAN_STORE_HOST", ""))
    alternate_route = "lead" if requested_route == "fastcart" else "fastcart"
    terms = (
        "موجود", "ناموجود", "اتمام", "سبد", "خرید", "سفارش", "افزودن",
        "عدم موجودی", "قابل سفارش", "out of stock", "in stock", "stock",
        "availability", "inventory", "cart", "checkout", "purchase", "buy",
        "disabled", "sold out", "unavailable",
    )
    print("Live stock-markup diagnostic only — no Telegram post will be sent.")
    for route in (requested_route, alternate_route):
        url = make_affiliate_url(store_base, {"route": route, "code": code})
        try:
            response = SESSION.get(url, timeout=(15, 25), allow_redirects=True)
            response.raise_for_status()
        except Exception as exc:
            print(f"route={route} request_failed={type(exc).__name__}")
            continue
        soup = BeautifulSoup(response.text, "html.parser")
        details = extract_product_details(response.text, page_url=response.url)
        final_path = urlparse(response.url).path
        print(
            f"STOCK-DIAG route={route} http={response.status_code} "
            f"final_path={final_path!r} title={details.get('title')!r} "
            f"price={details.get('discounted_price') or details.get('original_price')!r} "
            f"status={details.get('availability_status')} "
            f"source={details.get('availability_source')}"
        )
        controls = []
        for node in soup.select("button, input, a, [role='button'], [aria-disabled], [data-stock], [data-availability]"):
            tag = node.name or "unknown"
            text_value = node.get_text(" ", strip=True)
            if tag == "input":
                text_value = str(node.get("value", "") or node.get("aria-label", "") or node.get("title", ""))
            classes = node.get("class", [])
            if not isinstance(classes, list):
                classes = [str(classes)]
            identity = " ".join([
                str(node.get("id", "")), " ".join(str(v) for v in classes),
                str(node.get("name", "")), str(node.get("type", "")),
                str(node.get("data-stock", "")), str(node.get("data-availability", "")),
                str(node.get("aria-label", "")), str(node.get("title", "")),
            ])
            combined = (identity + " " + text_value).lower().replace("-", " ").replace("_", " ")
            score = sum(1 for term in terms if term.lower() in combined)
            is_control = tag in {"button", "input"} or node.get("role") == "button"
            if not is_control and score == 0:
                continue
            href_path = urlparse(str(node.get("href", ""))).path if node.get("href") else ""
            line = (
                f"tag={tag} text={text_value[:100]!r} classes={classes!r} "
                f"id={str(node.get('id', ''))[:60]!r} type={str(node.get('type', ''))!r} "
                f"disabled={'disabled' in node.attrs or str(node.get('aria-disabled', '')).lower() == 'true'} "
                f"data_stock={str(node.get('data-stock', ''))[:40]!r} "
                f"data_availability={str(node.get('data-availability', ''))[:40]!r} "
                f"href_path={href_path[:100]!r} score={score}"
            )
            controls.append((score, line))
        controls.sort(key=lambda item: item[0], reverse=True)
        if controls:
            print("Stock-related controls (highest relevance first):")
            for _, line in controls[:30]:
                print("  " + line)
        else:
            print("No buttons, links, inputs, or stock-related elements found.")
        for form_index, form in enumerate(soup.find_all("form")[:8], start=1):
            action_path = urlparse(str(form.get("action", ""))).path
            form_classes = form.get("class", [])
            form_text = form.get_text(" ", strip=True)[:180]
            print(
                f"FORM {form_index} method={str(form.get('method', 'get'))!r} "
                f"action_path={action_path[:120]!r} classes={form_classes!r} text={form_text!r}"
            )
        visible = soup.get_text(" ", strip=True)
        folded = visible.lower()
        seen_terms = set()
        print("Visible keyword fragments:")
        for term in terms:
            index = folded.find(term.lower())
            if index < 0 or term.lower() in seen_terms:
                continue
            seen_terms.add(term.lower())
            fragment = re.sub(r"\s+", " ", visible[max(0, index - 70):min(len(visible), index + 170)])
            print(f"  term={term!r} context={fragment!r}")
        if not controls and not seen_terms:
            print("No textual stock or purchase indicators were found in visible page text.")


def inspect_product_page(route_and_code):
    match = re.fullmatch(r"(lead|fastcart):(\d{4,8})", route_and_code.strip().lower())
    if not match:
        raise RuntimeError("Usage: relay_botapi.py --inspect-product <lead|fastcart>:<product_code>")
    store_base = normalize_store_host(os.getenv("DAYAN_STORE_HOST", ""))
    affiliate_url = make_affiliate_url(store_base, {"route": match.group(1), "code": match.group(2)})
    details = fetch_product_details(affiliate_url)
    print("Product-page inspection — no Telegram message was sent.")
    print(f"Title: {details.get('title') or 'NOT FOUND'}")
    print(f"Original price: {details.get('original_price') or 'NOT FOUND'}")
    print(f"Discounted/current price: {details.get('discounted_price') or 'NOT FOUND'}")
    if not any(details.get(key) for key in ("title", "original_price", "discounted_price")):
        sys.exit(4)


def run_test_product_page_video(route_and_code):
    """One-off live test: publish only a verified video extracted from this product's own page."""
    match = re.fullmatch(r"(lead|fastcart):(\d{4,8})", route_and_code.strip().lower())
    if not match:
        raise RuntimeError("Usage: relay_botapi.py --test-product-video <lead|fastcart>:<product_code>")

    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not bot_token:
        raise RuntimeError("Missing GitHub Actions secret TELEGRAM_BOT_TOKEN.")
    store_base = normalize_store_host(os.getenv("DAYAN_STORE_HOST", "").strip())

    requested_route, code = match.groups()
    affiliate_url = make_affiliate_url(store_base, {"route": requested_route, "code": code})
    alternate_route = "lead" if requested_route == "fastcart" else "fastcart"
    inspected = []

    # The two Dayan routes can expose different page markup. Probe both, but
    # retain the requested route for the purchase button/affiliate tracking.
    for candidate_route in (requested_route, alternate_route):
        candidate_url = make_affiliate_url(store_base, {"route": candidate_route, "code": code})
        try:
            details = fetch_product_details(candidate_url)
            inspected.append((candidate_route, details))
            print(
                f"Product-page probe route={candidate_route}: "
                f"title={'yes' if details.get('title') and not is_generic_store_title(details.get('title')) else 'no'}, "
                f"current_price={'yes' if details.get('discounted_price') or details.get('original_price') else 'no'}, "
                f"video={'yes' if details.get('video_url') else 'no'}."
            )
        except Exception as exc:
            print(f"Product-page probe route={candidate_route} unavailable ({type(exc).__name__}).")

    video_candidates = [
        (candidate_route, details)
        for candidate_route, details in inspected
        if details.get("video_url") and details.get("video_page_url")
    ]
    if not video_candidates:
        raise RuntimeError(
            f"No product-specific direct video was found on either route for product {code}; nothing was published."
        )

    # Prefer the requested route if its own page has the video.
    video_route, video_details = next(
        (pair for pair in video_candidates if pair[0] == requested_route),
        video_candidates[0],
    )
    product_details = dict(video_details)
    for _, other_details in inspected:
        if (
            (not product_details.get("title") or is_generic_store_title(product_details.get("title")))
            and other_details.get("title")
            and not is_generic_store_title(other_details.get("title"))
        ):
            product_details["title"] = other_details["title"]
        for price_key in ("original_price", "discounted_price"):
            if not product_details.get(price_key) and other_details.get(price_key):
                product_details[price_key] = other_details[price_key]

    if not product_details.get("title") or is_generic_store_title(product_details.get("title")):
        raise RuntimeError(f"Product {code} has no reliable product title on its pages; nothing was published.")
    if not (product_details.get("discounted_price") or product_details.get("original_price")):
        raise RuntimeError(f"Product {code} has no live price on its pages; nothing was published.")

    item = {
        "source_message_id": int(code),
        "source_url": affiliate_url,
        "source_caption": "",
        "product_video_url": product_details["video_url"],
    }
    price_check = check_source_media_prices(item, product_details)
    print(
        f"Product-page video verification: status={price_check.get('status')}, "
        f"image_prices={price_check.get('image_prices', [])}, "
        f"page_prices={price_check.get('page_prices', [])}."
    )
    if not price_check.get("ok"):
        raise RuntimeError(
            f"Refusing product-page video for product {code}: "
            f"price verification failed ({price_check.get('status')}); nothing was published."
        )

    destination_message_id = send_video(
        bot_token, item, affiliate_url, product_details=product_details
    )
    print(
        f"TEST PRODUCT-PAGE VIDEO SENT target={TARGET_CHANNEL} "
        f"destination_message_id={destination_message_id} media=video "
        f"media_source=product_page requested_route={requested_route} "
        f"video_route={video_route} product_code={code}"
    )


def edit_existing_caption(source_message_id, destination_message_id):
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not bot_token:
        raise RuntimeError("Missing GitHub Actions secret TELEGRAM_BOT_TOKEN.")
    store_base = normalize_store_host(os.getenv("DAYAN_STORE_HOST", ""))
    posts = fetch_preview()
    item = next((p for p in posts if int(p["source_message_id"]) == int(source_message_id)), None)
    if item is None:
        posts = fetch_preview(before_id=int(source_message_id) + 1)
        item = next((p for p in posts if int(p["source_message_id"]) == int(source_message_id)), None)
    if item is None:
        raise RuntimeError(f"Source post {source_message_id} was not found in the current or historical public preview.")
    overrides = read_json(OVERRIDES_FILE, {})
    product_ref = resolve_product_ref(item, overrides)
    if not product_ref:
        raise RuntimeError(f"Source post {source_message_id} has no unambiguous product route/code.")
    affiliate_url = make_affiliate_url(store_base, product_ref)
    product_details = fetch_product_details(affiliate_url)
    caption = build_caption(item.get("source_caption", ""), affiliate_url, product_details=product_details)
    payload = {
        "chat_id": TARGET_CHANNEL,
        "message_id": int(destination_message_id),
        "caption": caption,
        "parse_mode": "HTML",
        "reply_markup": json.dumps({
            "inline_keyboard": [[{"text": "🛍 مشاهده و خرید", "url": affiliate_url}]]
        }, ensure_ascii=False),
    }
    response = SESSION.post(
        f"https://api.telegram.org/bot{bot_token}/editMessageCaption",
        data=payload,
        timeout=(15, 45),
    )
    try:
        result = response.json()
    except ValueError:
        result = {"description": response.text[:300]}
    if response.status_code != 200 or not result.get("ok"):
        raise RuntimeError(f"Telegram editMessageCaption failed ({response.status_code}): {result.get('description', 'unknown error')}")
    print(
        f"TEST CAPTION UPDATED source={item['source_url']} target={TARGET_CHANNEL} "
        f"destination_message_id={destination_message_id} route={product_ref['route']} "
        f"product_code={product_ref['code']}"
    )


def run_test_post(source_message_id):
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not bot_token:
        raise RuntimeError("Missing GitHub Actions secret TELEGRAM_BOT_TOKEN.")
    store_base = normalize_store_host(os.getenv("DAYAN_STORE_HOST", ""))
    posts = fetch_preview()
    item = next((p for p in posts if int(p["source_message_id"]) == int(source_message_id)), None)
    if item is None:
        raise RuntimeError(f"Test source post {source_message_id} was not found in the current public preview.")
    if not item.get("video_url") and not item.get("photo_url"):
        raise RuntimeError(f"Test source post {source_message_id} has no direct video or photo URL; refusing to publish.")
    overrides = read_json(OVERRIDES_FILE, {})
    product_ref = resolve_product_ref(item, overrides)
    if not product_ref:
        raise RuntimeError(f"Test source post {source_message_id} has no unambiguous product code/route; refusing to publish.")
    affiliate_url = make_affiliate_url(store_base, product_ref)
    product_details = fetch_product_details(affiliate_url)
    sanitized_photo_path = None
    if item.get("video_url"):
        price_check = check_source_media_prices(item, product_details)
        if not price_check.get("ok"):
            raise RuntimeError(
                f"Refusing test video because price verification failed: {price_check.get('status')}."
            )
        destination_message_id = send_video(bot_token, item, affiliate_url, product_details=product_details)
        media_type = "video"
    else:
        sanitized_photo_path, price_check = prepare_price_cropped_photo(item, product_details)
        print(f"Test photo price handling: status={price_check.get('status')}, image_prices={price_check.get('image_prices', [])}, page_prices={price_check.get('page_prices', [])}, crop_method={price_check.get('crop_method', 'none')}.")
        if not price_check.get("ok") or not sanitized_photo_path:
            if sanitized_photo_path and os.path.exists(sanitized_photo_path):
                os.remove(sanitized_photo_path)
            raise RuntimeError(
                f"Refusing test photo because price removal could not be verified: {price_check.get('status')}."
            )
        try:
            destination_message_id = send_photo(
                bot_token, item, affiliate_url, product_details=product_details,
                sanitized_photo_path=sanitized_photo_path
            )
        finally:
            if os.path.exists(sanitized_photo_path):
                os.remove(sanitized_photo_path)
        media_type = "photo"
    print(
        f"TEST POST SENT source={item['source_url']} target={TARGET_CHANNEL} "
        f"destination_message_id={destination_message_id} media={media_type} "
        f"route={product_ref['route']} product_code={product_ref['code']}"
    )


def publish_best_archive_post():
    """Legacy publisher; shares the randomized cadence with the video pipeline."""
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not bot_token:
        raise RuntimeError("Missing GitHub Actions secret TELEGRAM_BOT_TOKEN.")
    store_base = normalize_store_host(os.getenv("DAYAN_STORE_HOST", ""))
    state = read_json(STATE_FILE, {
        "initialized": False, "last_seen_id": 0, "queue": [],
        "published_slots": [], "sent_source_ids": [], "sent_product_codes": []
    })
    state = ensure_price_check_version(state)
    state = ensure_video_cycle_history(state)
    overrides = read_json(OVERRIDES_FILE, {})
    now = datetime.now(TIMEZONE)
    cooldown = publish_cooldown_remaining_seconds(state, now=now)
    if cooldown:
        print(
            f"Publication skipped: the previous post was sent recently; "
            f"{max(1, cooldown // 60)} minute(s) remain in the current variable interval."
        )
        return False

    archive_posts = fetch_recent_archive(max_pages=MAX_POLL_PAGES)
    recent_posts = []
    for item in archive_posts:
        raw_date = item.get("source_date")
        if not raw_date:
            continue
        try:
            posted = datetime.fromisoformat(str(raw_date).replace("Z", "+00:00"))
            if posted.tzinfo is None:
                posted = posted.replace(tzinfo=TIMEZONE)
            age_days = (now.astimezone(timezone.utc) - posted.astimezone(timezone.utc)).total_seconds() / 86400
        except (TypeError, ValueError):
            continue
        if 0 <= age_days <= 30:
            recent_posts.append(item)
    archive_posts = recent_posts
    print(
        f"Recent-source filter: {len(archive_posts)} post(s) within 30 days "
        "remain eligible for product ranking."
    )
    sent_codes = {str(code) for code in state.get("sent_product_codes", [])}
    sent_ids = {int(value) for value in state.get("sent_source_ids", [])}
    for queued in state.get("queue", []):
        queued_ref = resolve_product_ref(queued, overrides)
        if queued_ref:
            sent_codes.add(str(queued_ref["code"]))
    candidates = rank_archive_candidates(
        archive_posts, overrides, sent_product_codes=sent_codes,
        sent_source_ids=sent_ids, now=now,
        rejected_product_codes=state.get("price_rejected_product_codes", []),
        rejected_source_ids=state.get("price_rejected_source_ids", []),
    )
    chosen, product_ref, product_details, sanitized_photo_path = select_next_price_verified_candidate(
        candidates, overrides, sent_codes, store_base, state
    )
    if not chosen or not product_ref:
        write_state(state)
        print("No unpublished product passed live product-page and media-price checks; no Telegram post was sent.")
        return False
    affiliate_url = make_affiliate_url(store_base, product_ref)
    media_type = chosen["media_type"]
    try:
        if media_type == "video":
            destination_message_id = send_video(bot_token, chosen, affiliate_url, product_details=product_details)
        else:
            destination_message_id = send_photo(
                bot_token, chosen, affiliate_url, product_details=product_details,
                sanitized_photo_path=sanitized_photo_path
            )
    finally:
        if sanitized_photo_path and os.path.exists(sanitized_photo_path):
            os.remove(sanitized_photo_path)

    state.setdefault("sent_source_ids", []).append(int(chosen["source_message_id"]))
    state["sent_source_ids"] = state["sent_source_ids"][-MAX_SENT_IDS:]
    state.setdefault("sent_product_codes", []).append(str(product_ref["code"]))
    state["sent_product_codes"] = state["sent_product_codes"][-MAX_SENT_IDS:]
    state["next_publish_interval_minutes"] = choose_next_publish_interval_minutes()
    state["last_published_at"] = now.isoformat()
    state["last_destination_message_id"] = str(destination_message_id)
    state.pop("last_publish_error", None)
    write_state(state)
    print(
        f"AUTO POST SENT source={chosen['source_url']} target={TARGET_CHANNEL} "
        f"destination_message_id={destination_message_id} media={media_type} "
        f"market_demand={chosen.get('market_demand_score', 0)} "
        f"total={chosen.get('popularity_score', 0)}/100 "
        f"category={chosen.get('product_category', 'unknown')} product_code={product_ref['code']}"
    )
    return True



def seen_test_only_source_ids(state):
    """Return source IDs already used by the isolated test-only publisher."""
    values = state.get("test_sent_source_ids", [])
    result = set()
    if isinstance(values, (list, tuple, set)):
        for value in values:
            try:
                parsed = int(value)
            except (TypeError, ValueError, OverflowError):
                continue
            if parsed > 0:
                result.add(parsed)
    publications = state.get("test_publications", [])
    if isinstance(publications, list):
        for row in publications:
            if isinstance(row, dict):
                try:
                    parsed = int(row.get("source_message_id", 0) or 0)
                except (TypeError, ValueError, OverflowError):
                    continue
                if parsed > 0:
                    result.add(parsed)
    return result


def seen_test_only_product_codes(state):
    """Return product codes already used by the isolated test-only publisher."""
    values = state.get("test_sent_product_codes", [])
    result = {str(value).strip() for value in values if str(value).strip()} if isinstance(values, (list, tuple, set)) else set()
    publications = state.get("test_publications", [])
    if isinstance(publications, list):
        for row in publications:
            if isinstance(row, dict):
                code = str(row.get("product_code") or "").strip()
                if code:
                    result.add(code)
    return result


def publish_best_test_video_once():
    """Publish exactly one fresh, in-stock, price-verified video to the test channel."""
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not bot_token:
        raise RuntimeError("Missing GitHub Actions secret TELEGRAM_BOT_TOKEN.")
    store_base = normalize_store_host(os.getenv("DAYAN_STORE_HOST", ""))

    repo_root = Path(__file__).resolve().parents[2]
    request_path = repo_root / ".github" / "dayan-test-publish-request.json"
    request = read_json(request_path, {})
    if not isinstance(request, dict) or request.get("status") != "pending":
        print("No pending one-time test request; no Telegram message sent.")
        return

    state = read_json(STATE_FILE, {
        "initialized": False, "sent_source_ids": [], "sent_product_codes": [],
        "price_rejected_source_ids": [], "price_rejected_product_codes": [],
    })
    state = ensure_price_check_version(state)
    state = ensure_video_cycle_history(state)
    overrides = read_json(OVERRIDES_FILE, {})
    now = datetime.now(TIMEZONE)

    posts = fetch_recent_archive(max_pages=MAX_POLL_PAGES, max_posts=MAX_ARCHIVE_POSTS)
    if not posts:
        raise RuntimeError("No Dayan source posts were available; no message was sent.")

    seasonal_markers = (
        "بلک‌فرایدی", "بلک فرایدی", "black friday", "cyber monday",
        "روز مادر", "روز پدر", "شب یلدا", "یلدا", "نوروز", "ولنتاین",
        "فقط تا پایان", "فرصت محدود", "تا پایان امروز", "همین امروز",
        "فقط امشب", "تا امشب",
    )
    fresh_posts = []
    for item in posts:
        if not item.get("video_url"):
            continue
        caption = str(item.get("source_caption") or "").casefold()
        if any(marker.casefold() in caption for marker in seasonal_markers):
            continue
        raw_date = item.get("source_date")
        if not raw_date:
            continue
        try:
            posted_at = datetime.fromisoformat(str(raw_date).replace("Z", "+00:00"))
            if posted_at.tzinfo is None:
                posted_at = posted_at.replace(tzinfo=TIMEZONE)
            age_days = (now.astimezone(timezone.utc) - posted_at.astimezone(timezone.utc)).total_seconds() / 86400
        except (TypeError, ValueError):
            continue
        if age_days < -1 or age_days > 30:
            continue
        fresh_posts.append(item)

    # Test-only sampling has its own deduplication ledger. It must not consume
    # production source IDs or product codes before a public publication occurs.
    sent_codes = {str(value) for value in state.get("sent_product_codes", [])} | seen_test_only_product_codes(state)
    sent_ids = {int(value) for value in state.get("sent_source_ids", [])} | seen_test_only_source_ids(state)
    candidates = rank_archive_candidates(
        fresh_posts,
        overrides,
        sent_product_codes=sent_codes,
        sent_source_ids=sent_ids,
        now=now,
        rejected_product_codes=state.get("price_rejected_product_codes", []),
        rejected_source_ids=state.get("price_rejected_source_ids", []),
    )
    candidates = [item for item in candidates if item.get("media_type") == "video"]
    if not candidates:
        raise RuntimeError("No fresh, non-seasonal video with a unique product code was found; nothing was published.")

    chosen, product_ref, product_details, _ = select_next_price_verified_candidate(
        candidates, overrides, sent_codes, store_base, state
    )
    if not chosen or not product_ref or not product_details:
        write_state(state)
        raise RuntimeError("No video passed live stock and media-price checks; nothing was published.")

    affiliate_url = make_affiliate_url(store_base, product_ref)
    destination_message_id = send_video(
        bot_token, chosen, affiliate_url, product_details=product_details
    )

    source_id = int(chosen["source_message_id"])
    product_code = str(product_ref["code"])
    state.setdefault("test_sent_source_ids", []).append(source_id)
    state["test_sent_source_ids"] = list(dict.fromkeys(int(value) for value in state["test_sent_source_ids"]))[-MAX_SENT_IDS:]
    state.setdefault("test_sent_product_codes", []).append(product_code)
    state["test_sent_product_codes"] = list(dict.fromkeys(str(value) for value in state["test_sent_product_codes"]))[-MAX_SENT_IDS:]
    state.setdefault("test_publications", []).append({
        "source_message_id": source_id,
        "product_code": product_code,
        "destination_message_id": int(destination_message_id),
        "published_at": datetime.now(TIMEZONE).isoformat(),
        "target": TARGET_CHANNEL,
        "publication_scope": "test_only",
    })
    state["test_publications"] = state["test_publications"][-100:]
    state["last_destination_message_id"] = str(destination_message_id)
    write_state(state)

    request["status"] = "sent"
    request["source_message_id"] = source_id
    request["destination_message_id"] = int(destination_message_id)
    request["product_code"] = product_code
    request["completed_at"] = datetime.now(TIMEZONE).isoformat()
    request_path.write_text(json.dumps(request, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"TEST VIDEO SENT source_id={source_id} target={TARGET_CHANNEL} "
        f"destination_message_id={destination_message_id} product_code={product_code}."
    )


def main():
    if sys.argv[1:] == ["--publish-best-post"]:
        publish_best_archive_post()
        return
    if sys.argv[1:] == ["--publish-test-video-once"]:
        publish_best_test_video_once()
        return
    if len(sys.argv) == 3 and sys.argv[1] == "--stock-diagnostic":
        debug_stock_page(sys.argv[2])
        return
    if sys.argv[1:] == ["--check"]:
        posts = fetch_preview()
        videos = [item for item in posts if item.get("video_url")]
        print(f"Read-only check: parsed={len(posts)} direct_video_candidates={len(videos)}.")
        for item in list(reversed(videos))[:10]:
            print(
                f"source_id={item['source_message_id']} "
                f"date={item.get('source_date') or 'unknown'} "
                f"product_refs={item.get('product_refs', [])}"
            )
        return
    raise RuntimeError("Dayan publisher supports --check, --publish-test-video-once, and --publish-best-post.")


if __name__ == "__main__":
    main()
