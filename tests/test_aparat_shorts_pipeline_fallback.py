from __future__ import annotations

from scripts.dayan_short_pipeline import (
    _caption_html_to_text_with_links,
    _sms_display_parts,
    build_short_caption,
)


def test_website_fallback_is_not_mislabeled_as_sms():
    label, instruction = _sms_display_parts("لینک کد 51792 را در سایت وارد کنید")
    assert label == "ثبت سفارش از سایت"
    assert instruction == "لینک کد 51792 را در سایت وارد کنید"


def test_real_sms_instruction_keeps_sms_label():
    label, instruction = _sms_display_parts(
        "ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۷ به شماره ۱۰۰۰۸۱"
    )
    assert label == "ثبت سفارش :"
    assert instruction == "ارسال عدد 1189607 به شماره 100081"


def test_caption_contains_verified_price_and_product_link_in_website_fallback():
    caption = build_short_caption(
        "نیم بوت مردانه",
        "",
        "https://irangajet.affdn.ir/fastcart/51792",
        product_details={
            "title": "نیم بوت مردانه مدل 51792",
            "discounted_price": "349,000 تومان",
        },
        product_code="51792",
        sms_instruction="لینک کد 51792 را در سایت وارد کنید",
    )
    assert "قیمت: ۳۴۹،۰۰۰ تومان" in caption
    assert "✅ ثبت سفارش از سایت" in caption
    assert "📩 لینک کد ۵۱۷۹۲ را در سایت وارد کنید" in caption
    assert 'href="https://irangajet.affdn.ir/fastcart/51792"' in caption
    assert "ارسال عدد" not in caption
    assert "100081" not in caption


def test_plain_shorts_description_preserves_generated_affiliate_url():
    description = _caption_html_to_text_with_links(
        'عنوان محصول<br>قیمت<br><a href="https://irangajet.affdn.ir/fastcart/51792">لینک اختصاصی خرید</a>'
    )
    assert "لینک اختصاصی خرید: https://irangajet.affdn.ir/fastcart/51792" in description
    assert "<a " not in description
    assert "<br>" not in description
