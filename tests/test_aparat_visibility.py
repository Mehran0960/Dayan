from __future__ import annotations

from dayan_engine.destinations.aparat import (
    verify_uploaded_aparat_video,
    verify_uploaded_aparat_video_with_retries,
)


class _Response:
    status_code = 200

    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class _Session:
    def __init__(self, payload):
        self.payload = payload
        self.headers = {}
        self.calls = []

    def get(self, url, *, params=None, timeout=None):
        self.calls.append((url, params, timeout))
        return _Response(self.payload)


def _verify(payload, title="عنوان ویدئو"):
    session = _Session(payload)
    result = verify_uploaded_aparat_video(
        "abc123",
        title,
        session=session,
        env={"APARAT_COOKIE_HEADER": "AuthV1=test-cookie"},
    )
    return result, session


def test_aparat_visibility_uses_empty_video_pass_as_public():
    result, session = _verify({
        "data": {
            "attributes": {
                "id": 74987672,
                "uid": "abc123",
                "title": "عنوان ویدئو",
                "process": "done",
                "video_pass": "",
            }
        }
    })

    assert result["verified"] is True
    assert result["reason"] == ""
    assert result["is_hidden"] is False
    assert result["video_id"] == "74987672"
    assert len(session.calls) == 1


def test_aparat_visibility_rejects_non_empty_video_pass_as_private():
    result, _ = _verify({
        "data": {
            "attributes": {
                "title": "عنوان ویدئو",
                "process": "done",
                "video_pass": "private-pass",
            }
        }
    })

    assert result["verified"] is False
    assert result["reason"] == "title_or_public_processing_check_failed"
    assert result["is_hidden"] is True


def test_aparat_visibility_falls_back_to_legacy_is_hidden_field():
    public, _ = _verify({
        "data": {
            "attributes": {
                "title": "عنوان ویدئو",
                "process": "done",
                "isHidden": False,
            }
        }
    })
    private, _ = _verify({
        "data": {
            "attributes": {
                "title": "عنوان ویدئو",
                "process": "done",
                "isHidden": True,
            }
        }
    })

    assert public["verified"] is True
    assert public["is_hidden"] is False
    assert private["verified"] is False
    assert private["is_hidden"] is True


def test_aparat_visibility_does_not_confirm_unknown_privacy_shape():
    result, _ = _verify({
        "data": {
            "attributes": {
                "title": "عنوان ویدئو",
                "process": "done",
            }
        }
    })

    assert result["verified"] is False
    assert result["is_hidden"] is None


def test_aparat_visibility_requires_exact_title_and_completed_processing():
    wrong_title, _ = _verify({
        "data": {
            "attributes": {
                "title": "عنوان دیگری",
                "process": "done",
                "video_pass": "",
            }
        }
    })
    processing, _ = _verify({
        "data": {
            "attributes": {
                "title": "عنوان ویدئو",
                "process": "transferring",
                "video_pass": "",
            }
        }
    })

    assert wrong_title["verified"] is False
    assert processing["verified"] is False


def test_aparat_visibility_retry_helper_stops_when_video_pass_confirms_public():
    session = _Session({
        "data": {
            "attributes": {
                "title": "عنوان ویدئو",
                "process": "done",
                "video_pass": "",
            }
        }
    })
    result = verify_uploaded_aparat_video_with_retries(
        "abc123",
        "عنوان ویدئو",
        session=session,
        env={"APARAT_COOKIE_HEADER": "AuthV1=test-cookie"},
        max_attempts=4,
        retry_delay_seconds=0,
    )

    assert result["verified"] is True
    assert len(session.calls) == 1
