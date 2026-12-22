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

