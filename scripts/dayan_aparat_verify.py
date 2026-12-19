#!/usr/bin/env python3
"""Read-only verification of the latest Dayan Aparat upload.

# Re-run marker: [DAYAN_APARAT_VERIFY]

This script never uploads, edits, or deletes videos. It only looks up the
expected title inside the authenticated account and checks the corresponding
Aparat metadata record.
"""
from __future__ import annotations

import json
import os
import sys
from urllib.parse import quote

from dayan_engine.destinations.aparat import (
    APARAT_MY_VIDEOS_URL,
    _cookie_header,
    _read_json,
    _site_session,
    find_uploaded_aparat_video,
    verify_uploaded_aparat_video,
)


def main() -> int:
    title = " ".join(
        str(os.environ.get("APARAT_VERIFY_TITLE", "هیتر برقی دیواری")).split()
    )
    if not title:
        print("APARAT_VERIFY_FAILED reason=missing_expected_title")
        return 2

    try:
        cookies = _cookie_header(os.environ)
        site = _site_session(cookies)
        me_payload = _read_json(
            site.get("https://www.aparat.com/api/fa/v1/user/user/information", timeout=(10, 30)),
            operation="read-only current-user authentication check",
        )
        me_data = me_payload.get("data")
        me_record = me_data if isinstance(me_data, dict) else {}
        me_attrs = me_record.get("attributes") if isinstance(me_record.get("attributes"), dict) else me_record
        me_schema = {
            "top_keys": sorted(str(key) for key in me_payload.keys()),
            "data_type": type(me_data).__name__,
            "data_keys": sorted(str(key) for key in me_record.keys()),
            "username_present": bool(me_attrs.get("username") or me_attrs.get("user_name")),
            "numeric_user_id_present": bool(me_attrs.get("id") or me_attrs.get("userid") or me_attrs.get("user_id")),
            "video_count": me_attrs.get("video_cnt"),
        }
        raw_payload = _read_json(
            site.get(APARAT_MY_VIDEOS_URL, timeout=(10, 30)),
            operation="read-only account-list diagnostic",
        )
    except Exception as exc:
        print(f"APARAT_VERIFY_FAILED stage=account_auth_or_list_schema error={type(exc).__name__}")
        return 2

    schema = {
        "current_user": me_schema,
        "top_keys": sorted(str(key) for key in raw_payload.keys()),
        "data_type": type(raw_payload.get("data")).__name__,
        "included_type": type(raw_payload.get("included")).__name__,
    }
    data = raw_payload.get("data")
    if isinstance(data, dict):
        schema["data_keys"] = sorted(str(key) for key in data.keys())
    def describe_shape(value, path="root", depth=0):
        if depth > 6:
            return []
        rows = [{"path": path, "type": type(value).__name__}]
        if isinstance(value, dict):
            rows[-1]["keys"] = sorted(str(key) for key in value.keys())[:60]
            for key, child in list(value.items())[:30]:
                if isinstance(child, (dict, list)):
                    rows.extend(describe_shape(child, f"{path}.{key}", depth + 1))
        elif isinstance(value, list):
            rows[-1]["count"] = len(value)
            if value and isinstance(value[0], (dict, list)):
                rows.extend(describe_shape(value[0], f"{path}[0]", depth + 1))
                if len(value) > 1 and isinstance(value[-1], (dict, list)):
                    rows.extend(describe_shape(value[-1], f"{path}[-1]", depth + 1))
        return rows

    schema["nested_shape"] = describe_shape(raw_payload)
    included = raw_payload.get("included")
    if isinstance(included, list):
        schema["included_count"] = len(included)
        schema["included_item_keys"] = sorted(str(key) for key in included[0].keys()) if included and isinstance(included[0], dict) else []
    print(json.dumps({"account_list_schema": schema}, ensure_ascii=False))

    username = str(me_attrs.get("username") or "").strip()
    if not username:
        print(json.dumps({"status": "authenticated_username_missing", "found": False}, ensure_ascii=False))
        return 2

    # The current authenticated "my videos" endpoint returns UI sections instead
    # of video records. Use Aparat's read-only public videoByUser feed for this
    # authenticated account name, then verify the exact title via show/videohash.
    legacy_url = (
        "https://www.aparat.com/etc/api/videoByUser/username/"
        + quote(username, safe="")
        + "/perpage/100"
    )
    try:
        response = site.get(legacy_url, timeout=(10, 30))
        response.raise_for_status()
        legacy_payload = response.json()
    except Exception as exc:
        status_code = getattr(exc, "code", None)
        print(json.dumps({
            "status": "user_video_feed_request_failed",
            "error_type": type(exc).__name__,
            "http_status": status_code,
        }, ensure_ascii=False))
        return 2

    user_videos = legacy_payload.get("videobyuser")
    if not isinstance(user_videos, list):
        user_videos = []
    matches = []
    for item in user_videos:
        if not isinstance(item, dict):
            continue
        item_title = " ".join(str(item.get("title") or "").split())
        if item_title.casefold() == title.casefold():
            matches.append(item)

    print(json.dumps({
        "user_video_feed": {
            "http_ok": True,
            "video_count": len(user_videos),
            "exact_title_matches": len(matches),
        }
    }, ensure_ascii=False))

    if not matches:
        print(json.dumps({
            "status": "not_found_in_public_account_feed",
            "expected_title": title,
            "found": False,
        }, ensure_ascii=False))
        return 1

    item = matches[0]
    video_hash = str(item.get("uid") or item.get("hash") or "").strip()
    video_id = str(item.get("id") or "").strip()
    if not video_hash:
        print(json.dumps({
            "status": "matched_title_without_public_uid",
            "video_id_present": bool(video_id),
        }, ensure_ascii=False))
        return 1

    try:
        verification = verify_uploaded_aparat_video(video_hash, title, env=os.environ)
    except Exception as exc:
        print(f"APARAT_VERIFY_FAILED stage=public_record_lookup error={type(exc).__name__}")
        return 2

    result = {
        "status": "public_verified" if verification.get("verified") else "not_publicly_verified",
        "expected_title": title,
        "video_id": video_id,
        "video_hash": video_hash,
        "url": f"https://www.aparat.com/v/{video_hash}",
        "verification": verification,
    }
    print(json.dumps(result, ensure_ascii=False))
    return 0 if verification.get("verified") else 1

    try:
        found = find_uploaded_aparat_video(title, env=os.environ)
    except Exception as exc:
        print(f"APARAT_VERIFY_FAILED stage=account_lookup error={type(exc).__name__}")
        return 2

    if not found.get("found") or not found.get("video_hash"):
        print(json.dumps({
            "status": "not_found_in_authenticated_account",
            "expected_title": title,
            "found": False,
        }, ensure_ascii=False))
        return 1

    try:
        verification = verify_uploaded_aparat_video(
            found["video_hash"], title, env=os.environ
        )
    except Exception as exc:
        print(f"APARAT_VERIFY_FAILED stage=public_record_lookup error={type(exc).__name__}")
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
