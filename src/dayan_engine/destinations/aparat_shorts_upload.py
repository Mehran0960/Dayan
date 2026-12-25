"""Experimental Aparat Shorts conversion, TUS, cover and publication client.

The module is isolated from the ordinary Aparat uploader. Shorts endpoints are
private app endpoints, not a supported public API, and may change at any time.
Public post creation is a separate one-shot call with no automatic retry.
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
CONVERT_COMMAND_URL = f"{SHORTS_ORIGIN}/api/v1/upload/convert-command"
USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Mobile Safari/537.36"
)


class AparatShortsUploadError(RuntimeError):
    """Safe, structured Shorts API error; never stores raw response bodies."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "aparat_shorts_error",
        http_status: int | None = None,
        api_status: str | None = None,
        submission_started: bool | None = None,
        diagnostics: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = str(code or "aparat_shorts_error")[:100]
        self.http_status = (
            int(http_status) if http_status is not None else None
        )
        self.api_status = str(api_status or "")[:40] or None
        self.submission_started = submission_started
        self.diagnostics = diagnostics or {}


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


def _safe_response_diagnostics(payload: Any) -> dict[str, Any]:
    """Extract validation field names/codes only; never retain raw body values."""
    if not isinstance(payload, dict):
        return {"response_shape": type(payload).__name__}
    safe: dict[str, Any] = {
        "response_keys": sorted(str(key)[:80] for key in payload.keys())[:20]
    }
    status = payload.get("status")
    if isinstance(status, (str, int, float, bool)):
        safe["api_status"] = str(status)[:40]
    for key in ("errors", "error", "validation_errors"):
        value = payload.get(key)
        if isinstance(value, dict):
            fields: dict[str, Any] = {}
            for field, messages in list(value.items())[:12]:
                field_name = str(field)[:80]
                if any(marker in field_name.lower() for marker in ("token", "cookie", "auth", "secret", "password", "url")):
                    fields[field_name] = "[redacted]"
                elif isinstance(messages, list):
                    fields[field_name] = [
                        str(item)[:160]
                        for item in messages[:4]
                        if isinstance(item, (str, int, float, bool))
                    ]
                elif isinstance(messages, (str, int, float, bool)) or messages is None:
                    fields[field_name] = str(messages)[:160]
                else:
                    fields[field_name] = type(messages).__name__
            safe[key] = fields
        elif isinstance(value, list):
            safe[key] = [
                str(item)[:160]
                for item in value[:8]
                if isinstance(item, (str, int, float, bool))
            ]
        elif isinstance(value, str):
            safe[key] = value[:160]
    return safe


