from __future__ import annotations

import json

from scripts import dayan_video_catalog_index as indexer


def test_catalog_video_record_drops_expiring_media_url():
    record = indexer._video_record(
        {
            "source_message_id": 21759,
            "source_url": "https://t.me/Dayan_video/21759",
            "source_date": "2026-12-03T08:20:00+00:00",
            "source_caption": "لینک کد 51635 را در اینجا وارد کنید",
            "product_refs": [{"route": "fastcart", "code": "51635"}],
            "video_url": "https://cdn4.telesco.pe/file/video.mp4?token=temporary-secret",
        },
        indexed_at="2026-12-20T00:00:00+00:00",
    )

    assert record is not None
    assert record["source_message_id"] == 21759
    assert record["source_video_available"] is True
    assert record["product_refs"] == [{"route": "fastcart", "code": "51635"}]
    assert "video_url" not in record
    assert "temporary-secret" not in json.dumps(record)


def test_video_record_preserves_cached_speech_language_metadata_on_refresh():
    previous = {
        "first_indexed_at": "2026-12-01T00:00:00+00:00",
        "speech_language": "fa",
        "speech_language_confidence": 0.87,
        "speech_language_checked_at": "2026-12-20T00:00:00+00:00",
        "speech_language_model": "faster-whisper-tiny-v1",
        "speech_language_error_type": "whisper:IndexError",
    }
    record = indexer._video_record(
        {
            "source_message_id": 21759,
            "source_caption": "عنوان اصلاح‌شده محصول",
            "product_refs": [{"route": "fastcart", "code": "51635"}],
            "video_url": "https://cdn4.telesco.pe/file/video.mp4?token=temporary-secret",
        },
        indexed_at="2026-12-22T00:00:00+00:00",
        previous=previous,
    )

    assert record["speech_language"] == "fa"
    assert record["speech_language_confidence"] == 0.87
    assert record["speech_language_checked_at"] == previous["speech_language_checked_at"]
    assert record["speech_language_model"] == previous["speech_language_model"]
    assert record["speech_language_error_type"] == previous["speech_language_error_type"]
    assert "video_url" not in record
    assert "temporary-secret" not in json.dumps(record)


def test_archive_indexer_backfills_in_segments_and_refreshes_new_posts(monkeypatch, tmp_path):
    catalog_path = tmp_path / "dayan_video_catalog.json"
    calls = []

    def fake_fetch_archive_batch(*, before_id=None, max_pages, max_posts):
        calls.append((before_id, max_pages, max_posts))
        if len(calls) == 1:
            return [
                {
                    "source_message_id": 100,
                    "source_caption": "کد 51635",
                    "source_date": "2026-12-01T00:00:00+00:00",
                    "product_refs": [{"route": "fastcart", "code": "51635"}],
                    "video_url": "https://cdn4.telesco.pe/100.mp4?token=old",
                },
                {
                    "source_message_id": 90,
                    "source_caption": "کد 51792",
                    "source_date": "2026-11-30T00:00:00+00:00",
                    "product_refs": [{"route": "fastcart", "code": "51792"}],
                    "video_url": "https://cdn4.telesco.pe/90.mp4?token=old",
                },
            ], 2, False
        if len(calls) == 2:
            return [{
                "source_message_id": 110,
                "source_caption": "ویدئوی جدید کد 51808",
                "source_date": "2026-12-20T00:00:00+00:00",
                "product_refs": [{"route": "fastcart", "code": "51808"}],
                "video_url": "https://cdn4.telesco.pe/110.mp4?token=new",
            }], 3, False
        return [{
            "source_message_id": 80,
            "source_caption": "کد 50713",
            "source_date": "2026-11-20T00:00:00+00:00",
            "product_refs": [{"route": "fastcart", "code": "50713"}],
            "video_url": "https://cdn4.telesco.pe/80.mp4?token=old",
        }], 2, True

    monkeypatch.setattr(indexer.engine, "fetch_archive_batch", fake_fetch_archive_batch)

    first = indexer.run(
        catalog_path=catalog_path,
        max_pages=2,
        max_posts=40,
        latest_pages=2,
    )
    assert first["backfill_complete"] is False
    assert first["next_before_id"] == 90
    assert first["video_posts_indexed"] == 2

    second = indexer.run(
        catalog_path=catalog_path,
        max_pages=2,
        max_posts=40,
        latest_pages=2,
    )
    assert second["backfill_complete"] is True
    assert second["next_before_id"] is None
    assert second["video_posts_indexed"] == 4
    assert second["product_linked_video_posts"] == 4

    payload = json.loads(catalog_path.read_text(encoding="utf-8"))
    assert set(payload["posts"]) == {"80", "90", "100", "110"}
    assert calls == [
        (None, 2, 40),
        (None, 2, 40),
        (90, 2, 40),
    ]
    assert all("video_url" not in row for row in payload["posts"].values())


def test_archive_indexer_only_refreshes_latest_after_backfill_is_complete(monkeypatch, tmp_path):
    catalog_path = tmp_path / "dayan_video_catalog.json"
    catalog_path.write_text(json.dumps({
        "schema_version": 1,
        "channel": "Dayan_video",
        "updated_at": None,
        "backfill": {
            "started": True,
            "complete": True,
            "next_before_id": None,
            "posts_scanned": 100,
            "pages_scanned": 8,
            "completed_at": "2026-12-19T00:00:00+00:00",
        },
        "posts": {},
    }), encoding="utf-8")

    calls = []

    def fake_fetch_archive_batch(*, before_id=None, max_pages, max_posts):
        calls.append((before_id, max_pages, max_posts))
        return [{
            "source_message_id": 200,
            "source_caption": "کد 48671",
            "source_date": "2026-12-20T00:00:00+00:00",
            "product_refs": [{"route": "fastcart", "code": "48671"}],
            "video_url": "https://cdn4.telesco.pe/200.mp4?token=temp",
        }], 3, False

    monkeypatch.setattr(indexer.engine, "fetch_archive_batch", fake_fetch_archive_batch)

    result = indexer.run(catalog_path=catalog_path, latest_pages=3)

    assert result["mode"] == "latest_refresh"
    assert result["backfill_complete"] is True
    assert result["video_posts_indexed"] == 1
    assert calls == [(None, 3, 60)]
