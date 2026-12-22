"""Filo video uploader for Dayan's authorized short-form videos.

This adapter uses Filo's authenticated upload page, not its native-republish API.
It deliberately distinguishes a public publication from an accepted submission
that is still awaiting review. Credentials are read only from the process env.
A push-triggered verification checks account access without publishing a video.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unicodedata
from datetime import datetime, timezone
from dayan_engine.destinations.common import normalize_brand_display_name
from pathlib import Path
from typing import Mapping
from urllib.parse import unquote, urlparse

FILO_ORIGIN = "https://ifilo.net"
FILO_LOGIN_PATH = "/login?m=3&r=%2Fupload"
FILO_UPLOAD_PATH = "/upload"
FILO_MY_VIDEOS_PATH = "/my/videos"
FILO_PUBLISH_PATH = "/api/v1/video/publish"
FILO_PENDING_MARKERS = (
    "در صف انتشار",
    "در حال پردازش",
    "در انتظار تایید",
    "در انتظار تأیید",
    "ارسال شده برای اصلاح",
    "ارسال شده برای سانسور",
)


class FiloUploadError(RuntimeError):
    """Safe, credential-free uploader error with a known submission boundary."""

    def __init__(self, code: str, *, submission_started: bool = False):
        self.code = str(code or "filo_upload_failed")[:120]
        self.submission_started = bool(submission_started)
        super().__init__(self.code)


def filo_credentials_available(env: Mapping[str, str] | None = None) -> bool:
    source = env if env is not None else os.environ
    return bool(
        str(source.get("FILO_USER", "")).strip()
        and str(source.get("FILO_PASS", "")).strip()
    )


def _playwright_proxy_config(env: Mapping[str, str] | None = None) -> dict | None:
    """Build a credential-safe Playwright proxy config for Filo's egress route.

    A platform-specific URL takes precedence over the shared filtered-platform
    route. Proxy credentials are split into Playwright's auth fields and are
    never written to logs or page diagnostics.
    """
    source = env if env is not None else os.environ
    raw = str(
        source.get("DAYAN_FILO_PROXY_URL")
        or source.get("DAYAN_FILTERED_EGRESS_PROXY_URL")
        or ""
    ).strip()
    if not raw:
        return None
    if any(char in raw for char in (chr(10), chr(13), chr(9))):
        raise FiloUploadError("filo_proxy_url_invalid")

    try:
        parsed = urlparse(raw)
        scheme = parsed.scheme.lower()
        if (
            scheme not in {"http", "https", "socks4", "socks5"}
            or not parsed.hostname
            or parsed.path not in {"", "/"}
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("unsupported proxy URL shape")
        port = parsed.port
    except (TypeError, ValueError):
        raise FiloUploadError("filo_proxy_url_invalid") from None

    host = parsed.hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    authority = f"{host}:{port}" if port else host
    config = {"server": f"{scheme}://{authority}"}
    if parsed.username is not None:
        config["username"] = unquote(parsed.username)
    if parsed.password is not None:
        config["password"] = unquote(parsed.password)
    return config


def _browser_launch_options(env: Mapping[str, str] | None = None) -> dict:
    options = {"headless": True}
    proxy = _playwright_proxy_config(env)
    if proxy is not None:
        options["proxy"] = proxy
    return options


def _success_flag(value: object) -> bool:
    return value is True or value == 1 or str(value).strip().lower() in {"1", "true", "yes", "success", "ok"}


def _response_payload(response) -> dict:
    """Normalize Filo's direct and wrapped API response envelopes."""
    try:
        data = response.json()
    except Exception:
        return {}
    if isinstance(data, str):
        try:
            import json
            data = json.loads(data)
        except Exception:
            return {}
    if not isinstance(data, dict):
        return {}

    # Filo may wrap the publish result in an r object. Inspect the inner
    # payload before deciding that a successful HTTP 200 lacks an acceptance flag.
    for key in ("r", "data", "result"):
        nested = data.get(key)
        if isinstance(nested, str):
            try:
                import json
                nested = json.loads(nested)
            except Exception:
                nested = None
        if isinstance(nested, dict):
            return nested
        if nested is not None and not isinstance(nested, (list, tuple)):
            return {"s": nested}
    return data



def _classify_filo_login_rejection(payload: dict, http_status: int) -> dict:
    """Classify Filo's login rejection without returning or logging raw message text."""
    message_parts: list[str] = []
    hint_keys = {
        "message", "error", "detail", "reason", "description", "msg", "code",
        "m", "e", "err", "error_message", "status_message", "error_description",
    }

    def collect_safe_hints(value, depth: int = 0) -> None:
        if depth > 3 or len(message_parts) >= 12:
            return
        if isinstance(value, dict):
            for key, nested in value.items():
                if str(key).casefold() in hint_keys and isinstance(nested, str):
                    message_parts.append(nested[:300])
                elif isinstance(nested, (dict, list)):
                    collect_safe_hints(nested, depth + 1)
        elif isinstance(value, list):
            for nested in value[:8]:
                collect_safe_hints(nested, depth + 1)

    collect_safe_hints(payload)
    hint = " ".join(message_parts).casefold()
    status_code_value = payload.get("status_code")
    status_code_hint = re.sub(
        r"[^a-zA-Z0-9_.-]", "", str(status_code_value or "")
    )[:48]

    login_data = payload.get("data")
    if not isinstance(login_data, dict):
        login_data = payload.get("d")
    fail_count = None
    fail_count_keys = (
        "loginFailCount", "login_fail_count", "login_failed_count",
        "loginFailedCount", "failedCount", "failed_count", "failCount",
    )
    for source in (login_data, payload):
        if isinstance(source, dict):
            fail_count = next(
                (source[key] for key in fail_count_keys if key in source),
                fail_count,
            )
        if fail_count is not None:
            break
    try:
        numeric_fail_count = int(fail_count or 0)
    except (TypeError, ValueError, OverflowError):
        numeric_fail_count = 0
    safe_fail_count = numeric_fail_count if fail_count is not None else None

    code_suggests_bad_credentials = bool(re.search(
        r"invalid|incorrect|wrong|credential|password|username|unauthor|not.?found|auth",
        status_code_hint, re.I
    ))
    if numeric_fail_count >= 3 or re.search(
        r"captcha|کپچا|تایید هویت|تأیید هویت", hint
    ):
        category = "captcha_required"
    elif code_suggests_bad_credentials or re.search(
        r"نام کاربری.{0,30}(اشتباه|نادرست|نامعتبر|صحیح)|"
        r"شماره موبایل.{0,30}(اشتباه|نادرست|نامعتبر)|"
        r"رمز.{0,30}(اشتباه|نادرست|نامعتبر|صحیح)|"
        r"گذرواژه.{0,30}(اشتباه|نادرست|نامعتبر)|"
        r"اطلاعات.{0,30}(اشتباه|نادرست|نامعتبر|صحیح)|"
        r"اعتبارنامه|invalid credentials|incorrect password|wrong password|invalid username",
        hint
    ) or http_status == 401:
        category = "credentials_rejected"
    elif re.search(
        r"کد.?تایید|کد.?تأیید|رمز یکبار مصرف|one.?time.?password|otp", hint
    ):
        category = "otp_required"
    elif (
        re.search(r"too many|rate.?limit|تعداد درخواست|محدودیت درخواست", hint)
        or http_status == 429
    ):
        category = "rate_limited"
    elif re.search(r"مسدود|تعلیق|غیرفعال|غیر فعال|suspend|disabled|locked", hint):
        category = "account_restricted"
    elif http_status >= 500:
        category = "service_error"
    elif http_status == 403:
        category = "access_forbidden"
    elif http_status >= 400:
        category = "request_rejected"
    else:
        category = "api_rejected"

    return {
        "message_category": category,
        "login_fail_count": safe_fail_count,
        "status_code_hint": status_code_hint or None,
    }

