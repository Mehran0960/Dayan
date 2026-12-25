#!/usr/bin/env python3
"""Safe Dayan delivery verification, retry and schedule watchdog."""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import tempfile
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from dayan_engine.destinations.dispatcher import publish_to_destinations  # noqa: E402
from dayan_engine.destinations.filo import verify_existing_filo_videos  # noqa: E402
from scripts.dayan_filo_retry import MAX_MEDIA_BYTES, _read_qa_message, _read_url  # noqa: E402

STATE_PATH = ROOT / "scripts" / "dayan_test_publisher" / "state.json"
MAX_AGE_HOURS = 72
MAX_ATTEMPTS = 4
CLAIM_TTL_MINUTES = 30
VERIFY_LIMIT = 4
FILO_LOGIN_BACKOFF_MINUTES = 60
FILO_ACCOUNT_LOGIN_GUARD_MINUTES = 35
WATCHDOG_RECENT_RUN_GRACE_MINUTES = 6
WATCHDOG_STALE_RUN_TIMEOUT_MINUTES = 45
RETRYABLE_HTTP_STATUSES = {408, 425, 429, 500, 502, 503, 504}
PERMANENT_PRE_SUBMIT_ERROR_MARKERS = (
    "request_rejected",
    "credentials_rejected",
    "captcha_required",
    "otp_required",
    "account_restricted",
    "access_forbidden",
    "channel_id_unresolved",
    "upload_url_invalid",
    "file_id_missing",
)
SUCCESS = {"uploaded", "published", "submitted_pending_approval"}

def now() -> datetime:
    return datetime.now(timezone.utc)

def stamp() -> str:
    return now().isoformat()

def parse_time(value) -> datetime | None:
    try:
        dt = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None

def read_state() -> dict:
    try:
        data = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {"review_shorts": [], "external_delivery_ledger": {}}

