from dayan_engine.products import normalize_product, normalize_products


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