def _safe_filo_value_diagnostic(value: object) -> dict:
    """Describe abbreviated Filo error fields without exposing message contents."""
    result = {"type": type(value).__name__}
    if value is None:
        return result
    if isinstance(value, bool):
        result["boolean_value"] = value
    elif isinstance(value, (int, float)):
        if abs(value) <= 100_000_000:
            result["numeric_code"] = value
    elif isinstance(value, str):
        text = value.strip()
        result["length"] = len(value)
        if re.fullmatch(r"-?\d{1,8}", text):
            try:
                result["numeric_code"] = int(text)
            except ValueError:
                pass
        normalized = text.casefold()
        for name, pattern in (
            ("credentials", r"invalid|incorrect|wrong|credential|password|username|نامعتبر|اشتباه|نادرست"),
            ("captcha", r"captcha|کپچا|تایید هویت|تأیید هویت"),
            ("otp", r"otp|one.?time|کد.?تایید|کد.?تأیید|رمز یکبار مصرف"),
            ("rate_limit", r"rate.?limit|too many|محدودیت درخواست|تعداد درخواست"),
            ("account_restricted", r"suspend|locked|blocked|مسدود|تعلیق"),
        ):
            if re.search(pattern, normalized, re.I):
                result["semantic_hint"] = name
                break
    elif isinstance(value, dict):
        result["keys"] = sorted(str(key) for key in value.keys())[:12]
    elif isinstance(value, (list, tuple)):
        result["item_count"] = len(value)
    return result


def _normalize_text(value: object) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    text = "".join(ch for ch in unicodedata.normalize("NFD", text)
                   if unicodedata.category(ch) != "Mn")
    return re.sub(r"[\W_]+", "", text, flags=re.UNICODE)


def _title_matches(text: object, title: str) -> bool:
    expected = _normalize_text(title)
    observed = _normalize_text(text)
    return bool(expected and observed and (expected in observed or observed in expected))


def _extract_cover(video_path: Path, directory: Path) -> Path:
    """Extract a frame locally; do not fetch external artwork or expose video metadata."""
    binary = shutil.which("ffmpeg")
    if not binary:
        try:
            import imageio_ffmpeg
            binary = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception as exc:
            raise FiloUploadError("filo_cover_ffmpeg_unavailable") from exc
    cover = directory / "filo-cover.jpg"
    try:
        result = subprocess.run(
            [
                binary, "-hide_banner", "-loglevel", "error", "-y",
                "-ss", "0.6", "-i", str(video_path),
                "-frames:v", "1", "-vf",
                "scale=1280:720:force_original_aspect_ratio=decrease,"
                "pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1",
                "-q:v", "2", str(cover),
            ],
            check=False, capture_output=True, timeout=30,
        )
    except Exception as exc:
        raise FiloUploadError("filo_cover_extraction_failed") from exc
    if result.returncode != 0 or not cover.is_file() or cover.stat().st_size < 2_000:
        raise FiloUploadError("filo_cover_extraction_failed")
    return cover


def _safe_video_links(page) -> list[dict]:
    return page.locator("a[href*='/v/'], a[href*='/video/']").evaluate_all(
        """nodes => nodes.map(a => ({
          href: a.href.split('?')[0],
          text: String(a.innerText || a.getAttribute('title') || a.getAttribute('aria-label') || '')
            .trim().replace(/\\s+/g, ' '),
          cardText: String((a.closest('article, li, [class*="item"], [class*="Item"], [class*="card"], [class*="Card"], [class*="video"], [class*="Video"]') || a.parentElement || a).innerText || '')
            .trim().replace(/\\s+/g, ' ').slice(0, 400)
        })).filter(x => /^https?:\\/\\/(?:www\\.)?ifilo\\.net\\/(?:v|video)\\//i.test(x.href))"""
    )


def _visible_first(page, selectors):
    for selector in selectors:
        locator = page.locator(selector).first
        if locator.count() and locator.is_visible():
            return locator
    return None

def _find_login_captcha_field(page):
    """Return Filo's visible login CAPTCHA field, if the account requires one."""
    return _visible_first(
        page,
        [
            'input[placeholder*="کد امنیتی"]',
            'input[name*="captcha" i]',
        ],
    )


def _visible_enabled_first(page, selectors):
    """Return the first visible, enabled matching control, not a disabled decoy."""
    for selector in selectors:
        locator = page.locator(selector)
        for index in range(locator.count()):
            candidate = locator.nth(index)
            if candidate.count() and candidate.is_visible() and candidate.is_enabled():
                return candidate
    return None


def _wait_for_filo_login_form_hydration(page) -> None:
    """Wait until Vue has attached its v-model input handlers to both login fields."""
    try:
        page.wait_for_function(
            """() => {
              const form = document.querySelector('#app form');
              if (!form) return false;
              const username = form.querySelector('input[placeholder*="شماره"]');
              const password = form.querySelector('input[type="password"]');
              const hasVueModelAssigner = element =>
                Boolean(element) && Object.getOwnPropertySymbols(element).some(symbol =>
                  symbol.description === '_assign' && typeof element[symbol] === 'function'
                );
              return hasVueModelAssigner(username) && hasVueModelAssigner(password);
            }""",
            timeout=20_000,
        )
    except Exception as exc:
        # Playwright's TimeoutError is optional in unit-test environments where
        # only the browser workflow installs Playwright.
        if "timeout" not in type(exc).__name__.lower():
            raise
        raise FiloUploadError("filo_login_form_not_hydrated") from exc


def _find_title_field(page):
    field = _visible_first(page, [
        'input[name*="title" i]',
        'input[id*="title" i]',
        'input[placeholder*="عنوان"]',
        'input[aria-label*="عنوان"]',
        'textarea[name*="title" i]',
        'input[placeholder*="نام ویدیو"]',
        'input[placeholder*="نام ویدئو"]',
    ])
    if field is not None:
        return field
    candidates = page.locator("input, textarea").evaluate_all(
        """nodes => nodes.map((el, index) => {
          const style = getComputedStyle(el);
          const visible = Boolean(el.getBoundingClientRect().width && el.getBoundingClientRect().height) &&
            style.visibility !== 'hidden' && style.display !== 'none';
          const labels = Array.from(el.labels || []).map(x => x.innerText || '').join(' ');
          return {index, visible, tag: el.tagName.toLowerCase(), type: (el.type || '').toLowerCase(),
            id: el.id || '', name: el.name || '', placeholder: el.placeholder || '',
            ariaLabel: el.getAttribute('aria-label') || '', label: labels};
        })"""
    )
    for item in candidates:
        identity = " ".join(str(item.get(key) or "") for key in ("id", "name", "placeholder", "ariaLabel", "label"))
        if item.get("visible") and item.get("type") in {"text", ""} and re.search(
            r"عنوان|title|نام ویدیو|نام ویدئو", identity, re.I
        ):
            return page.locator("input, textarea").nth(int(item["index"]))
    return None


def _find_description_field(page):
    field = _visible_first(page, [
        'textarea[name*="description" i]',
        'textarea[id*="description" i]',
        'textarea[placeholder*="توضیح"]',
        'textarea[placeholder*="شرح"]',
        '[contenteditable="true"][aria-label*="توضیح"]',
        '[contenteditable="true"]',
    ])
    if field is not None:
        return field
    candidates = page.locator("textarea").evaluate_all(
        """nodes => nodes.map((el, index) => {
          const r = el.getBoundingClientRect(), style = getComputedStyle(el);
          return {index, visible: Boolean(r.width && r.height) && style.visibility !== 'hidden' && style.display !== 'none',
            id: el.id || '', name: el.name || '', placeholder: el.placeholder || '',
            ariaLabel: el.getAttribute('aria-label') || '',
            label: Array.from(el.labels || []).map(x => x.innerText || '').join(' ')};
        })"""
    )
    for item in candidates:
        identity = " ".join(str(item.get(key) or "") for key in ("id", "name", "placeholder", "ariaLabel", "label"))
        if item.get("visible") and re.search(r"توضیح|شرح|description", identity, re.I):
            return page.locator("textarea").nth(int(item["index"]))
    return None


