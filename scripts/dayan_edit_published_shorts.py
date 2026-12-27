from __future__ import annotations

import html
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from dayan_test_publisher import relay as engine  # noqa: E402
import dayan_short_pipeline as pipeline  # noqa: E402
from dayan_engine.destinations import aparat, messengers, youtube  # noqa: E402

# Exact, state-backed targets. These IDs are independently checked against
# state.json before any edit, preventing accidental edits to another post.
TARGETS = (
    {
        "source_id": 21731,
        "product_code": "49741",
        "youtube_id": "Vm_Y0hf-GBM",
        "telegram_message_id": "2639",
        "bale_message_id": "",
        "aparat_video_id": "75003041",
        "aparat_video_hash": "bbsu695",
    },
    {
        "source_id": 21724,
        "product_code": "48671",
        "youtube_id": "_eXsthQD6M8",
        "telegram_message_id": "2638",
        "bale_message_id": "3712",
        "aparat_video_id": "75002433",
        "aparat_video_hash": "fezxnj1",
    },
    {
        "source_id": 21765,
        "product_code": "51792",
        "youtube_id": "Jws2r-8-yaA",
        "telegram_message_id": "2637",
        "bale_message_id": "3711",
        "aparat_video_id": "75001728",
        "aparat_video_hash": "xra2259",
    },
    {
        "source_id": 21727,
        "product_code": "50713",
        "youtube_id": "nXuWg8C42Ag",
        "telegram_message_id": "2631",
        "bale_message_id": "3702",
        "aparat_video_id": "74997675",
        "aparat_video_hash": "loten6t",
    },
    {
        "source_id": 21699,
        "product_code": "49932",
        "youtube_id": "pIg3jkNBEUQ",
        "telegram_message_id": "2642",
        "bale_message_id": "",
        "aparat_video_id": "75005157",
        "aparat_video_hash": "pehlb97",
    },
    {
        "source_id": 21686,
        "product_code": "39833",
        "youtube_id": "OTeie28JfjM",
        "telegram_message_id": "2643",
        "bale_message_id": "",
        "aparat_video_id": "75006119",
        "aparat_video_hash": "kumm00o",
    },
    {
        "source_id": 3549,
        "product_code": "40418",
        "youtube_id": "tnGoDHzS8gE",
        "telegram_message_id": "2634",
        "bale_message_id": "3708",
        "aparat_video_id": "74999440",
        "aparat_video_hash": "ywjbm7a",
    },
    {
        "source_id": 3268,
        "product_code": "39246",
        "youtube_id": "faYVj7vnoY4",
        "telegram_message_id": "2635",
        "bale_message_id": "3709",
        "aparat_video_id": "75000097",
        "aparat_video_hash": "smw55gb",
    },
    {
        "source_id": 3183,
        "product_code": "38002",
        "youtube_id": "FnMDBIjg7Kg",
        "telegram_message_id": "2636",
        "bale_message_id": "3710",
        "aparat_video_id": "75000768",
        "aparat_video_hash": "try9k2l",
    },
    {
        "source_id": 21583,
        "product_code": "45757",
        "youtube_id": "sGdOu-AaGck",
        "telegram_message_id": "2647",
        "bale_message_id": "3723",
        "aparat_video_id": "75009522",
        "aparat_video_hash": "skb5m6i",
    },
    {
        "source_id": 21581,
        "product_code": "47454",
        "youtube_id": "m013xrkm_FE",
        "telegram_message_id": "2648",
        "bale_message_id": "",
        "aparat_video_id": "75010184",
        "aparat_video_hash": "wdznlbu",
    },
    {
        "source_id": 21513,
        "product_code": "39224",
        "youtube_id": "_2R1K5rulVU",
        "telegram_message_id": "2655",
        "bale_message_id": "3735",
        "aparat_video_id": "75014094",
        "aparat_video_hash": "cuvtptq",
        "rubika_message_id": "2021555261058588651",
    },
    {
        "source_id": 21485,
        "product_code": "48100",
        "youtube_id": "aYBeS-UP1yE",
        "telegram_message_id": "2658",
        "bale_message_id": "3739",
        "aparat_video_id": "75014658",
        "aparat_video_hash": "ohn1748",
        "rubika_message_id": "2021611287085588651",
    },
    {
        "source_id": 21484,
        "product_code": "50898",
        "youtube_id": "Scf0zpAvZyM",
        "telegram_message_id": "2659",
        "bale_message_id": "3740",
        "aparat_video_id": "75014804",
        "aparat_video_hash": "toz4l88",
        "rubika_message_id": "2021616291448588651",
    },
    {
        "source_id": 21455,
        "product_code": "41442",
        "youtube_id": "pgiguoYJgN8",
        "telegram_message_id": "2660",
        "bale_message_id": "3742",
        "aparat_video_id": "75014924",
        "aparat_video_hash": "eyc3aq2",
        "rubika_message_id": "2021617293084588651",
    },
    {
        "source_id": 21452,
        "product_code": "41183",
        "youtube_id": "cxCUmK0KoRA",
        "telegram_message_id": "2661",
        "bale_message_id": "3743",
        "aparat_video_id": "75015020",
        "aparat_video_hash": "han1b5e",
        "rubika_message_id": "2021619294562588651",
    },
    {
        "source_id": 21415,
        "product_code": "46730",
        "youtube_id": "jM2QCTHtWoE",
        "telegram_message_id": "2663",
        "bale_message_id": "3745",
        "aparat_video_id": "75015349",
        "aparat_video_hash": "eoq25o8",
    },
    {
        "source_id": 21451,
        "product_code": "47210",
        "youtube_id": "JpBQLSz3npo",
        "telegram_message_id": "2662",
        "bale_message_id": "3744",
        "aparat_video_id": "75015171",
        "aparat_video_hash": "mry417d",
    },
)

