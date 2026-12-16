from dayan_engine.product_scan import (
    SEARCH_TERMS,
    extract_shop_domains,
    select_shop_batch,
    merge_product_candidate,
)
from dayan_engine.products import normalize_product


def test_shop_domains_are_unique_sorted_and_validated():
    raw = [
        {"domain": "Shop-B.example"},
        {"shopDomain": "shop-a.example"},
        {"domain": "shop-a.example"},
        {"domain": "bad..domain"},
        {"domain": None},
    ]
    assert extract_shop_domains(raw) == ["shop-a.example", "shop-b.example"]


def test_rotating_batches_cover_33_shops_without_gaps():
    domains = [f"shop-{i:02d}.example" for i in range(33)]
    scanned = []
    for slot in range(11):
        batch = select_shop_batch(domains, slot_number=slot, batch_size=3)
        assert len(batch) == 3
        scanned.extend(batch)
    assert len(scanned) == 33
    assert set(scanned) == set(domains)
    assert len(set(scanned)) == 33


def test_batch_rotation_handles_small_shop_counts():
    assert select_shop_batch(
        ["one.example", "two.example"], slot_number=100, batch_size=3
    ) == ["one.example", "two.example"]


def test_product_merge_deduplicates_and_keeps_categories_and_code_match():
    product = normalize_product({
        "id": 12345,
        "title": "Sample item",
        "brandTitle": "Sample brand",
        "categoryTitle": "Electronics",
        "priceToman": "250000",
        "discountPriceToman": "200000",
        "discountPercent": 20,
        "discountExpirationDate": "2026-12-20",
        "minCount": 1,
        "maxCount": 5,
        "urlTitle": "/product/sample",
        "fullUrlTitle": "https://example.com/product/sample",
    })
    products = {}
    merge_product_candidate(
        products, shop_domain="shop-a.example", category="electronics",
        product=product, campaign_codes={"12345"},
    )
    merge_product_candidate(
        products, shop_domain="shop-a.example", category="home",
        product=product, campaign_codes=set(),
    )
    assert len(products) == 1
    row = next(iter(products.values()))
    assert row["search_categories"] == ["electronics", "home"]
    assert row["campaign_code_match"] is True
    assert row["commission_toman"] is None
    assert row["commission_status"] == "unknown"
    assert row["price_toman"] == 250000
    assert "full_url_title" not in row
    assert "url_title" not in row


def test_discovery_queries_include_broad_categories_and_are_unique():
    categories = [category for category, _ in SEARCH_TERMS]
    assert len(categories) == len(set(categories))
    assert {"footwear", "apparel", "electronics", "home_kitchen",
            "health_beauty", "tools"} <= set(categories)