def _find_publish_button(page):
    locator = page.locator("button, input[type='submit'], [role='button']")
    buttons = locator.evaluate_all(
        """nodes => nodes.map((el, index) => {
          const r = el.getBoundingClientRect(), style = getComputedStyle(el);
          return {
            index,
            tag: el.tagName.toLowerCase(),
            text: String(el.getAttribute('aria-label') || el.innerText || el.getAttribute('value') || '')
              .trim().replace(/\\s+/g, ' ').slice(0, 90),
            disabled: Boolean(el.disabled) || el.getAttribute('aria-disabled') === 'true',
            visible: Boolean(r.width && r.height) && style.visibility !== 'hidden' && style.display !== 'none'
          };
        })"""
    )
    for button in buttons:
        label = str(button.get("text") or "")
        if (
            button.get("visible")
            and re.search(r"بارگذاری ویدیو|آپلود ویدیو|انتشار|ارسال ویدیو|ثبت ویدیو|بارگذاری|آپلود", label)
            and not re.search(r"انتخاب فایل|انتخاب ویدیو|لغو|انصراف|بستن|بازگشت|ویرایش", label)
            and not button.get("disabled")
        ):
            candidate = locator.nth(int(button["index"]))
            if candidate.count() and candidate.is_visible() and candidate.is_enabled():
                return candidate
    return None



FILO_DISABLED_AUDIENCE_FLAGS = (
    (
        "kids",
        (
            "محتوای مناسب کودکان",
            "ویدئوی اختصاصی برای کودکان",
            "ویدیو اختصاصی برای کودکان",
            "این ویدئو مخصوص کودکان است",
            "این ویدیو مخصوص کودکان است",
        ),
    ),
    (
        "under18",
        (
            "محتوای نامناسب برای افراد زیر ۱۸ سال",
            "محتوای نامناسب برای افراد زیر 18 سال",
            "عدم نمایش ویدیو به افراد زیر ۱۸ سال",
            "عدم نمایش ویدیو به افراد زیر 18 سال",
            "عدم نمایش ویدئو به افراد زیر ۱۸ سال",
            "عدم نمایش ویدئو به افراد زیر 18 سال",
        ),
    ),
)


def _set_filo_checkbox_state(
    page, flag_name: str, label_variants: tuple[str, ...], desired_checked: bool
) -> bool:
    """Set one Filo checkbox by stable ID/direct label and verify its final state."""
    checkbox, candidate = _find_filo_checkbox_by_label(
        page, flag_name, label_variants
    )
    try:
        current = bool(checkbox.is_checked())
    except Exception as exc:
        raise FiloUploadError(f"filo_flag_{flag_name}_state_unreadable") from exc

    if current != bool(desired_checked):
        try:
            if checkbox.is_visible() and checkbox.is_enabled():
                if desired_checked:
                    checkbox.check()
                else:
                    checkbox.uncheck()
            else:
                label_index = int(candidate.get("labelIndex", -1))
                if label_index < 0:
                    raise FiloUploadError(f"filo_flag_{flag_name}_not_interactable")
                label = page.locator("label").nth(label_index)
                if not label.is_visible() or not label.is_enabled():
                    raise FiloUploadError(f"filo_flag_{flag_name}_not_interactable")
                label.click()
        except FiloUploadError:
            raise
        except Exception as exc:
            action = "check" if desired_checked else "uncheck"
            raise FiloUploadError(f"filo_flag_{flag_name}_could_not_{action}") from exc

    try:
        actual = bool(checkbox.is_checked())
    except Exception as exc:
        raise FiloUploadError(f"filo_flag_{flag_name}_verification_failed") from exc
    if actual != bool(desired_checked):
        state = "checked" if desired_checked else "unchecked"
        raise FiloUploadError(f"filo_flag_{flag_name}_not_{state}")
    return bool(desired_checked)


def _ensure_filo_audience_flags_disabled(page) -> dict[str, bool | None]:
    """Best-effort audience flags: record problems, but never block a Filo upload.

    A uniquely identified control is always set and verified. Missing, ambiguous or
    inaccessible controls are logged independently so the other flag and the upload
    can continue; ambiguous controls are never clicked.
    """
    verified: dict[str, bool | None] = {}
    for flag_name, label_variants in FILO_DISABLED_AUDIENCE_FLAGS:
        try:
            _set_filo_checkbox_state(
                page, flag_name, label_variants, desired_checked=False
            )
            verified[flag_name] = False
            print(f"FILO_FORM_FLAG_SET flag={flag_name} checked=false")
        except FiloUploadError as exc:
            verified[flag_name] = None
            print(
                "FILO_FORM_FLAG_WARNING "
                f"flag={flag_name} error={exc.code} flag_value_unverified=true"
            )
        except Exception as exc:
            verified[flag_name] = None
            print(
                "FILO_FORM_FLAG_WARNING "
                f"flag={flag_name} error={type(exc).__name__} "
                "flag_value_unverified=true"
            )
    return verified


FILO_ORIGINAL_VIDEO_FLAG_LABELS = (
    "تولید ویدئو توسط خودم",
    "تولید ویدیو توسط خودم",
    "ویدئو را خودم تولید کرده‌ام",
    "ویدیو را خودم تولید کرده‌ام",
    "این ویدئو را خودم تولید کرده‌ام",
    "این ویدیو را خودم تولید کرده‌ام",
)


def _find_filo_checkbox_by_label(page, flag_name: str, label_variants: tuple[str, ...]):
    """Return one uniquely identified Filo checkbox; fail closed on ambiguity."""
    checkbox_locator = page.locator("input[type='checkbox']")
    candidates = checkbox_locator.evaluate_all(
        """nodes => nodes.map((el, index) => {
          const labelNodes = Array.from(el.labels || []);
          const closestLabel = el.closest('label');
          if (closestLabel && !labelNodes.includes(closestLabel)) labelNodes.push(closestLabel);
          const labelTexts = labelNodes.map(node => String(node.innerText || node.textContent || '')
            .trim().replace(/\\s+/g, ' ')).filter(Boolean);
          const styleVisible = node => {
            const style = getComputedStyle(node);
            const rect = node.getBoundingClientRect();
            return Boolean(rect.width && rect.height) &&
              style.visibility !== 'hidden' && style.display !== 'none';
          };
          return {
            index,
            id: String(el.id || ''),
            name: String(el.getAttribute('name') || ''),
            value: String(el.value || ''),
            checked: Boolean(el.checked),
            visible: styleVisible(el),
            labelVisible: labelNodes.some(styleVisible),
            disabled: Boolean(el.disabled) || Boolean(el.closest('fieldset[disabled]')),
            labelTexts,
            ariaLabel: String(el.getAttribute('aria-label') || ''),
            labelIndex: labelNodes.length
              ? Array.from(document.querySelectorAll('label')).indexOf(labelNodes[0])
              : -1
          };
        })"""
    )
    if not candidates:
        raise FiloUploadError(f"filo_flag_{flag_name}_checkboxes_missing")

    # Prefer semantic control identifiers when the form exposes them. These are
    # DOM id/name candidates only; they are not inferred from surrounding text.
    stable_identifiers = {
        "made_by_me": {"ismadebyme", "madebyme"},
        "comments": {"hascomment"},
        "kids": {"madeforkids"},
        "under18": {"over18"},
    }
    expected_ids = stable_identifiers.get(flag_name, set())
    identifier_matches = [
        candidate for candidate in candidates
        if _normalize_text(candidate.get("id") or "") in expected_ids
        or _normalize_text(candidate.get("name") or "") in expected_ids
    ]

    normalized_labels = tuple(_normalize_text(label) for label in label_variants)
    direct_matches = [
        candidate for candidate in candidates
        if any(
            expected and expected in _normalize_text(text)
            for expected in normalized_labels
            for text in [
                *(candidate.get("labelTexts") or []),
                candidate.get("ariaLabel") or "",
            ]
        )
    ]

    matches = identifier_matches or direct_matches
    if len(matches) > 1:
        # Some forms keep hidden mobile/desktop copies. Prefer a single candidate
        # that is actually visible (or has a visible associated label); if that
        # still does not identify exactly one control, stop instead of guessing.
        interactive_matches = [
            candidate for candidate in matches
            if candidate.get("visible") or candidate.get("labelVisible")
        ]
        if len(interactive_matches) == 1:
            matches = interactive_matches

    if len(matches) != 1:
        diagnostic = [
            {
                "index": item.get("index"),
                "id": item.get("id"),
                "name": item.get("name"),
                "value": item.get("value"),
                "checked": item.get("checked"),
                "visible": item.get("visible"),
                "labelVisible": item.get("labelVisible"),
                "labels": item.get("labelTexts"),
                "ariaLabel": item.get("ariaLabel"),
            }
            for item in candidates
        ]
        print(
            "FILO_CHECKBOX_MATCH_DIAGNOSTIC "
            f"flag={flag_name} candidates={json.dumps(diagnostic, ensure_ascii=False)}"
        )
        raise FiloUploadError(f"filo_flag_{flag_name}_not_unique")

    candidate = matches[0]
    if candidate.get("disabled"):
        raise FiloUploadError(f"filo_flag_{flag_name}_disabled")
    return checkbox_locator.nth(int(candidate["index"])), candidate


