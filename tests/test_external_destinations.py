from __future__ import annotations

from pathlib import Path

from dayan_engine.destinations.dispatcher import publish_to_destinations


def _video(tmp_path: Path) -> Path:
    path = tmp_path / "short.mp4"
    path.write_bytes(b"fake-mp4-content")
    return path



def test_filo_unknown_numeric_login_status_is_deferred_to_protected_route_check():
    from dayan_engine.destinations.filo import _explicit_failure_flag

    # Filo may put an application status code (not a boolean) in "s".
    assert _explicit_failure_flag(104410) is False
    assert _explicit_failure_flag("104410") is False
    assert _explicit_failure_flag(False) is True
    assert _explicit_failure_flag(0) is True
    assert _explicit_failure_flag("false") is True
    assert _explicit_failure_flag("rejected") is True
    assert _explicit_failure_flag(True) is False
    assert _explicit_failure_flag(1) is False
    assert _explicit_failure_flag("success") is False


def test_filo_login_rejection_classifier_reads_abbreviated_message_fields_without_leaking_them():
    from dayan_engine.destinations.filo import _classify_filo_login_rejection

    cases = [
        (
            {"s": False, "m": "نام کاربری یا رمز عبور اشتباه است؛ شماره 09123456789"},
            200,
            "credentials_rejected",
        ),
        ({"s": False, "e": "کد تأیید لازم است"}, 200, "otp_required"),
        ({"s": False, "m": "تعداد درخواست بیش از حد مجاز است"}, 200, "rate_limited"),
        ({"s": False, "m": "کپچا الزامی است"}, 200, "captcha_required"),
        ({"s": False, "e": "حساب کاربری مسدود شده است"}, 200, "account_restricted"),
        ({"s": False}, 502, "service_error"),
        ({"s": False}, 200, "api_rejected"),
    ]

    for payload, status, expected in cases:
        diagnostic = _classify_filo_login_rejection(payload, status)
        assert diagnostic["message_category"] == expected
        assert "message" not in diagnostic
        assert "09123456789" not in str(diagnostic)

    captcha = _classify_filo_login_rejection(
        {"s": False, "data": {"loginFailCount": 3}}, 200
    )
    assert captcha["message_category"] == "captcha_required"


def test_one_provider_failure_does_not_skip_other_destinations(tmp_path):
    attempted = []
    video = _video(tmp_path)

    def aparat(*args):
        attempted.append("aparat")
        raise RuntimeError("provider unavailable")

    def filo(*args):
        attempted.append("filo")
        return {
            "status": "published",
            "public_url": "https://ifilo.net/v/dayan-test",
            "visibility": "public",
        }

    def youtube(*args):
        attempted.append("youtube")
        return {
            "video_id": "dayan-test",
            "url": "https://www.youtube.com/shorts/dayan-test",
        }

    results = publish_to_destinations(
        video,
        "عنوان محصول",
        "متن کپشن",
        adapters={
            "aparat": {"available": True, "publish": aparat},
            "filo": {"available": True, "publish": filo},
            "youtube": {"available": True, "publish": youtube},
        },
    )

    assert set(attempted) == {"aparat", "filo", "youtube"}
    assert results["aparat"]["status"] == "retry"
    assert results["filo"]["status"] == "published"
    assert results["youtube"]["status"] == "uploaded"


def test_unavailable_credentials_are_pending_not_a_pipeline_failure(tmp_path):
    results = publish_to_destinations(_video(tmp_path), "عنوان", "توضیح", env={})

    assert set(results) == {"aparat", "filo", "youtube", "telegram", "bale", "rubika", "eitaa", "rubino"}
    assert all(item["status"] == "pending_credentials" for item in results.values())


def test_ambiguous_filo_submission_is_not_automatically_retried(tmp_path):
    attempted = []

    class SubmissionOutcomeUnknown(RuntimeError):
        submission_started = True

    def filo(*args):
        attempted.append("filo")
        raise SubmissionOutcomeUnknown("response lost after submit")

    def youtube(*args):
        attempted.append("youtube")
        return {"video_id": "yt-1", "url": "https://www.youtube.com/shorts/yt-1"}

    results = publish_to_destinations(
        _video(tmp_path),
        "عنوان",
        "توضیح",
        adapters={
            "aparat": {"available": False},
            "filo": {"available": True, "publish": filo},
            "youtube": {"available": True, "publish": youtube},
        },
    )

    assert set(attempted) == {"filo", "youtube"}
    assert results["filo"]["status"] == "upload_result_unknown"
    assert results["youtube"]["status"] == "uploaded"


def test_callback_failure_does_not_block_sibling_uploads(tmp_path):
    attempted = []

    def upload(name):
        def _send(*args):
            attempted.append(name)
            return {"video_id": "yt-1", "url": "https://example.test/" + name,
                    "public_url": "https://example.test/" + name,
                    "visibility": "public", "status": "published"}
        return _send

    def callback(destination, outcome):
        if destination == "aparat":
            raise RuntimeError("state store unavailable")

    publish_to_destinations(
        _video(tmp_path),
        "عنوان",
        "توضیح",
        adapters={
            name: {"available": True, "publish": upload(name)}
            for name in ("aparat", "filo", "youtube")
        },
        on_result=callback,
    )

    assert set(attempted) == {"aparat", "filo", "youtube"}


def test_destinations_upload_concurrently_and_state_callbacks_stay_serialized(tmp_path):
    import threading

    start_barrier = threading.Barrier(3)
    attempted = set()
    callback_threads = []
    caller_thread = threading.get_ident()
    lock = threading.Lock()

    def upload(name):
        def _send(*args):
            with lock:
                attempted.add(name)
            # A sequential dispatcher cannot pass this barrier; all three
            # providers must have started before any of them can finish.
            start_barrier.wait(timeout=5)
            return {
                "status": "published",
                "public_url": f"https://ifilo.example/{name}",
                "url": f"https://example.test/{name}",
                "video_id": name,
                "message_id": name,
                "visibility": "public",
            }
        return _send

    def callback(_destination, _outcome):
        callback_threads.append(threading.get_ident())

    results = publish_to_destinations(
        _video(tmp_path),
        "عنوان",
        "کپشن",
        env={"DAYAN_DESTINATION_ALLOWLIST": "filo,youtube,telegram"},
        adapters={
            name: {"available": True, "publish": upload(name)}
            for name in ("filo", "youtube", "telegram")
        },
        on_result=callback,
    )

    assert attempted == {"filo", "youtube", "telegram"}
    assert all(results[name]["status"] in {"published", "uploaded"} for name in attempted)
    assert len(callback_threads) == 3
    assert set(callback_threads) == {caller_thread}


def test_all_provider_adapters_import_without_provider_credentials():
    from dayan_engine.destinations.aparat import upload_aparat_video
    from dayan_engine.destinations.filo import upload_filo_video
    from dayan_engine.destinations.youtube import upload_youtube_video
    from dayan_engine.destinations.rubino import upload_rubino_video
    from dayan_engine.destinations.messengers import (
        upload_bale_video,
        upload_eitaa_video,
        upload_rubika_video,
        upload_telegram_video,
    )

    assert callable(upload_aparat_video)
    assert callable(upload_filo_video)
    assert callable(upload_youtube_video)
    assert callable(upload_telegram_video)
    assert callable(upload_bale_video)
    assert callable(upload_rubika_video)
    assert callable(upload_eitaa_video)
    assert callable(upload_rubino_video)


