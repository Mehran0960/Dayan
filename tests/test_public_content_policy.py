from __future__ import annotations

import pytest

from dayan_engine.destinations.common import PublicContentPolicyError, assert_public_content_allowed
from dayan_engine.destinations.dispatcher import publish_to_destinations
from scripts.dayan_short_pipeline import build_overlay_texts, build_short_caption, build_video_title


@pytest.mark.parametrize("value", [
    "پورسانت", "پور سانت", "کمیسیون", "کمسیون",
    "همکاری در فروش", "همکاری\u200cدر\u200cفروش",
    "افیلیت مارکتینگ", "کد معرف", "لینک معرف", "درصد از فروش",
    "affiliate marketing", "commission", "referral link",
    "partner program", "revenue-share",
])
def test_public_copy_gate_rejects_restricted_phrases_without_echoing_them(value):
    with pytest.raises(PublicContentPolicyError) as error:
        assert_public_content_allowed(caption=value)
    assert str(error.value) == "public_copy_blocked"
    assert value.casefold() not in str(error.value).casefold()


def test_public_copy_gate_allows_normal_product_copy_and_purchase_link():
    assert_public_content_allowed(
        title="چراغ قوه چندکاره مدل ۴۱۶۶۹",
        caption="قیمت: ۹۶۹،۰۰۰ تومان\nثبت سفارش با پیامک\nلینک اختصاصی خرید: https://shop.affdn.ir/fastcart/41669",
        description="پرداخت درب منزل و ضمانت مرجوعی",
        tags=["دایان", "پیشنهاد ویژه", "محصول کاربردی"],
    )


def test_video_title_and_overlay_builders_apply_the_policy():
    with pytest.raises(PublicContentPolicyError):
        build_video_title("محصول با همکاری در فروش")
    with pytest.raises(PublicContentPolicyError):
        build_overlay_texts("عنوان محصول", "41669", "commission")


def test_caption_builder_blocks_restricted_product_title():
    with pytest.raises(PublicContentPolicyError):
        build_short_caption(
            "محصول پورسانتی", "", "https://shop.affdn.ir/fastcart/41669",
            product_details={"title": "محصول پورسانتی", "discounted_price": 969000},
            product_code="41669",
            sms_instruction="ثبت سفارش : ارسال عدد ۱۱۲۷۹۱۲ به شماره ۱۰۰۰۸۱",
        )


def test_dispatcher_blocks_before_any_destination_is_attempted(tmp_path):
    video = tmp_path / "short.mp4"
    video.write_bytes(b"fake-mp4-content")
    attempted = []

    def upload(*_args):
        attempted.append("sent")
        return {"status": "uploaded", "visibility": "public"}

    with pytest.raises(PublicContentPolicyError):
        publish_to_destinations(
            video, "عنوان محصول", "details include commission information",
            adapters={"aparat": {"available": True, "publish": upload}},
        )
    assert attempted == []


def test_direct_filo_adapter_blocks_before_credentials_or_browser_access(tmp_path):
    from dayan_engine.destinations.filo import upload_filo_video
    video = tmp_path / "short.mp4"
    video.write_bytes(b"fake-mp4-content")
    with pytest.raises(PublicContentPolicyError):
        upload_filo_video(video, "عنوان محصول", "همکاری در فروش", env={})


def test_direct_messenger_adapter_blocks_before_network_access(tmp_path):
    from dayan_engine.destinations.messengers import upload_telegram_video
    video = tmp_path / "short.mp4"
    video.write_bytes(b"fake-mp4-content")
    with pytest.raises(PublicContentPolicyError):
        upload_telegram_video(video, "عنوان محصول", "affiliate", env={})
