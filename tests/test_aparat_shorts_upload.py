from __future__ import annotations

import json

import pytest

from dayan_engine.destinations import aparat_shorts_upload as shorts


class _Response:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        return self.payload


class _Session:
    def __init__(self, gets=(), posts=()):
        self.headers = {}
        self.gets = list(gets)
        self.posts = list(posts)
        self.calls = []

    def get(self, url, *, timeout=None):
        self.calls.append(("GET", url, timeout))
        return self.gets.pop(0)

    def post(self, url, *, json=None, headers=None, timeout=None):
        self.calls.append(("POST", url, json, headers, timeout))
        return self.posts.pop(0)


def _criteria(*, upload_url="https://shorts.aparat.com/upload/files", can_upload=True):
    return _Response({
        "status": "ok",
        "data": {
            "permissions": {"can_upload": can_upload},
            "general_configuration": {
                "video_upload_url": upload_url,
                "video_chunk_size": 2_097_152,
                "video_size_maximum": 300_000_000,
                "video_duration_range": [3, 300],
                "video_width_range": [480, 1080],
                "video_height_range": [480, 1920],
                "video_fps_maximum": 30,
                "video_aspect_ratios": ["9:16", "1:1", "3:4"],
                "cover_size_range": [1024, 10_000_000],
            },
        },
    })


def test_read_upload_criteria_parses_limits_and_checks_https_upload_host():
    session = _Session(gets=[_criteria()])

    result = shorts.read_upload_criteria("AuthV1=opaque", session=session)

    assert result.can_upload is True
    assert result.video_upload_url == "https://shorts.aparat.com/upload/files"
    assert result.chunk_size == 2_097_152
    assert result.max_video_size == 300_000_000
    assert result.duration_range == (3.0, 300.0)
    assert result.aspect_ratios == ("9:16", "1:1", "3:4")
    assert result.cover_size_range == (1024, 10_000_000)
    assert "Cookie" in session.headers


@pytest.mark.parametrize(
    "upload_url",
    [
        "http://shorts.aparat.com/upload/files",
        "https://evil.example/upload/files",
        "https://shorts.aparat.com/upload/files?token=secret",
        "https://shorts.aparat.com/other/path",
    ],
)
def test_read_upload_criteria_rejects_untrusted_or_signed_upload_urls(upload_url):
    session = _Session(gets=[_criteria(upload_url=upload_url)])
    with pytest.raises(shorts.AparatShortsUploadError, match="untrusted upload URL"):
        shorts.read_upload_criteria("AuthV1=opaque", session=session)


def test_get_shorts_access_token_reads_token_without_exposing_it():
    token = "test-access-token"
    session = _Session(gets=[_Response({
        "status": "ok",
        "data": {"smarties": {"token": {"access_token": token}}},
    })])

    assert shorts.get_shorts_access_token("AuthV1=opaque", session=session) == token
    assert session.calls[0][1] == shorts.CONFIGS_URL


def test_request_conversion_uses_exact_app_json_field_and_bearer_header(monkeypatch, tmp_path):
    media = tmp_path / "short.mp4"
    media.write_bytes(b"sample")
    token = "account.session.token"
    session = _Session(
        gets=[_criteria()],
        posts=[_Response({
            "status": "ok",
            "data": {"ffmpeg_params": ["-i", "input.mp4", "-c:v", "libx264"]},
        })],
    )
    ffprobe_data = {
        "format": {"duration": "9.5"},
        "streams": [{"codec_type": "video", "width": 1080, "height": 1920}],
    }
    monkeypatch.setattr(shorts, "probe_media", lambda _path: ffprobe_data)

    params = shorts.request_conversion_plan(media, f"AuthV1={token}", session=session)

    assert params == ["-i", "input.mp4", "-c:v", "libx264"]
    assert session.calls[0][0] == "GET"
    method, url, body, headers, _timeout = session.calls[1]
    assert method == "POST"
    assert url == shorts.CONVERT_COMMAND_URL
    assert set(body) == {"ffprobe_result"}
    assert isinstance(body["ffprobe_result"], str)
    assert json.loads(body["ffprobe_result"]) == ffprobe_data
    assert headers["Authorization"] == f"Bearer {token}"
    assert "Cookie" not in headers
    assert session.headers["Cookie"] == f"AuthV1={token}"


def test_probe_media_rejects_missing_file(tmp_path):
    with pytest.raises(shorts.AparatShortsUploadError, match="missing or empty"):
        shorts.probe_media(tmp_path / "missing.mp4")



def test_user_bearer_token_rejects_missing_or_non_jwt_cookie():
    with pytest.raises(shorts.AparatShortsUploadError, match="valid account token"):
        shorts._user_bearer_token("AuthV1=not-a-jwt")
