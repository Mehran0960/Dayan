from __future__ import annotations

import json

from dayan_engine.destinations import aparat_shorts_adapter as adapter
from dayan_engine.destinations.aparat_shorts_upload import (
    ShortsUploadCriteria,
    TusUploadResult,
)


def _criteria():
    return ShortsUploadCriteria(
        can_upload=True,
        video_upload_url="https://shorts.aparat.com/upload/files",
        chunk_size=2_097_152,
        max_video_size=300_000_000,
        duration_range=(3.0, 300.0),
        width_range=(480, 1080),
        height_range=(480, 1920),
        fps_maximum=30.0,
        aspect_ratios=("9:16",),
        cover_size_range=(1024, 10_000_000),
    )


def _patch_preparation(monkeypatch, tmp_path, *, create_calls, posts):
    monkeypatch.setattr(adapter, "verify_authenticated_aparat_username", lambda *_args, **_kwargs: "OfferChin")
    monkeypatch.setattr(adapter, "read_upload_criteria", lambda *_args, **_kwargs: _criteria())
    monkeypatch.setattr(adapter, "validate_media_against_criteria", lambda *_args, **_kwargs: {
        "duration_seconds": 9.5,
        "width": 1080,
        "height": 1920,
        "fps": 30.0,
        "size_bytes": 100,
    })
    monkeypatch.setattr(adapter, "request_conversion_plan", lambda *_args, **_kwargs: ["-c:v", "libx264"])

    def convert(_source, output, _params, **_kwargs):
        output = __import__("pathlib").Path(output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(b"converted-video-bytes")
        return output

    def cover(_video, path, *_args, **_kwargs):
        path = __import__("pathlib").Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"cover-image-bytes")
        return path

    monkeypatch.setattr(adapter, "run_conversion", convert)
    monkeypatch.setattr(adapter, "create_cover_image", cover)
    monkeypatch.setattr(adapter, "upload_video_tus", lambda *_args, **_kwargs: TusUploadResult(
        server_file_id=987654321,
        bytes_uploaded=100,
        sha256="video-sha256",
    ))
    monkeypatch.setattr(adapter, "upload_short_cover", lambda *_args, **_kwargs: 123456)
    def create_post(**kwargs):
        create_calls.append(kwargs)
        if posts:
            outcome = posts.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        return {"status": "ok", "data": {"id": 246810}}
    monkeypatch.setattr(adapter, "create_short_post", create_post)


def _env(tmp_path):
    return {
        "APARAT_COOKIE_HEADER": "AuthV1=not-a-real-session-token",
        "APARAT_SHORTS_TARGET_USERNAME": "OfferChin",
        "DAYAN_APARAT_SHORTS_SOURCE_ID": "21765",
        "DAYAN_APARAT_SHORTS_PRODUCT_CODE": "51792",
        "GITHUB_RUN_ID": "test-run-001",
        "GITHUB_RUN_ATTEMPT": "1",
        "RUNNER_TEMP": str(tmp_path / "runner-temp"),
        "DAYAN_APARAT_SHORTS_LEDGER": str(tmp_path / "ledger.json"),
    }


def test_adapter_publishes_once_and_reconciles_rerun_without_second_post(monkeypatch, tmp_path):
    source = tmp_path / "rendered.mp4"
    source.write_bytes(b"dayan-rendered-video")
    create_calls = []
    posts = []
    _patch_preparation(monkeypatch, tmp_path, create_calls=create_calls, posts=posts)
    descriptions = "نام محصول\nقیمت\nثبت سفارش\nپرداخت درب منزل"
    monkeypatch.setattr(adapter, "list_channel_shorts", lambda *_args, **_kwargs: {
        "posts": [{
            "post_id": "246810",
            "description": descriptions,
            "video_ids": ["213652001"],
            "views": 0,
        }],
        "count": 1,
    })

    first = adapter.publish_aparat_shorts_video(
        source, "عنوان محصول", descriptions, env=_env(tmp_path)
    )
    second_env = _env(tmp_path)
    second_env["GITHUB_RUN_ID"] = "different-run-id"
    second_env["GITHUB_RUN_ATTEMPT"] = "1"
    second = adapter.publish_aparat_shorts_video(
        source, "عنوان محصول", descriptions, env=second_env
    )

    assert first["status"] == "published"
    assert first["visibility"] == "public"
    assert second["status"] == "published"
    assert second["idempotent_reconcile"] is True
    assert len(create_calls) == 1
    ledger = json.loads((tmp_path / "ledger.json").read_text(encoding="utf-8"))
    row = next(iter(ledger["deliveries"].values()))
    assert row["status"] == "published"
    assert row["public_post_created"] is True
    assert row["media_id"] == 987654321
    assert row["cover_id"] == 123456


def test_adapter_quarantines_ambiguous_post_and_never_blindly_retries(monkeypatch, tmp_path):
    source = tmp_path / "rendered.mp4"
    source.write_bytes(b"dayan-rendered-video")
    create_calls = []
    posts = [TimeoutError("simulated network timeout after submission")]
    _patch_preparation(monkeypatch, tmp_path, create_calls=create_calls, posts=posts)
    monkeypatch.setattr(adapter, "list_channel_shorts", lambda *_args, **_kwargs: {
        "posts": [],
        "count": 0,
    })
    descriptions = "عنوان\nقیمت\nثبت سفارش"

    first = adapter.publish_aparat_shorts_video(
        source, "عنوان", descriptions, env=_env(tmp_path)
    )
    second = adapter.publish_aparat_shorts_video(
        source, "عنوان", descriptions, env=_env(tmp_path)
    )

    assert first["status"] == "submission_unknown"
    assert second["status"] == "submission_unknown"
    assert len(create_calls) == 1
    ledger = json.loads((tmp_path / "ledger.json").read_text(encoding="utf-8"))
    row = next(iter(ledger["deliveries"].values()))
    assert row["status"] == "submission_unknown"
    assert row["public_post_created"] is False


def test_adapter_quarantines_ambiguous_tus_create_without_retry(monkeypatch, tmp_path):
    source = tmp_path / "rendered.mp4"
    source.write_bytes(b"dayan-rendered-video")
    create_calls = []
    posts = []
    _patch_preparation(monkeypatch, tmp_path, create_calls=create_calls, posts=posts)
    upload_calls = {"count": 0}

    def ambiguous_upload(*_args, **_kwargs):
        upload_calls["count"] += 1
        raise TimeoutError("simulated TUS create timeout")

    monkeypatch.setattr(adapter, "upload_video_tus", ambiguous_upload)
    monkeypatch.setattr(adapter, "list_channel_shorts", lambda *_args, **_kwargs: {
        "posts": [],
        "count": 0,
    })
    description = "عنوان محصول\nقیمت\nثبت سفارش از سایت"

    first = adapter.publish_aparat_shorts_video(
        source, "عنوان", description, env=_env(tmp_path)
    )
    second_env = _env(tmp_path)
    second_env["GITHUB_RUN_ID"] = "different-run-id-after-timeout"
    second = adapter.publish_aparat_shorts_video(
        source, "عنوان", description, env=second_env
    )

    assert first["status"] == "submission_unknown"
    assert second["status"] == "submission_unknown"
    assert upload_calls["count"] == 1
    assert create_calls == []
    ledger = json.loads((tmp_path / "ledger.json").read_text(encoding="utf-8"))
    row = next(iter(ledger["deliveries"].values()))
    assert row["status"] == "submission_unknown"
    assert row["public_post_created"] is False
