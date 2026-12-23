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


from datetime import datetime, timezone

from dayan_engine.product_scan import scan_product_catalog
from dayan_engine.telegram import TelegramPost


class FakeBannerClient:
    def __init__(self):
        self.banner_calls = []

    def list_shops(self):
        return [{"domain": "shop-a.example"}]

    def search_products(self, *, title, shop_domain):
        if title == "کفش":
            return [{
                "id": 12345,
                "title": "کفش آزمایشی",
                "brandTitle": "نمونه",
                "categoryTitle": "پوشاک",
                "priceToman": "250000",
                "discountPriceToman": "200000",
                "discountPercent": 20,
            }]
        return []

    def get_advertise_configs(self):
        return [{
            "advertiseArea": {"value": "1"},
            "advertiseKinds": [{"value": "2"}],
        }]

    def get_banners(self, *, advertise_area, advertise_kind, shop_domain, product_ids):
        self.banner_calls.append((advertise_area, advertise_kind, shop_domain, product_ids))
        return [{
            "productId": "12345",
            "fastCartShortUrlAddress": "https://go.example/abc123",
        }]


def test_catalog_scan_generates_personal_short_url_only_from_dayan_banner_endpoint():
    client = FakeBannerClient()
    post = TelegramPost(
        channel="Dayan_video",
        post_id="1",
        permalink="https://t.me/Dayan_video/1",
        text="کد محصول 12345",
        posted_at="2026-12-15T10:00:00+00:00",
        views=100,
        media_type="video",
    )
    scan = scan_product_catalog(
        client,
        now=datetime(2026, 12, 16, 0, 0, tzinfo=timezone.utc),
        posts=[post],
        sleep_fn=lambda _seconds: None,
    )

    product = next(item for item in scan["products"] if item["product_id"] == "12345")
    assert product["campaign_code_match"] is True
    assert product["affiliate_short_url"] == "https://go.example/abc123"
    assert product["affiliate_link_status"] == "generated_by_dayan_banner_endpoint"
    assert scan["quality"]["personal_affiliate_links"]["links_generated"] == 1
    assert client.banner_calls == [("1", "2", "shop-a.example", ["12345"])]
    assert product["commission_toman"] is None
    assert product["sales_attribution_status"] == "not_available"


def test_personal_short_url_rejects_non_https_and_credentialed_urls():
    from dayan_engine.product_scan import _safe_https_url

    assert _safe_https_url("http://go.example/abc") is None
    assert _safe_https_url("javascript:alert(1)") is None
    assert _safe_https_url("https://user:pass@go.example/abc") is None
    assert _safe_https_url("https://go.example/abc") == "https://go.example/abc"



def test_catalog_scan_reuses_preloaded_shops_and_banner_configuration():
    class CachedResponseClient(FakeBannerClient):
        def list_shops(self):
            raise AssertionError("shops should be reused from the authenticated diagnostics call")

        def get_advertise_configs(self):
            raise AssertionError("advertise configs should be reused from the authenticated diagnostics call")

    client = CachedResponseClient()
    scan = scan_product_catalog(
        client,
        shops_response=[{"domain": "shop-a.example"}],
        advertise_configs=[{
            "advertiseArea": {"value": "1"},
            "advertiseKinds": [{"value": "2"}],
        }],
        posts=[],
        sleep_fn=lambda _seconds: None,
    )

    assert scan["queries_completed"] == len(SEARCH_TERMS)
    assert scan["quality"]["shop_domains"] == ["shop-a.example"]
    assert scan["quality"]["personal_affiliate_links"]["links_generated"] == 1
    assert scan["products"][0]["affiliate_link_status"] == "generated_by_dayan_banner_endpoint"
    assert client.banner_calls == [("1", "2", "shop-a.example", ["12345"])]


def test_catalog_scan_tries_next_configured_banner_format_when_first_is_empty():
    class MultiFilterBannerClient(FakeBannerClient):
        def get_advertise_configs(self):
            return [
                {
                    "advertiseArea": {"value": "1"},
                    "advertiseKinds": [{"value": "2"}],
                },
                {
                    "advertiseArea": {"value": "3"},
                    "advertiseKinds": [{"value": "4"}],
                },
            ]

        def get_banners(self, *, advertise_area, advertise_kind, shop_domain, product_ids):
            self.banner_calls.append((advertise_area, advertise_kind, shop_domain, product_ids))
            if advertise_area == "1":
                return []
            return [{
                "productId": "12345",
                "fastCartShortUrlAddress": "https://go.example/abc123",
            }]

    client = MultiFilterBannerClient()
    scan = scan_product_catalog(
        client,
        now=datetime(2026, 12, 16, 0, 0, tzinfo=timezone.utc),
        posts=[],
        sleep_fn=lambda _seconds: None,
    )

    product = next(item for item in scan["products"] if item["product_id"] == "12345")
    assert product["affiliate_short_url"] == "https://go.example/abc123"
    assert scan["quality"]["personal_affiliate_links"]["links_generated"] == 1
    assert scan["quality"]["personal_affiliate_links"]["banner_filters_available"] == 2
    assert client.banner_calls == [
        ("1", "2", "shop-a.example", ["12345"]),
        ("3", "4", "shop-a.example", ["12345"]),
    ]


