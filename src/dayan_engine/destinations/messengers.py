"""Independent video delivery to the existing OfferChin Telegram and Bale channels.

These adapters are deliberately separate from OfferChin's own publisher. They
send the already-rendered Dayan MP4 and never change or disable OfferChin jobs.
"""
from __future__ import annotations

import html
import os
import re
import time
from pathlib import Path
from typing import Mapping

import requests

from dayan_engine.destinations.common import assert_public_content_allowed

TELEGRAM_API = "https://api.telegram.org"
BALE_API = "https://tapi.bale.ai"
MAX_VIDEO_BYTES = 48_000_000
REQUEST_TIMEOUT = (20, 240)


class MessengerDeliveryError(RuntimeError):
    """Provider error with a safe duplicate-prevention signal."""

    def __init__(self, code: str, *, submission_started: bool = False):
        self.code = re.sub(r"[^a-zA-Z0-9_.-]+", "_", str(code or "unknown"))[:100]
        self.submission_started = bool(submission_started)
        super().__init__(self.code)


def _environment(env: Mapping[str, str] | None) -> Mapping[str, str]:
    return env if env is not None else os.environ


def telegram_credentials_available(env: Mapping[str, str] | None = None) -> bool:
    source = _environment(env)
    return bool(
        str(source.get("OFFERCHIN_TELEGRAM_BOT_TOKEN", "")).strip()
        and str(source.get("OFFERCHIN_TELEGRAM_CHAT_ID", "@OfferChin")).strip()
    )


def bale_credentials_available(env: Mapping[str, str] | None = None) -> bool:
    source = _environment(env)
    return bool(
        str(source.get("BALE_BOT_TOKEN", "")).strip()
        and str(source.get("BALE_CHANNEL_ID", "")).strip()
    )


def _validate_video(video_path: str | Path, caption: str, caption_limit: int) -> Path:
    path = Path(video_path)
    if not path.is_file() or path.stat().st_size <= 0:
        raise MessengerDeliveryError("video_file_missing_or_empty")
    if path.stat().st_size > MAX_VIDEO_BYTES:
        raise MessengerDeliveryError("video_exceeds_safe_49_mib_upload_limit")
    if len(str(caption or "")) > caption_limit:
        raise MessengerDeliveryError("caption_exceeds_platform_limit")
    if path.suffix.lower() != ".mp4":
        raise MessengerDeliveryError("video_must_be_mp4")
    return path


def _bale_plain_caption(caption: str) -> str:
    """Convert the HTML purchase link to one visible URL and preserve caption spacing."""
    value = str(caption or "")

    def replace_anchor(match: re.Match) -> str:
        url = html.unescape(match.group(1).strip())
        label = html.unescape(re.sub(r"<[^>]+>", "", match.group(2))).strip()
        if url and label.casefold() == url.casefold():
            return url
        return f"{label}\n{url}" if url else label

    value = re.sub(
        r'<a\s+href=["\']([^"\']+)["\']\s*>(.*?)</a>',
        replace_anchor,
        value,
        flags=re.IGNORECASE | re.DOTALL,
    )
    value = re.sub(r"<[^>]+>", "", value)
    value = html.unescape(value)
    return value.lstrip("\n")



def _decode_api_response(response, provider: str) -> dict:
    try:
        response.raise_for_status()
    except requests.HTTPError:
        status = getattr(response, "status_code", None)
        code = f"{provider}_http_{status or 'error'}"
        # An explicit client-side rejection confirms that this request was not
        # accepted. A server error remains ambiguous and must not be re-sent.
        raise MessengerDeliveryError(
            code, submission_started=bool(status is None or status >= 500)
        ) from None
    try:
        payload = response.json()
    except (ValueError, TypeError):
        raise MessengerDeliveryError(
            f"{provider}_invalid_json", submission_started=True
        ) from None
    if not isinstance(payload, dict):
        raise MessengerDeliveryError(
            f"{provider}_unexpected_response", submission_started=True
        )
    if payload.get("ok") is not True:
        error_code = payload.get("error_code") or "request_rejected"
        raise MessengerDeliveryError(f"{provider}_{error_code}")
    result = payload.get("result")
    if not isinstance(result, dict):
        raise MessengerDeliveryError(
            f"{provider}_missing_result", submission_started=True
        )
    return result


