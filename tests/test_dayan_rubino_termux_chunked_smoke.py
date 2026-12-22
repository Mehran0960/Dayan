from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace

from scripts import dayan_rubino_termux_chunked_smoke as smoke


def install_fake_aiohttp(monkeypatch, *, statuses=(200, 200)):
    calls = []

    class FakeResponse:
        def __init__(self, status):
            self.status = status

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def json(self, content_type=None):
            return {"data": {"hash_file_receive": "temporary-receipt"}}

        async def read(self):
            return b"provider-error"

    class FakeClientSession:
        def __init__(self, connector=None, timeout=None):
            self.connector = connector
            self.timeout = timeout
            self.index = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def post(self, url, *, data, headers, allow_redirects):
            calls.append({
                "url": url,
                "data": data,
                "headers": headers,
                "allow_redirects": allow_redirects,
            })
            status = statuses[min(self.index, len(statuses) - 1)]
            self.index += 1
            return FakeResponse(status)

    fake = SimpleNamespace(
        ClientTimeout=lambda **kwargs: kwargs,
        TCPConnector=lambda **kwargs: kwargs,
        ClientSession=FakeClientSession,
    )
    monkeypatch.setitem(sys.modules, "aiohttp", fake)
    return calls


def test_chunked_smoke_uploads_two_128k_chunks_once_each(monkeypatch):
    calls = install_fake_aiohttp(monkeypatch)

    result = asyncio.run(smoke.upload_two_chunks(
        "https://scs425.iranlms.ir/signed-upload",
        "local-auth",
        "temporary-file-id",
        "temporary-upload-token",
    ))

    assert result == {
        "uploaded": True,
        "http_status": 200,
        "error_type": "",
    }
    assert len(calls) == 2
    assert [len(call["data"]) for call in calls] == [smoke.BLOCK_SIZE, smoke.BLOCK_SIZE]
    assert [call["headers"]["part-number"] for call in calls] == ["1", "2"]
    assert all(call["headers"]["total-part"] == "2" for call in calls)
    assert all(call["allow_redirects"] is False for call in calls)


def test_chunked_smoke_stops_without_retry_after_first_http_failure(monkeypatch):
    calls = install_fake_aiohttp(monkeypatch, statuses=(503, 200))

    result = asyncio.run(smoke.upload_two_chunks(
        "https://scs425.iranlms.ir/signed-upload",
        "local-auth",
        "temporary-file-id",
        "temporary-upload-token",
    ))

    assert result == {
        "uploaded": False,
        "http_status": 503,
        "error_type": "upload_http_error",
    }
    assert len(calls) == 1


def test_chunked_smoke_rejects_untrusted_upload_host(monkeypatch):
    calls = install_fake_aiohttp(monkeypatch)

    result = asyncio.run(smoke.upload_two_chunks(
        "https://evil.example/signed-upload",
        "local-auth",
        "temporary-file-id",
        "temporary-upload-token",
    ))

    assert result["uploaded"] is False
    assert result["error_type"] == "invalid_upload_session"
    assert calls == []


def test_chunked_smoke_payload_is_exactly_two_chunks():
    assert len(smoke.TEST_PAYLOAD) == 2 * 128 * 1024