def _read_filo_original_ownership_flag(page) -> bool:
    checkbox, _ = _find_filo_checkbox_by_label(
        page, "made_by_me", FILO_ORIGINAL_VIDEO_FLAG_LABELS
    )
    try:
        return bool(checkbox.is_checked())
    except Exception as exc:
        raise FiloUploadError("filo_flag_made_by_me_state_unreadable") from exc


def _ensure_filo_original_ownership_flag_disabled(page) -> bool:
    """Keep the self-produced-video checkbox unchecked for authorized third-party source footage."""
    checkbox, candidate = _find_filo_checkbox_by_label(
        page, "made_by_me", FILO_ORIGINAL_VIDEO_FLAG_LABELS
    )
    try:
        if checkbox.is_checked():
            if checkbox.is_visible() and checkbox.is_enabled():
                checkbox.uncheck()
            else:
                label_index = int(candidate.get("labelIndex", -1))
                if label_index < 0:
                    raise FiloUploadError("filo_flag_made_by_me_not_interactable")
                label = page.locator("label").nth(label_index)
                if not label.is_visible() or not label.is_enabled():
                    raise FiloUploadError("filo_flag_made_by_me_not_interactable")
                label.click()
        if checkbox.is_checked():
            raise FiloUploadError("filo_flag_made_by_me_still_checked")
    except FiloUploadError:
        raise
    except Exception as exc:
        raise FiloUploadError("filo_flag_made_by_me_could_not_uncheck") from exc
    return True


FILO_COMMENTS_ENABLED_FLAG_LABELS = (
    "اجازه ثبت نظر",
    "ثبت نظر توسط کاربران",
    "ثبت نظر",
)


def _ensure_filo_comments_enabled(page) -> bool:
    """Enable and verify Filo's comments checkbox before publishing or saving."""
    checkbox_locator = page.locator("#hasComment")
    count = checkbox_locator.count()
    if count > 1:
        raise FiloUploadError("filo_flag_comments_not_unique")
    if count == 0:
        checkbox, _ = _find_filo_checkbox_by_label(
            page, "comments", FILO_COMMENTS_ENABLED_FLAG_LABELS
        )
    else:
        checkbox = checkbox_locator.first

    try:
        if not checkbox.is_checked():
            if not checkbox.is_visible() or not checkbox.is_enabled():
                raise FiloUploadError("filo_flag_comments_not_interactable")
            checkbox.check()
        if not checkbox.is_checked():
            raise FiloUploadError("filo_flag_comments_still_disabled")
    except FiloUploadError:
        raise
    except Exception as exc:
        raise FiloUploadError("filo_flag_comments_could_not_enable") from exc
    return True

FILO_DOWNLOADS_ENABLED_FLAG_LABELS = (
    "اجازه بارگیری ویدیو",
    "اجازه‌ی بارگیری ویدیو",
    "اجازه بارگیری ویدئو",
    "اجازه دانلود ویدیو",
    "اجازه دانلود ویدئو",
)

FILO_REPUBLISH_REVENUE_ENABLED_FLAG_LABELS = (
    "این ویدیو می‌تونه توسط بقیه مجدد منتشر بشه",
    "این ویدئو می‌تواند توسط دیگران بازنشر شود",
    "بازنشر توسط دیگران",
    "بخشی از درآمد حاصل از ویدیوی جدید برای من",
)


def _ensure_filo_downloads_enabled(page) -> bool:
    """Enable and verify user video downloads on Dayan Filo uploads."""
    return _set_filo_checkbox_state(
        page, "downloads", FILO_DOWNLOADS_ENABLED_FLAG_LABELS, desired_checked=True
    )


def _ensure_filo_republish_revenue_enabled(page) -> bool:
    """Enable and verify revenue-sharing republication on Dayan Filo uploads."""
    return _set_filo_checkbox_state(
        page, "can_republish", FILO_REPUBLISH_REVENUE_ENABLED_FLAG_LABELS,
        desired_checked=True,
    )
def _apply_filo_form_flags_strict(page) -> dict[str, bool]:
    """Require requested metadata checkboxes to be verified before submission.

    Any missing, ambiguous or non-interactable control blocks the publish step.
    """
    results: dict[str, bool | None] = _ensure_filo_audience_flags_disabled(page)
    errors: list[str] = []

    for flag_name, setter, desired in (
        ("made_by_me", _ensure_filo_original_ownership_flag_disabled, False),
        ("comments", _ensure_filo_comments_enabled, True),
        ("downloads", _ensure_filo_downloads_enabled, True),
        ("can_republish", _ensure_filo_republish_revenue_enabled, True),
    ):
        try:
            setter(page)
            results[flag_name] = desired
            print(f"FILO_FORM_FLAG_SET flag={flag_name} checked={str(desired).lower()}")
        except FiloUploadError as exc:
            results[flag_name] = None
            errors.append(f"{flag_name}:{exc.code}")
        except Exception as exc:
            results[flag_name] = None
            errors.append(f"{flag_name}:{type(exc).__name__}")

    for flag_name in ("kids", "under18"):
        if results.get(flag_name) is not False:
            errors.append(f"{flag_name}:unverified")
    if results.get("made_by_me") is not False:
        errors.append("made_by_me:unverified")
    if results.get("comments") is not True:
        errors.append("comments:unverified")
    if results.get("downloads") is not True:
        errors.append("downloads:unverified")
    if results.get("can_republish") is not True:
        errors.append("can_republish:unverified")

    print(
        "FILO_FORM_FLAGS_STRICT_SUMMARY "
        f"kids={'unchecked' if results.get('kids') is False else 'unverified'} "
        f"under18={'unchecked' if results.get('under18') is False else 'unverified'} "
        f"made_by_me={'unchecked' if results.get('made_by_me') is False else 'unverified'} "
        f"comments={'enabled' if results.get('comments') is True else 'unverified'} "
        f"downloads={'enabled' if results.get('downloads') is True else 'unverified'} "
        f"republish_revenue={'enabled' if results.get('can_republish') is True else 'unverified'} "
        f"publish_blocked={str(bool(errors)).lower()}"
    )
    if errors:
        raise FiloUploadError("filo_form_flags_unverified:" + ",".join(errors)[:180])
    return {
        "kids": False, "under18": False, "made_by_me": False,
        "comments": True, "downloads": True, "can_republish": True,
    }

