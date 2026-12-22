"""Opt-in Rubino video publishing through MAXRubika's encrypted API v1.

The uploader uses the same pinned client implementation as the read-only verifier.
It performs profile ownership checks before uploading, delegates chunked media
uploads to MAXRubika, and sends addPost only once to a single API host so an
ambiguous response cannot silently create duplicate public posts.
"""
from __future__ import annotations

import asyncio
import html
import json
import os
import re
import secrets
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import urlparse

from dayan_engine.destinations.common import assert_public_content_allowed

DEFAULT_MAX_VIDEO_BYTES = 49 * 1024 * 1024
MAX_CAPTION_CHARS = 2200
TRUTHY = {"1", "true", "yes", "on"}
MAX_PREFLIGHT_HOSTS = 8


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


def _safe_exception_code(exc: Exception) -> str:
    value = (
        getattr(exc, "status_det", None)
        or getattr(exc, "custom_status", None)
        or getattr(exc, "code", None)
        or type(exc).__name__
    )
    return re.sub(r"[^a-zA-Z0-9_.-]+", "_", str(value or "unknown"))[:80]


def _provider_error_status(exc: Exception) -> str:
    return str(
        getattr(exc, "status_det", None)
        or getattr(exc, "custom_status", None)
        or ""
    ).strip().upper()


def _is_retryable_api_v1_error(exc: Exception) -> bool:
    """Retry only transient pre-submission server/network failures."""
    if isinstance(exc, RubinoDeliveryError):
        return False

    error_name = type(exc).__name__.casefold()
    status = _provider_error_status(exc)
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
            "connectionerror",
            "connectionreseterror",
            "brokenpipeerror",
            "proxyerror",
            "sslerror",
        }
        or status in {"SERVER_ERROR", "NETWORK_ERROR"}
        or module.startswith("aiohttp")
        or isinstance(exc, OSError)
    )


def _verification_hosts(client_factory, preferred_host: str | None = None) -> list[str | None]:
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
            and re.fullmatch(r"rubinog2c(?:[0-9]|[1-7][0-9]|8[0-5])\.iranlms\.ir", host)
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

    preferred_host = str(preferred_host or os.environ.get("RUBINO_PREFERRED_API_HOST", "")).strip().lower()
    preferred_url = f"https://{preferred_host}/" if preferred_host else ""
    if preferred_url in candidates:
        candidates.remove(preferred_url)
        if len(candidates) <= 7:
            return [preferred_url, *candidates]
        indexes = [round(index * (len(candidates) - 1) / 6) for index in range(7)]
        return [preferred_url, *(candidates[index] for index in indexes)]

    if len(candidates) <= 8:
        return candidates

    indexes = [round(index * (len(candidates) - 1) / 7) for index in range(8)]
    return [candidates[index] for index in indexes]


def _preflight_hosts(client_factory, preferred_host: str | None = None) -> list[str | None]:
    hosts = _verification_hosts(client_factory, preferred_host=preferred_host)
    if len(hosts) <= MAX_PREFLIGHT_HOSTS:
        return hosts
    indexes = [
        round(index * (len(hosts) - 1) / (MAX_PREFLIGHT_HOSTS - 1))
        for index in range(MAX_PREFLIGHT_HOSTS)
    ]
    return [hosts[index] for index in indexes]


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


def _find_post_id(value: object) -> str:
    """Extract a post identifier without confusing uploaded media IDs with a post ID."""
    if isinstance(value, dict):
        for key in ("post_id", "postId"):
            item = str(value.get(key) or "").strip()
            if item:
                return item
        # Prefer nested post objects before considering generic IDs.
        for key in ("post", "post_data", "post_info", "data"):
            if key in value:
                found = _find_post_id(value[key])
                if found:
                    return found
        for key, nested in value.items():
            if key in {"file_id", "thumbnail_file_id", "cover_file_id"}:
                continue
            if isinstance(nested, (dict, list)):
                found = _find_post_id(nested)
                if found:
                    return found
        # Some API responses expose the post ID directly as "id".
        item = str(value.get("id") or "").strip()
        if item:
            return item
    elif isinstance(value, list):
        for nested in value:
            found = _find_post_id(nested)
            if found:
                return found
    return ""


