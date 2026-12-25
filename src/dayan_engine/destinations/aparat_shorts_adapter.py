"""Production adapter for the experimental Aparat Shorts route.

It is deliberately separate from the regular Aparat uploader. Public Shorts
creation is one-shot and is never automatically retried after an ambiguous
submission. The authenticated API is private to the official app and may change.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dayan_engine.destinations.aparat_shorts import list_channel_shorts
from dayan_engine.destinations.aparat_shorts_upload import (
    AparatShortsUploadError,
    create_cover_image,
    create_short_post,
    read_upload_criteria,
    request_conversion_plan,
    run_conversion,
    upload_short_cover,
    upload_video_tus,
    validate_media_against_criteria,
    verify_authenticated_aparat_username,
)

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_LEDGER = ROOT / "data" / "aparat_shorts_delivery_ledger.json"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_ledger(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"version": 1, "deliveries": {}}
    except (OSError, json.JSONDecodeError) as exc:
        raise AparatShortsUploadError("Aparat Shorts delivery ledger is unreadable.") from exc
    if not isinstance(data, dict) or not isinstance(data.get("deliveries"), dict):
        raise AparatShortsUploadError("Aparat Shorts delivery ledger has an invalid structure.")
    data.setdefault("version", 1)
    return data


def _write_ledger(path: Path, ledger: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)


def _identity_text(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _post_description_matches(post: dict[str, Any], description: str) -> bool:
    expected = _identity_text(description)
    found = _identity_text(post.get("description") or "")
    return bool(expected and found == expected)


def _reconcile_submission(
    *,
    username: str,
    description: str,
    expected_post_id: str | None,
) -> dict[str, Any] | None:
    snapshot = list_channel_shorts(username, count=50)
    for post in snapshot.get("posts", []):
        post_id = str(post.get("post_id") or "")
        # A description match alone is insufficient: require an actual
        # short_videos entry from the public Shorts profile API.
        if not post.get("video_ids"):
            continue
        if expected_post_id and post_id == expected_post_id:
            return post
        if _post_description_matches(post, description):
            return post
    return None


def publish_aparat_shorts_video(
    video_path: str | Path,
    title: str,
    description: str,
    *,
    env: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Convert, upload and create one verified public Shorts post.

    The caller must pass the Dayan-selected and price/SMS-verified output. Each
    GitHub run is idempotent. Ambiguous post submissions are quarantined and
    reconciled via the public profile instead of being blindly repeated.
    """
    source_env = env if env is not None else os.environ
    username = str(source_env.get("APARAT_SHORTS_TARGET_USERNAME", "OfferChin")).strip().lstrip("@")
    if username.casefold() != "offerchin":
        raise AparatShortsUploadError("Configured Shorts destination must be OfferChin.")
    cookie = str(source_env.get("APARAT_COOKIE_HEADER", "")).strip()
    if not cookie:
        raise AparatShortsUploadError("Aparat Shorts session is not configured.")
    source_id = str(source_env.get("DAYAN_APARAT_SHORTS_SOURCE_ID", "")).strip()
    product_code = str(source_env.get("DAYAN_APARAT_SHORTS_PRODUCT_CODE", "")).strip()
    run_id = str(source_env.get("GITHUB_RUN_ID", "manual")).strip()
    attempt = str(source_env.get("GITHUB_RUN_ATTEMPT", "1")).strip()
    if not source_id.isdigit() or int(source_id) <= 0 or not product_code.isdigit():
        raise AparatShortsUploadError("Dayan did not provide a valid source/product identity.")
    desc = str(description or "").strip()
    if not desc or len(desc) > 5000:
        raise AparatShortsUploadError("Shorts description is empty or too long.")
    video = Path(video_path)
    if not video.is_file() or video.stat().st_size <= 0:
        raise AparatShortsUploadError("Dayan's rendered Shorts video is missing.")
    source_sha = hashlib.sha256(video.read_bytes()).hexdigest()
    # Idempotency is global across GitHub runs, not scoped to a workflow run.
    # A new run must reconcile the previous result instead of creating a
    # duplicate public post after an interrupted/failed runner.
    publication_key = f"{source_id}:{product_code}"
    ledger_path = Path(source_env.get("DAYAN_APARAT_SHORTS_LEDGER", str(DEFAULT_LEDGER)))
    ledger = _read_ledger(ledger_path)
    deliveries = ledger["deliveries"]
    existing = deliveries.get(publication_key)
    if isinstance(existing, dict):
        status = str(existing.get("status") or "")
        if status in {"published", "published_unverified", "submission_unknown"}:
            # Reruns reconcile only. They never issue a second public POST.
            try:
                matched = _reconcile_submission(
                    username=username,
                    description=desc,
                    expected_post_id=str(existing.get("post_id") or "") or None,
                )
            except Exception:
                matched = None
            if matched:
                existing.update({
                    "status": "published",
                    "post_id": str(matched.get("post_id") or existing.get("post_id") or ""),
                    "public_verified_at": _now(),
                    "visibility": "public",
                })
                _write_ledger(ledger_path, ledger)
                return {"status": "published", "post_id": existing["post_id"], "visibility": "public", "idempotent_reconcile": True}
            return {"status": "submission_unknown", "error_code": "prior_post_submission_not_reconciled", "visibility": "unknown", "attempt_started": True}
        if status == "post_submission_started":
            try:
                matched = _reconcile_submission(
                    username=username,
                    description=desc,
                    expected_post_id=str(existing.get("post_id") or "") or None,
                )
            except Exception:
                matched = None
            if matched:
                existing.update({
                    "status": "published",
                    "post_id": str(matched.get("post_id") or existing.get("post_id") or ""),
                    "public_verified_at": _now(),
                    "visibility": "public",
                })
                _write_ledger(ledger_path, ledger)
                return {"status": "published", "post_id": existing["post_id"], "visibility": "public", "idempotent_reconcile": True}
            existing["status"] = "submission_unknown"
            existing["last_reconciled_at"] = _now()
            _write_ledger(ledger_path, ledger)
            return {"status": "submission_unknown", "error_code": "post_submission_may_have_been_accepted", "visibility": "unknown", "attempt_started": True}

    # Prevent a same-run new attempt from using a different file or caption.
    record: dict[str, Any] = {
        "publication_key": publication_key,
        "run_id": run_id,
        "run_attempt": attempt,
        "source_post_id": int(source_id),
        "product_code": product_code,
        "target_username": username,
        "title": str(title or "")[:300],
        "description": desc,
        "rendered_video_sha256": source_sha,
        "status": "preparing",
        "created_at": _now(),
        "visibility": "unknown",
        "public_post_created": False,
    }
    deliveries[publication_key] = record
    _write_ledger(ledger_path, ledger)

    try:
        verified_username = verify_authenticated_aparat_username(cookie, username)
        if verified_username.casefold() != "offerchin":
            raise AparatShortsUploadError("Authenticated Aparat account does not match OfferChin.")
        criteria = read_upload_criteria(cookie)
        if not criteria.can_upload:
            raise AparatShortsUploadError("OfferChin is not permitted to upload Aparat Shorts.")
        record["account_verified"] = verified_username
        record["permission_verified"] = True
        record["status"] = "converting"
        _write_ledger(ledger_path, ledger)

        validate_media_against_criteria(video, criteria)
        ffmpeg_params = request_conversion_plan(video, cookie)
        work_dir = Path(source_env.get("RUNNER_TEMP", str(video.parent))) / "aparat-shorts"
        work_dir.mkdir(parents=True, exist_ok=True)
        converted = work_dir / f"dayan-{source_id}-{product_code}-shorts.mp4"
        cover = work_dir / f"dayan-{source_id}-{product_code}-cover.jpg"
        run_conversion(video, converted, ffmpeg_params, timeout_seconds=600)
        media_metadata = validate_media_against_criteria(converted, criteria)
        converted_sha = hashlib.sha256(converted.read_bytes()).hexdigest()
        record["converted_sha256"] = converted_sha
        record["converted_bytes"] = converted.stat().st_size
        record["converted_metadata"] = media_metadata
        record["status"] = "converted"
        _write_ledger(ledger_path, ledger)

        record["status"] = "media_upload_started"
        record["media_upload_started_at"] = _now()
        _write_ledger(ledger_path, ledger)
        tus = upload_video_tus(converted, criteria, cookie)
        record["media_id"] = tus.server_file_id
        record["uploaded_bytes"] = tus.bytes_uploaded
        record["uploaded_sha256"] = tus.sha256
        record["status"] = "media_uploaded"
        _write_ledger(ledger_path, ledger)

        create_cover_image(converted, cover, criteria, at_seconds=min(1.0, max(0.0, media_metadata["duration_seconds"] / 2)))
        record["status"] = "cover_upload_started"
        record["cover_upload_started_at"] = _now()
        _write_ledger(ledger_path, ledger)
        cover_id = upload_short_cover(cover, criteria, cookie)
        record["cover_id"] = cover_id
        record["status"] = "assets_uploaded"
        _write_ledger(ledger_path, ledger)

        # Write-ahead marker before the irreversible public POST.
        record["status"] = "post_submission_started"
        record["post_submission_started_at"] = _now()
        _write_ledger(ledger_path, ledger)
        try:
            response = create_short_post(
                server_file_id=tus.server_file_id,
                cover_id=cover_id,
                description=desc,
                is_product=True,
                comment_policy="EVERYONE",
                cookie_header=cookie,
            )
        except Exception as exc:
            record["submission_error_type"] = type(exc).__name__
            record["submission_error_code"] = str(getattr(exc, "code", "shorts_post_submission_unknown"))[:100]
            record["submission_http_status"] = getattr(exc, "http_status", None)
            record["submission_api_status"] = getattr(exc, "api_status", None)
            diagnostics = getattr(exc, "diagnostics", None)
            if isinstance(diagnostics, dict):
                record["submission_diagnostics"] = diagnostics
            submitted = getattr(exc, "submission_started", None)
            if submitted is False:
                # The API explicitly rejected the POST. Keep the uploaded
                # media/cover IDs and allow a deliberate corrected one-shot.
                record["status"] = "post_rejected"
                record["last_reconciled_at"] = _now()
                record["public_post_created"] = False
                _write_ledger(ledger_path, ledger)
                return {
                    "status": "retry",
                    "error_code": record["submission_error_code"],
                    "http_status": record["submission_http_status"],
                    "api_status": record["submission_api_status"],
                    "visibility": "unknown",
                    "attempt_started": True,
                    "submission_started": False,
                }
            record["status"] = "submission_unknown"
            record["last_reconciled_at"] = _now()
            _write_ledger(ledger_path, ledger)
            try:
                matched = _reconcile_submission(username=username, description=desc, expected_post_id=None)
            except Exception:
                matched = None
            if matched:
                record["status"] = "published"
                record["post_id"] = str(matched.get("post_id") or "")
                record["public_verified_at"] = _now()
                record["visibility"] = "public"
                record["public_post_created"] = True
                _write_ledger(ledger_path, ledger)
                return {"status": "published", "post_id": record["post_id"], "visibility": "public", "source_post_id": int(source_id)}
            _write_ledger(ledger_path, ledger)
            return {
                "status": "submission_unknown",
                "error_code": record["submission_error_code"],
                "http_status": record["submission_http_status"],
                "api_status": record["submission_api_status"],
                "visibility": "unknown",
                "attempt_started": True,
                "submission_started": True,
            }

        response_data = response.get("data") if isinstance(response.get("data"), dict) else {}
        raw_post_id = response_data.get("id") or response.get("id")
        post_id = str(raw_post_id or "").strip()
        record["post_id"] = post_id or None
        record["status"] = "published_unverified"
        record["post_api_response_status"] = response.get("status")
        record["post_api_accepted_at"] = _now()
        record["public_post_created"] = True
        _write_ledger(ledger_path, ledger)

        matched = None
        for _ in range(3):
            try:
                matched = _reconcile_submission(
                    username=username,
                    description=desc,
                    expected_post_id=post_id or None,
                )
            except Exception:
                matched = None
            if matched:
                break
        if matched:
            final_id = str(matched.get("post_id") or post_id or "")
            record.update({
                "status": "published",
                "post_id": final_id,
                "visibility": "public",
                "public_verified_at": _now(),
                "public_views_at_verification": int(matched.get("views") or 0),
            })
            _write_ledger(ledger_path, ledger)
            return {
                "status": "published",
                "post_id": final_id,
                "visibility": "public",
                "source_post_id": int(source_id),
                "product_code": product_code,
            }
        record["status"] = "published_unverified"
        record["visibility"] = "unknown"
        _write_ledger(ledger_path, ledger)
        return {"status": "published_unverified", "post_id": post_id, "error_code": "shorts_post_not_yet_visible_in_public_profile", "visibility": "unknown", "attempt_started": True}

    except Exception as exc:
        # Any timeout/error after a write request begins is quarantined. TUS
        # create, cover creation and public POST must never be blindly repeated.
        write_in_flight = record.get("status") in {
            "media_upload_started",
            "cover_upload_started",
            "post_submission_started",
        }
        record["status"] = "submission_unknown" if write_in_flight else "preparation_failed"
        record["error_type"] = type(exc).__name__
        record["failed_at"] = _now()
        _write_ledger(ledger_path, ledger)
        return {
            "status": "submission_unknown" if write_in_flight else "retry",
            "error_code": (
                f"{record.get('status')}_after_write_started"
                if write_in_flight else type(exc).__name__
            ),
            "visibility": "unknown",
            "attempt_started": True if write_in_flight else False,
            "submission_started": True if write_in_flight else False,
        }
    finally:
        cookie = ""
