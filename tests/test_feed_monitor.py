from datetime import datetime, timedelta, timezone
import json

from dayan_engine.feed_monitor import update_snapshot_file
from dayan_engine.telegram import TelegramPost


def make_post(post_id: str, views: int) -> TelegramPost:
    return TelegramPost(
        channel="Dayan_video",
        post_id=post_id,
        permalink=f"https://t.me/Dayan_video/{post_id}",
        text="کد ۵۲۲۸۲ کفش مردانه؛ مشاهده قیمت و ثبت سفارش",
        posted_at="2026-12-15",
        views=views,
        media_type="video",
        media_url="https://cdn4.telesco.pe/file/video.mp4?token=private-temporary-token",
    )


def test_snapshot_monitor_tracks_view_velocity_and_acceleration(tmp_path):
    path = tmp_path / "snapshots.json"
    start = datetime(2026, 12, 15, 8, 0, tzinfo=timezone.utc)

    first = update_snapshot_file([make_post("123", 100)], path=path, observed_at=start)
    second = update_snapshot_file(
        [make_post("123", 200)],
        path=path,
        observed_at=start + timedelta(hours=2),
    )
    third = update_snapshot_file(
        [make_post("123", 400)],
        path=path,
        observed_at=start + timedelta(hours=4),
    )

    assert first["new_posts"] == 1
    assert second["posts_with_view_velocity"] == 1
    assert third["posts_with_view_acceleration"] == 1

    state = json.loads(path.read_text(encoding="utf-8"))
    observations = state["posts"]["123"]["observations"]
    assert observations[1]["views_per_hour"] == 50
    assert observations[2]["views_per_hour"] == 100
    assert observations[2]["views_acceleration_per_hour_squared"] == 25
    assert "private-temporary-token" not in path.read_text(encoding="utf-8")


def test_snapshot_monitor_deduplicates_same_minute(tmp_path):
    path = tmp_path / "snapshots.json"
    start = datetime(2026, 12, 15, 8, 0, tzinfo=timezone.utc)

    update_snapshot_file([make_post("123", 100)], path=path, observed_at=start)
    result = update_snapshot_file(
        [make_post("123", 110)],
        path=path,
        observed_at=start + timedelta(seconds=30),
    )

    state = json.loads(path.read_text(encoding="utf-8"))
    assert result["snapshots_written"] == 0
    assert len(state["posts"]["123"]["observations"]) == 1



def test_latest_feed_window_is_bounded_to_three_pages():
    from dayan_engine.feed_monitor import LATEST_FEED_PAGES

    assert LATEST_FEED_PAGES == 3
