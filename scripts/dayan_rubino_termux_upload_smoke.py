#!/usr/bin/env python3
"""One-byte Rubino media-upload smoke test; never creates a public post.

This checks the signed media upload path from the Termux device using the
locally stored Rubino credentials. It intentionally uploads only one byte,
does not call addPost, and never prints credentials or signed URLs.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

CREDENTIALS = Path.home() / ".config" / "dayan-rubino-auth" / "credentials.json"
DEFAULT_API_HOST = "rubinog2c5.iranlms.ir"
API_HOST_PATTERN = re.compile(
    r"^rubinog2c(?:[0-9]|[1-7][0-9]|8[0-5])\.iranlms\.ir$",
    re.IGNORECASE,
)
UPLOAD_HOST_PATTERN = re.compile(r"^scs[0-9]+\.iranlms\.ir$", re.IGNORECASE)
TEST_PAYLOAD = bytes([0])


class NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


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


def post_one_byte(upload_url: str, auth: str, file_id: str, upload_token: str) -> dict:
    """Send exactly one media byte once; never retry an ambiguous POST."""
    parsed = urlparse(upload_url)
    host = (parsed.hostname or "").lower()
    if (
        parsed.scheme != "https"
        or not UPLOAD_HOST_PATTERN.fullmatch(host)
        or parsed.username
        or parsed.password
        or not file_id
        or not upload_token
    ):
        return {
            "uploaded": False,
            "http_status": None,
            "error_type": "invalid_upload_session",
        }

    request = Request(
        upload_url,
        data=TEST_PAYLOAD,
        headers={
            "part-number": "1",
            "total-part": "1",
            "auth": auth,
            "hash-file-request": upload_token,
            "file-id": file_id,
            "content-type": "application/octet-stream",
            "content-length": str(len(TEST_PAYLOAD)),
            "Host": parsed.netloc,
            "Connection": "Keep-Alive",
            "accept-encoding": "gzip",
            "user-agent": "okhttp/3.12.1",
        },
        method="POST",
    )
    try:
        with build_opener(NoRedirectHandler()).open(request, timeout=35) as response:
            status = int(response.status)
            body = response.read()
    except HTTPError as exc:
        return {
            "uploaded": False,
            "http_status": int(exc.code),
            "error_type": "HTTPError",
        }
    except Exception as exc:
        # The request may have reached the server; do not retry it.
        return {
            "uploaded": False,
            "http_status": None,
            "error_type": type(exc).__name__,
        }

    try:
        packet = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        packet = {}
    data = packet.get("data") if isinstance(packet, dict) else None
    receive_hash = data.get("hash_file_receive") if isinstance(data, dict) else None
    return {
        "uploaded": status == 200 and bool(str(receive_hash or "").strip()),
        "http_status": status,
        "error_type": "" if status == 200 and receive_hash else "upload_receipt_missing",
    }


def main() -> int:
    try:
        auth = load_auth()
    except Exception as exc:
        print(
            "DAYAN_RUBINO_UPLOAD_SMOKE uploaded=false "
            f"stage=local_credentials error_type={type(exc).__name__} "
            "public_post_created=false addPost_called=false"
        )
        return 2

    api_host = os.environ.get("DAYAN_RUBINO_API_HOST", DEFAULT_API_HOST).strip().lower()
    selector = os.environ.get("RUBINO_USERNAME", "OfferChin").strip() or "OfferChin"
    if not API_HOST_PATTERN.fullmatch(api_host):
        print(
            "DAYAN_RUBINO_UPLOAD_SMOKE uploaded=false stage=api_host_validation "
            "error_type=InvalidAPIHost public_post_created=false addPost_called=false"
        )
        return 2

    upload_host = "unknown"
    stage = "client_initialization"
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
                "dayan-connectivity-smoke-test.mp4",
                len(TEST_PAYLOAD),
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

        stage = "single_media_post"
        result = post_one_byte(upload_url, auth, file_id, upload_token)
        ok = result["uploaded"] is True
        print(
            "DAYAN_RUBINO_UPLOAD_SMOKE "
            f"uploaded={str(ok).lower()} api_host={api_host} "
            f"upload_host={upload_host} media_bytes={len(TEST_PAYLOAD)} "
            f"http_status={result['http_status'] or 'none'} "
            f"error_type={result['error_type'] or 'none'} "
            "public_post_created=false addPost_called=false"
        )
        return 0 if ok else 1
    except Exception as exc:
        print(
            "DAYAN_RUBINO_UPLOAD_SMOKE uploaded=false "
            f"stage={stage} api_host={api_host} upload_host={upload_host} "
            f"error_type={type(exc).__name__} "
            "public_post_created=false addPost_called=false"
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
