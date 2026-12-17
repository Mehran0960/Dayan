from scripts.dayan_short_pipeline import (
    build_overlay_texts,
    build_short_caption,
    build_video_title,
    extract_sms_order_details,
)


def test_video_title_is_compact_and_not_empty():
    assert build_video_title("   ").startswith("معرفی")
    assert len(build_video_title("محصول کاربردی " * 20)) <= 72


def test_sms_order_details_are_read_from_instagram_sms_post_caption():
    details = extract_sms_order_details(
        "روش خرید: عدد ۱۱۸۹۶۰۱ را به شماره ۱۰۰۰۸۱ اس ام اس کنید."
    )
    assert details == {
        "sms_code": "1189601",
        "sms_number": "100081",
        "instruction": "ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۱ به سرشماره ۱۰۰۰۸۱",
    }


def test_video_overlays_are_only_product_title_code_and_sms_instruction():
    header, order = build_overlay_texts(
        "ایرپاد بلوتوثی Anker R50i",
        "49741",
        "ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۱ به سرشماره ۱۰۰۰۸۱",
    )
    assert "ایرپاد بلوتوثی Anker R50i" in header
    assert "کد ۴۹۷۴۱" in header
    assert "\n" not in header
    assert order == "ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۱ به سرشماره ۱۰۰۰۸۱"
    assert "\n" not in order


def test_caption_contains_sms_instruction_affiliate_url_and_disclosure():
    url = "https://shop.affdn.ir/fastcart/12345?a=1&b=2"
    caption = build_short_caption(
        "گجت <مدل ویژه>",
        "ویژگی کاربردی محصول",
        url,
        product_code="12345",
        sms_instruction="ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۱ به سرشماره ۱۰۰۰۸۱",
    )
    assert "گجت &lt;مدل ویژه&gt;" in caption
    assert "کد محصول: <b>۱۲۳۴۵</b>" in caption
    assert "ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۱ به سرشماره ۱۰۰۰۸۱" in caption
    assert 'href="https://shop.affdn.ir/fastcart/12345?a=1&amp;b=2"' in caption
    assert "همکاری در فروش" in caption


def test_remaining_video_candidates_excludes_only_the_chosen_source_and_keeps_rank_order():
    from scripts.dayan_short_pipeline import _remaining_video_candidates

    candidates = [
        {"source_message_id": 11},
        {"source_message_id": 22},
        {"source_message_id": 33},
    ]
    assert _remaining_video_candidates(candidates, candidates[1]) == [
        candidates[0], candidates[2]
    ]
    assert _remaining_video_candidates(candidates, None) == []
