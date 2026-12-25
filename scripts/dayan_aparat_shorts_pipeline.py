"""Run Dayan's existing product/video selection pipeline for Aparat Shorts only."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(ROOT / "src"))

from dayan_test_publisher import relay as engine  # noqa: E402
import dayan_short_pipeline as pipeline  # noqa: E402
from dayan_engine.destinations.aparat_shorts_adapter import publish_aparat_shorts_video  # noqa: E402


def _shorts_only_dispatch(
    video_path,
    title,
    description,
    *,
    discount_percent=None,
    env=None,
    adapters=None,
    on_result=None,
    messenger_caption=None,
):
    if adapters:
        raise RuntimeError("The Shorts-only runner does not accept third-party destination adapters.")
    source_env = dict(env or os.environ)
    outcome = publish_aparat_shorts_video(
        video_path,
        title,
        description,
        env=source_env,
    )
    if on_result is not None:
        on_result("aparat_shorts", outcome)
    print("APARAT_SHORTS_DELIVERY_RESULT " + json.dumps({
        "status": outcome.get("status"),
        "post_id": outcome.get("post_id"),
        "source_post_id": source_env.get("DAYAN_APARAT_SHORTS_SOURCE_ID"),
        "product_code": source_env.get("DAYAN_APARAT_SHORTS_PRODUCT_CODE"),
        "visibility": outcome.get("visibility"),
        "error_code": outcome.get("error_code"),
    }, ensure_ascii=False, sort_keys=True))
    status = str(outcome.get("status") or "unknown")
    if status not in {"published", "published_unverified", "submission_unknown"}:
        # Keep Dayan source/product history unchanged so a failed media transfer
        # can be retried on the next scheduled cycle instead of being consumed.
        raise RuntimeError(
            "Aparat Shorts delivery did not reach a public-post or quarantined "
            f"state ({status}); see the sanitized delivery ledger."
        )
    return {"aparat_shorts": outcome}


def main() -> int:
    os.environ["DAYAN_APARAT_SHORTS_ONLY"] = "true"
    os.environ.setdefault("APARAT_SHORTS_TARGET_USERNAME", "OfferChin")
    os.environ.setdefault(
        "DAYAN_APARAT_SHORTS_LEDGER",
        str(ROOT / "data" / "aparat_shorts_delivery_ledger.json"),
    )
    # Use the same durable Dayan state so Shorts observes the shared 40-minute
    # success-to-success cadence and the existing source/product anti-repeat rules.
    engine.STATE_FILE = ROOT / "scripts" / "dayan_test_publisher" / "state.json"
    pipeline.TARGET_CHANNEL = "@OfferChin"
    pipeline.publish_to_destinations = _shorts_only_dispatch
    try:
        completed = pipeline.publish_best_review_short()
        if completed is False:
            print("DAYAN_APARAT_SHORTS_NO_PUBLICATION reason=not_due_or_no_verified_candidate")
        return 0
    except Exception as exc:
        print(f"DAYAN_APARAT_SHORTS_PIPELINE_FAILED error_type={type(exc).__name__}")
        raise


if __name__ == "__main__":
    raise SystemExit(main())
