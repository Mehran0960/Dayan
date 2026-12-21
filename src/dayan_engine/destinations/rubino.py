"""Opt-in Rubino video publishing through its profile-based mobile API.

Rubino is not a Rubika Bot API channel. This adapter implements the observed
profile/upload flow documented by community-maintained clients. It is disabled
by default and treats uncertain addPost results as unknown to prevent repeats.
"""
from __future__ import annotations

import html
import os
import re
import secrets
from pathlib import Path
from typing import Mapping
from urllib.parse import urlparse

import requests

DEFAULT_API_BASE = "https://rubino1.iranlms.ir/"
CLIENT = {
    "app_name": "Main",
    "app_version": "3.0.1",
    "lang_code": "en",
    "package": "app.rubino.main",
    "platform": "Android",
}
CHUNK_SIZE = 131_072
MAX_VIDEO_BYTES = 49 * 1024 * 1024
REQUEST_TIMEOUT = (20, 240)
TRUTHY = {"1", "true", "yes", "on"}


class RubinoDeliveryError(RuntimeError):
    """Provider error with a safe code and explicit public-submission boundary."""

    def __init__(self, code: str, *, submission_started: bool = False):
        self.code = re.sub(r"[^a-zA-Z0-9_.-]+", "_", str(code or "unknown"))[:100]
        self.submission_started = bool(submission_started)
        super().__init__(self.code)


def _environment(env: Mapping[str, str] | None = None) -> Mapping[str, str]:
    return env if env is not None else os.environ


def rubino_enabled(env: Mapping[str, str] | None = None) -> bool:
    source = _environment(env)
    return str(source.get("RUBINO_ENABLE_PUBLISHING", "false")).strip().lower() in TRUTHY


def rubino_credentials_available(env: Mapping[str, str] | None = None) -> bool:
    source = _environment(env)
    return bool(
        rubino_enabled(source)
        and str(source.get("RUBINO_AUTH", "")).strip()
        and (
            str(source.get("RUBINO_PROFILE_ID", "")).strip()
            or str(source.get("RUBINO_USERNAME", "")).strip()
        )
    )


def _api_base(env: Mapping[str, str]) -> str:
    raw = str(env.get("RUBINO_API_BASE", DEFAULT_API_BASE)).strip() or DEFAULT_API_BASE
    parsed = urlparse(raw)
    if parsed.scheme != "https" or not parsed.hostname:
        raise RubinoDeliveryError("rubino_api_base_invalid")
    if not re.fullmatch(r"rubino(?:[1-9]|1[0-9]|20)\.iranlms\.ir", parsed.hostname, re.I):
        raise RubinoDeliveryError("rubino_api_host_not_allowed")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise RubinoDeliveryError("rubino_api_base_invalid")
    return raw.rstrip("/") + "/"


def _provider_data(payload: object, provider: str, *, submission_started: bool) -> dict:
    if not isinstance(payload, dict):
        raise RubinoDeliveryError(f"{provider}_unexpected_response", submission_started=submission_started)
    status = str(payload.get("status") or "").upper()
    status_det = str(payload.get("status_det") or "").strip()
    if status != "OK" or (status_det and status_det.upper() != "OK"):
        code = status_det or status or "api_rejected"
        raise RubinoDeliveryError(f"{provider}_{code}", submission_started=False)
    data = payload.get("data")
    if not isinstance(data, dict):
        raise RubinoDeliveryError(f"{provider}_missing_data", submission_started=submission_started)
    return data


def _api_call(
    session,
    *,
    base_url: str,
    auth: str,
    method: str,
    data: dict,
    submission_started: bool = False,
    timeout=REQUEST_TIMEOUT,
) -> dict:
    payload = {
        "api_version": "0",
        "auth": auth,
        "client": dict(CLIENT),
        "data": data,
        "method": method,
    }
    try:
        response = session.post(base_url, json=payload, timeout=timeout)
    except requests.RequestException:
        raise RubinoDeliveryError(
            f"rubino_{method}_network_failure",
            submission_started=submission_started,
        ) from None
    try:
        response.raise_for_status()
    except requests.HTTPError:
        status = getattr(response, "status_code", None)
        raise RubinoDeliveryError(
            f"rubino_{method}_http_{status or 'error'}",
            submission_started=bool(submission_started and (status is None or status >= 500)),
        ) from None
    try:
        result = response.json()
    except (ValueError, TypeError):
        raise RubinoDeliveryError(
            f"rubino_{method}_invalid_json",
            submission_started=submission_started,
        ) from None
    return _provider_data(
        result,
        f"rubino_{method}",
        submission_started=submission_started,
    )


