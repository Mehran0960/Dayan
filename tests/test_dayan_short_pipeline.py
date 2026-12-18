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



def test_banner_copy_uses_dayans_exact_product_heading_and_verified_features():
    from scripts.dayan_short_pipeline import _extract_banner_copy

    caption = (
        "🔺چراغ قوه چند کاره انزو<br>.<br>"
        "♦️قیمت: 969 تومان<br>"
        "♦️سایر توضیحات: دارای بدنه ای بسیار محکم و بادوام از جنس آلیاژ بوده<br>"
        "♦️طراحی ضد آب<br>♦️دارای کابل یو اس بی<br>"
        "♦️قابلیت نگهداری شارژ طولانی مدت<br>"
        "♦️دارای حالت sos یا چشمک زن<br>"
        "♦️دارای 4 حالت نوردهی بسیار عالی<br>"
        "♦️مناسب استفاده کوهنوردان<br>"
        "🔴 ارسال سریع و ارزان و پرداخت درب منزل<br>"
        "🛍 روش های خرید:<br>1- 💌 عدد 1127912 را به شماره 100081 اس ام اس کنید."
    )
    title, features, delivery = _extract_banner_copy(caption)
    assert title == "چراغ قوه چند کاره انزو"
    assert "طراحی ضد آب" in features
    assert "دارای 4 حالت نوردهی بسیار عالی" in features
    assert "مناسب استفاده کوهنوردان" in features
    assert delivery == "ارسال سریع و ارزان و پرداخت درب منزل"


def test_caption_uses_banner_features_without_rewriting_the_sms_instruction():
    from scripts.dayan_short_pipeline import build_short_caption

    sms = "ثبت سفارش : ارسال عدد ۱۱۲۷۹۱۲ به سرشماره ۱۰۰۰۸۱"
    caption = build_short_caption(
        "چراغ قوه چند کاره مدل 41669",
        "لینک کد 41669 را در اینجا وارد کنید",
        "https://irangajet.affdn.ir/fastcart/41669",
        product_details={"discounted_price": 969000, "availability_status": "unknown"},
        product_code="41669",
        sms_instruction=sms,
        banner_caption=(
            "🔺چراغ قوه چند کاره انزو<br>"
            "♦️طراحی ضد آب<br>♦️دارای 4 حالت نوردهی عالی<br>"
            "🔴 ارسال سریع و ارزان و پرداخت درب منزل<br>"
            "1- 💌 عدد 1127912 را به شماره 100081 اس ام اس کنید."
        ),
    )
    assert "چراغ قوه چند کاره انزو" in caption
    assert "طراحی ضد آب" in caption
    assert "۴ حالت نوردهی" not in caption  # The banner's own wording is preserved.
    assert sms in caption
    assert "ضمانت تعویض و برگشت" not in caption
    assert "برای بررسی موجودی و قیمت لحظه‌ای، لینک خرید را باز کنید." in caption


def test_recent_video_window_can_be_extended_only_for_an_explicit_archive_sample():
    from datetime import datetime, timezone
    from scripts.dayan_short_pipeline import _recent_video_posts

    now = datetime(2026, 12, 18, tzinfo=timezone.utc)
    post = {
        "video_url": "https://telesco.pe/example",
        "source_date": "2026-11-05T14:05:33+00:00",
    }
    assert _recent_video_posts([post], now) == []
    assert _recent_video_posts([post], now, max_age_days=180) == [post]


def test_one_shot_fallback_stays_on_the_selected_product_code():
    from scripts.dayan_short_pipeline import _one_shot_product_candidates

    candidates = [
        {"source_message_id": 21691, "product_refs": [{"route": "fastcart", "code": "41669"}]},
        {"source_message_id": 21557, "product_refs": [{"route": "fastcart", "code": "41669"}]},
        {"source_message_id": 21676, "product_refs": [{"route": "fastcart", "code": "46287"}]},
    ]
    selected = _one_shot_product_candidates(candidates, 21691, "41669", {})
    assert [item["source_message_id"] for item in selected] == [21691, 21557]


def test_sms_overlay_removes_product_header_and_blinks_the_complete_sms_cta(tmp_path, monkeypatch):
    from scripts import dayan_short_pipeline as pipeline

    monkeypatch.setattr(
        pipeline,
        "_find_font",
        lambda: ("Noto Naskh Arabic", "/virtual/fonts", "/virtual/fonts/fake.ttf"),
    )
    monkeypatch.setattr(
        pipeline,
        "_fit_ass_font_size",
        lambda text, font_file, base_size, max_width, min_size=28: max(base_size, min_size),
    )
    monkeypatch.setattr(
        pipeline,
        "_wrap_ass_text",
        lambda text, font_file, base_size, max_width, min_size=44, max_lines=2: (text, base_size),
    )

    overlay_path = tmp_path / "sms-overlay.ass"
    pipeline._write_ass_overlay(
        overlay_path,
        "ایرپاد بلوتوثی Anker R50i",
        "49741",
        "ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۱ به سرشماره ۱۰۰۰۸۱",
        6.0,
    )
    ass = overlay_path.read_text(encoding="utf-8-sig")

    assert "Style: OrderCTA" in ass
    assert "Style: HeaderTitle" not in ass
    assert "Style: HeaderCode" not in ass
    assert "کد محصول ۴۹۷۴۱" not in ass
    assert "Anker R50i" not in ass
    assert "ثبت سفارش پیامکی" in ass
    assert "عدد ۱۱۸۹۶۰۱ را به سرشماره ۱۰۰۰۸۱ پیامک کنید" in ass
    assert r"\N{\fs58}" in ass
    assert ",2,42,42,440,1" in ass  # CTA sits near the former lower "ثبت سفارش" position.
    assert "&H00006AFF" in ass  # vivid orange opaque panel
    assert "&H002C1710" in ass  # dark high-contrast lettering
    dialogue_lines = [line for line in ass.splitlines() if line.startswith("Dialogue:")]
    assert len(dialogue_lines) == 3
    assert all(r"\fad(" in line for line in dialogue_lines)


def test_sms_blink_timing_uses_readable_on_and_off_intervals():
    from scripts.dayan_short_pipeline import _ass_blink_dialogues

    dialogues = _ass_blink_dialogues("ثبت سفارش", 4.0).splitlines()
    assert len(dialogues) == 2
    assert dialogues[0].startswith("Dialogue: 0,0:00:00.00,0:00:01.48,OrderCTA")
    assert dialogues[1].startswith("Dialogue: 0,0:00:01.92,0:00:03.40,OrderCTA")
    assert all(r"\fad(130,130)" in line for line in dialogues)

def test_sms_overlay_falls_back_without_losing_an_unrecognized_instruction():
    from scripts.dayan_short_pipeline import _sms_display_parts

    original = "برای ثبت سفارش، متن کامل اعلام‌شده را ارسال کنید"
    label, instruction = _sms_display_parts(original)
    assert label == "ثبت سفارش پیامکی"
    assert instruction == original


def test_owner_one_shot_review_marker_accepts_a_timestamped_manual_trigger():
    from scripts.dayan_short_pipeline import _is_owner_one_shot_review

    assert _is_owner_one_shot_review("[DAYAN_ONE_SHOT_REVIEW_20261218_0744] manual QA sample")
    assert _is_owner_one_shot_review("[DAYAN_ONE_SHOT_REVIEW_20270101_0001]")
    assert not _is_owner_one_shot_review("[DAYAN_ONE_SHOT_REVIEW]")
    assert not _is_owner_one_shot_review("[DAYAN_ONE_SHOT_PRODUCT:51808:21729]")