def test_rubino_video_adapter_uses_encrypted_api_v1_and_returns_post_receipt(tmp_path):
    from dayan_engine.destinations.rubino import upload_rubino_video

    class FakeRubino:
        RUBINO_URLS = [
            "https://rubinog2c0.iranlms.ir/",
            "https://rubinog2c1.iranlms.ir/",
        ]
        instances = []

        def __init__(self, **kwargs):
            assert kwargs["api_version"] == 1
            assert kwargs["as_dict"] is True
            assert kwargs["verify_ssl"] is True
            assert kwargs["max_retries"] == 1
            assert kwargs["auth"] == "auth-test"
            self.RUBINO_URLS = list(type(self).RUBINO_URLS)
            self.rubino_url = ""
            self.calls = []
            type(self).instances.append(self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get_me(self):
            self.calls.append(("get_me",))
            return {"profiles": [
                {"id": "profile-main", "owner_type": "Main"},
                {"id": "profile-offerchin", "owner_type": "Page"},
            ]}

        async def get_profile_id(self, username):
            self.calls.append(("get_profile_id", username))
            assert username == "OfferChin"
            return "profile-offerchin"

        async def get_profile_info(self, profile_id):
            self.calls.append(("get_profile_info", profile_id))
            assert profile_id == "profile-offerchin"
            return {"profile": {"id": profile_id, "name": "OfferChin"}}

        async def upload_file(self, file, *, file_type, mime, my_profile):
            self.calls.append(("upload_file", Path(file).suffix, file_type, mime, my_profile))
            index = sum(1 for call in self.calls if call[0] == "upload_file")
            return {
                "file_id": f"file-{index}",
                "hash_file_receive": f"hash-{index}",
            }

        async def request(self, *, method, input):
            self.calls.append(("request", method, input))
            assert method == "addPost"
            return {"post": {"id": "rubino-post-1"}}

        async def get_post_link(self, profile_id, post_id):
            self.calls.append(("get_post_link", profile_id, post_id))
            return {"share_link": "https://rubika.ir/offerchin/post-1"}

    def fake_probe(_path):
        return 13, 1080, 1920

    def fake_thumbnail(_video, _duration, output):
        output.write_bytes(b"fake-jpeg" * 100)

    result = upload_rubino_video(
        _video(tmp_path),
        "عنوان ویدئو",
        'عنوان\n<a href="https://dayan.example/buy">لینک اختصاصی خرید</a>',
        env={
            "RUBINO_ENABLE_PUBLISHING": "true",
            "RUBINO_AUTH": "auth-test",
            "RUBINO_USERNAME": "@OfferChin",
        },
        client_factory=FakeRubino,
        media_probe=fake_probe,
        thumbnail_factory=fake_thumbnail,
    )

    client = FakeRubino.instances[0]
    assert client.RUBINO_URLS == ["https://rubinog2c0.iranlms.ir/"]
    assert client.rubino_url == "https://rubinog2c0.iranlms.ir/"
    uploads = [call for call in client.calls if call[0] == "upload_file"]
    assert [call[2] for call in uploads] == ["Video", "Picture", "Picture"]
    assert all(call[3] in {"mp4", "jpg"} for call in uploads)
    assert all(call[4] == "profile-offerchin" for call in uploads)

    add_post = next(call[2] for call in client.calls if call[:2] == ("request", "addPost"))
    assert add_post["profile_id"] == "profile-offerchin"
    assert add_post["type"] == "Reels"
    assert add_post["width"] == 1080
    assert add_post["height"] == 1920
    assert add_post["file_list"][0]["file_type"] == "Video"
    assert add_post["file_list"][0]["video_file"]["duration"] == 13
    assert add_post["file_list"][0]["video_file"]["main"]["file_id"] == "file-1"
    assert add_post["caption"] == "عنوان\nلینک اختصاصی خرید\nhttps://dayan.example/buy"
    assert result == {
        "message_id": "rubino-post-1",
        "url": "https://rubika.ir/offerchin/post-1",
        "visibility": "unknown",
        "status": "uploaded_unverified_visibility",
        "submission_started": True,
        "api_version": 1,
        "api_host": "rubinog2c0.iranlms.ir",
        "preflight_attempts": 1,
    }


def test_rubino_asset_upload_uses_api_session_and_preserves_receipt(tmp_path, monkeypatch, capsys):
    import asyncio
    import aiohttp
    from dayan_engine.destinations.rubino import _upload_rubino_asset

    media = tmp_path / "sample.mp4"
    media.write_bytes(b"a" * 140000)
    calls = []

    class SessionInfo:
        def find_keys(self, key):
            return {
                "upload_url": "https://scs460.iranlms.ir/path",
                "file_id": "file-123",
                "hash_file_request": "private-upload-token",
            }.get(key)

    class FakeResponse:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def json(self, content_type=None):
            return {"data": {"hash_file_receive": "receive-hash"}}

    class FakeSession:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        def post(self, url, *, data, headers, allow_redirects):
            assert allow_redirects is False
            calls.append((url, bytes(data), dict(headers)))
            return FakeResponse()

    class FakeConnector:
        def __init__(self, *, ssl):
            assert ssl is True

    monkeypatch.setattr(aiohttp, "ClientSession", FakeSession)
    monkeypatch.setattr(aiohttp, "TCPConnector", FakeConnector)

    class FakeRubino:
        auth = "private-auth"

        async def request_send_file(self, file_name, file_size, file_type, mime, profile_id):
            assert file_name == "sample.mp4"
            assert file_size == 140000
            assert file_type == "Video"
            assert mime == "mp4"
            assert profile_id == "profile-offerchin"
            return SessionInfo()

    result = asyncio.run(
        _upload_rubino_asset(
            FakeRubino(),
            media,
            file_type="Video",
            mime="mp4",
            profile_id="profile-offerchin",
            asset_name="video",
        )
    )

    assert result == {"file_id": "file-123", "hash_file_receive": "receive-hash"}
    assert len(calls) == 2
    assert [len(call[1]) for call in calls] == [131072, 8928]
    assert all(call[0] == "https://scs460.iranlms.ir/path" for call in calls)
    assert calls[0][2]["part-number"] == "1"
    assert calls[1][2]["part-number"] == "2"
    assert calls[0][2]["total-part"] == "2"
    assert calls[0][2]["auth"] == "private-auth"
    assert calls[0][2]["hash-file-request"] == "private-upload-token"
    output = capsys.readouterr().out
    assert "DAYAN_RUBINO_UPLOAD_OK asset=video upload_host=scs460.iranlms.ir" in output
    assert "private-upload-token" not in output
    assert "private-auth" not in output


def test_rubino_asset_upload_reports_http_status_without_retrying_bad_request(tmp_path, monkeypatch, capsys):
    import asyncio
    import aiohttp
    import pytest
    from dayan_engine.destinations.rubino import RubinoDeliveryError, _upload_rubino_asset

    media = tmp_path / "sample.jpg"
    media.write_bytes(b"x" * 1024)

    class SessionInfo:
        def find_keys(self, key):
            return {
                "upload_url": "https://scs460.iranlms.ir/picture",
                "file_id": "file-403",
                "hash_file_request": "secret-token",
            }.get(key)

    class FakeResponse:
        status = 403

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def read(self):
            return b"forbidden secret response"

    class FakeSession:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        def post(self, *_args, **_kwargs):
            assert _kwargs.get("allow_redirects") is False
            return FakeResponse()

    class FakeConnector:
        def __init__(self, *, ssl):
            assert ssl is True

    monkeypatch.setattr(aiohttp, "ClientSession", FakeSession)
    monkeypatch.setattr(aiohttp, "TCPConnector", FakeConnector)

    class FakeRubino:
        auth = "secret-auth"

        async def request_send_file(self, *_args):
            return SessionInfo()

    with pytest.raises(RubinoDeliveryError) as exc:
        asyncio.run(
            _upload_rubino_asset(
                FakeRubino(),
                media,
                file_type="Picture",
                mime="jpg",
                profile_id="profile-offerchin",
                asset_name="cover",
            )
        )

    assert exc.value.code == "rubino_asset_upload_http_403"
    output = capsys.readouterr().out
    assert "DAYAN_RUBINO_UPLOAD_HTTP_ERROR asset=cover upload_host=scs460.iranlms.ir status=403" in output
    assert "forbidden secret response" not in output
    assert "secret-token" not in output
    assert "secret-auth" not in output


def test_rubino_asset_upload_connection_error_falls_back_before_add_post(tmp_path):
    from dayan_engine.destinations.rubino import upload_rubino_video

    class FakeRubino:
        RUBINO_URLS = [
            "https://rubinog2c0.iranlms.ir/",
            "https://rubinog2c1.iranlms.ir/",
        ]
        instances = []
        add_post_calls = 0

        def __init__(self, **_kwargs):
            self.RUBINO_URLS = list(type(self).RUBINO_URLS)
            self.rubino_url = ""
            self.upload_calls = 0
            type(self).instances.append(self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get_me(self):
            return {"profiles": [
                {"id": "profile-main", "owner_type": "Main"},
                {"id": "profile-offerchin", "owner_type": "Page"},
            ]}

        async def get_profile_id(self, _username):
            return "profile-offerchin"

        async def get_profile_info(self, _profile_id):
            return {}

        async def upload_file(self, _file, *, file_type, mime, my_profile):
            self.upload_calls += 1
            if self.rubino_url.endswith("rubinog2c0.iranlms.ir/"):
                raise ConnectionError("Failed to connect to upload server.")
            return {
                "file_id": f"{self.rubino_url}-file-{self.upload_calls}",
                "hash_file_receive": f"hash-{self.upload_calls}",
            }

        async def request(self, *, method, input):
            assert method == "addPost"
            type(self).add_post_calls += 1
            return {"post": {"id": "rubino-post-after-asset-retry"}}

        async def get_post_link(self, _profile_id, _post_id):
            return {"share_link": "https://rubika.ir/offerchin/post-after-asset-retry"}

    FakeRubino.instances.clear()
    FakeRubino.add_post_calls = 0
    result = upload_rubino_video(
        _video(tmp_path),
        "عنوان",
        "کپشن",
        env={
            "RUBINO_ENABLE_PUBLISHING": "true",
            "RUBINO_AUTH": "auth-test",
            "RUBINO_USERNAME": "OfferChin",
        },
        client_factory=FakeRubino,
        media_probe=lambda _path: (15, 1080, 1920),
        thumbnail_factory=lambda _video, _duration, output: output.write_bytes(b"x" * 1000),
    )

    assert len(FakeRubino.instances) == 2
    assert FakeRubino.instances[0].upload_calls == 1
    assert FakeRubino.instances[1].upload_calls == 3
    assert FakeRubino.add_post_calls == 1
    assert result["status"] == "uploaded_unverified_visibility"
    assert result["message_id"] == "rubino-post-after-asset-retry"
    assert result["api_host"] == "rubinog2c1.iranlms.ir"
    assert result["preflight_attempts"] == 2
    assert result["submission_started"] is True


def test_rubino_ambiguous_add_post_is_not_retried_on_another_host(tmp_path):
    import pytest
    from dayan_engine.destinations.rubino import RubinoDeliveryError, upload_rubino_video

    class FakeRubino:
        RUBINO_URLS = [
            "https://rubinog2c0.iranlms.ir/",
            "https://rubinog2c1.iranlms.ir/",
        ]
        instances = []

        def __init__(self, **_kwargs):
            self.RUBINO_URLS = list(type(self).RUBINO_URLS)
            self.rubino_url = ""
            self.add_post_calls = 0
            type(self).instances.append(self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def get_me(self):
            return {"profiles": [
                {"id": "profile-main", "owner_type": "Main"},
                {"id": "profile-offerchin", "owner_type": "Page"},
            ]}

        async def get_profile_id(self, _username):
            return "profile-offerchin"

        async def get_profile_info(self, _profile_id):
            return {}

        async def upload_file(self, _file, *, file_type, mime, my_profile):
            index = 1 if file_type == "Video" else 2
            return {"file_id": f"file-{index}", "hash_file_receive": f"hash-{index}"}

        async def request(self, *, method, input):
            assert method == "addPost"
            self.add_post_calls += 1
            raise TimeoutError("response lost after server accepted request")

    with pytest.raises(RubinoDeliveryError) as exc:
        upload_rubino_video(
            _video(tmp_path),
            "عنوان",
            "کپشن",
            env={
                "RUBINO_ENABLE_PUBLISHING": "true",
                "RUBINO_AUTH": "auth-test",
                "RUBINO_USERNAME": "OfferChin",
            },
            client_factory=FakeRubino,
            media_probe=lambda _path: (12, 1080, 1920),
            thumbnail_factory=lambda _video, _duration, output: output.write_bytes(b"x" * 1000),
        )

    assert exc.value.submission_started is True
    assert exc.value.code == "rubino_add_post_TimeoutError"
    assert len(FakeRubino.instances) == 1
    assert FakeRubino.instances[0].add_post_calls == 1


def test_rubino_profile_verification_is_read_only_api_v1():
    from dayan_engine.destinations.rubino import verify_rubino_profile

    calls = []

    class FakeRubino:
        def __init__(self, **kwargs):
            assert kwargs["api_version"] == 1
            assert kwargs["as_dict"] is True
            assert kwargs["verify_ssl"] is True
            assert kwargs["auth"] == "auth-test"

        def __enter__(self):
            calls.append("enter")
            return self

        def __exit__(self, *_args):
            calls.append("exit")

        def get_me(self):
            calls.append("get_me")
            return {
                "profiles": [
                    {"id": "profile-main", "owner_type": "Main", "username": "owner"},
                    {"id": "profile-offerchin", "owner_type": "Page", "username": "OfferChin"},
                ]
            }

        def get_profile_id(self, username):
            calls.append(("get_profile_id", username))
            assert username == "OfferChin"
            return "profile-offerchin"

        def get_profile_info(self, profile_id):
            calls.append(("get_profile_info", profile_id))
            assert profile_id == "profile-offerchin"
            return {"profile": {"id": profile_id, "name": "OfferChin"}}

    result = verify_rubino_profile(
        "auth-test",
        username="@OfferChin",
        client_factory=FakeRubino,
    )

    assert result == {
        "profile_id": "profile-offerchin",
        "profile_verified": True,
        "display_name": "OfferChin",
        "api_version": 1,
        "verification_method": "maxrubika_api_v1",
        "api_host": "",
        "verification_attempts": 1,
    }
    assert calls == [
        "enter",
        "get_me",
        ("get_profile_id", "OfferChin"),
        ("get_profile_info", "profile-offerchin"),
        "exit",
    ]


def test_rubino_profile_verification_rejects_profile_not_owned():
    import pytest
    from dayan_engine.destinations.rubino import RubinoDeliveryError, verify_rubino_profile

    class FakeRubino:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def get_me(self):
            return {"profiles": [{"id": "profile-main", "owner_type": "Main"}]}

        def get_profile_id(self, _username):
            return "profile-someone-elses"

        def get_profile_info(self, _profile_id):
            raise AssertionError("Profile details must not be queried for an unowned profile.")

    with pytest.raises(RubinoDeliveryError) as exc:
        verify_rubino_profile(
            "auth-test",
            username="OfferChin",
            client_factory=FakeRubino,
        )

    assert exc.value.code == "rubino_profile_not_owned_by_authenticated_account"
    assert exc.value.submission_started is False


def test_rubino_profile_id_override_must_match_username():
    import pytest
    from dayan_engine.destinations.rubino import RubinoDeliveryError, verify_rubino_profile

    class FakeRubino:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def get_me(self):
            return {"profiles": [{"id": "profile-offerchin"}]}

        def get_profile_id(self, _username):
            return "profile-other"

    with pytest.raises(RubinoDeliveryError) as exc:
        verify_rubino_profile(
            "auth-test",
            "profile-offerchin",
            username="OfferChin",
            client_factory=FakeRubino,
        )

    assert exc.value.code == "rubino_profile_id_username_mismatch"


def test_rubino_dispatcher_preserves_submission_boundary(tmp_path):
    from dayan_engine.destinations.dispatcher import publish_to_destinations

    def publish(*_args):
        return {
            "message_id": "rubino-post-1",
            "url": "",
            "visibility": "unknown",
            "status": "uploaded_unverified_visibility",
            "submission_started": True,
            "api_version": 1,
            "api_host": "rubinog2c0.iranlms.ir",
        }

    results = publish_to_destinations(
        _video(tmp_path),
        "عنوان",
        "کپشن",
        env={"DAYAN_DESTINATION_ALLOWLIST": "rubino"},
        adapters={"rubino": {"available": True, "publish": publish}},
    )

    assert results["rubino"]["status"] == "uploaded_unverified_visibility"
    assert results["rubino"]["submission_started"] is True
    assert results["rubino"]["api_version"] == 1
    assert results["rubino"]["api_host"] == "rubinog2c0.iranlms.ir"


def test_rubino_dispatcher_marks_ambiguous_public_submission_unknown(tmp_path):
    from dayan_engine.destinations.dispatcher import publish_to_destinations

    class AmbiguousPostError(RuntimeError):
        code = "rubino_add_post_timeout"
        submission_started = True

    def publish(*_args):
        raise AmbiguousPostError("response lost")

    results = publish_to_destinations(
        _video(tmp_path),
        "عنوان",
        "کپشن",
        env={"DAYAN_DESTINATION_ALLOWLIST": "rubino"},
        adapters={"rubino": {"available": True, "publish": publish}},
    )

    assert results["rubino"]["status"] == "upload_result_unknown"
    assert results["rubino"]["submission_started"] is True
    assert results["rubino"]["error_code"] == "rubino_add_post_timeout"


def test_rubino_video_adapter_is_opt_in_and_does_not_send_without_enablement(tmp_path):
    import pytest
    from dayan_engine.destinations.rubino import RubinoDeliveryError, upload_rubino_video

    def forbidden_factory(**_kwargs):
        raise AssertionError("Rubino must not be contacted while disabled.")

    with pytest.raises(RubinoDeliveryError) as exc:
        upload_rubino_video(
            _video(tmp_path),
            "عنوان",
            "کپشن",
            client_factory=forbidden_factory,
            env={
                "RUBINO_AUTH": "auth-test",
                "RUBINO_USERNAME": "OfferChin",
                "RUBINO_ENABLE_PUBLISHING": "false",
            },
        )

    assert exc.value.code == "rubino_publishing_disabled"
    assert exc.value.submission_started is False


def test_telegram_video_adapter_uploads_html_caption_to_offerchin(tmp_path):
    import requests
    from dayan_engine.destinations.messengers import upload_telegram_video

    video = _video(tmp_path)

    class FakeResponse:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"ok": True, "result": {"message_id": 321}}

    class FakeSession:
        def __init__(self):
            self.call = None

        def post(self, url, **kwargs):
            self.call = (url, kwargs)
            return FakeResponse()

    session = FakeSession()
    caption = '<b>عنوان محصول</b>\n<a href="https://shop.example/item?a=1&amp;b=2">لینک اختصاصی خرید</a>'
    result = upload_telegram_video(
        video, "عنوان محصول", caption,
        session=session,
        env={
            "OFFERCHIN_TELEGRAM_BOT_TOKEN": "secret-test-token",
            "OFFERCHIN_TELEGRAM_CHAT_ID": "@OfferChin",
        },
    )

    url, kwargs = session.call
    assert url.endswith("/botsecret-test-token/sendVideo")
    assert kwargs["data"]["chat_id"] == "@OfferChin"
    assert kwargs["data"]["parse_mode"] == "HTML"
    assert kwargs["data"]["caption"] == caption
    assert kwargs["files"]["video"][0] == "short.mp4"
    assert result == {
        "message_id": "321",
        "url": "https://t.me/OfferChin/321",
        "visibility": "public",
        "status": "uploaded",
    }


def test_bale_video_adapter_converts_html_purchase_link_to_visible_url(tmp_path):
    from dayan_engine.destinations.messengers import upload_bale_video

    video = _video(tmp_path)

    class FakeResponse:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"ok": True, "result": {"message_id": 654}}

    class FakeSession:
        def __init__(self):
            self.call = None

        def post(self, url, **kwargs):
            self.call = (url, kwargs)
            return FakeResponse()

    session = FakeSession()
    caption = '<b>عنوان محصول</b>\n<a href="https://shop.example/item?a=1&amp;b=2">لینک اختصاصی خرید</a>'
    result = upload_bale_video(
        video, "عنوان محصول", caption,
        session=session,
        env={"BALE_BOT_TOKEN": "bale-test-token", "BALE_CHANNEL_ID": "-10012345"},
    )

    url, kwargs = session.call
    assert url.endswith("/botbale-test-token/sendVideo")
    assert kwargs["data"]["chat_id"] == "-10012345"
    assert "<a" not in kwargs["data"]["caption"]
    assert "لینک اختصاصی خرید\nhttps://shop.example/item?a=1&b=2" in kwargs["data"]["caption"]
    assert result == {
        "message_id": "654",
        "url": "",
        "visibility": "public",
        "status": "uploaded",
    }


def test_dispatcher_passes_original_html_caption_to_both_messengers(tmp_path, monkeypatch):
    import sys
    import types

    received = {}

    def telegram(video_path, title, caption, **kwargs):
        received["telegram"] = caption
        return {"message_id": "11", "url": "https://t.me/OfferChin/11",
                "visibility": "public", "status": "uploaded"}

    def bale(video_path, title, caption, **kwargs):
        received["bale"] = caption
        return {"message_id": "22", "url": "",
                "visibility": "public", "status": "uploaded"}

    fake_module = types.ModuleType("dayan_engine.destinations.messengers")
    fake_module.upload_telegram_video = telegram
    fake_module.upload_bale_video = bale
    monkeypatch.setitem(sys.modules, "dayan_engine.destinations.messengers", fake_module)

    original_caption = (
        '<b>🛍 عنوان محصول</b>\n'
        '<a href="https://shop.example/item?id=123">لینک اختصاصی خرید</a>'
    )
    results = publish_to_destinations(
        _video(tmp_path),
        "عنوان محصول",
        "clean description without the link",
        env={
            "OFFERCHIN_TELEGRAM_BOT_TOKEN": "telegram-test",
            "OFFERCHIN_TELEGRAM_CHAT_ID": "@OfferChin",
            "BALE_BOT_TOKEN": "bale-test",
            "BALE_CHANNEL_ID": "-10012345",
        },
        messenger_caption=original_caption,
    )

    assert received == {"telegram": original_caption, "bale": original_caption}
    assert results["telegram"]["message_id"] == "11"
    assert results["bale"]["message_id"] == "22"


def test_telegram_ambiguous_upload_failure_is_not_safe_to_retry(tmp_path):
    import requests
    import pytest
    from dayan_engine.destinations.messengers import (
        MessengerDeliveryError,
        upload_telegram_video,
    )

    class FakeSession:
        def post(self, url, **kwargs):
            raise requests.Timeout("response timed out after upload")

    with pytest.raises(MessengerDeliveryError) as caught:
        upload_telegram_video(
            _video(tmp_path), "عنوان", "کپشن",
            session=FakeSession(),
            env={
                "OFFERCHIN_TELEGRAM_BOT_TOKEN": "secret-test-token",
                "OFFERCHIN_TELEGRAM_CHAT_ID": "@OfferChin",
            },
        )
    assert caught.value.submission_started is True


def test_telegram_and_bale_are_independent_dispatch_destinations(tmp_path):
    attempted = []

    def upload(name):
        def _send(*args):
            attempted.append(name)
            if name == "telegram":
                raise RuntimeError("telegram_unavailable")
            return {"message_id": "9", "status": "uploaded", "visibility": "public"}
        return _send

    results = publish_to_destinations(
        _video(tmp_path), "عنوان", "کپشن",
        adapters={
            name: {"available": True, "publish": upload(name)}
            for name in ("aparat", "filo", "youtube", "telegram", "bale")
        },
    )

    assert set(attempted) == {"aparat", "filo", "youtube", "telegram", "bale"}
    assert results["telegram"]["status"] == "retry"
    assert results["bale"]["status"] == "uploaded"
    assert results["bale"]["message_id"] == "9"


def test_aparat_upload_marks_pre_metadata_http_failure_safe_for_recovery(tmp_path):
    import pytest
    import requests
    from dayan_engine.destinations.aparat import (
        AparatUploadError,
        upload_aparat_video,
    )

    class FakeSession:
        headers = {}

        def get(self, *args, **kwargs):
            response = type("Response", (), {"status_code": 503})()
            raise requests.HTTPError("temporary upload-config failure", response=response)

    with pytest.raises(AparatUploadError) as caught:
        upload_aparat_video(
            _video(tmp_path),
            "عنوان محصول",
            session=FakeSession(),
            env={
                "APARAT_COOKIE_HEADER": "AuthV1=test-cookie",
                "APARAT_VIDEO_PASS": "0",
            },
        )

    assert caught.value.submission_started is False
    assert caught.value.code == "aparat_http_503"


def test_aparat_upload_marks_lost_metadata_response_unsafe_for_recovery(tmp_path, monkeypatch):
    import pytest
    import requests
    from dayan_engine.destinations import aparat

    def fake_impl(*args, _submission_boundary, **kwargs):
        _submission_boundary["started"] = True
        response = type("Response", (), {"status_code": 503})()
        raise requests.HTTPError("metadata response lost", response=response)

    monkeypatch.setattr(aparat, "_upload_aparat_video_impl", fake_impl)
    with pytest.raises(aparat.AparatUploadError) as caught:
        aparat.upload_aparat_video(
            _video(tmp_path),
            "عنوان محصول",
            env={"APARAT_COOKIE_HEADER": "AuthV1=test-cookie"},
        )

    assert caught.value.submission_started is True
    assert caught.value.code == "aparat_http_503"


def test_aparat_lookup_prefers_exact_title_over_a_mismatched_record_id():
    from dayan_engine.destinations.aparat import (
        APARAT_MY_VIDEOS_URL,
        find_uploaded_aparat_video,
    )

    class FakeResponse:
        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    class FakeSession:
        headers = {}

        def get(self, url, **kwargs):
            assert url == APARAT_MY_VIDEOS_URL
            return FakeResponse({
                "included": [
                    {
                        "id": "wrong-record",
                        "attributes": {"title": "ویدئوی نامرتبط", "uid": "wronghash"},
                    },
                    {
                        "id": "correct-record",
                        "attributes": {"title": "هیتر برقی دیواری", "uid": "correcthash"},
                    },
                ]
            })

    found = find_uploaded_aparat_video(
        "هیتر برقی دیواری",
        video_id="wrong-record",
        session=FakeSession(),
        env={"APARAT_COOKIE_HEADER": "AuthV1=test"},
    )

    assert found["found"] is True
    assert found["video_id"] == "correct-record"
    assert found["video_hash"] == "correcthash"
    assert found["url"] == "https://www.aparat.com/v/correcthash"


def test_aparat_public_verification_requires_exact_title_and_completed_visible_record():
    from dayan_engine.destinations.aparat import (
        APARAT_ORIGIN,
        verify_uploaded_aparat_video,
    )

    class FakeResponse:
        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    class FakeSession:
        headers = {}

        def __init__(self, title):
            self.title = title

        def get(self, url, **kwargs):
            assert url == f"{APARAT_ORIGIN}/api/fa/v1/video/video/show/videohash/goodhash"
            return FakeResponse({
                "data": [{
                    "id": "123",
                    "attributes": {
                        "title": self.title,
                        "process": "done",
                        "isHidden": False,
                    },
                }]
            })

    env = {"APARAT_COOKIE_HEADER": "AuthV1=test"}
    assert verify_uploaded_aparat_video(
        "goodhash", "هیتر برقی دیواری", session=FakeSession("هیتر برقی دیواری"), env=env
    )["verified"] is True
    wrong = verify_uploaded_aparat_video(
        "goodhash", "هیتر برقی دیواری", session=FakeSession("ویدئوی نامرتبط"), env=env
    )
    assert wrong["verified"] is False
    assert wrong["reason"] == "title_or_public_processing_check_failed"



def test_aparat_publication_verification_rechecks_processing_without_reuploading():
    from dayan_engine.destinations.aparat import (
        APARAT_ORIGIN,
        verify_uploaded_aparat_video_with_retries,
    )

    class FakeResponse:
        def __init__(self, process, hidden):
            self.process = process
            self.hidden = hidden

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "data": [{
                    "id": "123",
                    "attributes": {
                        "title": "عنوان دقیق ویدئو",
                        "process": self.process,
                        "isHidden": self.hidden,
                    },
                }]
            }

    class FakeSession:
        headers = {}

        def __init__(self):
            self.calls = 0

        def get(self, url, **kwargs):
            assert url == f"{APARAT_ORIGIN}/api/fa/v1/video/video/show/videohash/goodhash"
            self.calls += 1
            if self.calls < 3:
                return FakeResponse("processing", False)
            return FakeResponse("done", False)

    session = FakeSession()
    result = verify_uploaded_aparat_video_with_retries(
        "goodhash",
        "عنوان دقیق ویدئو",
        session=session,
        env={"APARAT_COOKIE_HEADER": "AuthV1=test"},
        max_attempts=4,
        retry_delay_seconds=0,
    )
    assert result["verified"] is True
    assert session.calls == 3

    class HiddenSession(FakeSession):
        def get(self, url, **kwargs):
            self.calls += 1
            return FakeResponse("done", True)

    hidden_session = HiddenSession()
    hidden = verify_uploaded_aparat_video_with_retries(
        "goodhash",
        "عنوان دقیق ویدئو",
        session=hidden_session,
        env={"APARAT_COOKIE_HEADER": "AuthV1=test"},
        max_attempts=4,
        retry_delay_seconds=0,
    )
    assert hidden["verified"] is False
    assert hidden_session.calls == 1