def _login(page, username: str, password: str) -> None:
    from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

    page.goto(FILO_ORIGIN + "/", wait_until="domcontentloaded", timeout=30_000)
    time.sleep(0.6)
    sign_in_href = page.locator("a[href]").evaluate_all(
        """nodes => {
          const a = nodes.find(x => {
            let p = '';
            try { p = new URL(x.href).pathname; } catch {}
            const t = (x.innerText || x.getAttribute('aria-label') || '').trim();
            return p === '/login' || /ورود به فیلو|ورود به حساب|login/i.test(t);
          });
          return a ? a.href : '';
        }"""
    )
    login_bind_data_responses = []
    def capture_login_bind_data(response):
        parsed = urlparse(response.url)
        if (
            parsed.hostname == "ifilo.net"
            and parsed.path == "/api/v1/users/login-bind-data"
            and response.request.method == "POST"
        ):
            login_bind_data_responses.append(response)
    page.on("response", capture_login_bind_data)
    page.goto(sign_in_href or FILO_ORIGIN + FILO_LOGIN_PATH,
              wait_until="domcontentloaded", timeout=30_000)
    password_field = page.locator("input[type='password']").first
    try:
        password_field.wait_for(state="visible", timeout=15_000)
    except PlaywrightTimeoutError as exc:
        raise FiloUploadError("filo_login_password_field_missing") from exc

    username_selectors = [
        'input[autocomplete="username"]',
        'input[type="tel"]',
        'input[name*="phone" i]',
        'input[name*="mobile" i]',
        'input[placeholder*="شماره"]',
        'input[placeholder*="موبایل"]',
        'input[placeholder*="ایمیل"]',
        'input[type="email"]',
        'input[name*="user" i]',
        'input[name*="email" i]',
        'input[type="text"]',
    ]
    password_form = password_field.locator("xpath=ancestor::form[1]")
    username_field = _visible_first(password_form, username_selectors)
    if username_field is None:
        username_field = _visible_first(page, username_selectors)
    if username_field is None:
        raise FiloUploadError("filo_login_username_field_missing")

    # The login page is server-rendered, but its form is controlled by Vue v-model.
    # Filling before Vue attaches its input handler lets hydration erase the values.
    _wait_for_filo_login_form_hydration(page)
    # Filo fetches login_failed_count asynchronously and reveals a CAPTCHA
    # after three failed attempts. Wait for that response before submitting.
    bind_deadline = time.monotonic() + 6
    while not login_bind_data_responses and time.monotonic() < bind_deadline:
        time.sleep(0.2)
    if login_bind_data_responses:
        bind_payload = _response_payload(login_bind_data_responses[-1])
        bind_data = bind_payload.get("data")
        if not isinstance(bind_data, dict):
            bind_data = bind_payload.get("d")
        fail_count = None
        fail_count_keys = (
            "loginFailCount", "login_fail_count", "login_failed_count",
            "loginFailedCount", "failedCount", "failed_count", "failCount",
        )
        for source_payload in (bind_data, bind_payload):
            if isinstance(source_payload, dict):
                fail_count = next(
                    (source_payload[key] for key in fail_count_keys if key in source_payload),
                    fail_count,
                )
            if fail_count is not None:
                break
        try:
            if int(fail_count or 0) >= 3:
                raise FiloUploadError("filo_login_challenge_required")
        except (TypeError, ValueError):
            pass
    if _find_login_captcha_field(page) is not None:
        raise FiloUploadError("filo_login_challenge_required")
    username_field.fill(username)
    password_field.fill(password)

    submit = None
    submit_selectors = ["button[type='submit']", "input[type='submit']"]
    login_role_button = page.get_by_role("button", name=re.compile(r"^ورود$|^login$", re.I)).first
    for _ in range(24):
        submit = _visible_enabled_first(password_form, submit_selectors)
        if submit is None:
            submit = _visible_enabled_first(page, submit_selectors)
        if (
            submit is None
            and login_role_button.count()
            and login_role_button.is_visible()
            and login_role_button.is_enabled()
        ):
            submit = login_role_button
        if submit is not None:
            break
        time.sleep(0.4)
    if submit is None:
        # Emit only structural, non-secret diagnostics. Never include entered values,
        # cookies, query parameters, or full page text in Actions logs.
        diagnostic = page.evaluate(
            """() => {
              const visible = el => Boolean(el && el.offsetParent !== null);
              const short = value => String(value || '').trim().replace(/\\s+/g, ' ').slice(0, 64);
              const validity = el => {
                if (!el.validity) return null;
                return {
                  valid: el.validity.valid,
                  valueMissing: el.validity.valueMissing,
                  typeMismatch: el.validity.typeMismatch,
                  patternMismatch: el.validity.patternMismatch,
                  tooShort: el.validity.tooShort,
                  tooLong: el.validity.tooLong
                };
              };
              const fields = Array.from(document.querySelectorAll('input, textarea, select'))
                .filter(visible).slice(0, 12).map(el => ({
                  tag: el.tagName.toLowerCase(),
                  type: short(el.type || ''),
                  name: short(el.name || ''),
                  id: short(el.id || ''),
                  placeholder: short(el.getAttribute('placeholder') || ''),
                  required: Boolean(el.required),
                  disabled: Boolean(el.disabled),
                  ariaDisabled: el.getAttribute('aria-disabled'),
                  valueLength: 'value' in el ? String(el.value || '').length : null,
                  validity: validity(el)
                }));
              const buttons = Array.from(document.querySelectorAll('button, input[type=submit]'))
                .filter(visible).slice(0, 12).map(el => ({
                  tag: el.tagName.toLowerCase(),
                  type: short(el.type || ''),
                  text: short(el.innerText || el.value || el.getAttribute('aria-label') || ''),
                  disabled: Boolean(el.disabled),
                  ariaDisabled: el.getAttribute('aria-disabled')
                }));
              const body = String((document.body && document.body.innerText) || '');
              const alerts = Array.from(document.querySelectorAll('[role=alert], [aria-live], .error, .invalid-feedback'))
                .filter(visible).slice(0, 6).map(el => {
                  const text = String(el.innerText || '');
                  return {
                    length: text.length,
                    phone: /شماره|موبایل|تلفن|phone|mobile/i.test(text),
                    password: /رمز|گذرواژه|password/i.test(text),
                    otp: /کد.?تایید|کد.?تأیید|رمز یکبار مصرف|otp/i.test(text),
                    captcha: /captcha|تایید هویت/i.test(text),
                    required: /الزامی|وارد کنید|required/i.test(text),
                    invalid: /نامعتبر|معتبر نیست|صحیح نیست|invalid/i.test(text)
                  };
                });
              return {
                path: location.pathname,
                title: short(document.title),
                forms: Array.from(document.forms).slice(0, 4).map(form => ({
                  method: short(form.method || ''),
                  actionPath: (() => { try { return new URL(form.action, location.href).pathname; } catch { return ''; } })()
                })),
                fields,
                buttons,
                alerts,
                pageFlags: {
                  otp: /کد.?تایید|کد.?تأیید|رمز یکبار مصرف|one.?time.?password/i.test(body),
                  captcha: /captcha|verify you are human|تایید هویت/i.test(body),
                  phoneVerification: /شماره.?موبایل|شماره.?تلفن|تایید شماره|تأیید شماره/i.test(body),
                  terms: /قوانین|شرایط استفاده|حریم خصوصی/i.test(body),
                  validationMessage: /الزامی|وارد کنید|معتبر نیست|صحیح نیست/i.test(body)
                }
              };
            }"""
        )
        print(
            "FILO_LOGIN_DISABLED_FORM_DIAGNOSTIC "
            + json.dumps(diagnostic, ensure_ascii=False, sort_keys=True)[:5000]
        )
        raise FiloUploadError("filo_login_submit_stayed_disabled")

    login_response = None
    try:
        with page.expect_response(
            lambda response: (
                urlparse(response.url).hostname == "ifilo.net"
                and urlparse(response.url).path == "/api/v1/users/login"
                and response.request.method == "POST"
            ),
            timeout=15_000,
        ) as response_info:
            submit.click()
        login_response = response_info.value
    except PlaywrightTimeoutError:
        # Some Filo front-end revisions do not expose the response to the page waiter;
        # the protected upload route below remains the authority for login success.
        pass

    if login_response is not None:
        payload = _response_payload(login_response)
        success_keys = ("success", "status", "s")
        success_present = any(key in payload for key in success_keys)
        success_value = payload.get("s", payload.get("success", payload.get("status")))
        rejected = login_response.status >= 400 or (
            success_present and not _success_flag(success_value)
        )
        if rejected:
            diagnostic = _classify_filo_login_rejection(
                payload, int(login_response.status)
            )
            print(
                "FILO_LOGIN_API_DIAGNOSTIC "
                + json.dumps({
                    "http_status": int(login_response.status),
                    "response_keys": sorted(str(key) for key in payload.keys())[:20],
                    "success_flag_present": success_present,
                    "success_flag": _success_flag(success_value) if success_present else None,
                    "status_code_hint": diagnostic["status_code_hint"],
                    "login_fail_count": diagnostic["login_fail_count"],
                    "message_category": diagnostic["message_category"],
                    "message_fields": {
                        "m": _safe_filo_value_diagnostic(payload.get("m")),
                        "e": _safe_filo_value_diagnostic(payload.get("e")),
                    },
                    "status_field_type": type(payload.get("s")).__name__,
                    "status_field": _safe_filo_value_diagnostic(payload.get("s")),
                    "error_code_field_type": type(payload.get("code")).__name__,
                    "error_code_field": _safe_filo_value_diagnostic(payload.get("code")),
                }, ensure_ascii=False, sort_keys=True)
            )
            raise FiloUploadError(
                "filo_login_" + diagnostic["message_category"]
            )

    time.sleep(1.5)
    body = page.locator("body").inner_text(timeout=5_000)
    if re.search(r"کد تایید|کد تأیید|رمز یکبار مصرف|captcha|verify you are human|تایید هویت", body, re.I):
        raise FiloUploadError("filo_login_challenge_required")

    upload_response = page.goto(FILO_ORIGIN + FILO_UPLOAD_PATH,
                                wait_until="domcontentloaded", timeout=30_000)
    if upload_response is not None and upload_response.status >= 400:
        raise FiloUploadError("filo_upload_route_access_denied")
    if urlparse(page.url).path.startswith("/login"):
        raise FiloUploadError("filo_login_not_confirmed")

    evidence = page.evaluate(
        """() => ({
          path: location.pathname,
          body: (document.body && document.body.innerText || '').replace(/\\s+/g, ' ').slice(0, 1600),
          logout: Array.from(document.querySelectorAll('a')).some(a =>
            /خروج|logout|sign.?out/i.test((a.innerText || '') + ' ' + (a.getAttribute('href') || ''))),
          password: Array.from(document.querySelectorAll('input[type="password"]')).some(x => x.offsetParent !== null)
        })"""
    )
    if (
        not str(evidence.get("path") or "").startswith("/upload")
        or evidence.get("password")
        or re.search(r"اول باید به حساب کاربریت ورود کنی|ورود به فیلو|ورود به حساب", evidence.get("body", ""), re.I)
    ):
        raise FiloUploadError("filo_login_not_confirmed")


