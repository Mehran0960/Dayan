from datetime import datetime, timezone

from dayan_engine.content_assets import build_content_asset_records
from dayan_engine.telegram import TelegramPost


def test_asset_record_extracts_marketing_fields_and_strips_external_links():
    post = TelegramPost(
        channel="Dayan_video",
        post_id="1234",
        permalink="https://t.me/Dayan_video/1234",
        text="کد ۵۱۶۶۸ فشارسنج دیجیتال با تخفیف تا ۳۰٪؛ قیمت ۱,۲۰۰,۰۰۰ تومان. ثبت سفارش https://api.affdn.ir/productsList/default_test",
        posted_at="2026-12-15T10:00:00+00:00",
        views=150,
        media_type="video",
        media_url="https://cdn4.telesco.pe/file/video.mp4?token=private",
    )

    records = build_content_asset_records(
        [post], captured_at=datetime(2026, 12, 16, tzinfo=timezone.utc)
    )
    record = records[0]

    assert record["product_codes"] == ["51668"]
    assert record["media_type"] == "video"
    assert record["price_mentions"][0]["amount"] == 1200000
    assert "api.affdn.ir" not in record["caption_template"]
    assert "default_test" not in record["caption_template"]
    assert record["campaign_flags"]["personal_referral_link_required"] is True
    assert record["campaign_flags"]["reuse_status"] == "review_required"
    assert "private" not in str(record)


def test_old_and_urgent_assets_are_flagged_for_manual_campaign_refresh():
    post = TelegramPost(
        channel="Dayan_video",
        post_id="1235",
        permalink="https://t.me/Dayan_video/1235",
        text="بلک‌فرایدی فقط تا پایان امروز؛ همین حالا خرید کن",
        posted_at="2026-10-01T10:00:00+00:00",
        views=12,
        media_type="image",
    )
    record = build_content_asset_records(
        [post], captured_at=datetime(2026, 12, 16, tzinfo=timezone.utc)
    )[0]
    assert record["campaign_flags"]["time_sensitive_or_old"] is True
    assert record["campaign_flags"]["price_and_stock_check_required"] is True


def test_asset_builder_skips_posts_without_ids():
    post = TelegramPost(
        channel="Dayan_video", post_id=None, permalink=None, text="x",
        posted_at=None, views=None, media_type=None,
    )
    assert build_content_asset_records([post]) == []
