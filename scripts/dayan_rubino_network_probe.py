#!/usr/bin/env python3
"""Read-only network gate for Rubino media-upload recovery.

This probes fixed, known upload hosts using two independent egress paths:
the GitHub Actions runner and a narrowly-scoped Cloudflare diagnostic Worker.
It never requests an upload session, sends media, or creates a public post.
"""
from __future__ import annotations

import json
import os
import socket
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.error import HTTPError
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


def _probe_host(host: str, *, timeout: float = 5.0) -> dict:
    """A response of any HTTP status proves the TLS/HTTP path is reachable."""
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
            }
    except HTTPError as exc:
        # 403/404/405 still mean the endpoint answered; this is only a
        # transport probe, not an upload-authorization test.
        return {
            "host": host,
            "reachable": True,
            "http_status": int(exc.code),
            "error_type": "",
        }
    except Exception as exc:
        return {
            "host": host,
            "reachable": False,
            "http_status": None,
            "error_type": type(exc).__name__,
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
            })
        return {"available": True, "checks": checks, "error_type": ""}
    except Exception as exc:
        return {
            "available": False,
            "checks": [],
            "error_type": type(exc).__name__,
        }


def evaluate_route(worker: dict, direct: list[dict]) -> tuple[bool, list[dict]]:
    """Fail closed unless at least one known upload host answers on either path."""
    checks = []
    if isinstance(worker, dict):
        checks.extend(worker.get("checks") or [])
    checks.extend(direct if isinstance(direct, list) else [])
    reachable_hosts = {
        str(row.get("host") or "").lower()
        for row in checks
        if isinstance(row, dict)
        and str(row.get("host") or "").lower() in UPLOAD_HOSTS
        and row.get("reachable") is True
    }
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
            **{
                pool.submit(_probe_host, host): host
                for host in UPLOAD_HOSTS
            },
        }
        for future in as_completed(futures):
            label = futures[future]
            try:
                result = future.result()
            except Exception as exc:  # defensive: each worker is isolated
                result = {"available": False, "checks": [], "error_type": type(exc).__name__}
            if label == "cloudflare":
                worker_result = result
            else:
                direct_results.append(result)

    available, checks = evaluate_route(worker_result, direct_results)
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
        if isinstance(row, dict) and str(row.get("host") or "").lower() in UPLOAD_HOSTS:
            print(
                "DAYAN_RUBINO_ROUTE_CHECK "
                f"host={row.get('host')} reachable={str(row.get('reachable') is True).lower()} "
                f"http_status={row.get('http_status') or 'none'} "
                f"error_type={str(row.get('error_type') or 'none')[:60]}"
            )
    # An unavailable route is a valid, fail-closed health result, not a workflow error.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