def verify_filo_login(*, env: Mapping[str, str] | None = None) -> dict:
    """Verify the account can access Filo's upload page without uploading anything."""
    source = env if env is not None else os.environ
    username = str(source.get("FILO_USER", "")).strip()
    password = str(source.get("FILO_PASS", "")).strip()
    if not username or not password:
        raise FiloUploadError("filo_credentials_missing")

    from playwright.sync_api import sync_playwright

    browser = None
    context = None
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(**_browser_launch_options(source))
            context = browser.new_context(
                locale="fa-IR",
                viewport={"width": 1365, "height": 1000},
            )
            page = context.new_page()
            page.set_default_timeout(15_000)
            _login(page, username, password)
            upload_route_available = urlparse(page.url).path.startswith("/upload")
            # Read the upload form's checkbox metadata only. This diagnostic never
            # selects a file, changes a setting, or submits a video.
            page.goto(FILO_ORIGIN + FILO_UPLOAD_PATH,
                      wait_until="domcontentloaded", timeout=30_000)
            time.sleep(0.8)
            checkboxes = page.locator("input[type='checkbox']").evaluate_all(
                """nodes => nodes.map((el, index) => {
                  const labels = Array.from(el.labels || []);
                  const ownLabel = el.closest('label');
                  if (ownLabel && !labels.includes(ownLabel)) labels.push(ownLabel);
                  const labelTexts = labels.map(x =>
                    String(x.innerText || x.textContent || '').trim().replace(/\\s+/g, ' ')
                  ).filter(Boolean);
                  const parentTexts = [];
                  let parent = el.parentElement;
                  for (let depth = 0; parent && depth < 3; depth++, parent = parent.parentElement) {
                    const value = String(parent.innerText || parent.textContent || '')
                      .trim().replace(/\\s+/g, ' ');
                    if (value && value.length <= 240) parentTexts.push(value);
                  }
                  return {
                    index,
                    checked: Boolean(el.checked),
                    disabled: Boolean(el.disabled),
                    labelTexts,
                    ariaLabel: String(el.getAttribute('aria-label') || ''),
                    parentTexts
                  };
                })"""
            )
            return {
                "status": "login_verified",
                "upload_route_available": upload_route_available,
                "upload_form_checkboxes": checkboxes,
            }
    except FiloUploadError:
        raise
    except Exception as exc:
        raise FiloUploadError("filo_login_check_unexpected") from exc
    finally:
        if context is not None:
            try:
                context.clear_cookies()
            except Exception:
                pass
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass


def classify_existing_filo_video(
    expected_title: str,
    links: list[dict],
    *,
    expected_url: str = "",
) -> dict:
    """Classify an exact existing account-listing match without submitting anything."""
    wanted_title = _normalize_text(expected_title)
    safe_url = str(expected_url or "").split("?", 1)[0].rstrip("/")
    matches = []
    for item in links if isinstance(links, list) else []:
        if not isinstance(item, dict):
            continue
        href = str(item.get("href") or "").split("?", 1)[0].rstrip("/")
        text_value = " ".join(str(item.get("text") or "").split())
        card_text = " ".join(str(item.get("cardText") or "").split())
        if safe_url and href == safe_url:
            matches.append((item, text_value, card_text))
            continue
        normalized_text = _normalize_text(text_value)
        normalized_lines = {
            _normalize_text(line)
            for line in (card_text or text_value).splitlines()
            if _normalize_text(line)
        }
        # Exact title/line matches only. Substring overlap is too weak to prove
        # that a similarly named video belongs to this delivery.
        if wanted_title and (
            normalized_text == wanted_title or wanted_title in normalized_lines
        ):
            matches.append((item, text_value, card_text))

    # Never guess between duplicate titles or multiple similar entries.
    unique = {}
    for item, text_value, card_text in matches:
        href = str(item.get("href") or "").split("?", 1)[0].rstrip("/")
        if href:
            unique[href] = (item, text_value, card_text)
    if len(unique) != 1:
        return {
            "status": "not_found" if not unique else "ambiguous",
            "found": False,
            "match_count": len(unique),
            "public_url": "",
            "visibility": "unknown",
        }

    href, (item, text_value, card_text) = next(iter(unique.items()))
    status_text = card_text or text_value
    pending = any(marker in status_text for marker in FILO_PENDING_MARKERS)
    active = bool(re.search(r"(?:^|\s)فعال(?:\s|$)", status_text)) and not pending
    return {
        "status": "published" if active else (
            "submitted_pending_approval" if pending else "submitted_unconfirmed"
        ),
        "found": True,
        "match_count": 1,
        "public_url": href,
        "visibility": "public" if active else (
            "pending_review" if pending else "unknown"
        ),
        "title_match": True,
    }


