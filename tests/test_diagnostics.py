import pytest

import dayan_engine.diagnostics as diagnostics
from dayan_engine.api import DayanAPIError
from dayan_engine.auth import DayanAuthenticationError
from dayan_engine.config import DayanCredentials


def test_transient_failure_detection():
    assert diagnostics._is_transient_failure("Dayan sign-in request failed.")
    assert diagnostics._is_transient_failure("Dayan API request failed (HTTP 503).")
    assert diagnostics._is_transient_failure("Dayan API request failed (HTTP 429).")
    assert not diagnostics._is_transient_failure(
        "Dayan sign-in was not successful (HTTP 401)."
    )
    assert not diagnostics._is_transient_failure(
        "Dayan API request failed (HTTP 400)."
    )


def test_authentication_retries_transient_transport_failure(monkeypatch):
    calls = {"count": 0}
    monkeypatch.setattr(diagnostics.time, "sleep", lambda _seconds: None)

    def fake_authenticate(_credentials):
        calls["count"] += 1
        if calls["count"] == 1:
            raise DayanAuthenticationError("Dayan sign-in request failed.")
        return "temporary-test-token"

    monkeypatch.setattr(diagnostics, "authenticate", fake_authenticate)
    token = diagnostics._authenticate_with_retries(
        DayanCredentials("sample-user", "sample-password")
    )

    assert token == "temporary-test-token"
    assert calls["count"] == 2


def test_authentication_does_not_retry_invalid_credentials(monkeypatch):
    calls = {"count": 0}
    monkeypatch.setattr(diagnostics.time, "sleep", lambda _seconds: None)

    def fake_authenticate(_credentials):
        calls["count"] += 1
        raise DayanAuthenticationError(
            "Dayan sign-in was not successful (HTTP 401)."
        )

    monkeypatch.setattr(diagnostics, "authenticate", fake_authenticate)
    with pytest.raises(DayanAuthenticationError):
        diagnostics._authenticate_with_retries(
            DayanCredentials("sample-user", "sample-password")
        )

    assert calls["count"] == 1


def test_read_only_api_call_retries_transient_error(monkeypatch):
    calls = {"count": 0}
    monkeypatch.setattr(diagnostics.time, "sleep", lambda _seconds: None)

    def fake_call():
        calls["count"] += 1
        if calls["count"] == 1:
            raise DayanAPIError("Dayan API request failed (HTTP 503).")
        return {"items": [1]}

    value, status, error = diagnostics._safe_call(fake_call)
    assert value == {"items": [1]}
    assert status == "success"
    assert error is None
    assert calls["count"] == 2


def test_read_only_api_call_does_not_retry_client_error(monkeypatch):
    calls = {"count": 0}
    monkeypatch.setattr(diagnostics.time, "sleep", lambda _seconds: None)

    def fake_call():
        calls["count"] += 1
        raise DayanAPIError("Dayan API request failed (HTTP 400).")

    value, status, error = diagnostics._safe_call(fake_call)
    assert value is None
    assert status == "unavailable"
    assert error == "Dayan API request failed (HTTP 400)."
    assert calls["count"] == 1



def test_catalog_scan_storage_uses_oidc_and_hides_product_url_from_summary(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_URL", "https://token.example/request")
    monkeypatch.setenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "runner-request-token")

    class FakeResponse:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload

        def json(self):
            return self._payload

    class FakeSession:
        def __init__(self):
            self.get_calls = []
            self.post_calls = []
            self.closed = False

        def get(self, url, **kwargs):
            self.get_calls.append((url, kwargs))
            return FakeResponse(200, {"value": "short-lived-oidc-token"})

        def post(self, url, **kwargs):
            self.post_calls.append((url, kwargs))
            return FakeResponse(200, {
                "ok": True, "stored": True, "products_stored": 3
            })

        def close(self):
            self.closed = True

    session = FakeSession()
    monkeypatch.setattr(diagnostics.requests, "Session", lambda: session)

    result = diagnostics._store_catalog_scan({
        "scan_id": "catalog:20261216T0300Z",
        "products": [{
            "product_id": "12345",
            "affiliate_short_url": "https://go.example/private",
        }],
    })

    assert result == {"status": "stored", "products_stored": 3}
    assert session.closed is True
    assert session.post_calls[0][0] == diagnostics.CATALOG_LEDGER_URL
    assert session.post_calls[0][1]["json"]["scan"]["products"][0]["affiliate_short_url"] == "https://go.example/private"
    assert session.post_calls[0][1]["headers"]["Authorization"] == "Bearer short-lived-oidc-token"


def test_catalog_scan_storage_skips_safely_without_oidc(monkeypatch):
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_URL", raising=False)
    monkeypatch.delenv("ACTIONS_ID_TOKEN_REQUEST_TOKEN", raising=False)

    assert diagnostics._store_catalog_scan({"scan_id": "catalog:test"}) == {
        "status": "missing_oidc_environment",
        "products_stored": 0,
    }
