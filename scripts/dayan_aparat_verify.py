#!/usr/bin/env python3
"""Read-only verification of the latest Dayan Aparat upload.

This script only reads the authenticated account's own video dashboard and the
public metadata for an exact-title match. It never uploads, edits, or deletes.
"""
from __future__ import annotations

import json
import os


def main() -> int:
    from dayan_engine.destinations.aparat import (
        find_uploaded_aparat_video,
        verify_uploaded_aparat_video_with_retries,
    )

    title = " ".join(
        str(os.environ.get("APARAT_VERIFY_TITLE", "هیتر برقی دیواری")).split()
    )
    if not title:
        print("APARAT_VERIFY_FAILED reason=missing_expected_title")
        return 2

    try:
        found = find_uploaded_aparat_video(title, env=os.environ)
    except Exception as exc:
        print(json.dumps({
            "status": "account_video_lookup_failed",
            "error_type": type(exc).__name__,
        }, ensure_ascii=False))
        return 2

    if not found.get("found") or not found.get("video_hash"):
        print(json.dumps({
            "status": "not_found_in_authenticated_video_dashboard",
            "expected_title": title,
            "found": False,
        }, ensure_ascii=False))
        return 1

    try:
        verification = verify_uploaded_aparat_video_with_retries(
            found["video_hash"],
            title,
            env=os.environ,
            max_attempts=4,
            retry_delay_seconds=5,
        )
    except Exception as exc:
        print(json.dumps({
            "status": "public_record_lookup_failed",
            "error_type": type(exc).__name__,
            "video_id": found.get("video_id", ""),
        }, ensure_ascii=False))
        return 2

    result = {
        "status": "public_verified" if verification.get("verified") else "not_publicly_verified",
        "expected_title": title,
        "account_title": found.get("title", ""),
        "video_id": found.get("video_id", ""),
        "video_hash": found.get("video_hash", ""),
        "url": found.get("url", ""),
        "verification": verification,
    }
    print(json.dumps(result, ensure_ascii=False))
    return 0 if verification.get("verified") else 1


if __name__ == "__main__":
    raise SystemExit(main())
