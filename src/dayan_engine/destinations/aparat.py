#!/usr/bin/env python3
"""Best-effort Aparat uploader using the authenticated web session cookie.

Aparat does not publish a stable public upload API for this workflow. This module
uses the site's current web upload endpoints and keeps TLS verification enabled.
Because those endpoints are undocumented, the uploader must be treated as a
best-effort integration and tested with a non-public upload before public mode.
"""
from __future__ import annotations

import mimetypes
import os
import re
import json
import uuid
import time
from pathlib import Path
from typing import Mapping
from urllib.parse import urljoin, urlsplit

import requests
from dayan_engine.destinations.common import assert_public_content_allowed, normalize_brand_display_name

APARAT_ORIGIN = "https://www.aparat.com"
APARAT_UPLOAD_CONFIG_URL = f"{APARAT_ORIGIN}/api/fa/v1/video/upload/upload_config"
APARAT_UPLOAD_URL = f"{APARAT_ORIGIN}/api/fa/v1/video/upload/upload_url"
APARAT_MY_VIDEOS_URL = f"{APARAT_ORIGIN}/api/fa/v1/user/video/videos"


class AparatPrivacyUpdateError(RuntimeError):
    """A privacy-update HTTP failure with safe stage/status metadata."""

    def __init__(self, stage: str, status_code: int | None, provider_reason: str = ""):
        self.stage = stage
        self.status_code = status_code
        self.provider_reason = _safe_aparat_error_reason(provider_reason)
        super().__init__(f"Aparat {stage} request failed with HTTP {status_code or 'unknown'}")


class AparatUploadError(RuntimeError):
    """Upload failure carrying a conservative public-submission boundary."""

    def __init__(self, original: Exception, *, submission_started: bool):
        self.submission_started = bool(submission_started)
        response = getattr(original, "response", None)
        status = getattr(response, "status_code", None)
        self.code = (
            f"aparat_http_{int(status)}"
            if isinstance(original, requests.exceptions.HTTPError)
            and isinstance(status, int)
            else type(original).__name__[:80]
        )
        super().__init__(self.code)


def _safe_aparat_error_reason(value: object) -> str:
    """Extract a short provider reason while suppressing tokens, cookies and control chars."""
    if isinstance(value, dict):
        for key in ("description", "message", "error_description", "error", "detail", "code"):
            nested = value.get(key)
            if isinstance(nested, (str, int, float)) and str(nested).strip():
                value = nested
                break
        else:
            return ""
    raw = str(value or "").replace("\\n", " ").replace("\\r", " ").strip()
    raw = re.sub(r"(?i)AuthV1\\s*[=:]\\s*[^;\\s]+", "AuthV1=[redacted]", raw)
    raw = re.sub(r"(?i)(?:bearer\\s+)[A-Za-z0-9._~-]+", "Bearer [redacted]", raw)
    raw = re.sub(r"(?i)(token|cookie|authorization)\\s*[=:]\\s*[^,;\\s]+", r"\\1=[redacted]", raw)
    raw = re.sub(r"[\\x00-\\x1f\\x7f]+", " ", raw)
    return " ".join(raw.split())[:120]


def _aparat_http_error_reason(exc: requests.exceptions.HTTPError) -> str:
    response = getattr(exc, "response", None)
    if response is None:
        return ""
    try:
        payload = response.json()
        if isinstance(payload, dict):
            return _safe_aparat_error_reason(payload)
    except (ValueError, TypeError, AttributeError):
        pass
    return ""


USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)
PENDING_APARAT_STATUSES = {"pending", "pending_credentials", "retry"}


def _env(env: Mapping[str, str] | None) -> Mapping[str, str]:
    return env if env is not None else os.environ


def _cookie_header(env: Mapping[str, str] | None = None) -> str:
    value = str(_env(env).get("APARAT_COOKIE_HEADER", "")).strip()
    if "\r" in value or "\n" in value:
        raise ValueError("APARAT_COOKIE_HEADER must be a single-line cookie header")

    # Accept either a complete Cookie header or a bare JWT copied from the
    # AuthV1 cookie value. Normalize only a single, JWT-shaped token; never log it.
    if (
        value
        and "AuthV1=" not in value
        and value.count(".") == 2
        and ";" not in value
        and "=" not in value
        and not any(char.isspace() for char in value)
    ):
        value = f"AuthV1={value}"
    return value


