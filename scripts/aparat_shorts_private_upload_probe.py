#!/usr/bin/env python3
"""One-shot private Aparat Shorts upload smoke test.

This script uploads a converted video using the Shorts TUS endpoint and uploads
a cover image, but deliberately does NOT call POST /api/v1/posts. The media
therefore is not published to the public Shorts feed by this script.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests

ROOT = Path(__file__).resolve().parents[1]
INPUT = ROOT / "artifacts/aparat-shorts-sample/dayan-aparat-shorts-sample.mp4"
OUT_DIR = ROOT / "artifacts/aparat-shorts-tus-private-test"
OUTPUT = OUT_DIR / "converted-short.mp4"
COVER = OUT_DIR / "cover.jpg"
RESULT = OUT_DIR / "private-upload-result.json"
API = "https://shorts.aparat.com/api/v1"
SHORTS_ORIGIN = "https://shorts.aparat.com"
UA = "okhttp/5.1.0"
APP_USER_AGENT = '{"an":"Aparat"}'


def safe_json(response: requests.Response) -> dict:
    try:
        value = response.json()
    except (ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def redact_text(value: object, limit: int = 300) -> str:
    text = str(value or "")
    text = re.sub(r"(?i)(bearer\\s+)[A-Za-z0-9._~-]+", r"\\1[redacted]", text)
    text = re.sub(r"(?i)(AuthV1\\s*[=:]\\s*)[^;\\s]+", r"\\1[redacted]", text)
    text = re.sub(r"(?i)(token|cookie|authorization)\\s*[=:]\\s*[^,;\\s]+", r"\\1=[redacted]", text)
    return re.sub(r"[\x00-\x1f\x7f]+", " ", text)[:limit]


def safe_error(payload: dict) -> str:
    value = payload.get("errors") or payload.get("message") or payload.get("error") or ""
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False)
    return redact_text(value)


def headers(cookie: str) -> dict[str, str]:
    return {
        "Cookie": cookie,
        "User-Agent": UA,
        "UserAgent": APP_USER_AGENT,
        "Accept": "application/json, text/plain, */*",
        "Origin": SHORTS_ORIGIN,
        "Referer": SHORTS_ORIGIN + "/",
    }


def get_cookie() -> str:
    value = os.getenv("APARAT_COOKIE_HEADER", "").strip()
    if "\r" in value or "\n" in value:
        raise RuntimeError("APARAT_COOKIE_HEADER must be a single line")
    if value and "AuthV1=" not in value and value.count(".") == 2 and ";" not in value and "=" not in value and not any(c.isspace() for c in value):
        value = "AuthV1=" + value
    if "AuthV1=" not in value:
        raise RuntimeError("A valid Aparat AuthV1 cookie is not configured")
    return value


def run(cmd: list[str], stage: str) -> None:
    try:
        proc = subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=300)
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or "")[-1200:]
        raise RuntimeError(f"{stage} failed: {detail}") from None
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"{stage} unavailable ({type(exc).__name__})") from None


def get_smarties_token(session: requests.Session) -> dict:
    """Get the Shorts app's short-lived Smarties token without logging or persisting it."""
    response = session.get(f"{API}/configs", timeout=(10, 30))
    response.raise_for_status()
    payload = safe_json(response)
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    smarties = data.get("smarties") if isinstance(data.get("smarties"), dict) else {}
    token_data = smarties.get("token") if isinstance(smarties.get("token"), dict) else {}
    access_token = str(token_data.get("access_token") or "").strip()
    if str(payload.get("status") or "").lower() not in ("ok", "success") or not access_token:
        raise RuntimeError(
            "Aparat Shorts Smarties token was not issued: "
            + safe_error(payload)
        )
    session.headers["X-API-Key"] = "Bearer " + access_token
    # Return only safe facts; never expose or store either token.
    return {
        "token_present": True,
        "token_length": len(access_token),
        "refresh_token_present": bool(token_data.get("refresh_token")),
        "device_claims": (
            json.loads(
                base64.urlsafe_b64decode(
                    access_token.split(".")[1] + "=" * (-len(access_token.split(".")[1]) % 4)
                )
            )
            if access_token.count(".") == 2
            else {}
        ),
    }


