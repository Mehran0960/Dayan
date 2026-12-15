import pytest

from dayan_engine.api import DayanAPIError, DayanPartnerClient, PARTNER_API_BASE


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.headers = {}
        self.responses = list(responses)
        self.calls = []
        self.closed = False

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.responses.pop(0)

    def close(self):
        self.closed = True


def test_partner_client_unwraps_the_frontend_response_envelope_once():
    session = FakeSession([FakeResponse(payload={"data": {"items": [1, 2]}})])
    client = DayanPartnerClient("token-value", session=session)
    result = client.list_shops()
    assert result == {"items": [1, 2]}
    assert session.headers["Authorization"] == "Bearer token-value"
    assert session.calls[0][0] == PARTNER_API_BASE + "shops"
    assert session.calls[0][1]["allow_redirects"] is False


def test_product_search_uses_query_parameters():
    session = FakeSession([FakeResponse(payload={"data": []})])
    client = DayanPartnerClient("token", session=session)
    assert client.search_products(title="shoes", shop_domain="example.ir") == []
    assert session.calls[0][1]["params"] == {"title": "shoes", "shopDomain": "example.ir"}


def test_api_rejects_missing_data_envelope():
    session = FakeSession([FakeResponse(payload={"message": "bad"})])
    client = DayanPartnerClient("token", session=session)
    with pytest.raises(DayanAPIError):
        client.get_account()
