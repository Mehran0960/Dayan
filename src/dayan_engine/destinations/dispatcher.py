"""Concurrent, best-effort publishing to all configured Dayan destinations.

Each destination has its own credential gate and exception boundary. All selected
providers start concurrently, so a slow or failed provider does not delay the
others. Completion callbacks run on the coordinator thread to keep state writes
serialized. Ambiguous post-submit outcomes remain unknown to prevent duplicates.
"""
from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping

from dayan_engine.destinations.common import assert_public_content_allowed


DESTINATIONS = ("aparat", "aparat_shorts", "filo", "youtube", "telegram", "bale", "rubika", "eitaa", "rubino")


def _configured(name: str, env: Mapping[str, str]) -> bool:
    if name == "aparat":
        value = str(env.get("APARAT_COOKIE_HEADER", "")).strip()
        return bool(value and "\\r" not in value and "\\n" not in value)
    if name == "aparat_shorts":
        enabled = str(env.get("DAYAN_APARAT_SHORTS_PUBLISH_ENABLED", "false")).strip().lower()
        username = str(env.get("APARAT_SHORTS_TARGET_USERNAME", "")).strip().lstrip("@")
        cookie = str(env.get("APARAT_COOKIE_HEADER", "")).strip()
        return bool(
            enabled in {"1", "true", "yes", "on"}
            and username.casefold() == "offerchin"
            and cookie
            and "\\r" not in cookie
            and "\\n" not in cookie
        )
    if name == "filo":
        return bool(
            str(env.get("FILO_USER", "")).strip()
            and str(env.get("FILO_PASS", "")).strip()
        )
    if name == "youtube":
        return all(
            str(env.get(key, "")).strip()
            for key in (
                "YOUTUBE_CLIENT_ID",
                "YOUTUBE_CLIENT_SECRET",
                "YOUTUBE_REFRESH_TOKEN",
            )
        )
    if name == "telegram":
        return bool(
            str(env.get("OFFERCHIN_TELEGRAM_BOT_TOKEN", "")).strip()
            and str(env.get("OFFERCHIN_TELEGRAM_CHAT_ID", "@OfferChin")).strip()
        )
    if name == "bale":
        return bool(
            str(env.get("BALE_BOT_TOKEN", "")).strip()
            and str(env.get("BALE_CHANNEL_ID", "")).strip()
        )
    if name == "rubika":
        return bool(
            str(env.get("RUBIKA_BOT_TOKEN", "")).strip()
            and (
                str(env.get("RUBIKA_CHANNEL_ID", "")).strip()
                or str(env.get("RUBIKA_CHANNEL_USERNAME", "")).strip()
            )
        )
    if name == "eitaa":
        enabled = str(env.get("EITAA_ENABLE_PUBLISHING", "false")).strip().lower()
        return bool(
            enabled in {"1", "true", "yes", "on"}
            and str(env.get("EITAA_BOT_TOKEN", "")).strip()
            and str(env.get("EITAA_CHANNEL_ID", "")).strip()
        )
    if name == "rubino":
        enabled = str(env.get("RUBINO_ENABLE_PUBLISHING", "false")).strip().lower()
        return bool(
            enabled in {"1", "true", "yes", "on"}
            and str(env.get("RUBINO_AUTH", "")).strip()
            and (
                str(env.get("RUBINO_PROFILE_ID", "")).strip()
                or str(env.get("RUBINO_USERNAME", "")).strip()
            )
        )
    return False


def _safe_error_code(exc: Exception) -> str:
    """Return only a non-secret error category, never provider request bodies."""
    code = getattr(exc, "code", "")
    if code:
        return " ".join(str(code).split())[:120]
    return type(exc).__name__[:80]


def _notify(
    callback: Callable[[str, dict], None] | None,
    destination: str,
    outcome: dict,
) -> None:
    if callback is None:
        return
    try:
        callback(destination, dict(outcome))
    except Exception as exc:
        # Persistence trouble for one status must not prevent sibling uploads.
        print(
            f"DAYAN_EXTERNAL_STATE_PERSIST_FAILED destination={destination} "
            f"error={type(exc).__name__}; sibling attempts continue."
        )