def resolve_user(session: requests.Session) -> dict:
    response = session.get(
        "https://www.aparat.com/api/fa/v1/user/video/videos",
        timeout=(10, 30),
    )
    response.raise_for_status()
    payload = safe_json(response)
    usernames: set[str] = set()

    def walk(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if str(key).lower() in {"username", "user_name"} and isinstance(child, str):
                    candidate = child.strip().lstrip("@")
                    if candidate:
                        usernames.add(candidate)
                walk(child)
        elif isinstance(value, list):
            for child in value[:200]:
                walk(child)

    walk(payload)
    candidates = sorted(usernames)
    if "OfferChin" not in candidates:
        raise RuntimeError("Authenticated Aparat account identity did not match @OfferChin")
    return {"username": "OfferChin", "username_candidates": candidates[:10]}


def get_short_criteria(session: requests.Session) -> dict:
    response = session.get(f"{API}/upload/criteria-and-permission", timeout=(10, 30))
    response.raise_for_status()
    payload = safe_json(response)
    if str(payload.get("status") or "").lower() != "ok":
        raise RuntimeError("Aparat Shorts criteria endpoint did not return status=ok")
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    permissions = data.get("permissions") if isinstance(data.get("permissions"), dict) else {}
    config = data.get("general_configurations") if isinstance(data.get("general_configurations"), dict) else {}
    if permissions.get("can_upload") is not True:
        raise RuntimeError("Aparat did not confirm Shorts upload permission")
    upload_url = str(config.get("video_upload_url") or "").strip()
    parts = urlsplit(upload_url)
    if parts.scheme != "https" or parts.hostname != "shorts.aparat.com" or parts.path != "/upload/files":
        raise RuntimeError("Aparat returned an unexpected Shorts TUS upload URL")
    return {
        "upload_url": upload_url,
        "upload_host": parts.hostname,
        "upload_path": parts.path,
        "chunk_size": int(config.get("video_chunk_size") or 0),
        "max_video_bytes": int(config.get("video_size_maximum") or 0),
        "max_fps": int(config.get("video_fps_maximum") or 0),
        "aspect_ratios": config.get("video_aspect_ratios") or [],
        "duration_range": config.get("video_duration_range") or [],
        "width_range": config.get("video_width_range") or [],
        "height_range": config.get("video_height_range") or [],
    }


def probe_convert(session: requests.Session, video: Path) -> list[str]:
    ffprobe = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_format", "-show_streams",
            "-of", "json", str(video),
        ],
        check=True, capture_output=True, text=True, timeout=30,
    )
    response = session.post(
        f"{API}/upload/convert-command",
        json={"ffprobe_result": ffprobe.stdout},
        timeout=(10, 60),
    )
    response.raise_for_status()
    payload = safe_json(response)
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    params = data.get("ffmpeg_params")
    if str(payload.get("status") or "").lower() != "ok" or not isinstance(params, list) or not params:
        raise RuntimeError("Aparat Shorts conversion command returned no FFmpeg parameters: " + safe_error(payload))
    clean = [str(x) for x in params]
    if "-vf" in clean:
        i = clean.index("-vf")
        if i + 1 < len(clean):
            clean[i + 1] = clean[i + 1].rstrip(",")
    return clean


def validate_mp4(video: Path, criteria: dict) -> dict:
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(video)],
        check=True, capture_output=True, text=True, timeout=30,
    )
    data = json.loads(probe.stdout)
    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    video_stream = next((x for x in streams if x.get("codec_type") == "video"), None)
    if not video_stream:
        raise RuntimeError("Converted MP4 has no video stream")
    width, height = int(video_stream.get("width") or 0), int(video_stream.get("height") or 0)
    duration = float(fmt.get("duration") or 0)
    size = video.stat().st_size
    fps_text = str(video_stream.get("avg_frame_rate") or "0/1")
    try:
        a, b = fps_text.split("/", 1)
        fps = float(a) / max(float(b), 1.0)
    except Exception:
        fps = 0.0
    if size <= 0 or size > criteria["max_video_bytes"]:
        raise RuntimeError("Converted MP4 size is outside Aparat's published limit")
    if not (3 <= duration <= 300):
        raise RuntimeError("Converted MP4 duration is outside Aparat's published limit")
    if not (480 <= width <= 1080 and 480 <= height <= 1920 and fps <= 30.001):
        raise RuntimeError("Converted MP4 dimensions or frame rate are outside Aparat's published limits")
    ratio = min(width, height) / max(width, height)
    expected_vertical = abs(ratio - (9 / 16)) < 0.01
    if not expected_vertical:
        raise RuntimeError(f"Converted MP4 is not vertical 9:16 ({width}x{height})")
    return {
        "size_bytes": size,
        "sha256": hashlib.sha256(video.read_bytes()).hexdigest(),
        "duration_seconds": round(duration, 3),
        "width": width,
        "height": height,
        "fps": round(fps, 3),
        "video_codec": video_stream.get("codec_name"),
        "audio_codec": next((x.get("codec_name") for x in streams if x.get("codec_type") == "audio"), None),
    }