def _upload_url(value: object) -> str:
    url = str(value or "").strip()
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or not host
        or not (host == "iranlms.ir" or host.endswith(".iranlms.ir"))
        or parsed.username
        or parsed.password
        or parsed.fragment
    ):
        raise RubinoDeliveryError("rubino_upload_url_not_allowed")
    return url


def _upload_video_file(
    session,
    *,
    path: Path,
    auth: str,
    upload_info: dict,
) -> tuple[str, str]:
    file_id = str(upload_info.get("file_id") or "").strip()
    hash_request = str(upload_info.get("hash_file_request") or "").strip()
    server_url = _upload_url(upload_info.get("server_url"))
    if not file_id or not hash_request:
        raise RubinoDeliveryError("rubino_upload_reservation_incomplete")

    total_parts = max(1, (path.stat().st_size + CHUNK_SIZE - 1) // CHUNK_SIZE)
    received_hash = ""
    with path.open("rb") as handle:
        for part_number in range(1, total_parts + 1):
            chunk = handle.read(CHUNK_SIZE)
            if not chunk:
                break
            headers = {
                "auth": auth,
                "file-id": file_id,
                "total-part": str(total_parts),
                "part-number": str(part_number),
                "chunk-size": str(len(chunk)),
                "hash-file-request": hash_request,
                "content-type": "application/octet-stream",
            }
            try:
                response = session.post(
                    server_url,
                    data=chunk,
                    headers=headers,
                    timeout=REQUEST_TIMEOUT,
                )
            except requests.RequestException:
                raise RubinoDeliveryError(
                    "rubino_video_upload_network_failure_before_publication",
                    submission_started=False,
                ) from None
            try:
                response.raise_for_status()
            except requests.HTTPError:
                status = getattr(response, "status_code", None)
                raise RubinoDeliveryError(
                    f"rubino_video_upload_http_{status or 'error'}",
                    submission_started=False,
                ) from None
            try:
                payload = response.json()
            except (ValueError, TypeError):
                raise RubinoDeliveryError(
                    "rubino_video_upload_invalid_json",
                    submission_started=False,
                ) from None
            result = _provider_data(payload, "rubino_video_upload", submission_started=False)
            received_hash = str(result.get("hash_file_receive") or received_hash).strip()

    if not received_hash:
        raise RubinoDeliveryError("rubino_video_upload_receipt_missing")
    return file_id, received_hash


def _plain_caption(value: object) -> str:
    """Convert the publisher's HTML caption into safe visible Rubino text."""

    def replace_anchor(match: re.Match) -> str:
        url = html.unescape(match.group(1).strip())
        label = html.unescape(re.sub(r"<[^>]+>", "", match.group(2))).strip()
        return f"{label}\n{url}" if url else label

    text = re.sub(
        r'<a\s+href="([^"]+)"\s*>(.*?)</a>',
        replace_anchor,
        str(value or ""),
        flags=re.IGNORECASE | re.DOTALL,
    )
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text).strip()


def _find_post_id(value: object) -> str:
    if isinstance(value, dict):
        for key in ("post_id", "id", "record_id"):
            item = str(value.get(key) or "").strip()
            if item:
                return item
        for nested in value.values():
            found = _find_post_id(nested)
            if found:
                return found
    elif isinstance(value, list):
        for nested in value:
            found = _find_post_id(nested)
            if found:
                return found
    return ""


def _iter_owned_profiles(value: object):
    """Yield profile records from a getMyProfileList response."""
    if isinstance(value, dict):
        for key, nested in value.items():
            if key == "profiles" and isinstance(nested, list):
                for profile in nested:
                    if isinstance(profile, dict):
                        yield profile
            else:
                yield from _iter_owned_profiles(nested)
    elif isinstance(value, list):
        for nested in value:
            yield from _iter_owned_profiles(nested)


def _profile_id_from_record(profile: Mapping) -> str:
    return str(profile.get("id") or profile.get("profile_id") or "").strip()


def _first_profile_label(value: object) -> str:
    if isinstance(value, dict):
        for key in ("name", "title", "username"):
            item = value.get(key)
            if isinstance(item, str) and item.strip():
                return item.strip()[:120]
        for nested in value.values():
            label = _first_profile_label(nested)
            if label:
                return label
    elif isinstance(value, list):
        for nested in value:
            label = _first_profile_label(nested)
            if label:
                return label
    return ""