def test_aparat_processing_longer_than_five_checks_can_finish_without_reuploading():
    from dayan_engine.destinations.aparat import (
        APARAT_ORIGIN,
        verify_uploaded_aparat_video_with_retries,
    )

    class FakeResponse:
        def __init__(self, process):
            self.process = process

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "data": [{
                    "id": "456",
                    "attributes": {
                        "title": "عنوان دقیق ویدئو",
                        "process": self.process,
                        "isHidden": False,
                    },
                }]
            }

    class FakeSession:
        headers = {}

        def __init__(self):
            self.calls = 0

        def get(self, url, **kwargs):
            assert url == f"{APARAT_ORIGIN}/api/fa/v1/video/video/show/videohash/goodhash"
            self.calls += 1
            return FakeResponse("done" if self.calls >= 7 else "processing")

    session = FakeSession()
    result = verify_uploaded_aparat_video_with_retries(
        "goodhash",
        "عنوان دقیق ویدئو",
        session=session,
        env={"APARAT_COOKIE_HEADER": "AuthV1=test"},
        max_attempts=8,
        retry_delay_seconds=0,
    )
    assert result["verified"] is True
    assert session.calls == 7


def test_aparat_unverified_visibility_is_not_reported_as_public(tmp_path):
    results = publish_to_destinations(
        _video(tmp_path),
        "عنوان محصول",
        "متن کپشن",
        adapters={
            "aparat": {
                "available": True,
                "publish": lambda *args: {
                    "url": "",
                    "visibility": "unknown",
                    "lookup_error": "aparat_video_not_verified",
                    "video_id": "123",
                    "video_hash": "goodhash",
                    "verification": {
                        "verified": False,
                        "reason": "title_or_public_processing_check_failed",
                        "process": "processing",
                        "is_hidden": False,
                    },
                },
            },
            "filo": {"available": False},
            "youtube": {"available": False},
        },
    )

    assert results["aparat"]["visibility"] == "unknown"
    assert results["aparat"]["status"] == "uploaded_unverified_visibility"
    assert results["aparat"]["video_id"] == "123"
    assert results["aparat"]["video_hash"] == "goodhash"
    assert results["aparat"]["verification"]["process"] == "processing"