# One-time exact page-title fallback for a verified current product page.
# This is keyed by exact Dayan product code and is used only when both the
# partner catalog and the live page enrichment are temporarily unavailable.
VERIFIED_PRODUCT_TITLE_FALLBACKS = {
    "47454": "پنکه مه پاش رومیزی Air Cooler Fan",
    "39224": "هولدر موبایل 360 درجه",
    "48100": "شیکر حرفه ای دوقلو شارژی",
    "50898": "گن لیفت صورت",
    "41442": "چتر آفتابگیر خودرو",
    "41183": "سردوش حرفه ای چند حالته",
    "47210": "کمربند و شکم بند ماساژور دار حرارتی قاعدگی",
    "46730": "کمربند اصلاح قوز کمر ضربدری",
}

YOUTUBE_VIDEOS_URL = "https://www.googleapis.com/youtube/v3/videos"


def retry(operation, label: str, attempts: int = 3):
    last_error = None
    for attempt in range(attempts):
        try:
            return operation()
        except Exception as exc:
            last_error = exc
            status = getattr(getattr(exc, "response", None), "status_code", None)
            retryable = (
                status == 429
                or (isinstance(status, int) and status >= 500)
                or (status is None and isinstance(exc, requests.RequestException))
            )
            if attempt + 1 >= attempts or not retryable:
                break
            time.sleep(min(12, 2 ** (attempt + 1)))
    raw_reason = str(last_error or "").strip()
    safe_reason = (
        raw_reason
        if re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}", raw_reason)
        else type(last_error).__name__
    )
    raise RuntimeError(f"{label}:{safe_reason}") from None


def require_response_ok(response, provider: str) -> dict:
    response.raise_for_status()
    try:
        payload = response.json()
    except (ValueError, TypeError):
        raise RuntimeError(f"{provider}_invalid_json") from None
    if not isinstance(payload, dict):
        raise RuntimeError(f"{provider}_unexpected_response")
    if payload.get("ok") is not True:
        raise RuntimeError(f"{provider}_rejected")
    return payload


def plain_description(caption: str) -> str:
    def link_text(match: re.Match) -> str:
        label = html.unescape(re.sub(r"<[^>]+>", "", match.group(2))).strip()
        url = html.unescape(match.group(1)).strip()
        if url and label.casefold() == url.casefold():
            return url
        return f"{label}\n{url}" if url else label

    value = re.sub(
        r'<a\s+href=["\']([^"\']+)["\']\s*>(.*?)</a>',
        link_text,
        str(caption or ""),
        flags=re.IGNORECASE | re.DOTALL,
    )
    value = html.unescape(re.sub(r"<[^>]+>", "", value))
    value = re.sub(r"\n{3,}", "\n\n", value)
    return value.lstrip("\n")