def upload_telegram_video(
    video_path: str | Path,
    title: str,
    caption: str,
    *,
    session=None,
    env: Mapping[str, str] | None = None,
) -> dict:
    """Upload a Dayan MP4 to the existing public OfferChin Telegram channel."""
    assert_public_content_allowed(title=title, caption=caption)
    source = _environment(env)
    token = str(source.get("OFFERCHIN_TELEGRAM_BOT_TOKEN", "")).strip()
    chat_id = str(source.get("OFFERCHIN_TELEGRAM_CHAT_ID", "@OfferChin")).strip()
    if not token or not chat_id:
        raise MessengerDeliveryError("telegram_credentials_missing")
    path = _validate_video(video_path, caption, 1024)

    http = session or requests.Session()
    url = f"{TELEGRAM_API}/bot{token}/sendVideo"
    try:
        with path.open("rb") as handle:
            response = http.post(
                url,
                data={
                    "chat_id": chat_id,
                    "caption": str(caption),
                    "parse_mode": "HTML",
                    "supports_streaming": "true",
                },
                files={"video": (path.name, handle, "video/mp4")},
                timeout=REQUEST_TIMEOUT,
            )
    except requests.RequestException:
        raise MessengerDeliveryError(
            "telegram_network_failure_after_submission_started",
            submission_started=True,
        ) from None

    result = _decode_api_response(response, "telegram")
    message_id = result.get("message_id")
    if message_id is None:
        raise MessengerDeliveryError(
            "telegram_success_without_message_id", submission_started=True
        )

    public_name = chat_id.lstrip("@")
    public_url = (
        f"https://t.me/{public_name}/{message_id}"
        if re.fullmatch(r"[A-Za-z0-9_]{5,}", public_name)
        else ""
    )
    return {
        "message_id": str(message_id),
        "url": public_url,
        "visibility": "public",
        "status": "uploaded",
    }


def upload_bale_video(
    video_path: str | Path,
    title: str,
    caption: str,
    *,
    session=None,
    env: Mapping[str, str] | None = None,
) -> dict:
    """Upload a Dayan MP4 to the existing OfferChin Bale channel."""
    assert_public_content_allowed(title=title, caption=caption)
    source = _environment(env)
    token = str(source.get("BALE_BOT_TOKEN", "")).strip()
    chat_id = str(source.get("BALE_CHANNEL_ID", "")).strip()
    if not token or not chat_id:
        raise MessengerDeliveryError("bale_credentials_missing")

    bale_caption = _bale_plain_caption(caption)
    path = _validate_video(video_path, bale_caption, 1024)
    http = session or requests.Session()
    url = f"{BALE_API}/bot{token}/sendVideo"
    try:
        with path.open("rb") as handle:
            response = http.post(
                url,
                data={"chat_id": chat_id, "caption": bale_caption},
                files={"video": (path.name, handle, "video/mp4")},
                timeout=REQUEST_TIMEOUT,
            )
    except requests.RequestException:
        raise MessengerDeliveryError(
            "bale_network_failure_after_submission_started",
            submission_started=True,
        ) from None

    result = _decode_api_response(response, "bale")
    message_id = result.get("message_id")
    if message_id is None:
        raise MessengerDeliveryError(
            "bale_success_without_message_id", submission_started=True
        )
    return {
        "message_id": str(message_id),
        "url": "",
        "visibility": "public",
        "status": "uploaded",
    }


def _rubika_chat_details(payload: dict) -> dict:
    current = payload
    for _ in range(3):
        if not isinstance(current, dict):
            return {}
        nested = current.get("chat")
        if isinstance(nested, dict):
            current = nested
            continue
        nested_channel = current.get("channel")
        if isinstance(nested_channel, dict):
            current = nested_channel
            continue
        return current
    return current if isinstance(current, dict) else {}