def tus_create_and_upload(session: requests.Session, url: str, video: Path, chunk_size: int) -> dict:
    if chunk_size != 2 * 1024 * 1024:
        raise RuntimeError(f"Unexpected TUS chunk size returned by Aparat: {chunk_size}")
    metadata = (
        "filename " + base64.b64encode(video.name.encode()).decode("ascii")
        + ",filetype " + base64.b64encode(b"video/mp4").decode("ascii")
    )
    tus_headers = {
        "Tus-Resumable": "1.0.0",
        "Upload-Length": str(video.stat().st_size),
        "Upload-Metadata": metadata,
    }
    # Match the official app: an empty POST with only TUS protocol and metadata
    # headers. It does not send an application/offset+octet-stream body type here.
    response = session.post(url, headers=tus_headers, data=b"", timeout=(15, 60))
    if not 200 <= response.status_code < 300:
        payload = safe_json(response)
        location_header = str(response.headers.get("Location") or "")
        location_path = urlsplit(urljoin(url, location_header)).path if location_header else ""
        body_hint = redact_text(response.text[:800], 240) if not payload else ""
        raise RuntimeError(
            f"TUS create failed with HTTP {response.status_code}: "
            f"{safe_error(payload) or body_hint or 'provider returned no safe error body'}; "
            f"location_present={bool(location_path)}; location_path={location_path[:120]}; "
            f"history_count={len(response.history)}"
        )
    location = str(response.headers.get("Location") or "").strip()
    if not location:
        raise RuntimeError("TUS create response did not include Location")
    absolute_location = urljoin(url, location)
    loc = urlsplit(absolute_location)
    if loc.scheme != "https" or loc.hostname != "shorts.aparat.com" or not loc.path.startswith("/upload/files/"):
        raise RuntimeError("Aparat returned an untrusted TUS Location")
    tus_headers.pop("Upload-Length", None)
    tus_headers.pop("Upload-Metadata", None)
    tus_headers.pop("Content-Length", None)
    tus_headers.pop("Content-Type", None)

    head = session.head(absolute_location, headers={"Tus-Resumable": "1.0.0"}, timeout=(10, 30))
    if head.status_code not in (200, 204):
        raise RuntimeError(f"TUS HEAD failed with HTTP {head.status_code}")
    try:
        offset = int(head.headers.get("Upload-Offset") or 0)
        total = int(head.headers.get("Upload-Length") or video.stat().st_size)
    except (TypeError, ValueError):
        raise RuntimeError("TUS HEAD did not return valid upload offsets")
    if offset != 0 or total != video.stat().st_size:
        raise RuntimeError("TUS resource did not start at offset zero with the expected length")

    sent = 0
    with video.open("rb") as handle:
        while sent < total:
            chunk = handle.read(min(chunk_size, total - sent))
            if not chunk:
                raise RuntimeError("Unexpected EOF while sending TUS chunks")
            patch_headers = {
                "Tus-Resumable": "1.0.0",
                "Upload-Offset": str(sent),
                "Content-Type": "application/offset+octet-stream",
            }
            patch = session.patch(
                absolute_location,
                headers=patch_headers,
                data=chunk,
                timeout=(15, 180),
            )
            if patch.status_code != 204:
                payload = safe_json(patch)
                raise RuntimeError(
                    f"TUS PATCH failed at offset {sent} with HTTP {patch.status_code}: "
                    + (safe_error(payload) or "provider returned no safe JSON error")
                )
            try:
                new_offset = int(patch.headers.get("Upload-Offset") or -1)
            except (TypeError, ValueError):
                new_offset = -1
            if new_offset != sent + len(chunk):
                raise RuntimeError("TUS server returned an unexpected Upload-Offset")
            sent = new_offset

    final_head = session.head(
        absolute_location,
        headers={"Tus-Resumable": "1.0.0"},
        timeout=(10, 30),
    )
    final_head.raise_for_status()
    final_offset = int(final_head.headers.get("Upload-Offset") or -1)
    if final_offset != total:
        raise RuntimeError("TUS upload did not reach the full file length")

    # The file identifier is private upload state; keep it in the artifact, never in logs.
    media_id = loc.path.rstrip("/").rsplit("/", 1)[-1]
    if not media_id:
        raise RuntimeError("TUS Location did not contain a media identifier")
    metadata_response = str(final_head.headers.get("Upload-Metadata") or "")
    return {
        "status": "uploaded_private_not_published",
        "upload_url_path": loc.path,
        "media_id": media_id,
        "media_id_source": "tus_location_last_path_segment",
        "bytes_uploaded": sent,
        "final_upload_offset": final_offset,
        "upload_metadata_header_present": bool(metadata_response),
        "tus_resumable": final_head.headers.get("Tus-Resumable"),
        "public_post_created": False,
    }


