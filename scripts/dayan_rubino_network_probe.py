#!/usr/bin/env python3
"""Read-only network gate for Rubino media-upload recovery.

Probes fixed upload hosts from GitHub and Cloudflare. If those are all
unreachable, it rotates through Rubino's API hosts, obtains one signed
upload-session URL without sending any media, and tests that exact endpoint
with HEAD. It never uploads bytes or creates a public post.
"""
from __future__ import annotations

import json
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

DEFAULT_WORKER_URL = (
    "https://dayan-rubino-network-probe.m-hoseyni-6966.workers.dev/probe"
)
UPLOAD_HOSTS = (
    "scs448.iranlms.ir",
    "scs444.iranlms.ir",
    "scs413.iranlms.ir",
    "scs436.iranlms.ir",
)
API_HOSTS = tuple(
    f"rubinog2c{index}.iranlms.ir"
    for index in range(86)
    if index != 3
)
STATE_PATH = Path("scripts/dayan_test_publisher/state.json")


def _valid_signed_upload_host(host: str) -> bool:
    return bool(re.fullmatch(r"scs[0-9]+\.iranlms\.ir", host.lower()))


def _probe_host(host: str, *, timeout: float = 5.0) -> dict:
    """Any HTTP response proves the TLS/HTTP path is reachable."""
    request = Request(
        f"https://{host}/",
        headers={
            "User-Agent": "DayanRubinoNetworkProbe/1.0",
            "Range": "bytes=0-0",
            "Cache-Control": "no-store",
        },
        method="GET",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            return {
                "host": host,
                "reachable": True,
                "http_status": int(response.status),
                "error_type": "",
                "source": "github_static",
            }
    except HTTPError as exc:
        # 403/404/405 still prove the host answered; this is transport-only.
        return {
            "host": host,
            "reachable": True,
            "http_status": int(exc.code),
            "error_type": "",
            "source": "github_static",
        }
    except Exception as exc:
        return {
            "host": host,
            "reachable": False,
            "http_status": None,
            "error_type": type(exc).__name__,
            "source": "github_static",
        }


def _probe_cloudflare(worker_url: str, *, timeout: float = 14.0) -> dict:
    request = Request(
        worker_url,
        headers={
            "Accept": "application/json",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
            "User-Agent": "DayanRubinoRecoveryGate/1.0",
        },
        method="GET",
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if not isinstance(payload, dict) or not isinstance(payload.get("checks"), list):
            raise ValueError("invalid_probe_payload")
        checks = []
        allowed = set(UPLOAD_HOSTS)
        for row in payload["checks"]:
            if not isinstance(row, dict):
                continue
            host = str(row.get("host") or "").lower()
            if row.get("role") != "upload" or host not in allowed:
                continue
            checks.append({
                "host": host,
                "reachable": row.get("reachable") is True,
                "http_status": row.get("http_status") if isinstance(row.get("http_status"), int) else None,
                "error_type": str(row.get("error_type") or "")[:60],
                "source": "cloudflare_static",
            })
        return {"available": True, "checks": checks, "error_type": ""}
    except Exception as exc:
        return {
            "available": False,
            "checks": [],
            "error_type": type(exc).__name__,
        }


def _probe_signed_upload_session(api_host: str, auth: str, selector: str) -> dict:
    """Get a signed upload URL via the same synchronous client path as profile verification."""
    from maxrubika import Rubino
    from maxrubika.data import Data
    import requests

    stage = "client_initialization"
    upload_host = ""
    api_base = f"https://{api_host}/"
    try:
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

        # The read-only profile workflow succeeds through this sync context.
        # Reuse the identical wrapper path rather than async __aenter__.
        stage = "api_session_verification"
        with client as rubino:
            stage = "profile_resolution"
            profile_id = str(rubino.get_profile_id(selector) or "").strip()
            if not profile_id:
                return {
                    "host": "",
                    "api_host": api_host,
                    "reachable": False,
                    "http_status": None,
                    "error_type": "profile_resolution_failed",
                    "failure_stage": stage,
                    "source": "signed_upload_session",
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
        upload_url = str(
            session.find_keys("upload_url")
            or session.find_keys("server_url")
            or ""
        ).strip()
        parsed = urlparse(upload_url)
        upload_host = (parsed.hostname or "").lower()
        if (
            parsed.scheme != "https"
            or not _valid_signed_upload_host(upload_host)
            or parsed.username
            or parsed.password
        ):
            return {
                "host": upload_host,
                "api_host": api_host,
                "reachable": False,
                "http_status": None,
                "error_type": "signed_upload_host_invalid",
                "failure_stage": stage,
                "source": "signed_upload_session",
            }

        stage = "head_signed_upload_url"
        response = requests.head(
            upload_url,
            timeout=(5, 10),
            allow_redirects=False,
            headers={
                "User-Agent": "DayanRubinoRecoveryGate/1.0",
                "Cache-Control": "no-store",
            },
        )
        return {
            "host": upload_host,
            "api_host": api_host,
            "reachable": True,
            "http_status": int(response.status_code),
            "error_type": "",
            "failure_stage": "",
            "source": "signed_upload_session",
        }
    except Exception as exc:
        # Distinguish API auth, profile lookup, session creation, and media-host failures.
        return {
            "host": upload_host,
            "api_host": api_host,
            "reachable": False,
            "http_status": None,
            "error_type": type(exc).__name__,
            "failure_stage": stage,
            "source": "signed_upload_session",
        }

def _take_next_api_hosts(count: int = 4) -> tuple[list[str], dict]:
    """Rotate across a bounded batch of published API endpoints per check."""
    try:
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            state = {}
    except (OSError, ValueError):
        state = {}
    try:
        cursor = int(state.get("rubino_route_probe_cursor", 0))
    except (TypeError, ValueError, OverflowError):
        cursor = 0
    cursor %= len(API_HOSTS)
    count = max(1, min(int(count), len(API_HOSTS)))
    hosts = [API_HOSTS[(cursor + index) % len(API_HOSTS)] for index in range(count)]
    next_cursor = (cursor + count) % len(API_HOSTS)
    state["rubino_route_probe_cursor"] = next_cursor
    state["rubino_route_probe_last_api_host"] = hosts[-1]
    state["rubino_route_probe_batch_size"] = count
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return hosts, state


def _take_next_api_host() -> tuple[str, dict]:
    """Compatibility helper used by focused tests."""
    hosts, state = _take_next_api_hosts(1)
    return hosts[0], state

def _record_successful_api_host(api_host: str) -> None:
    try:
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            state = {}
    except (OSError, ValueError):
        state = {}
    state["rubino_route_probe_success_api_host"] = api_host
    from datetime import datetime, timezone
    state["rubino_route_probe_success_at"] = datetime.now(timezone.utc).isoformat()
    STATE_PATH.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def evaluate_route(
    worker: dict,
    direct: list[dict],
    signed_session: dict | None = None,
) -> tuple[bool, list[dict]]:
    """Fail closed unless a known or API-signed SCS host answers on either path."""
    checks = []
    if isinstance(worker, dict):
        checks.extend(worker.get("checks") or [])
    checks.extend(direct if isinstance(direct, list) else [])
    if isinstance(signed_session, dict):
        checks.append(signed_session)

    reachable_hosts = set()
    for row in checks:
        if not isinstance(row, dict) or row.get("reachable") is not True:
            continue
        host = str(row.get("host") or "").lower()
        if host in UPLOAD_HOSTS or (
            row.get("source") == "signed_upload_session"
            and _valid_signed_upload_host(host)
        ):
            reachable_hosts.add(host)
    return bool(reachable_hosts), checks


def main() -> int:
    worker_url = os.environ.get(
        "DAYAN_RUBINO_NETWORK_PROBE_URL", DEFAULT_WORKER_URL
    ).strip()
    if not worker_url.startswith("https://"):
        worker_url = DEFAULT_WORKER_URL

    worker_result: dict = {}
    direct_results: list[dict] = []
    with ThreadPoolExecutor(max_workers=len(UPLOAD_HOSTS) + 1) as pool:
        futures = {
            pool.submit(_probe_cloudflare, worker_url): "cloudflare",
            **{pool.submit(_probe_host, host): host for host in UPLOAD_HOSTS},
        }
        for future in as_completed(futures):
            label = futures[future]
            try:
                result = future.result()
            except Exception as exc:
                result = {"available": False, "checks": [], "error_type": type(exc).__name__}
            if label == "cloudflare":
                worker_result = result
            else:
                direct_results.append(result)

    available, checks = evaluate_route(worker_result, direct_results)
    signed_result: dict = {}
    if not available:
        auth = os.environ.get("RUBINO_AUTH", "").strip()
        selector = (
            os.environ.get("RUBINO_PROFILE_ID", "").strip()
            or os.environ.get("RUBINO_USERNAME", "OfferChin").strip()
        )
        if auth and selector:
            api_hosts, _state = _take_next_api_hosts(4)
            for api_host in api_hosts:
                signed_result = _probe_signed_upload_session(api_host, auth, selector)
                available, checks = evaluate_route(
                    worker_result, direct_results, signed_result
                )
                if signed_result.get("reachable") is True:
                    _record_successful_api_host(api_host)
                print(
                    "DAYAN_RUBINO_SIGNED_ROUTE_PROBE "
                    f"api_host={api_host} upload_host={signed_result.get('host') or 'unknown'} "
                    f"reachable={str(signed_result.get('reachable') is True).lower()} "
                    f"http_status={signed_result.get('http_status') or 'none'} "
                    f"error_type={signed_result.get('error_type') or 'none'} "
                    f"failure_stage={signed_result.get('failure_stage') or 'none'}"
                )
                if available:
                    break
        else:
            print("DAYAN_RUBINO_SIGNED_ROUTE_PROBE skipped=credentials_unavailable")

    value = "true" if available else "false"
    for variable in ("GITHUB_ENV", "GITHUB_OUTPUT"):
        path = os.environ.get(variable, "").strip()
        if path:
            with open(path, "a", encoding="utf-8") as output:
                output.write(f"DAYAN_RUBINO_UPLOAD_ROUTE_AVAILABLE={value}\n")

    direct_ok = sum(1 for row in direct_results if row.get("reachable") is True)
    cloudflare_ok = sum(
        1 for row in worker_result.get("checks", [])
        if row.get("reachable") is True
    )
    print(
        "DAYAN_RUBINO_ROUTE_GATE "
        f"available={value} github_reachable={direct_ok}/{len(UPLOAD_HOSTS)} "
        f"cloudflare_reachable={cloudflare_ok}/{len(UPLOAD_HOSTS)}"
    )
    for row in checks:
        if not isinstance(row, dict):
            continue
        host = str(row.get("host") or "").lower()
        if host in UPLOAD_HOSTS or (
            row.get("source") == "signed_upload_session"
            and _valid_signed_upload_host(host)
        ):
            print(
                "DAYAN_RUBINO_ROUTE_CHECK "
                f"host={host or 'unknown'} reachable={str(row.get('reachable') is True).lower()} "
                f"http_status={row.get('http_status') or 'none'} "
                f"source={row.get('source') or 'unknown'} "
                f"error_type={str(row.get('error_type') or 'none')[:60]}"
            )
    # An unavailable route is a valid, fail-closed health result, not a workflow error.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
