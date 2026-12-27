from dayan_engine.products import is_likely_product_name, normalize_product, normalize_products


def test_product_normalization_uses_observed_dayan_fields():
    product = normalize_product(
        {
            "id": 123,
            "title": "کفش مردانه",
            "brandTitle": "برند آزمایشی",
            "categoryTitle": "کفش",
            "priceToman": 1_339_000,
            "discountPriceToman": 999_000,
            "discountPercent": 25,
            "discountExpirationDate": "2026-12-20T00:00:00Z",
            "minCount": 1,
            "maxCount": 5,
            "urlTitle": "mens-shoes",
            "fullUrlTitle": "shop.example.ir/mens-shoes",
        }
    )

    assert product is not None
    assert product.product_id == "123"
    assert product.price_toman == 1_339_000
    assert product.discount_price_toman == 999_000
    assert product.discount_percent == 25
    assert product.has_discount is True
    assert product.commission_toman is None


def test_product_normalization_rejects_missing_identifier():
    assert normalize_product({"title": "بدون شناسه"}) is None


def test_normalize_products_ignores_non_product_values():
    result = normalize_products([{"id": 1, "title": "A"}, None, "invalid", {"title": "B"}])
    assert len(result) == 1
    assert result[0].product_id == "1"



def test_product_name_validator_rejects_conversational_questions_and_accepts_real_names():
    assert not is_likely_product_name(
        "شما هم مثل خیلی‌ها، تمام روز را با کمردرد و قوز کمر سپری می‌کنید؟"
    )
    assert not is_likely_product_name("با یک سردوش، چند تجربه متفاوت از حمام رو امتحان کن!")
    assert not is_likely_product_name("آیا دنبال یک انتخاب بهتر هستید؟")
    assert is_likely_product_name("کمربند اصلاح قوز کمر ضربدری")
    assert is_likely_product_name("سردوش حرفه ای چند حالته")
    assert is_likely_product_name("هولدر موبایل 360 درجه")