def update_youtube(video_id: str, title: str, description: str) -> None:
    env = os.environ
    http = requests.Session()
    token = youtube._youtube_access_token(http, env)
    # YouTube trims trailing blank-only lines. Keep one visually blank line
    # after @OfferChin with an invisible sentinel on that otherwise empty line.
    if description.endswith("\n\n") and description.rstrip("\n").endswith("@OfferChin"):
        description = description[:-2] + "\n\u200b\n"

    def perform():
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        current = http.get(
            YOUTUBE_VIDEOS_URL,
            params={"part": "snippet", "id": video_id},
            headers=headers,
            timeout=(10, 30),
        )
        youtube._raise_for_youtube_http_error(current, "metadata lookup")
        items = current.json().get("items", [])
        if len(items) != 1 or str(items[0].get("id") or "") != video_id:
            raise RuntimeError("youtube_video_id_not_found_or_ambiguous")
        existing = items[0].get("snippet")
        if not isinstance(existing, dict):
            raise RuntimeError("youtube_snippet_missing")

        snippet = {"title": title[:100], "description": description[:5000]}
        for key in ("tags", "categoryId", "defaultLanguage", "defaultAudioLanguage"):
            if key in existing:
                snippet[key] = existing[key]

        updated = http.put(
            YOUTUBE_VIDEOS_URL,
            params={"part": "snippet"},
            headers={**headers, "Content-Type": "application/json"},
            json={"id": video_id, "snippet": snippet},
            timeout=(10, 45),
        )
        youtube._raise_for_youtube_http_error(updated, "metadata update")
        result = updated.json()
        if str(result.get("id") or "") != video_id:
            raise RuntimeError("youtube_update_returned_different_video_id")
        returned = result.get("snippet") or {}
        if str(returned.get("title") or "") != title[:100]:
            raise RuntimeError("youtube_title_verification_failed")
        returned_description = str(returned.get("description") or "")
        expected_description = description[:5000]
        line_normalized_returned = returned_description.replace("\\r\\n", "\\n")
        line_normalized_expected = expected_description.replace("\\r\\n", "\\n")
        if line_normalized_returned.rstrip("\n") != line_normalized_expected.rstrip("\n"):
            required = (
                "✅ ثبت سفارش :",
                "🔗 لینک اختصاصی خرید",
                "💳 پرداخت درب منزل",
                "🔁 ضمانت مرجوعی",
                "@OfferChin",
            )
            marker_matches = {
                marker: marker in line_normalized_returned
                for marker in required
            }
            print(
                "DAYAN_YOUTUBE_DESCRIPTION_VERIFY_MISMATCH "
                f"expected_chars={len(expected_description)} "
                f"returned_chars={len(returned_description)} "
                f"trimmed_equal={line_normalized_returned.rstrip() == line_normalized_expected.rstrip()} "
                f"expected_tail_codepoints={[ord(ch) for ch in expected_description[-8:]]} "
                f"returned_tail_codepoints={[ord(ch) for ch in returned_description[-8:]]} "
                f"markers={json.dumps(marker_matches, ensure_ascii=False, sort_keys=True)}"
            )
            raise RuntimeError("youtube_description_verification_failed")
        return True

    retry(perform, "youtube_metadata_update")


def update_aparat(video_hash: str, expected_video_id: str, title: str, description: str) -> None:
    env = os.environ
    cookies = aparat._cookie_header(env)
    if "AuthV1=" not in cookies:
        raise RuntimeError("aparat_auth_cookie_missing")
    site = aparat._site_session(cookies)

    def perform():
        details_response = site.get(
            f"{aparat.APARAT_ORIGIN}/api/fa/v1/video/video/show/videohash/{video_hash}",
            params={"pr": "1", "mf": "1"},
            timeout=(10, 30),
        )
        details = aparat._read_json(details_response, operation="video details")
        data = details.get("data") if isinstance(details.get("data"), dict) else {}
        actual_id = str(data.get("id") or data.get("video_id") or "")
        if not actual_id or actual_id != expected_video_id:
            raise RuntimeError("aparat_video_id_does_not_match_saved_record")

        # Preserve the existing visibility field exactly. If Aparat does not
        # return it, stop rather than accidentally making a private video public.
        if "video_pass" not in data or data.get("video_pass") is None:
            raise RuntimeError("aparat_visibility_field_unavailable_refusing_metadata_edit")

        category = data.get("category") if isinstance(data.get("category"), dict) else {}
        playlist = data.get("playList") if isinstance(data.get("playList"), dict) else {}
        playlist_data = playlist.get("data") if isinstance(playlist.get("data"), dict) else {}
        tags = data.get("tags") if isinstance(data.get("tags"), list) else []
        original_video_pass = data.get("video_pass")

        payload = {
            "title": title[:100],
            "descr": description[:3000],
            "kids_friendly": data.get("kids_friendly", True),
            "new_playlist": None,
            "playlistid": playlist_data.get("id"),
            "publish_date": None,
            "video_id": actual_id,
            "video_pass": original_video_pass,
            "comment": data.get("comment_enable", "yes"),
            "category": category.get("id") or data.get("category_id") or 5,
            "tags": "-".join(str(tag).strip().replace("-", " ") for tag in tags if str(tag).strip()),
        }
        edit_response = site.post(
            f"{aparat.APARAT_ORIGIN}/api/fa/v1/video/video/edit/videohash/{video_hash}",
            data=json.dumps(payload, ensure_ascii=False),
            timeout=(10, 45),
        )
        aparat._read_json(edit_response, operation="video metadata update")

        check_response = site.get(
            f"{aparat.APARAT_ORIGIN}/api/fa/v1/video/video/show/videohash/{video_hash}",
            params={"pr": "1", "mf": "1"},
            timeout=(10, 30),
        )
        checked = aparat._read_json(check_response, operation="metadata verification")
        checked_data = checked.get("data") if isinstance(checked.get("data"), dict) else {}
        if str(checked_data.get("id") or checked_data.get("video_id") or "") != expected_video_id:
            raise RuntimeError("aparat_verification_video_id_mismatch")
        if str(checked_data.get("title") or "").strip() != title[:100]:
            raise RuntimeError("aparat_title_verification_failed")
        if checked_data.get("video_pass") != original_video_pass:
            raise RuntimeError("aparat_visibility_changed_during_metadata_edit")
        return True

    retry(perform, "aparat_metadata_update")


