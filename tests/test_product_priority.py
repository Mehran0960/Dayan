from datetime import datetime, timezone

from dayan_engine.product_priority import build_product_priority_queue
from dayan_engine.telegram import TelegramPost


NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)


def post(post_id, product_id, title, *, views=1000, posted_at="2026-12-16T09:00:00+00:00", media_type="video"):
    return TelegramPost(
        channel="Dayan_video",
        post_id=post_id,
        permalink=f"https://t.me/Dayan_video/{post_id}",
        text=f"کد محصول {product_id} {title}؛ تخفیف ۲۰٪؛ ثبت سفارش",
        posted_at=posted_at,
        views=views,
        media_type=media_type,
    )


def snapshot(post_id, *, views, velocity, acceleration, count=3):
    return {
        "post_id": post_id,
        "observations": [
            {
                "views": views,
                "views_per_hour": velocity,
                "views_acceleration_per_hour_squared": acceleration,
                "media_type": "video",
                "observed_at": f"2026-12-16T{hour:02d}:00:00+00:00",
            }
            for hour in range(9, 9 + count)
        ],
    }


def product(product_id, title, category, *, domain="irangajet.affdn.ir", price=500000, sale=None, discount=0, expiry=None, brand="Brand"):
    return {
        "product_id": product_id,
        "title": title,
        "category": category,
        "brand": brand,
        "shop_domain": domain,
        "price_toman": price,
        "discount_price_toman": sale,
        "discount_percent": discount,
        "discount_expiration": expiry,
        "affiliate_product_url": f"https://{domain}/fastcart/{product_id}",
    }


def test_queue_prioritizes_video_momentum_and_returns_publish_ready_fields():
    posts = [
        post("101", "52303", "پاوربانک سریع"),
        post("102", "61234", "کفش ورزشی"),
    ]
    state = {
        "posts": {
            "101": snapshot("101", views=12000, velocity=300, acceleration=40),
            "102": snapshot("102", views=1500, velocity=15, acceleration=0),
        }
    }
    products = [
        product("52303", "پاوربانک سریع", "electronics", sale=400000, discount=20),
        product("61234", "کفش ورزشی", "footwear"),
    ]

    result = build_product_priority_queue(
        posts, products, snapshot_state=state, captured_at=NOW,
        preferred_shop_domain="irangajet.affdn.ir", limit=2,
    )

    assert result["status"] == "ready"
    assert result["selected_products"][0]["product_id"] == "52303"
    first = result["selected_products"][0]
    assert first["affiliate_product_url"] == "https://irangajet.affdn.ir/fastcart/52303"
    assert first["source_video"]["permalink"] == "https://t.me/Dayan_video/101"
    assert first["signal_type"] == "acceleration"
    assert first["confidence"] == "high"
    assert first["sales_probability"] is None
    assert first["price_stock_check_required"] is True


def test_queue_requires_exact_video_product_code_match_and_ignores_images_and_old_videos():
    posts = [
        post("201", "11111", "پاوربانک"),
        post("202", "22222", "کفش", media_type="image"),
        post("203", "33333", "ابزار", posted_at="2026-11-01T09:00:00+00:00"),
    ]
    products = [
        product("11111", "پاوربانک", "electronics"),
        product("99999", "مچ‌بند", "health"),
        product("22222", "کفش", "footwear"),
        product("33333", "ابزار", "tools"),
    ]

    result = build_product_priority_queue(
        posts, products, captured_at=NOW, preferred_shop_domain="irangajet.affdn.ir"
    )

    assert result["status"] == "ready"
    assert [item["product_id"] for item in result["selected_products"]] == ["11111"]


def test_queue_uses_preferred_store_when_same_product_is_available_in_multiple_shops():
    posts = [post("301", "52303", "پاوربانک")]
    products = [
        product("52303", "پاوربانک", "electronics", domain="other-store.affdn.ir", price=300000),
        product("52303", "پاوربانک", "electronics", domain="irangajet.affdn.ir", price=450000),
    ]

    result = build_product_priority_queue(
        posts, products, captured_at=NOW,
        preferred_shop_domain="irangajet.affdn.ir",
    )

    assert result["selected_products"][0]["shop_domain"] == "irangajet.affdn.ir"
    assert result["selected_products"][0]["affiliate_product_url"] == (
        "https://irangajet.affdn.ir/fastcart/52303"
    )


def test_queue_limits_repeated_categories_to_preserve_publication_diversity():
    posts = [
        post("401", "10001", "پاوربانک"),
        post("402", "10002", "شارژر"),
        post("403", "10003", "هندزفری"),
        post("404", "10004", "کفش"),
        post("405", "10005", "آشپزخانه"),
    ]
    products = [
        product("10001", "پاوربانک", "electronics"),
        product("10002", "شارژر", "electronics"),
        product("10003", "هندزفری", "electronics"),
        product("10004", "کفش", "footwear"),
        product("10005", "ظرف", "home"),
    ]

    result = build_product_priority_queue(
        posts, products, captured_at=NOW, limit=3, max_per_category=1
    )

    categories = [item["category"] for item in result["selected_products"]]
    assert len(result["selected_products"]) == 3
    assert len(set(categories)) == 3


def test_expired_discount_is_not_used_as_a_positive_product_signal():
    posts = [post("501", "52303", "پاوربانک")]
    products = [
        product(
            "52303", "پاوربانک", "electronics", price=500000,
            sale=300000, discount=40, expiry="2026-12-15T00:00:00+00:00",
        )
    ]

    result = build_product_priority_queue(posts, products, captured_at=NOW)
    item = result["selected_products"][0]
    assert item["discount_expired"] is True
    assert item["priority_score"] < 100
    assert any("منقضی" in reason for reason in item["priority_reasons"])
