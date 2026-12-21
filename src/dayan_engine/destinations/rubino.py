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


def _verification_hosts(env: Mapping[str, str]) -> list[str]:
    """Return a short, deterministic list of supported Rubino API hosts."""
    primary = _api_base(env)
    candidates = [
        primary,
        "https://rubino15.iranlms.ir/",
        "https://rubino2.iranlms.ir/",
        "https://rubino5.iranlms.ir/",
        "https://rubino10.iranlms.ir/",
        "https://rubino20.iranlms.ir/",
    ]
    result = []
    for candidate in candidates:
        parsed = urlparse(candidate)
        host = (parsed.hostname or "").lower()
        if re.fullmatch(r"rubino(?:[1-9]|1[0-9]|20)\\.iranlms\\.ir", host) and candidate not in result:
            result.append(candidate)
    return result


def _is_retryable_readonly_api_error(exc: RubinoDeliveryError) -> bool:
    code = exc.code.casefold()
    return (
        "network_failure" in code
        or any(code.endswith(f"http_{status}") for status in (502, 503, 504))
        or code.endswith("_server_error")
    )


def _verify_rubino_profile_v0(
    auth: str,
    profile_id: str | None,
    *,
    username: str | None,
    env: Mapping[str, str],
    session_factory=None,
) -> dict:
    """Fallback ownership check using legacy read-only profile-list methods.

    This path only calls getProfileList and getMyProfileInfo. It never uploads
    or publishes content. A small host rotation handles transient 502s.
    """
    owns_session = session_factory is None
    http = session_factory() if session_factory is not None else requests.Session()
    selected_profile = str(profile_id or "").strip()
    selected_username = str(username or "").strip().lstrip("@").casefold()
    hosts = _verification_hosts(env)
    last_error = None
    try:
        for base in hosts:
            try:
                listed = _api_call(
                    http,
                    base_url=base,
                    auth=auth,
                    method="getProfileList",
                    data={"limit": 100, "sort": "FromMax", "equal": False},
                    timeout=(8, 20),
                )
            except RubinoDeliveryError as exc:
                if _is_retryable_readonly_api_error(exc):
                    last_error = exc
                    continue
                raise

            records = list(_iter_profile_records(listed))
            matches = []
            for record in records:
                record_id = _profile_id_from_record(record)
                record_username = str(
                    record.get("username")
                    or record.get("user_name")
                    or record.get("profile_username")
                    or ""
                ).strip().lstrip("@").casefold()
                if selected_username and record_username == selected_username:
                    matches.append(record_id)
                elif not selected_username and selected_profile and record_id == selected_profile:
                    matches.append(record_id)

            matches = sorted({item for item in matches if item})
            if not matches:
                raise RubinoDeliveryError("rubino_api_v0_profile_not_found_in_owned_list")
            if len(matches) != 1:
                raise RubinoDeliveryError("rubino_api_v0_profile_match_ambiguous")
            resolved_id = matches[0]
            if selected_profile and selected_profile != resolved_id:
                raise RubinoDeliveryError("rubino_profile_id_username_mismatch")

            try:
                details = _api_call(
                    http,
                    base_url=base,
                    auth=auth,
                    method="getMyProfileInfo",
                    data={"profile_id": resolved_id},
                    timeout=(8, 20),
                )
            except RubinoDeliveryError as exc:
                if _is_retryable_readonly_api_error(exc):
                    last_error = exc
                    continue
                raise

            if not isinstance(details, dict) or not details:
                raise RubinoDeliveryError("rubino_api_v0_profile_details_empty")

            return {
                "profile_id": resolved_id,
                "profile_verified": True,
                "display_name": _first_profile_label(details),
                "api_version": 0,
                "verification_method": "getProfileList+getMyProfileInfo",
                "api_host": urlparse(base).hostname or "",
            }

        if last_error is not None:
            raise last_error
        raise RubinoDeliveryError("rubino_api_v0_hosts_unavailable")
    finally:
        if owns_session:
            try:
                http.close()
            except Exception:
                pass


def verify_rubino_profile(
    auth: str,
    profile_id: str | None = None,
    *,
    username: str | None = None,
    env: Mapping[str, str] | None = None,
    client_factory=None,
    session_factory=None,
) -> dict:
    """Read-only ownership check, preferring API v1 and falling back to v0 reads."""
    token = str(auth or "").strip()
    selected_profile = str(profile_id or "").strip()
    selected_username = str(username or "").strip().lstrip("@")
    source = _environment(env)
    if not token:
        raise RubinoDeliveryError("rubino_auth_missing")
    if not selected_profile and not selected_username:
        raise RubinoDeliveryError("rubino_profile_id_or_username_missing")

    if client_factory is None:
        try:
            import maxrubika
            maxrubika.show_welcome_message = lambda *args, **kwargs: None
            from maxrubika import Rubino
            client_factory = Rubino
        except Exception:
            raise RubinoDeliveryError("rubino_api_v1_client_unavailable") from None

    try:
        client = client_factory(
            auth=token,
            api_version=1,
            as_dict=True,
            verify_ssl=True,
            show_welcome=False,
            max_retries=2,
        )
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

            if selected_username:
                resolved_id = str(rubino.get_profile_id(selected_username) or "").strip()
                if not resolved_id:
                    raise RubinoDeliveryError("rubino_profile_username_not_found")
                if selected_profile and selected_profile != resolved_id:
                    raise RubinoDeliveryError("rubino_profile_id_username_mismatch")
                selected_profile = resolved_id

            if selected_profile not in owned_ids:
                raise RubinoDeliveryError("rubino_profile_not_owned_by_authenticated_account")

            details = rubino.get_profile_info(selected_profile)

        return {
            "profile_id": selected_profile,
            "profile_verified": True,
            "display_name": _first_profile_label(details),
            "api_version": 1,
            "verification_method": "maxrubika_api_v1",
        }
    except RubinoDeliveryError as exc:
        # Only a provider ServerError qualifies for this read-only fallback.
        # Ownership mismatches and invalid credentials remain definitive.
        if exc.code != "rubino_api_v1_ServerError":
            raise
    except Exception as exc:
        error_name = re.sub(r"[^a-zA-Z0-9_.-]+", "_", type(exc).__name__)[:60]
        if error_name != "ServerError":
            raise RubinoDeliveryError(f"rubino_api_v1_{error_name}") from None

    try:
        return _verify_rubino_profile_v0(
            token,
            selected_profile or None,
            username=selected_username or None,
            env=source,
            session_factory=session_factory,
        )
    except RubinoDeliveryError:
        raise
    except Exception as exc:
        error_name = re.sub(r"[^a-zA-Z0-9_.-]+", "_", type(exc).__name__)[:60]
        raise RubinoDeliveryError(f"rubino_api_v0_{error_name}") from None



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