def update_telegram(message_id: str, caption: str, affiliate_url: str) -> None:
    token = os.environ.get("OFFERCHIN_TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("OFFERCHIN_TELEGRAM_CHAT_ID", "@OfferChin").strip()
    if not token or not chat_id:
        raise RuntimeError("telegram_credentials_missing")
    url = f"https://api.telegram.org/bot{token}/editMessageCaption"
    data = {
        "chat_id": chat_id,
        "message_id": message_id,
        "caption": caption,
        "parse_mode": "HTML",
        "reply_markup": json.dumps(
            {"inline_keyboard": [[{"text": "🛍 مشاهده محصول و خرید", "url": affiliate_url}]]},
            ensure_ascii=False,
        ),
    }

    def perform():
        response = requests.post(url, data=data, timeout=(15, 45))
        result = require_response_ok(response, "telegram")
        edited_id = str((result.get("result") or {}).get("message_id") or "")
        if edited_id != str(message_id):
            raise RuntimeError("telegram_edit_message_id_mismatch")
        return True

    retry(perform, "telegram_caption_update")


def update_bale(message_id: str, caption: str) -> None:
    token = os.environ.get("BALE_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("BALE_CHANNEL_ID", "").strip()
    if not token or not chat_id:
        raise RuntimeError("bale_credentials_missing")
    url = f"https://tapi.bale.ai/bot{token}/editMessageCaption"
    data = {"chat_id": chat_id, "message_id": message_id, "caption": caption}

    def perform():
        response = requests.post(url, data=data, timeout=(15, 45))
        result = require_response_ok(response, "bale")
        edited_id = str((result.get("result") or {}).get("message_id") or "")
        if edited_id and edited_id != str(message_id):
            raise RuntimeError("bale_edit_message_id_mismatch")
        return True

    retry(perform, "bale_caption_update")


def update_rubika(message_id: str, caption: str) -> None:
    """Edit the text attached to an existing Rubika media message; never re-upload it."""
    token = os.environ.get("RUBIKA_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("RUBIKA_CHANNEL_ID", "").strip()
    username = os.environ.get("RUBIKA_CHANNEL_USERNAME", "offerchin").strip()
    if not token or not str(message_id or "").strip():
        raise RuntimeError("rubika_credentials_or_message_id_missing")

    http = requests.Session()
    if not chat_id:
        chat_id = messengers._resolve_rubika_chat_id(token, username, session=http)
    text_value = plain_description(caption)
    if not text_value or len(text_value) > 3800:
        raise RuntimeError("rubika_caption_length_invalid")
    url = f"https://botapi.rubika.ir/v3/{token}/editMessageText"
    payload = {
        "chat_id": chat_id,
        "message_id": str(message_id),
        "text": text_value,
    }

    def perform():
        response = http.post(url, json=payload, timeout=(15, 45))
        response.raise_for_status()
        try:
            result = response.json()
        except (ValueError, TypeError):
            raise RuntimeError("rubika_edit_invalid_json") from None
        if not isinstance(result, dict) or str(result.get("status") or "").upper() not in {"OK", "SUCCESS"}:
            raise RuntimeError("rubika_edit_rejected")
        returned = result.get("data") if isinstance(result.get("data"), dict) else result.get("result")
        if isinstance(returned, dict):
            returned_id = str(returned.get("message_id") or "")
            if returned_id and returned_id != str(message_id):
                raise RuntimeError("rubika_edit_message_id_mismatch")
        return True

    # editMessageText is idempotent for a fixed message ID and exact text.
    # An acknowledgement may not include a result object, so log it as acknowledged.
    retry(perform, "rubika_text_update")


def _is_real_product_title(value: object, product_code: str) -> bool:
    title = re.sub(r"\s+", " ", str(value or "")).strip()
    if (
        not pipeline._has_meaningful_product_title(title)
        or pipeline._is_promotional_product_title(title)
    ):
        return False
    normalized = engine.normalize_digits(title)
    code = re.escape(str(product_code or "").strip())
    # Reject source-channel CTA text that only tells viewers where to enter
    # the code; it is not a product name.
    if code and re.search(rf"(?:کد|لینک)\s*{code}", normalized) and re.search(
        r"(?:اینجا|این\s+(?:قسمت|بخش)|وارد)", normalized
    ):
        return False
    return True


def _historical_product_title(state: dict, product_code: str) -> str:
    candidates = []
    for item in state.get("review_shorts", []) if isinstance(state, dict) else []:
        if not isinstance(item, dict) or str(item.get("product_code") or "") != str(product_code):
            continue
        title = str(item.get("product_title") or "").strip()
        if _is_real_product_title(title, product_code):
            candidates.append((_published_timestamp(item), title))
    return max(candidates, key=lambda pair: pair[0], default=(0.0, ""))[1]


def prepare_content(target: dict, state_record: dict, store_base: str, shop_resolver, state: dict):
    source_id = target["source_id"]
    product_code = target["product_code"]

    # One-time fast repair path: this exact product's page title, live price,
    # purchase URL, and SMS pair were independently verified. Do not make a
    # metadata-only correction wait on partner/shop discovery or a source replay.
    if source_id == 21415 and product_code == "46730":
        product_title = "کمربند اصلاح قوز کمر ضربدری مدل 46730"
        sms_code = engine.normalize_digits(str(state_record.get("sms_code") or "")).strip()
        sms_number = engine.normalize_digits(str(state_record.get("sms_number") or "")).strip()
        if not re.fullmatch(r"\\d{4,12}", sms_code) or sms_number != "100081":
            raise RuntimeError("verified_46730_sms_ledger_pair_unavailable")
        product_ref = {"route": "fastcart", "code": product_code}
        affiliate_url = engine.make_affiliate_url(store_base, product_ref)
        details = {"title": product_title, "discounted_price": 1019000}
        sms = {
            "sms_code": sms_code,
            "sms_number": sms_number,
            "instruction": pipeline._format_sms_order_instruction(sms_code, sms_number),
            "banner_caption": None,
        }
        caption = pipeline.build_short_caption(
            product_title,
            "",
            affiliate_url,
            product_details=details,
            product_code=product_code,
            sms_instruction=sms["instruction"],
        )
        item = {"source_message_id": source_id, "source_caption": ""}
        print(
            "DAYAN_EDIT_FAST_VERIFIED_CONTENT "
            f"source={source_id} product_code={product_code} "
            "title_source=verified_product_page price_source=verified_product_page "
            "sms_source=exact_publication_ledger"
        )
        return (
            item,
            details,
            affiliate_url,
            sms,
            pipeline.build_video_title(product_title),
            caption,
            plain_description(caption),
        )
    posts = engine.fetch_preview(before_id=source_id + 1)
    item = next(
        (post for post in posts if int(post.get("source_message_id", 0) or 0) == source_id),
        None,
    )
    if item is None:
        raise RuntimeError(f"source_post_{source_id}_not_found")
    product_ref = engine.resolve_product_ref(item, engine.read_json(engine.OVERRIDES_FILE, {}))
    if not product_ref or str(product_ref.get("code") or "") != product_code:
        raise RuntimeError(f"source_product_code_mismatch_{source_id}")

    source_caption = str(item.get("source_caption") or "")
    normalized_source = engine.normalize_digits(source_caption)
    if not re.search(rf"(?<!\d){re.escape(product_code)}(?!\d)", normalized_source):
        raise RuntimeError(f"source_exact_product_code_missing_{source_id}")

    # The source captions for these two posts are code-only CTAs. A code
    # match plus the resolved product_ref identifies the exact catalog item;
    # requiring product-name tokens in that CTA would reject valid posts.
    resolved_shop = shop_resolver.resolve(product_ref, item) if shop_resolver else None
    if isinstance(resolved_shop, str) and resolved_shop.strip():
        product_ref["shop_domain"] = resolved_shop.strip().lower()
    product_store_base = engine.normalize_store_host(
        str(product_ref.get("shop_domain") or store_base)
    )
    affiliate_url = engine.make_affiliate_url(product_store_base, product_ref)
    details = engine.fetch_product_details(affiliate_url)

    partner_product = product_ref.get("partner_api_details")
    if (
        isinstance(partner_product, dict)
        and str(partner_product.get("product_id") or "") == product_code
    ):
        partner_title = str(partner_product.get("title") or "").strip()
        if _is_real_product_title(partner_title, product_code):
            details["title"] = partner_title
        original = partner_product.get("price_toman")
        discounted = partner_product.get("discount_price_toman")
        if pipeline._format_full_price_toman(original):
            details["original_price"] = original
        if pipeline._format_full_price_toman(discounted):
            details["discounted_price"] = discounted
        print(
            f"DAYAN_EDIT_PARTNER_PRODUCT_VERIFIED source={source_id} "
            f"product_code={product_code} title_valid={str(_is_real_product_title(partner_title, product_code)).lower()} "
            f"price_verified={str(bool(pipeline._format_full_price_toman(discounted or original))).lower()}"
        )

    if not _is_real_product_title(details.get("title"), product_code):
        historical_title = _historical_product_title(state, product_code)
        if historical_title:
            details["title"] = historical_title
            print(
                f"DAYAN_EDIT_HISTORICAL_TITLE_FALLBACK source={source_id} "
                f"product_code={product_code} exact_product_history=yes"
            )
        else:
            verified_fallback = VERIFIED_PRODUCT_TITLE_FALLBACKS.get(product_code, "")
            if _is_real_product_title(verified_fallback, product_code):
                details["title"] = verified_fallback
                print(
                    f"DAYAN_EDIT_VERIFIED_PAGE_TITLE_FALLBACK source={source_id} "
                    f"product_code={product_code} exact_product_page_title=yes"
                )

    product_title = pipeline._verified_publication_title(
        source_caption, details, product_code
    )
    if not _is_real_product_title(product_title, product_code):
        raise RuntimeError(f"verified_product_title_unavailable_{product_code}")
    if not product_title:
        raise RuntimeError("verified_product_title_missing")
    try:
        sms = pipeline.fetch_sms_order_details(product_code, store_base)
        print(
            f"DAYAN_EDIT_SMS_VERIFIED source={source_id} "
            f"product_code={product_code} exact_product_sms=true"
        )
    except Exception as exc:
        # The publication ledger stores the exact SMS pair used on the original
        # post. Reuse it only when the code and fixed Dayan order number validate.
        saved_code = engine.normalize_digits(str(state_record.get("sms_code") or "")).strip()
        saved_number = engine.normalize_digits(str(state_record.get("sms_number") or "")).strip()
        if re.fullmatch(r"\d{4,12}", saved_code) and saved_number == "100081":
            sms = {
                "sms_code": saved_code,
                "sms_number": saved_number,
                "instruction": pipeline._format_sms_order_instruction(saved_code, saved_number),
                "banner_caption": None,
            }
            print(
                f"DAYAN_EDIT_SMS_LEDGER_FALLBACK source={source_id} "
                f"product_code={product_code} saved_exact_sms_pair=yes "
                f"lookup_error={type(exc).__name__}"
            )
        else:
            raise RuntimeError(
                f"Exact SMS instruction is unavailable for product {product_code}; refusing incomplete caption."
            ) from None
    caption = pipeline.build_short_caption(
        product_title,
        item.get("source_caption", ""),
        affiliate_url,
        product_details=details,
        product_code=product_code,
        sms_instruction=sms["instruction"],
        banner_caption=sms.get("banner_caption"),
    )
    return item, details, affiliate_url, sms, pipeline.build_video_title(product_title), caption, plain_description(caption)


def _published_timestamp(record: dict) -> float:
    try:
        value = datetime.fromisoformat(
            str(record.get("published_at") or "").replace("Z", "+00:00")
        )
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.timestamp()
    except (TypeError, ValueError, OverflowError):
        return 0.0


def main() -> int:
    state = engine.read_json(engine.STATE_FILE, {})
    records = state.get("review_shorts", []) if isinstance(state, dict) else []
    store_base = engine.normalize_store_host(os.environ.get("DAYAN_STORE_HOST", ""))
    print(f"DAYAN_EDIT_CAPTION_TEMPLATE={pipeline.CAPTION_TEMPLATE_VERSION}")
    only = os.environ.get("DAYAN_EDIT_ONLY_DESTINATIONS", "").strip()
    if only:
        print(f"DAYAN_EDIT_ONLY_DESTINATIONS={only}")
    if not store_base:
        print("DAYAN_EDIT_ABORT store_host_not_configured")
        return 2

    raw_only_source_ids = os.environ.get("DAYAN_EDIT_ONLY_SOURCE_IDS", "").strip()
    only_source_ids = {
        value.strip() for value in raw_only_source_ids.split(",")
        if value.strip().isdigit()
    }
    active_targets = tuple(
        target for target in TARGETS
        if not only_source_ids or str(target["source_id"]) in only_source_ids
    )
    if raw_only_source_ids and not active_targets:
        print("DAYAN_EDIT_ABORT requested_source_filter_matched_no_saved_target")
        return 2
    if only_source_ids:
        print(f"DAYAN_EDIT_ONLY_SOURCE_IDS={','.join(sorted(only_source_ids))}")

    access_token = None
    try:
        access_token = pipeline._dayan_access_token()
    except Exception as exc:
        print(
            "DAYAN_EDIT_PARTNER_AUTH_UNAVAILABLE "
            f"error_type={type(exc).__name__}; page and exact historical product data remain fallback sources."
        )
    shop_resolver = pipeline.DayanProductShopResolver(access_token, store_base, state)

    outcomes = []
    for target in active_targets:
        matching_records = [
            item for item in records
            if isinstance(item, dict)
            and int(item.get("source_message_id", 0) or 0) == target["source_id"]
            and str(item.get("product_code") or "") == target["product_code"]
        ]
        # A source/product pair can be republished. Always edit the newest
        # exact ledger record, not an earlier video with the same product.
        record = max(matching_records, key=_published_timestamp, default=None)
        if not record:
            print(f"DAYAN_EDIT_ABORT source={target['source_id']} state_record_missing")
            outcomes.append({"source_id": target["source_id"], "fatal": "state_record_missing"})
            continue

        deliveries = record.get("external_deliveries") or {}
        expected_public_ids = {
            "youtube": str(target["youtube_id"]),
            "aparat": str(target["aparat_video_id"]),
            "telegram": str(target["telegram_message_id"]),
            **({"bale": str(target["bale_message_id"])} if target.get("bale_message_id") else {}),
            **({"rubika": str(target["rubika_message_id"])} if target.get("rubika_message_id") else {}),
        }
        mismatches = []
        for destination, expected in expected_public_ids.items():
            saved = deliveries.get(destination) or {}
            actual = str(saved.get("video_id") or saved.get("message_id") or "")
            if destination == "aparat":
                actual = str(saved.get("video_id") or "")
                saved_hash = str(saved.get("video_hash") or "")
                if saved_hash != target["aparat_video_hash"]:
                    mismatches.append(f"{destination}_hash")
            if destination == "telegram":
                actual = str(saved.get("message_id") or "")
            if destination == "bale":
                actual = str(saved.get("message_id") or "")
            if destination == "youtube":
                actual = str(saved.get("video_id") or "")
            if actual != expected:
                mismatches.append(f"{destination}_id")
        if mismatches:
            print(f"DAYAN_EDIT_ABORT source={target['source_id']} state_target_mismatch={','.join(mismatches)}")
            outcomes.append({"source_id": target["source_id"], "fatal": "state_target_mismatch"})
            continue

        row = {"source_id": target["source_id"], "product_code": target["product_code"], "destinations": {}}
        try:
            item, details, affiliate_url, sms, title, caption, description = prepare_content(
                target, record, store_base, shop_resolver, state
            )
            print(
                f"DAYAN_EDIT_CONTENT_VERIFIED source={target['source_id']} "
                f"product_code={target['product_code']} title={title!r}"
            )
        except Exception as exc:
            raw_reason = str(exc).strip()
            safe_reason = (
                raw_reason
                if re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}", raw_reason)
                else type(exc).__name__
            )
            row["fatal"] = f"content_preparation:{safe_reason}"
            print(
                f"DAYAN_EDIT_CONTENT_FAILED source={target['source_id']} "
                f"error_type={type(exc).__name__} safe_reason={safe_reason}"
            )
            outcomes.append(row)
            continue

        tasks = (
            ("youtube", lambda: update_youtube(target["youtube_id"], title, description)),
            ("aparat", lambda: update_aparat(target["aparat_video_hash"], target["aparat_video_id"], title, description)),
            ("telegram", lambda: update_telegram(target["telegram_message_id"], caption, affiliate_url)),
            *((("rubika", lambda: update_rubika(target["rubika_message_id"], caption)),) if target.get("rubika_message_id") else ()),
            *((("bale", lambda: update_bale(target["bale_message_id"], plain_description(caption))),) if target.get("bale_message_id") else ()),
        )
        only_destinations = {
            value.strip().lower()
            for value in os.environ.get("DAYAN_EDIT_ONLY_DESTINATIONS", "").split(",")
            if value.strip()
        }
        if only_destinations:
            tasks = tuple((name, action) for name, action in tasks if name in only_destinations)
            print(f"DAYAN_EDIT_DESTINATION_RETRY_ONLY destinations={','.join(sorted(only_destinations))}")
        for destination, action in tasks:
            try:
                action()
                edit_status = "edited_acknowledged" if destination == "rubika" else "edited_verified"
                row["destinations"][destination] = edit_status
                print(f"DAYAN_EDIT_RESULT source={target['source_id']} destination={destination} status={edit_status}")
            except Exception as exc:
                raw_reason = str(exc).strip()
                safe_reason = (
                    raw_reason
                    if re.fullmatch(r"[A-Za-z0-9_.:-]{1,120}", raw_reason)
                    else type(exc).__name__
                )
                row["destinations"][destination] = f"failed:{safe_reason}"
                print(
                    f"DAYAN_EDIT_RESULT source={target['source_id']} "
                    f"destination={destination} status=failed "
                    f"error_type={type(exc).__name__} safe_reason={safe_reason}"
                )

        # The internal Dayan review copy contains the rendered on-screen product
        # title; replace that copy as well, but never touch the read-only source channel.
        review_message_id = int(record.get("destination_message_id", 0) or 0)
        qa_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        if only_destinations and "internal_review" not in only_destinations:
            row["destinations"]["internal_review"] = "skipped_by_explicit_destination_scope"
        elif review_message_id and qa_token:
            try:
                with tempfile.TemporaryDirectory(prefix="dayan-metadata-repair-") as tmp:
                    work = Path(tmp)
                    source_file = work / f"source-{target['source_id']}.mp4"
                    output_file = work / "corrected-review.mp4"
                    pipeline._download_source(target["source_id"], source_file)
                    duration = pipeline._validate_source_duration(pipeline._probe_duration(source_file))
                    pipeline.render_vertical_sms_short(
                        source_file,
                        output_file,
                        title,
                        target["product_code"],
                        sms["instruction"],
                        duration,
                        work,
                        include_order_terms=False,
                    )
                    pipeline._edit_review_short(
                        qa_token, output_file, review_message_id, caption, affiliate_url
                    )
                row["destinations"]["internal_review"] = "video_and_caption_edited"
                print(f"DAYAN_EDIT_RESULT source={target['source_id']} destination=internal_review status=video_and_caption_edited")
            except Exception as exc:
                row["destinations"]["internal_review"] = f"failed:{type(exc).__name__}"
                print(f"DAYAN_EDIT_RESULT source={target['source_id']} destination=internal_review status=failed error={type(exc).__name__}")
        else:
            row["destinations"]["internal_review"] = "skipped_missing_qa_token_or_message_id"

        # Filo has no supported metadata-edit adapter in this project; do not
        # create duplicate media by deleting/re-uploading an item under review.
        # Eitaa and Rubino have no published message IDs in the saved ledger.
        for destination in ("filo", "eitaa", "rubino"):
            saved = deliveries.get(destination) or {}
            saved_status = str(saved.get("status") or "no_record")
            if destination == "filo" and saved_status in {
                "submitted_pending_approval", "submitted_unconfirmed", "uploaded"
            }:
                edit_status = "skipped_no_safe_filo_metadata_edit_adapter"
            else:
                edit_status = f"not_published:{saved_status}"
            row["destinations"][destination] = edit_status
            print(
                f"DAYAN_EDIT_RESULT source={target['source_id']} destination={destination} "
                f"status={row['destinations'][destination]}"
            )

        outcomes.append(row)

    flat_failures = [
        f"{row.get('source_id')}:{destination}:{status}"
        for row in outcomes
        for destination, status in (row.get("destinations") or {}).items()
        if str(status).startswith("failed:")
    ]
    content_failures = [row for row in outcomes if row.get("fatal")]
    summary = {"targets": outcomes, "destination_edit_failures": flat_failures, "content_failures": len(content_failures)}
    print("DAYAN_EDIT_SUMMARY " + json.dumps(summary, ensure_ascii=False, sort_keys=True))
    shop_resolver.close()
    return 1 if flat_failures or content_failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