def _json_response(response: Any, operation: str) -> dict[str, Any]:
    http_status = getattr(response, "status_code", None)
    try:
        http_status = int(http_status) if http_status is not None else None
    except (TypeError, ValueError, OverflowError):
        http_status = None

    try:
        payload = response.json()
    except (ValueError, TypeError, AttributeError) as exc:
        submitted = True if operation == "Shorts post creation" else None
        raise AparatShortsUploadError(
            f"Aparat Shorts {operation} response was not valid JSON.",
            code="shorts_response_invalid_json",
            http_status=http_status,
            submission_started=submitted,
        ) from exc

    if http_status is not None and http_status >= 400:
        submitted = None
        if operation == "Shorts post creation":
            submitted = False if 400 <= http_status < 500 else True
        diagnostics = _safe_response_diagnostics(payload)
        raise AparatShortsUploadError(
            f"Aparat Shorts {operation} request failed with HTTP {http_status}.",
            code=f"shorts_http_{http_status}",
            http_status=http_status,
            api_status=(
                str(payload.get("status") or "")[:40]
                if isinstance(payload, dict) else None
            ),
            submission_started=submitted,
            diagnostics=diagnostics,
        )

    if not isinstance(payload, dict):
        submitted = True if operation == "Shorts post creation" else None
        raise AparatShortsUploadError(
            f"Aparat Shorts {operation} response had an unexpected shape.",
            code="shorts_response_unexpected_shape",
            http_status=http_status,
            submission_started=submitted,
            diagnostics=_safe_response_diagnostics(payload),
        )

    api_status = str(payload.get("status") or "").strip().lower()
    if api_status not in {"ok", "success"}:
        submitted = False if operation == "Shorts post creation" else None
        raise AparatShortsUploadError(
            f"Aparat Shorts rejected the {operation} request.",
            code=f"shorts_api_rejected_{api_status or 'unknown'}",
            http_status=http_status,
            api_status=api_status or None,
            submission_started=submitted,
            diagnostics=_safe_response_diagnostics(payload),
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


def verify_authenticated_aparat_username(
    cookie_header: str,
    expected_username: str,
    *,
    session: requests.Session | None = None,
    timeout: tuple[float, float] = (10, 30),
) -> str:
    """Verify the authenticated long-form account identity before any write."""
    expected = str(expected_username or "").strip().lstrip("@")
    if not expected or any(ch.isspace() for ch in expected):
        raise ValueError("A valid expected Aparat username is required.")
    client = _session(cookie_header, session)
    response = client.get(
        "https://www.aparat.com/api/fa/v1/user/video/videos",
        headers={
            "Accept": "application/json",
            "Origin": "https://www.aparat.com",
            "Referer": "https://www.aparat.com/uploadvideo",
        },
        timeout=timeout,
    )
    try:
        response.raise_for_status()
        payload = response.json()
    except requests.RequestException as exc:
        raise AparatShortsUploadError("Could not verify the authenticated Aparat account.") from exc
    except (ValueError, TypeError, AttributeError) as exc:
        raise AparatShortsUploadError("Aparat account verification returned invalid JSON.") from exc
    candidates: set[str] = set()

    def collect(value: Any) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                if str(key).lower() in {"username", "user_name"} and isinstance(child, str):
                    candidate = child.strip().lstrip("@")
                    if candidate:
                        candidates.add(candidate)
                collect(child)
        elif isinstance(value, list):
            for child in value[:200]:
                collect(child)

    collect(payload)
    if len(candidates) != 1 or next(iter(candidates)).casefold() != expected.casefold():
        raise AparatShortsUploadError("Authenticated Aparat account does not match the configured Shorts destination.")
    return expected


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


@dataclass(frozen=True)
class TusUploadResult:
    server_file_id: int
    bytes_uploaded: int
    sha256: str


def _tus_location(base_url: str, location: str) -> tuple[str, int]:
    from urllib.parse import urljoin, urlsplit

    value = str(location or "").strip()
    if not value:
        raise AparatShortsUploadError("Aparat TUS response did not include a file location.")
    target = urljoin(base_url, value)
    parsed = urlsplit(target)
    base = urlsplit(base_url)
    if (
        parsed.scheme != "https"
        or parsed.hostname != base.hostname
        or parsed.username
        or parsed.password
        or parsed.fragment
        or not parsed.path.startswith(base.path.rstrip("/") + "/")
    ):
        raise AparatShortsUploadError("Aparat TUS returned an untrusted file location.")
    tail = [part for part in parsed.path.split("/") if part]
    if len(tail) < 3 or tail[-2] != "files":
        raise AparatShortsUploadError("Aparat TUS file location has an unexpected path.")
    numeric = tail[-1].split("+", 1)[0]
    if not numeric.isdigit() or int(numeric) <= 0:
        raise AparatShortsUploadError("Aparat TUS file location has no numeric media ID.")
    return target, int(numeric)


def _tus_headers(cookie_header: str) -> dict[str, str]:
    return {
        "Cookie": _cookie_header(cookie_header),
        "Authorization": f"Bearer {_user_bearer_token(cookie_header)}",
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
        "Origin": SHORTS_ORIGIN,
        "Referer": f"{SHORTS_ORIGIN}/",
    }


def upload_video_tus(
    video_path: str | Path,
    criteria: ShortsUploadCriteria,
    cookie_header: str,
    *,
    session: requests.Session | None = None,
    timeout: tuple[float, float] = (15, 120),
) -> TusUploadResult:
    """Upload a converted video using the app's TUS protocol.

    The create request is intentionally never retried automatically: if its
    result is ambiguous, a caller must reconcile it before creating another
    upload and risking an orphaned duplicate object.
    """
    import base64
    import hashlib

    path = Path(video_path)
    if not path.is_file() or path.stat().st_size <= 0:
        raise AparatShortsUploadError("The converted Shorts video is missing or empty.")
    size = path.stat().st_size
    if not criteria.can_upload:
        raise AparatShortsUploadError("The authenticated Aparat account is not permitted to upload Shorts.")
    if criteria.chunk_size <= 0 or criteria.max_video_size <= 0:
        raise AparatShortsUploadError("Aparat Shorts returned invalid TUS upload limits.")
    if size > criteria.max_video_size:
        raise AparatShortsUploadError("The converted Shorts video exceeds Aparat's maximum size.")

    client = _session(cookie_header, session)
    auth = _tus_headers(cookie_header)
    filename = path.name.encode("utf-8")
    metadata = "filename " + base64.b64encode(filename).decode("ascii")
    create_headers = {
        **auth,
        "Tus-Resumable": "1.0.0",
        "Upload-Length": str(size),
        "Upload-Metadata": metadata,
    }
    try:
        # Do not let requests follow a redirect to a different host.
        created = client.post(
            criteria.video_upload_url,
            headers=create_headers,
            timeout=timeout,
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        raise AparatShortsUploadError(
            "Aparat TUS create request ended ambiguously; reconcile before retrying."
        ) from exc
    if not 200 <= int(created.status_code) < 300:
        raise AparatShortsUploadError(
            f"Aparat TUS create request failed with HTTP {created.status_code}."
        )
    location, media_id = _tus_location(
        criteria.video_upload_url,
        created.headers.get("Location", ""),
    )

    def read_offset() -> int:
        try:
            response = client.head(
                location,
                headers={**auth, "Tus-Resumable": "1.0.0"},
                timeout=timeout,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise AparatShortsUploadError("Aparat TUS could not confirm the current upload offset.") from exc
        if not 200 <= int(response.status_code) < 300:
            raise AparatShortsUploadError(
                f"Aparat TUS offset check failed with HTTP {response.status_code}."
            )
        raw = response.headers.get("Upload-Offset")
        try:
            offset = int(raw)
        except (TypeError, ValueError) as exc:
            raise AparatShortsUploadError("Aparat TUS returned an invalid upload offset.") from exc
        if offset < 0 or offset > size:
            raise AparatShortsUploadError("Aparat TUS returned an out-of-range upload offset.")
        return offset

    offset = read_offset()
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        # Hash the complete file independently of the resume offset.
        while True:
            block = stream.read(1024 * 1024)
            if not block:
                break
            digest.update(block)
        stream.seek(offset)
        while offset < size:
            chunk = stream.read(min(criteria.chunk_size, size - offset))
            if not chunk:
                raise AparatShortsUploadError("The local Shorts file ended before its declared size.")
            patch_headers = {
                **auth,
                "Tus-Resumable": "1.0.0",
                "Upload-Offset": str(offset),
                "Content-Type": "application/offset+octet-stream",
                "Expect": "100-continue",
            }
            try:
                response = client.patch(
                    location,
                    data=chunk,
                    headers=patch_headers,
                    timeout=timeout,
                    allow_redirects=False,
                )
            except requests.RequestException:
                # A timed-out PATCH may have been committed. Never resend at
                # a stale offset; read HEAD and resume from server truth.
                server_offset = read_offset()
                if server_offset <= offset:
                    raise AparatShortsUploadError(
                        "Aparat TUS PATCH outcome is unclear; upload was not blindly retried."
                    )
                offset = server_offset
                stream.seek(offset)
                continue
            if not 200 <= int(response.status_code) < 300:
                raise AparatShortsUploadError(
                    f"Aparat TUS chunk upload failed with HTTP {response.status_code}."
                )
            raw_offset = response.headers.get("Upload-Offset")
            try:
                next_offset = int(raw_offset)
            except (TypeError, ValueError) as exc:
                raise AparatShortsUploadError("Aparat TUS chunk response omitted a valid offset.") from exc
            expected = offset + len(chunk)
            if next_offset != expected:
                # Reconcile the server's committed offset rather than replaying
                # a chunk or accepting a truncated upload.
                server_offset = read_offset()
                if server_offset != expected:
                    raise AparatShortsUploadError("Aparat TUS server offset does not match the sent chunk.")
                next_offset = server_offset
            offset = next_offset

    if offset != size:
        raise AparatShortsUploadError("Aparat TUS upload did not reach the declared file size.")
    return TusUploadResult(
        server_file_id=media_id,
        bytes_uploaded=size,
        sha256=digest.hexdigest(),
    )


def validate_media_against_criteria(
    video_path: str | Path,
    criteria: ShortsUploadCriteria,
    *,
    timeout_seconds: int = 30,
) -> dict[str, Any]:
    """Fail closed when a local video does not satisfy the account's Shorts limits."""
    path = Path(video_path)
    if not path.is_file() or path.stat().st_size <= 0:
        raise AparatShortsUploadError("The Shorts video file is missing or empty.")
    if path.stat().st_size > criteria.max_video_size:
        raise AparatShortsUploadError("The Shorts video exceeds Aparat's maximum size.")
    data = probe_media(path, timeout_seconds=timeout_seconds)
    streams = data.get("streams")
    video = next(
        (item for item in streams if isinstance(item, dict) and item.get("codec_type") == "video"),
        None,
    ) if isinstance(streams, list) else None
    if not isinstance(video, dict):
        raise AparatShortsUploadError("The Shorts video has no valid video stream.")
    fmt = data.get("format") if isinstance(data.get("format"), dict) else {}
    try:
        duration = float(fmt.get("duration") or 0)
        width = int(video.get("width") or 0)
        height = int(video.get("height") or 0)
        rate = str(video.get("avg_frame_rate") or video.get("r_frame_rate") or "0/1")
        numerator, denominator = rate.split("/", 1)
        fps = float(numerator) / max(float(denominator), 1.0)
    except (TypeError, ValueError, ZeroDivisionError, OverflowError) as exc:
        raise AparatShortsUploadError("The Shorts video metadata is incomplete.") from exc

    min_duration, max_duration = criteria.duration_range
    min_width, max_width = criteria.width_range
    min_height, max_height = criteria.height_range
    if not min_duration <= duration <= max_duration:
        raise AparatShortsUploadError("The Shorts video duration is outside Aparat's allowed range.")
    if not min_width <= width <= max_width or not min_height <= height <= max_height:
        raise AparatShortsUploadError("The Shorts video dimensions are outside Aparat's allowed range.")
    if fps <= 0 or fps > criteria.fps_maximum + 0.01:
        raise AparatShortsUploadError("The Shorts video frame rate exceeds Aparat's allowed maximum.")
    ratio = width / height
    accepted = []
    for value in criteria.aspect_ratios:
        try:
            w, h = value.split(":", 1)
            accepted.append(float(w) / float(h))
        except (ValueError, ZeroDivisionError):
            continue
    if not accepted or min(abs(ratio - item) for item in accepted) > 0.015:
        raise AparatShortsUploadError("The Shorts video aspect ratio is not supported.")
    return {
        "duration_seconds": duration,
        "width": width,
        "height": height,
        "fps": fps,
        "aspect_ratio": f"{width}:{height}",
        "size_bytes": path.stat().st_size,
    }


def run_conversion(
    source_path: str | Path,
    output_path: str | Path,
    ffmpeg_params: list[str],
    *,
    timeout_seconds: int = 600,
) -> Path:
    """Apply the server-supplied FFmpeg argument vector without invoking a shell."""
    source = Path(source_path)
    output = Path(output_path)
    executable = shutil.which("ffmpeg")
    if not executable:
        raise AparatShortsUploadError("ffmpeg is not installed on this runner.")
    if not source.is_file() or source.stat().st_size <= 0:
        raise AparatShortsUploadError("The source Shorts video is missing or empty.")
    if source.resolve() == output.resolve():
        raise AparatShortsUploadError("The conversion output must not overwrite the source video.")
    if not isinstance(ffmpeg_params, list) or not ffmpeg_params or len(ffmpeg_params) > 200:
        raise AparatShortsUploadError("Aparat returned an invalid conversion parameter list.")
    if any(not isinstance(item, str) or not item or len(item) > 2000 for item in ffmpeg_params):
        raise AparatShortsUploadError("Aparat returned invalid conversion arguments.")
    # Output/input path overrides are never accepted from the service response.
    if any(item in {"-i", "-y", "-n", "-filter_complex_script"} for item in ffmpeg_params):
        raise AparatShortsUploadError("Aparat returned a conversion plan containing a blocked option.")
    output.parent.mkdir(parents=True, exist_ok=True)
    command = [executable, "-hide_banner", "-y", "-i", str(source), *ffmpeg_params, str(output)]
    try:
        subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            timeout=max(1, int(timeout_seconds)),
        )
    except subprocess.TimeoutExpired as exc:
        raise AparatShortsUploadError("Shorts video conversion timed out.") from exc
    except subprocess.CalledProcessError as exc:
        # Keep ffmpeg stderr out of logs: it may contain local paths or remote data.
        raise AparatShortsUploadError("Aparat's conversion plan failed to encode the Shorts video.") from exc
    if not output.is_file() or output.stat().st_size <= 0:
        raise AparatShortsUploadError("FFmpeg did not produce a converted Shorts video.")
    return output


def create_cover_image(
    video_path: str | Path,
    cover_path: str | Path,
    criteria: ShortsUploadCriteria,
    *,
    at_seconds: float = 1.0,
) -> Path:
    """Extract a clean JPEG cover frame within Aparat's configured size range."""
    source = Path(video_path)
    target = Path(cover_path)
    executable = shutil.which("ffmpeg")
    if not executable:
        raise AparatShortsUploadError("ffmpeg is not installed on this runner.")
    if not source.is_file() or source.stat().st_size <= 0:
        raise AparatShortsUploadError("The converted Shorts video is missing.")
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        subprocess.run(
            [
                executable, "-hide_banner", "-y",
                "-ss", str(max(0.0, float(at_seconds))),
                "-i", str(source),
                "-frames:v", "1",
                "-q:v", "2",
                "-f", "image2",
                str(target),
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (subprocess.SubprocessError, OSError, ValueError) as exc:
        raise AparatShortsUploadError("Could not extract an Aparat Shorts cover image.") from exc
    size = target.stat().st_size if target.is_file() else 0
    min_size, max_size = criteria.cover_size_range
    if not min_size <= size <= max_size:
        raise AparatShortsUploadError("The generated Shorts cover is outside Aparat's allowed size range.")
    return target


def upload_short_cover(
    cover_path: str | Path,
    criteria: ShortsUploadCriteria,
    cookie_header: str,
    *,
    session: requests.Session | None = None,
    timeout: tuple[float, float] = (10, 90),
) -> int:
    """Upload a JPEG cover and return its server-assigned cover ID."""
    path = Path(cover_path)
    if not path.is_file() or path.stat().st_size <= 0:
        raise AparatShortsUploadError("The Shorts cover image is missing or empty.")
    min_size, max_size = criteria.cover_size_range
    if not min_size <= path.stat().st_size <= max_size:
        raise AparatShortsUploadError("The Shorts cover image is outside Aparat's allowed size range.")
    client = _session(cookie_header, session)
    headers = {
        "Authorization": f"Bearer {_user_bearer_token(cookie_header)}",
        "Accept": "application/json",
    }
    try:
        with path.open("rb") as stream:
            response = client.post(
                f"{SHORTS_ORIGIN}/api/v1/upload/cover",
                files={"cover": (path.name, stream, "image/jpeg")},
                headers=headers,
                timeout=timeout,
                allow_redirects=False,
            )
    except requests.RequestException as exc:
        raise AparatShortsUploadError(
            "Aparat cover upload ended ambiguously; reconcile before retrying."
        ) from exc
    payload = _json_response(response, "cover upload")
    data = payload.get("data")
    data = data if isinstance(data, dict) else {}
    cover_id = data.get("id")
    try:
        cover_id = int(cover_id)
    except (TypeError, ValueError, OverflowError) as exc:
        raise AparatShortsUploadError("Aparat did not return a valid Shorts cover ID.") from exc
    if cover_id <= 0:
        raise AparatShortsUploadError("Aparat returned an invalid Shorts cover ID.")
    return cover_id


def create_short_post(
    *,
    server_file_id: int,
    cover_id: int,
    description: str,
    is_product: bool = True,
    comment_policy: str = "EVERYONE",
    cookie_header: str,
    session: requests.Session | None = None,
    timeout: tuple[float, float] = (10, 90),
) -> dict[str, Any]:
    """Create one public Shorts post. Call only after explicit one-shot publish approval.

    No automatic retry is performed: a timeout after request submission is
    ambiguous and must be reconciled via the public profile before any retry.
    """
    if isinstance(server_file_id, bool) or int(server_file_id) <= 0:
        raise ValueError("server_file_id must be a positive numeric media ID.")
    if isinstance(cover_id, bool) or int(cover_id) <= 0:
        raise ValueError("cover_id must be a positive numeric ID.")
    if comment_policy not in {"EVERYONE", "NOBODY"}:
        raise ValueError("comment_policy must be EVERYONE or NOBODY.")
    desc = str(description or "").strip()
    if not desc or len(desc) > 5000:
        raise ValueError("A non-empty Shorts description of at most 5000 characters is required.")
    client = _session(cookie_header, session)
    headers = {
        "Authorization": f"Bearer {_user_bearer_token(cookie_header)}",
        "Accept": "application/json",
        "Content-Type": "application/json; charset=utf-8",
    }
    payload = {
        "comment_policy": comment_policy,
        "is_product": bool(is_product),
        "description": desc,
        "media_ids": [str(int(server_file_id))],
        "cover_id": str(int(cover_id)),
    }
    try:
        response = client.post(
            f"{SHORTS_ORIGIN}/api/v1/posts",
            json=payload,
            headers=headers,
            timeout=timeout,
            allow_redirects=False,
        )
    except requests.RequestException as exc:
        raise AparatShortsUploadError(
            "Shorts post creation ended ambiguously; inspect the public profile before retrying.",
            code="shorts_post_network_ambiguous",
            submission_started=True,
        ) from exc
    result = _json_response(response, "Shorts post creation")
    return result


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