def upload_cover(session: requests.Session, video: Path) -> dict:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    run(
        [
            "ffmpeg", "-y", "-ss", "1.0", "-i", str(video),
            "-frames:v", "1", "-vf", "scale=720:1280:force_original_aspect_ratio=decrease,pad=720:1280:(ow-iw)/2:(oh-ih)/2",
            "-q:v", "2", str(COVER),
        ],
        "cover extraction",
    )
    if not COVER.is_file() or COVER.stat().st_size <= 0 or COVER.stat().st_size > 10_000_000:
        raise RuntimeError("Generated Shorts cover is invalid or too large")
    url = f"{API}/upload/cover"
    last_error = ""
    for field in ("file", "cover"):
        with COVER.open("rb") as handle:
            response = session.post(
                url,
                files={field: (COVER.name, handle, "image/jpeg")},
                timeout=(15, 90),
            )
        payload = safe_json(response)
        if response.status_code in (200, 201) and str(payload.get("status") or "").lower() in ("ok", "success"):
            data = payload.get("data")
            if isinstance(data, dict):
                attrs = data.get("attributes") if isinstance(data.get("attributes"), dict) else data
                cover_id = attrs.get("id") or attrs.get("cover_id") or attrs.get("coverId")
            elif isinstance(data, list) and data and isinstance(data[0], dict):
                cover_id = data[0].get("id") or data[0].get("cover_id")
            else:
                cover_id = None
            if cover_id is None:
                raise RuntimeError("Aparat accepted the cover but returned no cover ID")
            return {
                "cover_id": str(cover_id),
                "cover_bytes": COVER.stat().st_size,
                "field_name": field,
                "status": "uploaded_private_cover_not_published",
            }
        last_error = f"field={field} http={response.status_code} {safe_error(payload)}"
    raise RuntimeError("Aparat cover upload failed: " + last_error)


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if not INPUT.is_file() or INPUT.stat().st_size <= 0:
        raise RuntimeError(f"Expected sample video was not found: {INPUT}")

    cookie = get_cookie()
    session = requests.Session()
    session.headers.update(headers(cookie))

    account = resolve_user(session)
    smarties = get_smarties_token(session)
    criteria = get_short_criteria(session)
    if criteria["chunk_size"] <= 0 or criteria["max_video_bytes"] <= 0:
        raise RuntimeError("Aparat Shorts upload limits were incomplete")

    ffmpeg_params = probe_convert(session, INPUT)
    converted_params = OUTPUT
    run(
        ["ffmpeg", "-y", "-i", str(INPUT), *ffmpeg_params, str(converted_params)],
        "Aparat-matched FFmpeg conversion",
    )
    media_info = validate_mp4(converted_params, criteria)

    # Read-only capability probe before any TUS creation.
    options = session.options(criteria["upload_url"], timeout=(10, 30))
    print("TUS_OPTIONS_RESULT " + json.dumps({
        "http": options.status_code,
        "tus_version": options.headers.get("Tus-Version"),
        "tus_extension": options.headers.get("Tus-Extension"),
        "tus_max_size": options.headers.get("Tus-Max-Size"),
        "allow": options.headers.get("Allow"),
        "host": criteria["upload_host"],
        "path": urlsplit(criteria["upload_url"]).path,
    }, ensure_ascii=False, sort_keys=True))

    tus = tus_create_and_upload(
        session,
        criteria["upload_url"],
        converted_params,
        criteria["chunk_size"],
    )
    cover = upload_cover(session, converted_params)

    safe_criteria = {key: value for key, value in criteria.items() if key != "upload_url"}
    result = {
        "account": account,
        "smarties_auth": {key: value for key, value in smarties.items() if key != "device_claims"},
        "criteria": safe_criteria,
        "media": media_info,
        "private_tus_upload": tus,
        "private_cover_upload": cover,
        "public_post_created": False,
        "public_shorts_feed_checked": False,
    }
    RESULT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("SHORTS_PRIVATE_UPLOAD_RESULT " + json.dumps({
        "account": account["username"],
        "smarties_token_present": smarties["token_present"],
        "video_bytes": media_info["size_bytes"],
        "duration_seconds": media_info["duration_seconds"],
        "dimensions": f'{media_info["width"]}x{media_info["height"]}',
        "tus_bytes_uploaded": tus["bytes_uploaded"],
        "tus_offset_verified": tus["final_upload_offset"] == tus["bytes_uploaded"],
        "cover_uploaded": cover["status"].startswith("uploaded"),
        "public_post_created": False,
        "media_id_stored_in_artifact": True,
    }, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"SHORTS_PRIVATE_UPLOAD_FAILED stage={type(exc).__name__} detail={str(exc)[:500]}", file=sys.stderr)
        raise SystemExit(1)