def aparat_credentials_available(env: Mapping[str, str] | None = None) -> bool:
    """Check only for the session cookie; never log or expose its value."""
    try:
        cookies = _cookie_header(env)
    except ValueError:
        return False
    return bool(cookies and "AuthV1=" in cookies)


def _site_session(cookie_header: str) -> requests.Session:
    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "fa-IR,fa;q=0.9,en;q=0.7",
            "Referer": f"{APARAT_ORIGIN}/uploadvideo",
            "Origin": APARAT_ORIGIN,
            "Content-Type": "application/json; charset=utf-8",
            "X-Requested-With": "XMLHttpRequest",
            "isNext": "true",
            "jsonType": "simple",
            "domain": "aparat",
            "currentUrl": f"{APARAT_ORIGIN}/uploadvideo",
            "Cookie": cookie_header,
        }
    )
    return session


def _read_json(response, *, operation: str) -> dict:
    response.raise_for_status()
    try:
        payload = response.json()
    except (ValueError, TypeError) as exc:
        raise RuntimeError(f"Aparat returned invalid JSON during {operation}") from exc
    if not isinstance(payload, dict):
        raise RuntimeError(f"Aparat returned an unexpected response during {operation}")
    if payload.get("success") is False or str(payload.get("status", "")).lower() in {
        "error", "failed", "fail"
    }:
        raise RuntimeError(f"Aparat rejected the request during {operation}")
    if payload.get("error"):
        raise RuntimeError(f"Aparat reported an upload error during {operation}")
    return payload


def _approved_upload_server(value: object) -> str:
    server = str(value or "").strip().rstrip("/")
    parts = urlsplit(server)
    hostname = (parts.hostname or "").lower()
    if (
        parts.scheme != "https"
        or not hostname
        or not (hostname == "aparat.com" or hostname.endswith(".aparat.com"))
        or parts.username
        or parts.password
    ):
        raise RuntimeError("Aparat returned an untrusted upload server URL")
    return server


def _upload_attributes(payload: dict) -> dict:
    data = payload.get("data")
    if isinstance(data, list):
        data = data[0] if data else {}
    if not isinstance(data, dict):
        data = {}
    attributes = data.get("attributes")
    if not isinstance(attributes, dict):
        attributes = {}
    return attributes | data


def _find_video_hash(value: object) -> str:
    """Extract an Aparat video hash from the API response without guessing a user ID."""
    preferred = {"videohash", "video_hash", "hash", "videoid", "video_id", "uid"}
    if isinstance(value, dict):
        for key, child in value.items():
            if str(key).replace("-", "").lower() in preferred and isinstance(child, (str, int)):
                candidate = str(child).strip()
                if candidate and candidate.replace("_", "").replace("-", "").isalnum():
                    return candidate
        for child in value.values():
            found = _find_video_hash(child)
            if found:
                return found
    elif isinstance(value, list):
        for child in value:
            found = _find_video_hash(child)
            if found:
                return found
    return ""


def _find_video_record_id(value: object) -> str:
    """Extract the Aparat database record ID, which is distinct from its public UID."""
    if isinstance(value, dict):
        data = value.get("data")
        if isinstance(data, dict):
            candidate = data.get("id")
            if isinstance(candidate, (str, int)) and str(candidate).strip():
                return str(candidate).strip()
            nested = data.get("data")
            if isinstance(nested, dict):
                candidate = nested.get("id")
                if isinstance(candidate, (str, int)) and str(candidate).strip():
                    return str(candidate).strip()
    return ""


