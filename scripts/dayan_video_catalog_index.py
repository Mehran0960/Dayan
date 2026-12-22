"""Incrementally index playable videos from the public Dayan Telegram archive.

Only durable public metadata is stored. Signed Telegram CDN URLs are temporary
and are deliberately discarded; the publisher refreshes them immediately before
download.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from dayan_test_publisher import relay as engine  # noqa: E402

CATALOG_PATH = ROOT / "data" / "dayan_video_catalog.json"
BACKFILL_PAGES_PER_RUN = 100
BACKFILL_POSTS_PER_RUN = 1800
LATEST_REFRESH_PAGES = 3
MAX_CATALOG_VIDEO_POSTS = 10000


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _empty_catalog() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "channel": "Dayan_video",
        "updated_at": None,
        "backfill": {
            "started": False,
            "complete": False,
            "next_before_id": None,
            "posts_scanned": 0,
            "pages_scanned": 0,
            "completed_at": None,
        },
        "posts": {},
    }


def _read_catalog(path: Path) -> dict[str, Any]:
    if not path.exists():
        return _empty_catalog()
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise RuntimeError("The Dayan video catalog could not be read safely.") from None
    if not isinstance(value, dict) or not isinstance(value.get("posts"), dict):
        raise RuntimeError("The Dayan video catalog has an invalid structure.")
    value.setdefault("schema_version", 1)
    value.setdefault("channel", "Dayan_video")
    value.setdefault("backfill", _empty_catalog()["backfill"])
    if not isinstance(value["backfill"], dict):
        raise RuntimeError("The Dayan video catalog backfill state is invalid.")
    return value


def _valid_product_refs(raw_refs: Any, caption: str) -> list[dict[str, str]]:
    refs = raw_refs if isinstance(raw_refs, list) and raw_refs else engine.extract_product_refs(caption)
    result: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for ref in refs:
        if not isinstance(ref, dict):
            continue
        route = str(ref.get("route") or "fastcart").lower()
        code = str(ref.get("code") or "").strip()
        if route not in {"fastcart", "lead"}:
            continue
        if not code.isdigit() or not 4 <= len(code) <= 8:
            continue
        key = (route, code)
        if key in seen:
            continue
        seen.add(key)
        result.append({"route": route, "code": code})
    return result


def _video_record(
    item: dict[str, Any],
    *,
    indexed_at: str,
    previous: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Return one durable video record, never the temporary CDN URL."""
    if not isinstance(item, dict) or not item.get("video_url"):
        return None
    try:
        source_id = int(item.get("source_message_id", 0) or 0)
    except (TypeError, ValueError, OverflowError):
        return None
    if source_id <= 0:
        return None

    caption = str(item.get("source_caption") or "")[:6000]
    refs = _valid_product_refs(item.get("product_refs"), caption)
    previous = previous if isinstance(previous, dict) else {}
    source_date = item.get("source_date") or previous.get("source_date")
    record = {
        "source_message_id": source_id,
        "source_url": str(item.get("source_url") or f"https://t.me/Dayan_video/{source_id}"),
        "source_date": source_date,
        "source_caption": caption,
        "product_refs": refs,
        "source_video_available": True,
        "first_indexed_at": previous.get("first_indexed_at") or indexed_at,
        "last_seen_at": indexed_at,
    }
    # Keep independently computed speech-language metadata when public source
    # metadata is refreshed; the short-lived CDN URL is never copied.
    for field in (
        "speech_language",
        "speech_language_confidence",
        "speech_language_checked_at",
        "speech_language_retry_after",
        "speech_language_model",
        "speech_language_error_type",
    ):
        if field in previous:
            record[field] = previous[field]
    return record


def _merge_video_posts(
    records: dict[str, Any],
    posts: list[dict[str, Any]],
    *,
    indexed_at: str,
) -> tuple[int, int]:
    added = 0
    updated = 0
    for item in posts:
        try:
            source_id = int(item.get("source_message_id", 0) or 0)
        except (AttributeError, TypeError, ValueError, OverflowError):
            continue
        if source_id <= 0:
            continue
        key = str(source_id)
        record = _video_record(
            item,
            indexed_at=indexed_at,
            previous=records.get(key),
        )
        if record is None:
            continue
        if key in records:
            previous = records[key] if isinstance(records[key], dict) else {}
            stable_fields = (
                "source_url", "source_date", "source_caption",
                "product_refs", "source_video_available",
            )
            changed = any(previous.get(field) != record.get(field) for field in stable_fields)
            if not changed:
                continue
            record["first_indexed_at"] = previous.get("first_indexed_at") or record["first_indexed_at"]
            record["last_seen_at"] = indexed_at
            updated += 1
        else:
            added += 1
            record["last_seen_at"] = indexed_at
        records[key] = record

    if len(records) > MAX_CATALOG_VIDEO_POSTS:
        keep = sorted(
            records,
            key=lambda key: int(records[key].get("source_message_id", key) or 0),
            reverse=True,
        )[:MAX_CATALOG_VIDEO_POSTS]
        retained = {key: records[key] for key in keep}
        records.clear()
        records.update(retained)
    return added, updated


