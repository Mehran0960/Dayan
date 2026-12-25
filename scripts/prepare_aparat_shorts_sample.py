#!/usr/bin/env python3
"""Prepare one previously published Dayan clip for a manual Aparat Shorts QA test.

This script is intentionally build-only: it downloads one approved source post,
renders the existing Dayan vertical creative, and writes a metadata sidecar.
It never signs in to Aparat, uploads media, publishes, or changes the live queue.
"""
from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path

import dayan_short_pipeline as pipeline

SOURCE_POST_ID = 3809
PRODUCT_CODE = "39243"
PRODUCT_TITLE = "کیسه آب گرم برقی مخمل مدل 39243"
SMS_CODE = "1190375"
SMS_NUMBER = "100081"
SMS_INSTRUCTION = f"ثبت سفارش : ارسال عدد {SMS_CODE} به شماره {SMS_NUMBER}"


def main() -> None:
    output_dir = Path("artifacts/aparat-shorts-sample")
    output_dir.mkdir(parents=True, exist_ok=True)
    output_video = output_dir / "dayan-aparat-shorts-sample.mp4"
    manifest_path = output_dir / "sample-manifest.json"

    with tempfile.TemporaryDirectory(prefix="dayan-aparat-shorts-qa-") as temp:
        work_dir = Path(temp)
        source_video = work_dir / f"source-{SOURCE_POST_ID}.mp4"
        print(f"Preparing existing Dayan source post {SOURCE_POST_ID}; build-only mode.")
        pipeline._download_source(SOURCE_POST_ID, source_video)
        source_duration = float(pipeline._probe_duration(source_video))
        if not (source_duration > 0):
            raise RuntimeError("Downloaded source video has no valid positive duration.")
        title = pipeline.build_video_title(PRODUCT_TITLE)
        pipeline.render_vertical_sms_short(
            source_video,
            output_video,
            title,
            PRODUCT_CODE,
            SMS_INSTRUCTION,
            source_duration,
            work_dir,
            include_order_terms=True,
        )

    rendered_duration = pipeline._probe_duration(output_video)
    expected_duration = min(source_duration, pipeline.MAX_SHORT_SECONDS)
    if rendered_duration <= 0 or abs(expected_duration - rendered_duration) > max(1.0, expected_duration * 0.02):
        raise RuntimeError(
            f"Rendered sample duration mismatch: expected about {expected_duration:.2f}s, "
            f"got {rendered_duration:.2f}s."
        )

    digest = hashlib.sha256(output_video.read_bytes()).hexdigest()
    manifest = {
        "status": "prepared_not_published",
        "source_channel": "@Dayan_video",
        "source_post_id": SOURCE_POST_ID,
        "product_code": PRODUCT_CODE,
        "title": title,
        "sms_instruction": SMS_INSTRUCTION,
        "includes_pay_at_home_and_return_overlay": True,
        "source_duration_seconds": round(source_duration, 3),
        "rendered_duration_seconds": round(rendered_duration, 3),
        "width": 1080,
        "height": 1920,
        "size_bytes": output_video.stat().st_size,
        "sha256": digest,
        "publish_attempted": False,
        "queue_or_schedule_changed": False,
    }
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        "APARAT_SHORTS_SAMPLE_READY "
        f"source={SOURCE_POST_ID} bytes={output_video.stat().st_size} "
        f"duration={rendered_duration:.2f}s sha256={digest}"
    )


if __name__ == "__main__":
    main()