def verify_existing_filo_videos(
    expectations: list[dict],
    *,
    env: Mapping[str, str] | None = None,
) -> list[dict]:
    """Read-only verify multiple account videos after one Filo login/session.

    Each expectation supplies expected_title and optional expected_url.
    One browser login loads the account listing once; all matching checks then
    operate on the same captured list. This prevents repeated login attempts for
    every pending video and never creates, edits or resubmits content.
    """
    if not isinstance(expectations, list):
        raise FiloUploadError("filo_verification_batch_invalid")

    source = env if env is not None else os.environ
    username = str(source.get("FILO_USER", "")).strip()
    password = str(source.get("FILO_PASS", "")).strip()
    if not username or not password:
        raise FiloUploadError("filo_credentials_missing")

    prepared: list[tuple[int, str, str]] = []
    results: list[dict | None] = [None] * len(expectations)
    for index, item in enumerate(expectations):
        item = item if isinstance(item, dict) else {}
        clean_title = normalize_brand_display_name(
            re.sub(r"\s+", " ", str(item.get("expected_title") or "").strip())
        )[:180]
        expected_url = str(item.get("expected_url") or "").split("?", 1)[0].rstrip("/")
        if not clean_title:
            results[index] = {
                "status": "not_found",
                "found": False,
                "match_count": 0,
                "public_url": "",
                "visibility": "unknown",
                "checked_at": datetime.now(timezone.utc).isoformat(),
                "account_listing_checked": False,
                "error_code": "filo_verification_title_missing",
            }
            continue
        prepared.append((index, clean_title, expected_url))

    if not prepared:
        return [item or {} for item in results]

    from playwright.sync_api import sync_playwright

    browser = None
    context = None
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(**_browser_launch_options(source))
            context = browser.new_context(
                locale="fa-IR",
                viewport={"width": 1365, "height": 1000},
            )
            page = context.new_page()
            page.set_default_timeout(15_000)
            _login(page, username, password)
            page.goto(
                FILO_ORIGIN + FILO_MY_VIDEOS_PATH,
                wait_until="domcontentloaded",
                timeout=30_000,
            )
            time.sleep(1.0)
            links = _safe_video_links(page)
            checked_at = datetime.now(timezone.utc).isoformat()
            for index, clean_title, expected_url in prepared:
                result = classify_existing_filo_video(
                    clean_title, links, expected_url=expected_url
                )
                result["checked_at"] = checked_at
                result["account_listing_checked"] = True
                results[index] = result
            return [item or {} for item in results]
    except FiloUploadError:
        raise
    except Exception as exc:
        raise FiloUploadError("filo_existing_video_verification_failed") from exc
    finally:
        if context is not None:
            try:
                context.clear_cookies()
            except Exception:
                pass
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass


def verify_existing_filo_video(
    expected_title: str,
    *,
    expected_url: str = "",
    env: Mapping[str, str] | None = None,
) -> dict:
    """Compatibility wrapper for callers verifying a single video."""
    return verify_existing_filo_videos(
        [{"expected_title": expected_title, "expected_url": expected_url}],
        env=env,
    )


