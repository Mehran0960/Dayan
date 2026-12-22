"""Best-effort Persian speech detection for recent Dayan product videos.

This workflow only enriches the durable video catalog. It never gates or runs
inside the publication workflow. Temporary Telegram CDN URLs and transcripts
are never written to disk-backed catalog data.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
import sys
import unicodedata
import tempfile
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from dayan_test_publisher import relay as engine  # noqa: E402
import dayan_video_catalog_index as catalog_indexer  # noqa: E402

CATALOG_PATH = ROOT / "data" / "dayan_video_catalog.json"
MODEL_NAME = "tiny"
MODEL_TAG = "faster-whisper-tiny-v1.1"
MAX_RECENT_PAGES = 4
MAX_RECENT_POSTS = 80
MAX_VIDEOS_PER_RUN = 6
MAX_DOWNLOAD_BYTES = engine.MAX_VIDEO_BYTES
CONFIDENT_LANGUAGE_THRESHOLD = 0.60
UNKNOWN_RETRY_HOURS = 6


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def _parse_datetime(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        return None


def _segment_text(segment: Any) -> str:
    if isinstance(segment, str):
        return segment
    return str(getattr(segment, "text", "") or "")


def _classify_transcription(
    language: str | None,
    language_probability: float | None,
    segments: list[Any],
) -> dict[str, Any]:
    """Return only a language label and confidence; never return transcript text."""
    transcript = " ".join(_segment_text(segment) for segment in segments).strip()
    if not segments or not transcript:
        return {"speech_language": "no_speech", "speech_language_confidence": None}

    try:
        confidence = float(language_probability)
    except (TypeError, ValueError, OverflowError):
        confidence = 0.0
    if not math.isfinite(confidence):
        confidence = 0.0
    confidence = max(0.0, min(1.0, confidence))

    lang = str(language or "").strip().lower()
    persian_letters = sum(
        1
        for char in transcript
        if "\u0600" <= char <= "\u06FF"
        and unicodedata.category(char).startswith("L")
    )
    if confidence < CONFIDENT_LANGUAGE_THRESHOLD:
        label = "unknown"
    elif lang == "fa" and persian_letters >= 3:
        label = "fa"
    elif lang != "fa" and len(transcript) >= 4 and persian_letters == 0:
        label = "other"
    else:
        label = "unknown"

    return {
        "speech_language": label,
        "speech_language_confidence": round(confidence, 4),
    }


def _classification_is_due(record: dict[str, Any], now: datetime) -> bool:
    if str(record.get("speech_language_model") or "") != MODEL_TAG:
        return True
    label = str(record.get("speech_language") or "").lower()
    if label in {"fa", "other", "no_speech"}:
        return False

    retry_after = _parse_datetime(record.get("speech_language_retry_after"))
    if retry_after and now < retry_after:
        return False

    checked_at = _parse_datetime(record.get("speech_language_checked_at"))
    if checked_at and now - checked_at < timedelta(hours=UNKNOWN_RETRY_HOURS):
        return False
    return True


def _download_source_video(url: str, destination: Path) -> int:
    """Download a bounded temporary copy; never log or persist the signed URL."""
    total = 0
    with engine.SESSION.get(
        url,
        stream=True,
        timeout=(15, 60),
        allow_redirects=True,
    ) as response:
        response.raise_for_status()
        content_length = response.headers.get("Content-Length")
        if content_length:
            try:
                if int(content_length) > MAX_DOWNLOAD_BYTES:
                    raise ValueError("source_video_exceeds_audio_check_limit")
            except ValueError as exc:
                if str(exc) == "source_video_exceeds_audio_check_limit":
                    raise
        with destination.open("wb") as target:
            for chunk in response.iter_content(chunk_size=1024 * 512):
                if not chunk:
                    continue
                total += len(chunk)
                if total > MAX_DOWNLOAD_BYTES:
                    raise ValueError("source_video_exceeds_audio_check_limit")
                target.write(chunk)
    if total < 1024:
        raise ValueError("source_video_download_too_small")
    return total


def _run_whisper(model: Any, media_path: Path) -> dict[str, Any]:
    segments, info = model.transcribe(
        str(media_path),
        beam_size=1,
        best_of=1,
        temperature=0.0,
        # Keep inference bounded and avoid VAD's empty-audio edge case.
        clip_timestamps="0,30",
        vad_filter=False,
        condition_on_previous_text=False,
        without_timestamps=True,
        max_new_tokens=96,
        log_progress=False,
    )
    materialized_segments = list(segments)
    return _classify_transcription(
        getattr(info, "language", None),
        getattr(info, "language_probability", None),
        materialized_segments,
    )


def _save_catalog(path: Path, catalog: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".audio.tmp")
    temporary.write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def run(
    *,
    catalog_path: Path = CATALOG_PATH,
    max_videos: int = MAX_VIDEOS_PER_RUN,
) -> dict[str, Any]:
    """Classify a small newest-first batch; errors remain non-blocking."""
    if not isinstance(max_videos, int) or max_videos < 1:
        raise ValueError("max_videos must be positive.")

    try:
        catalog = catalog_indexer._read_catalog(catalog_path)
        live_posts, _pages, _reached_end = engine.fetch_archive_batch(
            before_id=None,
            max_pages=MAX_RECENT_PAGES,
            max_posts=MAX_RECENT_POSTS,
        )
    except Exception as exc:
        result = {"status": "skipped_source_unavailable", "error_type": type(exc).__name__}
        print(json.dumps(result, ensure_ascii=False))
        return result

    records = catalog["posts"]
    overrides = engine.read_json(engine.OVERRIDES_FILE, {})
    now = _utc_now()
    candidates: list[tuple[dict[str, Any], dict[str, Any]]] = []

    for item in sorted(live_posts, key=engine.source_publication_sort_key):
        if not item.get("video_url"):
            continue
        if not engine.resolve_product_ref(item, overrides):
            continue
        try:
            source_id = int(item.get("source_message_id", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            continue
        if source_id <= 0:
            continue

        key = str(source_id)
        record = records.get(key)
        if not isinstance(record, dict):
            record = catalog_indexer._video_record(item, indexed_at=_iso(now))
            if record is None:
                continue
            records[key] = record
        if _classification_is_due(record, now):
            candidates.append((item, record))

    if not candidates:
        result = {
            "status": "success",
            "classified": 0,
            "reason": "no_due_product_video_candidates",
        }
        print(json.dumps(result, ensure_ascii=False))
        return result

    try:
        from faster_whisper import WhisperModel

        model = WhisperModel(MODEL_NAME, device="cpu", compute_type="int8")
    except Exception as exc:
        result = {"status": "skipped_model_unavailable", "error_type": type(exc).__name__}
        print(json.dumps(result, ensure_ascii=False))
        return result

    counts = {"fa": 0, "other": 0, "no_speech": 0, "unknown": 0}
    failure_types: dict[str, int] = {}
    processed = 0
    for item, record in candidates[:max_videos]:
        source_id = int(item["source_message_id"])
        checked_at = _utc_now()
        try:
            with tempfile.TemporaryDirectory(prefix="dayan-audio-language-") as temp_dir:
                media_path = Path(temp_dir) / f"{source_id}.mp4"
                _download_source_video(str(item["video_url"]), media_path)
                classification = _run_whisper(model, media_path)
        except Exception as exc:
            error_type = type(exc).__name__
            failure_types[error_type] = failure_types.get(error_type, 0) + 1
            print(
                "DAYAN_AUDIO_LANGUAGE_ERROR "
                f"source_id={source_id} error_type={error_type}; "
                "no source URL or exception text logged."
            )
            classification = {
                "speech_language": "unknown",
                "speech_language_confidence": None,
                "speech_language_error_type": error_type,
            }

        label = str(classification.get("speech_language") or "unknown")
        record["speech_language"] = label
        if classification.get("speech_language_error_type"):
            record["speech_language_error_type"] = str(
                classification["speech_language_error_type"]
            )[:80]
        else:
            record.pop("speech_language_error_type", None)
        record["speech_language_confidence"] = classification.get(
            "speech_language_confidence"
        )
        record["speech_language_checked_at"] = _iso(checked_at)
        record["speech_language_model"] = MODEL_TAG
        if label == "unknown":
            record["speech_language_retry_after"] = _iso(
                checked_at + timedelta(hours=UNKNOWN_RETRY_HOURS)
            )
        else:
            record.pop("speech_language_retry_after", None)
        counts[label] = counts.get(label, 0) + 1
        processed += 1

    catalog["updated_at"] = _iso(_utc_now())
    catalog["posts"] = records
    catalog["speech_language_index_updated_at"] = catalog["updated_at"]
    _save_catalog(catalog_path, catalog)

    result = {
        "status": "success",
        "classified": processed,
        "max_per_run": max_videos,
        "results": counts,
        "failure_types": failure_types,
        "model": MODEL_TAG,
        "transcripts_persisted": False,
        "publication_gate": False,
    }
    print(json.dumps(result, ensure_ascii=False))
    return result


def main() -> int:
    try:
        result = run()
    except Exception as exc:
        # The parent workflow also marks this step continue-on-error.
        print(json.dumps({
            "status": "skipped_unexpected_error",
            "error_type": type(exc).__name__,
        }, ensure_ascii=False))
        return 0
    return 0 if result.get("status") in {"success", "skipped_source_unavailable", "skipped_model_unavailable"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
