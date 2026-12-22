#!/usr/bin/env python3
"""Read-only-profile, unpublished two-chunk Rubino transfer smoke test.

Uses the same 128 KiB aiohttp upload pattern as Dayan's production adapter,
but sends a small synthetic payload (not a video) and never calls addPost.
The request is issued once per chunk; no chunk is retried on an ambiguous error.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
from pathlib import Path
from urllib.parse import urlparse

CREDENTIALS = Path.home() / ".config" / "dayan-rubino-auth" / "credentials.json"
DEFAULT_API_HOST = "rubinog2c5.iranlms.ir"
API_HOST_PATTERN = re.compile(
    r"^rubinog2c(?:[0-9]|[1-7][0-9]|8[0-5])\\.iranlms\\.ir$",
    re.IGNORECASE,
)
UPLOAD_HOST_PATTERN = re.compile(r"^scs[0-9]+\\.iranlms\\.ir$", re.IGNORECASE)
BLOCK_SIZE = 128 * 1024
TEST_SIZE = BLOCK_SIZE * 2
TEST_PAYLOAD = (b"DAYAN-RUBINO-CHUNKED-SMOKE-TEST-" * ((TEST_SIZE // 32) + 1))[:TEST_SIZE]


def load_auth() -> str:
    if not CREDENTIALS.is_file():
        raise FileNotFoundError("Local Rubino credentials were not found.")
    payload = json.loads(CREDENTIALS.read_text(encoding="utf-8"))
    auth = str(payload.get("auth") or "").strip()
    if not auth:
        raise ValueError("The local Rubino credential file has no auth value.")
    return auth


def extract_profiles(payload) -> list[dict]:
    found = []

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


async def upload_two_chunks(upload_url: str, auth: str, file_id: str, upload_token: str) -> dict:
    """Upload exactly two chunks to an allow-listed HTTPS SCS host, without retries."""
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
        return {"uploaded": False, "http_status": None, "error_type": "invalid_upload_session"}

    timeout = aiohttp.ClientTimeout(total=120, connect=20, sock_read=60)
    connector = aiohttp.TCPConnector(ssl=True)
    final_packet = None
    async with aiohttp.ClientSession(connector=connector, timeout=timeout) as http:
        for index in range(2):
            chunk = TEST_PAYLOAD[index * BLOCK_SIZE:(index + 1) * BLOCK_SIZE]
            headers = {
                "part-number": str(index + 1),
                "total-part": "2",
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
            # Redirects are disabled so signed headers cannot be forwarded elsewhere.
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
                        "http_status": status,
                        "error_type": "upload_http_error",
                    }
                try:
                    final_packet = await response.json(content_type=None)
                except Exception:
                    await response.read()
                    return {
                        "uploaded": False,
                        "http_status": status,
                        "error_type": "upload_receipt_invalid",
                    }

    data = final_packet.get("data") if isinstance(final_packet, dict) else None
    receive_hash = data.get("hash_file_receive") if isinstance(data, dict) else None
    return {
        "uploaded": bool(str(receive_hash or "").strip()),
        "http_status": 200,
        "error_type": "" if receive_hash else "upload_receipt_missing",
    }


def main() -> int:
    try:
        auth = load_auth()
    except Exception as exc:
        print(
            "DAYAN_RUBINO_CHUNKED_SMOKE uploaded=false stage=local_credentials "
            f"error_type={type(exc).__name__} addPost_called=false"
        )
        return 2

    api_host = os.environ.get("DAYAN_RUBINO_API_HOST", DEFAULT_API_HOST).strip().lower()
    selector = os.environ.get("RUBINO_USERNAME", "OfferChin").strip() or "OfferChin"
    if not API_HOST_PATTERN.fullmatch(api_host):
        print(
            "DAYAN_RUBINO_CHUNKED_SMOKE uploaded=false stage=api_host_validation "
            "error_type=InvalidAPIHost addPost_called=false"
        )
        return 2

    stage = "client_initialization"
    upload_host = "unknown"
    try:
        from maxrubika import Rubino
        from maxrubika.data import Data

        api_base = f"https://{api_host}/"
        client = Rubino(
            auth=auth,
            api_version=1,
            as_dict=True,
            verify_ssl=True,
            show_welcome=False,
            max_retries=1,
            timeout=15,
        )
        client.RUBINO_URLS = [api_base]
        client.rubino_url = api_base

        with client as rubino:
            stage = "owned_profile_resolution"
            own = rubino.get_me()
            own_ids = {
                str(row.get("id") or row.get("profile_id") or "").strip()
                for row in extract_profiles(own)
            }
            own_ids.discard("")
            profile_id = str(rubino.get_profile_id(selector) or "").strip()
            if not profile_id or profile_id not in own_ids:
                raise RuntimeError("profile_not_owned_or_unresolved")

            stage = "request_upload_session"
            session = rubino.request_send_file(
                "dayan-chunked-connectivity-smoke-test.bin",
                TEST_SIZE,
                "Video",
                "mp4",
                profile_id,
            )

        if isinstance(session, dict):
            session = Data(session)
        upload_url = str(
            session.find_keys("upload_url")
            or session.find_keys("server_url")
            or ""
        ).strip()
        upload_host = (urlparse(upload_url).hostname or "").lower()
        file_id = str(session.find_keys("file_id") or "").strip()
        upload_token = str(session.find_keys("hash_file_request") or "").strip()
        if (
            urlparse(upload_url).scheme != "https"
            or not UPLOAD_HOST_PATTERN.fullmatch(upload_host)
            or not file_id
            or not upload_token
        ):
            raise RuntimeError("invalid_upload_session")

        stage = "two_chunk_media_upload"
        result = asyncio.run(upload_two_chunks(upload_url, auth, file_id, upload_token))
        ok = result["uploaded"] is True
        print(
            "DAYAN_RUBINO_CHUNKED_SMOKE "
            f"uploaded={str(ok).lower()} api_host={api_host} "
            f"upload_host={upload_host} media_bytes={TEST_SIZE} chunks=2 "
            f"http_status={result['http_status'] or 'none'} "
            f"error_type={result['error_type'] or 'none'} "
            "synthetic_payload=true public_post_created=false addPost_called=false"
        )
        return 0 if ok else 1
    except Exception as exc:
        print(
            "DAYAN_RUBINO_CHUNKED_SMOKE uploaded=false "
            f"stage={stage} api_host={api_host} upload_host={upload_host} "
            f"error_type={type(exc).__name__} "
            "synthetic_payload=true public_post_created=false addPost_called=false"
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
