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
