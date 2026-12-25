from __future__ import annotations

import json

import pytest

from dayan_engine.destinations import aparat_shorts_upload as shorts


class _Response:
    def __init__(self, payload, status_code=200, headers=None):
        self.payload = payload
        self.status_code = status_code
        self.headers = headers or {}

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

    def get(self, url, *, headers=None, timeout=None):
        self.calls.append(("GET", url, timeout, headers))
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


def test_authenticated_account_guard_checks_exact_expected_username():
    session = _Session(gets=[_Response({
        "data": {
            "username": "OfferChin",
            "videos": [{"user": {"username": "OfferChin"}}],
        }
    })])

    assert shorts.verify_authenticated_aparat_username(
        "AuthV1=opaque", "OfferChin", session=session
    ) == "OfferChin"
    assert session.calls[0][3]["Origin"] == "https://www.aparat.com"
    assert session.calls[0][3]["Referer"] == "https://www.aparat.com/uploadvideo"


def test_authenticated_account_guard_rejects_wrong_destination():
    session = _Session(gets=[_Response({"data": {"username": "OtherChannel"}})])
    with pytest.raises(shorts.AparatShortsUploadError, match="does not match"):
        shorts.verify_authenticated_aparat_username(
            "AuthV1=opaque", "OfferChin", session=session
        )


def test_probe_media_rejects_missing_file(tmp_path):
    with pytest.raises(shorts.AparatShortsUploadError, match="missing or empty"):
        shorts.probe_media(tmp_path / "missing.mp4")



def test_user_bearer_token_rejects_missing_or_non_jwt_cookie():
    with pytest.raises(shorts.AparatShortsUploadError, match="valid account token"):
        shorts._user_bearer_token("AuthV1=not-a-jwt")



class _UploadSession(_Session):
    def __init__(self, gets=(), posts=()):
        super().__init__(gets=gets, posts=posts)
        self.last_post = None

    def post(self, url, *, json=None, headers=None, timeout=None, files=None, allow_redirects=None):
        captured_files = {}
        for key, value in (files or {}).items():
            filename, stream, mime = value
            captured_files[key] = (filename, stream.read(), mime)
        self.last_post = {
            "url": url,
            "json": json,
            "headers": dict(headers or {}),
            "files": captured_files,
            "allow_redirects": allow_redirects,
        }
        return self.posts.pop(0)


def test_validate_media_against_aparat_constraints(monkeypatch, tmp_path):
    media = tmp_path / "short.mp4"
    media.write_bytes(b"sample")
    criteria = shorts.ShortsUploadCriteria(
        can_upload=True,
        video_upload_url="https://shorts.aparat.com/upload/files",
        chunk_size=2_097_152,
        max_video_size=300_000_000,
        duration_range=(3.0, 300.0),
        width_range=(480, 1080),
        height_range=(480, 1920),
        fps_maximum=30.0,
        aspect_ratios=("9:16", "1:1", "3:4"),
        cover_size_range=(1024, 10_000_000),
    )
    monkeypatch.setattr(shorts, "probe_media", lambda _path, **_kwargs: {
        "format": {"duration": "9.4"},
        "streams": [{
            "codec_type": "video",
            "width": 1080,
            "height": 1920,
            "avg_frame_rate": "30/1",
        }],
    })
    result = shorts.validate_media_against_criteria(media, criteria)
    assert result["duration_seconds"] == 9.4
    assert result["width"] == 1080
    assert result["height"] == 1920
    assert result["fps"] == 30.0


def test_validate_media_rejects_bad_aspect_ratio(monkeypatch, tmp_path):
    media = tmp_path / "short.mp4"
    media.write_bytes(b"sample")
    criteria = shorts.ShortsUploadCriteria(
        can_upload=True,
        video_upload_url="https://shorts.aparat.com/upload/files",
        chunk_size=2_097_152,
        max_video_size=300_000_000,
        duration_range=(3.0, 300.0),
        width_range=(480, 1080),
        height_range=(480, 1920),
        fps_maximum=30.0,
        aspect_ratios=("9:16",),
        cover_size_range=(1024, 10_000_000),
    )
    monkeypatch.setattr(shorts, "probe_media", lambda _path, **_kwargs: {
        "format": {"duration": "9.4"},
        "streams": [{
            "codec_type": "video",
            "width": 1080,
            "height": 1080,
            "avg_frame_rate": "30/1",
        }],
    })
    with pytest.raises(shorts.AparatShortsUploadError, match="aspect ratio"):
        shorts.validate_media_against_criteria(media, criteria)