def _verification_hosts(client_factory) -> list[str | None]:
    """Select a bounded, spread-out set of MAXRubika's supported API-v1 hosts."""
    raw_hosts = getattr(client_factory, "RUBINO_URLS", None)
    if not isinstance(raw_hosts, (list, tuple)):
        return [None]

    candidates = []
    for candidate in raw_hosts:
        parsed = urlparse(str(candidate or "").strip())
        host = (parsed.hostname or "").lower()
        if (
            parsed.scheme == "https"
            and re.fullmatch(r"rubinog2c(?:[0-9]|[1-7][0-9]|8[0-5])\\.iranlms\\.ir", host)
            and not parsed.username
            and not parsed.password
            and not parsed.query
            and not parsed.fragment
        ):
            canonical = f"https://{host}/"
            if canonical not in candidates:
                candidates.append(canonical)

    if not candidates:
        return [None]
    if len(candidates) <= 8:
        return candidates

    # Try at most eight hosts spread across the library's published host pool.
    indexes = [round(index * (len(candidates) - 1) / 7) for index in range(8)]
    return [candidates[index] for index in indexes]


def _is_retryable_api_v1_error(exc: Exception) -> bool:
    """Retry only transient server/network failures; never retry auth/ownership errors."""
    if isinstance(exc, RubinoDeliveryError):
        return False

    error_name = type(exc).__name__.casefold()
    status = str(
        getattr(exc, "status_det", None)
        or getattr(exc, "custom_status", None)
        or ""
    ).upper()
    module = type(exc).__module__.casefold()

    return (
        error_name in {
            "servererror",
            "networkerror",
            "timeouterror",
            "timeout",
            "clientconnectorerror",
            "serverdisconnectederror",
            "clientoserror",
            "clientresponseerror",
        }
        or status in {"SERVER_ERROR", "NETWORK_ERROR"}
        or module.startswith("aiohttp")
        or isinstance(exc, OSError)
    )


def verify_rubino_profile(
    auth: str,
    profile_id: str | None = None,
    *,
    username: str | None = None,
    env: Mapping[str, str] | None = None,
    client_factory=None,
) -> dict:
    """Verify profile ownership using MAXRubika's encrypted API v1 only.

    The verifier pins each attempt to one of a bounded set of supported
    rubinog2c*.iranlms.ir hosts. It never falls back to the retired API-v0
    request format and performs no upload or publishing operation.
    """
    token = str(auth or "").strip()
    requested_profile = str(profile_id or "").strip()
    selected_username = str(username or "").strip().lstrip("@")
    if not token:
        raise RubinoDeliveryError("rubino_auth_missing")
    if not requested_profile and not selected_username:
        raise RubinoDeliveryError("rubino_profile_id_or_username_missing")

    if client_factory is None:
        try:
            import maxrubika
            maxrubika.show_welcome_message = lambda *args, **kwargs: None
            from maxrubika import Rubino
            client_factory = Rubino
        except Exception:
            raise RubinoDeliveryError("rubino_api_v1_client_unavailable") from None

    hosts = _verification_hosts(client_factory)
    last_retryable_error = None

    for attempt_number, api_base in enumerate(hosts, start=1):
        try:
            client = client_factory(
                auth=token,
                api_version=1,
                as_dict=True,
                verify_ssl=True,
                show_welcome=False,
                max_retries=2,
            )
            if api_base:
                # MAXRubika normally chooses a random host. Pin this attempt so
                # a SERVER_ERROR can be retried against a different valid host.
                client.RUBINO_URLS = [api_base]
                client.rubino_url = api_base

            with client as rubino:
                own_list = rubino.get_me()
                owned_profiles = list(_iter_owned_profiles(own_list))
                owned_ids = {
                    _profile_id_from_record(profile)
                    for profile in owned_profiles
                    if _profile_id_from_record(profile)
                }
                if not owned_ids:
                    raise RubinoDeliveryError("rubino_owned_profile_list_empty")

                resolved_profile = requested_profile
                if selected_username:
                    resolved_profile = str(
                        rubino.get_profile_id(selected_username) or ""
                    ).strip()
                    if not resolved_profile:
                        raise RubinoDeliveryError("rubino_profile_username_not_found")
                    if requested_profile and requested_profile != resolved_profile:
                        raise RubinoDeliveryError("rubino_profile_id_username_mismatch")

                if resolved_profile not in owned_ids:
                    raise RubinoDeliveryError(
                        "rubino_profile_not_owned_by_authenticated_account"
                    )

                details = rubino.get_profile_info(resolved_profile)

            return {
                "profile_id": resolved_profile,
                "profile_verified": True,
                "display_name": _first_profile_label(details),
                "api_version": 1,
                "verification_method": "maxrubika_api_v1",
                "api_host": urlparse(api_base).hostname if api_base else "",
                "verification_attempts": attempt_number,
            }

        except RubinoDeliveryError:
            raise
        except Exception as exc:
            if _is_retryable_api_v1_error(exc):
                last_retryable_error = exc
                continue
            error_name = re.sub(
                r"[^a-zA-Z0-9_.-]+", "_", type(exc).__name__
            )[:60]
            raise RubinoDeliveryError(
                f"rubino_api_v1_{error_name}"
            ) from None

    if last_retryable_error is not None:
        error_name = re.sub(
            r"[^a-zA-Z0-9_.-]+", "_", type(last_retryable_error).__name__
        )[:60]
        raise RubinoDeliveryError(
            f"rubino_api_v1_all_hosts_{error_name}"
        ) from None

    raise RubinoDeliveryError("rubino_api_v1_hosts_unavailable")