def _aparat_video_records(payload: object) -> list[dict]:
    """Extract video records from current and legacy Aparat account-list response shapes."""
    if not isinstance(payload, dict):
        return []

    records = []
    top_included = payload.get("included")
    if isinstance(top_included, list):
        records.extend(item for item in top_included if isinstance(item, dict))

    data = payload.get("data")
    sections = data if isinstance(data, list) else ([data] if isinstance(data, dict) else [])
    for section in sections:
        if not isinstance(section, dict):
            continue
        attributes = section.get("attributes")
        if isinstance(attributes, dict) and (attributes.get("uid") or attributes.get("title")):
            records.append(section)
            continue

        dashboard = section.get("videoDashboard")
        if isinstance(dashboard, dict):
            video_items = dashboard.get("data")
            if isinstance(video_items, list):
                records.extend(item for item in video_items if isinstance(item, dict))

        nested_included = section.get("included")
        if isinstance(nested_included, list):
            records.extend(item for item in nested_included if isinstance(item, dict))

        nested_data = section.get("data")
        if isinstance(nested_data, list):
            records.extend(item for item in nested_data if isinstance(item, dict))

    if isinstance(data, list) and not records:
        records.extend(item for item in data if isinstance(item, dict))

    unique = []
    seen = set()
    for item in records:
        attrs = item.get("attributes")
        attrs = attrs if isinstance(attrs, dict) else item
        record_id = str(item.get("id") or attrs.get("id") or "").strip()
        video_uid = str(attrs.get("uid") or attrs.get("videohash") or "").strip()
        key = (record_id, video_uid)
        if key == ("", "") or key in seen:
            continue
        if not (attrs.get("title") or item.get("title")):
            continue
        seen.add(key)
        unique.append(item)
    return unique


def find_uploaded_aparat_video(
    title: str,
    *,
    video_id: str | int | None = None,
    session=None,
    env: Mapping[str, str] | None = None,
) -> dict:
    """Find an uploaded video in the authenticated account by exact title.

    Current Aparat dashboard responses put actual videos under
    data[].videoDashboard.data. Older responses used top-level included.
    """
    source = _env(env)
    cookies = _cookie_header(source)
    if "AuthV1=" not in cookies:
        raise RuntimeError("Aparat session is not configured; AuthV1 cookie is missing")

    site = session or _site_session(cookies)
    if session is not None:
        site.headers.setdefault("Cookie", cookies)
        site.headers.setdefault("User-Agent", USER_AGENT)
        site.headers.setdefault("Origin", APARAT_ORIGIN)
        site.headers.setdefault("Referer", f"{APARAT_ORIGIN}/uploadvideo")
        site.headers.setdefault("Content-Type", "application/json; charset=utf-8")

    payload = _read_json(
        site.get(APARAT_MY_VIDEOS_URL, timeout=(10, 30)),
        operation="my videos lookup",
    )
    records = _aparat_video_records(payload)
    wanted_id = str(video_id or "").strip()
    wanted_title = " ".join(str(title or "").split()).casefold()
    id_match = None
    title_matches = []
    for item in records:
        attrs = item.get("attributes")
        attrs = attrs if isinstance(attrs, dict) else item
        current_id = str(item.get("id") or attrs.get("id") or "").strip()
        current_title = " ".join(
            str(attrs.get("title") or item.get("title") or "").split()
        ).casefold()
        if wanted_title and current_title == wanted_title:
            title_matches.append(item)
        if wanted_id and current_id == wanted_id:
            id_match = item

    matched = None
    if id_match is not None:
        attrs = id_match.get("attributes")
        attrs = attrs if isinstance(attrs, dict) else id_match
        current_title = " ".join(
            str(attrs.get("title") or id_match.get("title") or "").split()
        ).casefold()
        if not wanted_title or current_title == wanted_title:
            matched = id_match
    if matched is None and title_matches:
        matched = title_matches[0]

    if not isinstance(matched, dict):
        return {
            "video_id": "",
            "video_hash": "",
            "url": "",
            "title": "",
            "found": False,
        }

    attrs = matched.get("attributes")
    attrs = attrs if isinstance(attrs, dict) else matched
    found_id = str(matched.get("id") or attrs.get("id") or "").strip()
    found_title = " ".join(str(attrs.get("title") or matched.get("title") or "").split())
    video_hash = _find_video_hash(attrs) or _find_video_hash(matched)
    url = f"{APARAT_ORIGIN}/v/{video_hash}" if video_hash else ""
    return {
        "video_id": found_id,
        "video_hash": video_hash,
        "url": url,
        "title": found_title,
        "found": bool(video_hash and found_title.casefold() == wanted_title),
    }