def _find_share_url(value: object) -> str:
    if isinstance(value, dict):
        for key in ("share_link", "share_url", "url", "link"):
            candidate = value.get(key)
            if isinstance(candidate, str) and candidate.strip():
                parsed = urlparse(candidate.strip())
                if parsed.scheme in {"https", "http"} and parsed.netloc:
                    return candidate.strip()
        for nested in value.values():
            found = _find_share_url(nested)
            if found:
                return found
    elif isinstance(value, list):
        for nested in value:
            found = _find_share_url(nested)
            if found:
                return found
    return ""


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


def _probe_video_media(path: Path) -> tuple[int, int, int]:
    """Return duration (seconds), width and height using the workflow's ffprobe."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise RubinoDeliveryError("rubino_ffprobe_unavailable")

    try:
        result = subprocess.run(
            [
                ffprobe, "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height:format=duration",
                "-of", "json", str(path),
            ],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RubinoDeliveryError(
            f"rubino_media_probe_{type(exc).__name__}"
        ) from None

    if result.returncode != 0:
        raise RubinoDeliveryError("rubino_media_probe_failed")
    try:
        payload = json.loads(result.stdout or "{}")
        streams = payload.get("streams") or []
        stream = streams[0] if streams else {}
        duration = int(round(float((payload.get("format") or {}).get("duration") or 0)))
        width = int(stream.get("width") or 0)
        height = int(stream.get("height") or 0)
    except (ValueError, TypeError, IndexError, KeyError):
        raise RubinoDeliveryError("rubino_media_probe_invalid_result") from None

    if duration < 1 or width < 1 or height < 1:
        raise RubinoDeliveryError("rubino_media_metadata_missing")
    return duration, width, height


def _create_video_thumbnail(path: Path, duration: int, output: Path) -> None:
    """Extract one middle-frame JPEG using ffmpeg; no optional Python video packages."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RubinoDeliveryError("rubino_ffmpeg_unavailable")

    seek_seconds = max(0.0, min(duration / 2.0, max(0.0, duration - 0.1)))
    try:
        result = subprocess.run(
            [
                ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-ss", f"{seek_seconds:.3f}", "-i", str(path),
                "-frames:v", "1",
                "-vf", "scale=w='min(640,iw)':h=-2",
                "-q:v", "3", str(output),
            ],
            capture_output=True,
            text=True,
            timeout=35,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RubinoDeliveryError(
            f"rubino_thumbnail_extract_{type(exc).__name__}"
        ) from None

    if result.returncode != 0 or not output.is_file() or output.stat().st_size <= 512:
        raise RubinoDeliveryError("rubino_thumbnail_extract_failed")


def _upload_receipt(value: object, asset_name: str) -> dict[str, str]:
    if not isinstance(value, dict):
        raise RubinoDeliveryError(f"rubino_{asset_name}_upload_unexpected_response")
    file_id = str(value.get("file_id") or "").strip()
    receive_hash = str(value.get("hash_file_receive") or "").strip()
    if not file_id or not receive_hash:
        raise RubinoDeliveryError(f"rubino_{asset_name}_upload_receipt_incomplete")
    return {"file_id": file_id, "hash_file_receive": receive_hash}


async def _upload_rubino_asset(
    rubino,
    file_path: Path,
    *,
    file_type: str,
    mime: str,
    profile_id: str,
    asset_name: str,
) -> dict[str, str]:
    """Upload one unpublished asset while preserving the provider's HTTP diagnostics."""
    request_send_file = getattr(rubino, "request_send_file", None)
    if not callable(request_send_file):
        # Compatibility for isolated adapter tests using a minimal fake client.
        return await rubino.upload_file(
            str(file_path), file_type=file_type, mime=mime, my_profile=profile_id
        )

    import aiohttp

    try:
        file_size = file_path.stat().st_size
        if file_size <= 0:
            raise RubinoDeliveryError(f"rubino_{asset_name}_file_empty")
        session_info = await request_send_file(
            file_path.name, file_size, file_type, mime, profile_id
        )
        if isinstance(session_info, dict):
            from maxrubika.data import Data
            session_info = Data(session_info)

        upload_url = str(
            session_info.find_keys("upload_url")
            or session_info.find_keys("server_url")
            or ""
        ).strip()
        resource_id = str(session_info.find_keys("file_id") or "").strip()
        upload_token = str(session_info.find_keys("hash_file_request") or "").strip()
        parsed = urlparse(upload_url)
        upload_host = (parsed.hostname or "").lower()
        try:
            upload_port = parsed.port
        except ValueError:
            upload_port = -1
        if (
            parsed.scheme != "https"
            or not re.fullmatch(r"scs[0-9]+\.iranlms\.ir", upload_host)
            or upload_port not in (None, 443)
            or parsed.username
            or parsed.password
            or not resource_id
            or not upload_token
        ):
            raise RubinoDeliveryError(f"rubino_{asset_name}_upload_session_invalid")
        block_limit = 131072
        block_count = max(1, (file_size + block_limit - 1) // block_limit)
        timeout = aiohttp.ClientTimeout(total=120, connect=20, sock_read=60)
        connector = aiohttp.TCPConnector(ssl=True)
        final_packet = None

        async with aiohttp.ClientSession(
            connector=connector, timeout=timeout
        ) as http:
            with file_path.open("rb") as source:
                for part_number in range(1, block_count + 1):
                    chunk = source.read(block_limit)
                    if not chunk:
                        raise RubinoDeliveryError(
                            f"rubino_{asset_name}_upload_local_read_failed"
                        )
                    headers = {
                        "part-number": str(part_number),
                        "total-part": str(block_count),
                        "auth": rubino.auth,
                        "hash-file-request": upload_token,
                        "file-id": resource_id,
                        "content-type": "application/octet-stream",
                        "content-length": str(len(chunk)),
                        "Host": parsed.netloc,
                        "Connection": "Keep-Alive",
                        "accept-encoding": "gzip",
                        "user-agent": "okhttp/3.12.1",
                    }
                    try:
                        async with http.post(
                            upload_url,
                            data=chunk,
                            headers=headers,
                            allow_redirects=False,
                        ) as response:
                            if response.status != 200:
                                body = await response.read()
                                status = int(response.status)
                                print(
                                    "DAYAN_RUBINO_UPLOAD_HTTP_ERROR "
                                    f"asset={asset_name} upload_host={upload_host} "
                                    f"status={status} part={part_number}/{block_count} "
                                    f"response_bytes={len(body)}"
                                )
                                raise RubinoDeliveryError(
                                    f"rubino_asset_upload_http_{status}"
                                )
                            final_packet = await response.json(content_type=None)
                    except RubinoDeliveryError:
                        raise
                    except Exception as exc:
                        errno = getattr(exc, "errno", None)
                        errno_label = f" errno={errno}" if isinstance(errno, int) else ""
                        print(
                            "DAYAN_RUBINO_UPLOAD_TRANSPORT_ERROR "
                            f"asset={asset_name} upload_host={upload_host} "
                            f"error_type={type(exc).__name__}{errno_label} "
                            f"part={part_number}/{block_count}"
                        )
                        transient_transport = (
                            isinstance(exc, aiohttp.ClientError)
                            or isinstance(exc, (asyncio.TimeoutError, OSError))
                        )
                        error_prefix = "networkerror_" if transient_transport else ""
                        raise RubinoDeliveryError(
                            f"rubino_asset_upload_{error_prefix}{_safe_exception_code(exc)}"
                        ) from None

        receive_hash = ""
        if isinstance(final_packet, dict):
            data = final_packet.get("data")
            if isinstance(data, dict):
                receive_hash = str(data.get("hash_file_receive") or "").strip()
        if not receive_hash:
            raise RubinoDeliveryError(f"rubino_{asset_name}_upload_receipt_missing")

        print(
            "DAYAN_RUBINO_UPLOAD_OK "
            f"asset={asset_name} upload_host={upload_host} "
            f"bytes={file_size} parts={block_count}"
        )
        return {
            "file_id": resource_id,
            "hash_file_receive": receive_hash,
        }
    except RubinoDeliveryError:
        raise
    except Exception as exc:
        print(
            "DAYAN_RUBINO_UPLOAD_SESSION_ERROR "
            f"asset={asset_name} error_type={type(exc).__name__}"
        )
        raise RubinoDeliveryError(
            f"rubino_asset_upload_{_safe_exception_code(exc)}"
        ) from None


def verify_rubino_profile(
    auth: str,
    profile_id: str | None = None,
    *,
    username: str | None = None,
    env: Mapping[str, str] | None = None,
    client_factory=None,
) -> dict:
    """Verify profile ownership using MAXRubika's encrypted API v1 only."""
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

    selected_env = _environment(env)
    hosts = _verification_hosts(
        client_factory,
        preferred_host=str(selected_env.get("RUBINO_PREFERRED_API_HOST") or ""),
    )
    last_retryable_error = None

    for attempt_number, api_base in enumerate(hosts, start=1):
        try:
            client = client_factory(
                auth=token,
                api_version=1,
                as_dict=True,
                verify_ssl=True,
                show_welcome=False,
                max_retries=1,
            )
            if api_base:
                client.RUBINO_URLS = [api_base]
                client.rubino_url = api_base

            with client as rubino:
                own_list = rubino.get_me()
                owned_ids = {
                    _profile_id_from_record(profile)
                    for profile in _iter_owned_profiles(own_list)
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
            raise RubinoDeliveryError(
                f"rubino_api_v1_{_safe_exception_code(exc)}"
            ) from None

    if last_retryable_error is not None:
        raise RubinoDeliveryError(
            f"rubino_api_v1_all_hosts_{_safe_exception_code(last_retryable_error)}"
        ) from None
    raise RubinoDeliveryError("rubino_api_v1_hosts_unavailable")


async def _upload_rubino_on_host(
    *,
    host: str | None,
    client_factory,
    auth: str,
    requested_profile_id: str,
    username: str,
    video_path: Path,
    caption: str,
    duration: int,
    width: int,
    height: int,
    thumbnail_path: Path,
) -> dict:
    """Upload all assets and make exactly one public addPost attempt."""
    client = client_factory(
        auth=auth,
        api_version=1,
        as_dict=True,
        verify_ssl=True,
        show_welcome=False,
        max_retries=1,
    )
    if host:
        client.RUBINO_URLS = [host]
        client.rubino_url = host
    # Critical duplicate guard: addPost is allowed one host and one attempt only.
    client.max_retries = 1

    asset_upload_started = False
    submission_started = False

    try:
        async with client as rubino:
            own_list = await rubino.get_me()
            owned_ids = {
                _profile_id_from_record(profile)
                for profile in _iter_owned_profiles(own_list)
                if _profile_id_from_record(profile)
            }
            if not owned_ids:
                raise RubinoDeliveryError("rubino_owned_profile_list_empty")

            resolved_profile = requested_profile_id
            if username:
                resolved_profile = str(await rubino.get_profile_id(username) or "").strip()
                if not resolved_profile:
                    raise RubinoDeliveryError("rubino_profile_username_not_found")
                if requested_profile_id and requested_profile_id != resolved_profile:
                    raise RubinoDeliveryError("rubino_profile_id_username_mismatch")

            if not resolved_profile or resolved_profile not in owned_ids:
                raise RubinoDeliveryError(
                    "rubino_profile_not_owned_by_authenticated_account"
                )

            await rubino.get_profile_info(resolved_profile)

            # Upload failures can leave only temporary media assets. No public post
            # exists until the single addPost request below is started.
            asset_upload_started = True
            main_upload = _upload_receipt(
                await _upload_rubino_asset(
                    rubino,
                    video_path,
                    file_type="Video",
                    mime="mp4",
                    profile_id=resolved_profile,
                    asset_name="video",
                ),
                "video",
            )
            cover_upload = _upload_receipt(
                await _upload_rubino_asset(
                    rubino,
                    thumbnail_path,
                    file_type="Picture",
                    mime="jpg",
                    profile_id=resolved_profile,
                    asset_name="cover",
                ),
                "cover",
            )
            thumbnail_cover_upload = _upload_receipt(
                await _upload_rubino_asset(
                    rubino,
                    thumbnail_path,
                    file_type="Picture",
                    mime="jpg",
                    profile_id=resolved_profile,
                    asset_name="thumbnail_cover",
                ),
                "thumbnail_cover",
            )

            post_data = {
                "profile_id": resolved_profile,
                "file_list": [
                    {
                        "file_type": "Video",
                        "video_file": {
                            "main": main_upload,
                            "cover": cover_upload,
                            "thumbnail_cover": thumbnail_cover_upload,
                            "duration": duration,
                        },
                    }
                ],
                "caption": caption,
                "type": "Reels" if height > width else "Simple",
                "width": width,
                "height": height,
                "rnd": secrets.randbelow(900000) + 100000,
                "post_settings": {
                    "hide_comment_count": False,
                    "hide_like_count": False,
                    "show_only_close_friend": False,
                    "hide_share_count": False,
                },
            }

            # Mark the public boundary before awaiting: timeout/connection loss
            # here is ambiguous and must never be auto-retried.
            submission_started = True
            try:
                posted = await rubino.request(method="addPost", input=post_data)
            except Exception as exc:
                # A parsed provider rejection is definitive; a timeout/network
                # failure after dispatch is ambiguous and must be quarantined.
                rejected_statuses = {
                    "INVALID_INPUT", "INVALID_AUTH", "INVALID_ACCESS",
                    "NOT_REGISTERED", "TOO_REQUESTS", "INVALID_METHOD",
                    "NOT_SUPPORTED_API_VERSION",
                }
                definitive_rejection = _provider_error_status(exc) in rejected_statuses
                raise RubinoDeliveryError(
                    f"rubino_add_post_{_safe_exception_code(exc)}",
                    submission_started=not definitive_rejection,
                ) from None

            post_id = _find_post_id(posted)
            if not post_id:
                raise RubinoDeliveryError(
                    "rubino_add_post_receipt_missing",
                    submission_started=True,
                )

            share_url = ""
            try:
                share_data = await rubino.get_post_link(resolved_profile, post_id)
                share_url = _find_share_url(share_data)
            except Exception:
                # The addPost receipt is already definitive enough to suppress
                # automatic resubmission; a share-link lookup is only enrichment.
                pass

            return {
                "message_id": post_id,
                "url": share_url,
                "visibility": "unknown",
                "status": "uploaded_unverified_visibility",
                "submission_started": True,
                "api_version": 1,
                "api_host": urlparse(host).hostname if host else "",
            }

    except RubinoDeliveryError as exc:
        if asset_upload_started and not submission_started and not exc.submission_started:
            raise RubinoDeliveryError(
                f"rubino_asset_upload_{exc.code}",
                submission_started=False,
            ) from None
        raise
    except Exception as exc:
        if submission_started:
            raise RubinoDeliveryError(
                f"rubino_add_post_{_safe_exception_code(exc)}",
                submission_started=True,
            ) from None
        phase = "asset_upload" if asset_upload_started else "preflight"
        raise RubinoDeliveryError(
            f"rubino_{phase}_{_safe_exception_code(exc)}",
            submission_started=False,
        ) from None


async def _upload_rubino_video_async(
    *,
    auth: str,
    profile_id: str,
    username: str,
    video_path: Path,
    caption: str,
    client_factory,
    media_probe: Callable[[Path], tuple[int, int, int]] | None = None,
    thumbnail_factory: Callable[[Path, int, Path], None] | None = None,
    preferred_api_host: str | None = None,
) -> dict:
    hosts = _preflight_hosts(client_factory, preferred_host=preferred_api_host)
    probe = media_probe or _probe_video_media
    make_thumbnail = thumbnail_factory or _create_video_thumbnail

    duration, width, height = probe(video_path)
    if duration < 1 or width < 1 or height < 1:
        raise RubinoDeliveryError("rubino_media_metadata_invalid")

    with tempfile.TemporaryDirectory(prefix="dayan-rubino-") as temp_dir:
        thumbnail_path = Path(temp_dir) / "cover.jpg"
        make_thumbnail(video_path, duration, thumbnail_path)

        last_retryable_error = None
        for attempt, host in enumerate(hosts, start=1):
            try:
                result = await _upload_rubino_on_host(
                    host=host,
                    client_factory=client_factory,
                    auth=auth,
                    requested_profile_id=profile_id,
                    username=username,
                    video_path=video_path,
                    caption=caption,
                    duration=duration,
                    width=width,
                    height=height,
                    thumbnail_path=thumbnail_path,
                )
                result["preflight_attempts"] = attempt
                return result
            except RubinoDeliveryError as exc:
                # addPost is the public boundary: never move it to another host.
                # Before that boundary, a transient API or media-transfer failure
                # is safe to retry because it cannot have created a public post.
                if exc.submission_started:
                    raise
                normalized_code = re.sub(r"[^a-z0-9]", "", exc.code.casefold())
                retryable_upload_status = bool(
                    re.search(r"http(?:408|425|429|500|502|503|504)", normalized_code)
                )
                if not retryable_upload_status and not any(
                    token in normalized_code
                    for token in (
                        "servererror", "networkerror", "timeouterror",
                        "timeout", "clientconnectorerror", "serverdisconnectederror",
                        "clientoserror", "clientresponseerror", "connectionerror",
                        "connectionreseterror", "brokenpipeerror", "proxyerror",
                        "sslerror",
                    )
                ):
                    raise
                last_retryable_error = exc
                if attempt < len(hosts):
                    phase = (
                        "asset_upload"
                        if exc.code.startswith("rubino_asset_upload_")
                        else "preflight"
                    )
                    failed_host = urlparse(host).hostname if host else "default"
                    print(
                        "DAYAN_RUBINO_HOST_RETRY "
                        f"phase={phase} next_attempt={attempt + 1}/{len(hosts)} "
                        f"failed_host={failed_host} error_type={exc.code.rsplit('_', 1)[-1]}"
                    )
                if attempt >= len(hosts):
                    break
            except Exception as exc:
                if not _is_retryable_api_v1_error(exc):
                    raise RubinoDeliveryError(
                        f"rubino_preflight_{_safe_exception_code(exc)}"
                    ) from None
                last_retryable_error = exc

        if last_retryable_error is not None:
            raise RubinoDeliveryError(
                f"rubino_api_v1_preflight_hosts_exhausted_{_safe_exception_code(last_retryable_error)}"
            ) from None
        raise RubinoDeliveryError("rubino_api_v1_preflight_hosts_unavailable")


def upload_rubino_video(
    video_path: str | Path,
    title: str,
    caption: str,
    *,
    env: Mapping[str, str] | None = None,
    client_factory=None,
    media_probe: Callable[[Path], tuple[int, int, int]] | None = None,
    thumbnail_factory: Callable[[Path, int, Path], None] | None = None,
) -> dict:
    """Upload a rendered Dayan MP4 and publish one vertical Reels post through API v1."""
    assert_public_content_allowed(title=title, caption=caption)
    source = _environment(env)
    if not rubino_enabled(source):
        raise RubinoDeliveryError("rubino_publishing_disabled")

    auth = str(source.get("RUBINO_AUTH", "")).strip()
    profile_id = str(source.get("RUBINO_PROFILE_ID", "")).strip()
    username = str(source.get("RUBINO_USERNAME", "OfferChin")).strip().lstrip("@")
    if not auth or not (profile_id or username):
        raise RubinoDeliveryError("rubino_credentials_missing")

    path = Path(video_path)
    if not path.is_file() or path.stat().st_size <= 0:
        raise RubinoDeliveryError("video_file_missing_or_empty")
    if path.suffix.lower() != ".mp4":
        raise RubinoDeliveryError("video_must_be_mp4")
    if path.stat().st_size > DEFAULT_MAX_VIDEO_BYTES:
        raise RubinoDeliveryError("rubino_video_exceeds_safe_upload_limit")

    clean_caption = _plain_caption(caption)
    if not clean_caption:
        clean_caption = _plain_caption(title)
    if len(clean_caption) > MAX_CAPTION_CHARS:
        raise RubinoDeliveryError("rubino_caption_exceeds_safe_limit")

    if client_factory is None:
        try:
            import maxrubika
            maxrubika.show_welcome_message = lambda *args, **kwargs: None
            from maxrubika import Rubino
            client_factory = Rubino
        except Exception:
            raise RubinoDeliveryError("rubino_api_v1_client_unavailable") from None

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise RubinoDeliveryError("rubino_sync_adapter_called_inside_event_loop")

    try:
        return asyncio.run(
            _upload_rubino_video_async(
                auth=auth,
                profile_id=profile_id,
                username=username,
                video_path=path,
                caption=clean_caption,
                client_factory=client_factory,
                media_probe=media_probe,
                thumbnail_factory=thumbnail_factory,
                preferred_api_host=str(source.get("RUBINO_PREFERRED_API_HOST") or ""),
            )
        )
    except RubinoDeliveryError:
        raise
    except Exception as exc:
        raise RubinoDeliveryError(
            f"rubino_adapter_{_safe_exception_code(exc)}"
        ) from None
