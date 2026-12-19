from datetime import datetime, timezone

import pytest

from dayan_engine.aparat_queue import (
    DEFAULT_APARAT_INTERVAL_MINUTES,
    next_aparat_publish_at,
    order_video_assets,
    select_next_video,
)


def asset(post_id, posted_at, code=None, media_type="video"):
    return {
        "post_id": str(post_id),
        "posted_at": posted_at,
        "media_type": media_type,
        "product_codes": [code] if code else [],
    }


def test_video_archive_is_ordered_by_real_posted_at_not_post_id():
    records = [
        asset("500", "2026-12-01T10:00:00Z"),
        asset("900", "2026-11-30T10:00:00Z"),
        asset("700", "2026-12-03T10:00:00Z"),
        asset("800", "2026-12-02T10:00:00Z", media_type="image"),
        asset("bad", None),
    ]

    ordered = order_video_assets(records)

    assert [item["post_id"] for item in ordered] == ["700", "500", "900"]


def test_newest_product_is_interleaved_when_recent_product_has_alternatives():
    records = [
        asset("100", "2026-12-03T10:00:00Z", "11111"),
        asset("99", "2026-12-02T10:00:00Z", "22222"),
        asset("98", "2026-12-01T10:00:00Z", "11111"),
    ]

    chosen = select_next_video(
        records,
        recent_product_codes_by_post=[["11111"]],
        product_spacing_posts=5,
    )

    assert chosen is not None
    assert chosen.asset["post_id"] == "99"
    assert chosen.product_spacing_relaxed is False


def test_product_spacing_relaxes_instead_of_starving_the_queue():
    records = [
        asset("100", "2026-12-03T10:00:00Z", "11111"),
        asset("99", "2026-12-02T10:00:00Z", "11111"),
    ]

    chosen = select_next_video(
        records,
        recent_product_codes_by_post=[["11111"]],
        product_spacing_posts=5,
    )

    assert chosen is not None
    assert chosen.asset["post_id"] == "100"
    assert chosen.product_spacing_relaxed is True


def test_exhausted_archive_pauses_instead_of_republishing_old_videos():
    records = [
        asset("100", "2026-12-03T10:00:00Z", "11111"),
        asset("99", "2026-12-02T10:00:00Z", "22222"),
    ]

    chosen = select_next_video(
        records,
        published_this_cycle=["100", "99"],
        recent_product_codes_by_post=[],
    )

    assert chosen is None


def test_new_unique_source_video_is_selected_after_archive_was_exhausted():
    records = [
        asset("101", "2026-12-04T10:00:00Z", "33333"),
        asset("100", "2026-12-03T10:00:00Z", "11111"),
        asset("99", "2026-12-02T10:00:00Z", "22222"),
    ]

    chosen = select_next_video(
        records,
        published_this_cycle=["100", "99"],
        recent_product_codes_by_post=[],
    )

    assert chosen is not None
    assert chosen.asset["post_id"] == "101"
    assert chosen.cycle_restarted is False


def test_default_interval_is_40_minutes_from_last_successful_publish():
    now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
    due = next_aparat_publish_at("2026-12-19T11:30:00Z", now=now)

    assert DEFAULT_APARAT_INTERVAL_MINUTES == 40
    assert due == datetime(2026, 12, 19, 12, 10, tzinfo=timezone.utc)


@pytest.mark.parametrize("interval", [0, 60, 120, -5, True])
def test_interval_rejects_values_outside_the_under_one_hour_contract(interval):
    with pytest.raises(ValueError):
        next_aparat_publish_at(None, interval_minutes=interval)


def test_next_slot_respects_the_configured_cadence():
    now = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)

    due = next_aparat_publish_at("2026-12-19T11:30:00Z", now=now, interval_minutes=45)

    assert due == datetime(2026, 12, 19, 12, 15, tzinfo=timezone.utc)