def verify_uploaded_aparat_video(
    video_hash: str,
    expected_title: str,
    *,
    session=None,
    env: Mapping[str, str] | None = None,
) -> dict:
    """Verify that a hash resolves to the exact uploaded title and a completed, public record."""
    safe_hash = str(video_hash or "").strip()
    if not safe_hash or not safe_hash.replace("-", "").replace("_", "").isalnum():
        return {"verified": False, "reason": "invalid_video_hash"}

    cookies = _cookie_header(env)
    if "AuthV1=" not in cookies:
        raise RuntimeError("Aparat session is not configured; AuthV1 cookie is missing")

    site = session or _site_session(cookies)
    if session is not None:
        site.headers.setdefault("Cookie", cookies)
        site.headers.setdefault("User-Agent", USER_AGENT)
        site.headers.setdefault("Origin", APARAT_ORIGIN)
        site.headers.setdefault("Referer", f"{APARAT_ORIGIN}/uploadvideo")
        site.headers.setdefault("Content-Type", "application/json; charset=utf-8")

    payload = _read_json(
        site.get(
            f"{APARAT_ORIGIN}/api/fa/v1/video/video/show/videohash/{safe_hash}",
            params={"pr": "1", "mf": "1"},
            timeout=(10, 30),
        ),
        operation="uploaded video verification",
    )
    data = payload.get("data")
    record = data[0] if isinstance(data, list) and data else data
    if not isinstance(record, dict):
        return {"verified": False, "reason": "video_record_missing"}

    attrs = record.get("attributes")
    attrs = attrs if isinstance(attrs, dict) else record
    actual_title = " ".join(str(attrs.get("title") or "").split())
    wanted_title = " ".join(str(expected_title or "").split())
    process = str(attrs.get("process") or record.get("process") or "").strip().lower()
    # Current Aparat video details expose privacy through video_pass:
    # an empty value means the video is shared; a non-empty value means
    # sharing is disabled (the edit API uses the same convention).
    # Older response shapes may instead expose isHidden.
    video_pass_value = attrs.get("video_pass", record.get("video_pass"))
    if isinstance(video_pass_value, str):
        is_hidden = bool(video_pass_value.strip())
        visibility_known = True
    elif video_pass_value is not None:
        is_hidden = bool(video_pass_value)
        visibility_known = True
    else:
        hidden_value = attrs.get("isHidden", record.get("isHidden"))
        if isinstance(hidden_value, str):
            is_hidden = hidden_value.strip().lower() in {"1", "true", "yes"}
            visibility_known = hidden_value.strip().lower() in {
                "0", "1", "true", "false", "yes", "no"
            }
        elif hidden_value is not None:
            is_hidden = bool(hidden_value)
            visibility_known = True
        else:
            is_hidden = False
            visibility_known = False

    title_matches = bool(wanted_title) and actual_title.casefold() == wanted_title.casefold()
    verified = title_matches and process == "done" and visibility_known and not is_hidden
    return {
        "verified": verified,
        "reason": "" if verified else "title_or_public_processing_check_failed",
        "title": actual_title,
        "process": process,
        "is_hidden": is_hidden if visibility_known else None,
        "video_id": str(record.get("id") or attrs.get("id") or ""),
    }



def verify_uploaded_aparat_video_with_retries(
    video_hash: str,
    expected_title: str,
    *,
    session=None,
    env: Mapping[str, str] | None = None,
    max_attempts: int = 4,
    retry_delay_seconds: float = 5,
) -> dict:
    """Recheck a just-uploaded record while Aparat finishes processing it.

    This is read-only: it never submits another upload. A mismatched title or a
    record explicitly marked hidden is terminal; only incomplete processing or
    missing visibility metadata is retried.
    """
    attempts = max(1, min(int(max_attempts), 8))
    delay = max(0.0, float(retry_delay_seconds))
    last_result: dict = {}
    wanted_title = " ".join(str(expected_title or "").split()).casefold()

    for attempt in range(attempts):
        last_result = verify_uploaded_aparat_video(
            video_hash, expected_title, session=session, env=env
        )
        if last_result.get("verified"):
            return last_result

        actual_title = " ".join(str(last_result.get("title") or "").split()).casefold()
        if actual_title != wanted_title or last_result.get("is_hidden") is True:
            return last_result

        processing_complete = str(last_result.get("process") or "").strip().lower() == "done"
        visibility_known = last_result.get("is_hidden") is not None
        if processing_complete and visibility_known:
            return last_result
        if attempt + 1 < attempts and delay:
            time.sleep(delay)

    return last_result