def _resolve_rubika_chat_id(
    token: str,
    username: str,
    *,
    session,
) -> str:
    expected = str(username or "").strip().removeprefix("@").strip().lower()
    if not expected:
        raise MessengerDeliveryError("rubika_channel_id_missing")
    for identifier in (f"@{expected}", expected):
        try:
            response = session.post(
                f"https://botapi.rubika.ir/v3/{token}/getChat",
                json={"chat_id": identifier},
                timeout=REQUEST_TIMEOUT,
            )
            payload = _decode_rubika_response(response, "rubika_get_chat")
        except (requests.RequestException, MessengerDeliveryError):
            # Username resolution is read-only. Its failure is not an ambiguous media upload.
            continue
        chat = _rubika_chat_details(payload)
        chat_type = str(chat.get("chat_type") or "").strip().lower()
        chat_username = str(chat.get("username") or "").strip().removeprefix("@").lower()
        chat_id = str(chat.get("chat_id") or payload.get("chat_id") or "").strip()
        if (
            chat_type == "channel"
            and chat_username == expected
            and chat_id
            and not chat_id.startswith("@")
        ):
            return chat_id
    raise MessengerDeliveryError("rubika_channel_id_unresolved")


def upload_rubika_video(
    video_path: str | Path,
    title: str,
    caption: str,
    *,
    session=None,
    env: Mapping[str, str] | None = None,
) -> dict:
    """Upload a Dayan MP4 to the OfferChin Rubika channel via Bot API v3."""
    assert_public_content_allowed(title=title, caption=caption)
    source = _environment(env)
    token = str(source.get("RUBIKA_BOT_TOKEN", "")).strip()
    chat_id = str(source.get("RUBIKA_CHANNEL_ID", "")).strip()
    username = str(source.get("RUBIKA_CHANNEL_USERNAME", "offerchin")).strip()
    if not token:
        raise MessengerDeliveryError("rubika_credentials_missing")

    path = _validate_video(video_path, caption, 3800)
    http = session or requests.Session()
    if not chat_id:
        chat_id = _resolve_rubika_chat_id(token, username, session=http)

    upload_info = _rubika_pre_send_post(
        http,
        f"https://botapi.rubika.ir/v3/{token}/requestSendFile",
        "rubika_request_send_file",
        json={"type": "Video"},
        timeout=REQUEST_TIMEOUT,
    )
    upload_url = str(upload_info.get("upload_url") or "").strip()
    if not upload_url.startswith("https://"):
        raise MessengerDeliveryError("rubika_upload_url_invalid")
    upload_payload = _rubika_pre_send_post(
        http,
        upload_url,
        "rubika_video_upload",
        file_path=path,
        timeout=REQUEST_TIMEOUT,
    )
    file_data = upload_payload.get("data") if isinstance(upload_payload.get("data"), dict) else upload_payload
    file_id = str(file_data.get("file_id") or "").strip()
    if not file_id:
        raise MessengerDeliveryError("rubika_video_file_id_missing", submission_started=False)

    try:
        send_response = http.post(
            f"https://botapi.rubika.ir/v3/{token}/sendFile",
            json={"chat_id": chat_id, "file_id": file_id, "text": str(caption or "")},
            timeout=REQUEST_TIMEOUT,
        )
    except requests.RequestException:
        # Never retry this call automatically: the server may have published
        # the video even when the client did not receive its receipt.
        raise MessengerDeliveryError(
            "rubika_send_video_network_failure_after_submission_started",
            submission_started=True,
        ) from None
    sent = _decode_rubika_response(
        send_response,
        "rubika_send_video",
        submission_started_on_error=True,
    )
    message_id = str(sent.get("message_id") or "").strip()
    if not message_id:
        raise MessengerDeliveryError("rubika_success_without_message_id", submission_started=True)
    return {
        "message_id": message_id,
        "url": str(source.get("RUBIKA_CHANNEL_URL") or "").strip(),
        "visibility": "public",
        "status": "uploaded",
    }


