from scripts.dayan_short_pipeline import (
    build_narration,
    build_short_caption,
    build_video_title,
)


def test_video_title_is_compact_and_not_empty():
    assert build_video_title("   ").startswith("معرفی")
    assert len(build_video_title("محصول کاربردی " * 20)) <= 72


def test_narration_has_product_and_affiliate_call_to_action():
    narration = build_narration(
        "هدفون بی سیم مدل نمونه",
        "هدفون بی سیم با قابلیت اتصال بلوتوث",
    )
    assert "هدفون بی سیم مدل نمونه" in narration
    assert "لینک اختصاصی" in narration
    assert "قیمت و موجودی" in narration


def test_caption_contains_clickable_affiliate_url_and_disclosure():
    url = "https://shop.affdn.ir/fastcart/12345?a=1&b=2"
    caption = build_short_caption(
        "گجت <مدل ویژه>",
        "ویژگی کاربردی محصول",
        url,
    )
    assert "گجت &lt;مدل ویژه&gt;" in caption
    assert 'href="https://shop.affdn.ir/fastcart/12345?a=1&amp;b=2"' in caption
    assert "همکاری در فروش" in caption
