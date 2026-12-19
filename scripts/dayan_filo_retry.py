#!/usr/bin/env python3
"""Retry Filo only for already-rendered Dayan QA videos whose earlier Filo attempt
failed before the final submit click. This script never posts to Aparat or YouTube.
"""
from __future__ import annotations

import html
import json
import os
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from dayan_engine.destinations.filo import FiloUploadError, upload_filo_video

ROOT = Path(__file__).resolve().parents[1]
STATE_PATH = ROOT / "scripts" / "dayan_test_publisher" / "state.json"
QA_CHANNEL_URL = "https://t.me/s/testeentesharedayan"
MAX_MEDIA_BYTES = 49 * 1024 * 1024

# These are the two recent videos whose Filo adapter failed with status=retry.
# Both failures occurred before submission_started, so a Filo-only retry is safe.
TARGETS = (
    {
        "source_message_id": 21731,
        "product_code": "49741",
        "qa_message_id": 10,
        "expected_title": "ایرپاد انکر",
    },
    {
        "source_message_id": 21729,
        "product_code": "51808",
        "qa_message_id": 11,
        "expected_title": "چسب همه کاره پلی اورتان آرازیم",
    },
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_url(url: str, *, max_bytes: int, timeout: int = 60) -> bytes:
    request = Request(url, headers={"User-Agent": "Mozilla/5.0 DayanPublisher/1.0"})
    with urlopen(request, timeout=timeout) as response:
        length = response.headers.get("Content-Length")
        if length and int(length) > max_bytes:
            raise RuntimeError("qa_media_exceeds_safe_size_limit")
        data = response.read(max_bytes + 1)
    if not data or len(data) > max_bytes:
        raise RuntimeError("qa_media_empty_or_too_large")
    return data


def _read_qa_message(message_id: int) -> tuple[str, str]:
    page_html = _read_url(QA_CHANNEL_URL, max_bytes=8 * 1024 * 1024).decode(
        "utf-8", errors="replace"
    )
    marker = f'data-post="testeentesharedayan/{int(message_id)}"'
    start = page_html.find(marker)
    if start < 0:
        raise RuntimeError("qa_message_not_found")

    next_start = page_html.find('data-post="testeentesharedayan/', start + len(marker))
    block = page_html[start: next_start if next_start >= 0 else min(len(page_html), start + 40_000)]

    video_match = re.search(r'<video\b[^>]*\bsrc="([^"]+)"', block, re.I)
    if not video_match:
        raise RuntimeError("qa_video_src_missing")
    media_url = html.unescape(video_match.group(1))
    parsed = urlparse(media_url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not (
        host == "telesco.pe" or host.endswith(".telesco.pe")
    ):
        raise RuntimeError("qa_video_host_not_allowed")

    caption_match = re.search(
        r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>',
        block,
        re.I | re.S,
    )
    if not caption_match:
        raise RuntimeError("qa_caption_missing")
    caption_html = re.sub(r"<br\s*/?>", "\n", caption_match.group(1), flags=re.I)
    caption = re.sub(r"<[^>]+>", "", caption_html)
    caption = html.unescape(caption).replace("\xa0", " ").strip()
    return media_url, caption


def _probe_video(path: Path) -> float:
    duration_raw = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", str(path),
        ],
        check=True, capture_output=True, text=True, timeout=30,
    ).stdout.strip()
    duration = float(duration_raw)
    dimensions = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0", str(path),
        ],
        check=True, capture_output=True, text=True, timeout=30,
    ).stdout.strip()
    match = re.fullmatch(r"(\d+)x(\d+)", dimensions)
    if not match:
        raise RuntimeError("qa_video_dimensions_missing")
    width, height = map(int, match.groups())
    if duration < 15:
        raise RuntimeError("qa_video_below_15_second_minimum")
    if duration > 60:
        raise RuntimeError("qa_video_exceeds_short_duration_limit")
    if height <= width:
        raise RuntimeError("qa_video_is_not_vertical")
    return duration


def _find_review_record(state: dict, target: dict) -> dict:
    for record in reversed(state.get("review_shorts", [])):
        if (
            int(record.get("source_message_id", 0) or 0) == target["source_message_id"]
            and str(record.get("product_code") or "") == target["product_code"]
            and int(record.get("destination_message_id", 0) or 0) == target["qa_message_id"]
        ):
            return record
    raise RuntimeError("qa_review_record_not_found")


def _save_result(state: dict, target: dict, result: dict, *, error_code: str = "", submission_started: bool = True) -> None:
    record = _find_review_record(state, target)
    deliveries = record.setdefault("external_deliveries", {})
    previous = deliveries.get("filo") or {}
    history = previous.get("attempt_history")
    if not isinstance(history, list):
        history = []
    history.append({
        "status": previous.get("status", ""),
        "attempted_at": previous.get("attempted_at", ""),
        "error_code": previous.get("error_code", ""),
        "submission_started": previous.get("submission_started"),
        "completed_at": previous.get("completed_at", ""),
    })

    status = str(result.get("status") or ("upload_result_unknown" if submission_started else "retry"))
    filo_record = {
        "status": status,
        "attempted_at": _now(),
        "completed_at": _now(),
        "url": str(result.get("public_url") or ""),
        "visibility": str(result.get("visibility") or (
            "pending_review" if status == "submitted_pending_approval" else "unknown"
        )),
        "error_code": str(result.get("error_code") or error_code)[:120],
        "http_status": result.get("http_status"),
        "submission_started": bool(result.get("submission_started", submission_started)),
        "attempt_history": history[-5:],
    }
    deliveries["filo"] = filo_record

    key = f'{target["source_message_id"]}:{target["product_code"]}'
    ledger_entry = state.setdefault("external_delivery_ledger", {}).setdefault(key, {})
    destinations = ledger_entry.setdefault("destinations", {})
    destinations["filo"] = dict(filo_record)
    ledger_entry["updated_at"] = _now()


