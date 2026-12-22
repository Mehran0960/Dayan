#!/usr/bin/env python3
"""Upload a valid generated MP4 and both production cover assets to Rubino.

This is a transfer-only smoke test. It follows Dayan's 128 KiB chunk protocol,
verifies the owned OfferChin profile, and never invokes addPost or creates a post.
No auth values, upload URLs, file IDs, or upload tokens are printed.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlparse

CREDENTIALS = Path.home() / ".config" / "dayan-rubino-auth" / "credentials.json"
DEFAULT_API_HOST = "rubinog2c5.iranlms.ir"
API_HOST_PATTERN = re.compile(
    r"^rubinog2c(?:[0-9]|[1-7][0-9]|8[0-5])\.iranlms\.ir$",
    re.IGNORECASE,
)
UPLOAD_HOST_PATTERN = re.compile(r"^scs[0-9]+\.iranlms\.ir$", re.IGNORECASE)
BLOCK_SIZE = 128 * 1024
MAX_TEST_VIDEO_BYTES = 5 * 1024 * 1024


def load_auth() -> str:
    if not CREDENTIALS.is_file():
        raise FileNotFoundError("Local Rubino credentials were not found.")
    payload = json.loads(CREDENTIALS.read_text(encoding="utf-8"))
    auth = str(payload.get("auth") or "").strip()
    if not auth:
        raise ValueError("The local Rubino credential file has no auth value.")
    return auth


def extract_profiles(payload) -> list[dict]:
    found: list[dict] = []

    def walk(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key == "profiles" and isinstance(child, list):
                    found.extend(item for item in child if isinstance(item, dict))
                else:
                    walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(payload)
    return found


def ensure_ffmpeg() -> str:
    binary = shutil.which("ffmpeg")
    if binary:
        return binary
    pkg = shutil.which("pkg")
    if not pkg:
        raise RuntimeError("ffmpeg_not_installed")
    result = subprocess.run(
        [pkg, "install", "-y", "ffmpeg"],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError("ffmpeg_install_failed")
    binary = shutil.which("ffmpeg")
    if not binary:
        raise RuntimeError("ffmpeg_unavailable_after_install")
    return binary


def create_test_assets(directory: Path) -> tuple[Path, Path]:
    ffmpeg = ensure_ffmpeg()
    video = directory / "dayan-rubino-transfer-test.mp4"
    cover = directory / "dayan-rubino-transfer-test.jpg"

    make_video = subprocess.run(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "color=c=black:s=360x640:r=25:d=1",
            "-an", "-c:v", "libx264", "-preset", "ultrafast",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart",
            str(video),
        ],
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    if make_video.returncode != 0 or not video.is_file() or video.stat().st_size <= 512:
        raise RuntimeError("test_mp4_creation_failed")
    if video.stat().st_size > MAX_TEST_VIDEO_BYTES:
        raise RuntimeError("test_mp4_unexpectedly_large")

    make_cover = subprocess.run(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-ss", "0.5", "-i", str(video), "-frames:v", "1",
            "-q:v", "4", str(cover),
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if make_cover.returncode != 0 or not cover.is_file() or cover.stat().st_size <= 256:
        raise RuntimeError("test_cover_creation_failed")

    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        probe = subprocess.run(
            [
                ffprobe, "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=codec_name,width,height:format=duration",
                "-of", "json", str(video),
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if probe.returncode != 0:
            raise RuntimeError("test_mp4_validation_failed")
        metadata = json.loads(probe.stdout or "{}")
        streams = metadata.get("streams") or []
        if not streams or streams[0].get("codec_name") != "h264":
            raise RuntimeError("test_mp4_not_h264")
    return video, cover


async def upload_asset(
    upload_url: str,
    auth: str,
    file_id: str,
    upload_token: str,
    path: Path,
) -> dict:
    import aiohttp

    parsed = urlparse(upload_url)
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or not UPLOAD_HOST_PATTERN.fullmatch(host)
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
        or not file_id
        or not upload_token
    ):
        return {"uploaded": False, "status": None, "error": "invalid_upload_session"}

    size = path.stat().st_size
    if size <= 0:
        return {"uploaded": False, "status": None, "error": "empty_asset"}
    parts = (size + BLOCK_SIZE - 1) // BLOCK_SIZE
    timeout = aiohttp.ClientTimeout(total=180, connect=20, sock_read=75)
    connector = aiohttp.TCPConnector(ssl=True)
    final_packet = None

    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as http:
        with path.open("rb") as source:
            for part in range(1, parts + 1):
                chunk = source.read(BLOCK_SIZE)
                if not chunk:
                    return {"uploaded": False, "status": None, "error": "local_read_failed"}
                headers = {
                    "part-number": str(part),
                    "total-part": str(parts),
                    "auth": auth,
                    "hash-file-request": upload_token,
                    "file-id": file_id,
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
                        status = int(response.status)
                        if status != 200:
                            await response.read()
                            return {
                                "uploaded": False,
                                "status": status,
                                "error": f"http_{status}_part_{part}_of_{parts}",
                            }
                        final_packet = await response.json(content_type=None)
                except Exception as exc:
                    # A chunk POST might have reached Rubino; never retry ambiguously.
                    return {
                        "uploaded": False,
                        "status": None,
                        "error": f"transport_{type(exc).__name__}_part_{part}_of_{parts}",
                    }

    data = final_packet.get("data") if isinstance(final_packet, dict) else None
    receive_hash = data.get("hash_file_receive") if isinstance(data, dict) else None
    return {
        "uploaded": bool(str(receive_hash or "").strip()),
        "status": 200,
        "error": "" if receive_hash else "upload_receipt_missing",
    }


def request_session(rubino, path: Path, file_type: str, mime: str, profile_id: str):
    session = rubino.request_send_file(
        path.name, path.stat().st_size, file_type, mime, profile_id
    )
    if isinstance(session, dict):
        from maxrubika.data import Data
        session = Data(session)
    return (
        str(session.find_keys("upload_url") or session.find_keys("server_url") or "").strip(),
        str(session.find_keys("file_id") or "").strip(),
        str(session.find_keys("hash_file_request") or "").strip(),
    )


def main() -> int:
    stage = "local_credentials"
    api_host = os.environ.get("DAYAN_RUBINO_API_HOST", DEFAULT_API_HOST).strip().lower()
    upload_host = "unknown"
    results = []

    try:
        auth = load_auth()
        if not API_HOST_PATTERN.fullmatch(api_host):
            raise RuntimeError("invalid_api_host")

        stage = "media_generation"
        with tempfile.TemporaryDirectory(prefix="dayan-rubino-media-smoke-") as tmp:
            video, cover = create_test_assets(Path(tmp))
            stage = "profile_verification"

            from maxrubika import Rubino

            api_base = f"https://{api_host}/"
            client = Rubino(
                auth=auth,
                api_version=1,
                as_dict=True,
                verify_ssl=True,
                show_welcome=False,
                max_retries=1,
                timeout=20,
            )
            client.RUBINO_URLS = [api_base]
            client.rubino_url = api_base

            with client as rubino:
                owned = {
                    str(row.get("id") or row.get("profile_id") or "").strip()
                    for row in extract_profiles(rubino.get_me())
                }
                owned.discard("")
                profile_id = str(rubino.get_profile_id("OfferChin") or "").strip()
                if not profile_id or profile_id not in owned:
                    raise RuntimeError("profile_not_owned_or_unresolved")

                for label, path, kind, mime in (
                    ("video", video, "Video", "mp4"),
                    ("cover", cover, "Picture", "jpg"),
                    ("thumbnail_cover", cover, "Picture", "jpg"),
                ):
                    stage = f"request_{label}_session"
                    signed_url, file_id, upload_token = request_session(
                        rubino, path, kind, mime, profile_id
                    )
                    upload_host = (urlparse(signed_url).hostname or "").lower()
                    if (
                        urlparse(signed_url).scheme != "https"
                        or not UPLOAD_HOST_PATTERN.fullmatch(upload_host)
                        or not file_id
                        or not upload_token
                    ):
                        raise RuntimeError(f"invalid_{label}_upload_session")

                    stage = f"upload_{label}"
                    result = asyncio.run(
                        upload_asset(signed_url, auth, file_id, upload_token, path)
                    )
                    results.append((label, path.stat().st_size, result))
                    if not result["uploaded"]:
                        print(
                            "DAYAN_RUBINO_MEDIA_SMOKE uploaded=false "
                            f"stage={stage} api_host={api_host} upload_host={upload_host} "
                            f"error_type={result['error']} "
                            "assets_completed=" + str(len(results) - 1) +
                            " public_post_created=false addPost_called=false"
                        )
                        return 1

            summary = ",".join(f"{name}:{size}" for name, size, _ in results)
            print(
                "DAYAN_RUBINO_MEDIA_SMOKE uploaded=true "
                f"api_host={api_host} last_upload_host={upload_host} "
                f"assets={summary} codec=h264 resolution=360x640 "
                "assets_completed=3 public_post_created=false addPost_called=false"
            )
            return 0
    except Exception as exc:
        print(
            "DAYAN_RUBINO_MEDIA_SMOKE uploaded=false "
            f"stage={stage} api_host={api_host} upload_host={upload_host} "
            f"error_type={type(exc).__name__} "
            "assets_completed=" + str(len(results)) +
            " public_post_created=false addPost_called=false"
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