def _iter_profile_records(value: object):
    """Legacy v0 profile-list parser retained only for the disabled uploader."""
    if isinstance(value, dict):
        if any(key in value for key in ("username", "user_name", "profile_username")):
            yield value
        for nested in value.values():
            yield from _iter_profile_records(nested)
    elif isinstance(value, list):
        for nested in value:
            yield from _iter_profile_records(nested)


def _resolve_profile_id(
    auth: str,
    username: str,
    *,
    base_url: str,
    session,
) -> str:
    """Legacy v0 username resolver; kept for compatibility while v0 upload is disabled."""
    target = str(username or "").strip().lstrip("@").casefold()
    if not target:
        raise RubinoDeliveryError("rubino_profile_username_missing")
    data = _api_call(
        session,
        base_url=base_url,
        auth=auth,
        method="getProfileList",
        data={"limit": 100, "sort": "FromMax", "equal": False},
    )
    candidates = set()
    for profile in _iter_profile_records(data):
        candidate = str(
            profile.get("username")
            or profile.get("user_name")
            or profile.get("profile_username")
            or ""
        ).strip().lstrip("@").casefold()
        if candidate == target:
            profile_id = str(profile.get("profile_id") or profile.get("id") or "").strip()
            if profile_id:
                candidates.add(profile_id)
    if not candidates:
        raise RubinoDeliveryError("rubino_profile_username_not_found_in_owned_profiles")
    if len(candidates) != 1:
        raise RubinoDeliveryError("rubino_profile_username_ambiguous")
    return next(iter(candidates))


def upload_rubino_video(
    video_path: str | Path,
    title: str,
    caption: str,
    *,
    session=None,
    env: Mapping[str, str] | None = None,
) -> dict:
    """Upload a rendered Dayan MP4 and publish it as a Rubino video post."""
    source = _environment(env)
    if not rubino_enabled(source):
        raise RubinoDeliveryError("rubino_publishing_disabled")
    auth = str(source.get("RUBINO_AUTH", "")).strip()
    profile_id = str(source.get("RUBINO_PROFILE_ID", "")).strip()
    username = str(source.get("RUBINO_USERNAME", "")).strip()
    if not auth or not (profile_id or username):
        raise RubinoDeliveryError("rubino_credentials_missing")

    path = Path(video_path)
    if not path.is_file() or path.stat().st_size <= 0:
        raise RubinoDeliveryError("video_file_missing_or_empty")
    if path.suffix.lower() != ".mp4":
        raise RubinoDeliveryError("video_must_be_mp4")
    if path.stat().st_size > MAX_VIDEO_BYTES:
        raise RubinoDeliveryError("rubino_video_exceeds_safe_upload_limit")
    caption = _plain_caption(caption)
    if len(caption) > 2200:
        raise RubinoDeliveryError("rubino_caption_exceeds_safe_limit")

    base = _api_base(source)
    http = session or requests.Session()
    if not profile_id:
        profile_id = _resolve_profile_id(
            auth, username, base_url=base, session=http
        )
    reservation = _api_call(
        http,
        base_url=base,
        auth=auth,
        method="requestUploadFile",
        data={
            "file_name": path.name,
            "file_size": path.stat().st_size,
            "file_type": "Video",
            "profile_id": profile_id,
        },
    )
    file_id, receive_hash = _upload_video_file(
        http,
        path=path,
        auth=auth,
        upload_info=reservation,
    )
    post_data = {
        "rnd": secrets.randbelow(999_999) + 1,
        "width": 1080,
        "height": 1920,
        "caption": caption,
        "file_id": file_id,
        "post_type": "Video",
        "profile_id": profile_id,
        "hash_file_receive": receive_hash,
        "thumbnail_file_id": file_id,
        "thumbnail_hash_file_receive": receive_hash,
        "is_multi_file": False,
    }
    published = _api_call(
        http,
        base_url=base,
        auth=auth,
        method="addPost",
        data=post_data,
        submission_started=True,
    )
    post_id = _find_post_id(published)
    return {
        "message_id": post_id,
        "url": "",
        "visibility": "unknown",
        "status": "uploaded_unverified_visibility" if post_id else "uploaded_unverified_receipt",
    }