def upload_filo_video(
    video_path: str | Path,
    title: str,
    description: str = "",
    *,
    env: Mapping[str, str] | None = None,
) -> dict:
    """Upload one Dayan MP4 to Filo and verify its resulting account status.

    A missing publish response after clicking the final button is treated as an
    unknown outcome. The caller must not automatically retry such a submission.
    """
    source = env if env is not None else os.environ
    username = str(source.get("FILO_USER", "")).strip()
    password = str(source.get("FILO_PASS", "")).strip()
    if not username or not password:
        raise FiloUploadError("filo_credentials_missing")
    path = Path(video_path)
    clean_title = normalize_brand_display_name(re.sub(r"\s+", " ", str(title or "").strip()))[:180]
    clean_description = normalize_brand_display_name(str(description or "").strip())[:1_800]
    if not path.is_file() or path.stat().st_size < 1_024 or path.suffix.lower() != ".mp4":
        raise FiloUploadError("filo_video_file_invalid")
    if not clean_title or len(clean_title) < 5:
        raise FiloUploadError("filo_video_title_invalid")

    # Keep validation-only calls and unit tests independent from the browser runtime.
    from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

    temporary_dir = tempfile.TemporaryDirectory(prefix="dayan-filo-")
    browser = None
    context = None
    submission_started = False
    stage = "cover_extraction"
    try:
        cover_path = _extract_cover(path, Path(temporary_dir.name))
        stage = "browser_launch"
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(**_browser_launch_options(source))
            context = browser.new_context(
                locale="fa-IR",
                viewport={"width": 1365, "height": 1000},
                accept_downloads=True,
            )
            page = context.new_page()
            page.set_default_timeout(15_000)
            observed_upload_responses = []
            stage = "login"
            page.on("response", lambda response: observed_upload_responses.append({
                "path": urlparse(response.url).path,
                "status": response.status,
                "method": response.request.method,
            }) if response.request.method != "GET" and
                 re.search(r"uploadFromFile", urlparse(response.url).path, re.I) else None)

            _login(page, username, password)

            stage = "existing_video_listing"
            # Snapshot existing posts before the attempt; never mistake an old video
            # with a similar title for the newly submitted item.
            page.goto(FILO_ORIGIN + FILO_MY_VIDEOS_PATH,
                      wait_until="domcontentloaded", timeout=30_000)
            time.sleep(1.0)
            existing_links = {item["href"] for item in _safe_video_links(page)}
            stage = "upload_form_navigation"
            page.goto(FILO_ORIGIN + FILO_UPLOAD_PATH,
                      wait_until="domcontentloaded", timeout=30_000)
            device_option = page.get_by_text(re.compile(r"از دستگاه.{0,8}ت")).first
            if device_option.count() and device_option.is_visible():
                device_option.click()
                time.sleep(0.6)

            video_input = page.locator("#fileInput").first
            if not video_input.count():
                video_input = page.locator("input[type='file'][accept*='video']").first
            if not video_input.count():
                try:
                    page.locator("input[type='file']").first.wait_for(state="attached", timeout=8_000)
                except PlaywrightTimeoutError:
                    pass
                video_input = page.locator("#fileInput").first
                if not video_input.count():
                    video_input = page.locator("input[type='file'][accept*='video']").first
            if not video_input.count():
                raise FiloUploadError("filo_video_file_input_missing")
            stage = "video_file_transfer"
            video_input.set_input_files(str(path))

            stage = "title_and_description"
            title_field = None
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline:
                title_field = _find_title_field(page)
                if title_field is not None:
                    break
                body = page.locator("body").inner_text(timeout=5_000)
                if re.search(r"خطا در بارگذاری|فایل بیش از حد مجاز|فرمت فایل نامعتبر|آپلود ناموفق", body):
                    raise FiloUploadError("filo_video_transfer_rejected")
                time.sleep(1.0)
            upload_responses = [
                item for item in observed_upload_responses
                if item["method"] == "POST" and re.search(r"uploadFromFile", item["path"], re.I)
            ]
            if any(item["status"] >= 400 for item in upload_responses):
                raise FiloUploadError("filo_video_transfer_rejected")
            if title_field is None:
                code = "filo_video_transfer_incomplete" if upload_responses else "filo_video_transfer_not_confirmed"
                raise FiloUploadError(code)

            title_field.fill(clean_title)
            description_field = _find_description_field(page)
            if description_field is not None and description_field.is_visible():
                description_field.fill(clean_description)

            # Filo's uploader requires the thumbnail to be uploaded and selected.
            stage = "thumbnail_upload"
            tile = page.locator("#uploadVideoThumb").first
            if not tile.count():
                raise FiloUploadError("filo_thumbnail_tile_missing")
            thumb_input = _visible_first(page, [
                "#uploadVideoThumb input[type='file']",
                "input[type='file']#dut",
                "input[type='file'][name='dut']",
                "#uploadVideoThumb input[accept*='image']",
                "input[type='file'][accept*='image']",
            ])
            if thumb_input is None:
                thumb_input = page.locator(
                    "#uploadVideoThumb input[type='file'], input[type='file']#dut, "
                    "input[type='file'][name='dut'], input[type='file'][accept*='image']"
                ).first
            if not thumb_input.count():
                raise FiloUploadError("filo_thumbnail_file_input_missing")
            try:
                with page.expect_response(
                    lambda response: response.request.method == "POST"
                    and re.search(r"upload(?:VideoThumb|EditorImageVideo)", urlparse(response.url).path, re.I),
                    timeout=60_000,
                ) as thumb_response_info:
                    thumb_input.set_input_files(str(cover_path))
                thumb_response = thumb_response_info.value
            except PlaywrightTimeoutError as exc:
                raise FiloUploadError("filo_thumbnail_upload_not_confirmed") from exc
            thumb_payload = _response_payload(thumb_response)
            if thumb_response.status >= 400 or (
                "s" in thumb_payload and not _success_flag(thumb_payload.get("s"))
            ):
                raise FiloUploadError("filo_thumbnail_upload_rejected")
            def _thumbnail_is_selected() -> bool:
                return bool(re.search(
                    r"\bselected\b", tile.get_attribute("class") or ""
                ))

            # Some Filo builds put a preview layer over the heading. Check current
            # state first, then use a forced, bounded click with a safe fallback.
            if not _thumbnail_is_selected():
                tile_heading = tile.locator("h3").first
                try:
                    if tile_heading.count() and tile_heading.is_visible():
                        tile_heading.click(timeout=5_000, force=True)
                    else:
                        tile.click(position={"x": 18, "y": 18}, timeout=5_000, force=True)
                except PlaywrightTimeoutError:
                    pass
                time.sleep(0.4)

            if not _thumbnail_is_selected():
                try:
                    tile.click(position={"x": 18, "y": 18}, timeout=5_000, force=True)
                except PlaywrightTimeoutError as exc:
                    raise FiloUploadError("filo_thumbnail_selection_timeout") from exc
                time.sleep(0.4)

            if not _thumbnail_is_selected():
                raise FiloUploadError("filo_thumbnail_not_selected")

            # Apply each requested checkbox independently. A missing or ambiguous
            # optional control is logged, but must not hold the independent publishing
            # queue; every identifiable checkbox is set and verified before submit.
            stage = "form_flag_validation"
            _apply_filo_form_flags_strict(page)

            stage = "publish_button_lookup"
            publish_button = _find_publish_button(page)
            if publish_button is None:
                raise FiloUploadError("filo_publish_button_not_found")

            # From this point onward, a lost response must never trigger an automatic
            # duplicate submission. Mark the boundary before the click, not after it.
            stage = "publish_submit"
            submission_started = True
            publish_response = None
            try:
                with page.expect_response(
                    lambda response: (
                        urlparse(response.url).hostname == "ifilo.net"
                        and urlparse(response.url).path == FILO_PUBLISH_PATH
                        and response.request.method == "POST"
                    ),
                    timeout=35_000,
                ) as publish_response_info:
                    publish_button.click()
                publish_response = publish_response_info.value
            except PlaywrightTimeoutError:
                return {
                    "status": "upload_result_unknown",
                    "error_code": "filo_publish_response_missing",
                    "submission_started": True,
                    "public_url": "",
                }

            payload = _response_payload(publish_response)
            success_keys = ("s", "success", "status")
            success_present = any(key in payload for key in success_keys)
            success_value = payload.get("s", payload.get("success", payload.get("status")))
            accepted = success_present and _success_flag(success_value)
            if publish_response.status >= 500:
                return {
                    "status": "upload_result_unknown",
                    "error_code": "filo_publish_server_error_after_submit",
                    "http_status": publish_response.status,
                    "submission_started": True,
                    "public_url": "",
                }
            if publish_response.status in {401, 403, 408, 425, 429}:
                return {
                    "status": "retry",
                    "error_code": f"filo_publish_http_{publish_response.status}",
                    "http_status": publish_response.status,
                    "submission_started": True,
                    "public_url": "",
                }
            if publish_response.status >= 400 or (success_present and not accepted):
                safe_status = re.sub(
                    r"[^a-zA-Z0-9_.-]",
                    "",
                    str(success_value or ""),
                )[:32] or None
                print(
                    "FILO_PUBLISH_API_DIAGNOSTIC "
                    + json.dumps({
                        "http_status": int(publish_response.status),
                        "response_keys": sorted(str(key) for key in payload.keys())[:20],
                        "success_flag_present": success_present,
                        "success_flag_accepted": accepted,
                        "success_value_type": type(success_value).__name__,
                        "safe_status_hint": safe_status,
                    }, ensure_ascii=False, sort_keys=True)
                )
                return {
                    "status": "rejected_by_filo",
                    "error_code": "filo_publish_not_accepted",
                    "http_status": publish_response.status,
                    "success_flag_present": success_present,
                    "success_flag_accepted": accepted,
                    "submission_started": True,
                    "public_url": "",
                }

            if not success_present:
                # A 2xx response without a recognized flag is not proof of rejection.
                # Continue with the read-only account listing check; never resubmit here.
                print(
                    "FILO_PUBLISH_API_DIAGNOSTIC "
                    + json.dumps({
                        "http_status": int(publish_response.status),
                        "response_keys": sorted(str(key) for key in payload.keys())[:20],
                        "success_flag_present": False,
                        "success_flag_accepted": False,
                        "success_value_type": "missing",
                        "decision": "verify_account_listing_without_reupload",
                    }, ensure_ascii=False, sort_keys=True)
                )

            stage = "post_submit_verification"
            time.sleep(4.0)
            current_url = page.url.split("?", 1)[0]
            fresh_link = None
            if (
                urlparse(current_url).hostname in {"ifilo.net", "www.ifilo.net"}
                and re.match(r"^/(?:v|video)/", urlparse(current_url).path)
                and current_url not in existing_links
            ):
                fresh_link = {"href": current_url, "text": "", "cardText": ""}
            if fresh_link is None:
                page.goto(FILO_ORIGIN + FILO_MY_VIDEOS_PATH,
                          wait_until="domcontentloaded", timeout=30_000)
                time.sleep(2.0)
                links = [
                    item for item in _safe_video_links(page)
                    if item["href"] not in existing_links
                ]
                matches = [
                    item for item in links
                    if _title_matches(item.get("text", "") + " " + item.get("cardText", ""), clean_title)
                ]
                fresh_link = matches[0] if matches else (links[0] if len(links) == 1 else None)

            if fresh_link is None:
                return {
                    "status": "submitted_unconfirmed",
                    "error_code": "filo_publish_accepted_public_url_unconfirmed",
                    "http_status": publish_response.status,
                    "submission_started": True,
                    "public_url": "",
                }

            card_text = str(fresh_link.get("cardText") or fresh_link.get("text") or "")
            pending = any(marker in card_text for marker in FILO_PENDING_MARKERS)
            active = bool(re.search(r"(?:^|\s)فعال(?:\s|$)", card_text)) and not pending
            public_url = fresh_link["href"]
            return {
                "status": "published" if active else "submitted_pending_approval",
                "error_code": "",
                "http_status": publish_response.status,
                "submission_started": True,
                "public_url": public_url,
                "video_code": urlparse(public_url).path.rsplit("/", 1)[-1],
                "visibility": "public" if active else "pending_review",
            }
    except FiloUploadError:
        raise
    except Exception as exc:
        # Record only a coarse workflow stage and exception class. Never persist the
        # exception message, which could contain account data or temporary URLs.
        exception_type = re.sub(r"[^a-z0-9_]+", "_", type(exc).__name__.lower())[:40]
        if submission_started:
            code = f"filo_upload_unexpected_after_submit_{exception_type}"
        else:
            safe_stage = re.sub(r"[^a-z0-9_]+", "_", stage.lower())[:40]
            code = f"filo_upload_unexpected_{safe_stage}_{exception_type}"
        raise FiloUploadError(code, submission_started=submission_started) from exc
    finally:
        if context is not None:
            try:
                context.clear_cookies()
            except Exception:
                pass
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass
        temporary_dir.cleanup()