def test_aparat_account_lookup_reads_top_level_data_array():
    from dayan_engine.destinations.aparat import find_uploaded_aparat_video

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "data": [{
                    "id": "record-21764",
                    "attributes": {
                        "title": "هیتر برقی دیواری",
                        "uid": "correcthash",
                    },
                }]
            }

    class FakeSession:
        headers = {}

        def get(self, url, **kwargs):
            return FakeResponse()

    found = find_uploaded_aparat_video(
        "هیتر برقی دیواری",
        session=FakeSession(),
        env={"APARAT_COOKIE_HEADER": "AuthV1=test"},
    )

    assert found["found"] is True
    assert found["video_id"] == "record-21764"
    assert found["video_hash"] == "correcthash"


def test_filo_http_status_and_submission_boundary_are_preserved(tmp_path):
    results = publish_to_destinations(
        _video(tmp_path),
        "عنوان محصول",
        "متن کپشن",
        adapters={
            "aparat": {"available": False},
            "filo": {
                "available": True,
                "publish": lambda *args: {
                    "status": "rejected_by_filo",
                    "error_code": "filo_publish_not_accepted",
                    "http_status": 422,
                    "submission_started": True,
                    "public_url": "",
                },
            },
            "youtube": {"available": False},
        },
    )

    assert results["filo"]["status"] == "rejected_by_filo"
    assert results["filo"]["http_status"] == 422
    assert results["filo"]["submission_started"] is True


