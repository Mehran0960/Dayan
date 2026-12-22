#!/usr/bin/env python3
"""Read-only static Rubino upload-host probe for alternate GitHub egress."""
from __future__ import annotations

import json
import os
import platform
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.error import HTTPError
from urllib.request import Request, urlopen

HOSTS = (
    "scs448.iranlms.ir",
    "scs444.iranlms.ir",
    "scs413.iranlms.ir",
    "scs436.iranlms.ir",
)


def probe(host: str) -> dict:
    started = time.monotonic()
    request = Request(
        f"https://{host}/",
        headers={
            "User-Agent": "DayanRubinoAlternateEgressProbe/1.0",
            "Range": "bytes=0-0",
            "Cache-Control": "no-store",
        },
        method="GET",
    )
    try:
        with urlopen(request, timeout=9) as response:
            return {
                "host": host,
                "reachable": True,
                "http_status": int(response.status),
                "error_type": "",
                "elapsed_ms": int((time.monotonic() - started) * 1000),
            }
    except HTTPError as exc:
        # A non-2xx response still proves the host's TLS/HTTP path responds.
        return {
            "host": host,
            "reachable": True,
            "http_status": int(exc.code),
            "error_type": "",
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }
    except Exception as exc:
        return {
            "host": host,
            "reachable": False,
            "http_status": None,
            "error_type": type(exc).__name__,
            "elapsed_ms": int((time.monotonic() - started) * 1000),
        }


def main() -> int:
    results = []
    with ThreadPoolExecutor(max_workers=len(HOSTS)) as pool:
        futures = [pool.submit(probe, host) for host in HOSTS]
        for future in as_completed(futures):
            results.append(future.result())
    results.sort(key=lambda row: row["host"])
    reachable = sum(1 for row in results if row["reachable"])
    available = reachable > 0
    system_name = platform.system().lower()
    runner_name = "macos" if system_name == "darwin" else system_name
    print(
        "DAYAN_RUBINO_ALT_EGRESS "
        f"runner={runner_name} reachable={reachable}/{len(HOSTS)} "
        f"route_available={str(available).lower()}"
    )
    for row in results:
        print(
            "DAYAN_RUBINO_ALT_EGRESS_HOST "
            f"host={row['host']} reachable={str(row['reachable']).lower()} "
            f"http_status={row['http_status'] or 'none'} "
            f"elapsed_ms={row['elapsed_ms']} error_type={row['error_type'] or 'none'}"
        )
    summary = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if summary:
        with open(summary, "a", encoding="utf-8") as file:
            file.write("## Rubino alternate egress probe (Windows)\n\n")
            file.write(f"Reachable media hosts: **{reachable}/{len(HOSTS)}**\n\n")
            file.write("| Host | Reachable | HTTP | Latency | Error |\n|---|---:|---:|---:|---|\n")
            for row in results:
                file.write(
                    f"| {row['host']} | {row['reachable']} | "
                    f"{row['http_status'] or '—'} | {row['elapsed_ms']} ms | "
                    f"{row['error_type'] or '—'} |\n"
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
