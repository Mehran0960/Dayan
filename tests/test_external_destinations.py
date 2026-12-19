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
