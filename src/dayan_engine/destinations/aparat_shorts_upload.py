"""Experimental Aparat Shorts upload preparation primitives.

This module deliberately stops before any file upload or post creation. The
Shorts endpoints are private app endpoints and are not a supported public API.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

import requests

SHORTS_ORIGIN = "https://shorts.aparat.com"
CRITERIA_URL = f"{SHORTS_ORIGIN}/api/v1/upload/criteria-and-permission"
CONFIGS_URL = f"{SHORTS_ORIGIN}/api/v1/configs"
CONVERT_COMMAND_URL = f"{SHORTS_ORIGIN}/api/v1/upload/convert-command"
USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36"
)


class AparatShortsUploadError(RuntimeError):
    """Raised when an Aparat Shorts preparation request cannot be completed."""


@dataclass(frozen=True)
class ShortsUploadCriteria:
    can_upload: bool
    video_upload_url: str
    chunk_size: int
    max_video_size: int
    duration_range: tuple[float, float]
    width_range: tuple[int, int]
    height_range: tuple[int, int]
    fps_maximum: float
    aspect_ratios: tuple[str, ...]
    cover_size_range: tuple[int, int]


def _cookie_header(value: str) -> str:
    cookie = str(value or "").strip()
    if not cookie:
        raise AparatShortsUploadError("Aparat session cookie is not configured.")
    if "AuthV1=" in cookie:
        return cookie
    if cookie.count(".") >= 2 and " " not in cookie:
        return f"AuthV1={cookie}"
    raise AparatShortsUploadError("Aparat session cookie has an unsupported format.")


def _user_bearer_token(cookie_header: str) -> str:
    """Extract the account token stored as AuthV1 for the app's Bearer auth."""
    value = str(cookie_header or "").strip()
    if "AuthV1=" in value:
        value = value.split("AuthV1=", 1)[1].split(";", 1)[0].strip()
    if value.startswith("AuthV1="):
        value = value[len("AuthV1="):].split(";", 1)[0].strip()
    if value.count(".") < 2 or any(ch.isspace() for ch in value):
        raise AparatShortsUploadError("Aparat session does not contain a valid account token.")
    return value


def _session(
    cookie_header: str,
    session: requests.Session | None,
) -> requests.Session:
    client = session or requests.Session()
    client.headers.setdefault("Cookie", _cookie_header(cookie_header))
    client.headers.setdefault("User-Agent", USER_AGENT)
    client.headers.setdefault("Accept", "application/json")
    client.headers.setdefault("Origin", SHORTS_ORIGIN)
    client.headers.setdefault("Referer", f"{SHORTS_ORIGIN}/")
    return client


def _json_response(response: Any, operation: str) -> dict[str, Any]:
    try:
        response.raise_for_status()
        payload = response.json()
    except requests.RequestException as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        suffix = f" HTTP {status}" if status else ""
        raise AparatShortsUploadError(
            f"Aparat Shorts {operation} request failed{suffix}."
        ) from exc
    except (ValueError, TypeError, AttributeError) as exc:
        raise AparatShortsUploadError(
            f"Aparat Shorts {operation} response was not valid JSON."
        ) from exc
    if not isinstance(payload, dict):
        raise AparatShortsUploadError(
            f"Aparat Shorts {operation} response had an unexpected shape."
        )
    status = str(payload.get("status") or "").lower()
    if status not in {"ok", "success"}:
        # Do not echo server messages: they may contain private values.
        raise AparatShortsUploadError(
            f"Aparat Shorts rejected the {operation} request."
        )
    return payload


def _general_configuration(payload: Mapping[str, Any]) -> dict[str, Any]:
    data = payload.get("data")
    if not isinstance(data, dict):
        raise AparatShortsUploadError("Aparat Shorts upload configuration is missing.")
    for key in (
        "general_configuration",
        "generalConfiguration",
        "general_configurations",
        "generalConfigurations",
    ):
        candidate = data.get(key)
        if isinstance(candidate, dict):
            return candidate
        if isinstance(candidate, list) and candidate and isinstance(candidate[0], dict):
            return candidate[0]
    raise AparatShortsUploadError("Aparat Shorts media constraints are missing.")


def _numeric_pair(value: Any, field: str, *, integer: bool = False) -> tuple[Any, Any]:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise AparatShortsUploadError(f"Aparat Shorts {field} range is malformed.")
    try:
        low, high = (int(value[0]), int(value[1])) if integer else (float(value[0]), float(value[1]))
    except (TypeError, ValueError, OverflowError) as exc:
        raise AparatShortsUploadError(f"Aparat Shorts {field} range is malformed.") from exc
    if low <= 0 or high < low:
        raise AparatShortsUploadError(f"Aparat Shorts {field} range is invalid.")
    return low, high