def _advance_backfill(
    backfill: dict[str, Any],
    posts: list[dict[str, Any]],
    *,
    pages: int,
    reached_end: bool,
) -> None:
    backfill["posts_scanned"] = int(backfill.get("posts_scanned", 0) or 0) + len(posts)
    backfill["pages_scanned"] = int(backfill.get("pages_scanned", 0) or 0) + int(pages)
    if posts:
        next_cursor = min(int(item["source_message_id"]) for item in posts)
        previous_cursor = backfill.get("next_before_id")
        if previous_cursor is not None and next_cursor >= int(previous_cursor):
            raise RuntimeError("The Dayan archive cursor did not move backwards.")
        backfill["next_before_id"] = next_cursor
    if reached_end:
        backfill["complete"] = True
        backfill["next_before_id"] = None
        backfill["completed_at"] = _now_iso()
    backfill["started"] = True


def run(
    *,
    catalog_path: Path = CATALOG_PATH,
    max_pages: int = BACKFILL_PAGES_PER_RUN,
    max_posts: int = BACKFILL_POSTS_PER_RUN,
    latest_pages: int = LATEST_REFRESH_PAGES,
) -> dict[str, Any]:
    """Refresh new posts and scan one bounded historical segment."""
    if not isinstance(max_pages, int) or max_pages < 1:
        raise ValueError("max_pages must be positive.")
    if not isinstance(max_posts, int) or max_posts < 1:
        raise ValueError("max_posts must be positive.")
    if not isinstance(latest_pages, int) or latest_pages < 1:
        raise ValueError("latest_pages must be positive.")

    catalog = _read_catalog(catalog_path)
    records = catalog["posts"]
    backfill = catalog["backfill"]
    indexed_at = _now_iso()
    backfill_before = dict(backfill)
    added = 0
    updated = 0
    scanned_posts = 0
    scanned_pages = 0
    mode = "latest_refresh"

    if not backfill.get("started"):
        batch, pages, reached_end = engine.fetch_archive_batch(
            before_id=None,
            max_pages=max_pages,
            max_posts=max_posts,
        )
        mode = "initial_backfill"
        added_now, updated_now = _merge_video_posts(
            records, batch, indexed_at=indexed_at
        )
        added += added_now
        updated += updated_now
        scanned_posts += len(batch)
        scanned_pages += pages
        _advance_backfill(
            backfill, batch, pages=pages, reached_end=reached_end
        )
    else:
        latest, latest_count, _ = engine.fetch_archive_batch(
            before_id=None,
            max_pages=latest_pages,
            max_posts=latest_pages * 20,
        )
        scanned_posts += len(latest)
        scanned_pages += latest_count
        added_now, updated_now = _merge_video_posts(
            records, latest, indexed_at=indexed_at
        )
        added += added_now
        updated += updated_now

        if not backfill.get("complete"):
            cursor = backfill.get("next_before_id")
            historical, pages, reached_end = engine.fetch_archive_batch(
                before_id=int(cursor) if cursor is not None else None,
                max_pages=max_pages,
                max_posts=max_posts,
            )
            if cursor is not None and historical:
                next_cursor = min(int(item["source_message_id"]) for item in historical)
                if next_cursor >= int(cursor):
                    raise RuntimeError("The Dayan archive cursor did not move backwards.")
            added_now, updated_now = _merge_video_posts(
                records, historical, indexed_at=indexed_at
            )
            added += added_now
            updated += updated_now
            scanned_posts += len(historical)
            scanned_pages += pages
            _advance_backfill(
                backfill,
                historical,
                pages=pages,
                reached_end=reached_end,
            )
            mode = "backfill_and_latest_refresh"
        else:
            mode = "latest_refresh"

    if added or updated or backfill != backfill_before:
        catalog["updated_at"] = indexed_at
    catalog["posts"] = records
    catalog_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = catalog_path.with_suffix(catalog_path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(catalog, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(catalog_path)

    product_linked = sum(
        bool(record.get("product_refs")) for record in records.values()
        if isinstance(record, dict)
    )
    result = {
        "status": "success",
        "mode": mode,
        "video_posts_indexed": len(records),
        "product_linked_video_posts": product_linked,
        "new_video_records": added,
        "updated_video_records": updated,
        "backfill_complete": bool(backfill.get("complete")),
        "next_before_id": backfill.get("next_before_id"),
        "backfill_posts_scanned": int(backfill.get("posts_scanned", 0) or 0),
        "backfill_pages_scanned": int(backfill.get("pages_scanned", 0) or 0),
        "posts_scanned_this_run": scanned_posts,
        "pages_scanned_this_run": scanned_pages,
    }
    print(json.dumps(result, ensure_ascii=False))
    return result


def main() -> int:
    try:
        run()
    except Exception as exc:
        # Keep diagnostics useful without printing raw Telegram markup or URLs.
        print(json.dumps({
            "status": "failed",
            "error_type": type(exc).__name__,
        }, ensure_ascii=False))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