def publish_to_destinations(
    video_path: str | Path,
    title: str,
    description: str,
    *,
    discount_percent: object = None,
    env: Mapping[str, str] | None = None,
    adapters: Mapping[str, Mapping[str, Callable]] | None = None,
    on_result: Callable[[str, dict], None] | None = None,
    messenger_caption: str | None = None,
) -> dict[str, dict]:
    """Attempt all selected destinations concurrently and return stable ordered outcomes."""
    assert_public_content_allowed(
        title=title,
        description=description,
        messenger_caption=messenger_caption or "",
    )
    source = env if env is not None else os.environ
    raw_allowlist = str(source.get("DAYAN_DESTINATION_ALLOWLIST", "")).strip()
    if raw_allowlist:
        allowed = {item.strip().lower() for item in raw_allowlist.split(",") if item.strip()}
        unknown = allowed.difference(DESTINATIONS)
        if unknown:
            raise ValueError("DAYAN_DESTINATION_ALLOWLIST contains an unknown destination.")
        if not allowed:
            raise ValueError("DAYAN_DESTINATION_ALLOWLIST cannot be empty.")
        selected_destinations = tuple(
            name for name in DESTINATIONS if name in allowed
        )
    else:
        selected_destinations = DESTINATIONS

    video = Path(video_path)
    results: dict[str, dict] = {}

    def attempt_one(destination: str) -> dict:
        outcome: dict = {
            "status": "pending_credentials",
            "attempted_at": datetime.now(timezone.utc).isoformat(),
            "url": "",
            "visibility": "unknown",
            "error_code": "",
            "attempt_started": False,
        }
        try:
            if (
                destination == "filo"
                and str(source.get("DAYAN_FILO_LOGIN_PAUSED", "false")).strip().lower()
                in {"1", "true", "yes", "on"}
            ):
                outcome["status"] = "login_cooldown_hold"
                outcome["error_code"] = "filo_login_backoff_active"
                outcome["attempt_started"] = False
                outcome["submission_started"] = False
                outcome["completed_at"] = datetime.now(timezone.utc).isoformat()
                return outcome

            if (
                destination == "youtube"
                and str(source.get("DAYAN_YOUTUBE_UPLOAD_PAUSED", "false")).strip().lower()
                in {"1", "true", "yes", "on"}
            ):
                outcome["status"] = "daily_limit_hold"
                outcome["error_code"] = "youtube_daily_upload_limit_hold_active"
                outcome["attempt_started"] = False
                outcome["completed_at"] = datetime.now(timezone.utc).isoformat()
                return outcome

            if adapters is not None and destination in adapters:
                adapter = adapters[destination]
                available = bool(adapter.get("available", True))
                publish = adapter.get("publish")
            else:
                available = _configured(destination, source)
                publish = None

            if not available:
                outcome["status"] = "pending_credentials"
                outcome["error_code"] = "required_credentials_missing"
            elif not video.is_file() or video.stat().st_size <= 0:
                outcome["status"] = "retry"
                outcome["error_code"] = "video_file_missing_or_empty"
            else:
                outcome["attempt_started"] = True

                if publish is None and destination == "aparat_shorts":
                    from dayan_engine.destinations.aparat_shorts_adapter import (
                        publish_aparat_shorts_video,
                    )

                    result = publish_aparat_shorts_video(
                        video, title, description, env=dict(source)
                    )

                elif publish is None and destination == "aparat":
                    from dayan_engine.destinations.aparat import upload_aparat_video

                    if str(
                        source.get("DAYAN_APARAT_UPLOAD_ENABLED", "true")
                    ).strip().lower() not in {"1", "true", "yes"}:
                        outcome["status"] = "disabled"
                        outcome["error_code"] = "dayan_aparat_upload_disabled"
                        outcome["attempt_started"] = False
                        outcome["completed_at"] = datetime.now(timezone.utc).isoformat()
                        return outcome

                    if str(source.get("APARAT_VIDEO_PASS", "0")).strip() != "0":
                        outcome["status"] = "blocked_non_public_test_mode"
                        outcome["error_code"] = "aparat_public_mode_not_enabled"
                        outcome["attempt_started"] = False
                        outcome["completed_at"] = datetime.now(timezone.utc).isoformat()
                        return outcome

                    result = upload_aparat_video(
                        video, title, description=description, env=source
                    )

                elif publish is None and destination == "filo":
                    from dayan_engine.destinations.filo import (
                        filo_credentials_available,
                        upload_filo_video,
                    )

                    if not filo_credentials_available(source):
                        raise RuntimeError("filo_credentials_unavailable")
                    result = upload_filo_video(
                        video, title, description, env=source
                    )

                elif publish is None and destination == "youtube":
                    from dayan_engine.destinations.youtube import (
                        upload_youtube_video,
                        youtube_credentials_available,
                    )

                    if not youtube_credentials_available(source):
                        raise RuntimeError("youtube_oauth_credentials_unavailable")
                    result = upload_youtube_video(
                        video,
                        title,
                        discount_percent,
                        description=description,
                        env=source,
                    )

                elif publish is None and destination == "telegram":
                    from dayan_engine.destinations.messengers import upload_telegram_video

                    result = upload_telegram_video(
                        video, title, messenger_caption or description, env=source
                    )

                elif publish is None and destination == "bale":
                    from dayan_engine.destinations.messengers import upload_bale_video

                    result = upload_bale_video(
                        video, title, messenger_caption or description, env=source
                    )

                elif publish is None and destination == "rubika":
                    from dayan_engine.destinations.messengers import upload_rubika_video

                    result = upload_rubika_video(
                        video, title, messenger_caption or description, env=source
                    )

                elif publish is None and destination == "eitaa":
                    from dayan_engine.destinations.messengers import upload_eitaa_video

                    result = upload_eitaa_video(
                        video, title, messenger_caption or description, env=source
                    )

                elif publish is None and destination == "rubino":
                    from dayan_engine.destinations.rubino import upload_rubino_video

                    result = upload_rubino_video(
                        video, title, messenger_caption or description, env=source
                    )
                else:
                    if not callable(publish):
                        raise RuntimeError("destination_adapter_missing")
                    result = publish(
                        video, title, description, discount_percent, source
                    )

                result = result if isinstance(result, dict) else {}
                if destination == "aparat_shorts":
                    raw_status = str(result.get("status") or "submission_unknown")
                    outcome["post_id"] = str(result.get("post_id") or "")
                    outcome["source_post_id"] = str(result.get("source_post_id") or "")
                    outcome["product_code"] = str(result.get("product_code") or "")
                    outcome["error_code"] = str(result.get("error_code") or "")[:120]
                    if raw_status == "published" and result.get("visibility") == "public":
                        outcome["status"] = "uploaded"
                        outcome["visibility"] = "public"
                        outcome["submission_started"] = True
                    elif raw_status in {"published_unverified", "submission_unknown"}:
                        outcome["status"] = "upload_result_unknown"
                        outcome["visibility"] = "unknown"
                        outcome["submission_started"] = True
                    else:
                        outcome["status"] = "retry"
                        outcome["visibility"] = "unknown"
                        outcome["submission_started"] = False

                elif destination == "aparat":
                    outcome["url"] = str(result.get("url") or "")
                    outcome["visibility"] = str(result.get("visibility") or "unknown")
                    for field in ("video_id", "video_hash"):
                        value = str(result.get(field) or "").strip()
                        if value:
                            outcome[field] = value
                    verification = result.get("verification")
                    if isinstance(verification, dict):
                        outcome["verification"] = {
                            key: verification[key]
                            for key in ("verified", "reason", "process", "is_hidden", "video_id")
                            if key in verification
                        }
                    if outcome["visibility"] == "public" and outcome["url"]:
                        outcome["status"] = "uploaded"
                    elif outcome["visibility"] == "non_public_test":
                        outcome["status"] = "uploaded_non_public_test"
                    else:
                        outcome["status"] = "uploaded_unverified_visibility"
                    outcome["error_code"] = str(
                        result.get("lookup_error") or ""
                    )[:120]

                elif destination == "filo":
                    outcome["status"] = str(
                        result.get("status") or "upload_result_unknown"
                    )
                    outcome["url"] = str(result.get("public_url") or "")
                    outcome["visibility"] = str(result.get("visibility") or "unknown")
                    outcome["error_code"] = str(
                        result.get("error_code") or ""
                    )[:120]
                    if result.get("http_status") is not None:
                        try:
                            outcome["http_status"] = int(result["http_status"])
                        except (TypeError, ValueError, OverflowError):
                            pass
                    if result.get("submission_started") is not None:
                        outcome["submission_started"] = bool(result["submission_started"])

                elif destination == "youtube":
                    outcome["status"] = "uploaded"
                    outcome["url"] = str(result.get("url") or "")
                    outcome["visibility"] = "public"
                    outcome["video_id"] = str(result.get("video_id") or "")
                    if not outcome["url"]:
                        outcome["status"] = "uploaded_unverified_url"

                else:
                    outcome["status"] = str(result.get("status") or "uploaded")
                    outcome["url"] = str(result.get("url") or "")
                    outcome["visibility"] = str(result.get("visibility") or "public")
                    outcome["message_id"] = str(result.get("message_id") or "")
                    if destination == "rubino" and isinstance(result.get("submission_started"), bool):
                        outcome["submission_started"] = result["submission_started"]
                    if destination == "rubino":
                        outcome["api_version"] = 1
                        api_host = str(result.get("api_host") or "").strip()
                        if api_host:
                            outcome["api_host"] = api_host[:120]
                    if not outcome["message_id"]:
                        outcome["status"] = "uploaded_unverified_receipt"

        except Exception as exc:
            submission_boundary = getattr(exc, "submission_started", None)
            outcome["submission_started"] = (
                submission_boundary if isinstance(submission_boundary, bool) else None
            )
            if destination == "youtube" and getattr(exc, "code", "") == "youtube_daily_upload_limit_reached":
                outcome["status"] = "daily_limit_reached"
                try:
                    outcome["retry_after_seconds"] = int(getattr(exc, "retry_after_seconds", 86400))
                except (TypeError, ValueError, OverflowError):
                    outcome["retry_after_seconds"] = 86400
            elif submission_boundary is True:
                outcome["status"] = "upload_result_unknown"
            else:
                outcome["status"] = "retry"
            outcome["error_code"] = _safe_error_code(exc)

        outcome["completed_at"] = datetime.now(timezone.utc).isoformat()
        return outcome

    
    # Network-bound provider uploads run in parallel. The main thread collects
    # completed results and invokes callbacks one at a time, preventing concurrent
    # read-modify-write races in the shared publication state file.
    if not selected_destinations:
        return {}
    with ThreadPoolExecutor(
        max_workers=len(selected_destinations),
        thread_name_prefix="dayan-destination",
    ) as executor:
        futures = {
            executor.submit(attempt_one, destination): destination
            for destination in selected_destinations
        }
        for future in as_completed(futures):
            destination = futures[future]
            try:
                outcome = future.result()
            except Exception as exc:
                outcome = {
                    "status": "retry",
                    "attempted_at": datetime.now(timezone.utc).isoformat(),
                    "completed_at": datetime.now(timezone.utc).isoformat(),
                    "url": "",
                    "visibility": "unknown",
                    "error_code": _safe_error_code(exc),
                    "attempt_started": False,
                    "submission_started": None,
                }
            results[destination] = outcome
            _notify(on_result, destination, outcome)

    # Keep the public return order deterministic even though completion is concurrent.
    return {destination: results[destination] for destination in selected_destinations}