def test_filo_success_flag_accepts_supported_response_shapes():
    from dayan_engine.destinations.filo import _success_flag

    assert _success_flag(True)
    assert _success_flag("success")
    assert _success_flag("ok")
    assert _success_flag(1)
    assert not _success_flag(False)
    assert not _success_flag("rejected")


def test_aparat_lookup_reads_current_video_dashboard_nested_records():
    from dayan_engine.destinations.aparat import (
        APARAT_MY_VIDEOS_URL,
        find_uploaded_aparat_video,
    )

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "data": [
                    {
                        "id": 1,
                        "uiType": "grid",
                        "title": {"text": "", "caption": None},
                        "total": 40,
                        "videoDashboard": {
                            "data": [
                                {
                                    "id": "record-21764",
                                    "uid": "heateruid",
                                    "title": "هیتر برقی دیواری",
                                    "process": "done",
                                    "isHidden": False,
                                },
                                {
                                    "id": "record-old",
                                    "uid": "olduid",
                                    "title": "محصول دیگر",
                                },
                            ]
                        },
                    }
                ]
            }

    class FakeSession:
        headers = {}

        def get(self, url, **kwargs):
            assert url == APARAT_MY_VIDEOS_URL
            return FakeResponse()

    found = find_uploaded_aparat_video(
        "هیتر برقی دیواری",
        video_id="record-21764",
        session=FakeSession(),
        env={"APARAT_COOKIE_HEADER": "AuthV1=test"},
    )

    assert found["found"] is True
    assert found["video_id"] == "record-21764"
    assert found["video_hash"] == "heateruid"
    assert found["url"] == "https://www.aparat.com/v/heateruid"



def test_all_offerchin_messenger_destinations_are_configured_independently(tmp_path):
    from dayan_engine.destinations.dispatcher import _configured

    assert _configured("rubika", {
        "RUBIKA_BOT_TOKEN": "rubika-token",
        "RUBIKA_CHANNEL_ID": "rubika-channel",
    })
    assert _configured("rubika", {
        "RUBIKA_BOT_TOKEN": "rubika-token",
        "RUBIKA_CHANNEL_USERNAME": "offerchin",
    })
    assert not _configured("rubika", {"RUBIKA_BOT_TOKEN": "rubika-token"})
    assert _configured("eitaa", {
        "EITAA_ENABLE_PUBLISHING": "true",
        "EITAA_BOT_TOKEN": "eitaa-token",
        "EITAA_CHANNEL_ID": "eitaa-channel",
    })
    assert not _configured("eitaa", {
        "EITAA_BOT_TOKEN": "eitaa-token",
        "EITAA_CHANNEL_ID": "eitaa-channel",
    })


def test_rubika_video_resolves_channel_username_before_upload(tmp_path):
    from dayan_engine.destinations.messengers import upload_rubika_video

    class FakeResponse:
        status_code = 200

        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    class FakeSession:
        def __init__(self):
            self.sent_payload = None
            self.calls = []

        def post(self, url, **kwargs):
            self.calls.append((url, kwargs))
            if url.endswith("/getChat"):
                assert kwargs["json"] == {"chat_id": "@offerchin"}
                return FakeResponse({
                    "status": "OK",
                    "data": {
                        "chat": {
                            "chat_id": "rubika-channel-guid",
                            "chat_type": "Channel",
                            "username": "offerchin",
                        }
                    },
                })
            if url.endswith("/requestSendFile"):
                return FakeResponse({
                    "status": "OK",
                    "data": {"upload_url": "https://upload.rubika.example/video"},
                })
            if url == "https://upload.rubika.example/video":
                return FakeResponse({
                    # The upload host returns the file receipt in data; unlike
                    # Bot API endpoints it may omit the top-level status field.
                    "data": {"file_id": "rubika-file-id"},
                })
            if url.endswith("/sendFile"):
                self.sent_payload = kwargs["json"]
                return FakeResponse({
                    "status": "OK",
                    "data": {"message_id": "rubika-message-123"},
                })
            raise AssertionError(f"Unexpected Rubika endpoint: {url}")

    session = FakeSession()
    result = upload_rubika_video(
        _video(tmp_path),
        "عنوان محصول",
        "کپشن ویدئو",
        session=session,
        env={
            "RUBIKA_BOT_TOKEN": "rubika-test-token",
            "RUBIKA_CHANNEL_USERNAME": "offerchin",
            "RUBIKA_CHANNEL_URL": "https://rubika.ir/offerchin",
        },
    )

    assert result["status"] == "uploaded"
    assert result["message_id"] == "rubika-message-123"
    assert session.sent_payload == {
        "chat_id": "rubika-channel-guid",
        "file_id": "rubika-file-id",
        "text": "کپشن ویدئو",
    }





def test_rubika_upload_host_reports_status_when_error_code_is_missing():
    import pytest
    from dayan_engine.destinations.messengers import (
        MessengerDeliveryError,
        _decode_rubika_upload_response,
    )

    class FakeResponse:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"status": "ERROR"}

    with pytest.raises(MessengerDeliveryError) as caught:
        _decode_rubika_upload_response(FakeResponse())

    assert caught.value.code == "rubika_video_upload_status_error"
    assert caught.value.submission_started is False


def test_rubika_retries_upload_host_server_error_before_publication(tmp_path, monkeypatch):
    """Retry a transient server-side upload status before the public send step."""
    import dayan_engine.destinations.messengers as messengers

    delays = []
    monkeypatch.setattr(messengers.time, "sleep", delays.append)

    class FakeResponse:
        status_code = 200
        headers = {}

        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    class FakeSession:
        def __init__(self):
            self.request_calls = 0
            self.upload_calls = 0
            self.send_calls = 0

        def post(self, url, **kwargs):
            if url.endswith("/requestSendFile"):
                self.request_calls += 1
                return FakeResponse({
                    "status": "OK",
                    "data": {"upload_url": "https://upload.rubika.example/video"},
                })
            if url == "https://upload.rubika.example/video":
                self.upload_calls += 1
                if self.upload_calls == 1:
                    return FakeResponse({"status": "SERVER_ERROR"})
                return FakeResponse({
                    "status": "OK",
                    "data": {"file_id": "file-after-retry"},
                })
            if url.endswith("/sendFile"):
                self.send_calls += 1
                return FakeResponse({
                    "status": "OK",
                    "data": {"message_id": "msg-after-retry"},
                })
            raise AssertionError(f"Unexpected Rubika endpoint: {url}")

    session = FakeSession()
    result = messengers.upload_rubika_video(
        _video(tmp_path),
        "عنوان",
        "کپشن",
        session=session,
        env={
            "RUBIKA_BOT_TOKEN": "test-token",
            "RUBIKA_CHANNEL_ID": "channel-guid",
        },
    )

    assert result["status"] == "uploaded"
    assert result["message_id"] == "msg-after-retry"
    assert session.request_calls == 1
    assert session.upload_calls == 2
    assert session.send_calls == 1
    assert delays == [1]


