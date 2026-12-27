from __future__ import annotations

from scripts import dayan_edit_published_shorts as edit


def test_update_rubika_edits_the_existing_message_without_reupload(monkeypatch):
    calls = []

    class FakeResponse:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            # Rubika's editMessageText contract may acknowledge success
            # without returning a message object.
            return {"status": "OK"}

    class FakeSession:
        def post(self, url, **kwargs):
            calls.append((url, kwargs))
            return FakeResponse()

    session = FakeSession()
    monkeypatch.setattr(edit.requests, "Session", lambda: session)
    monkeypatch.setenv("RUBIKA_BOT_TOKEN", "test-token")
    monkeypatch.setenv("RUBIKA_CHANNEL_ID", "offerchin-channel")
    monkeypatch.setenv("RUBIKA_CHANNEL_USERNAME", "offerchin")

    edit.update_rubika(
        "2021617293084588651",
        "🛍 چتر آفتابگیر خودرو\n\nقیمت: ۱،۳۶۹،۰۰۰ تومان",
    )

    assert len(calls) == 1
    url, kwargs = calls[0]
    assert url.endswith("/test-token/editMessageText")
    assert kwargs["json"] == {
        "chat_id": "offerchin-channel",
        "message_id": "2021617293084588651",
        "text": "🛍 چتر آفتابگیر خودرو\n\nقیمت: ۱،۳۶۹،۰۰۰ تومان",
    }



def test_41183_target_uses_only_saved_public_ids_and_exact_product_title():
    target = next(
        item for item in edit.TARGETS
        if item["source_id"] == 21452 and item["product_code"] == "41183"
    )
    assert target["youtube_id"] == "cxCUmK0KoRA"
    assert target["aparat_video_id"] == "75015020"
    assert target["aparat_video_hash"] == "han1b5e"
    assert target["telegram_message_id"] == "2661"
    assert target["bale_message_id"] == "3743"
    assert target["rubika_message_id"] == "2021619294562588651"
    assert edit.VERIFIED_PRODUCT_TITLE_FALLBACKS["41183"] == "سردوش حرفه ای چند حالته"

def test_47210_published_target_and_title_fallback_are_exact():
    target = next(
        item for item in edit.TARGETS
        if item["source_id"] == 21451 and item["product_code"] == "47210"
    )
    assert target["youtube_id"] == "JpBQLSz3npo"
    assert target["aparat_video_id"] == "75015171"
    assert target["aparat_video_hash"] == "mry417d"
    assert target["telegram_message_id"] == "2662"
    assert target["bale_message_id"] == "3744"
    assert edit.VERIFIED_PRODUCT_TITLE_FALLBACKS["47210"] == "کمربند و شکم بند ماساژور دار حرارتی قاعدگی"
    assert not edit._is_real_product_title("دیگه خبری از دل‌دردای کلافه‌کننده نیست!", "47210")
    assert edit._is_real_product_title("کمربند و شکم بند ماساژور دار حرارتی قاعدگی", "47210")



def test_46730_target_uses_latest_state_backed_public_ids_and_verified_title():
    target = next(
        item for item in edit.TARGETS
        if item["source_id"] == 21415 and item["product_code"] == "46730"
    )
    assert target["youtube_id"] == "jM2QCTHtWoE"
    assert target["aparat_video_id"] == "75015349"
    assert target["aparat_video_hash"] == "eoq25o8"
    assert target["telegram_message_id"] == "2663"
    assert target["bale_message_id"] == "3745"
    assert edit.VERIFIED_PRODUCT_TITLE_FALLBACKS["46730"] == "کمربند اصلاح قوز کمر ضربدری"
    assert not edit._is_real_product_title(
        "شما هم مثل خیلی‌ها، تمام روز را با کمردرد و قوز کمر سپری می‌کنید؟",
        "46730",
    )
    assert edit._is_real_product_title("کمربند اصلاح قوز کمر ضربدری", "46730")



def test_46730_fast_metadata_repair_uses_verified_data_without_partner_or_source_lookups(monkeypatch):
    def unexpected(*_args, **_kwargs):
        raise AssertionError("fast metadata repair must not perform auxiliary lookups")

    monkeypatch.setattr(edit.engine, "fetch_preview", unexpected)
    monkeypatch.setattr(edit.engine, "resolve_product_ref", unexpected)
    monkeypatch.setattr(edit.engine, "fetch_product_details", unexpected)
    monkeypatch.setattr(edit.engine, "make_affiliate_url", lambda *_a, **_k: "https://irangajet.affdn.ir/fastcart/46730")

    target = {"source_id": 21415, "product_code": "46730"}
    state_record = {"sms_code": "1138305", "sms_number": "100081"}

    _item, details, url, sms, title, caption, description = edit.prepare_content(
        target, state_record, "https://irangajet.affdn.ir", None, {}
    )

    assert details["title"] == "کمربند اصلاح قوز کمر ضربدری مدل 46730"
    assert details["discounted_price"] == 1019000
    assert url == "https://irangajet.affdn.ir/fastcart/46730"
    assert sms["instruction"] == "ثبت سفارش : ارسال عدد ۱۱۳۸۳۰۵ به شماره ۱۰۰۰۸۱"
    assert title == "کمربند اصلاح قوز کمر ضربدری مدل 46730"
    assert "شما هم مثل خیلی‌ها" not in caption
    assert "💰 قیمت: ۱،۰۱۹،۰۰۰ تومان" in caption
    assert "📩 ارسال عدد ۱۱۳۸۳۰۵ به شماره ۱۰۰۰۸۱" in description
