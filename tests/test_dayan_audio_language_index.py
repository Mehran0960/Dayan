from datetime import datetime, timezone

from scripts import dayan_audio_language_index as classifier


def test_confident_persian_speech_is_identified_without_returning_transcript():
    result = classifier._classify_transcription(
        "fa",
        0.91,
        ["این یک ویدئوی فارسی برای معرفی محصول است."],
    )

    assert result["speech_language"] == "fa"
    assert result["speech_language_confidence"] == 0.91
    assert "transcript" not in result


def test_confident_non_persian_speech_is_kept_as_fallback():
    result = classifier._classify_transcription(
        "en",
        0.88,
        ["This video introduces a useful product."],
    )

    assert result["speech_language"] == "other"


def test_silence_or_music_without_detected_speech_does_not_get_persian_priority():
    result = classifier._classify_transcription("fa", 0.99, [])

    assert result == {
        "speech_language": "no_speech",
        "speech_language_confidence": None,
    }


def test_low_confidence_language_detection_falls_back_to_unknown():
    result = classifier._classify_transcription(
        "fa",
        0.43,
        ["این متن کوتاه است."],
    )

    assert result["speech_language"] == "unknown"


def test_unknown_classification_waits_before_retry_but_known_result_is_cached():
    now = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
    recent_unknown = {
        "speech_language": "unknown",
        "speech_language_model": classifier.MODEL_TAG,
        "speech_language_checked_at": "2026-12-22T11:00:00+00:00",
        "speech_language_retry_after": "2026-12-22T18:00:00+00:00",
    }
    known_persian = {
        "speech_language": "fa",
        "speech_language_model": classifier.MODEL_TAG,
    }

    assert classifier._classification_is_due(recent_unknown, now) is False
    assert classifier._classification_is_due(known_persian, now) is False


def test_final_selector_applies_persian_priority_without_reordering_product_groups():
    queue = [
        {
            "source_message_id": 300,
            "source_date": "2026-12-20T12:00:00+00:00",
            "source_video_available": True,
            "media_type": "video",
            "product_refs": [{"route": "fastcart", "code": "51635"}],
            "speech_language": "other",
            "speech_language_confidence": 0.91,
        },
        {
            "source_message_id": 200,
            "source_date": "2026-12-19T12:00:00+00:00",
            "source_video_available": True,
            "media_type": "video",
            "product_refs": [{"route": "fastcart", "code": "51792"}],
            "speech_language": "other",
            "speech_language_confidence": 0.88,
        },
        {
            "source_message_id": 100,
            "source_date": "2026-12-01T12:00:00+00:00",
            "source_video_available": True,
            "media_type": "video",
            "product_refs": [{"route": "fastcart", "code": "51635"}],
            "speech_language": "fa",
            "speech_language_confidence": 0.86,
        },
    ]

    chosen, product_ref = classifier.engine.select_next_candidate(queue, {})

    assert chosen["source_message_id"] == 100
    assert product_ref["code"] == "51635"

def test_source_download_refreshes_media_url_and_checks_file_signature(monkeypatch, tmp_path):
    class FakeResponse:
        headers = {"Content-Type": "application/octet-stream", "Content-Length": "2048"}

        def __init__(self):
            self.yielded = False

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def raise_for_status(self):
            return None

        def iter_content(self, chunk_size):
            if not self.yielded:
                self.yielded = True
                yield b"0000ftyp" + b"x" * 2040

    class FakeSession:
        def __init__(self):
            self.calls = []

        def get(self, url, **kwargs):
            self.calls.append((url, kwargs))
            return FakeResponse()

    session = FakeSession()
    monkeypatch.setattr(
        classifier.engine, "refresh_video_url",
        lambda source_id: f"https://cdn.telesco.pe/{source_id}.mp4?fresh=1",
    )
    monkeypatch.setattr(classifier.engine, "SESSION", session)
    destination = tmp_path / "source.mp4"

    size = classifier._download_source_video(21765, destination)

    assert size == 2048
    assert destination.read_bytes().startswith(b"0000ftyp")
    assert session.calls[0][0] == "https://cdn.telesco.pe/21765.mp4?fresh=1"
    assert session.calls[0][1]["stream"] is True

def test_audio_stream_presence_is_checked_from_container_metadata():
    class FakeStream:
        def __init__(self, stream_type):
            self.type = stream_type

    assert classifier._contains_audio_stream([FakeStream("video"), FakeStream("audio")])
    assert not classifier._contains_audio_stream([FakeStream("video")])


def test_video_without_audio_stream_is_marked_no_speech_before_whisper(monkeypatch, tmp_path):
    monkeypatch.setattr(classifier, "_has_audio_stream", lambda _path: False)

    class ModelMustNotRun:
        def transcribe(self, *_args, **_kwargs):
            raise AssertionError("Whisper must not decode video without an audio stream")

    result = classifier._run_whisper(ModelMustNotRun(), tmp_path / "silent.mp4")

    assert result == {
        "speech_language": "no_speech",
        "speech_language_confidence": None,
    }


def test_catalog_wide_candidates_include_historical_product_videos_newest_first():
    now = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
    records = {
        "100": {
            "source_message_id": 100,
            "source_date": "2026-10-01T10:00:00+00:00",
            "source_video_available": True,
            "product_refs": [{"route": "fastcart", "code": "51635"}],
        },
        "300": {
            "source_message_id": 300,
            "source_date": "2026-12-20T10:00:00+00:00",
            "source_video_available": True,
            "product_refs": [{"route": "fastcart", "code": "51635"}],
        },
        "200": {
            "source_message_id": 200,
            "source_date": "2026-11-01T10:00:00+00:00",
            "source_video_available": True,
            "product_refs": [{"route": "fastcart", "code": "51792"}],
        },
        "400": {
            "source_message_id": 400,
            "source_video_available": False,
            "product_refs": [{"route": "fastcart", "code": "51999"}],
        },
    }

    candidates = classifier._due_catalog_candidates(records, {}, now)

    assert [item["source_message_id"] for item in candidates] == [300, 200, 100]


def test_catalog_candidate_retry_window_excludes_recent_unknown_error():
    now = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
    records = {
        "100": {
            "source_message_id": 100,
            "source_date": "2026-12-01T10:00:00+00:00",
            "source_video_available": True,
            "product_refs": [{"route": "fastcart", "code": "51635"}],
            "speech_language": "unknown",
            "speech_language_model": classifier.MODEL_TAG,
            "speech_language_retry_after": "2026-12-22T18:00:00+00:00",
        },
        "200": {
            "source_message_id": 200,
            "source_date": "2026-12-02T10:00:00+00:00",
            "source_video_available": True,
            "product_refs": [{"route": "fastcart", "code": "51792"}],
        },
    }

    candidates = classifier._due_catalog_candidates(records, {}, now)

    assert [item["source_message_id"] for item in candidates] == [200]

