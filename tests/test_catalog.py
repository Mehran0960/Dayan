import pytest

from dayan_engine.catalog import (
    candidate_from_post,
    extract_campaign_slugs,
    extract_discounts,
    extract_price_mentions,
    extract_product_codes,
)
from dayan_engine.telegram import TelegramPost


def test_product_code_extraction_normalizes_persian_digits():
    assert extract_product_codes("لینک کد ۵۲۲۸۲ را اینجا وارد کنید") == ("52282",)


def test_product_code_extraction_does_not_confuse_view_count_with_code():
    text = "کد دریافت محتوای محصولات: 👇 851 views"
    assert extract_product_codes(text) == ()


def test_campaign_slug_extraction():
    text = "https://api.affdn.ir/productsList/default_affdn_friday_sett"
    assert extract_campaign_slugs(text) == ("default_affdn_friday_sett",)


def test_price_extraction():
    mentions = extract_price_mentions("کفش مردانه فقط با قیمت ۱,۳۳۹,۰۰۰ تومان")
    assert len(mentions) == 1
    assert mentions[0].amount == 1_339_000
    assert mentions[0].currency == "TOMAN"


def test_discount_extraction():
    assert extract_discounts("تخفیف تا ۶۰%") == (60,)


def test_candidate_model_excludes_temporary_signed_media_urls():
    post = TelegramPost(
        channel="Dayan_video",
        post_id="21776",
        permalink="https://t.me/Dayan_video/21776",
        text="کد ۵۲۲۸۲ کفش مردانه با قیمت ۱,۳۳۹,۰۰۰ تومان",
        posted_at="2026-12-13",
        views=86,
        media_type="video",
        media_url="https://cdn4.telesco.pe/file/video.mp4?token=short-lived-token",
    )
    candidate = candidate_from_post(post)
    assert candidate.product_codes == ("52282",)
    assert candidate.category == "footwear"
    assert candidate.media_type == "video"
    assert "short-lived-token" not in repr(candidate)



def test_explicit_commission_is_separated_from_product_price():
    from dayan_engine.catalog import extract_commission_mentions

    mentions = extract_commission_mentions(
        "کفش با قیمت ۱,۳۳۹,۰۰۰ تومان؛ از هر فروش حداقل ۵۳۰ هزار تومان پورسانت"
    )
    assert len(mentions) == 1
    assert mentions[0].amount == 530_000
    assert mentions[0].currency == "TOMAN"


def test_persian_percent_symbol_is_supported():
    assert extract_discounts("تخفیف تا ۶۰٪") == (60,)


def test_product_code_extraction_reads_fastcart_and_lead_ids():
    text = "محصول آماده است: /fastcart/51366 و آدرس کمپین /lead/51366"
    assert extract_product_codes(text) == ("51366",)