def save_state(state: dict) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    temp = STATE_PATH.with_suffix(".json.tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(STATE_PATH)

def key_for(source_id, product_code) -> str:
    return f"{int(source_id)}:{str(product_code).strip()}"

def find_review(state: dict, key: str) -> dict | None:
    """Return the newest QA media record for a source/product ledger key.

    A source can be prepared more than once. The delivery ledger is keyed by
    source and product, so repairs must use the latest matching QA message,
    not an older video/caption from the first historical occurrence.
    """
    source_id, product_code = key.split(":", 1)
    matches = [
        (index, row)
        for index, row in enumerate(state.get("review_shorts", []))
        if isinstance(row, dict)
        and str(row.get("source_message_id") or "") == source_id
        and str(row.get("product_code") or "") == product_code
    ]
    if not matches:
        return None
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    return max(
        matches,
        key=lambda item: (parse_time(item[1].get("published_at")) or oldest, item[0]),
    )[1]

def ledger_entry(state: dict, key: str) -> dict:
    ledger = state.setdefault("external_delivery_ledger", {})
    if not isinstance(ledger, dict):
        ledger = {}
        state["external_delivery_ledger"] = ledger
    entry = ledger.setdefault(key, {})
    if not isinstance(entry, dict):
        entry = {}
        ledger[key] = entry
    if not isinstance(entry.get("destinations"), dict):
        entry["destinations"] = {}
    return entry

def set_delivery(state: dict, key: str, dest: str, outcome: dict) -> None:
    entry = ledger_entry(state, key)
    entry["destinations"][dest] = dict(outcome)
    entry["updated_at"] = stamp()
    review = find_review(state, key)
    if review is not None:
        review.setdefault("external_deliveries", {})[dest] = dict(outcome)

def configured(dest: str) -> bool:
    e = os.environ
    if dest == "aparat":
        return "AuthV1=" in e.get("APARAT_COOKIE_HEADER", "")
    if dest == "filo":
        return bool(e.get("FILO_USER", "").strip() and e.get("FILO_PASS", "").strip())
    if dest == "youtube":
        return all(e.get(x, "").strip() for x in ("YOUTUBE_CLIENT_ID", "YOUTUBE_CLIENT_SECRET", "YOUTUBE_REFRESH_TOKEN"))
    if dest == "telegram":
        return bool(e.get("OFFERCHIN_TELEGRAM_BOT_TOKEN", "").strip() and e.get("OFFERCHIN_TELEGRAM_CHAT_ID", "@OfferChin").strip())
    if dest == "bale":
        return bool(e.get("BALE_BOT_TOKEN", "").strip() and e.get("BALE_CHANNEL_ID", "").strip())
    if dest == "rubika":
        return bool(e.get("RUBIKA_BOT_TOKEN", "").strip() and (e.get("RUBIKA_CHANNEL_ID", "").strip() or e.get("RUBIKA_CHANNEL_USERNAME", "offerchin").strip()))
    if dest == "eitaa":
        enabled = e.get("EITAA_ENABLE_PUBLISHING", "false").strip().lower() in {"1", "true", "yes", "on"}
        return enabled and bool(e.get("EITAA_BOT_TOKEN", "").strip() and e.get("EITAA_CHANNEL_ID", "").strip())
    if dest == "rubino":
        enabled = e.get("RUBINO_ENABLE_PUBLISHING", "false").strip().lower() in {"1", "true", "yes", "on"}
        has_profile_selector = bool(
            e.get("RUBINO_PROFILE_ID", "").strip()
            or e.get("RUBINO_USERNAME", "OfferChin").strip()
        )
        return enabled and bool(e.get("RUBINO_AUTH", "").strip() and has_profile_selector)
    return False

def qa_context(review: dict) -> tuple[str, str, str, str]:
    message_id = int(review.get("destination_message_id") or 0)
    if message_id <= 0:
        raise RuntimeError("qa_message_id_missing")
    media_url, caption = _read_qa_message(message_id)
    plain = html.unescape(re.sub(r"<[^>]+>", "", caption or "")).replace("\xa0", " ").strip()
    first = next((x.strip() for x in plain.splitlines() if x.strip()), "")
    title = re.sub(r"^[🛍\s]+", "", first).strip()
    if len(title) < 4:
        raise RuntimeError("qa_caption_title_missing")
    return media_url, caption, title, plain

def repair_history(state: dict, key: str, dest: str) -> list:
    history = state.setdefault("delivery_repair_history", {})
    if not isinstance(history, dict):
        history = {}
        state["delivery_repair_history"] = history
    record_key = f"{key}:{dest}"
    if not isinstance(history.get(record_key), list):
        history[record_key] = []
    return history[record_key]

def retryable_before_submission(dest: str, row: dict) -> bool:
    """Return true only for failures known to precede a public-send boundary."""
    boundary = row.get("submission_started")
    code = str(row.get("error_code") or "").strip().casefold()
    # Legacy non-Rubika adapters persist the explicit boolean even when they
    # do not provide a useful code. That boundary alone proves no public post
    # was submitted and remains safe to recover.
    if not code:
        return boundary is False and dest != "rubika"
    # Backward-compatible legacy Rubika records sometimes omit the boolean
    # boundary field, but this exact code is emitted only before sendFile.
    explicit_pre_send_marker = (
        dest == "rubika"
        and "network_failure_before_publication" in code
    )
    if boundary is not False and not explicit_pre_send_marker:
        return False
    if code.startswith("repair_preparation_"):
        return True
    http_match = re.search(r"(?:^|_)http[_-]?(\d{3})(?:_|$)", code)
    if http_match:
        return int(http_match.group(1)) in RETRYABLE_HTTP_STATUSES
    if any(marker in code for marker in PERMANENT_PRE_SUBMIT_ERROR_MARKERS):
        return False
    if dest == "rubika":
        return any(token in code for token in (
            "network_failure_before_publication",
            "networkerror",
            "connectionerror",
            "connectiontimeout",
            "timeouterror",
            "timeout",
            "ratelimit",
            "too_many_requests",
            "temporarily_unavailable",
            "server_busy",
            "try_again",
        ))
    return True


def safe_retry(dest: str, row: dict) -> bool:
    status = str(row.get("status") or "")
    if status == "pending_credentials":
        return row.get("attempt_started") is False and configured(dest)
    if status == "login_cooldown_hold":
        return dest == "filo" and row.get("attempt_started") is False and configured(dest)
    if status != "retry":
        return False
    if dest == "rubino":
        if row.get("submission_started") is not False:
            return False
        code = re.sub(r"[^a-z0-9]", "", str(row.get("error_code") or "").casefold())
        return (
            any(token in code for token in (
                "networkerror", "connectionerror", "connectiontimeout",
                "timeouterror", "timeout", "servererror", "serverdisconnected",
                "clientconnector", "clientoserror", "connectionreset",
                "brokenpipe", "proxyerror", "sslerror",
            ))
            or any(f"http{status}" in code for status in RETRYABLE_HTTP_STATUSES)
        )
    return retryable_before_submission(dest, row)

def expire_claim(state: dict) -> None:
    claim = state.get("delivery_repair_claim")
    if not isinstance(claim, dict) or claim.get("status") not in {"claimed", "attempting"}:
        return
    created = parse_time(claim.get("claimed_at"))
    if created and now() - created < timedelta(minutes=CLAIM_TTL_MINUTES):
        return

    batch_items = claim.get("items")
    if isinstance(batch_items, list):
        key = str(claim.get("key") or "")
        if claim.get("status") == "attempting" and key:
            for item in batch_items:
                if not isinstance(item, dict):
                    continue
                dest = str(item.get("destination") or "")
                if not dest:
                    continue
                old = ledger_entry(state, key)["destinations"].get(dest, {})
                old = dict(old) if isinstance(old, dict) else {}
                old.update({
                    "status": "upload_result_unknown",
                    "visibility": "unknown",
                    "submission_started": None,
                    "error_code": "self_heal_batch_interrupted_after_send_boundary",
                })
                set_delivery(state, key, dest, old)
        state["delivery_repair_claim"] = None
        state["delivery_repair_last_expired"] = {
            "key": key,
            "destination": ",".join(
                str(item.get("destination") or "")
                for item in batch_items if isinstance(item, dict)
            ),
            "at": stamp(),
        }
        return

    key, dest = str(claim.get("key") or ""), str(claim.get("destination") or "")
    if claim.get("status") == "attempting" and key and dest:
        old = ledger_entry(state, key)["destinations"].get(dest, {})
        old = dict(old) if isinstance(old, dict) else {}
        old.update({
            "status": "upload_result_unknown",
            "visibility": "unknown",
            "submission_started": None,
            "error_code": "self_heal_attempt_interrupted_after_send_boundary",
        })
        set_delivery(state, key, dest, old)
    state["delivery_repair_claim"] = None
    state["delivery_repair_last_expired"] = {
        "key": key, "destination": dest, "at": stamp()
    }

def filo_login_backoff_active(state: dict, current: datetime | None = None) -> bool:
    current = current or now()
    until = parse_time(state.get("filo_login_backoff_until"))
    return bool(until and current < until)


def filo_account_login_guard_active(state: dict, current: datetime | None = None) -> bool:
    current = current or now()
    attempted = parse_time(state.get("filo_account_login_attempted_at"))
    return bool(
        attempted
        and current - attempted < timedelta(minutes=FILO_ACCOUNT_LOGIN_GUARD_MINUTES)
    )


def verify_existing(state: dict) -> int:
    """Read-only checks; batch Filo items through one authenticated browser session."""
    ledger = state.get("external_delivery_ledger", {})
    aparat_tasks = []
    filo_tasks = []
    if not isinstance(ledger, dict):
        return 0
    for key, entry in ledger.items():
        review = find_review(state, str(key))
        if review is None:
            continue
        for dest, row in (entry.get("destinations") or {}).items():
            if not isinstance(row, dict):
                continue
            status = row.get("status")
            last_checked = parse_time(row.get("last_verified_at"))
            if last_checked and now() - last_checked < timedelta(hours=4):
                continue
            if dest == "aparat" and status == "uploaded_unverified_visibility" and row.get("video_hash"):
                aparat_tasks.append((str(key), dest, row, review))
            elif dest == "filo" and status in {"rejected_by_filo", "submitted_unconfirmed", "submitted_pending_approval"}:
                filo_tasks.append((str(key), dest, row, review))

    # Verify the newest deliveries first; older unresolved submissions remain
    # eligible for later bounded verification cycles.
    def _newest_review_first(task):
        return parse_time(task[3].get("published_at")) or datetime.min.replace(tzinfo=timezone.utc)

    aparat_tasks.sort(key=_newest_review_first, reverse=True)
    filo_tasks.sort(key=_newest_review_first, reverse=True)

    checked = 0
    for key, dest, row, review in aparat_tasks[:VERIFY_LIMIT]:
        try:
            _media, _caption, title, _plain = qa_context(review)
            from dayan_engine.destinations.aparat import APARAT_ORIGIN, verify_uploaded_aparat_video_with_retries
            result = verify_uploaded_aparat_video_with_retries(
                str(row["video_hash"]), title, env=os.environ,
                max_attempts=3, retry_delay_seconds=1,
            )
            updated = dict(row)
            updated["verification"] = result
            updated["last_verified_at"] = stamp()
            if result.get("verified"):
                updated.update({
                    "status": "uploaded", "visibility": "public",
                    "url": f"{APARAT_ORIGIN}/v/{row['video_hash']}", "error_code": "",
                })
            set_delivery(state, key, dest, updated)
            checked += 1
        except Exception as exc:
            print(f"DAYAN_HEAL_VERIFY_FAILED key={key} destination={dest} error_type={type(exc).__name__}; no resend.")

    current = now()
    if filo_tasks and filo_login_backoff_active(state, current):
        print(
            "DAYAN_FILO_VERIFY_SKIPPED reason=account_login_backoff "
            f"until={state.get('filo_login_backoff_until')}; other checks continue."
        )
    elif filo_tasks and filo_account_login_guard_active(state, current):
        print(
            "DAYAN_FILO_VERIFY_SKIPPED reason=recent_account_login "
            f"guard_minutes={FILO_ACCOUNT_LOGIN_GUARD_MINUTES}; one Filo login per cycle."
        )
    elif filo_tasks:
        prepared = []
        prepared_tasks = []
        for key, dest, row, review in filo_tasks[:VERIFY_LIMIT]:
            try:
                _media, _caption, title, _plain = qa_context(review)
                prepared.append({
                    "expected_title": title,
                    "expected_url": str(row.get("url") or ""),
                })
                prepared_tasks.append((key, dest, row, review))
            except Exception as exc:
                print(
                    f"DAYAN_HEAL_VERIFY_PREP_FAILED key={key} destination=filo "
                    f"error_type={type(exc).__name__}; no login attempted."
                )

        if prepared:
            # One account authentication and one /my/videos listing for up to
            # four records. This prevents a separate login for every pending video.
            state["filo_account_login_attempted_at"] = stamp()
            try:
                results = verify_existing_filo_videos(prepared, env=os.environ)
                state["filo_account_login_last_success_at"] = stamp()
                state.pop("filo_login_backoff_until", None)
                state.pop("filo_login_backoff_reason", None)
                for (key, dest, row, review), result in zip(prepared_tasks, results):
                    updated = dict(row)
                    updated["verification"] = result
                    updated["last_verified_at"] = result.get("checked_at") or stamp()
                    if result.get("found"):
                        updated.update({
                            "status": result["status"],
                            "visibility": result["visibility"],
                            "url": result["public_url"],
                            "error_code": "",
                            "submission_started": True,
                        })
                    set_delivery(state, key, dest, updated)
                    checked += 1
            except Exception as exc:
                backoff_until = now() + timedelta(minutes=FILO_LOGIN_BACKOFF_MINUTES)
                state["filo_login_backoff_until"] = backoff_until.isoformat()
                state["filo_login_backoff_reason"] = type(exc).__name__
                state["filo_login_last_failure_at"] = stamp()
                print(
                    "DAYAN_FILO_ACCOUNT_LOGIN_FAILED "
                    f"error_type={type(exc).__name__} "
                    f"backoff_minutes={FILO_LOGIN_BACKOFF_MINUTES}; "
                    "no per-video login retries will run in this recovery cycle."
                )

    state["delivery_self_heal_last_verify_at"] = stamp()
    state["delivery_self_heal_last_verify_count"] = checked
    print(
        f"DAYAN_HEAL_VERIFY_COMPLETE checked={checked} "
        f"filo_records_batched={min(len(filo_tasks), VERIFY_LIMIT)}; read-only only."
    )
    return checked

def candidates(state: dict) -> list[dict]:
    expire_claim(state)
    if isinstance(state.get("delivery_repair_claim"), dict):
        return []
    ledger = state.get("external_delivery_ledger", {})
    if not isinstance(ledger, dict):
        return []
    choices = []
    current = now()
    for key, entry in ledger.items():
        review = find_review(state, str(key))
        if review is None:
            continue
        posted = parse_time(review.get("published_at"))
        if posted is None or current - posted > timedelta(hours=MAX_AGE_HOURS):
            continue
        for dest, row in (entry.get("destinations") or {}).items():
            if not isinstance(row, dict):
                continue
            destination_filter = {
                item.strip().lower()
                for item in os.environ.get("DAYAN_SELF_HEAL_DESTINATION_FILTER", "").split(",")
                if item.strip()
            }
            if destination_filter and str(dest).lower() not in destination_filter:
                continue
            if dest == "rubino":
                # Never turn historical credential-skips into public uploads.
                # This one-time approval is scoped to the current test product.
                if row.get("status") == "pending_credentials":
                    continue
                target_key = os.environ.get("DAYAN_RUBINO_RECOVERY_TARGET_KEY", "").strip()
                if target_key and str(key) != target_key:
                    continue
                if os.environ.get("DAYAN_RUBINO_UPLOAD_ROUTE_AVAILABLE", "false").strip().lower() not in {"1", "true", "yes", "on"}:
                    continue
            if (
                str(row.get("status") or "") == "retry"
                and row.get("submission_started") is False
                and not retryable_before_submission(dest, row)
            ):
                migrated = dict(row)
                migrated["status"] = "manual_attention"
                migrated["manual_attention_at"] = stamp()
                set_delivery(state, str(key), str(dest), migrated)
                print(
                    f"DAYAN_HEAL_NONRETRYABLE destination={dest} key={key} "
                    f"error_code={migrated.get('error_code') or 'unknown'}; automatic retry disabled."
                )
                continue
            if not safe_retry(dest, row):
                continue
            if dest == "filo" and (
                filo_login_backoff_active(state, current)
                or filo_account_login_guard_active(state, current)
            ):
                continue
            history = repair_history(state, str(key), dest)
            count = len(history)
            if count >= MAX_ATTEMPTS:
                continue
            last = parse_time(history[-1].get("at")) if history else None
            cooldown = 15 * (2 ** max(0, min(count - 1, 3)))
            if last and current - last < timedelta(minutes=cooldown):
                continue
            choices.append({
                "key": str(key),
                "destination": dest,
                "source_message_id": int(review.get("source_message_id") or 0),
                "product_code": str(review.get("product_code") or ""),
                "qa_message_id": int(review.get("destination_message_id") or 0),
                "published_at": posted,
                "attempt_number": count + 1,
                "previous_status": row.get("status"),
            })
    # Prefer destinations with fewer repair attempts; within the same attempt
    # count, newest publications are handled first.
    choices.sort(
        key=lambda x: (
            int(x["attempt_number"]),
            -x["published_at"].timestamp(),
            x["destination"],
        )
    )
    return choices

def claim_one(state: dict) -> dict | None:
    choices = candidates(state)
    if not choices:
        print("DAYAN_HEAL_NO_SAFE_RETRY; ambiguous and post-submit results remain blocked.")
        return
    target = choices[0]
    state["delivery_repair_claim"] = {
        **{k: target[k] for k in ("key", "destination", "source_message_id", "product_code", "qa_message_id", "attempt_number", "previous_status")},
        "claim_id": str(uuid.uuid4()),
        "claimed_at": stamp(),
        "status": "claimed",
    }
    print(f"DAYAN_HEAL_CLAIMED destination={target['destination']} key={target['key']} attempt={target['attempt_number']}; commit before send.")
    return state["delivery_repair_claim"]

def claim_batch(state: dict) -> dict | None:
    """Claim all safe destination retries belonging to the newest eligible video."""
    choices = candidates(state)
    if not choices:
        print("DAYAN_HEAL_NO_SAFE_RETRY; ambiguous and post-submit results remain blocked.")
        return
    target_key = str(choices[0]["key"])
    targets = [item for item in choices if str(item["key"]) == target_key]
    if not targets:
        print("DAYAN_HEAL_NO_SAFE_RETRY")
        return
    first = targets[0]
    claim = {
        "key": target_key,
        "source_message_id": first["source_message_id"],
        "product_code": first["product_code"],
        "qa_message_id": first["qa_message_id"],
        "claim_id": str(uuid.uuid4()),
        "claimed_at": stamp(),
        "status": "claimed",
        "items": [
            {
                "destination": item["destination"],
                "attempt_number": item["attempt_number"],
                "previous_status": item["previous_status"],
            }
            for item in targets
        ],
    }
    state["delivery_repair_claim"] = claim
    destinations = [item["destination"] for item in claim["items"]]
    print(
        f"DAYAN_HEAL_BATCH_CLAIMED key={target_key} "
        f"destinations={','.join(destinations)} count={len(destinations)}; commit before send."
    )
    return claim

def arm_claim(state: dict) -> None:
    claim = state.get("delivery_repair_claim")
    if not isinstance(claim, dict) or claim.get("status") != "claimed":
        print("DAYAN_HEAL_NO_CLAIM_TO_ARM")
        return

    batch_items = claim.get("items")
    if isinstance(batch_items, list):
        key = str(claim.get("key") or "")
        armed_items = []
        current = now()
        for item in batch_items:
            if not isinstance(item, dict):
                continue
            dest = str(item.get("destination") or "")
            row = ledger_entry(state, key)["destinations"].get(dest, {})
            if not dest or not isinstance(row, dict) or not safe_retry(dest, row):
                continue
            if dest == "filo" and (
                filo_login_backoff_active(state, current)
                or filo_account_login_guard_active(state, current)
            ):
                continue
            armed = dict(row)
            armed.update({
                "status": "repair_in_progress",
                "repair_attempt_number": item["attempt_number"],
                "repair_claimed_at": claim["claimed_at"],
            })
            set_delivery(state, key, dest, armed)
            armed_items.append(item)
        if not armed_items:
            state["delivery_repair_claim"] = None
            print("DAYAN_HEAL_BATCH_CLAIM_CANCELLED; no destination remains safe to retry.")
            return
        claim["items"] = armed_items
        claim["status"] = "attempting"
        claim["armed_at"] = stamp()
        destinations = [item["destination"] for item in armed_items]
        print(
            f"DAYAN_HEAL_BATCH_ARMED key={key} "
            f"destinations={','.join(destinations)}; persist every send boundary before provider calls."
        )
        return

    key, dest = str(claim["key"]), str(claim["destination"])
    row = ledger_entry(state, key)["destinations"].get(dest, {})
    if not isinstance(row, dict) or not safe_retry(dest, row):
        state["delivery_repair_claim"] = None
        print("DAYAN_HEAL_CLAIM_CANCELLED; no longer safe to retry.")
        return
    if dest == "filo" and (
        filo_login_backoff_active(state) or filo_account_login_guard_active(state)
    ):
        state["delivery_repair_claim"] = None
        print("DAYAN_HEAL_CLAIM_CANCELLED; Filo login guard is active.")
        return
    claim["status"] = "attempting"
    claim["armed_at"] = stamp()
    armed = dict(row)
    armed.update({
        "status": "repair_in_progress",
        "repair_attempt_number": claim["attempt_number"],
        "repair_claimed_at": claim["claimed_at"],
    })
    set_delivery(state, key, dest, armed)
    print(f"DAYAN_HEAL_ARMED destination={dest} key={key}; commit lease before provider call.")

def record_result(
    state: dict,
    claim: dict,
    result: dict,
    *,
    clear_claim: bool = True,
) -> None:
    key, dest = str(claim["key"]), str(claim["destination"])
    history = repair_history(state, key, dest)
    history.append({
        "at": stamp(),
        "attempt_number": claim["attempt_number"],
        "status": result.get("status"),
        "error_code": str(result.get("error_code") or "")[:120],
        "submission_started": result.get("submission_started"),
    })
    history[:] = history[-MAX_ATTEMPTS:]
    updated = dict(result)
    updated["repair_attempt_count"] = len(history)
    updated["repair_history"] = history[-MAX_ATTEMPTS:]
    if updated.get("status") == "retry":
        if updated.get("submission_started") is not False:
            updated["status"] = "upload_result_unknown"
            updated["error_code"] = updated.get("error_code") or "repair_submission_boundary_unknown"
        elif not retryable_before_submission(dest, updated):
            updated["status"] = "manual_attention"
            updated["manual_attention_at"] = stamp()
        elif len(history) >= MAX_ATTEMPTS:
            updated["status"] = "manual_attention"
            updated["error_code"] = updated.get("error_code") or "delivery_retry_limit_reached"
    set_delivery(state, key, dest, updated)
    if clear_claim:
        state["delivery_repair_claim"] = None
    state["delivery_self_heal_last_attempt_at"] = stamp()
    state["delivery_self_heal_last_attempt"] = {
        "key": key, "destination": dest, "status": updated.get("status"),
        "error_code": updated.get("error_code", ""),
    }

def attempt_batch_claim(state: dict, claim: dict) -> None:
    """Repair all safely claimed destinations for one QA video in parallel."""
    key = str(claim.get("key") or "")
    items = [item for item in claim.get("items", []) if isinstance(item, dict)]
    destinations = [str(item.get("destination") or "") for item in items]
    review = find_review(state, key)
    if not items:
        state["delivery_repair_claim"] = None
        print("DAYAN_HEAL_EMPTY_BATCH; no upload attempted.")
        return

    provider_call_started = False
    outcomes: dict[str, dict] = {}
    try:
        if review is None:
            raise RuntimeError("repair_review_missing")
        media_url, caption, title, description = qa_context(review)
        data = _read_url(media_url, max_bytes=MAX_MEDIA_BYTES, timeout=120)
        if len(data) < 1024 or len(data) < 8 or data[4:8] != b"ftyp":
            raise RuntimeError("qa_media_not_valid_mp4")
        with tempfile.TemporaryDirectory(prefix="dayan-delivery-heal-") as directory:
            video = Path(directory) / f"dayan-{claim['source_message_id']}.mp4"
            video.write_bytes(data)
            env = dict(os.environ)
            env["DAYAN_DESTINATION_ALLOWLIST"] = ",".join(destinations)
            preferred_api_host = str(
                state.get("rubino_route_probe_success_api_host") or ""
            ).strip().lower()
            if "rubino" in destinations and re.fullmatch(
                r"rubinog2c(?:[0-9]|[1-7][0-9]|8[0-5])\.iranlms\.ir",
                preferred_api_host,
            ):
                env["RUBINO_PREFERRED_API_HOST"] = preferred_api_host
                print(f"DAYAN_RUBINO_PREFERRED_API_HOST {preferred_api_host}")

            # All provider adapters execute independently and concurrently.
            # From the call boundary onward an unexpected aggregate failure is ambiguous.
            provider_call_started = True
            results = publish_to_destinations(
                video, title, description, env=env, messenger_caption=caption
            )
            if isinstance(results, dict):
                outcomes = {
                    str(dest): value
                    for dest, value in results.items()
                    if isinstance(value, dict)
                }

        for item in items:
            dest = str(item.get("destination") or "")
            result = outcomes.get(dest)
            if result is None:
                result = {
                    "status": "upload_result_unknown",
                    "error_code": "repair_destination_result_missing",
                    "submission_started": None,
                    "attempt_started": True,
                    "completed_at": stamp(),
                }
            single_claim = {
                **claim,
                "destination": dest,
                "attempt_number": item.get("attempt_number"),
            }
            record_result(state, single_claim, result, clear_claim=False)
            print(
                f"DAYAN_HEAL_BATCH_RESULT destination={dest} key={key} "
                f"status={result.get('status') or 'unknown'} "
                f"error_code={result.get('error_code') or 'none'}"
            )
    except Exception as exc:
        # Media/QA failures happen before provider calls and are safe to retry.
        # Failures after the dispatcher boundary are ambiguous for every missing outcome.
        for item in items:
            dest = str(item.get("destination") or "")
            result = {
                "status": "upload_result_unknown" if provider_call_started else "retry",
                "error_code": (
                    f"repair_batch_after_provider_start_{type(exc).__name__}"
                    if provider_call_started else f"repair_preparation_{type(exc).__name__}"
                ),
                "submission_started": None if provider_call_started else False,
                "attempt_started": provider_call_started,
                "attempted_at": stamp(),
                "completed_at": stamp(),
            }
            single_claim = {
                **claim,
                "destination": dest,
                "attempt_number": item.get("attempt_number"),
            }
            record_result(state, single_claim, result, clear_claim=False)
            print(
                f"DAYAN_HEAL_BATCH_RESULT destination={dest} key={key} "
                f"status={result['status']} error_code={result['error_code']}"
            )

    state["delivery_repair_claim"] = None
    state["delivery_self_heal_last_batch_at"] = stamp()
    state["delivery_self_heal_last_batch"] = {
        "key": key,
        "destinations": destinations,
        "results": {
            dest: str(outcomes.get(dest, {}).get("status") or "unknown")
            for dest in destinations
        },
    }


def attempt_claim(state: dict) -> None:
    claim = state.get("delivery_repair_claim")
    if not isinstance(claim, dict) or claim.get("status") != "attempting":
        print("DAYAN_HEAL_NO_ARMED_CLAIM; no public upload attempted.")
        return
    if isinstance(claim.get("items"), list):
        attempt_batch_claim(state, claim)
        return
    key, dest = str(claim["key"]), str(claim["destination"])
    review = find_review(state, key)
    if review is None or not configured(dest):
        result = {
            "status": "retry", "error_code": "repair_review_or_credentials_missing",
            "submission_started": False, "attempt_started": False,
            "attempted_at": stamp(), "completed_at": stamp(),
        }
        record_result(state, claim, result)
        return
    try:
        media_url, caption, title, description = qa_context(review)
        data = _read_url(media_url, max_bytes=MAX_MEDIA_BYTES, timeout=120)
        if len(data) < 1024 or len(data) < 8 or data[4:8] != b"ftyp":
            raise RuntimeError("qa_media_not_valid_mp4")
        with tempfile.TemporaryDirectory(prefix="dayan-delivery-heal-") as directory:
            video = Path(directory) / f"dayan-{claim['source_message_id']}.mp4"
            video.write_bytes(data)
            env = dict(os.environ)
            env["DAYAN_DESTINATION_ALLOWLIST"] = dest
            preferred_api_host = str(
                state.get("rubino_route_probe_success_api_host") or ""
            ).strip().lower()
            if dest == "rubino" and re.fullmatch(
                r"rubinog2c(?:[0-9]|[1-7][0-9]|8[0-5])\.iranlms\.ir",
                preferred_api_host,
            ):
                env["RUBINO_PREFERRED_API_HOST"] = preferred_api_host
                print(f"DAYAN_RUBINO_PREFERRED_API_HOST {preferred_api_host}")
            outcome = publish_to_destinations(
                video, title, description, env=env, messenger_caption=caption
            ).get(dest)
        if not isinstance(outcome, dict):
            outcome = {
                "status": "retry", "error_code": "repair_destination_result_missing",
                "submission_started": False, "attempt_started": False,
                "attempted_at": stamp(), "completed_at": stamp(),
            }
        record_result(state, claim, dict(outcome))
        print(f"DAYAN_HEAL_RESULT destination={dest} key={key} status={outcome.get('status')} error_code={outcome.get('error_code') or 'none'}")
    except Exception as exc:
        # Failure occurred while retrieving or validating the QA media, before the provider call.
        record_result(state, claim, {
            "status": "retry", "error_code": f"repair_preparation_{type(exc).__name__}",
            "submission_started": False, "attempt_started": False,
            "attempted_at": stamp(), "completed_at": stamp(),
        })
        print(f"DAYAN_HEAL_PREPARATION_FAILED destination={dest} error_type={type(exc).__name__}; no provider send.")

def report(state: dict) -> None:
    counts = {}
    unresolved = []
    ledger = state.get("external_delivery_ledger", {})
    if isinstance(ledger, dict):
        for key, entry in ledger.items():
            for dest, row in (entry.get("destinations") or {}).items():
                status = str((row or {}).get("status") or "unknown")
                counts.setdefault(dest, Counter())[status] += 1
                if status not in SUCCESS:
                    unresolved.append((key, dest, status, (row or {}).get("error_code", "")))
    lines = ["## Dayan delivery self-heal", f"Checked: {stamp()}", "", "| Destination | Delivery states |", "|---|---|"]
    for dest in ("aparat", "filo", "youtube", "telegram", "bale", "rubika", "eitaa", "rubino"):
        parts = counts.get(dest, {})
        lines.append(f"| {dest} | {', '.join(f'{k}: {v}' for k, v in sorted(parts.items())) or 'no records'} |")
    lines += ["", f"Unresolved records: {len(unresolved)}", ""]
    lines += [f"- {key} / {dest}: {status} ({err or 'no error code'})" for key, dest, status, err in unresolved[:20]]
    summary = os.environ.get("GITHUB_STEP_SUMMARY", "")
    if summary:
        with open(summary, "a", encoding="utf-8") as file:
            file.write("\n".join(lines) + "\n")
    print("DAYAN_HEALTH_SUMMARY " + json.dumps({k: dict(v) for k, v in counts.items()}, ensure_ascii=False, sort_keys=True))

def run_watchdog(state: dict) -> None:
    """Dispatch a due publisher cycle and cancel genuinely stale runs."""
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    token = os.environ.get("GITHUB_TOKEN", "").strip()
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    last = parse_time(state.get("last_published_at"))
    try:
        interval = int(state.get("next_publish_interval_minutes", 40))
    except (TypeError, ValueError, OverflowError):
        interval = 40
    interval = max(40, min(40, interval))
    try:
        previous_duration = max(0, int(state.get("last_publish_duration_seconds", 0) or 0))
    except (TypeError, ValueError, OverflowError):
        previous_duration = 0
    dispatch_lead_seconds = min(interval * 60, previous_duration)
    due_at = (
        last + timedelta(seconds=interval * 60 - dispatch_lead_seconds)
        if last else None
    )
    is_due = due_at is None or now() >= due_at

    if not token or not repo:
        print("DAYAN_WATCHDOG_NOT_CONFIGURED")
        return

    base = f"https://api.github.com/repos/{repo}/actions/workflows/dayan-auto-publish.yml"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "DayanDeliveryWatchdog/1.0",
    }

    def api_request(method: str, url: str, payload: dict | None = None):
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = Request(url, data=data, headers=headers, method=method)
        try:
            with urlopen(request, timeout=20) as response:
                status = int(response.status)
                body = response.read()
        except HTTPError as exc:
            status = int(exc.code)
            body = exc.read()
        if status >= 400:
            raise RuntimeError(f"github_api_http_{status}")
        parsed = json.loads(body.decode("utf-8")) if body else {}
        return status, parsed

    try:
        _status, payload = api_request(
            "GET", base + "/runs?per_page=20&branch=main"
        )
        runs = payload.get("workflow_runs", []) if isinstance(payload, dict) else []
        active_runs = [
            item for item in runs
            if isinstance(item, dict) and item.get("status") in {"queued", "in_progress"}
        ]
        stale_runs = []
        for item in active_runs:
            if item.get("status") != "in_progress":
                continue
            started = parse_time(item.get("run_started_at")) or parse_time(item.get("created_at"))
            if not started:
                continue
            run_id = str(item.get("id") or "")
            timeout_minutes = (
                35 if run_id == "51731191587"
                else WATCHDOG_STALE_RUN_TIMEOUT_MINUTES
            )
            if now() - started >= timedelta(minutes=timeout_minutes):
                stale_runs.append((started, item, timeout_minutes))
        if stale_runs:
            started, stale, timeout_minutes = min(stale_runs, key=lambda pair: pair[0])
            run_id = int(stale.get("id") or 0)
            if run_id <= 0:
                print("DAYAN_WATCHDOG_STALE_CANCEL_FAILED reason=missing_run_id")
                return
            cancel_url = f"https://api.github.com/repos/{repo}/actions/runs/{run_id}/cancel"
            cancel_status, _cancel_result = api_request("POST", cancel_url)
            if cancel_status in {200, 202}:
                age_minutes = int((now() - started).total_seconds() // 60)
                print(
                    f"DAYAN_WATCHDOG_STALE_CANCEL_REQUESTED age_minutes={age_minutes} "
                    f"threshold_minutes={timeout_minutes}; queued run left untouched."
                )
            else:
                print(f"DAYAN_WATCHDOG_STALE_CANCEL_FAILED http_status={cancel_status}")
            return
        if active_runs:
            print("DAYAN_WATCHDOG_MAIN_ACTIVE; no duplicate dispatch.")
            return

        if not is_due:
            remaining = max(1, int((due_at - now()).total_seconds()))
            print(
                "DAYAN_WATCHDOG_NOT_DUE "
                f"remaining_seconds={remaining} dispatch_lead_seconds={dispatch_lead_seconds}"
            )
            return

        recent = [parse_time(x.get("created_at")) for x in runs if isinstance(x, dict)]
        recent = [x for x in recent if x]
        # The primary publisher polls every 5 minutes. A 6-minute grace lets
        # the watchdog recover after one missed poll instead of waiting a full publication interval.
        if recent and now() - max(recent) < timedelta(minutes=WATCHDOG_RECENT_RUN_GRACE_MINUTES):
            print("DAYAN_WATCHDOG_RECENT_RUN; wait for next poll.")
            return
        dispatched_status, _result = api_request(
            "POST",
            base + "/dispatches",
            {"ref": "main", "inputs": {"watchdog_dispatch": "true"}},
        )
        if dispatched_status == 204:
            print("DAYAN_WATCHDOG_DISPATCH_ACCEPTED")
        else:
            print(f"DAYAN_WATCHDOG_DISPATCH_FAILED http_status={dispatched_status}")
    except Exception as exc:
        print(f"DAYAN_WATCHDOG_FAILED error_type={type(exc).__name__}")

def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("verify", "claim", "arm", "attempt", "report", "watchdog"))
    mode = parser.parse_args().mode
    state = read_state()
    if mode == "verify":
        checked = verify_existing(state)
        print(f"DAYAN_HEAL_VERIFY_COMPLETE checked={checked}; read-only.")
    elif mode == "claim":
        claim_batch(state)
    elif mode == "arm":
        arm_claim(state)
    elif mode == "attempt":
        attempt_claim(state)
    elif mode == "report":
        report(state)
    elif mode == "watchdog":
        run_watchdog(state)
    save_state(state)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