def test_rubika_video_upload_rejects_explicit_upload_host_errors(tmp_path):
    import pytest
    from dayan_engine.destinations.messengers import (
        MessengerDeliveryError,
        upload_rubika_video,
    )

    class FakeResponse:
        status_code = 200

        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    class FakeSession:
        def __init__(self):
            self.send_calls = 0

        def post(self, url, **kwargs):
            if url.endswith("/requestSendFile"):
                return FakeResponse({
                    "status": "OK",
                    "data": {"upload_url": "https://upload.rubika.example/video"},
                })
            if url == "https://upload.rubika.example/video":
                return FakeResponse({
                    "status": "ERROR",
                    "error_code": "UPLOAD_REJECTED",
                })
            if url.endswith("/sendFile"):
                self.send_calls += 1
                return FakeResponse({
                    "status": "OK",
                    "data": {"message_id": "should-not-send"},
                })
            raise AssertionError(f"Unexpected Rubika endpoint: {url}")

    session = FakeSession()
    with pytest.raises(MessengerDeliveryError) as caught:
        upload_rubika_video(
            _video(tmp_path),
            "عنوان",
            "کپشن",
            session=session,
            env={
                "RUBIKA_BOT_TOKEN": "test-token",
                "RUBIKA_CHANNEL_ID": "channel-guid",
            },
        )

    assert caught.value.code == "rubika_video_upload_UPLOAD_REJECTED"
    assert caught.value.submission_started is False
    assert session.send_calls == 0


def test_rubika_username_lookup_failure_is_retryable_before_upload(tmp_path):
    import pytest
    from dayan_engine.destinations.messengers import (
        MessengerDeliveryError,
        upload_rubika_video,
    )

    class FakeResponse:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"status": "ERROR", "error_code": "CHAT_NOT_FOUND"}

    class FakeSession:
        def post(self, url, **kwargs):
            return FakeResponse()

    with pytest.raises(MessengerDeliveryError) as caught:
        upload_rubika_video(
            _video(tmp_path),
            "عنوان",
            "کپشن",
            session=FakeSession(),
            env={
                "RUBIKA_BOT_TOKEN": "rubika-test-token",
                "RUBIKA_CHANNEL_USERNAME": "offerchin",
            },
        )

    assert caught.value.code == "rubika_channel_id_unresolved"
    assert caught.value.submission_started is False


def test_rubika_failure_does_not_block_other_destinations(tmp_path):
    attempted = []
    destination_names = (
        "aparat", "filo", "youtube", "telegram", "bale", "rubika", "eitaa"
    )

    def upload(name):
        def _send(*args):
            attempted.append(name)
            if name == "rubika":
                raise RuntimeError("rubika temporarily unavailable")
            if name == "aparat":
                return {"url": "https://aparat.example/video", "visibility": "public"}
            if name == "filo":
                return {
                    "status": "submitted_pending_approval",
                    "public_url": "https://ifilo.example/video",
                    "visibility": "pending_review",
                }
            if name == "youtube":
                return {
                    "url": "https://youtube.example/shorts/video",
                    "video_id": "youtube-video-id",
                }
            return {
                "message_id": f"{name}-message",
                "url": "",
                "visibility": "public",
                "status": "uploaded",
            }
        return _send

    results = publish_to_destinations(
        _video(tmp_path),
        "عنوان",
        "کپشن",
        adapters={
            name: {"available": True, "publish": upload(name)}
            for name in destination_names
        },
    )

    assert set(attempted) == set(destination_names)
    assert results["rubika"]["status"] == "retry"
    assert results["aparat"]["status"] == "uploaded"
    assert results["filo"]["status"] == "submitted_pending_approval"
    assert results["youtube"]["status"] == "uploaded"
    assert all(
        results[name]["status"] == "uploaded"
        for name in ("telegram", "bale", "eitaa")
    )


def test_destination_allowlist_attempts_only_selected_destination(tmp_path):
    attempted = []

    def upload(name):
        def _send(*args):
            attempted.append(name)
            return {
                "message_id": f"{name}-message",
                "url": "",
                "visibility": "public",
                "status": "uploaded",
            }
        return _send

    results = publish_to_destinations(
        _video(tmp_path),
        "عنوان",
        "کپشن",
        env={"DAYAN_DESTINATION_ALLOWLIST": "rubika"},
        adapters={
            name: {"available": True, "publish": upload(name)}
            for name in ("aparat", "filo", "youtube", "telegram", "bale", "rubika", "eitaa")
        },
    )

    assert attempted == ["rubika"]
    assert list(results) == ["rubika"]
    assert results["rubika"]["status"] == "uploaded"


def test_destination_allowlist_rejects_unknown_destinations(tmp_path):
    import pytest

    with pytest.raises(ValueError, match="unknown destination"):
        publish_to_destinations(
            _video(tmp_path),
            "عنوان",
            "کپشن",
            env={"DAYAN_DESTINATION_ALLOWLIST": "rubika,unknown"},
            adapters={"rubika": {"available": True, "publish": lambda *args: {}}},
        )


def test_rubika_retries_network_failures_before_publication(tmp_path, monkeypatch):
    import requests
    import dayan_engine.destinations.messengers as messengers

    monkeypatch.setattr(messengers.time, "sleep", lambda _seconds: None)

    class FakeResponse:
        status_code = 200

        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    class FakeSession:
        def __init__(self):
            self.request_calls = 0
            self.upload_calls = 0
            self.send_calls = 0

        def post(self, url, **kwargs):
            if url.endswith("/requestSendFile"):
                self.request_calls += 1
                if self.request_calls == 1:
                    raise requests.Timeout("temporary request timeout")
                return FakeResponse({
                    "status": "OK",
                    "data": {"upload_url": "https://upload.rubika.example/video"},
                })
            if url == "https://upload.rubika.example/video":
                self.upload_calls += 1
                if self.upload_calls == 1:
                    raise requests.ConnectionError("temporary upload connection reset")
                return FakeResponse({"status": "OK", "data": {"file_id": "file-1"}})
            if url.endswith("/sendFile"):
                self.send_calls += 1
                return FakeResponse({"status": "OK", "data": {"message_id": "msg-1"}})
            raise AssertionError(f"Unexpected endpoint: {url}")

    session = FakeSession()
    result = messengers.upload_rubika_video(
        _video(tmp_path),
        "عنوان",
        "کپشن",
        session=session,
        env={
            "RUBIKA_BOT_TOKEN": "test-token",
            "RUBIKA_CHANNEL_ID": "channel-guid",
        },
    )

    assert result["status"] == "uploaded"
    assert result["message_id"] == "msg-1"
    assert session.request_calls == 2
    assert session.upload_calls == 2
    assert session.send_calls == 1


def test_rubika_retries_transient_pre_send_http_errors(tmp_path, monkeypatch):
    import dayan_engine.destinations.messengers as messengers

    delays = []
    monkeypatch.setattr(messengers.time, "sleep", delays.append)

    class FakeResponse:
        def __init__(self, status_code, payload):
            self.status_code = status_code
            self.payload = payload
            self.headers = {}

        def raise_for_status(self):
            if self.status_code >= 400:
                import requests
                raise requests.HTTPError("temporary response")

        def json(self):
            return self.payload

    class FakeSession:
        def __init__(self):
            self.request_calls = 0
            self.upload_calls = 0
            self.send_calls = 0

        def post(self, url, **kwargs):
            if url.endswith("/requestSendFile"):
                self.request_calls += 1
                if self.request_calls == 1:
                    return FakeResponse(503, {})
                if self.request_calls == 2:
                    return FakeResponse(429, {})
                return FakeResponse(200, {
                    "status": "OK",
                    "data": {"upload_url": "https://upload.rubika.example/video"},
                })
            if url == "https://upload.rubika.example/video":
                self.upload_calls += 1
                return FakeResponse(200, {
                    "status": "OK",
                    "data": {"file_id": "file-1"},
                })
            if url.endswith("/sendFile"):
                self.send_calls += 1
                return FakeResponse(200, {
                    "status": "OK",
                    "data": {"message_id": "msg-1"},
                })
            raise AssertionError(f"Unexpected endpoint: {url}")

    session = FakeSession()
    result = messengers.upload_rubika_video(
        _video(tmp_path),
        "عنوان",
        "کپشن",
        session=session,
        env={
            "RUBIKA_BOT_TOKEN": "test-token",
            "RUBIKA_CHANNEL_ID": "channel-guid",
        },
    )

    assert result["status"] == "uploaded"
    assert result["message_id"] == "msg-1"
    assert session.request_calls == 3
    assert session.upload_calls == 1
    assert session.send_calls == 1
    assert delays == [1, 2]