def _decode_rubika_response(
    response,
    provider: str,
    *,
    submission_started_on_error: bool = False,
) -> dict:
    try:
        response.raise_for_status()
    except requests.HTTPError:
        status = getattr(response, "status_code", None)
        raise MessengerDeliveryError(
            f"{provider}_http_{status or 'error'}",
            submission_started=bool(
                submission_started_on_error and (status is None or status >= 500)
            ),
        ) from None
    try:
        payload = response.json()
    except (ValueError, TypeError):
        raise MessengerDeliveryError(
            f"{provider}_invalid_json",
            submission_started=submission_started_on_error,
        ) from None
    if not isinstance(payload, dict):
        raise MessengerDeliveryError(
            f"{provider}_unexpected_response",
            submission_started=submission_started_on_error,
        )
    status = str(payload.get("status") or "").upper()
    if status not in {"OK", "SUCCESS"}:
        code = payload.get("error_code") or payload.get("code") or "request_rejected"
        raise MessengerDeliveryError(
            f"{provider}_{code}",
            submission_started=submission_started_on_error,
        )
    result = payload.get("data")
    if not isinstance(result, dict):
        result = payload.get("result")
    if not isinstance(result, dict):
        raise MessengerDeliveryError(
            f"{provider}_missing_result",
            submission_started=submission_started_on_error,
        )
    return result


# [DAYAN_RUBIKA_TEST:45638:21653] isolated destination-only diagnostic after safe status reporting
def _decode_rubika_upload_response(response) -> dict:
    """Decode the separate file-upload host response.

    Rubika's Bot API file-upload hand-off is distinct from its Bot API JSON
    envelope. Bot API v3 clients consume data.file_id from the upload host
    without requiring a top-level status field. Accept that exact receipt,
    but never accept a response without a file_id or one carrying failure.
    """
    try:
        response.raise_for_status()
    except requests.HTTPError:
        status_code = getattr(response, "status_code", None)
        raise MessengerDeliveryError(
            f"rubika_video_upload_http_{status_code or 'error'}",
            submission_started=False,
        ) from None

    try:
        payload = response.json()
    except (ValueError, TypeError):
        raise MessengerDeliveryError(
            "rubika_video_upload_invalid_json",
            submission_started=False,
        ) from None

    if not isinstance(payload, dict):
        raise MessengerDeliveryError(
            "rubika_video_upload_unexpected_response",
            submission_started=False,
        )

    status = str(payload.get("status") or "").strip().upper()
    if status and status not in {"OK", "SUCCESS"}:
        raw_code = payload.get("error_code") or payload.get("code")
        if raw_code:
            safe_code = re.sub(r"[^A-Za-z0-9_-]+", "_", str(raw_code)).strip("_")[:48]
            error_code = f"rubika_video_upload_{safe_code or 'request_rejected'}"
        else:
            # Keep only the enum-like status token; never persist response bodies,
            # headers, upload URLs, file IDs, or credentials.
            safe_status = re.sub(r"[^A-Za-z0-9_-]+", "_", status).strip("_").lower()[:32]
            error_code = f"rubika_video_upload_status_{safe_status or 'rejected'}"
        raise MessengerDeliveryError(error_code, submission_started=False)

    data = payload.get("data")
    if not isinstance(data, dict):
        data = payload.get("result")
    if not isinstance(data, dict) or not str(data.get("file_id") or "").strip():
        raise MessengerDeliveryError(
            "rubika_video_upload_file_id_missing",
            submission_started=False,
        )
    return data


def _decode_rubika_pre_send_response(response, provider: str) -> dict:
    if provider == "rubika_video_upload":
        return _decode_rubika_upload_response(response)
    return _decode_rubika_response(
        response, provider, submission_started_on_error=False
    )


def _rubika_upload_host_status(response) -> tuple[str, str]:
    """Return sanitized enum-like upload-host status and error code."""
    try:
        payload = response.json()
    except (ValueError, TypeError):
        return "", ""
    if not isinstance(payload, dict):
        return "", ""
    status = str(payload.get("status") or "").strip().upper()
    code = str(payload.get("error_code") or payload.get("code") or "").strip().upper()
    return status, code


