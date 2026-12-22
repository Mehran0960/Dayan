#!/usr/bin/env python3
"""Read-only Rubino signed-media-route probe for the Dayan Termux device.

Uses the existing local MAXRubika credential file. It requests a temporary
one-byte upload session and HEADs the returned signed URL. It never uploads
media bytes, prints credentials or creates a public post.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

CREDENTIALS = (
    Path.home() / ".config" / "dayan-rubino-auth" / "credentials.json"
)
STATE_PATH = Path.home() / ".cache" / "dayan-rubino-route-probe.json"
API_HOSTS = tuple(
    f"rubinog2c{index}.iranlms.ir"
    for index in range(86)
    if index != 3
)
BATCH_SIZE = 4
UPLOAD_HOST_PATTERN = re.compile(r"^scs[0-9]+\.iranlms\.ir$", re.IGNORECASE)


def load_credentials() -> tuple[str, str]:
    if not CREDENTIALS.is_file():
        raise FileNotFoundError(
            "Local Rubino credentials were not found in the expected Termux profile."
        )
    payload = json.loads(CREDENTIALS.read_text(encoding="utf-8"))
    auth = str(payload.get("auth") or "").strip()
    if not auth:
        raise ValueError("The local Rubino credential file has no auth value.")
    return auth, str(payload.get("private_key") or "").strip()


def next_api_hosts() -> list[str]:
    try:
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        cursor = int(state.get("cursor", 0)) if isinstance(state, dict) else 0
    except (OSError, ValueError, TypeError):
        cursor = 0
    cursor %= len(API_HOSTS)
    hosts = [API_HOSTS[(cursor + i) % len(API_HOSTS)] for i in range(BATCH_SIZE)]
    state = {
        "cursor": (cursor + BATCH_SIZE) % len(API_HOSTS),
        "last_hosts": hosts,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = STATE_PATH.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=2), encoding="utf-8")
    os.chmod(temporary, 0o600)
    os.replace(temporary, STATE_PATH)
    os.chmod(STATE_PATH, 0o600)
    return hosts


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


def head_signed_upload_url(url: str) -> int:
    """Return an HTTP status using only Python's standard library.

    HTTPError (including 403/404/405) still proves that the HTTPS endpoint
    answered. Network/TLS/timeouts propagate to the caller as failures.
    """
    request = Request(
        url,
        headers={
            "User-Agent": "DayanRubinoTermuxRouteProbe/1.0",
            "Cache-Control": "no-store",
        },
        method="HEAD",
    )
    try:
        with urlopen(request, timeout=18) as response:
            return int(response.status)
    except HTTPError as exc:
        return int(exc.code)


def probe_api_host(api_host: str, auth: str, selector: str) -> dict:
    from maxrubika import Rubino
    from maxrubika.data import Data

    stage = "client_initialization"
    upload_host = ""
    try:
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

        stage = "api_session_verification"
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
                return {
                    "api_host": api_host,
                    "upload_host": "",
                    "reachable": False,
                    "stage": stage,
                    "error_type": "profile_not_owned_or_unresolved",
                    "http_status": None,
                }

            stage = "request_send_file"
            session = rubino.request_send_file(
                "dayan-route-probe.mp4",
                1,
                "Video",
                "mp4",
                profile_id,
            )

        stage = "parse_signed_upload_url"
        if isinstance(session, dict):
            session = Data(session)
        signed_url = str(
            session.find_keys("upload_url")
            or session.find_keys("server_url")
            or ""
        ).strip()
        parsed = urlparse(signed_url)
        upload_host = (parsed.hostname or "").lower()
        if (
            parsed.scheme != "https"
            or not UPLOAD_HOST_PATTERN.fullmatch(upload_host)
            or parsed.username
            or parsed.password
        ):
            return {
                "api_host": api_host,
                "upload_host": upload_host,
                "reachable": False,
                "stage": stage,
                "error_type": "signed_upload_host_invalid",
                "http_status": None,
            }

        stage = "head_signed_upload_url"
        http_status = head_signed_upload_url(signed_url)
        return {
            "api_host": api_host,
            "upload_host": upload_host,
            "reachable": True,
            "stage": "complete",
            "error_type": "",
            "http_status": http_status,
        }
    except Exception as exc:
        return {
            "api_host": api_host,
            "upload_host": upload_host,
            "reachable": False,
            "stage": stage,
            "error_type": type(exc).__name__,
            "http_status": None,
        }


def main() -> int:
    try:
        auth, _private_key = load_credentials()
    except Exception as exc:
        print(
            "DAYAN_RUBINO_TERMUX_PROBE "
            f"available=false stage=local_credentials error_type={type(exc).__name__}"
        )
        return 2

    selector = os.environ.get("RUBINO_USERNAME", "OfferChin").strip() or "OfferChin"
    hosts = next_api_hosts()
    results = []
    for api_host in hosts:
        result = probe_api_host(api_host, auth, selector)
        results.append(result)
        print(
            "DAYAN_RUBINO_TERMUX_HOST "
            f"api_host={result['api_host']} "
            f"upload_host={result['upload_host'] or 'unknown'} "
            f"reachable={str(result['reachable']).lower()} "
            f"stage={result['stage']} "
            f"http_status={result['http_status'] or 'none'} "
            f"error_type={result['error_type'] or 'none'}"
        )
        if result["reachable"]:
            print(
                "DAYAN_RUBINO_TERMUX_PROBE available=true "
                f"api_host={api_host} upload_host={result['upload_host']} "
                "media_not_uploaded=true public_post_created=false"
            )
            return 0

    print(
        "DAYAN_RUBINO_TERMUX_PROBE available=false "
        f"checked={len(results)} media_not_uploaded=true public_post_created=false"
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