def test_rubika_never_retries_ambiguous_final_send(tmp_path):
    import requests
    import pytest
    from dayan_engine.destinations.messengers import (
        MessengerDeliveryError,
        upload_rubika_video,
    )

    class FakeResponse:
        status_code = 200

        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    class FakeSession:
        def __init__(self):
            self.send_calls = 0

        def post(self, url, **kwargs):
            if url.endswith("/requestSendFile"):
                return FakeResponse({
                    "status": "OK",
                    "data": {"upload_url": "https://upload.rubika.example/video"},
                })
            if url == "https://upload.rubika.example/video":
                return FakeResponse({"status": "OK", "data": {"file_id": "file-1"}})
            if url.endswith("/sendFile"):
                self.send_calls += 1
                raise requests.Timeout("final send response lost")
            raise AssertionError(f"Unexpected endpoint: {url}")

    session = FakeSession()
    with pytest.raises(MessengerDeliveryError) as caught:
        upload_rubika_video(
            _video(tmp_path),
            "عنوان",
            "کپشن",
            session=session,
            env={
                "RUBIKA_BOT_TOKEN": "test-token",
                "RUBIKA_CHANNEL_ID": "channel-guid",
            },
        )

    assert caught.value.code == "rubika_send_video_network_failure_after_submission_started"
    assert caught.value.submission_started is True
    assert session.send_calls == 1



def test_dispatcher_persists_safe_submission_boundary_for_recovery(tmp_path):
    class BeforeSubmit(RuntimeError):
        submission_started = False

    def before_submit(*args):
        raise BeforeSubmit("temporary upload setup failure")

    results = publish_to_destinations(
        _video(tmp_path),
        "عنوان محصول",
        "متن کپشن",
        env={},
        adapters={
            "rubika": {"available": True, "publish": before_submit},
        },
    )
    assert results["rubika"]["status"] == "retry"
    assert results["rubika"]["submission_started"] is False


def test_dispatcher_keeps_unknown_submission_boundary_unknown(tmp_path):
    def failure_without_boundary(*args):
        raise RuntimeError("unclassified provider failure")

    results = publish_to_destinations(
        _video(tmp_path),
        "عنوان محصول",
        "متن کپشن",
        adapters={
            "aparat": {"available": True, "publish": failure_without_boundary},
        },
    )
    assert results["aparat"]["status"] == "retry"
    assert results["aparat"]["submission_started"] is None


def test_dispatcher_never_marks_post_submit_failure_as_safe_retry(tmp_path):
    class AfterSubmit(RuntimeError):
        submission_started = True

    def after_submit(*args):
        raise AfterSubmit("response lost after publication request")

    results = publish_to_destinations(
        _video(tmp_path),
        "عنوان محصول",
        "متن کپشن",
        adapters={
            "bale": {"available": True, "publish": after_submit},
        },
    )
    assert results["bale"]["status"] == "upload_result_unknown"
    assert results["bale"]["submission_started"] is True


def test_filo_response_payload_unwraps_r_envelope_before_success_check():
    from dayan_engine.destinations.filo import _response_payload

    class FakeResponse:
        def json(self):
            return {"r": {"s": "success", "video_code": "abc123"}}

    payload = _response_payload(FakeResponse())
    assert payload == {"s": "success", "video_code": "abc123"}



def test_filo_existing_video_verification_classifies_one_exact_account_match():
    from dayan_engine.destinations.filo import classify_existing_filo_video

    links = [{
        "href": "https://ifilo.net/v/abc123",
        "text": "چسب همه کاره پلی اورتان آرازیم",
        "cardText": "چسب همه کاره پلی اورتان آرازیم\nفعال",
    }]
    result = classify_existing_filo_video(
        "چسب همه کاره پلی اورتان آرازیم",
        links,
    )
    assert result["status"] == "published"
    assert result["found"] is True
    assert result["public_url"] == "https://ifilo.net/v/abc123"


def test_filo_existing_video_verification_distinguishes_pending_and_unknown():
    from dayan_engine.destinations.filo import classify_existing_filo_video

    pending = classify_existing_filo_video(
        "عنوان ویدئو",
        [{
            "href": "https://ifilo.net/v/pending1",
            "text": "عنوان ویدئو",
            "cardText": "عنوان ویدئو\nدر انتظار تایید",
        }],
    )
    assert pending["status"] == "submitted_pending_approval"
    assert pending["visibility"] == "pending_review"

    unknown = classify_existing_filo_video(
        "عنوان ویدئو",
        [{
            "href": "https://ifilo.net/v/unknown1",
            "text": "عنوان ویدئو",
            "cardText": "عنوان ویدئو",
        }],
    )
    assert unknown["status"] == "submitted_unconfirmed"
    assert unknown["visibility"] == "unknown"


def test_filo_existing_video_verification_refuses_multiple_title_matches():
    from dayan_engine.destinations.filo import classify_existing_filo_video

    result = classify_existing_filo_video(
        "عنوان مشابه",
        [
            {"href": "https://ifilo.net/v/one", "text": "عنوان مشابه", "cardText": ""},
            {"href": "https://ifilo.net/v/two", "text": "عنوان مشابه", "cardText": ""},
        ],
    )
    assert result["status"] == "ambiguous"
    assert result["found"] is False
    assert result["match_count"] == 2


def test_filo_existing_video_verification_rejects_partial_title_overlap():
    from dayan_engine.destinations.filo import classify_existing_filo_video

    result = classify_existing_filo_video(
        "ایرپاد انکر",
        [{
            "href": "https://ifilo.net/v/other",
            "text": "بررسی کامل ایرپاد انکر با امکانات بیشتر",
            "cardText": "بررسی کامل ایرپاد انکر با امکانات بیشتر\nفعال",
        }],
    )
    assert result["status"] == "not_found"
    assert result["found"] is False


def test_youtube_daily_upload_limit_is_classified_separately():
    import pytest
    import requests
    from dayan_engine.destinations.youtube import (
        YouTubeDailyUploadLimitError,
        _raise_for_youtube_http_error,
    )

    class Response:
        status_code = 403

        def json(self):
            return {
                "error": {
                    "errors": [{"reason": "uploadLimitExceeded", "message": "Daily upload limit reached."}],
                    "message": "Daily upload limit reached.",
                }
            }

        def raise_for_status(self):
            raise requests.HTTPError("http error")

    with pytest.raises(YouTubeDailyUploadLimitError) as exc:
        _raise_for_youtube_http_error(Response(), "video content upload")

    assert exc.value.code == "youtube_daily_upload_limit_reached"
    assert exc.value.retry_after_seconds == 86400
    assert "daily upload limit" in str(exc.value).lower()


def test_youtube_daily_limit_does_not_block_sibling_destinations(tmp_path):
    attempted = []
    video = _video(tmp_path)

    class YouTubeLimitError(RuntimeError):
        code = "youtube_daily_upload_limit_reached"
        retry_after_seconds = 86400

    def youtube(*args):
        attempted.append("youtube")
        raise YouTubeLimitError("daily limit reached")

    def telegram(*args):
        attempted.append("telegram")
        return {"message_id": "123", "url": "https://t.me/Dayan/123"}

    results = publish_to_destinations(
        video,
        "عنوان محصول",
        "متن کپشن",
        env={"DAYAN_DESTINATION_ALLOWLIST": "youtube,telegram"},
        adapters={
            "youtube": {"available": True, "publish": youtube},
            "telegram": {"available": True, "publish": telegram},
        },
    )

    assert set(attempted) == {"youtube", "telegram"}
    assert results["youtube"]["status"] == "daily_limit_reached"
    assert results["youtube"]["retry_after_seconds"] == 86400
    assert results["telegram"]["status"] == "uploaded"


def test_youtube_daily_limit_hold_skips_only_youtube(tmp_path):
    attempted = []
    video = _video(tmp_path)

    def youtube(*args):
        attempted.append("youtube")
        return {"video_id": "should-not-run", "url": "https://youtube.com/shorts/should-not-run"}

    def bale(*args):
        attempted.append("bale")
        return {"message_id": "456", "url": "https://bale.ai/456"}

    results = publish_to_destinations(
        video,
        "عنوان محصول",
        "متن کپشن",
        env={
            "DAYAN_DESTINATION_ALLOWLIST": "youtube,bale",
            "DAYAN_YOUTUBE_UPLOAD_PAUSED": "true",
        },
        adapters={
            "youtube": {"available": True, "publish": youtube},
            "bale": {"available": True, "publish": bale},
        },
    )

    assert attempted == ["bale"]
    assert results["youtube"]["status"] == "daily_limit_hold"
    assert results["bale"]["status"] == "uploaded"



def test_filo_account_login_cooldown_skips_only_filo(tmp_path):
    attempted = []
    video = _video(tmp_path)

    def filo(*args):
        attempted.append("filo")
        return {"status": "uploaded", "url": "https://ifilo.net/v/should-not-run"}

    def telegram(*args):
        attempted.append("telegram")
        return {"message_id": "789", "url": "https://t.me/Dayan/789"}

    results = publish_to_destinations(
        video,
        "عنوان محصول",
        "متن کپشن",
        env={
            "DAYAN_DESTINATION_ALLOWLIST": "filo,telegram",
            "DAYAN_FILO_LOGIN_PAUSED": "true",
        },
        adapters={
            "filo": {"available": True, "publish": filo},
            "telegram": {"available": True, "publish": telegram},
        },
    )

    assert attempted == ["telegram"]
    assert results["filo"]["status"] == "login_cooldown_hold"
    assert results["filo"]["attempt_started"] is False
    assert results["telegram"]["status"] == "uploaded"


def test_filo_login_diagnostic_reports_only_safe_field_shapes():
    from dayan_engine.destinations.filo import _safe_filo_value_diagnostic

    message = _safe_filo_value_diagnostic("نام کاربری یا رمز اشتباه؛ 09123456789")
    code = _safe_filo_value_diagnostic("3007")
    nested = _safe_filo_value_diagnostic({"code": 3007, "token": "do-not-log"})

    assert message["type"] == "str"
    assert message["length"] > 10
    assert message["semantic_hint"] == "credentials"
    assert "09123456789" not in repr(message)
    assert code["numeric_code"] == 3007
    assert nested["keys"] == ["code", "token"]
    assert "do-not-log" not in repr(nested)