def _rubika_pre_send_post(
    session,
    url: str,
    provider: str,
    *,
    file_path: Path | None = None,
    **kwargs,
) -> dict:
    """Retry transient failures only while the video is still unpublished."""
    attempts = 4
    retryable_http_statuses = {429, 500, 502, 503, 504}
    for attempt in range(attempts):
        try:
            if file_path is None:
                response = session.post(url, **kwargs)
            else:
                with file_path.open("rb") as handle:
                    upload_kwargs = dict(kwargs)
                    upload_kwargs["files"] = {
                        "file": (file_path.name, handle, "video/mp4")
                    }
                    response = session.post(url, **upload_kwargs)
        except requests.RequestException:
            if attempt + 1 >= attempts:
                raise MessengerDeliveryError(
                    f"{provider}_network_failure_before_publication",
                    submission_started=False,
                ) from None
            time.sleep(min(8, 2**attempt))
            continue

        status_code = getattr(response, "status_code", None)
        if provider == "rubika_video_upload":
            upload_status, upload_code = _rubika_upload_host_status(response)
            retryable_upload_statuses = {
                "SERVER_ERROR", "INTERNAL_SERVER_ERROR",
                "SERVICE_UNAVAILABLE", "TEMPORARY_ERROR", "TIMEOUT",
            }
            retryable_upload_codes = {
                "SERVER_ERROR", "INTERNAL_SERVER_ERROR",
                "SERVICE_UNAVAILABLE", "TEMPORARY_FAILURE", "TIMEOUT",
            }
            if (
                upload_status in retryable_upload_statuses
                or upload_code in retryable_upload_codes
            ):
                if attempt + 1 >= attempts:
                    return _decode_rubika_pre_send_response(response, provider)
                headers = getattr(response, "headers", {}) or {}
                try:
                    retry_after = float(headers.get("Retry-After", ""))
                except (TypeError, ValueError):
                    retry_after = None
                delay = min(8, max(1, retry_after if retry_after is not None else 2**attempt))
                time.sleep(delay)
                continue

        if status_code in retryable_http_statuses:
            if attempt + 1 >= attempts:
                return _decode_rubika_pre_send_response(response, provider)
            retry_after = None
            headers = getattr(response, "headers", {}) or {}
            try:
                retry_after = float(headers.get("Retry-After", ""))
            except (TypeError, ValueError):
                retry_after = None
            delay = min(8, max(1, retry_after if retry_after is not None else 2**attempt))
            time.sleep(delay)
            continue

        return _decode_rubika_pre_send_response(response, provider)

    raise MessengerDeliveryError(
        f"{provider}_network_failure_before_publication",
        submission_started=False,
    )


def upload_eitaa_video(
    video_path: str | Path,
    title: str,
    caption: str,
    *,
    session=None,
    env: Mapping[str, str] | None = None,
) -> dict:
    """Upload a Dayan MP4 through the EitaAyar sendVideo endpoint."""
    assert_public_content_allowed(title=title, caption=caption)
    source = _environment(env)
    enabled = str(source.get("EITAA_ENABLE_PUBLISHING", "false")).strip().lower()
    token = str(source.get("EITAA_BOT_TOKEN", "")).strip()
    chat_id = str(source.get("EITAA_CHANNEL_ID", "")).strip()
    if enabled not in {"1", "true", "yes", "on"}:
        raise MessengerDeliveryError("eitaa_video_publishing_not_enabled")
    if not token or not chat_id:
        raise MessengerDeliveryError("eitaa_credentials_missing")

    plain_caption = _bale_plain_caption(caption)
    path = _validate_video(video_path, plain_caption, 3800)
    http = session or requests.Session()
    try:
        with path.open("rb") as handle:
            response = http.post(
                f"https://eitaayar.ir/api/{token}/sendVideo",
                data={"chat_id": chat_id.lstrip("@"), "caption": plain_caption},
                files={"video": (path.name, handle, "video/mp4")},
                timeout=REQUEST_TIMEOUT,
            )
    except requests.RequestException:
        raise MessengerDeliveryError(
            "eitaa_network_failure_after_submission_started",
            submission_started=True,
        ) from None

    result = _decode_api_response(response, "eitaa")
    message_id = str(result.get("message_id") or result.get("id") or "").strip()
    if not message_id:
        raise MessengerDeliveryError("eitaa_success_without_message_id", submission_started=True)
    return {
        "message_id": message_id,
        "url": str(source.get("EITAA_CHANNEL_URL") or "").strip(),
        "visibility": "public",
        "status": "uploaded",
    }
