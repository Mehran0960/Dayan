from scripts.dayan_private_revenue_sync import (
    _aggregate_numeric_fields,
    _aggregate_products,
    _aggregate_statuses,
    _wallet_transfer_breakdown,
)


def test_aggregate_numeric_fields_excludes_identifiers_and_counts():
    result = _aggregate_numeric_fields([
        {"OrderID": 1234, "TotalAmount": 250000, "CommissionAmount": 25000, "ItemCount": 2},
        {"OrderID": 1235, "TotalAmount": "150,000", "CommissionAmount": "15,000"},
    ])
    assert result["TotalAmount"] == {"sum": 400000, "count": 2}
    assert result["CommissionAmount"] == {"sum": 40000, "count": 2}
    assert "OrderID" not in result
    assert "ItemCount" not in result


def test_aggregate_statuses_counts_only_status_fields():
    result = _aggregate_statuses([
        {"Status": "Delivered", "SubStatus": "Received"},
        {"Status": "Delivered", "SubStatus": "Pending"},
    ])
    assert result == {
        "Status=Delivered": 2,
        "SubStatus=Pending": 1,
        "SubStatus=Received": 1,
    }


def test_aggregate_products_uses_only_product_fields():
    result = _aggregate_products([
        {"OrderId": 999, "Items": [{"ProductId": 17, "Title": "Phone", "TotalPrice": 500000}]},
        {"OrderId": 1000, "Items": [{"ProductId": 17, "Title": "Phone", "TotalPrice": 250000}]},
    ])
    assert result["17"]["count"] == 2
    assert result["17"]["title"] == "Phone"
    assert result["17"]["amount_fields"]["TotalPrice"]["sum"] == 750000


def test_wallet_transfer_breakdown_uses_official_frontend_transfer_types():
    result = _wallet_transfer_breakdown([
        {"TransferType": 2, "Deposit": 120000, "Withdraw": 0, "Status": "Approved"},
        {"TransferType": 7, "Deposit": 0, "Withdraw": 20000, "Status": "Approved"},
        {"TransferType": 100, "Deposit": 0, "Withdraw": 100000, "Status": "Approved"},
    ])
    assert result["2"]["label"] == "final_commission"
    assert result["2"]["deposit_toman"] == 120000
    assert result["7"]["label"] == "returned_order_penalty"
    assert result["100"]["label"] == "withdrawal"