def test_filo_batch_verification_uses_one_login_for_multiple_videos(monkeypatch):
    from types import SimpleNamespace
    from dayan_engine.destinations import filo
    import playwright.sync_api

    monkeypatch.setattr(filo.time, "sleep", lambda _seconds: None)
    login_calls = []
    listing_calls = []

    class FakePage:
        def set_default_timeout(self, _timeout):
            return None

        def goto(self, _url, **_kwargs):
            listing_calls.append(_url)
            return None

    page = FakePage()

    class FakeContext:
        def new_page(self):
            return page

        def clear_cookies(self):
            return None

    context = FakeContext()

    class FakeBrowser:
        def new_context(self, **_kwargs):
            return context

        def close(self):
            return None

    browser = FakeBrowser()

    class FakePlaywrightContext:
        def __enter__(self):
            return SimpleNamespace(
                chromium=SimpleNamespace(launch=lambda **_kwargs: browser)
            )

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(
        playwright.sync_api,
        "sync_playwright",
        lambda: FakePlaywrightContext(),
    )
    monkeypatch.setattr(
        filo,
        "_login",
        lambda _page, _username, _password: login_calls.append("login"),
    )
    monkeypatch.setattr(
        filo,
        "_safe_video_links",
        lambda _page: [{"href": "https://ifilo.net/v/shared", "text": "title"}],
    )
    monkeypatch.setattr(
        filo,
        "classify_existing_filo_video",
        lambda title, links, expected_url="": {
            "status": "submitted_pending_approval",
            "found": True,
            "public_url": expected_url or links[0]["href"],
            "visibility": "pending_review",
        },
    )

    results = filo.verify_existing_filo_videos(
        [
            {"expected_title": "ویدئوی اول", "expected_url": "https://ifilo.net/v/1"},
            {"expected_title": "ویدئوی دوم", "expected_url": "https://ifilo.net/v/2"},
            {"expected_title": "ویدئوی سوم", "expected_url": "https://ifilo.net/v/3"},
        ],
        env={"FILO_USER": "test-user", "FILO_PASS": "test-password"},
    )

    assert login_calls == ["login"]
    assert listing_calls == ["https://ifilo.net/my/videos"]
    assert len(results) == 3
    assert all(item["account_listing_checked"] for item in results)


def test_filo_safe_value_diagnostic_includes_numeric_status_without_raw_message():
    from dayan_engine.destinations.filo import _safe_filo_value_diagnostic

    status = _safe_filo_value_diagnostic(0)
    error_code = _safe_filo_value_diagnostic("3007")
    message = _safe_filo_value_diagnostic("Unexpected login response with account details")

    assert status == {"type": "int", "numeric_code": 0}
    assert error_code["numeric_code"] == 3007
    assert message["type"] == "str"
    assert message["length"] == len("Unexpected login response with account details")
    assert "Unexpected login response" not in repr(message)


def test_rubino_profile_verification_retries_supported_api_v1_hosts_only():
    import pytest
    from dayan_engine.destinations.rubino import verify_rubino_profile

    calls = []

    class ServerError(Exception):
        pass

    class FakeRubino:
        RUBINO_URLS = [
            "https://rubinog2c0.iranlms.ir/",
            "https://rubinog2c1.iranlms.ir/",
        ]

        def __init__(self, **kwargs):
            assert kwargs["api_version"] == 1
            assert kwargs["as_dict"] is True
            assert kwargs["verify_ssl"] is True
            assert kwargs["auth"] == "auth-test"
            self.rubino_url = ""

        def __enter__(self):
            calls.append(("enter", self.rubino_url))
            if self.rubino_url == "https://rubinog2c0.iranlms.ir/":
                raise ServerError("provider unavailable")
            return self

        def __exit__(self, *_args):
            calls.append(("exit", self.rubino_url))

        def get_me(self):
            calls.append(("get_me", self.rubino_url))
            return {
                "profiles": [
                    {"id": "profile-main", "owner_type": "Main"},
                    {"id": "profile-offerchin", "owner_type": "Page"},
                ]
            }

        def get_profile_id(self, username):
            calls.append(("get_profile_id", username))
            assert username == "OfferChin"
            return "profile-offerchin"

        def get_profile_info(self, profile_id):
            calls.append(("get_profile_info", profile_id))
            assert profile_id == "profile-offerchin"
            return {"profile": {"id": profile_id, "name": "OfferChin"}}

    result = verify_rubino_profile(
        "auth-test",
        username="@OfferChin",
        client_factory=FakeRubino,
    )

    assert result["profile_id"] == "profile-offerchin"
    assert result["profile_verified"] is True
    assert result["api_version"] == 1
    assert result["verification_method"] == "maxrubika_api_v1"
    assert result["api_host"] == "rubinog2c1.iranlms.ir"
    assert result["verification_attempts"] == 2
    assert [item[0] for item in calls] == [
        "enter",
        "enter",
        "get_me",
        "get_profile_id",
        "get_profile_info",
        "exit",
    ]


def test_rubino_profile_verification_fails_closed_after_api_v1_host_errors():
    import pytest
    from dayan_engine.destinations.rubino import (
        RubinoDeliveryError,
        verify_rubino_profile,
    )

    class ServerError(Exception):
        pass

    class FakeRubino:
        RUBINO_URLS = [
            "https://rubinog2c0.iranlms.ir/",
            "https://rubinog2c1.iranlms.ir/",
        ]

        def __init__(self, **_kwargs):
            self.rubino_url = ""

        def __enter__(self):
            raise ServerError("provider unavailable")

        def __exit__(self, *_args):
            pass

    with pytest.raises(RubinoDeliveryError) as exc:
        verify_rubino_profile(
            "auth-test",
            username="OfferChin",
            client_factory=FakeRubino,
        )

    assert exc.value.code == "rubino_api_v1_all_hosts_ServerError"
    assert exc.value.submission_started is False

def test_rubino_preflight_server_error_retries_next_supported_host(tmp_path):
    from dayan_engine.destinations.rubino import upload_rubino_video

    class ServerError(Exception):
        pass

    class FakeRubino:
        RUBINO_URLS = [
            "https://rubinog2c0.iranlms.ir/",
            "https://rubinog2c1.iranlms.ir/",
        ]
        instances = []

        def __init__(self, **_kwargs):
            self.RUBINO_URLS = list(type(self).RUBINO_URLS)
            self.rubino_url = ""
            self.index = len(type(self).instances)
            type(self).instances.append(self)

        async def __aenter__(self):
            if self.index == 0:
                raise ServerError("first host unavailable")
            return self

        async def __aexit__(self, *_args):
            return None

        async def get_me(self):
            return {"profiles": [
                {"id": "profile-main", "owner_type": "Main"},
                {"id": "profile-offerchin", "owner_type": "Page"},
            ]}

        async def get_profile_id(self, _username):
            return "profile-offerchin"

        async def get_profile_info(self, _profile_id):
            return {}

        async def upload_file(self, _file, *, file_type, mime, my_profile):
            index = 1 if file_type == "Video" else 2
            return {"file_id": f"file-{index}", "hash_file_receive": f"hash-{index}"}

        async def request(self, *, method, input):
            assert method == "addPost"
            return {"post": {"id": "rubino-post-after-fallback"}}

        async def get_post_link(self, _profile_id, _post_id):
            return {"share_link": "https://rubika.ir/offerchin/post-after-fallback"}

    result = upload_rubino_video(
        _video(tmp_path),
        "عنوان",
        "کپشن",
        env={
            "RUBINO_ENABLE_PUBLISHING": "true",
            "RUBINO_AUTH": "auth-test",
            "RUBINO_USERNAME": "OfferChin",
        },
        client_factory=FakeRubino,
        media_probe=lambda _path: (15, 1080, 1920),
        thumbnail_factory=lambda _video, _duration, output: output.write_bytes(b"x" * 1000),
    )

    assert len(FakeRubino.instances) == 2
    assert result["preflight_attempts"] == 2
    assert result["api_host"] == "rubinog2c1.iranlms.ir"
    assert result["message_id"] == "rubino-post-after-fallback"



def test_rubino_host_selection_prioritizes_the_route_that_passed_probe(monkeypatch):
    from dayan_engine.destinations.rubino import _verification_hosts

    class FakeClient:
        RUBINO_URLS = [
            "https://rubinog2c0.iranlms.ir/",
            "https://rubinog2c1.iranlms.ir/",
            "https://rubinog2c2.iranlms.ir/",
        ]

    monkeypatch.setenv("RUBINO_PREFERRED_API_HOST", "rubinog2c2.iranlms.ir")
    assert _verification_hosts(FakeClient)[0] == "https://rubinog2c2.iranlms.ir/"



def test_rubika_application_rejection_preserves_public_send_boundary():
    import pytest
    from dayan_engine.destinations.messengers import (
        MessengerDeliveryError,
        _decode_rubika_response,
    )

    class FakeResponse:
        status_code = 200

        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            return None

        def json(self):
            return self.payload

    response = FakeResponse({
        "status": "ERROR",
        "error_code": "POST_REJECTED",
    })

    with pytest.raises(MessengerDeliveryError) as after_send:
        _decode_rubika_response(
            response,
            "rubika_send_video",
            submission_started_on_error=True,
        )
    assert after_send.value.submission_started is True

    with pytest.raises(MessengerDeliveryError) as before_send:
        _decode_rubika_response(
            response,
            "rubika_video_upload",
            submission_started_on_error=False,
        )
    assert before_send.value.submission_started is False
