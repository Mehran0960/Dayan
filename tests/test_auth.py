import pytest
import requests

from dayan_engine.auth import (
    AUTH_API_BASE,
    SIGN_IN_PATH,
    DayanAuthenticationError,
    authenticate,
)
from dayan_engine.config import DayanCredentials


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class FakeSession:
    def __init__(self, response):
        self.response = response
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.response


def test_authenticate_uses_verified_endpoint_and_json_payload():
    session = FakeSession(FakeResponse(payload={"data": "sample-token"}))
    credentials = DayanCredentials("sample-user", "sample-password")
    token = authenticate(credentials, session=session)

    assert token == "sample-token"
    url, kwargs = session.calls[0]
    assert url == AUTH_API_BASE + SIGN_IN_PATH
    assert kwargs["json"] == {"username": "sample-user", "password": "sample-password"}
    assert kwargs["allow_redirects"] is False


def test_authenticate_rejects_unexpected_token_shape():
    session = FakeSession(FakeResponse(payload={"data": {"token": "nested"}}))
    with pytest.raises(DayanAuthenticationError):
        authenticate(DayanCredentials("u", "p"), session=session)


def test_authenticate_does_not_follow_redirects_or_accept_redirect_status():
    session = FakeSession(FakeResponse(status_code=302, payload={"data": "x"}))
    with pytest.raises(DayanAuthenticationError, match="HTTP 302"):
        authenticate(DayanCredentials("u", "p"), session=session)
    assert session.calls[0][1]["allow_redirects"] is False



def test_authenticate_retries_transient_server_error(monkeypatch):
    class SequenceSession(FakeSession):
        def __init__(self, responses):
            super().__init__(responses[0])
            self.responses = list(responses)

        def post(self, url, **kwargs):
            self.calls.append((url, kwargs))
            response = self.responses.pop(0)
            if isinstance(response, Exception):
                raise response
            return response

    monkeypatch.setattr("dayan_engine.auth.time.sleep", lambda _seconds: None)
    session = SequenceSession([
        FakeResponse(status_code=503, payload={}),
        FakeResponse(payload={"data": "recovered-token"}),
    ])

    token = authenticate(DayanCredentials("u", "p"), session=session)

    assert token == "recovered-token"
    assert len(session.calls) == 2


def test_authenticate_retries_transient_network_error(monkeypatch):
    class SequenceSession(FakeSession):
        def __init__(self, responses):
            super().__init__(responses[0])
            self.responses = list(responses)

        def post(self, url, **kwargs):
            self.calls.append((url, kwargs))
            response = self.responses.pop(0)
            if isinstance(response, Exception):
                raise response
            return response

    monkeypatch.setattr("dayan_engine.auth.time.sleep", lambda _seconds: None)
    session = SequenceSession([
        requests.ConnectionError("temporary network error"),
        FakeResponse(payload={"data": "recovered-token"}),
    ])

    token = authenticate(DayanCredentials("u", "p"), session=session)

    assert token == "recovered-token"
    assert len(session.calls) == 2



def test_authenticate_retries_transient_sign_in_404(monkeypatch):
    class SequenceSession(FakeSession):
        def __init__(self, responses):
            super().__init__(responses[0])
            self.responses = list(responses)

        def post(self, url, **kwargs):
            self.calls.append((url, kwargs))
            response = self.responses.pop(0)
            if isinstance(response, Exception):
                raise response
            return response

    monkeypatch.setattr("dayan_engine.auth.time.sleep", lambda _seconds: None)
    session = SequenceSession([
        FakeResponse(status_code=404, payload={}),
        FakeResponse(status_code=404, payload={}),
        FakeResponse(status_code=404, payload={}),
        FakeResponse(status_code=404, payload={}),
        FakeResponse(status_code=404, payload={}),
        FakeResponse(status_code=404, payload={}),
        FakeResponse(status_code=404, payload={}),
        FakeResponse(payload={"data": "recovered-after-404"}),
    ])

    token = authenticate(DayanCredentials("u", "p"), session=session)

    assert token == "recovered-after-404"
    assert len(session.calls) == 8
