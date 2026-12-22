from __future__ import annotations

import asyncio
import sys
from types import SimpleNamespace

import pytest

from dayan_engine.destinations.rubino import RubinoDeliveryError, _upload_rubino_asset


class FakeSessionInfo:
    def __init__(self, upload_url):
        self.values = {
            "upload_url": upload_url,
            "file_id": "temporary-file-id",
            "hash_file_request": "temporary-upload-token",
        }

    def find_keys(self, key):
        return self.values.get(key, "")


def install_fake_aiohttp(monkeypatch, *, status=200):
    calls = []

    class FakeResponse:
        def __init__(self):
            self.status = status

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def read(self):
            return b"provider-response"

        async def json(self, content_type=None):
            return {"data": {"hash_file_receive": "temporary-receipt"}}

    class FakeClientSession:
        def __init__(self, connector=None, timeout=None):
            pass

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
            return FakeResponse()

    fake = SimpleNamespace(
        ClientError=Exception,
        ClientTimeout=lambda **kwargs: kwargs,
        TCPConnector=lambda **kwargs: kwargs,
        ClientSession=FakeClientSession,
    )
    monkeypatch.setitem(sys.modules, "aiohttp", fake)
    return calls


def make_rubino(upload_url):
    class FakeRubino:
        auth = "local-auth"

        async def request_send_file(self, *args):
            return FakeSessionInfo(upload_url)

    return FakeRubino()


def test_rubino_asset_upload_requires_allowlisted_scs_host(tmp_path, monkeypatch):
    calls = install_fake_aiohttp(monkeypatch)
    path = tmp_path / "asset.mp4"
    path.write_bytes(b"test-bytes")

    with pytest.raises(RubinoDeliveryError) as exc:
        asyncio.run(_upload_rubino_asset(
            make_rubino("https://evil.example/signed"),
            path,
            file_type="Video",
            mime="mp4",
            profile_id="owned-profile",
            asset_name="video",
        ))

    assert exc.value.code == "rubino_video_upload_session_invalid"
    assert calls == []


def test_rubino_asset_upload_blocks_redirects_and_accepts_receipt(tmp_path, monkeypatch):
    calls = install_fake_aiohttp(monkeypatch)
    path = tmp_path / "asset.mp4"
    path.write_bytes(b"test-bytes")

    result = asyncio.run(_upload_rubino_asset(
        make_rubino("https://scs460.iranlms.ir/signed"),
        path,
        file_type="Video",
        mime="mp4",
        profile_id="owned-profile",
        asset_name="video",
    ))

    assert result == {
        "file_id": "temporary-file-id",
        "hash_file_receive": "temporary-receipt",
    }
    assert len(calls) == 1
    assert calls[0]["allow_redirects"] is False
    assert calls[0]["headers"]["part-number"] == "1"
    assert calls[0]["headers"]["total-part"] == "1"


def test_rubino_asset_upload_does_not_follow_redirect_response(tmp_path, monkeypatch):
    calls = install_fake_aiohttp(monkeypatch, status=302)
    path = tmp_path / "asset.mp4"
    path.write_bytes(b"test-bytes")

    with pytest.raises(RubinoDeliveryError) as exc:
        asyncio.run(_upload_rubino_asset(
            make_rubino("https://scs460.iranlms.ir/signed"),
            path,
            file_type="Video",
            mime="mp4",
            profile_id="owned-profile",
            asset_name="video",
        ))

    assert exc.value.code == "rubino_asset_upload_http_302"
    assert len(calls) == 1
    assert calls[0]["allow_redirects"] is False


def test_rubino_asset_upload_rejects_nonstandard_port(tmp_path, monkeypatch):
    calls = install_fake_aiohttp(monkeypatch)
    path = tmp_path / "asset.mp4"
    path.write_bytes(b"test-bytes")

    with pytest.raises(RubinoDeliveryError) as exc:
        asyncio.run(_upload_rubino_asset(
            make_rubino("https://scs460.iranlms.ir:8443/signed"),
            path,
            file_type="Video",
            mime="mp4",
            profile_id="owned-profile",
            asset_name="video",
        ))

    assert exc.value.code == "rubino_video_upload_session_invalid"
    assert calls == []
