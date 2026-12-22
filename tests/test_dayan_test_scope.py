from scripts import dayan_short_pipeline  # adds the publisher scripts directory to sys.path
from dayan_test_publisher.relay import test_only_seen_product_codes, test_only_seen_source_ids


def test_test_only_publisher_keeps_its_duplicate_ledger_separate():
    state = {
        "sent_source_ids": [100],
        "sent_product_codes": ["50001"],
        "test_sent_source_ids": [200],
        "test_sent_product_codes": ["50002"],
        "test_publications": [{
            "source_message_id": 201,
            "product_code": "50003",
            "publication_scope": "test_only",
        }],
    }

    assert test_only_seen_source_ids(state) == {200, 201}
    assert test_only_seen_product_codes(state) == {"50002", "50003"}
    assert 100 not in test_only_seen_source_ids(state)
    assert "50001" not in test_only_seen_product_codes(state)