def delete_aparat_video(
    video_hash: str,
    *,
    session=None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Permanently delete a tracked Aparat video using its account-provided delete URL.

    Aparat's current web interface does not expose a documented public delete API.
    This best-effort route only follows a delete_url returned for this exact video
    in the authenticated account listing; it never guesses a destructive endpoint.
    """
    safe_hash = str(video_hash or "").strip()
    if not safe_hash or not safe_hash.replace("-", "").replace("_", "").isalnum():
        raise ValueError("invalid Aparat video hash")
    cookies = _cookie_header(env)
    if "AuthV1=" not in cookies:
        raise RuntimeError("Aparat session is not configured; AuthV1 cookie is missing")

    site = session or _site_session(cookies)
    if session is not None:
        site.headers.setdefault("Cookie", cookies)
        site.headers.setdefault("User-Agent", USER_AGENT)
        site.headers.setdefault("Origin", APARAT_ORIGIN)
        site.headers.setdefault("Referer", f"{APARAT_ORIGIN}/uploadvideo")
        site.headers.setdefault("Content-Type", "application/json; charset=utf-8")

    payload = _read_json(
        site.get(APARAT_MY_VIDEOS_URL, timeout=(10, 30)),
        operation="my videos lookup for deletion",
    )
    included = _aparat_video_records(payload)

    delete_url = ""
    found_exact_video = False
    for item in included:
        if not isinstance(item, dict):
            continue
        attrs = item.get("attributes")
        attrs = attrs if isinstance(attrs, dict) else {}
        current_hash = _find_video_hash(attrs) or _find_video_hash(item)
        if current_hash != safe_hash:
            continue
        found_exact_video = True
        # Intentionally do not use share_delete_url: that can remove a share or
        # association rather than delete the actual video.
        delete_url = str(attrs.get("delete_url") or item.get("delete_url") or "").strip()
        break

    if not found_exact_video:
        raise RuntimeError("Aparat video was not found in the authenticated account listing")
    if not delete_url:
        raise RuntimeError("Aparat did not provide a permanent delete URL for this video")

    absolute_url = urljoin(f"{APARAT_ORIGIN}/", delete_url)
    parts = urlsplit(absolute_url)
    hostname = (parts.hostname or "").lower()
    if (
        parts.scheme != "https"
        or not hostname
        or not (hostname == "aparat.com" or hostname.endswith(".aparat.com"))
        or parts.username
        or parts.password
    ):
        raise RuntimeError("Aparat returned an untrusted delete URL")

    try:
        response = site.get(absolute_url, timeout=(10, 30))
        response.raise_for_status()
    except requests.exceptions.HTTPError as exc:
        status_code = getattr(getattr(exc, "response", None), "status_code", None)
        raise AparatPrivacyUpdateError("video_delete", status_code, _aparat_http_error_reason(exc)) from exc

    try:
        result = response.json()
    except (ValueError, TypeError, AttributeError):
        result = {}
    if isinstance(result, dict):
        if result.get("success") is False or str(result.get("status", "")).lower() in {"error", "failed", "fail"}:
            raise RuntimeError("Aparat rejected the permanent delete request")
        data = result.get("data")
        attributes = data.get("attributes") if isinstance(data, dict) else None
        operation_type = str(attributes.get("type") or "").lower() if isinstance(attributes, dict) else ""
        if operation_type and operation_type not in {"success", "deleted", "ok"}:
            raise RuntimeError("Aparat did not confirm permanent deletion")
    return "deleted"


def _upload_aparat_video_impl(
    video_path: str | Path,
    title: str,
    *,
    description: str | None = None,
    tags: list[str] | None = None,
    session=None,
    env: Mapping[str, str] | None = None,
    _submission_boundary: dict | None = None,
) -> dict:
    """Upload one MP4 to Aparat through its current web uploader endpoints.

    APARAT_VIDEO_PASS=1 (default) requests a non-public upload for the first test.
    Set it to 0 only after the upload flow and metadata have been verified.
    """
    assert_public_content_allowed(title=title, description=description or '', tags=tags or [])
    source = _env(env)
    cookies = _cookie_header(source)
    if "AuthV1=" not in cookies:
        raise RuntimeError("Aparat session is not configured; AuthV1 cookie is missing")

    path = Path(video_path)
    if not path.is_file() or path.stat().st_size <= 0:
        raise RuntimeError("Aparat upload file does not exist or is empty")
    if path.suffix.lower() != ".mp4":
        raise ValueError("Aparat uploader accepts MP4 files only")

    video_pass = str(source.get("APARAT_VIDEO_PASS", "1")).strip()
    if video_pass not in {"0", "1"}:
        raise ValueError("APARAT_VIDEO_PASS must be 1 (non-public test) or 0 (publish)")
    try:
        category_id = str(int(source.get("APARAT_CATEGORY_ID", "5")))
    except (TypeError, ValueError):
        category_id = "5"

    name = normalize_brand_display_name(str(title or "پیشنهاد ویژه دایان").strip())[:100]
    raw_desc = str(
        description
        or (
            "ویدئوی معرفی محصول از مجموعه محتوای دایان.\n"
            "قیمت و موجودی ممکن است تغییر کند؛ پیش از خرید، اطلاعات روز محصول را بررسی کنید."
        )
    )
    desc = normalize_brand_display_name(raw_desc.strip())[:3000]
    if raw_desc.endswith("\n\n") and desc.endswith("@OfferChin"):
        desc += "\n\n"
    clean_tags = tags or ["دایان", "پیشنهاد ویژه", "محصول کاربردی", "خرید"]
    tags_string = "-".join(str(tag).strip().replace("-", " ") for tag in clean_tags if str(tag).strip())

    site = session or _site_session(cookies)
    if session is not None:
        # Test sessions may be injected; production sessions must carry the cookie securely.
        site.headers.setdefault("Cookie", cookies)
        site.headers.setdefault("User-Agent", USER_AGENT)
        site.headers.setdefault("Origin", APARAT_ORIGIN)
        site.headers.setdefault("Referer", f"{APARAT_ORIGIN}/uploadvideo")
        site.headers.setdefault("Content-Type", "application/json; charset=utf-8")

    config = _read_json(site.get(APARAT_UPLOAD_CONFIG_URL, timeout=(10, 30)), operation="upload config")
    config_data = config.get("data") if isinstance(config.get("data"), dict) else {}
    server = _approved_upload_server(config_data.get("server"))

    qquuid = str(uuid.uuid4())
    upload_info = _read_json(
        site.post(
            APARAT_UPLOAD_URL,
            json={"uploadIds": [qquuid], "upload_base_url": server, "upload_cnt": 1},
            timeout=(10, 30),
        ),
        operation="upload reservation",
    )
    attributes = _upload_attributes(upload_info)
    upload_id = str(attributes.get("uploadId") or attributes.get("upload_id") or "").strip()
    upload_token = str(attributes.get("token") or "").strip()
    if not upload_id or not upload_token:
        raise RuntimeError("Aparat upload reservation was missing required upload fields")

    # Do not forward authenticated-site cookies to the separate upload host.
    upload_session = requests.Session()
    upload_session.headers.update(
        {
            "User-Agent": USER_AGENT,
            "Accept": "*/*",
            "Referer": f"{APARAT_ORIGIN}/",
            "Origin": APARAT_ORIGIN,
            "X-Token": upload_token,
        }
    )

    file_size = path.stat().st_size
    chunk_size = 3_000_000
    total_parts = (file_size + chunk_size - 1) // chunk_size
    mime_type = mimetypes.guess_type(path.name)[0] or "video/mp4"
    with path.open("rb") as handle:
        part_index = 0
        byte_offset = 0
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            data = {
                "qqchunksize": len(chunk),
                "qqtotalfilesize": file_size,
                "qqtype": mime_type,
                "qquuid": qquuid,
                "qqfilename": path.name,
                "qqfilepath": path.name,
                "qqtotalparts": total_parts,
                "qqpartindex": part_index,
                "qqpartbyteoffset": byte_offset,
            }
            response = upload_session.post(
                urljoin(server + "/", "upload"),
                data=data,
                files={"qqfile": (path.name, chunk, mime_type)},
                timeout=(15, 180),
            )
            if response.status_code not in {200, 201}:
                response.raise_for_status()
                raise RuntimeError(f"Aparat rejected upload chunk {part_index + 1}")
            byte_offset += len(chunk)
            part_index += 1

    final_state = upload_session.get(urljoin(server + "/", f"file/{qquuid}"), timeout=(10, 30))
    if final_state.status_code >= 500:
        final_state.raise_for_status()
    completed = upload_session.post(
        urljoin(server + "/", "chunksdone"),
        data={
            "qquuid": qquuid,
            "qqfilename": path.name,
            "qqtotalfilesize": file_size,
            "qqtotalparts": total_parts,
        },
        timeout=(10, 60),
    )
    completed.raise_for_status()

    metadata = {
        "uploadId": upload_id,
        "upload_base_url": server,
        "video": qquuid,
        "video_pass": video_pass,
        "watermark": "1",
        "category": category_id,
        "comment": "yes",
        "kids_friendly": True,
        "title": name,
        "descr": desc,
        "tags": tags_string,
        "new_playlist": "",
        "playlist_temp": "",
        "playlistid": "",
        "subtitle": "",
        "publish_date": "",
    }
    # Only the authenticated metadata request can create the public account
    # record. Upload-config, reservation and raw chunk failures are safe to retry.
    # Mark the boundary before issuing the request so a lost response is never
    # treated as proof that no video was created.
    if _submission_boundary is not None:
        _submission_boundary["started"] = True
    result = _read_json(
        site.post(
            f"{APARAT_ORIGIN}/api/fa/v1/video/upload/upload/uploadId/{upload_id}",
            json=metadata,
            timeout=(15, 60),
        ),
        operation="video metadata and publication",
    )
    # Do not trust a recursively extracted hash from the upload response: it may
    # belong to a nested user/profile object. Resolve the exact title in this account,
    # then verify the returned hash against Aparat's video-details endpoint.
    response_video_id = _find_video_record_id(result)
    video_id = ""
    video_hash = ""
    url = ""
    lookup_error = ""
    visibility = "non_public_test" if video_pass == "1" else "unknown"
    verification: dict = {}
    try:
        found = find_uploaded_aparat_video(
            name, video_id=response_video_id or None, session=site, env=source
        )
        if found.get("found") and found.get("title", "").casefold() == name.casefold():
            video_id = found.get("video_id", "")
            video_hash = found.get("video_hash", "")
            verification = verify_uploaded_aparat_video_with_retries(
                video_hash,
                name,
                session=site,
                env=source,
                max_attempts=8,
                retry_delay_seconds=8,
            )
            if verification.get("verified"):
                url = found.get("url", "")
                visibility = "public" if video_pass == "0" else "non_public_test"
            else:
                lookup_error = str(verification.get("reason") or "aparat_video_not_verified")
        else:
            lookup_error = "aparat_upload_not_found_in_account_listing"
    except Exception as exc:
        # Metadata submission may have succeeded. Never turn a lookup/verification
        # failure into an upload retry that could create a duplicate video.
        lookup_error = type(exc).__name__
    return {
        "video_id": video_id,
        "video_hash": video_hash,
        "url": url,
        "lookup_error": lookup_error,
        "visibility": visibility,
        "title": name,
        "verification": {
            key: verification.get(key)
            for key in ("verified", "reason", "process", "is_hidden", "video_id")
            if key in verification
        },
        "response": result,
    }



def upload_aparat_video(
    video_path: str | Path,
    title: str,
    *,
    description: str | None = None,
    tags: list[str] | None = None,
    session=None,
    env: Mapping[str, str] | None = None,
) -> dict:
    """Upload a video and expose whether the public metadata request began."""
    boundary = {"started": False}
    try:
        return _upload_aparat_video_impl(
            video_path,
            title,
            description=description,
            tags=tags,
            session=session,
            env=env,
            _submission_boundary=boundary,
        )
    except Exception as exc:
        # Keep the original exception text out of logs; expose only a safe code
        # and a boolean suitable for destination-specific recovery decisions.
        raise AparatUploadError(
            exc, submission_started=bool(boundary["started"])
        ) from exc


def set_aparat_video_private(
    video_hash: str,
    *,
    session=None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """Stop sharing a tracked Aparat video using the authenticated web edit endpoint.

    This web endpoint is undocumented. Treat it as best-effort; the caller records
    failures and retries later rather than claiming a privacy change succeeded.
    """
    safe_hash = str(video_hash or "").strip()
    if not safe_hash or not safe_hash.replace("-", "").replace("_", "").isalnum():
        raise ValueError("invalid Aparat video hash")
    cookies = _cookie_header(env)
    if "AuthV1=" not in cookies:
        raise RuntimeError("Aparat session is not configured; AuthV1 cookie is missing")

    site = session or _site_session(cookies)
    if session is not None:
        site.headers.setdefault("Cookie", cookies)
        site.headers.setdefault("User-Agent", USER_AGENT)
        site.headers.setdefault("Origin", APARAT_ORIGIN)
        site.headers.setdefault("Referer", f"{APARAT_ORIGIN}/uploadvideo")
        site.headers.setdefault("Content-Type", "application/json; charset=utf-8")
        site.headers.setdefault("isNext", "true")
        site.headers.setdefault("jsonType", "simple")
        site.headers.setdefault("domain", "aparat")
        site.headers.setdefault("currentUrl", f"{APARAT_ORIGIN}/uploadvideo")

    try:
        details_response = site.get(
            f"{APARAT_ORIGIN}/api/fa/v1/video/video/show/videohash/{safe_hash}",
            params={"pr": "1", "mf": "1"},
            timeout=(10, 30),
        )
        details = _read_json(details_response, operation="video details")
    except requests.exceptions.HTTPError as exc:
        status_code = getattr(getattr(exc, "response", None), "status_code", None)
        raise AparatPrivacyUpdateError("video_details", status_code, _aparat_http_error_reason(exc)) from exc
    data = details.get("data") if isinstance(details.get("data"), dict) else {}

    category = data.get("category") if isinstance(data.get("category"), dict) else {}
    category_id = category.get("id") or data.get("category_id") or 5
    playlist = data.get("playList") if isinstance(data.get("playList"), dict) else {}
    playlist_data = playlist.get("data") if isinstance(playlist.get("data"), dict) else {}
    tags = data.get("tags") if isinstance(data.get("tags"), list) else []
    video_id = data.get("id") or data.get("video_id")
    if not video_id:
        raise RuntimeError("Aparat video details did not include the internal video ID")

    edit_payload = {
        "title": str(data.get("title") or "پیشنهاد ویژه دایان"),
        "descr": str(data.get("description") or data.get("descr") or ""),
        "kids_friendly": bool(data.get("kids_friendly", True)),
        "new_playlist": None,
        "playlistid": playlist_data.get("id"),
        "publish_date": None,
        "video_id": video_id,
        # The web uploader's edit endpoint uses a truthy value to stop sharing the video.
        "video_pass": True,
        "comment": data.get("comment_enable", "yes"),
        "category": category_id,
        "tags": "-".join(str(tag).strip().replace("-", " ") for tag in tags if str(tag).strip()),
    }
    try:
        # Aparat's current web endpoint uses a raw JSON string body, not the
        # requests helper's json= argument. Match the established request shape.
        response = site.post(
            f"{APARAT_ORIGIN}/api/fa/v1/video/video/edit/videohash/{safe_hash}",
            data=json.dumps(edit_payload, ensure_ascii=False),
            timeout=(10, 45),
        )
        _read_json(response, operation="video privacy update")
    except requests.exceptions.HTTPError as exc:
        status_code = getattr(getattr(exc, "response", None), "status_code", None)
        raise AparatPrivacyUpdateError("video_edit", status_code, _aparat_http_error_reason(exc)) from exc
    return True
