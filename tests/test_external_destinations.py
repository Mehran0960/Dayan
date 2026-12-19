from __future__ import annotations

from pathlib import Path

from dayan_engine.destinations.dispatcher import publish_to_destinations


def _video(tmp_path: Path) -> Path:
    path = tmp_path / "short.mp4"
    path.write_bytes(b"fake-mp4-content")
    return path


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

    assert attempted == ["aparat", "filo", "youtube"]
    assert results["aparat"]["status"] == "retry"
    assert results["filo"]["status"] == "published"
    assert results["youtube"]["status"] == "uploaded"


def test_unavailable_credentials_are_pending_not_a_pipeline_failure(tmp_path):
    results = publish_to_destinations(_video(tmp_path), "عنوان", "توضیح", env={})

    assert set(results) == {"aparat", "filo", "youtube"}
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

    assert attempted == ["filo", "youtube"]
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

    assert attempted == ["aparat", "filo", "youtube"]

def test_all_provider_adapters_import_without_provider_credentials():
    from dayan_engine.destinations.aparat import upload_aparat_video
    from dayan_engine.destinations.filo import upload_filo_video
    from dayan_engine.destinations.youtube import upload_youtube_video

    assert callable(upload_aparat_video)
    assert callable(upload_filo_video)
    assert callable(upload_youtube_video)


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
                },
            },
            "filo": {"available": False},
            "youtube": {"available": False},
        },
    )

    assert results["aparat"]["visibility"] == "unknown"
    assert results["aparat"]["status"] == "uploaded_unverified_visibility"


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