def main() -> int:
    if not os.environ.get("FILO_USER") or not os.environ.get("FILO_PASS"):
        raise SystemExit("FILO_RETRY_FAILED reason=credentials_missing")
    try:
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except Exception as exc:
        raise SystemExit(f"FILO_RETRY_FAILED reason=state_unreadable type={type(exc).__name__}")

    failures = 0
    for target in TARGETS:
        try:
            record = _find_review_record(state, target)
            current = (record.get("external_deliveries") or {}).get("filo") or {}
            # Only retry a known pre-submit failure. Never retry a result whose
            # final submit click may have reached Filo.
            if current.get("status") != "retry" or current.get("submission_started") is True:
                print(json.dumps({
                    "source_message_id": target["source_message_id"],
                    "product_code": target["product_code"],
                    "status": "skipped",
                    "reason": "previous_attempt_not_confirmed_pre_submit",
                }, ensure_ascii=False))
                continue

            media_url, caption = _read_qa_message(target["qa_message_id"])
            first_line = next((line.strip() for line in caption.splitlines() if line.strip()), "")
            if first_line != f"🛍 {target['expected_title']}":
                raise RuntimeError("qa_caption_title_mismatch")

            media = _read_url(media_url, max_bytes=MAX_MEDIA_BYTES, timeout=120)
            if len(media) < 1024 or len(media) < 8 or media[4:8] != b"ftyp":
                raise RuntimeError("qa_media_not_valid_mp4")

            with tempfile.TemporaryDirectory(prefix="dayan-filo-retry-") as temp:
                video_path = Path(temp) / f"dayan-{target['source_message_id']}.mp4"
                video_path.write_bytes(media)
                duration = _probe_video(video_path)
                try:
                    result = upload_filo_video(
                        video_path,
                        target["expected_title"],
                        caption,
                        env=os.environ,
                    )
                    submission_started = bool(result.get("submission_started", True))
                    _save_result(
                        state, target, result,
                        error_code=str(result.get("error_code") or ""),
                        submission_started=submission_started,
                    )
                    print(json.dumps({
                        "source_message_id": target["source_message_id"],
                        "product_code": target["product_code"],
                        "duration_seconds": round(duration, 2),
                        "status": result.get("status"),
                        "visibility": result.get("visibility"),
                        "url": result.get("public_url", ""),
                        "http_status": result.get("http_status"),
                        "error_code": result.get("error_code", ""),
                    }, ensure_ascii=False))
                except FiloUploadError as exc:
                    submission_started = bool(exc.submission_started)
                    status = "upload_result_unknown" if submission_started else "retry"
                    _save_result(
                        state,
                        target,
                        {
                            "status": status,
                            "public_url": "",
                            "visibility": "unknown",
                            "error_code": exc.code,
                            "submission_started": submission_started,
                        },
                        error_code=exc.code,
                        submission_started=submission_started,
                    )
                    failures += 1
                    print(json.dumps({
                        "source_message_id": target["source_message_id"],
                        "product_code": target["product_code"],
                        "duration_seconds": round(duration, 2),
                        "status": status,
                        "error_code": exc.code,
                        "submission_started": submission_started,
                    }, ensure_ascii=False))
                except Exception as exc:
                    failures += 1
                    error_code = f"filo_retry_unexpected_{type(exc).__name__}"
                    _save_result(
                        state,
                        target,
                        {
                            "status": "retry",
                            "public_url": "",
                            "visibility": "unknown",
                            "error_code": error_code,
                            "submission_started": False,
                        },
                        error_code=error_code,
                        submission_started=False,
                    )
                    print(json.dumps({
                        "source_message_id": target["source_message_id"],
                        "product_code": target["product_code"],
                        "duration_seconds": round(duration, 2),
                        "status": "retry",
                        "error_code": error_code,
                        "submission_started": False,
                    }, ensure_ascii=False))
        except Exception as exc:
            failures += 1
            _save_result(
                state,
                target,
                {
                    "status": "retry",
                    "public_url": "",
                    "visibility": "unknown",
                    "error_code": f"filo_retry_prepare_{type(exc).__name__}",
                    "submission_started": False,
                },
                error_code=f"filo_retry_prepare_{type(exc).__name__}",
                submission_started=False,
            )
            print(json.dumps({
                "source_message_id": target["source_message_id"],
                "product_code": target["product_code"],
                "status": "retry",
                "error_code": f"filo_retry_prepare_{type(exc).__name__}",
                "submission_started": False,
            }, ensure_ascii=False))

    STATE_PATH.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(json.dumps({"filo_retry_failures": failures, "state_saved": True}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