def test_upload_short_cover_uses_expected_multipart_field_and_returns_id(tmp_path):
    cover = tmp_path / "cover.jpg"
    cover.write_bytes(b"x" * 2048)
    criteria = shorts.ShortsUploadCriteria(
        can_upload=True,
        video_upload_url="https://shorts.aparat.com/upload/files",
        chunk_size=2_097_152,
        max_video_size=300_000_000,
        duration_range=(3.0, 300.0),
        width_range=(480, 1080),
        height_range=(480, 1920),
        fps_maximum=30.0,
        aspect_ratios=("9:16",),
        cover_size_range=(1024, 10_000_000),
    )
    session = _UploadSession(posts=[_Response({"status": "ok", "data": {"id": 654321}})])
    token = "account.session.token"

    result = shorts.upload_short_cover(
        cover, criteria, f"AuthV1={token}", session=session
    )

    assert result == 654321
    assert session.last_post["url"] == f"{shorts.SHORTS_ORIGIN}/api/v1/upload/cover"
    assert session.last_post["headers"]["Authorization"] == f"Bearer {token}"
    assert session.last_post["files"]["cover"] == ("cover.jpg", b"x" * 2048, "image/jpeg")


def test_create_short_post_uses_official_payload_and_everyone_comments():
    token = "account.session.token"
    session = _UploadSession(posts=[_Response({
        "status": "ok",
        "data": {"id": 246810},
    })])

    result = shorts.create_short_post(
        server_file_id=987654,
        cover_id=654321,
        description="آزمون انتشار شورت دایان",
        is_product=True,
        comment_policy="EVERYONE",
        cookie_header=f"AuthV1={token}",
        session=session,
    )

    assert result["data"]["id"] == 246810
    assert session.last_post["url"] == f"{shorts.SHORTS_ORIGIN}/api/v1/posts"
    assert session.last_post["json"] == {
        "comment_policy": "EVERYONE",
        "is_product": True,
        "description": "آزمون انتشار شورت دایان",
        "media_ids": ["987654"],
        "cover_id": "654321",
    }
    assert session.last_post["headers"]["Authorization"] == f"Bearer {token}"
    assert session.last_post["allow_redirects"] is False


def test_create_short_post_rejects_invalid_policy_before_network_call():
    session = _UploadSession()
    with pytest.raises(ValueError, match="comment_policy"):
        shorts.create_short_post(
            server_file_id=987654,
            cover_id=654321,
            description="test",
            comment_policy="ANYONE",
            cookie_header="AuthV1=account.session.token",
            session=session,
        )
    assert session.last_post is None


class _TusSession(_Session):
    def __init__(self, total_size):
        super().__init__()
        self.offset = 0
        self.total_size = total_size
        self.created = 0
        self.patch_calls = []

    def post(self, url, *, data=None, headers=None, timeout=None, allow_redirects=None, json=None):
        self.created += 1
        self.calls.append(("POST", url, headers, timeout, allow_redirects))
        return _Response({}, 201, {"Location": "/upload/files/987654"})

    def head(self, url, *, headers=None, timeout=None, allow_redirects=None):
        self.calls.append(("HEAD", url, headers, timeout, allow_redirects))
        return _Response({}, 200, {"Upload-Offset": str(self.offset)})

    def patch(self, url, *, data=None, headers=None, timeout=None, allow_redirects=None):
        self.patch_calls.append((bytes(data), dict(headers or {})))
        self.offset += len(data)
        self.calls.append(("PATCH", url, headers, timeout, allow_redirects))
        return _Response({}, 204, {"Upload-Offset": str(self.offset)})


def test_tus_location_requires_same_host_path_and_numeric_media_id():
    url, media_id = shorts._tus_location(
        "https://shorts.aparat.com/upload/files",
        "/upload/files/123456+opaque",
    )
    assert url == "https://shorts.aparat.com/upload/files/123456+opaque"
    assert media_id == 123456

    for location in (
        "https://evil.example/upload/files/123456",
        "http://shorts.aparat.com/upload/files/123456",
        "/upload/files/not-a-number",
        "/upload/other/123456",
    ):
        with pytest.raises(shorts.AparatShortsUploadError):
            shorts._tus_location("https://shorts.aparat.com/upload/files", location)