def read_upload_criteria(
    cookie_header: str,
    *,
    session: requests.Session | None = None,
    timeout: tuple[float, float] = (10, 30),
) -> ShortsUploadCriteria:
    """Read authenticated account eligibility and safe media limits (GET only)."""
    client = _session(cookie_header, session)
    payload = _json_response(
        client.get(CRITERIA_URL, timeout=timeout),
        "upload criteria",
    )
    data = payload.get("data")
    data = data if isinstance(data, dict) else {}
    permissions = data.get("permissions")
    permissions = permissions if isinstance(permissions, dict) else {}
    can_upload = permissions.get("can_upload", permissions.get("canUpload"))
    if not isinstance(can_upload, bool):
        raise AparatShortsUploadError("Aparat Shorts upload permission is unknown.")

    config = _general_configuration(payload)
    upload_url = str(config.get("video_upload_url") or "").strip()
    # Do not persist or expose signed query strings from the upload URL.
    from urllib.parse import urlsplit
    parts = urlsplit(upload_url)
    if (
        parts.scheme != "https"
        or parts.hostname != "shorts.aparat.com"
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
        or parts.path.rstrip("/") != "/upload/files"
    ):
        raise AparatShortsUploadError("Aparat Shorts returned an untrusted upload URL.")

    aspect_ratios = config.get("video_aspect_ratios")
    if not isinstance(aspect_ratios, list) or not aspect_ratios:
        primary = config.get("video_aspect_ratio")
        aspect_ratios = [primary] if isinstance(primary, str) else []
    aspect_ratios = tuple(
        str(item).strip() for item in aspect_ratios if str(item).strip()
    )
    if not aspect_ratios:
        raise AparatShortsUploadError("Aparat Shorts supported aspect ratios are missing.")

    return ShortsUploadCriteria(
        can_upload=can_upload,
        video_upload_url=upload_url,
        chunk_size=int(config.get("video_chunk_size") or 0),
        max_video_size=int(config.get("video_size_maximum") or 0),
        duration_range=_numeric_pair(config.get("video_duration_range"), "duration"),
        width_range=_numeric_pair(config.get("video_width_range"), "width", integer=True),
        height_range=_numeric_pair(config.get("video_height_range"), "height", integer=True),
        fps_maximum=float(config.get("video_fps_maximum") or 0),
        aspect_ratios=aspect_ratios,
        cover_size_range=_numeric_pair(config.get("cover_size_range"), "cover size", integer=True),
    )


def get_shorts_access_token(
    cookie_header: str,
    *,
    session: requests.Session | None = None,
    timeout: tuple[float, float] = (10, 30),
) -> str:
    """Read the app-issued Shorts API access token without logging its value."""
    client = _session(cookie_header, session)
    payload = _json_response(client.get(CONFIGS_URL, timeout=timeout), "Shorts config")
    data = payload.get("data")
    data = data if isinstance(data, dict) else {}
    smarties = data.get("smarties")
    smarties = smarties if isinstance(smarties, dict) else {}
    token = smarties.get("token")
    token = token if isinstance(token, dict) else {}
    access_token = token.get("access_token")
    if not isinstance(access_token, str) or not access_token.strip():
        raise AparatShortsUploadError("Aparat Shorts access token is missing.")
    return access_token.strip()


def probe_media(video_path: str | Path, *, timeout_seconds: int = 30) -> dict[str, Any]:
    """Run ffprobe and return parsed metadata; never invokes a shell."""
    path = Path(video_path)
    if not path.is_file() or path.stat().st_size <= 0:
        raise AparatShortsUploadError("The Shorts video file is missing or empty.")
    executable = shutil.which("ffprobe")
    if not executable:
        raise AparatShortsUploadError("ffprobe is not installed on this runner.")
    try:
        result = subprocess.run(
            [
                executable,
                "-v", "error",
                "-show_format",
                "-show_streams",
                "-of", "json",
                str(path),
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=max(1, int(timeout_seconds)),
        )
        payload = json.loads(result.stdout)
    except (subprocess.SubprocessError, OSError, json.JSONDecodeError) as exc:
        raise AparatShortsUploadError("ffprobe could not inspect the Shorts video.") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("streams"), list):
        raise AparatShortsUploadError("ffprobe returned incomplete media metadata.")
    return payload


def request_conversion_plan(
    video_path: str | Path,
    cookie_header: str,
    *,
    session: requests.Session | None = None,
    timeout: tuple[float, float] = (10, 90),
) -> list[str]:
    """Request the app's FFmpeg parameters; this does not upload or publish media."""
    client = _session(cookie_header, session)
    criteria = read_upload_criteria(cookie_header, session=client, timeout=timeout)
    if not criteria.can_upload:
        raise AparatShortsUploadError("The authenticated Aparat account is not permitted to upload Shorts.")
    bearer_token = _user_bearer_token(cookie_header)
    ffprobe_data = probe_media(video_path)
    encoded_probe = json.dumps(ffprobe_data, ensure_ascii=False, separators=(",", ":"))
    headers = {
        "Authorization": f"Bearer {bearer_token}",
        "Accept": "application/json",
        "Content-Type": "application/json; charset=utf-8",
    }
    # The official app model serializes ffProbeResult as the JSON key
    # ffprobe_result and declares its value as a JSON string.
    response = client.post(
        CONVERT_COMMAND_URL,
        json={"ffprobe_result": encoded_probe},
        headers=headers,
        timeout=timeout,
    )
    payload = _json_response(response, "media conversion")
    data = payload.get("data")
    data = data if isinstance(data, dict) else {}
    params = data.get("ffmpeg_params")
    if (
        not isinstance(params, list)
        or not params
        or any(not isinstance(item, str) or not item for item in params)
    ):
        raise AparatShortsUploadError("Aparat Shorts returned an invalid conversion plan.")
    return params