def test_catalog_scan_searches_recent_campaign_codes_directly():
    class CodeSearchClient(FakeBannerClient):
        def __init__(self):
            super().__init__()
            self.search_queries = []

        def search_products(self, *, title, shop_domain):
            self.search_queries.append(title)
            if title == "54321":
                return [{
                    "id": 54321,
                    "title": "محصول کددار",
                    "brandTitle": "نمونه",
                    "categoryTitle": "کمپین",
                }]
            return super().search_products(title=title, shop_domain=shop_domain)

    client = CodeSearchClient()
    post = TelegramPost(
        channel="Dayan_video",
        post_id="99",
        permalink="https://t.me/Dayan_video/99",
        text="برای خرید کد محصول 54321 را وارد کنید",
        posted_at="2026-12-16T08:00:00+00:00",
        views=100,
        media_type="video",
    )
    scan = scan_product_catalog(
        client,
        now=datetime(2026, 12, 16, 9, 0, tzinfo=timezone.utc),
        posts=[post],
        sleep_fn=lambda _seconds: None,
    )

    assert "54321" in client.search_queries
    product = next(item for item in scan["products"] if item["product_id"] == "54321")
    assert product["campaign_code_match"] is True
    assert scan["targeted_codes_considered"] == 1
    assert scan["targeted_code_searches"] == 1
    assert scan["query_count"] == len(SEARCH_TERMS) + 1


def test_banner_error_diagnostics_remove_product_ids_and_preserve_reason():
    from dayan_engine.product_scan import _safe_error_labels

    labels = _safe_error_labels([
        {"title": "محصول 512345 یافت نشد"},
        {"message": "لطفاً با support@example.com تماس بگیرید"},
        {"title": "صفحه https://example.com/product/12345 در دسترس نیست"},
    ])

    assert "محصول [number] یافت نشد" in labels
    assert all("512345" not in label for label in labels)
    assert all("example.com" not in label for label in labels)
    assert all("support@example.com" not in label for label in labels)

def test_campaign_code_search_covers_shops_outside_the_rotating_category_batch():
    from dayan_engine.product_scan import SCAN_INTERVAL_SECONDS

    domains = [
        "shop-a.example",
        "shop-b.example",
        "shop-c.example",
        "shop-d.example",
    ]
    now = datetime(2026, 12, 16, 9, 0, tzinfo=timezone.utc)
    slot_number = int(now.timestamp() // SCAN_INTERVAL_SECONDS)
    selected = set(select_shop_batch(domains, slot_number=slot_number, batch_size=3))
    target_shop = next(domain for domain in domains if domain not in selected)

    class AllShopCodeSearchClient(FakeBannerClient):
        def __init__(self):
            super().__init__()
            self.code_search_shops = []

        def list_shops(self):
            return [{"domain": domain} for domain in domains]

        def search_products(self, *, title, shop_domain):
            if title == "54321":
                self.code_search_shops.append(shop_domain)
                if shop_domain == target_shop:
                    return [{
                        "id": 54321,
                        "title": "محصول کددار",
                        "brandTitle": "نمونه",
                        "categoryTitle": "کمپین",
                    }]
                return []
            return []

        def get_banners(self, *, advertise_area, advertise_kind, shop_domain, product_ids):
            self.banner_calls.append((advertise_area, advertise_kind, shop_domain, product_ids))
            return []

    client = AllShopCodeSearchClient()
    post = TelegramPost(
        channel="Dayan_video",
        post_id="99",
        permalink="https://t.me/Dayan_video/99",
        text="برای خرید کد محصول 54321 را وارد کنید",
        posted_at="2026-12-16T08:00:00+00:00",
        views=100,
        media_type="video",
    )
    scan = scan_product_catalog(
        client,
        now=now,
        posts=[post],
        sleep_fn=lambda _seconds: None,
    )

    assert set(client.code_search_shops) == set(domains)
    assert scan["targeted_codes_considered"] == 1
    assert scan["targeted_shops_scanned"] == len(domains)
    assert scan["targeted_code_searches"] == len(domains)
    assert scan["query_count"] == len(domains) + len(selected) * len(SEARCH_TERMS)
    product = next(item for item in scan["products"] if item["product_id"] == "54321")
    assert product["shop_domain"] == target_shop
    assert product["campaign_code_match"] is True