def test_tus_upload_uses_metadata_chunks_and_reconciles_final_offset(tmp_path):
    media = tmp_path / "short.mp4"
    source = b"abcdefghij"
    media.write_bytes(source)
    criteria = shorts.ShortsUploadCriteria(
        can_upload=True,
        video_upload_url="https://shorts.aparat.com/upload/files",
        chunk_size=4,
        max_video_size=1_000,
        duration_range=(3.0, 300.0),
        width_range=(480, 1080),
        height_range=(480, 1920),
        fps_maximum=30.0,
        aspect_ratios=("9:16",),
        cover_size_range=(1024, 10_000_000),
    )
    session = _TusSession(len(source))
    token = "account.session.token"

    result = shorts.upload_video_tus(
        media, criteria, f"AuthV1={token}", session=session
    )

    assert result.server_file_id == 987654
    assert result.bytes_uploaded == len(source)
    assert result.sha256 == __import__("hashlib").sha256(source).hexdigest()
    assert session.created == 1
    assert [chunk for chunk, _headers in session.patch_calls] == [b"abcd", b"efgh", b"ij"]
    create = next(call for call in session.calls if call[0] == "POST")
    create_headers = create[2]
    import base64
    assert create_headers["Tus-Resumable"] == "1.0.0"
    assert create_headers["Upload-Length"] == str(len(source))
    assert create_headers["Upload-Metadata"] == (
        "filename " + base64.b64encode(b"short.mp4").decode("ascii")
    )
    assert create_headers["Authorization"] == f"Bearer {token}"
    assert all(
        headers["Content-Type"] == "application/offset+octet-stream"
        and headers["Tus-Resumable"] == "1.0.0"
        for _chunk, headers in session.patch_calls
    )


def test_tus_upload_rejects_file_over_maximum_without_creating_upload(tmp_path):
    media = tmp_path / "short.mp4"
    media.write_bytes(b"012345")
    criteria = shorts.ShortsUploadCriteria(
        can_upload=True,
        video_upload_url="https://shorts.aparat.com/upload/files",
        chunk_size=4,
        max_video_size=5,
        duration_range=(3.0, 300.0),
        width_range=(480, 1080),
        height_range=(480, 1920),
        fps_maximum=30.0,
        aspect_ratios=("9:16",),
        cover_size_range=(1024, 10_000_000),
    )
    session = _TusSession(6)

    with pytest.raises(shorts.AparatShortsUploadError, match="maximum size"):
        shorts.upload_video_tus(media, criteria, "AuthV1=account.session.token", session=session)
    assert session.created == 0


def test_create_short_post_exposes_only_sanitized_http_rejection_details():
    token = "account.session.token"
    session = _UploadSession(posts=[_Response(
        {
            "status": "error",
            "message": "sensitive server message",
            "errors": {
                "media_ids": ["The media_ids field is required."],
                "access_token": ["secret-token-value"],
            },
        },
        status_code=422,
    )])
    with pytest.raises(shorts.AparatShortsUploadError) as caught:
        shorts.create_short_post(
            server_file_id=987654,
            cover_id=654321,
            description="آزمون",
            cookie_header=f"AuthV1={token}",
            session=session,
        )
    error = caught.value
    assert error.code == "shorts_http_422"
    assert error.http_status == 422
    assert error.submission_started is False
    assert error.diagnostics["errors"]["media_ids"] == ["The media_ids field is required."]
    assert error.diagnostics["errors"]["access_token"] == "[redacted]"
    assert "sensitive server message" not in str(error)


def test_create_short_post_exposes_api_rejection_without_raw_message():
    token = "account.session.token"
    session = _UploadSession(posts=[_Response(
        {"status": "error", "message": "secret message"},
        status_code=200,
    )])
    with pytest.raises(shorts.AparatShortsUploadError) as caught:
        shorts.create_short_post(
            server_file_id=987654,
            cover_id=654321,
            description="آزمون",
            cookie_header=f"AuthV1={token}",
            session=session,
        )
    error = caught.value
    assert error.code == "shorts_api_rejected_error"
    assert error.http_status == 200
    assert error.api_status == "error"
    assert error.submission_started is False
    assert "secret message" not in str(error)


def test_create_short_post_marks_5xx_as_ambiguous():
    token = "account.session.token"
    session = _UploadSession(posts=[_Response({}, status_code=503)])
    with pytest.raises(shorts.AparatShortsUploadError) as caught:
        shorts.create_short_post(
            server_file_id=987654,
            cover_id=654321,
            description="آزمون",
            cookie_header=f"AuthV1={token}",
            session=session,
        )
    assert caught.value.code == "shorts_http_503"
    assert caught.value.submission_started is True
