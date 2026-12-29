import json
import scripts.dayan_short_pipeline as pipeline
from scripts.dayan_short_pipeline import (
    build_overlay_texts,
    build_short_caption,
    build_video_title,
    extract_sms_order_details,
    _rank_candidates_for_publication_cycle,
    _prioritize_persian_speech_within_product_groups,
    _select_reusable_video_candidate,
)


def test_persian_speaking_variant_wins_within_product_group_without_reordering_products():
    candidates = [
        {
            "source_message_id": 300,
            "source_date": "2026-12-20T12:00:00+00:00",
            "product_refs": [{"route": "fastcart", "code": "51635"}],
            "speech_language": "other",
            "speech_language_confidence": 0.91,
        },
        {
            "source_message_id": 200,
            "source_date": "2026-12-19T12:00:00+00:00",
            "product_refs": [{"route": "fastcart", "code": "51792"}],
            "speech_language": "other",
            "speech_language_confidence": 0.88,
        },
        {
            "source_message_id": 100,
            "source_date": "2026-12-01T12:00:00+00:00",
            "product_refs": [{"route": "fastcart", "code": "51635"}],
            "speech_language": "fa",
            "speech_language_confidence": 0.86,
        },
    ]

    ordered = _prioritize_persian_speech_within_product_groups(candidates, {})

    # Product 51635 remains the first product because its newest source post is
    # newest overall; its Persian variant is selected before its newer English one.
    assert [item["source_message_id"] for item in ordered] == [100, 300, 200]


def test_uncertain_persian_detection_does_not_override_source_recency():
    candidates = [
        {
            "source_message_id": 300,
            "source_date": "2026-12-20T12:00:00+00:00",
            "product_refs": [{"route": "fastcart", "code": "51635"}],
            "speech_language": "other",
            "speech_language_confidence": 0.91,
        },
        {
            "source_message_id": 100,
            "source_date": "2026-12-01T12:00:00+00:00",
            "product_refs": [{"route": "fastcart", "code": "51635"}],
            "speech_language": "fa",
            "speech_language_confidence": 0.42,
        },
    ]

    ordered = _prioritize_persian_speech_within_product_groups(candidates, {})

    assert [item["source_message_id"] for item in ordered] == [300, 100]


def test_category_diversity_prefers_use_categories_not_in_recent_publications():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 23, 13, 0, tzinfo=timezone.utc)
    candidates = [
        {"source_message_id": 401, "source_date": "2026-12-23T12:55:00+00:00",
         "product_refs": [{"route": "fastcart", "code": "61001"}], "product_category": "tools"},
        {"source_message_id": 402, "source_date": "2026-12-23T12:50:00+00:00",
         "product_refs": [{"route": "fastcart", "code": "61002"}], "product_category": "automotive"},
        {"source_message_id": 403, "source_date": "2026-12-23T12:45:00+00:00",
         "product_refs": [{"route": "fastcart", "code": "61003"}], "product_category": "home"},
        {"source_message_id": 404, "source_date": "2026-12-23T12:40:00+00:00",
         "product_refs": [{"route": "fastcart", "code": "61004"}], "product_category": "digital_accessories"},
    ]

    ordered = _prioritize_persian_speech_within_product_groups(
        candidates, {}, recent_categories=["tools", "automotive"], now=now
    )

    assert [item["product_category"] for item in ordered] == [
        "digital_accessories", "home", "automotive", "tools"
    ]


def test_category_diversity_interleaves_categories_without_splitting_product_groups():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 23, 13, 0, tzinfo=timezone.utc)
    candidates = [
        {"source_message_id": 411, "source_date": "2026-12-23T12:59:00+00:00",
         "product_refs": [{"route": "fastcart", "code": "61101"}], "product_category": "tools"},
        {"source_message_id": 412, "source_date": "2026-12-23T12:58:00+00:00",
         "product_refs": [{"route": "fastcart", "code": "61102"}], "product_category": "tools"},
        {"source_message_id": 413, "source_date": "2026-12-23T12:57:00+00:00",
         "product_refs": [{"route": "fastcart", "code": "61103"}], "product_category": "automotive"},
        {"source_message_id": 414, "source_date": "2026-12-23T12:56:00+00:00",
         "product_refs": [{"route": "fastcart", "code": "61104"}], "product_category": "home"},
    ]

    ordered = _prioritize_persian_speech_within_product_groups(
        candidates, {}, now=now
    )

    categories = [item["product_category"] for item in ordered]
    assert categories == ["home", "automotive", "tools", "tools"]


def test_category_spacing_never_blocks_the_only_available_category():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 23, 13, 0, tzinfo=timezone.utc)
    candidates = [
        {"source_message_id": 421, "source_date": "2026-12-23T12:59:00+00:00",
         "product_refs": [{"route": "fastcart", "code": "61201"}], "product_category": "tools"},
        {"source_message_id": 422, "source_date": "2026-12-23T12:58:00+00:00",
         "product_refs": [{"route": "fastcart", "code": "61202"}], "product_category": "tools"},
    ]

    ordered = _prioritize_persian_speech_within_product_groups(
        candidates, {}, recent_categories=["tools", "tools"], now=now
    )

    assert [item["source_message_id"] for item in ordered] == [421, 422]


def test_category_spacing_never_blocks_the_only_eligible_product_in_publication_cycle():
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 12, 23, 13, 0, tzinfo=timezone.utc)
    posts = [{
        "source_message_id": 451,
        "source_date": (now - timedelta(minutes=5)).isoformat(),
        "video_url": "https://telesco.pe/dayan-tools-video.mp4",
        "source_caption": "دریل شارژی جدید",
        "product_refs": [{"route": "fastcart", "code": "61401"}],
    }]
    state = {
        "product_category_publish_history": [{
            "product_code": "61400",
            "product_category": "tools",
            "published_at": (now - timedelta(minutes=50)).isoformat(),
        }],
        "review_shorts": [],
        "source_last_published_at": {},
        "product_last_published_at": {},
        "sent_source_ids": [],
        "sent_product_codes": [],
        "price_rejected_source_ids": [],
        "price_rejected_product_codes": [],
    }

    ranked, _ = _rank_candidates_for_publication_cycle(posts, {}, state, now)

    assert [item["source_message_id"] for item in ranked] == [451]


def test_recent_categories_can_be_recovered_from_legacy_product_records():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 23, 13, 0, tzinfo=timezone.utc)
    posts = [{
        "source_message_id": 431,
        "product_refs": [{"route": "fastcart", "code": "61301"}],
        "source_caption": "دریل شارژی ۱۲ ولت",
    }]
    state = {
        "review_shorts": [{
            "product_code": "61301",
            "published_at": "2026-12-23T12:00:00+00:00",
        }]
    }

    assert pipeline._recent_published_product_categories(
        state, posts, {}, now
    ) == ["tools"]


def test_silent_video_without_audio_stream_is_classified_for_fallback(monkeypatch):
    monkeypatch.setattr(pipeline, "_has_audio", lambda _path: False)
    assert pipeline._source_audio_is_silent(pipeline.Path("silent.mp4")) is True


def test_silent_audio_stream_is_detected_by_peak_level(monkeypatch):
    monkeypatch.setattr(pipeline, "_has_audio", lambda _path: True)

    class Result:
        returncode = 0
        stdout = ""
        stderr = "max_volume: -inf dB"

    monkeypatch.setattr(pipeline.subprocess, "run", lambda *args, **kwargs: Result())
    assert pipeline._source_audio_is_silent(pipeline.Path("muted.mp4")) is True


def test_audible_source_audio_is_preserved_without_added_music(monkeypatch):
    monkeypatch.setattr(pipeline, "_has_audio", lambda _path: True)

    class Result:
        returncode = 0
        stdout = ""
        stderr = "max_volume: -1.2 dB"

    monkeypatch.setattr(pipeline.subprocess, "run", lambda *args, **kwargs: Result())
    assert pipeline._source_audio_is_silent(pipeline.Path("spoken.mp4")) is False


def test_source_audio_detection_fails_open_when_level_cannot_be_measured(monkeypatch):
    monkeypatch.setattr(pipeline, "_has_audio", lambda _path: True)

    class Result:
        returncode = 0
        stdout = ""
        stderr = "no volume statistics"

    monkeypatch.setattr(pipeline.subprocess, "run", lambda *args, **kwargs: Result())
    try:
        pipeline._source_audio_is_silent(pipeline.Path("unknown-audio.mp4"))
    except RuntimeError as exc:
        assert "preserved" in str(exc)
    else:
        raise AssertionError("unmeasurable audio must not be treated as silent")


def test_source_audio_classification_marks_silent_videos_as_silent(monkeypatch):
    monkeypatch.setattr(pipeline, "_source_audio_is_silent", lambda _path: True)
    assert pipeline._classify_source_audio(pipeline.Path("silent.mp4")) == "silent"


def test_source_audio_classification_marks_audible_tracks(monkeypatch):
    monkeypatch.setattr(pipeline, "_source_audio_is_silent", lambda _path: False)
    assert pipeline._classify_source_audio(pipeline.Path("spoken.mp4")) == "audible"


def test_source_audio_classification_fails_open_when_inspection_unavailable(monkeypatch):
    def unavailable(_path):
        raise RuntimeError("inspection unavailable")

    monkeypatch.setattr(pipeline, "_source_audio_is_silent", unavailable)
    assert pipeline._classify_source_audio(pipeline.Path("unknown.mp4")) == "unknown"


def test_only_confirmed_audible_source_audio_passes_publication_gate():
    assert pipeline._require_audible_source_status("audible") == "audible"
    for status in ("silent", "unknown", ""):
        try:
            pipeline._require_audible_source_status(status)
        except RuntimeError as exc:
            assert "DAYAN_SOURCE_AUDIO_REQUIRED" in str(exc)
        else:
            raise AssertionError(f"{status!r} source audio must never pass the publication gate")


def test_gentle_original_music_is_a_valid_soft_pcm_track(tmp_path):
    import wave

    output = tmp_path / "gentle.wav"
    pipeline._write_gentle_original_music(output, 2.0)

    with wave.open(str(output), "rb") as track:
        assert track.getnchannels() == 1
        assert track.getsampwidth() == 2
        assert track.getframerate() == pipeline.GENTLE_MUSIC_SAMPLE_RATE
        assert track.getnframes() >= pipeline.GENTLE_MUSIC_SAMPLE_RATE * 2 - 1
        samples = track.readframes(track.getnframes())
        assert any(byte != 0 for byte in samples)


def test_music_mux_failure_retries_render_without_music(monkeypatch, tmp_path):
    source = tmp_path / "source.mp4"
    music = tmp_path / "music.wav"
    output = tmp_path / "rendered.mp4"
    branding = tmp_path / "branding.png"
    source.write_bytes(b"source")
    music.write_bytes(b"music")
    monkeypatch.setattr(pipeline, "_write_branding_text_png", lambda path: path.write_bytes(b"brand"))
    monkeypatch.setattr(pipeline, "_probe_video_dimensions", lambda _path: (720, 1280))
    monkeypatch.setattr(pipeline, "_foreground_fit_size", lambda *_args: (720, 950))
    monkeypatch.setattr(
        pipeline, "_write_sms_cta_fade_frames",
        lambda *_args, **_kwargs: str(tmp_path / "cta-%03d.png"),
    )
    monkeypatch.setattr(pipeline, "_sms_cta_vertical_position", lambda _height: 900)
    commands = []

    def fake_run(command, timeout=180):
        commands.append(list(command))
        if str(music) in command:
            raise RuntimeError("simulated optional music mux failure")
        output.write_bytes(b"x" * 12000)
        return ""

    monkeypatch.setattr(pipeline, "_run", fake_run)
    pipeline.render_vertical_sms_short(
        source, output, "محصول آزمایشی", "61001", "ارسال عدد 123456 به 100081",
        5.0, tmp_path, background_music_path=music,
    )

    assert len(commands) == 2
    assert str(music) in commands[0]
    assert str(music) not in commands[1]
    assert output.exists() and output.stat().st_size >= 10000


def test_video_title_is_compact_and_requires_a_real_product_name():
    import pytest

    with pytest.raises(RuntimeError, match="product title"):
        build_video_title("   ")
    with pytest.raises(RuntimeError, match="product title"):
        build_video_title("معرفی یک محصول کاربردی")
    assert len(build_video_title("چراغ قوه چندکاره " * 20)) <= 72


def test_sms_order_details_are_read_from_instagram_sms_post_caption():
    details = extract_sms_order_details(
        "روش خرید: عدد ۱۱۸۹۶۰۱ را به شماره ۱۰۰۰۸۱ اس ام اس کنید."
    )
    assert details == {
        "sms_code": "1189601",
        "sms_number": "100081",
        "instruction": "ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۱ به شماره ۱۰۰۰۸۱",
    }


def test_product_page_timeout_retries_once_then_recovers(monkeypatch):
    from scripts.dayan_test_publisher import relay

    monkeypatch.setattr(relay, "_PRODUCT_PAGE_HOST_FAILURES", {})
    monkeypatch.setattr(relay.time, "sleep", lambda _seconds: None)
    calls = []

    class FakeResponse:
        status_code = 200
        url = "https://store.example/fastcart/48671"
        text = "<html>product</html>"
        headers = {}

        def raise_for_status(self):
            return None

    class FakeSession:
        def get(self, url, **kwargs):
            calls.append((url, kwargs))
            if len(calls) == 1:
                raise relay.requests.exceptions.ConnectTimeout("temporary connect timeout")
            return FakeResponse()

    monkeypatch.setattr(relay, "SESSION", FakeSession())
    monkeypatch.setattr(
        relay,
        "extract_product_details",
        lambda _html, page_url: {
            "title": "Product title",
            "original_price": "1,200,000",
            "discounted_price": "900,000",
            "page_found": True,
            "availability_status": "unknown",
            "availability_source": "no_reliable_stock_signal",
            "video_url": None,
        },
    )

    details = relay.fetch_product_details("https://store.example/fastcart/48671")

    assert len(calls) == 2
    assert calls[0][1]["timeout"] == (10, 18)
    assert details["title"] == "Product title"
    assert details["discounted_price"] == "900,000"
    assert "store.example" not in relay._PRODUCT_PAGE_HOST_FAILURES


def test_product_page_single_candidate_failure_does_not_trip_host_circuit(monkeypatch):
    from scripts.dayan_test_publisher import relay

    monkeypatch.setattr(relay, "_PRODUCT_PAGE_HOST_FAILURES", {})
    monkeypatch.setattr(relay.time, "sleep", lambda _seconds: None)
    calls = []

    class FakeResponse:
        status_code = 200
        url = "https://store.example/fastcart/51792"
        text = "<html>product</html>"
        headers = {}

        def raise_for_status(self):
            return None

    class FakeSession:
        def get(self, url, **kwargs):
            calls.append(url)
            if "/48671" in url:
                raise relay.requests.exceptions.ConnectTimeout("temporary store timeout")
            return FakeResponse()

    monkeypatch.setattr(relay, "SESSION", FakeSession())
    monkeypatch.setattr(
        relay,
        "extract_product_details",
        lambda _html, page_url: {
            "title": "Product title",
            "original_price": "1,200,000",
            "discounted_price": "900,000",
            "page_found": True,
            "availability_status": "unknown",
            "availability_source": "no_reliable_stock_signal",
            "video_url": None,
        },
    )

    first = relay.fetch_product_details("https://store.example/fastcart/48671")
    second = relay.fetch_product_details("https://store.example/fastcart/51792")

    assert first["availability_source"] == "page_request_failed"
    assert second["title"] == "Product title"
    assert len(calls) == 3
    assert "store.example" not in relay._PRODUCT_PAGE_HOST_FAILURES


def test_product_page_circuit_breaker_opens_after_two_product_failures(monkeypatch):
    from scripts.dayan_test_publisher import relay

    monkeypatch.setattr(relay, "_PRODUCT_PAGE_HOST_FAILURES", {})
    monkeypatch.setattr(relay.time, "sleep", lambda _seconds: None)
    calls = []

    class FakeSession:
        def get(self, url, **kwargs):
            calls.append(url)
            raise relay.requests.exceptions.ConnectTimeout("store is unreachable")

    monkeypatch.setattr(relay, "SESSION", FakeSession())

    first = relay.fetch_product_details("https://store.example/fastcart/48671")
    second = relay.fetch_product_details("https://store.example/fastcart/51792")
    third = relay.fetch_product_details("https://store.example/fastcart/45636")

    assert len(calls) == 4, "two failed product lookups should trip the host circuit"
    assert first["availability_source"] == "page_request_failed"
    assert second["availability_source"] == "page_request_failed"
    assert third["availability_source"] == "page_host_circuit_open"
    assert first["availability_status"] == "unknown"
    assert second["availability_status"] == "unknown"
    assert third["availability_status"] == "unknown"

def test_dayans_standalone_final_product_code_is_recognized_without_misreading_price_lines():
    from dayan_test_publisher import relay as engine

    caption = "ایرپاد اقتصادی با کیس شارژ و نمایشگر دیجیتال\nارسال فوری و پرداخت درب منزل\n۴۵۷۵۷"
    assert engine.extract_product_refs(caption) == [
        {"route": "fastcart", "code": "45757"}
    ]
    assert engine.extract_product_refs(
        "محصول کاربردی با تخفیف ویژه\n۹۹۹۰۰۰"
    ) == []
    assert engine.extract_product_refs(
        "محصول با لینک اختصاصی\nhttps://shop.example/fastcart/12345"
    ) == [{"route": "fastcart", "code": "12345"}]
    assert engine.extract_product_refs(
        "مشاهده قیمت و ثبت سفارش\nلینکدک 51668 را در اینجا وارد کنید"
    ) == [{"route": "fastcart", "code": "51668"}]
    assert engine.extract_product_refs(
        "برای اطلاعات بیشتر، لینک کد: 51669"
    ) == [{"route": "fastcart", "code": "51669"}]
    instagram_reel_caption = (
        "لینک کد 51674 را در اینجا واردک نید\n"
        "محتوا #اینستاگرام\\n"
        "همکاران عزیزم این سبک محتوا جدید و ترند رو اجرا کنید\\n"
        "کاملا جدید و شخصیسازی شده در دایان\\n"
        "محتوا ماده انتشار\\n"
        "مناسب سبک ریلز به صورت ترال - استوری"
    )
    assert engine.extract_product_refs(instagram_reel_caption) == [
        {"route": "fastcart", "code": "51674"}
    ]
    assert engine.extract_product_refs(
        "قیمت محصول 51668 تومان؛ ارسال فوری"
    ) == []



def test_sms_order_backoff_expires_and_grows_without_permanent_product_bans():
    from datetime import datetime, timedelta, timezone
    from scripts import dayan_short_pipeline as pipeline

    first_failure = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)
    state = {}
    first_retry = pipeline._record_sms_order_failure(
        state, "51668", RuntimeError("SMS lookup unavailable"), now=first_failure
    )
    assert first_retry == first_failure + timedelta(minutes=90)
    assert pipeline._active_sms_order_backoff_codes(
        state, now=first_failure + timedelta(minutes=10)
    ) == {"51668"}
    assert pipeline._active_sms_order_backoff_codes(
        state, now=first_retry + timedelta(seconds=1)
    ) == set()

    second_failure = first_retry + timedelta(minutes=1)
    second_retry = pipeline._record_sms_order_failure(
        state, "51668", RuntimeError("SMS lookup unavailable"), now=second_failure
    )
    assert second_retry == second_failure + timedelta(minutes=120)
    assert pipeline._active_sms_order_backoff_codes(
        state, now=second_failure + timedelta(minutes=5)
    ) == {"51668"}

    pipeline._clear_sms_order_failure(state, "51668")
    assert pipeline._active_sms_order_backoff_codes(
        state, now=second_failure + timedelta(minutes=5)
    ) == set()


def test_sms_order_backoff_stale_entries_expire_and_reset_attempt_count():
    from datetime import datetime, timedelta, timezone
    from scripts import dayan_short_pipeline as pipeline

    old_failure = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    now = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)
    state = {
        "sms_order_backoff": {
            "51668": {
                "attempts": 8,
                "failed_at": old_failure.isoformat(),
                "retry_after": (old_failure + timedelta(hours=6)).isoformat(),
                "error_type": "RuntimeError",
            }
        }
    }
    assert pipeline._active_sms_order_backoff_codes(state, now=now) == set()
    retry = pipeline._record_sms_order_failure(
        state, "51668", RuntimeError("temporary"), now=now
    )
    assert retry == now + timedelta(minutes=90)
    assert state["sms_order_backoff"]["51668"]["attempts"] == 1


def test_sms_order_backoff_attempts_are_product_scoped_not_shop_scoped():
    from datetime import datetime, timedelta, timezone
    from scripts import dayan_short_pipeline as pipeline

    first = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)
    state = {}
    pipeline._record_sms_order_failure(
        state, "51668", RuntimeError("SMS unavailable"),
        now=first, shop_domain="shop-a.affdn.ir",
    )
    retry = pipeline._record_sms_order_failure(
        state, "51668", RuntimeError("SMS unavailable"),
        now=first + timedelta(minutes=5), shop_domain="shop-b.affdn.ir",
    )
    assert retry == first + timedelta(minutes=125)
    assert state["sms_order_backoff"]["51668"]["attempts"] == 2


def test_initial_sms_backoff_is_applied_only_to_routine_cycles():
    from datetime import datetime, timedelta, timezone
    from scripts import dayan_short_pipeline as pipeline

    now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
    state = {
        "sms_order_backoff": {
            "45638": {
                "attempts": 1,
                "failed_at": (now - timedelta(minutes=5)).isoformat(),
                "retry_after": (now + timedelta(minutes=175)).isoformat(),
                "error_code": "product_out_of_stock",
            },
            "39833": {
                "attempts": 1,
                "failed_at": (now - timedelta(hours=5)).isoformat(),
                "retry_after": (now - timedelta(hours=1)).isoformat(),
                "error_code": "product_banner_image_missing",
            },
        }
    }

    assert pipeline._initial_sms_backoff_product_codes(
        state, normal_shop_resolution=True, now=now
    ) == {"45638"}
    assert pipeline._initial_sms_backoff_product_codes(
        state, normal_shop_resolution=False, now=now
    ) == set()


def test_sms_order_backoff_filters_only_the_recently_failed_product():
    from datetime import datetime, timedelta, timezone
    from scripts import dayan_short_pipeline as pipeline

    now = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
    state = {}
    pipeline._record_sms_order_failure(
        state, "51668", RuntimeError("SMS lookup unavailable"), now=now
    )
    candidates = [
        {
            "source_message_id": 21752,
            "product_refs": [{"route": "fastcart", "code": "51668"}],
        },
        {
            "source_message_id": 21753,
            "product_refs": [{"route": "fastcart", "code": "51808"}],
        },
    ]

    blocked = pipeline._active_sms_order_backoff_codes(state, now=now)
    available = pipeline._without_unavailable_sms_products(candidates, {}, blocked)
    assert [item["source_message_id"] for item in available] == [21753]

    expired = pipeline._active_sms_order_backoff_codes(
        state, now=now + timedelta(minutes=91)
    )
    available_after_expiry = pipeline._without_unavailable_sms_products(
        candidates, {}, expired
    )
    assert [item["source_message_id"] for item in available_after_expiry] == [21752, 21753]


def test_video_overlays_are_only_product_title_code_and_sms_instruction():
    header, order = build_overlay_texts(
        "ایرپاد بلوتوثی Anker R50i",
        "49741",
        "ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۱ به شماره ۱۰۰۰۸۱",
    )
    assert "ایرپاد بلوتوثی Anker R50i" in header
    assert "کد ۴۹۷۴۱" in header
    assert "\n" not in header
    assert order == "ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۱ به شماره ۱۰۰۰۸۱"
    assert "\n" not in order


def test_caption_matches_owner_template_exactly_and_keeps_all_blank_lines():
    url = "https://shop.affdn.ir/fastcart/12345?a=1&b=2"
    caption = build_short_caption(
        "گجت <مدل ویژه>",
        "ویژگی کاربردی محصول",
        url,
        product_details={
            "discounted_price": 1234000,
            "availability_status": "available",
            "features": ["ویژگی کاربردی محصول"],
        },
        product_code="12345",
        sms_instruction="ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۱ به شماره ۱۰۰۰۸۱",
    )
    expected = "\n".join([
        "🛍 گجت &lt;مدل ویژه&gt;",
        "",
        "────────────",
        "",
        "💰 قیمت: ۱،۲۳۴،۰۰۰ تومان",
        "",
        "────────────",
        "",
        "✅ ثبت سفارش :",
        "📩 ارسال عدد ۱۱۸۹۶۰۱ به شماره ۱۰۰۰۸۱",
        "",
        "🔗 لینک اختصاصی خرید",
        "https://shop.affdn.ir/fastcart/12345?a=1&amp;b=2",
        "",
        "────────────",
        "",
        "💳 پرداخت درب منزل",
        "🔁 ضمانت مرجوعی",
        "",
        "────────────",
        "",
        "@OfferChin",
        "",
        "",
    ])
    assert caption == expected
    assert caption.count("────────────") == 4
    assert "💰 قیمت: ۱،۲۳۴،۰۰۰ تومان" in caption
    assert "href=" not in caption
    assert "ویژگی کاربردی محصول" not in caption
    assert "کد محصول:" not in caption
    assert caption.endswith("\n\n")


def test_standard_caption_accepts_the_exact_product_lead_purchase_route():
    title = "هندزفری بلوتوثی مدل 51366"
    url = "https://irangajet.affdn.ir/lead/51366"
    caption = build_short_caption(
        title,
        "لینک کد 51366 را در اینجا وارد کنید #اینستاگرام",
        url,
        product_details={"title": title, "discounted_price": 1439000},
        product_code="51366",
        sms_instruction="ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۱ به شماره ۱۰۰۰۸۱",
    )

    assert url in caption
    pipeline._validate_standard_caption_structure(caption, title)


def test_code_entry_cta_is_never_a_meaningful_product_title():
    assert not pipeline._has_meaningful_product_title(
        "لینک کد 45757 را در ایناجا وارد کنید"
    )
    assert not pipeline._has_meaningful_product_title(
        "🛍 لینک کد 47454 را در ایین قسمت واردک ند"
    )
    assert not pipeline._has_meaningful_product_title("کد را وارد کنید")
    assert not pipeline._has_meaningful_product_title("لینک را در این قسمت وارد کنید")
    assert not pipeline._has_meaningful_product_title("#محصول_کاربردی")
    assert not pipeline._has_meaningful_product_title("#ریلز")
    assert not pipeline._has_meaningful_product_title("کد محصولات")
    assert pipeline._has_meaningful_product_title(
        "ایرپاد بلوتوثی Newest M10 V5.3 ORIG"
    )


def test_verified_publication_title_rejects_a_code_entry_cta():
    title = pipeline._verified_publication_title(
        "لینک کد 45757 را در ایناجا وارد کنید",
        {
            "title": "لینک کد 45757 را در ایناجا وارد کنید",
            "discounted_price": 969000,
        },
        "45757",
    )
    assert title == ""


def test_required_product_facts_reject_code_entry_title_without_trusting_it(monkeypatch):
    from scripts import dayan_short_pipeline as pipeline
    import pytest

    monkeypatch.setattr(
        pipeline.engine,
        "make_affiliate_url",
        lambda *_args, **_kwargs: "https://irangajet.affdn.ir/fastcart/45757",
    )
    monkeypatch.setattr(
        pipeline.engine,
        "fetch_product_details",
        lambda *_args, **_kwargs: {
            "title": "لینک کد 45757 را در ایناجا وارد کنید",
            "discounted_price": 969000,
        },
    )
    with pytest.raises(pipeline.MissingProductFactError) as error:
        pipeline._resolve_required_product_facts(
            {"route": "fastcart", "code": "45757"},
            "https://irangajet.affdn.ir",
            {
                "title": "لینک کد 45757 را در ایناجا وارد کنید",
                "discounted_price": 969000,
            },
            "لینک کد 45757 را در ایناجا وارد کنید",
        )
    assert error.value.field == "name"


def test_caption_builder_rejects_code_entry_text_instead_of_product_name():
    import pytest

    with pytest.raises(RuntimeError, match="product title"):
        build_short_caption(
            "لینک کد 47454 را در ایین قسمت واردک ند",
            "لینک کد 47454 را در ایین قسمت واردک ند",
            "https://irangajet.affdn.ir/fastcart/47454",
            product_details={
                "title": "لینک کد 47454 را در ایین قسمت واردک ند",
                "discounted_price": 2109000,
            },
            product_code="47454",
            sms_instruction="ثبت سفارش : ارسال عدد ۱۱۲۰۴۸۶ به شماره ۱۰۰۰۸۱",
        )


def test_final_caption_validator_rejects_missing_divider_and_cta_title():
    import pytest

    title = "ایرپاد بلوتوثی Newest M10 V5.3 ORIG مدل 45757"
    caption = build_short_caption(
        title,
        "متن منبع",
        "https://irangajet.affdn.ir/fastcart/45757",
        product_details={"title": title, "discounted_price": 969000},
        product_code="45757",
        sms_instruction="ثبت سفارش : ارسال عدد ۱۱۸۹۸۱۷ به شماره ۱۰۰۰۸۱",
    )
    with pytest.raises(RuntimeError, match="standard layout"):
        pipeline._validate_standard_caption_structure(
            caption.replace("────────────", "", 1), title
        )
    with pytest.raises(RuntimeError, match="real product name"):
        pipeline._validate_standard_caption_structure(
            caption.replace(title, "لینک کد 45757 را در ایناجا وارد کنید", 1),
            "لینک کد 45757 را در ایناجا وارد کنید",
        )


def test_caption_rejects_missing_or_generic_product_titles():
    import pytest

    with pytest.raises(RuntimeError, match="product title"):
        build_short_caption(
            "",
            "متن بدون نام محصول",
            "https://irangajet.affdn.ir/fastcart/12345",
            product_details={"discounted_price": 1234000},
            product_code="12345",
            sms_instruction="ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۱ به شماره ۱۰۰۰۸۱",
        )


def test_external_description_repeats_the_exact_product_title_as_its_first_line():
    import pytest

    product_title = "پنکه شارژی تلسکوپی مدل 50289"
    caption = build_short_caption(
        product_title,
        "متن منبع",
        "https://irangajet.affdn.ir/fastcart/50289",
        product_details={"title": product_title, "discounted_price": 1589000},
        product_code="50289",
        sms_instruction="ثبت سفارش : ارسال عدد ۱۱۸۹۸۳۰ به شماره ۱۰۰۰۸۱",
    )
    description = pipeline._build_external_description(caption, product_title)
    assert description.splitlines()[0] == f"🛍 {product_title}"

    wrong_caption = caption.replace(product_title, "عنوان نامشخص", 1)
    with pytest.raises(RuntimeError, match="external description"):
        pipeline._build_external_description(wrong_caption, product_title)


def test_required_product_facts_skip_a_product_without_a_recoverable_name(monkeypatch):
    import pytest

    monkeypatch.setattr(
        pipeline.engine,
        "make_affiliate_url",
        lambda *_args, **_kwargs: "https://irangajet.affdn.ir/fastcart/42586",
    )
    monkeypatch.setattr(
        pipeline.engine,
        "fetch_product_details",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("temporary product page failure")),
    )
    with pytest.raises(pipeline.MissingProductFactError) as error:
        pipeline._resolve_required_product_facts(
            {"route": "fastcart", "code": "42586"},
            "https://irangajet.affdn.ir",
            {"title": "", "discounted_price": 1234000},
            "لینک کد 42586 را در این قسمت وارد کنید",
        )
    assert error.value.field == "name"


def test_caption_requires_an_exact_product_sms_code():
    import pytest
    with pytest.raises(RuntimeError, match="SMS order code"):
        build_short_caption(
            "چراغ قوه",
            "توضیحات بدون کد",
            "https://irangajet.affdn.ir/fastcart/12345",
            product_details={},
            product_code="12345",
        )

def test_caption_requires_a_full_price_when_sms_code_is_available():
    import pytest
    with pytest.raises(RuntimeError, match="recoverable price"):
        build_short_caption(
            "چراغ قوه چندکاره",
            "متن منبع",
            "https://irangajet.affdn.ir/fastcart/12345",
            product_details={},
            product_code="12345",
            sms_instruction="ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۱ به شماره ۱۰۰۰۸۱",
        )


def test_caption_has_exactly_four_dividers_and_price_after_the_first_divider():
    caption = build_short_caption(
        "کفش مردانه اسپرت چرم مصنوعی مشکی Nike مدل 50713",
        "متن منبع",
        "https://irangajet.affdn.ir/fastcart/50713",
        product_details={"discounted_price": 1409000},
        product_code="50713",
        sms_instruction="ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۶ به شماره ۱۰۰۰۸۱",
    )
    expected = (
        "🛍 کفش مردانه اسپرت چرم مصنوعی مشکی Nike مدل 50713\n\n"
        "────────────\n\n"
        "💰 قیمت: ۱،۴۰۹،۰۰۰ تومان\n\n"
        "────────────\n\n"
        "✅ ثبت سفارش :\n"
        "📩 ارسال عدد ۱۱۸۹۶۰۶ به شماره ۱۰۰۰۸۱\n\n"
        "🔗 لینک اختصاصی خرید\n"
        "https://irangajet.affdn.ir/fastcart/50713\n\n"
        "────────────\n\n"
        "💳 پرداخت درب منزل\n"
        "🔁 ضمانت مرجوعی\n\n"
        "────────────\n\n"
        "@OfferChin\n\n"
    )
    assert caption == expected
    assert caption.count("────────────") == 4


def test_source_title_fallback_ignores_emoji_only_lines_and_extracts_product_name():
    assert pipeline._source_product_title_fallback(
        "🎁\nهنوز برای روز مرد هدیه انتخاب نکردی؟ این نیم‌بوت رو ببین!\n👞\n🤎"
    ) == "نیم‌بوت"


def test_source_caption_title_and_compact_price_fallback_are_exact():
    assert pipeline._source_product_title_fallback(
        "دیگه لازم نیست دوربین واقعی بخری!\n💥\nچراغ خورشیدی طرح دوربین\nقیمت با تخفیف ویژه 499 تومان"
    ) == "چراغ خورشیدی طرح دوربین"
    assert pipeline._source_caption_price_toman("قیمت با تخفیف ویژه ۴۹۹ تومان") == 499000
    assert pipeline._source_caption_price_toman("قیمت: ۱،۴۰۹،۰۰۰ تومان") == 1409000
    assert pipeline._source_caption_price_toman("پورسانت: ۴۹۹ تومان") is None
    assert pipeline._source_caption_price_toman("ارسال عدد 1189602 به شماره 100081") is None


def test_required_facts_fall_back_to_exact_source_title_and_explicit_compact_price(monkeypatch):
    monkeypatch.setattr(
        pipeline.engine,
        "make_affiliate_url",
        lambda *_args, **_kwargs: "https://irangajet.affdn.ir/fastcart/42586",
    )
    monkeypatch.setattr(
        pipeline.engine,
        "fetch_product_details",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("temporary product page failure")),
    )
    details = pipeline._resolve_required_product_facts(
        {"route": "fastcart", "code": "42586"},
        "https://irangajet.affdn.ir",
        {
            "title": "دیگه لازم نیست دوربین واقعی بخری!",
            "discounted_price": None,
            "original_price": None,
        },
        "دیگه لازم نیست دوربین واقعی بخری!\n💥\nچراغ خورشیدی طرح دوربین\nقیمت با تخفیف ویژه 499 تومان",
    )
    assert details["title"] == "چراغ خورشیدی طرح دوربین"
    assert pipeline._format_full_price_toman(
        details.get("discounted_price") or details.get("original_price")
    ) == "۴۹۹،۰۰۰ تومان"


def test_live_iran_gajet_product_page_overrides_source_and_historical_title_price(monkeypatch):
    fetched_urls = []
    monkeypatch.setattr(
        pipeline.engine,
        "make_affiliate_url",
        lambda _base, ref: f"https://irangajet.affdn.ir/{ref['route']}/{ref['code']}",
    )
    def fetch_exact(url):
        fetched_urls.append(url)
        return {
            "title": "چراغ اضطراری شارژی مدل X12",
            "discounted_price": 2_349_000,
            "original_price": 2_990_000,
        }
    monkeypatch.setattr(pipeline.engine, "fetch_product_details", fetch_exact)

    details = pipeline._resolve_required_product_facts(
        {"route": "fastcart", "code": "51674"},
        "https://irangajet.affdn.ir",
        {
            "title": "عنوان موقت از کپشن",
            "discounted_price": 1_999_000,
            "original_price": None,
            "source_title_unverified": True,
        },
        "لینک کد 51674 را در اینجا وارد کنید\n#اینستاگرام",
        state={
            "review_shorts": [{
                "product_code": "51674",
                "product_title": "عنوان قدیمی ذخیره‌شده",
                "published_at": "2026-01-01T00:00:00+00:00",
            }]
        },
    )

    assert fetched_urls == ["https://irangajet.affdn.ir/fastcart/51674"]
    assert details["title"] == "چراغ اضطراری شارژی مدل X12"
    assert details["title_source"] == "exact_product_page"
    assert details["discounted_price"] == 2_349_000
    assert details["price_source"] == "exact_live_irangajet_product_page"


def test_live_exact_product_sms_lookup_precedes_historical_sms_record(monkeypatch):
    observed = []
    monkeypatch.setattr(
        pipeline,
        "_historical_sms_order_for_product",
        lambda code, state: {
            "sms_code": "999999",
            "sms_number": "100081",
            "instruction": "ثبت سفارش : ارسال عدد ۹۹۹۹۹۹ به شماره ۱۰۰۰۸۱",
        },
    )
    def live_lookup(code, store_base):
        observed.append((code, store_base))
        return {
            "sms_code": "123456",
            "sms_number": "100081",
            "instruction": "ثبت سفارش : ارسال عدد ۱۲۳۴۵۶ به شماره ۱۰۰۰۸۱",
            "banner_caption": "verified live product banner",
        }
    monkeypatch.setattr(pipeline, "fetch_sms_order_details", live_lookup)

    result = pipeline._resolve_sms_order_for_product(
        "51674",
        "لینک کد 51674 را در اینجا وارد کنید",
        {},
        "https://irangajet.affdn.ir",
        lookup_budget={"used": 0, "limit": 72},
    )

    assert observed == [("51674", "https://irangajet.affdn.ir")]
    assert result["sms_code"] == "123456"


def test_each_publication_scans_live_telegram_with_the_expanded_page_window(monkeypatch):
    from datetime import datetime, timezone
    from dayan_test_publisher import relay as engine

    observed = {}
    caption = "لینک کد 51674 را در اینجا وارد کنید"
    source = {
        "source_message_id": 21851,
        "source_caption": caption,
        "product_refs": engine.extract_product_refs(caption),
        "video_url": "https://telesco.pe/live-product.mp4",
    }
    def fake_fetch(**kwargs):
        observed.update(kwargs)
        return [source], 1, False

    monkeypatch.setattr(pipeline.engine, "fetch_archive_batch", fake_fetch)
    posts = pipeline._fetch_live_source_video_posts(
        datetime(2026, 12, 29, tzinfo=timezone.utc)
    )

    assert observed == {
        "before_id": None,
        "max_pages": pipeline.LIVE_SOURCE_SCAN_MAX_PAGES,
        "max_posts": pipeline.LIVE_SOURCE_SCAN_MAX_POSTS,
    }
    assert posts[0]["source_message_id"] == 21851
    assert posts[0]["product_refs"] == [{"route": "fastcart", "code": "51674"}]


def test_live_source_catalog_merge_keeps_uncached_product_code_caption():
    from dayan_test_publisher import relay as engine

    caption = (
        "لینک کد 51674 را در اینجا واردک نید\n"
        "محتوا #اینستاگرام\n"
        "همکاران عزیزم این سبک محتوا جدید و ترند رو اجرا کنید"
    )
    live = {
        "source_message_id": 21850,
        "source_date": "2026-12-29T10:00:00+00:00",
        "source_caption": caption,
        "product_refs": engine.extract_product_refs(caption),
        "video_url": "https://telesco.pe/live-only-product-code.mp4",
    }
    cached = [{
        "source_message_id": 21700,
        "source_caption": "کپشن قدیمی بدون ref ساختاریافته",
        "product_refs": [],
        "source_video_available": True,
    }]

    merged = pipeline._merge_video_catalog_posts(cached, [live])

    assert [item["source_message_id"] for item in merged] == [21850, 21700]
    assert merged[0]["product_refs"] == [{"route": "fastcart", "code": "51674"}]
    assert merged[0]["video_url"] == "https://telesco.pe/live-only-product-code.mp4"


def test_remaining_video_candidates_excludes_only_the_chosen_source_and_keeps_rank_order():
    from scripts.dayan_short_pipeline import _remaining_video_candidates

    candidates = [
        {"source_message_id": 11},
        {"source_message_id": 22},
        {"source_message_id": 33},
    ]
    assert _remaining_video_candidates(candidates, candidates[1]) == [
        candidates[0], candidates[2]
    ]
    assert _remaining_video_candidates(candidates, None) == []



def test_banner_copy_uses_dayans_exact_product_heading_and_verified_features():
    from scripts.dayan_short_pipeline import _extract_banner_copy

    caption = (
        "🔺چراغ قوه چند کاره انزو<br>.<br>"
        "♦️قیمت: 969 تومان<br>"
        "♦️سایر توضیحات: دارای بدنه ای بسیار محکم و بادوام از جنس آلیاژ بوده<br>"
        "♦️طراحی ضد آب<br>♦️دارای کابل یو اس بی<br>"
        "♦️قابلیت نگهداری شارژ طولانی مدت<br>"
        "♦️دارای حالت sos یا چشمک زن<br>"
        "♦️دارای 4 حالت نوردهی بسیار عالی<br>"
        "♦️مناسب استفاده کوهنوردان<br>"
        "🔴 ارسال سریع و ارزان و پرداخت درب منزل<br>"
        "🛍 روش های خرید:<br>1- 💌 عدد 1127912 را به شماره 100081 اس ام اس کنید."
    )
    title, features, delivery = _extract_banner_copy(caption)
    assert title == "چراغ قوه چند کاره انزو"
    assert "طراحی ضد آب" in features
    assert "دارای 4 حالت نوردهی بسیار عالی" in features
    assert "مناسب استفاده کوهنوردان" in features
    assert delivery == "ارسال سریع و ارزان و پرداخت درب منزل"


def test_caption_uses_exact_product_title_and_ignores_source_features():
    sms = "ثبت سفارش : ارسال عدد ۱۱۲۷۹۱۲ به شماره ۱۰۰۰۸۱"
    caption = build_short_caption(
        "چراغ قوه چند کاره مدل 41669",
        "لینک کد 41669 را در اینجا وارد کنید",
        "https://irangajet.affdn.ir/fastcart/41669",
        product_details={"discounted_price": 969000, "availability_status": "unknown"},
        product_code="41669",
        sms_instruction=sms,
        banner_caption=(
            "🔺چراغ قوه چند کاره انزو<br>"
            "♦️طراحی ضد آب<br>♦️دارای 4 حالت نوردهی عالی<br>"
            "🔴 ارسال سریع و ارزان و پرداخت درب منزل<br>"
            "1- 💌 عدد 1127912 را به شماره 100081 اس ام اس کنید."
        ),
    )
    assert caption.startswith("🛍 چراغ قوه چند کاره مدل 41669")
    assert "چراغ قوه چند کاره انزو" not in caption
    assert "طراحی ضد آب" not in caption
    assert "۴ حالت نوردهی" not in caption
    assert "📩 ارسال عدد ۱۱۲۷۹۱۲ به شماره ۱۰۰۰۸۱" in caption
    assert "🔗 لینک اختصاصی خرید" in caption
    assert "https://irangajet.affdn.ir/fastcart/41669" in caption
    assert "💰 قیمت: ۹۶۹،۰۰۰ تومان" in caption
    assert "ضمانت تعویض و برگشت" not in caption
    assert "💳 پرداخت درب منزل\n🔁 ضمانت مرجوعی" in caption
    assert caption.endswith("\n\n")

def test_source_product_alignment_requires_product_code_and_title_overlap():
    from scripts.dayan_short_pipeline import _validate_source_product_alignment

    shower_caption = (
        "با یک سردوش، چند تجربه متفاوت از حمام رو امتحان کن! "
        "۴ حالت پاشش آب و شانه سیلیکونی. لینک کد 41183 را وارد کنید"
    )
    shower_details = {"title": "سردوش حرفه ای چند حالته"}
    assert _validate_source_product_alignment(
        shower_caption, shower_details, "41183"
    ) == (True, "verified_source_product_match")

    fan_caption = (
        "پنکه شارژی تلسکوپی نیکا (Nika) مدل 50289، "
        "دارای تنظیم باد سه سرعته و قابلیت تنظیم ارتفاع"
    )
    fan_details = {"title": "پنکه شارژی تلسکوپی مدل 50289"}
    assert _validate_source_product_alignment(
        fan_caption, fan_details, "50289"
    ) == (True, "verified_source_product_match")

    mismatch, reason = _validate_source_product_alignment(
        fan_caption, {"title": "سردوش حرفه ای چند حالته"}, "50289"
    )
    assert mismatch is False
    assert reason == "source_caption_title_mismatch"

    missing_code, reason = _validate_source_product_alignment(
        fan_caption, fan_details, "41183"
    )
    assert missing_code is False
    assert reason == "product_code_not_present_in_source_caption"


def test_short_caption_uses_verified_product_title_without_source_description_copy():
    from scripts.dayan_short_pipeline import build_short_caption

    source_caption = (
        "پنکه شارژی تلسکوپی نیکا (Nika) مدل 50289\n"
        "برای خانه و سفر و استفاده روی میز کار.\n"
        "دارای تنظیم باد سه سرعته و قابلیت تنظیم ارتفاع.\n"
        "لینک کد 50289 را در این قسمت وارد کنید"
    )
    from scripts.dayan_short_pipeline import _verified_publication_title

    product_details = {
        "title": "پنکه شارژی تلسکوپی مدل 50289",
        "discounted_price": 1589000,
    }
    verified_title = _verified_publication_title(
        source_caption, product_details, "50289"
    )
    assert verified_title == "پنکه شارژی تلسکوپی نیکا (Nika) مدل 50289"

    caption = build_short_caption(
        verified_title,
        source_caption,
        "https://irangajet.affdn.ir/fastcart/50289",
        product_details=product_details,
        product_code="50289",
        sms_instruction="ثبت سفارش : ارسال عدد ۱۱۸۹۸۳۰ به شماره ۱۰۰۰۸۱",
        banner_caption="🔺سردوش استارک<br>♦️عنوان نامرتبط",
    )
    assert caption.startswith("🛍 پنکه شارژی تلسکوپی نیکا (Nika) مدل 50289")
    assert "عنوان تبلیغاتی اشتباه" not in caption
    assert "سردوش استارک" not in caption
    assert "برای خانه و سفر" not in caption
    assert "دارای تنظیم باد سه سرعته" not in caption
    assert caption.split("────────────")[0].strip() == "🛍 پنکه شارژی تلسکوپی نیکا (Nika) مدل 50289"
    assert caption.split("────────────")[1].strip() == "💰 قیمت: ۱،۵۸۹،۰۰۰ تومان"
    assert "کد 50289" not in caption.split("قیمت:")[0]

def test_telegram_media_parser_rejects_animations_and_gif_hashtags():
    from bs4 import BeautifulSoup
    from scripts.dayan_test_publisher.relay import video_url_from_node

    animation = BeautifulSoup(
        """
        <div class="tgme_widget_message" id="animation">
          <div class="tgme_widget_message_animation">
            <video class="tgme_widget_message_video" src="https://cdn.example/animated.mp4"></video>
          </div>
          <div class="tgme_widget_message_text">یک گیف</div>
        </div>
        """,
        "html.parser",
    ).select_one("#animation")
    tagged_gif = BeautifulSoup(
        """
        <div class="tgme_widget_message" id="tagged">
          <div class="tgme_widget_message_video_player">
            <video src="https://cdn.example/tagged.mp4"></video>
          </div>
          <div class="tgme_widget_message_text">#گیف #پیام‌رسان</div>
        </div>
        """,
        "html.parser",
    ).select_one("#tagged")
    real_video = BeautifulSoup(
        """
        <div class="tgme_widget_message" id="video">
          <div class="tgme_widget_message_video_player">
            <video src="https://cdn.example/real.mp4"></video>
          </div>
          <div class="tgme_widget_message_text">ویدئوی معرفی محصول</div>
        </div>
        """,
        "html.parser",
    ).select_one("#video")

    assert video_url_from_node(animation) is None
    assert video_url_from_node(tagged_gif) is None
    assert video_url_from_node(real_video) == "https://cdn.example/real.mp4"


def test_recent_source_window_accepts_videos_only_and_rejects_photos():
    from datetime import datetime, timezone
    from scripts.dayan_short_pipeline import _recent_video_posts

    now = datetime(2026, 12, 18, tzinfo=timezone.utc)
    video = {
        "video_url": "https://telesco.pe/example.mp4",
        "source_date": "2026-12-17T14:05:33+00:00",
    }
    photo = {
        "photo_url": "https://telesco.pe/example.jpg",
        "source_date": "2026-12-17T14:06:33+00:00",
    }
    gif = {
        "video_url": "https://telesco.pe/example-animation.mp4",
        "source_caption": "#گیف #پیام‌رسان",
        "source_date": "2026-12-17T14:07:33+00:00",
    }
    old_video = {
        "video_url": "https://telesco.pe/old.mp4",
        "source_date": "2026-11-05T14:05:33+00:00",
    }
    # The normal source pool includes older archived videos; an age limit is opt-in.
    assert _recent_video_posts([video, photo, gif, old_video], now) == [video, old_video]
    assert _recent_video_posts([video, photo, gif, old_video], now, max_age_days=30) == [video]
    assert _recent_video_posts([old_video], now, max_age_days=180) == [old_video]


def test_one_shot_fallback_stays_on_the_selected_product_code():
    from scripts.dayan_short_pipeline import _one_shot_product_candidates

    candidates = [
        {"source_message_id": 21691, "product_refs": [{"route": "fastcart", "code": "41669"}]},
        {"source_message_id": 21557, "product_refs": [{"route": "fastcart", "code": "41669"}]},
        {"source_message_id": 21676, "product_refs": [{"route": "fastcart", "code": "46287"}]},
    ]
    selected = _one_shot_product_candidates(candidates, 21691, "41669", {})
    assert [item["source_message_id"] for item in selected] == [21691, 21557]


def test_sms_cta_panel_is_resized_to_the_actual_foreground_width(tmp_path):
    from PIL import Image
    from scripts import dayan_short_pipeline as pipeline

    overlay_path = tmp_path / "sms-overlay.png"
    frames_dir = tmp_path / "frames"
    pipeline._write_sms_cta_fade_frames(
        overlay_path, frames_dir,
        "ایرپاد بلوتوثی Anker R50i",
        "49741",
        "ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۱ به شماره ۱۰۰۰۸۱",
        panel_width=742,
    )
    image = Image.open(frames_dir / "sms-cta-005.png").convert("RGBA")
    assert image.size == (742, 223)
    assert image.getpixel((0, 0))[3] == 255
    assert image.getpixel((741, 0))[3] == 255
    assert image.getpixel((0, 93))[3] == 255
    assert image.getpixel((741, 93))[3] == 255
    assert image.getpixel((0, 222))[3] == 255
    assert image.getpixel((741, 222))[3] == 255
    assert image.getpixel((10, 111))[:3] == (15, 35, 55)





def test_payment_and_return_terms_match_sms_body_font_and_fit_preview_safe_panel(tmp_path, monkeypatch):
    from PIL import Image, ImageFont
    from scripts import dayan_short_pipeline as pipeline

    loaded_sizes = []
    original_truetype = ImageFont.truetype

    def track_font_size(font_file, size, *args, **kwargs):
        loaded_sizes.append(int(size))
        return original_truetype(font_file, size, *args, **kwargs)

    monkeypatch.setattr(ImageFont, "truetype", track_font_size)
    monkeypatch.setattr(
        pipeline, "_render_color_emoji",
        lambda glyph, size: Image.new("RGBA", (size, size), (0, 0, 0, 0)),
    )

    output = tmp_path / "cta-with-order-terms.png"
    pipeline._write_sms_cta_png(
        output,
        "چسب پلی اورتان",
        "51808",
        "ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۴ به شماره ۱۰۰۰۸۱",
        include_order_terms=True,
    )

    # The final three font loads are the SMS body, number chips and footer phrases.
    assert loaded_sizes[-3] == loaded_sizes[-2] == loaded_sizes[-1]
    with Image.open(output) as image:
        assert image.size == (1000, 300)
    assert pipeline.CTA_PANEL_Y == 1100
    assert pipeline._sms_cta_vertical_position() == 1100
    assert pipeline.CTA_SMS_BODY_CENTER_Y_STANDARD == 174
    assert pipeline.CTA_SMS_BODY_CENTER_Y_WITH_ORDER_TERMS == 150
    assert pipeline.CTA_ORDER_TERMS_CENTER_Y == 264
    assert pipeline.CTA_ORDER_TERMS_CENTER_Y - pipeline.CTA_SMS_BODY_CENTER_Y_WITH_ORDER_TERMS == 114


def test_foreground_fit_geometry_tracks_the_real_video_aspect_ratio():
    from scripts.dayan_short_pipeline import _foreground_fit_size

    assert _foreground_fit_size(720, 1280) == (742, 1320)
    assert _foreground_fit_size(1920, 1080) == (1000, 562)
    assert _foreground_fit_size(1080, 1080) == (1000, 1000)


def test_sms_cta_vertical_position_keeps_full_panel_above_platform_ui():
    from scripts.dayan_short_pipeline import _sms_cta_vertical_position

    assert _sms_cta_vertical_position(223) == 1177
    assert _sms_cta_vertical_position(300) == 1100
    assert 1440 - _sms_cta_vertical_position(223) - 223 == 40
    assert 1440 - _sms_cta_vertical_position(300) - 300 == 40

def test_sms_cta_copy_is_a_clear_imperative_with_persian_verified_numbers():
    from scripts.dayan_short_pipeline import _sms_display_parts

    label, instruction = _sms_display_parts(
        "ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۷ به شماره ۱۰۰۰۸۱"
    )
    assert label == "ثبت سفارش :"
    assert instruction == "ارسال عدد 1189607 به شماره 100081"

def test_sms_cta_stays_inside_the_safe_lower_video_zone():
    from scripts import dayan_short_pipeline as pipeline

    assert pipeline.CTA_SECOND_ZONE_FROM_BOTTOM_TOP == 960
    assert pipeline.CTA_SECOND_ZONE_FROM_BOTTOM_BOTTOM == 1440
    assert pipeline._sms_cta_vertical_position() == 1100
    assert pipeline.CTA_PANEL_Y == 1100
    assert pipeline.CTA_PANEL_Y >= 960
    assert pipeline.CTA_PANEL_Y + pipeline.CTA_PANEL_HEIGHT == 1400


def test_sms_cta_keeps_fades_and_adds_one_second_of_full_readability():
    import pytest
    from scripts.dayan_short_pipeline import (
        CTA_FADE_CYCLE_FRAMES, CTA_FADE_ON_FRAMES, CTA_FADE_OFF_FRAMES,
        CTA_FADE_HOLD_FRAMES, CTA_FADE_OUT_FRAMES, CTA_FADE_IN_FRAMES,
        CTA_FADE_MIN_ALPHA, _sms_cta_fade_alpha,
    )

    assert CTA_FADE_IN_FRAMES == 6  # Keep the 0.2-second switch-on.
    assert CTA_FADE_HOLD_FRAMES == 48  # 1.6 seconds; one second longer.
    assert CTA_FADE_OUT_FRAMES == 6  # Keep the 0.2-second switch-off.
    assert CTA_FADE_OFF_FRAMES == 10  # Keep the 0.33-second fully dark interval.
    assert CTA_FADE_ON_FRAMES == 60  # Two seconds total presence.
    assert CTA_FADE_CYCLE_FRAMES == 70  # A 2.33-second complete cycle.
    assert CTA_FADE_ON_FRAMES == 6 * CTA_FADE_OFF_FRAMES
    assert CTA_FADE_MIN_ALPHA == pytest.approx(0.0)

    # The panel fades up, remains fully readable for the extended hold, then fades out.
    assert 0.0 < _sms_cta_fade_alpha(0) < 1.0
    assert _sms_cta_fade_alpha(CTA_FADE_IN_FRAMES - 1) == 1.0
    assert all(
        _sms_cta_fade_alpha(i) == 1.0
        for i in range(CTA_FADE_IN_FRAMES, CTA_FADE_IN_FRAMES + CTA_FADE_HOLD_FRAMES)
    )
    fade_out_first = CTA_FADE_IN_FRAMES + CTA_FADE_HOLD_FRAMES
    assert 0.0 < _sms_cta_fade_alpha(fade_out_first) < 1.0
    assert 0.0 < _sms_cta_fade_alpha(CTA_FADE_ON_FRAMES - 1) < 1.0

    # The off interval remains unchanged; the next cycle starts fading in.
    assert all(
        _sms_cta_fade_alpha(i) == 0.0
        for i in range(CTA_FADE_ON_FRAMES, CTA_FADE_CYCLE_FRAMES)
    )
    assert 0.0 < _sms_cta_fade_alpha(CTA_FADE_CYCLE_FRAMES) < 1.0

    values = [_sms_cta_fade_alpha(i) for i in range(CTA_FADE_CYCLE_FRAMES)]
    assert sum(value > 0.0 for value in values) == 60
    assert sum(value == 0.0 for value in values) == 10
    assert min(values) == pytest.approx(0.0)
    assert max(values) == 1.0


def test_sms_cta_fade_frames_have_real_indicator_blink(tmp_path):
    from PIL import Image
    from scripts import dayan_short_pipeline as pipeline

    base = tmp_path / "base.png"
    frames = tmp_path / "frames"
    pattern = pipeline._write_sms_cta_fade_frames(
        base, frames, "کفش رسمی مردانه چرم مصنوعی مشکی", "49932",
        "ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۷ به شماره ۱۰۰۰۸۱",
    )
    assert pattern.name == "sms-cta-%03d.png"
    alpha_values = []
    for index in (0, 5, 6, 53, 54, 59, 60, 69):
        frame = Image.open(frames / f"sms-cta-{index:03d}.png").convert("RGBA")
        alpha_values.append(frame.getpixel((500, 20))[3])
    assert 0 < alpha_values[0] < 255  # Fade-in starts immediately.
    assert alpha_values[1] == 255  # Full visibility after the unchanged 0.2s fade-in.
    assert alpha_values[2] == 255 and alpha_values[3] == 255  # Extended fully readable hold.
    assert 0 < alpha_values[4] < 255  # Fade-out begins after the extra second.
    assert 0 < alpha_values[5] < 255  # Last fade-out frame remains faintly visible.
    assert alpha_values[6] == 0 and alpha_values[7] == 0


def test_sms_overlay_falls_back_without_losing_an_unrecognized_instruction():
    from scripts.dayan_short_pipeline import _sms_display_parts

    original = "برای ثبت سفارش، متن کامل اعلام‌شده را ارسال کنید"
    label, instruction = _sms_display_parts(original)
    assert label == "مشاهده و خرید"
    assert instruction == original


def test_owner_one_shot_review_marker_accepts_a_timestamped_manual_trigger():
    from scripts.dayan_short_pipeline import _is_owner_one_shot_review

    assert _is_owner_one_shot_review("[DAYAN_ONE_SHOT_REVIEW_20261218_0744] manual QA sample")
    assert _is_owner_one_shot_review("[DAYAN_ONE_SHOT_REVIEW_20270101_0001]")
    assert not _is_owner_one_shot_review("[DAYAN_ONE_SHOT_REVIEW]")
    assert not _is_owner_one_shot_review("[DAYAN_ONE_SHOT_PRODUCT:51808:21729]")


def test_sms_cta_render_uses_second_lower_quarter_and_looped_fade_frames(tmp_path, monkeypatch):
    from scripts import dayan_short_pipeline as pipeline

    source = tmp_path / "source.mp4"
    source.write_bytes(b"source")
    output = tmp_path / "rendered.mp4"
    work_dir = tmp_path / "work"
    captured = {}

    monkeypatch.setattr(
        pipeline,
        "_write_sms_cta_fade_frames",
        lambda *args, **kwargs: work_dir / "sms-cta-%03d.png",
    )
    monkeypatch.setattr(pipeline, "_probe_video_dimensions", lambda path: (720, 1280))

    def fake_run(args, timeout=None):
        captured["args"] = args
        output.write_bytes(b"x" * 20_000)

    monkeypatch.setattr(pipeline, "_run", fake_run)
    monkeypatch.setattr(
        pipeline, "_write_branding_text_png",
        lambda path: (path.parent.mkdir(parents=True, exist_ok=True), path.write_bytes(b"test-png")),
    )
    pipeline.render_vertical_sms_short(
        source, output, "عنوان آزمایشی", "49932",
        "ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۷ به شماره ۱۰۰۰۸۱",
        80.0, work_dir,
    )
    args = captured["args"]
    assert args[args.index("-t") + 1] == "80.00"
    assert "-stream_loop" in args and args[args.index("-stream_loop") + 1] == "-1"
    assert str(work_dir / "sms-cta-%03d.png") in args
    graph = args[args.index("-filter_complex") + 1]
    assert "overlay=(W-w)/2:1177" in graph
    assert "[2:v]format=rgba[branding]" in graph
    assert "overlay=0:0:shortest=1[v]" in graph


def test_branding_text_png_has_plain_website_and_phone_without_panels(tmp_path):
    from PIL import Image
    from scripts import dayan_short_pipeline as pipeline

    path = tmp_path / "branding.png"
    pipeline._write_branding_text_png(path)
    image = Image.open(path).convert("RGBA")
    assert image.size == (1080, 1920)
    transparent = sum(1 for pixel in image.getdata() if pixel[3] == 0)
    assert transparent > 2_000_000
    # The old top margin is now empty; both rows overlay the main video frame.
    old_margin_alpha = sum(
        image.getpixel((x, y))[3] > 0
        for x in range(1080) for y in range(55, 235)
    )
    phone_alpha = sum(
        image.getpixel((x, y))[3] > 0
        for x in range(1080) for y in range(315, 405)
    )
    website_alpha = sum(
        image.getpixel((x, y))[3] > 0
        for x in range(1080) for y in range(400, 490)
    )
    assert old_margin_alpha == 0
    assert phone_alpha > 100 and website_alpha > 100
    bottom_alpha = sum(image.getpixel((x, y))[3] > 0 for x in range(1080) for y in range(1770, 1880))
    assert bottom_alpha == 0
    phone_color_pixels = sum(
        1 for x in range(1080) for y in range(315, 405)
        if image.getpixel((x, y))[3] > 40
        and max(image.getpixel((x, y))[:3]) - min(image.getpixel((x, y))[:3]) > 25
    )
    website_color_pixels = sum(
        1 for x in range(1080) for y in range(400, 490)
        if image.getpixel((x, y))[3] > 40
        and max(image.getpixel((x, y))[:3]) - min(image.getpixel((x, y))[:3]) > 25
    )
    assert phone_color_pixels > 100
    assert website_color_pixels > 100
    for glyph in ("🔗", "📞"):
        icon = pipeline._render_color_emoji(glyph, 58)
        assert icon.mode == "RGBA"
        assert icon.getchannel("A").getbbox()
        assert max(icon.size) <= 58
    assert pipeline._ascii_digits("٠٩٩۶٢٤٣٩١٥٩") == "09962439159"
    assert "DejaVuSans-Bold" in pipeline._find_latin_font()
    assert "NotoNaskhArabic" in pipeline._find_font()[2]


def test_sms_copy_uses_requested_quoted_code_and_number_format():
    from scripts.dayan_short_pipeline import _sms_display_parts

    label, instruction = _sms_display_parts(
        "ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۷ به شماره ۱۰۰۰۸۱"
    )
    assert label == "ثبت سفارش :"
    assert instruction == "ارسال عدد 1189607 به شماره 100081"



def test_sms_display_removes_quotes_and_uses_plain_ascii_digits():
    from scripts.dayan_short_pipeline import _sms_display_parts

    label, instruction = _sms_display_parts(
        "ثبت سفارش : ارسال عدد 1189607 به شماره 100081"
    )
    assert label == "ثبت سفارش :"
    assert instruction == "ارسال عدد 1189607 به شماره 100081"
    assert all(character not in instruction for character in ("'", '"', "’", "‘"))


def test_persian_and_arabic_indic_digits_are_normalized_without_changing_values():
    from scripts.dayan_short_pipeline import _ascii_digits

    assert _ascii_digits("۱۱۸۹۶۰۷") == "1189607"
    assert _ascii_digits("١١٨٩٦٠٧") == "1189607"
    assert _ascii_digits("٠٩٩۶٢٤٣٩١٥٩") == "09962439159"



def test_sms_cache_fallback_accepts_fresh_exact_product_independent_of_selected_store(tmp_path, monkeypatch):
    import json
    from datetime import datetime, timedelta, timezone
    from scripts import dayan_short_pipeline as pipeline

    now = datetime(2026, 12, 18, 18, 0, tzinfo=timezone.utc)
    cache_path = tmp_path / "sms-cache.json"
    state_path = tmp_path / "state.json"
    cache_path.write_text(json.dumps({
        "49932": {
            "sms_code": "1189607",
            "sms_number": "100081",
            "shop_domain": "irangajet.affdn.ir",
            "verified_at": (now - timedelta(hours=5)).isoformat(),
        }
    }), encoding="utf-8")
    state_path.write_text(json.dumps({
        "review_shorts": [{
            "product_code": "49932",
            "destination": pipeline.TARGET_CHANNEL,
            "sms_code": "1189607",
            "sms_number": "100081",
        }]
    }), encoding="utf-8")
    monkeypatch.setattr(pipeline, "SMS_ORDER_CACHE_FILE", cache_path)
    monkeypatch.setattr(pipeline.engine, "STATE_FILE", state_path)

    result = pipeline._load_verified_sms_order_cache(
        "49932", "another-connected-shop.affdn.ir", now=now
    )
    assert result is not None
    assert result["sms_code"] == "1189607"
    assert result["sms_number"] == "100081"
    assert result["banner_caption"] is None
    assert result["instruction"] == "ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۷ به شماره ۱۰۰۰۸۱"


def test_sms_cache_fallback_rejects_stale_or_unconfirmed_product_code(tmp_path, monkeypatch):
    import json
    from datetime import datetime, timedelta, timezone
    from scripts import dayan_short_pipeline as pipeline

    now = datetime(2026, 12, 18, 18, 0, tzinfo=timezone.utc)
    cache_path = tmp_path / "sms-cache.json"
    state_path = tmp_path / "state.json"
    monkeypatch.setattr(pipeline, "SMS_ORDER_CACHE_FILE", cache_path)
    monkeypatch.setattr(pipeline.engine, "STATE_FILE", state_path)

    def write_cache(verified_at):
        cache_path.write_text(json.dumps({
            "49932": {
                "sms_code": "1189607",
                "sms_number": "100081",
                "shop_domain": "irangajet.affdn.ir",
                "verified_at": verified_at.isoformat(),
            }
        }), encoding="utf-8")

    confirmed_state = {"review_shorts": [{
        "product_code": "49932",
        "destination": pipeline.TARGET_CHANNEL,
        "sms_code": "1189607",
        "sms_number": "100081",
    }]}
    state_path.write_text(json.dumps(confirmed_state), encoding="utf-8")

    write_cache(now - timedelta(hours=25))
    assert pipeline._load_verified_sms_order_cache(
        "49932", "irangajet.affdn.ir", now=now
    ) is None

    write_cache(now - timedelta(hours=1))
    assert pipeline._load_verified_sms_order_cache(
        "49932", "another-connected-shop.affdn.ir", now=now
    ) is not None

    state_path.write_text(json.dumps({
        "review_shorts": [{
            "product_code": "49932",
            "destination": pipeline.TARGET_CHANNEL,
            "sms_code": "0000000",
            "sms_number": "100081",
        }]
    }), encoding="utf-8")
    assert pipeline._load_verified_sms_order_cache(
        "49932", "irangajet.affdn.ir", now=now
    ) is None


def test_only_transient_dayan_authentication_failures_allow_cache_fallback():
    from dayan_engine.auth import DayanAuthenticationError
    from dayan_engine.config import ConfigurationError
    from scripts.dayan_short_pipeline import _is_temporary_auth_failure

    assert _is_temporary_auth_failure(
        DayanAuthenticationError("Dayan sign-in request failed.")
    )
    assert _is_temporary_auth_failure(
        DayanAuthenticationError("Dayan sign-in was not successful (HTTP 503).")
    )
    assert not _is_temporary_auth_failure(
        DayanAuthenticationError("Dayan sign-in was not successful (HTTP 401).")
    )
    assert not _is_temporary_auth_failure(
        DayanAuthenticationError("Dayan sign-in response did not contain the expected token field.")
    )
    assert _is_temporary_auth_failure(ConfigurationError("missing runtime secret"))



def test_caption_includes_full_price_but_omits_features_from_the_owner_template():
    caption = build_short_caption(
        "کفش رسمی مردانه چرم مصنوعی مشکی",
        "ویژگی‌های ویدئو",
        "https://irangajet.affdn.ir/fastcart/49932",
        product_details={
            "discounted_price": "1,739,000 تومان",
            "availability_status": "available",
            "features": ["جنس رویه: چرم مصنوعی", "جنس زیره: Pu"],
        },
        product_code="49932",
        sms_instruction="ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۷ به شماره ۱۰۰۰۸۱",
    )
    assert "💰 قیمت: ۱،۷۳۹،۰۰۰ تومان" in caption
    assert "جنس رویه: چرم مصنوعی" not in caption
    assert "جنس زیره: Pu" not in caption
    assert "📩 ارسال عدد ۱۱۸۹۶۰۷ به شماره ۱۰۰۰۸۱" in caption
    assert "https://irangajet.affdn.ir/fastcart/49932" in caption
    assert "────────────\n\n💳 پرداخت درب منزل" in caption
    assert "🔁 ضمانت مرجوعی\n\n────────────\n\n@OfferChin" in caption
    assert caption.endswith("\n\n")

def test_full_price_formatter_preserves_zeros_and_persian_separators():
    from scripts.dayan_short_pipeline import _format_full_price_toman

    assert _format_full_price_toman(1739000) == "۱،۷۳۹،۰۰۰ تومان"
    assert _format_full_price_toman("2,280,000 تومان") == "۲،۲۸۰،۰۰۰ تومان"
    assert _format_full_price_toman(None) is None
    assert _format_full_price_toman("969") is None


def test_caption_requires_a_price_even_when_source_has_no_price():
    import pytest
    with pytest.raises(RuntimeError, match="recoverable price"):
        build_short_caption(
            "کفش مردانه",
            "",
            "https://irangajet.affdn.ir/fastcart/49932",
            product_details={"availability_status": "unknown"},
            product_code="49932",
            sms_instruction="ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۷ به شماره ۱۰۰۰۸۱",
        )

def test_caption_selects_between_one_and_five_high_value_features():
    from scripts.dayan_short_pipeline import _select_key_product_features

    selected = _select_key_product_features(
        [
            "جنس بدنه: فلز",
            "توان مصرفی: ۴۰۰ وات",
            "ولتاژ ورودی: ۲۲۰ الی ۲۴۰ ولت",
            "ابعاد: ۲۰ در ۳۰ سانتی‌متر",
            "وزن: ۱۲۰۰ گرم",
            "رنگ: مشکی",
            "کیفیت بسیار عالی و بی‌نظیر",
        ],
        ["پرداخت درب منزل", "ضمانت تعویض و برگشت"],
    )
    assert 1 <= len(selected) <= 5
    assert "توان مصرفی: ۴۰۰ وات" in selected
    assert "ولتاژ ورودی: ۲۲۰ الی ۲۴۰ ولت" in selected
    assert "پرداخت درب منزل" not in selected
    assert "ضمانت تعویض و برگشت" not in selected


def test_product_page_specs_are_extracted_from_tables_and_jsonld():
    from scripts import dayan_short_pipeline as pipeline

    page = """
    <html><head><title>هیتر برقی دیواری</title>
    <script type="application/ld+json">
    {
      "@type": "Product",
      "name": "هیتر برقی دیواری",
      "additionalProperty": [
        {"@type": "PropertyValue", "name": "توان مصرفی", "value": "400 وات"}
      ]
    }
    </script></head>
    <body>
      <main>
        <h1>هیتر برقی دیواری</h1>
        <table class="product-specifications">
          <tr><th>جنس بدنه</th><td>فلز و پلاستیک فوق العاده مقاوم</td></tr>
          <tr><th>ولتاژ ورودی</th><td>220 الی 240 ولت</td></tr>
          <tr><th>قیمت</th><td>3،229،000 تومان</td></tr>
          <tr><th>ضمانت</th><td>تعویض و برگشت</td></tr>
        </table>
      </main>
    </body></html>
    """
    details = pipeline.engine.extract_product_details(
        page,
        page_url="https://irangajet.affdn.ir/fastcart/48671",
    )
    assert "توان مصرفی: 400 وات" in details["features"]
    assert "جنس بدنه: فلز و پلاستیک فوق العاده مقاوم" in details["features"]
    assert "ولتاژ ورودی: 220 الی 240 ولت" in details["features"]
    assert not any("قیمت" in item or "ضمانت" in item for item in details["features"])



def test_caption_does_not_require_product_features_and_includes_price():
    caption = build_short_caption(
        "چسب پلی اورتان",
        "",
        "https://irangajet.affdn.ir/fastcart/51808",
        product_details={"discounted_price": 1499000},
        product_code="51808",
        sms_instruction="ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۴ به شماره ۱۰۰۰۸۱",
    )
    assert "چسب پلی اورتان" in caption
    assert "💰 قیمت: ۱،۴۹۹،۰۰۰ تومان" in caption
    assert "ویژگی" not in caption
    assert "💳 پرداخت درب منزل\n🔁 ضمانت مرجوعی" in caption
    assert caption.endswith("\n\n")

def test_caption_preserves_one_visually_blank_final_line_for_telegram():
    caption = build_short_caption(
        "کفش رسمی مردانه چرم مصنوعی مشکی",
        "",
        "https://irangajet.affdn.ir/fastcart/49932",
        product_details={"discounted_price": 1739000},
        product_code="49932",
        sms_instruction="ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۷ به شماره ۱۰۰۰۸۱",
    )
    lines = caption.splitlines()
    assert lines[-4:] == ["────────────", "", "@OfferChin", ""]
    assert caption.endswith("\n\n")


def test_order_terms_video_edit_is_limited_to_explicitly_approved_qa_posts():
    from scripts.dayan_short_pipeline import _is_order_terms_video_target

    assert _is_order_terms_video_target(6, "50713", 21727)
    assert _is_order_terms_video_target(7, "51808", 21729)
    assert _is_order_terms_video_target(8, "49932", 21699)
    assert not _is_order_terms_video_target(6, "51808", 21729)
    assert not _is_order_terms_video_target(7, "49932", 21729)
    assert not _is_order_terms_video_target(8, "51808", 21699)

def test_new_shorts_include_order_terms_by_default_but_existing_media_edits_are_gated():
    from scripts.dayan_short_pipeline import _should_include_order_terms_video

    assert _should_include_order_terms_video(existing_media_edit=False) is True
    assert _should_include_order_terms_video(
        existing_media_edit=True, explicitly_requested=False
    ) is False
    assert _should_include_order_terms_video(
        existing_media_edit=True, explicitly_requested=True
    ) is True


def test_newest_eligible_dayan_video_is_selected_and_photos_are_never_ranked():
    from datetime import datetime, timezone
    from dayan_test_publisher import relay as engine

    now = datetime(2026, 12, 19, tzinfo=timezone.utc)
    posts = [
        {
            "source_message_id": 21764,
            "source_date": "2026-12-03T08:33:03+00:00",
            "video_url": "https://telesco.pe/older.mp4",
            "product_refs": [{"route": "fastcart", "code": "48671"}],
            "source_caption": "گوشی هوشمند پرقدرت با قیمت ویژه و مشخصات عالی",
            "views": 50000,
        },
        {
            "source_message_id": 21765,
            "source_date": "2026-12-03T08:42:57+00:00",
            "video_url": "https://telesco.pe/newer.mp4",
            "product_refs": [{"route": "fastcart", "code": "51792"}],
            "source_caption": "نیم بوت مردانه با طراحی شیک و قیمت اقتصادی",
            "views": 80,
        },
        {
            "source_message_id": 21786,
            "source_date": "2026-12-17T14:57:47+00:00",
            "photo_url": "https://telesco.pe/newest.jpg",
            "product_refs": [{"route": "fastcart", "code": "45757"}],
            "source_caption": "ایرپاد اقتصادی با کیس شارژ و نمایشگر دیجیتال",
            "views": 95,
        },
    ]

    ranked = engine.rank_video_cycle_candidates(posts, {}, now=now)
    chosen, _ = engine.select_next_candidate(ranked, {}, set())

    assert [item["source_message_id"] for item in ranked] == [21765, 21764]
    assert all(item["media_type"] == "video" for item in ranked)
    assert chosen["source_message_id"] == 21765


def test_fallback_video_selection_allows_previously_published_product_codes(monkeypatch):
    from dayan_test_publisher import relay as engine

    expected = (
        {
            "source_message_id": 21724,
            "source_caption": "چراغ قوه کاربردی مدل 48671 و کد 48671",
        },
        {"code": "48671"},
        {"title": "چراغ قوه"},
        None,
    )
    observed = {}

    def fake_select(candidates, overrides, sent_codes, store_base, state, **kwargs):
        observed["allow_published_product_repeats"] = kwargs.get(
            "allow_published_product_repeats"
        )
        observed["preserve_queue_order"] = kwargs.get("preserve_queue_order")
        return expected

    monkeypatch.setattr(engine, "select_next_price_verified_candidate", fake_select)
    result = _select_reusable_video_candidate(
        [{"source_message_id": 21724, "source_caption": expected[0]["source_caption"]}],
        {},
        {"48671"},
        "https://shop.affdn.ir",
        {},
    )

    assert result == expected
    assert observed["allow_published_product_repeats"] is True
    assert observed["preserve_queue_order"] is True


def test_publication_cycle_holds_a_previously_published_source_inside_90_day_cooldown():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    posts = [{
        "source_message_id": 21724,
        "source_date": "2026-12-10T05:03:00+00:00",
        "video_url": "https://telesco.pe/video-21724.mp4",
        "product_refs": [{"route": "fastcart", "code": "48671"}],
    }]
    state = {
        "video_cycle_seen_source_ids": [21724],
        "sent_source_ids": [21724],
        "source_last_published_at": {"21724": "2026-12-10T00:00:00+00:00"},
        "price_rejected_source_ids": [],
        "short_rejected_source_ids": [],
        "price_rejected_product_codes": [],
        "review_shorts": [],
    }

    ranked, reset = _rank_candidates_for_publication_cycle(posts, {}, state, now)

    assert ranked == []
    assert reset is False


def test_archive_replay_keeps_recent_source_clips_out_of_rotation():
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)
    posts = [
        {
            "source_message_id": 21901,
            "source_date": "2026-12-24T08:00:00+00:00",
            "video_url": "https://telesco.pe/recently-published.mp4",
            "product_refs": [{"route": "fastcart", "code": "51366"}],
        },
        {
            "source_message_id": 21902,
            "source_date": "2026-12-24T07:00:00+00:00",
            "video_url": "https://telesco.pe/unpublished-variant.mp4",
            "product_refs": [{"route": "fastcart", "code": "51366"}],
        },
    ]
    state = {
        "review_shorts": [{
            "source_message_id": 21901,
            "product_code": "51366",
            "published_at": (now - timedelta(days=2)).isoformat(),
        }],
        "price_rejected_source_ids": [],
        "short_rejected_source_ids": [],
        "price_rejected_product_codes": [],
    }

    ranked, _ = _rank_candidates_for_publication_cycle(
        posts, {}, state, now, exhaustion_fallback=True
    )

    assert [item["source_message_id"] for item in ranked] == [21902]
    assert ranked[0]["is_source_replay"] is False


def test_archive_continuity_cache_does_not_repeat_a_product_inside_48_hours(monkeypatch):
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)
    posts = [
        {
            "source_message_id": 21911,
            "source_date": "2026-12-24T08:00:00+00:00",
            "video_url": "https://telesco.pe/recent-product.mp4",
            "product_refs": [{"route": "fastcart", "code": "51366"}],
        },
        {
            "source_message_id": 21912,
            "source_date": "2026-12-24T07:00:00+00:00",
            "video_url": "https://telesco.pe/older-product.mp4",
            "product_refs": [{"route": "fastcart", "code": "51367"}],
        },
    ]
    state = {
        "review_shorts": [
            {
                "source_message_id": 21891,
                "product_code": "51366",
                "published_at": (now - timedelta(hours=24)).isoformat(),
            },
            {
                "source_message_id": 21892,
                "product_code": "51367",
                "published_at": (now - timedelta(hours=55)).isoformat(),
            },
        ],
        "price_rejected_source_ids": [],
        "short_rejected_source_ids": [],
        "price_rejected_product_codes": [],
    }
    monkeypatch.setattr(
        pipeline,
        "_fresh_verified_sms_cache_product_codes",
        lambda *_args, **_kwargs: {"51366", "51367"},
    )

    ranked, _ = _rank_candidates_for_publication_cycle(
        posts, {}, state, now, exhaustion_fallback=True
    )

    assert [item["product_refs"][0]["code"] for item in ranked] == ["51367"]
    assert all(item.get("product_repeat_emergency_override") is not True for item in ranked)


def test_archive_emergency_replay_relaxes_source_cooldown_only_after_other_sources_exhaust():
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 12, 24, 9, 0, tzinfo=timezone.utc)
    posts = [{
        "source_message_id": 21921,
        "source_date": "2026-12-24T08:00:00+00:00",
        "video_url": "https://telesco.pe/last-resort-video.mp4",
        "product_refs": [{"route": "fastcart", "code": "51368"}],
    }]
    state = {
        "review_shorts": [{
            "source_message_id": 21921,
            "product_code": "51368",
            "published_at": (now - timedelta(days=2)).isoformat(),
        }],
        "price_rejected_source_ids": [],
        "short_rejected_source_ids": [],
        "price_rejected_product_codes": [],
    }

    ranked, _ = _rank_candidates_for_publication_cycle(
        posts, {}, state, now, exhaustion_fallback=True
    )

    assert [item["source_message_id"] for item in ranked] == [21921]
    assert ranked[0]["is_source_replay"] is True
    assert ranked[0]["product_repeat_emergency_override"] is True
    assert ranked[0]["source_repeat_emergency_override"] is True


def test_publication_cycle_allows_replay_after_90_day_cooldown():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    posts = [{
        "source_message_id": 21724,
        "source_date": "2026-11-10T05:03:00+00:00",
        "video_url": "https://telesco.pe/video-21724.mp4",
        "product_refs": [{"route": "fastcart", "code": "48671"}],
    }]
    state = {
        "video_cycle_seen_source_ids": [21724],
        "sent_source_ids": [21724],
        "source_last_published_at": {"21724": "2026-09-10T00:00:00+00:00"},
        "price_rejected_source_ids": [],
        "short_rejected_source_ids": [],
        "price_rejected_product_codes": [],
        "review_shorts": [],
    }

    ranked, reset = _rank_candidates_for_publication_cycle(posts, {}, state, now)

    assert reset is False
    assert [item["source_message_id"] for item in ranked] == [21724]
    assert ranked[0]["is_source_replay"] is True


def test_archive_exhaustion_fallback_restarts_oldest_archive_inside_repeat_cooldowns():
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    posts = [
        {
            "source_message_id": 21724,
            "video_url": "https://telesco.pe/older-archive-video.mp4",
            "product_refs": [{"route": "fastcart", "code": "48671"}],
        },
        {
            "source_message_id": 21725,
            "video_url": "https://telesco.pe/newer-archive-video.mp4",
            "product_refs": [{"route": "fastcart", "code": "51792"}],
        },
    ]
    state = {
        "sent_source_ids": [21724, 21725],
        "sent_product_codes": ["48671", "51792"],
        "source_last_published_at": {
            "21724": (now - timedelta(days=5)).isoformat(),
            "21725": (now - timedelta(days=2)).isoformat(),
        },
        "product_last_published_at": {
            "48671": (now - timedelta(days=5)).isoformat(),
            "51792": (now - timedelta(days=2)).isoformat(),
        },
        "price_rejected_source_ids": [],
        "short_rejected_source_ids": [],
        "content_rejected_source_ids": [],
        "price_rejected_product_codes": [],
        "review_shorts": [],
    }

    normal, reset = _rank_candidates_for_publication_cycle(posts, {}, state, now)
    assert normal == []
    assert reset is False

    restarted, reset = _rank_candidates_for_publication_cycle(
        posts, {}, state, now, exhaustion_fallback=True
    )

    assert reset is True
    # Emergency recovery selects one product group, not every separate product.
    assert [item["source_message_id"] for item in restarted] == [21724]
    assert all(item["is_source_replay"] for item in restarted)
    assert all(item["allow_same_source_fingerprint_replay"] for item in restarted)
    assert all(item["archive_cycle_replay"] for item in restarted)
    assert all(item["product_repeat_emergency_override"] for item in restarted)


def test_unpublished_source_still_precedes_replays_in_archive_fallback():
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    posts = [
        {
            "source_message_id": 21724,
            "video_url": "https://telesco.pe/previously-published.mp4",
            "product_refs": [{"route": "fastcart", "code": "48671"}],
        },
        {
            "source_message_id": 21800,
            "video_url": "https://telesco.pe/never-published.mp4",
            "product_refs": [{"route": "fastcart", "code": "51792"}],
        },
    ]
    state = {
        "source_last_published_at": {
            "21724": (now - timedelta(days=3)).isoformat(),
        },
        "product_last_published_at": {
            "48671": (now - timedelta(days=3)).isoformat(),
        },
        "sent_source_ids": [21724],
        "sent_product_codes": ["48671"],
        "price_rejected_source_ids": [],
        "short_rejected_source_ids": [],
        "content_rejected_source_ids": [],
        "price_rejected_product_codes": [],
        "review_shorts": [],
    }

    ranked, _ = _rank_candidates_for_publication_cycle(
        posts, {}, state, now, exhaustion_fallback=True
    )

    # A fresh product must be preferred; a recent product stays in cooldown.
    assert [item["source_message_id"] for item in ranked] == [21800]
    assert ranked[0]["is_source_replay"] is False
    assert not ranked[0].get("product_repeat_emergency_override")


def test_archive_fallback_rechecks_transient_price_and_alignment_rejections(monkeypatch):
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    posts = [{
        "source_message_id": 21724,
        "video_url": "https://telesco.pe/recheckable-archive-video.mp4",
        "product_refs": [{"route": "fastcart", "code": "48671"}],
    }]
    state = {
        "source_last_published_at": {
            "21724": (now - timedelta(days=3)).isoformat(),
        },
        "product_last_published_at": {
            "48671": (now - timedelta(days=3)).isoformat(),
        },
        "content_rejected_source_ids": [21724],
        "price_rejected_source_ids": [21724],
        "price_rejected_product_codes": ["48671"],
        "short_rejected_source_ids": [],
        "review_shorts": [],
    }

    ranked, _ = _rank_candidates_for_publication_cycle(
        posts, {}, state, now, exhaustion_fallback=True
    )

    assert [item["source_message_id"] for item in ranked] == [21724]
    assert ranked[0]["archive_cycle_recheck"] is True
    # Preparing a standby queue must not clear rejections while normal
    # publication can still succeed.
    assert state["content_rejected_source_ids"] == [21724]
    assert state["price_rejected_source_ids"] == [21724]
    assert state["price_rejected_product_codes"] == ["48671"]

    expected = (
        ranked[0],
        {"code": "48671"},
        {"title": "چراغ قوه"},
        None,
    )
    observed = {}

    def fake_select(candidates, overrides, sent_codes, store_base, selection_state, **kwargs):
        observed["selection_state"] = selection_state
        return expected

    monkeypatch.setattr(pipeline.engine, "select_next_price_verified_candidate", fake_select)
    monkeypatch.setattr(
        pipeline,
        "_validate_source_product_alignment",
        lambda *_args, **_kwargs: (True, "ok"),
    )
    selected = pipeline._select_reusable_video_candidate(
        ranked,
        {},
        {"48671"},
        "https://shop.affdn.ir",
        state,
        recheck_archive_rejections=True,
    )

    assert selected == expected
    assert observed["selection_state"] is state
    assert ranked[0]["archive_cycle_recheck"] is False
    assert state["content_rejected_source_ids"] == []
    assert state["price_rejected_source_ids"] == []
    assert state["price_rejected_product_codes"] == []


def test_archive_fallback_resumes_after_24_candidate_recheck_window():
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    posts = [{
        "source_message_id": 21724,
        "video_url": "https://telesco.pe/recheck-window-video.mp4",
        "product_refs": [{"route": "fastcart", "code": "48671"}],
    }]
    state = {
        "source_last_published_at": {
            "21724": (now - timedelta(days=3)).isoformat(),
        },
        "product_last_published_at": {
            "48671": (now - timedelta(days=3)).isoformat(),
        },
        "archive_recheck_started_at": (now - timedelta(hours=12)).isoformat(),
        "price_rejected_source_ids": [21724],
        "price_rejected_product_codes": ["48671"],
        "content_rejected_source_ids": [21724],
        "short_rejected_source_ids": [],
        "review_shorts": [],
    }

    current_pass, _ = _rank_candidates_for_publication_cycle(
        posts, {}, state, now, exhaustion_fallback=True
    )
    # Historical OCR/title/clip rejections no longer suppress approved source videos.
    assert [item["source_message_id"] for item in current_pass] == [21724]
    assert current_pass[0]["archive_cycle_recheck"] is False

    state["archive_recheck_started_at"] = (now - timedelta(hours=25)).isoformat()
    next_pass, _ = _rank_candidates_for_publication_cycle(
        posts, {}, state, now, exhaustion_fallback=True
    )

    assert [item["source_message_id"] for item in next_pass] == [21724]
    assert next_pass[0]["archive_cycle_recheck"] is True
    # The daily archive recheck marker remains independent of source eligibility.
    assert state["price_rejected_source_ids"] == [21724]
    assert state["price_rejected_product_codes"] == ["48671"]


def test_archive_fallback_preserves_short_clip_and_unresolved_destination_holds():
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    posts = [
        {
            "source_message_id": 21724,
            "video_url": "https://telesco.pe/short-archive-video.mp4",
            "product_refs": [{"route": "fastcart", "code": "48671"}],
        },
        {
            "source_message_id": 21725,
            "video_url": "https://telesco.pe/unresolved-archive-video.mp4",
            "product_refs": [{"route": "fastcart", "code": "51792"}],
        },
    ]
    state = {
        "source_last_published_at": {
            "21724": (now - timedelta(days=3)).isoformat(),
            "21725": (now - timedelta(days=4)).isoformat(),
        },
        "short_rejected_source_ids": [21724],
        "rubino_unresolved_product_codes": ["51792"],
        "price_rejected_source_ids": [],
        "content_rejected_source_ids": [],
        "price_rejected_product_codes": [],
        "review_shorts": [],
    }

    ranked, _ = _rank_candidates_for_publication_cycle(
        posts, {}, state, now, exhaustion_fallback=True
    )

    # The old short-clip quality gate is removed for already reviewed source videos.
    # An unresolved Rubino receipt still quarantines only that exact product.
    assert [item["source_message_id"] for item in ranked] == [21724]


def test_archive_replay_ignores_own_fingerprint_but_not_cross_post_duplicate(monkeypatch, tmp_path):
    import pytest

    fingerprint = {
        "algorithm": pipeline.ALGORITHM if hasattr(pipeline, "ALGORITHM") else "phash32x32_8x8_v1",
        "sha256": "same-video-bytes",
        "frame_hashes": ["0000000000000000"] * 5,
    }
    monkeypatch.setattr(pipeline, "compute_video_fingerprint", lambda *_args, **_kwargs: fingerprint)
    same_source_state = {
        "video_fingerprint_history": [{
            "source_message_id": 21724,
            "product_code": "48671",
            "fingerprint": fingerprint,
        }]
    }

    replay = pipeline._fingerprint_source_video(
        tmp_path / "archive.mp4",
        12.0,
        same_source_state,
        21724,
        allow_same_source_replay=True,
    )
    assert replay == fingerprint

    cross_post_state = {
        "video_fingerprint_history": [
            {"source_message_id": 21724, "fingerprint": fingerprint},
            {"source_message_id": 21800, "fingerprint": fingerprint},
        ]
    }
    with pytest.raises(pipeline.DuplicateSourceVideoError):
        pipeline._fingerprint_source_video(
            tmp_path / "archive.mp4",
            12.0,
            cross_post_state,
            21724,
            allow_same_source_replay=True,
        )


def test_never_published_source_videos_precede_eligible_replays():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    posts = [
        {
            "source_message_id": 21800,
            "source_date": "2026-11-01T05:03:00+00:00",
            "video_url": "https://telesco.pe/new-unpublished.mp4",
            "product_refs": [{"route": "fastcart", "code": "48671"}],
        },
        {
            "source_message_id": 21900,
            "source_date": "2026-10-01T05:03:00+00:00",
            "video_url": "https://telesco.pe/old-published.mp4",
            "product_refs": [{"route": "fastcart", "code": "51792"}],
        },
    ]
    state = {
        "sent_source_ids": [21900],
        "source_last_published_at": {"21900": "2026-09-10T00:00:00+00:00"},
        "price_rejected_source_ids": [],
        "short_rejected_source_ids": [],
        "price_rejected_product_codes": [],
        "review_shorts": [],
    }

    ranked, _ = _rank_candidates_for_publication_cycle(posts, {}, state, now)

    assert [item["source_message_id"] for item in ranked] == [21800, 21900]
    assert ranked[0]["is_source_replay"] is False
    assert ranked[1]["is_source_replay"] is True

def test_publication_cycle_accepts_a_new_source_for_a_previously_published_product():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    posts = [
        {
            "source_message_id": 21724,
            "source_date": "2026-12-10T05:03:00+00:00",
            "video_url": "https://telesco.pe/old-source.mp4",
            "product_refs": [{"route": "fastcart", "code": "48671"}],
        },
        {
            "source_message_id": 21800,
            "source_date": "2026-12-19T08:10:00+00:00",
            "video_url": "https://telesco.pe/new-source.mp4",
            "product_refs": [{"route": "fastcart", "code": "48671"}],
        },
    ]
    state = {
        "video_cycle_number": 2,
        "video_cycle_seen_source_ids": [21724],
        "video_cycle_seen_product_codes": ["48671"],
        "sent_source_ids": [21724],
        "short_rejected_source_ids": [],
        "price_rejected_source_ids": [],
        "price_rejected_product_codes": [],
    }

    ranked, reset = _rank_candidates_for_publication_cycle(posts, {}, state, now)

    assert reset is False
    assert [item["source_message_id"] for item in ranked] == [21800]


def test_video_candidates_can_include_multiple_source_clips_per_product_without_product_cooldown():
    from datetime import datetime, timezone
    from dayan_test_publisher import relay as engine

    now = datetime(2026, 12, 19, tzinfo=timezone.utc)
    posts = [
        {
            "source_message_id": 21724,
            "source_date": "2026-11-25T05:03:00+00:00",
            "video_url": "https://telesco.pe/older-long-video.mp4",
            "product_refs": [{"route": "fastcart", "code": "48671"}],
        },
        {
            "source_message_id": 21757,
            "source_date": "2026-12-03T08:10:00+00:00",
            "video_url": "https://telesco.pe/newer-clip-a.mp4",
            "product_refs": [{"route": "fastcart", "code": "51635"}],
        },
        {
            "source_message_id": 21759,
            "source_date": "2026-12-03T08:20:00+00:00",
            "video_url": "https://telesco.pe/newer-clip-b.mp4",
            "product_refs": [{"route": "fastcart", "code": "51635"}],
        },
        {
            "source_message_id": 21762,
            "source_date": "2026-12-03T08:22:35+00:00",
            "video_url": "https://telesco.pe/newest-clip.mp4",
            "product_refs": [{"route": "fastcart", "code": "51240"}],
        },
        {
            "source_message_id": 21765,
            "source_date": "2026-12-03T08:42:57+00:00",
            "video_url": "https://telesco.pe/already-published.mp4",
            "product_refs": [{"route": "fastcart", "code": "51792"}],
        },
    ]

    ranked = engine.rank_video_cycle_candidates(
        posts,
        {},
        cycle_seen_source_ids=[21765],
        cycle_seen_product_codes=[],
        now=now,
    )

    assert [item["source_message_id"] for item in ranked] == [
        21762, 21759, 21757, 21724
    ]

    # Once a source file is confirmed to be a micro-clip, it is not retried.
    ranked_after_short_clip_rejection = engine.rank_video_cycle_candidates(
        posts,
        {},
        cycle_seen_source_ids=[21765],
        cycle_seen_product_codes=[],
        rejected_source_ids=[21759],
        now=now,
    )
    assert [item["source_message_id"] for item in ranked_after_short_clip_rejection] == [
        21762, 21757, 21724
    ]
    assert [engine.resolve_product_ref(item, {})["code"] for item in ranked] == [
        "51240", "51635", "51635", "48671"
    ]


def test_out_of_stock_dayan_video_remains_publishable_when_live_price_exists(monkeypatch):
    from datetime import datetime
    from dayan_test_publisher import relay as engine

    candidate = {
        "source_message_id": 21820,
        "source_date": datetime.now(engine.TIMEZONE).isoformat(),
        "video_url": "https://telesco.pe/recent-unknown-stock.mp4",
        "media_type": "video",
        "product_refs": [{"route": "fastcart", "code": "51808"}],
        "source_caption": "معرفی محصول جدید",
    }
    details = {
        "page_found": True,
        "title": "محصول دارای صفحهٔ فعال",
        "original_price": 2059000,
        "discounted_price": 1569000,
        "availability_status": "out_of_stock",
        "availability_source": "schema_org",
    }
    monkeypatch.setattr(engine, "fetch_product_details", lambda _url: dict(details))
    def unexpected_creative_ocr(*_args, **_kwargs):
        raise AssertionError("Trusted Dayan source videos must not be rechecked with creative OCR.")

    monkeypatch.setattr(engine, "check_source_media_prices", unexpected_creative_ocr)

    chosen, product_ref, live, _ = engine.select_next_price_verified_candidate(
        [candidate], {}, set(), "https://irangajet.affdn.ir",
        {"product_availability_cache": {}},
        allow_published_product_repeats=True,
    )

    assert chosen["source_message_id"] == 21820
    assert product_ref["code"] == "51808"
    assert live["availability_status"] == "unknown"
    assert live["source_details_trusted"] is True
    assert chosen["stock_confidence"] == "dayan_source_channel_trusted"


def test_missing_live_price_does_not_defer_trusted_source_videos(monkeypatch):
    from dayan_test_publisher import relay as engine

    candidates = [
        {"source_message_id": 21821, "video_url": "https://telesco.pe/a.mp4",
         "product_refs": [{"route": "fastcart", "code": "51808"}],
         "source_caption": "محصول آزمایشی مدل 51808"},
        {"source_message_id": 21820, "video_url": "https://telesco.pe/b.mp4",
         "product_refs": [{"route": "fastcart", "code": "51808"}],
         "source_caption": "محصول آزمایشی مدل 51808"},
    ]
    def unexpected_live_lookup(_url):
        raise AssertionError("Trusted source videos must not require a live product lookup.")
    monkeypatch.setattr(engine, "fetch_product_details", unexpected_live_lookup)
    state = {"product_price_backoff": {}}
    chosen, ref, details, _ = engine.select_next_price_verified_candidate(
        candidates, {}, set(), "https://irangajet.affdn.ir", state,
        allow_published_product_repeats=True,
        preserve_queue_order=True,
    )
    assert chosen["source_message_id"] == 21821
    assert ref["code"] == "51808"
    assert details["title"] == "محصول آزمایشی مدل 51808"
    assert details["source_details_trusted"] is True
    assert engine.active_price_lookup_backoff_codes(state) == set()


def test_sms_fallback_excludes_all_videos_for_a_product_without_verified_banner():
    from scripts import dayan_short_pipeline as pipeline

    candidates = [
        {"source_message_id": 21820, "product_refs": [{"route": "fastcart", "code": "39833"}]},
        {"source_message_id": 21819, "product_refs": [{"route": "fastcart", "code": "39833"}]},
        {"source_message_id": 21818, "product_refs": [{"route": "fastcart", "code": "51808"}]},
    ]
    remaining = pipeline._without_unavailable_sms_products(
        candidates, {}, {"39833"}
    )

    assert [item["source_message_id"] for item in remaining] == [21818]
    assert all(
        pipeline.engine.resolve_product_ref(item, {})["code"] != "39833"
        for item in remaining
    )


def test_sms_fallback_candidate_helper_tries_next_distinct_product(monkeypatch):
    from scripts import dayan_short_pipeline as pipeline

    candidates = [
        {"source_message_id": 21819, "product_refs": [{"route": "fastcart", "code": "39833"}]},
        {"source_message_id": 21818, "product_refs": [{"route": "fastcart", "code": "51808"}]},
    ]
    observed = {}

    def fake_select(remaining, overrides, sent_codes, store_base, state, **kwargs):
        observed["remaining"] = [item["source_message_id"] for item in remaining]
        observed["archive_recheck"] = kwargs.get("recheck_archive_rejections", False)
        return remaining[0], {"route": "fastcart", "code": "51808"}, {"title": "Product"}, None

    monkeypatch.setattr(pipeline, "_select_reusable_video_candidate", fake_select)
    chosen, ref, details, _, rest = pipeline._select_next_sms_eligible_candidate(
        candidates, {}, set(), "https://irangajet.affdn.ir", {},
        {"39833"},
    )

    assert observed["remaining"] == [21818]
    assert chosen["source_message_id"] == 21818
    assert ref["code"] == "51808"
    assert details["title"] == "Product"
    assert rest == []


def test_sms_fallback_preserves_newest_first_order_over_cached_sms(monkeypatch):
    from scripts import dayan_short_pipeline as pipeline

    candidates = [
        {"source_message_id": 21819, "product_refs": [{"route": "fastcart", "code": "39833"}]},
        {"source_message_id": 21818, "product_refs": [{"route": "fastcart", "code": "51808"}]},
    ]
    observed = {}
    monkeypatch.setattr(pipeline, "_fresh_verified_sms_cache_product_codes", lambda *a, **k: {"51808"})

    def fake_reusable(queue, overrides, sent_codes, store_base, state, **kwargs):
        observed["queue"] = [item["source_message_id"] for item in queue]
        observed["budget"] = kwargs.get("selection_budget")
        return queue[0], queue[0]["product_refs"][0], {"title": "Newest product"}, None

    monkeypatch.setattr(pipeline, "_select_reusable_video_candidate", fake_reusable)
    chosen, ref, details, _, rest = pipeline._select_next_sms_eligible_candidate(
        candidates, {}, set(), "https://irangajet.affdn.ir", {}, set(),
    )
    assert observed["queue"] == [21819, 21818]
    assert chosen["source_message_id"] == 21819
    assert ref["code"] == "39833"
    assert details["title"] == "Newest product"
    assert [item["source_message_id"] for item in rest] == [21818]

def test_historical_sms_code_can_be_reused_only_for_the_exact_product(tmp_path, monkeypatch):
    from scripts import dayan_short_pipeline as pipeline

    cache = tmp_path / "sms-cache.json"
    cache.write_text(json.dumps({
        "12345": {
            "sms_code": "1189602",
            "sms_number": "100081",
            "shop_domain": "irangajet.affdn.ir",
            "verified_at": "2020-01-01T00:00:00+00:00",
        },
    }), encoding="utf-8")
    monkeypatch.setattr(pipeline, "SMS_ORDER_CACHE_FILE", cache)

    history = {
        "review_shorts": [{
            "product_code": "12346",
            "sms_code": "1189603",
            "sms_number": "100081",
        }],
        "test_publications": [],
    }
    cached = pipeline._historical_sms_order_for_product("12345", history)
    historical = pipeline._historical_sms_order_for_product("12346", history)

    assert cached["sms_code"] == "1189602"
    assert historical["sms_code"] == "1189603"
    assert pipeline._historical_sms_order_for_product("12347", history) is None


def test_sms_budget_fallback_selects_first_remaining_exact_cached_video(monkeypatch):
    candidates = [
        {
            "source_message_id": 100,
            "source_video_available": True,
            "product_refs": [{"route": "fastcart", "code": "41904"}],
        },
        {
            "source_message_id": 99,
            "source_video_available": True,
            "product_refs": [{"route": "fastcart", "code": "42586"}],
        },
        {
            "source_message_id": 98,
            "source_video_available": True,
            "product_refs": [{"route": "fastcart", "code": "41291"}],
        },
    ]
    monkeypatch.setattr(
        pipeline,
        "_historical_sms_order_for_product",
        lambda code, _state: (
            {
                "sms_code": "1190397",
                "sms_number": "100081",
                "instruction": "ثبت سفارش : ارسال عدد ۱۱۹۰۳۹۷ به شماره ۱۰۰۰۸۱",
                "banner_caption": None,
            }
            if code == "42586" else None
        ),
    )

    chosen, product_ref, order = pipeline._first_sms_cached_video_candidate(
        candidates, {}, {}
    )

    assert chosen["source_message_id"] == 99
    assert product_ref["code"] == "42586"
    assert order["sms_code"] == "1190397"
    assert order["sms_number"] == "100081"


def test_exact_sms_cache_requeues_only_unpublished_product_groups_marked_seen_after_failure(tmp_path, monkeypatch):
    from scripts import dayan_short_pipeline as pipeline

    cache = tmp_path / "sms-cache.json"
    cache.write_text(json.dumps({
        "42586": {
            "sms_code": "1190397",
            "sms_number": "100081",
            "shop_domain": "irangajet.affdn.ir",
            "verified_at": "2026-12-26T04:35:13+00:00",
        },
    }), encoding="utf-8")
    monkeypatch.setattr(pipeline, "SMS_ORDER_CACHE_FILE", cache)

    posts = [
        {
            "source_message_id": 20466,
            "source_video_available": True,
            "product_refs": [{"route": "fastcart", "code": "42586"}],
        },
        {
            "source_message_id": 20425,
            "source_video_available": True,
            "product_refs": [{"route": "fastcart", "code": "42586"}],
        },
        {
            "source_message_id": 21765,
            "source_video_available": True,
            "product_refs": [{"route": "fastcart", "code": "51792"}],
        },
        {
            "source_message_id": 20424,
            "source_video_available": True,
            "product_refs": [{"route": "fastcart", "code": "42587"}],
        },
    ]
    state = {
        "sent_source_ids": [21765],
        "sent_product_codes": ["51792"],
        "product_last_published_at": {"51792": "2026-12-26T07:58:30+03:30"},
        "video_cycle_seen_source_ids": [20466, 20425, 21765, 20424],
        "video_cycle_seen_product_codes": ["42586", "51792", "42587"],
        "review_shorts": [],
        "test_publications": [],
    }

    result = pipeline._requeue_verified_sms_unpublished_video_groups(posts, {}, state)

    assert result["product_codes"] == {"42586"}
    assert result["source_ids"] == {20466, 20425}
    assert state["video_cycle_seen_product_codes"] == ["51792", "42587"]
    assert state["video_cycle_seen_source_ids"] == [21765, 20424]


def test_live_product_sms_code_is_used_before_source_caption_or_history(monkeypatch):
    from scripts import dayan_short_pipeline as pipeline

    observed = []
    monkeypatch.setattr(
        pipeline, "_historical_sms_order_for_product",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("history should not be needed")),
    )
    def live_lookup(product_code, store_base):
        observed.append((product_code, store_base))
        return {
            "sms_code": "7654321",
            "sms_number": "100081",
            "instruction": "ثبت سفارش : ارسال عدد 7654321 به شماره 100081",
            "banner_caption": "exact product SMS banner",
        }
    monkeypatch.setattr(pipeline, "fetch_sms_order_details", live_lookup)

    order = pipeline._resolve_sms_order_for_product(
        "12345",
        "نام محصول\\nارسال عدد 1189602 به شماره 100081",
        {},
        "https://irangajet.affdn.ir",
    )
    assert observed == [("12345", "https://irangajet.affdn.ir")]
    assert order["sms_code"] == "7654321"
    assert order["sms_number"] == "100081"


def test_owner_publication_cycle_resets_to_newest_video_when_exhausted():
    from datetime import datetime, timezone
    from scripts import dayan_short_pipeline as pipeline

    now = datetime(2026, 12, 26, 6, 0, tzinfo=timezone.utc)
    posts = [
        {
            "source_message_id": 300,
            "source_date": "2026-12-26T05:30:00+00:00",
            "video_url": "https://example.test/300.mp4",
            "product_refs": [{"route": "fastcart", "code": "12345"}],
        },
        {
            "source_message_id": 299,
            "source_date": "2026-12-26T05:00:00+00:00",
            "video_url": "https://example.test/299.mp4",
            "product_refs": [{"route": "fastcart", "code": "12346"}],
        },
    ]
    state = {
        "video_cycle_seen_source_ids": [300, 299],
        "video_cycle_seen_product_codes": ["12345", "12346"],
        "video_cycle_number": 2,
    }

    ranked, reset = pipeline._rank_owner_publication_cycle(posts, {}, state, now)

    assert reset is True
    assert ranked[0]["source_message_id"] == 300
    assert state["video_cycle_seen_source_ids"] == []
    assert state["video_cycle_seen_product_codes"] == []
    assert state["video_cycle_number"] == 3


def test_owner_publication_cycle_excludes_silent_sources_when_restarting():
    from datetime import datetime, timezone
    from scripts import dayan_short_pipeline as pipeline

    now = datetime(2026, 12, 26, 6, 0, tzinfo=timezone.utc)
    posts = [
        {
            "source_message_id": 303,
            "source_date": "2026-12-26T05:55:00+00:00",
            "video_url": "https://example.test/303-silent.mp4",
            "product_refs": [{"route": "fastcart", "code": "12347"}],
        },
        {
            "source_message_id": 302,
            "source_date": "2026-12-26T05:30:00+00:00",
            "video_url": "https://example.test/302.mp4",
            "product_refs": [{"route": "fastcart", "code": "12345"}],
        },
        {
            "source_message_id": 301,
            "source_date": "2026-12-26T05:00:00+00:00",
            "video_url": "https://example.test/301.mp4",
            "product_refs": [{"route": "fastcart", "code": "12346"}],
        },
    ]
    state = {
        "video_cycle_seen_source_ids": [302, 301],
        "video_cycle_seen_product_codes": ["12345", "12346"],
        "video_cycle_number": 6,
        "silent_audio_rejected_source_ids": [303],
    }

    ranked, reset = pipeline._rank_owner_publication_cycle(posts, {}, state, now)

    assert reset is True
    assert [item["source_message_id"] for item in ranked] == [302, 301]
    assert 303 not in [item["source_message_id"] for item in ranked]
    assert state["silent_audio_rejected_source_ids"] == [303]
    assert state["video_cycle_number"] == 7


def test_owner_publication_cycle_does_not_reset_when_only_silent_sources_remain():
    from datetime import datetime, timezone
    from scripts import dayan_short_pipeline as pipeline

    now = datetime(2026, 12, 26, 6, 0, tzinfo=timezone.utc)
    posts = [{
        "source_message_id": 303,
        "source_date": "2026-12-26T05:55:00+00:00",
        "video_url": "https://example.test/303-silent.mp4",
        "product_refs": [{"route": "fastcart", "code": "12347"}],
    }]
    state = {
        "video_cycle_seen_source_ids": [302],
        "video_cycle_seen_product_codes": ["12345"],
        "video_cycle_number": 7,
        "silent_audio_rejected_source_ids": [303],
    }

    ranked, reset = pipeline._rank_owner_publication_cycle(posts, {}, state, now)

    assert ranked == []
    assert reset is False
    assert state["video_cycle_number"] == 7
    assert state["video_cycle_seen_source_ids"] == [302]
    assert state["video_cycle_seen_product_codes"] == ["12345"]


def test_owner_publication_cycle_temporarily_skips_unverified_audio_sources():
    from datetime import datetime, timedelta, timezone
    from scripts import dayan_short_pipeline as pipeline

    now = datetime(2026, 12, 26, 6, 0, tzinfo=timezone.utc)
    posts = [
        {
            "source_message_id": 303,
            "source_date": "2026-12-26T05:55:00+00:00",
            "video_url": "https://example.test/303-unverified.mp4",
            "product_refs": [{"route": "fastcart", "code": "12347"}],
        },
        {
            "source_message_id": 302,
            "source_date": "2026-12-26T05:30:00+00:00",
            "video_url": "https://example.test/302.mp4",
            "product_refs": [{"route": "fastcart", "code": "12345"}],
        },
    ]
    state = {
        "video_cycle_number": 2,
        "audio_inspection_backoff": {
            "303": (now - timedelta(hours=2)).isoformat(),
        },
    }

    ranked, reset = pipeline._rank_owner_publication_cycle(posts, {}, state, now)

    assert reset is False
    assert [item["source_message_id"] for item in ranked] == [302]


def test_owner_publication_cycle_skips_product_groups_already_used_this_cycle():
    from datetime import datetime, timezone
    from scripts import dayan_short_pipeline as pipeline

    now = datetime(2026, 12, 26, 6, 0, tzinfo=timezone.utc)
    posts = [
        {
            "source_message_id": 310,
            "source_date": "2026-12-26T05:50:00+00:00",
            "video_url": "https://example.test/310.mp4",
            "product_refs": [{"route": "fastcart", "code": "12345"}],
        },
        {
            "source_message_id": 309,
            "source_date": "2026-12-26T05:40:00+00:00",
            "video_url": "https://example.test/309.mp4",
            "product_refs": [{"route": "fastcart", "code": "12346"}],
        },
    ]
    state = {
        "video_cycle_seen_source_ids": [310],
        "video_cycle_seen_product_codes": ["12345"],
        "video_cycle_number": 4,
    }

    ranked, reset = pipeline._rank_owner_publication_cycle(posts, {}, state, now)

    assert reset is False
    assert [item["source_message_id"] for item in ranked] == [309]


def test_sms_fallback_shares_the_publication_price_selection_budget(monkeypatch):
    from scripts import dayan_short_pipeline as pipeline

    candidate = {
        "source_message_id": 21817,
        "product_refs": [{"route": "fastcart", "code": "51809"}],
    }
    monkeypatch.setattr(
        pipeline, "_fresh_verified_sms_cache_product_codes",
        lambda state, now=None: set(),
    )
    observed = {}

    def fake_reusable(remaining, overrides, sent_codes, store_base, state, **kwargs):
        observed["budget"] = kwargs.get("selection_budget")
        observed["budget"]["used"] += 1
        return candidate, candidate["product_refs"][0], {"title": "Product"}, None

    monkeypatch.setattr(pipeline, "_select_reusable_video_candidate", fake_reusable)
    budget = {"used": 10, "limit": 24}
    chosen, ref, details, _, rest = pipeline._select_next_sms_eligible_candidate(
        [candidate], {}, set(), "https://irangajet.affdn.ir", {}, set(),
        selection_budget=budget,
    )

    assert chosen["source_message_id"] == 21817
    assert ref["code"] == "51809"
    assert details["title"] == "Product"
    assert rest == []
    assert observed["budget"] is budget
    assert budget["used"] == 11



def test_price_verified_selector_can_reuse_product_code_for_new_source_video(monkeypatch):
    from dayan_test_publisher import relay as engine

    candidate = {
        "source_message_id": 21724,
        "video_url": "https://telesco.pe/new-source-video.mp4",
        "media_type": "video",
        "product_refs": [{"route": "fastcart", "code": "48671"}],
        "source_caption": "بخاری برقی مدل 48671",
    }
    product_details = {
        "page_found": True,
        "title": "بخاری برقی",
        "original_price": 2999000,
        "discounted_price": 1999000,
        "availability_status": "in_stock",
        "availability_source": "unit_test",
    }
    monkeypatch.setattr(engine, "fetch_product_details", lambda url: dict(product_details))
    monkeypatch.setattr(
        engine,
        "check_source_media_prices",
        lambda item, details: {
            "ok": True, "status": "match",
            "image_prices": [], "page_prices": [1999000, 2999000],
        },
    )

    chosen, product_ref, details, _ = engine.select_next_price_verified_candidate(
        [candidate],
        {},
        {"48671"},  # Product was published before, but this source message was not.
        "https://shop.affdn.ir",
        {},
        allow_published_product_repeats=True,
    )

    assert chosen["source_message_id"] == 21724
    assert product_ref["code"] == "48671"
    assert details["title"] == "بخاری برقی مدل 48671"


def test_probe_duration_has_no_lower_or_upper_time_threshold(monkeypatch, tmp_path):
    import pytest
    from scripts import dayan_short_pipeline as pipeline

    media = tmp_path / "source.mp4"
    media.write_bytes(b"fake")

    monkeypatch.setattr(pipeline, "_run", lambda *args, **kwargs: "0.8")
    assert pipeline._probe_duration(media) == 0.8

    monkeypatch.setattr(pipeline, "_run", lambda *args, **kwargs: "137.5")
    assert pipeline._probe_duration(media) == 137.5

    monkeypatch.setattr(pipeline, "_run", lambda *args, **kwargs: "0")
    with pytest.raises(RuntimeError, match="positive duration"):
        pipeline._probe_duration(media)




def test_probe_video_dimensions_uses_structured_ffprobe_fallback(monkeypatch, tmp_path):
    media = tmp_path / "source.mp4"
    media.write_bytes(b"test")

    calls = []

    def fake_run(args, timeout=None):
        calls.append(args)
        output_format = args[args.index("-of") + 1]
        if output_format == "csv=s=x:p=0":
            return "N/A"
        if output_format == "json":
            return json.dumps({
                "streams": [{"codec_type": "video", "width": 1080, "height": 1920}]
            })
        raise AssertionError("Decoded-frame fallback should not be required.")

    monkeypatch.setattr(pipeline, "_run", fake_run)
    assert pipeline._probe_video_dimensions(media) == (1080, 1920)
    assert len(calls) == 2


def test_source_duration_has_no_content_quality_minimum():
    import pytest
    from scripts import dayan_short_pipeline as pipeline

    assert pipeline.MIN_SOURCE_DURATION_SECONDS == 0.0
    assert pipeline._validate_source_duration(0.8) == 0.8
    assert pipeline._validate_source_duration(5.0) == 5.0
    assert pipeline._validate_source_duration(10.0) == 10.0
    assert pipeline._validate_source_duration(137.5) == 137.5

    with pytest.raises(RuntimeError, match="positive finite duration"):
        pipeline._validate_source_duration(0.0)


def test_rendered_duration_guard_blocks_material_truncation():
    import pytest
    from scripts import dayan_short_pipeline as pipeline

    assert pipeline._validate_rendered_duration(24.0, 24.0) == 24.0
    assert pipeline._validate_rendered_duration(24.0, 23.5) == 23.5

    with pytest.raises(RuntimeError, match="materially shorter than its source"):
        pipeline._validate_rendered_duration(24.0, 7.0)

    with pytest.raises(RuntimeError, match="positive finite duration"):
        pipeline._validate_rendered_duration(24.0, 0.0)


def test_publication_cadence_uses_fixed_40_minute_minimum_and_previous_runtime_lead(monkeypatch):
    from datetime import datetime, timedelta
    from dayan_test_publisher import relay as engine

    zone = engine.TIMEZONE
    now = datetime(2026, 12, 19, 10, 0, tzinfo=zone)

    assert engine.MIN_PUBLISH_INTERVAL_MINUTES == 40
    assert engine.MAX_PUBLISH_INTERVAL_MINUTES == 40
    assert engine.DEFAULT_PUBLISH_INTERVAL_MINUTES == 40
    assert engine.choose_next_publish_interval_minutes() == 40

    last_at_39_minutes = (now - timedelta(minutes=39)).isoformat()
    last_at_40_minutes = (now - timedelta(minutes=40)).isoformat()
    assert engine.publish_cooldown_remaining_seconds(
        {"last_published_at": last_at_39_minutes, "next_publish_interval_minutes": 15},
        now=now,
    ) == 60
    assert engine.publish_cooldown_remaining_seconds(
        {"last_published_at": last_at_40_minutes, "next_publish_interval_minutes": 15},
        now=now,
    ) == 0

    # A previous 15-minute cycle is dispatched 15 minutes early.
    last_at_24_minutes = (now - timedelta(minutes=24)).isoformat()
    last_at_25_minutes = (now - timedelta(minutes=25)).isoformat()
    assert engine.publish_cooldown_remaining_seconds(
        {"last_published_at": last_at_24_minutes, "last_publish_duration_seconds": 900},
        now=now,
    ) == 60
    assert engine.publish_cooldown_remaining_seconds(
        {"last_published_at": last_at_25_minutes, "last_publish_duration_seconds": 900},
        now=now,
    ) == 0

def test_price_selector_chooses_newest_channel_video_before_replay_status():
    from dayan_test_publisher import relay

    new_video = {
        "source_message_id": 21000,
        "source_date": "2026-12-21T10:00:00+00:00",
        "media_type": "video",
        "video_url": "https://telesco.pe/new.mp4",
        "product_refs": [{"route": "fastcart", "code": "48671"}],
        "cycle_product_repeat": 0,
        "popularity_score": 1,
    }
    replay = {
        "source_message_id": 22000,
        "source_date": "2026-12-20T10:00:00+00:00",
        "media_type": "video",
        "video_url": "https://telesco.pe/replay.mp4",
        "product_refs": [{"route": "fastcart", "code": "51792"}],
        "cycle_product_repeat": 1,
        "source_last_published_at": "2026-10-01T00:00:00+00:00",
        "popularity_score": 100,
    }

    chosen, _ = relay.select_next_candidate([replay, new_video], {})

    assert chosen["source_message_id"] == 21000


def test_price_selector_prioritizes_newer_channel_post_over_replay_age():
    from dayan_test_publisher import relay

    older_replay = {
        "source_message_id": 21000,
        "source_date": "2026-12-20T10:00:00+00:00",
        "media_type": "video",
        "video_url": "https://telesco.pe/older.mp4",
        "product_refs": [{"route": "fastcart", "code": "48671"}],
        "cycle_product_repeat": 1,
        "source_last_published_at": "2026-09-01T00:00:00+00:00",
    }
    newer_replay = {
        "source_message_id": 22000,
        "source_date": "2026-12-21T10:00:00+00:00",
        "media_type": "video",
        "video_url": "https://telesco.pe/newer.mp4",
        "product_refs": [{"route": "fastcart", "code": "51792"}],
        "cycle_product_repeat": 1,
        "source_last_published_at": "2026-11-01T00:00:00+00:00",
    }

    chosen, _ = relay.select_next_candidate([newer_replay, older_replay], {})

    assert chosen["source_message_id"] == 22000



def test_stock_unknown_is_not_blocked_and_clears_old_out_of_stock_quarantine():
    from datetime import datetime, timedelta
    from dayan_test_publisher import relay as engine

    now = datetime(2026, 12, 20, 12, 0, tzinfo=engine.TIMEZONE)
    state = {"product_availability_cache": {}}
    first = engine.record_product_stock_observation(
        state, "51808", "out_of_stock", "schema.org", now=now
    )
    assert first["status"] == "out_of_stock"
    assert engine.availability_cache_is_blocked(state, "51808", now=now + timedelta(hours=2))

    unknown = engine.record_product_stock_observation(
        state, "51808", "unknown", "no_reliable_stock_signal", now=now + timedelta(hours=3)
    )
    assert unknown["status"] == "unknown"
    assert unknown["long_term_out_of_stock"] is False
    assert engine.availability_cache_is_blocked(state, "51808", now=now + timedelta(hours=3)) is False


def test_repeated_out_of_stock_for_14_days_moves_to_weekly_recheck():
    from datetime import datetime, timedelta
    from dayan_test_publisher import relay as engine

    start = datetime(2026, 12, 1, 12, 0, tzinfo=engine.TIMEZONE)
    state = {"product_availability_cache": {}}
    engine.record_product_stock_observation(state, "51808", "out_of_stock", "schema.org", now=start)
    engine.record_product_stock_observation(
        state, "51808", "out_of_stock", "schema.org", now=start + timedelta(days=7)
    )
    entry = engine.record_product_stock_observation(
        state, "51808", "out_of_stock", "schema.org", now=start + timedelta(days=14)
    )

    assert entry["long_term_out_of_stock"] is True
    assert engine.availability_cache_is_blocked(
        state, "51808", now=start + timedelta(days=14, hours=12)
    ) is True
    assert engine.availability_cache_is_blocked(
        state, "51808", now=start + timedelta(days=21, hours=1)
    ) is False


def test_restocked_product_returns_to_eligible_pool_immediately():
    from datetime import datetime, timedelta
    from dayan_test_publisher import relay as engine

    now = datetime(2026, 12, 20, 12, 0, tzinfo=engine.TIMEZONE)
    state = {"product_availability_cache": {}}
    engine.record_product_stock_observation(
        state, "51808", "out_of_stock", "schema.org", now=now
    )
    engine.record_product_stock_observation(
        state, "51808", "in_stock", "schema.org", now=now + timedelta(hours=1)
    )

    assert engine.availability_cache_is_blocked(
        state, "51808", now=now + timedelta(hours=1)
    ) is False

def test_publication_cycle_suppresses_a_different_video_for_a_recently_published_product():
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    posts = [
        {
            "source_message_id": 21649,
            "source_date": "2026-10-06T14:35:32+00:00",
            "video_url": "https://telesco.pe/m15-second-clip.mp4",
            "product_refs": [{"route": "lead", "code": "51366"}],
        },
        {
            "source_message_id": 21648,
            "source_date": "2026-10-06T14:30:00+00:00",
            "video_url": "https://telesco.pe/other-product.mp4",
            "product_refs": [{"route": "lead", "code": "51367"}],
        },
    ]
    state = {
        "review_shorts": [{
            "source_message_id": 21650,
            "product_code": "51366",
            "published_at": (now - timedelta(minutes=20)).isoformat(),
        }],
        "price_rejected_source_ids": [],
        "short_rejected_source_ids": [],
        "price_rejected_product_codes": [],
    }

    ranked, reset = _rank_candidates_for_publication_cycle(posts, {}, state, now)

    assert reset is False
    assert [item["source_message_id"] for item in ranked] == [21648]
    assert state["product_last_published_at"]["51366"] == (
        now - timedelta(minutes=20)
    ).isoformat()


def test_publication_cycle_allows_a_different_video_after_product_cooldown():
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    posts = [{
        "source_message_id": 21649,
        "source_date": "2026-10-06T14:35:32+00:00",
        "video_url": "https://telesco.pe/m15-second-clip.mp4",
        "product_refs": [{"route": "lead", "code": "51366"}],
    }]
    state = {
        "review_shorts": [{
            "source_message_id": 21650,
            "product_code": "51366",
            "published_at": (now - timedelta(days=8)).isoformat(),
        }],
        "price_rejected_source_ids": [],
        "short_rejected_source_ids": [],
        "price_rejected_product_codes": [],
    }

    ranked, reset = _rank_candidates_for_publication_cycle(posts, {}, state, now)

    assert reset is False
    assert [item["source_message_id"] for item in ranked] == [21649]


def test_explicit_cooldown_override_parameter_remains_available_for_targeted_repair():
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    posts = [{
        "source_message_id": 21649,
        "source_date": "2026-10-06T14:35:32+00:00",
        "video_url": "https://telesco.pe/m15-second-clip.mp4",
        "product_refs": [{"route": "lead", "code": "51366"}],
    }]
    state = {
        "review_shorts": [{
            "source_message_id": 21650,
            "product_code": "51366",
            "published_at": (now - timedelta(minutes=20)).isoformat(),
        }],
        "price_rejected_source_ids": [],
        "short_rejected_source_ids": [],
        "price_rejected_product_codes": [],
    }

    ranked, _ = _rank_candidates_for_publication_cycle(
        posts, {}, state, now, ignore_product_cooldown=True
    )

    assert [item["source_message_id"] for item in ranked] == [21649]

def test_video_cycle_ranking_excludes_products_inside_the_repeat_cooldown():
    from datetime import datetime, timezone
    from dayan_test_publisher import relay as engine

    now = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    posts = [
        {
            "source_message_id": 21649,
            "source_date": "2026-10-06T14:35:32+00:00",
            "video_url": "https://telesco.pe/m15-second-clip.mp4",
            "product_refs": [{"route": "lead", "code": "51366"}],
        },
        {
            "source_message_id": 21648,
            "source_date": "2026-10-06T14:30:00+00:00",
            "video_url": "https://telesco.pe/other-product.mp4",
            "product_refs": [{"route": "lead", "code": "51367"}],
        },
    ]

    ranked = engine.rank_video_cycle_candidates(
        posts,
        {},
        cycle_seen_source_ids=[21650],
        cycle_seen_product_codes=["51366"],
        now=now,
    )

    assert [item["source_message_id"] for item in ranked] == [21648]

def test_rubino_unknown_submission_quarantines_product_from_future_cycles(monkeypatch):
    from datetime import datetime, timezone

    captured = {}

    def fake_rank(_posts, _overrides, **kwargs):
        captured.update(kwargs)
        return []

    monkeypatch.setattr(pipeline.engine, "rank_video_cycle_candidates", fake_rank)
    state = {"rubino_unresolved_product_codes": ["SKU-UNKNOWN-POST"]}

    ranked, reset = _rank_candidates_for_publication_cycle(
        [], {}, state, datetime.now(timezone.utc), ignore_product_cooldown=True
    )

    assert ranked == []
    assert reset is False
    assert "SKU-UNKNOWN-POST" in captured["rejected_product_codes"]


def test_archive_recovery_keeps_product_group_cooldown_when_another_product_is_eligible():
    from datetime import datetime, timedelta, timezone
    from scripts.dayan_short_pipeline import _rank_candidates_for_publication_cycle

    now = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
    posts = [
        {
            "source_message_id": 21901,
            "source_date": "2026-12-10T10:00:00+00:00",
            "video_url": "https://telesco.pe/product-a.mp4",
            "product_refs": [{"route": "fastcart", "code": "51366"}],
        },
        {
            "source_message_id": 21900,
            "source_date": "2026-12-10T09:00:00+00:00",
            "video_url": "https://telesco.pe/product-b.mp4",
            "product_refs": [{"route": "fastcart", "code": "51367"}],
        },
    ]
    state = {
        "review_shorts": [
            {
                "source_message_id": 21890,
                "product_code": "51366",
                "published_at": (now - timedelta(hours=2)).isoformat(),
            },
            {
                "source_message_id": 21889,
                "product_code": "51367",
                "published_at": (now - timedelta(days=8)).isoformat(),
            },
        ],
        "price_rejected_source_ids": [],
        "short_rejected_source_ids": [],
        "price_rejected_product_codes": [],
    }

    ranked, _ = _rank_candidates_for_publication_cycle(
        posts, {}, state, now, exhaustion_fallback=True
    )

    assert [
        item["product_refs"][0]["code"] for item in ranked
    ] == ["51367"]
    assert all(not item.get("product_repeat_emergency_override") for item in ranked)


def test_archive_emergency_fallback_selects_only_the_oldest_available_product_group():
    from datetime import datetime, timedelta, timezone
    from scripts.dayan_short_pipeline import _rank_candidates_for_publication_cycle

    now = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
    posts = [
        {
            "source_message_id": 21911,
            "source_date": "2026-12-10T10:00:00+00:00",
            "video_url": "https://telesco.pe/product-a-1.mp4",
            "product_refs": [{"route": "fastcart", "code": "51366"}],
        },
        {
            "source_message_id": 21910,
            "source_date": "2026-12-10T09:00:00+00:00",
            "video_url": "https://telesco.pe/product-a-2.mp4",
            "product_refs": [{"route": "fastcart", "code": "51366"}],
        },
        {
            "source_message_id": 21909,
            "source_date": "2026-12-10T08:00:00+00:00",
            "video_url": "https://telesco.pe/product-b.mp4",
            "product_refs": [{"route": "fastcart", "code": "51367"}],
        },
        {
            "source_message_id": 21908,
            "source_date": "2026-12-10T07:00:00+00:00",
            "video_url": "https://telesco.pe/product-c.mp4",
            "product_refs": [{"route": "fastcart", "code": "51368"}],
        },
    ]
    state = {
        "review_shorts": [
            {
                "source_message_id": 21890,
                "product_code": "51366",
                "published_at": (now - timedelta(hours=5)).isoformat(),
            },
            {
                "source_message_id": 21889,
                "product_code": "51367",
                "published_at": (now - timedelta(hours=2)).isoformat(),
            },
            {
                "source_message_id": 21888,
                "product_code": "51368",
                "published_at": (now - timedelta(minutes=20)).isoformat(),
            },
        ],
        "price_rejected_source_ids": [],
        "short_rejected_source_ids": [],
        "price_rejected_product_codes": [],
    }

    ranked, _ = _rank_candidates_for_publication_cycle(
        posts,
        {},
        state,
        now,
        exhaustion_fallback=True,
        unavailable_product_codes={"51366"},
    )

    assert {
        item["product_refs"][0]["code"] for item in ranked
    } == {"51367"}
    assert len(ranked) == 1
    assert all(item.get("product_repeat_emergency_override") for item in ranked)

def test_publication_cycle_orders_by_dayan_channel_publish_time_not_message_id():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
    posts = [
        {
            "source_message_id": 22010,
            "source_date": "2026-12-20T10:00:00+00:00",
            "video_url": "https://telesco.pe/older-but-higher-id.mp4",
            "product_refs": [{"route": "fastcart", "code": "48671"}],
        },
        {
            "source_message_id": 22009,
            "source_date": "2026-12-21T10:00:00+00:00",
            "video_url": "https://telesco.pe/newer-but-lower-id.mp4",
            "product_refs": [{"route": "fastcart", "code": "51792"}],
        },
    ]

    ranked, _ = _rank_candidates_for_publication_cycle(posts, {}, {}, now)

    assert [item["source_message_id"] for item in ranked] == [22009, 22010]


def test_final_candidate_selector_uses_channel_publish_time_before_message_id():
    from scripts.dayan_test_publisher import relay

    older = {
        "source_message_id": 22010,
        "source_date": "2026-12-20T10:00:00+00:00",
        "media_type": "video",
        "video_url": "https://telesco.pe/older-but-higher-id.mp4",
        "product_refs": [{"route": "fastcart", "code": "48671"}],
    }
    newer = {
        "source_message_id": 22009,
        "source_date": "2026-12-21T10:00:00+00:00",
        "media_type": "video",
        "video_url": "https://telesco.pe/newer-but-lower-id.mp4",
        "product_refs": [{"route": "fastcart", "code": "51792"}],
    }

    chosen, product_ref = relay.select_next_candidate([older, newer], {})

    assert chosen["source_message_id"] == 22009
    assert product_ref["code"] == "51792"



def test_sms_parser_accepts_supported_persian_and_english_variants():
    from scripts import dayan_short_pipeline as pipeline

    captions = [
        "روش خرید: کد ۱۲۳۴۵۶ را برای شماره ۱۰۰۰۸۱ پیامک کنید.",
        "پیامک عدد ۱۲۳۴۵۶ به شماره ۱۰۰۰۸۱",
        "SMS 123456 to 100081",
    ]
    for caption in captions:
        parsed = pipeline.extract_sms_order_details(caption)
        assert parsed is not None
        assert parsed["sms_code"] == "123456"
        assert parsed["sms_number"] == "100081"


def test_unreadable_live_banner_uses_only_exact_fresh_verified_sms_cache(tmp_path, monkeypatch):
    import json
    from datetime import datetime, timedelta, timezone
    from scripts import dayan_short_pipeline as pipeline

    now = datetime.now(timezone.utc)
    cache_path = tmp_path / "sms-cache.json"
    state_path = tmp_path / "state.json"
    cache_path.write_text(json.dumps({
        "49932": {
            "sms_code": "1189607",
            "sms_number": "100081",
            "shop_domain": "irangajet.affdn.ir",
            "verified_at": (now - timedelta(hours=2)).isoformat(),
        }
    }), encoding="utf-8")
    state_path.write_text(json.dumps({
        "review_shorts": [{
            "product_code": "49932",
            "destination": pipeline.TARGET_CHANNEL,
            "sms_code": "1189607",
            "sms_number": "100081",
        }]
    }), encoding="utf-8")
    monkeypatch.setattr(pipeline, "SMS_ORDER_CACHE_FILE", cache_path)
    monkeypatch.setattr(pipeline.engine, "STATE_FILE", state_path)

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"data": [{
                "productId": "49932",
                "caption": "بنر دارای متن نامشخص",
            }]}

    requested_urls = []

    def fake_get(url, **kwargs):
        requested_urls.append(url)
        return FakeResponse()

    monkeypatch.setattr(pipeline.requests, "get", fake_get)
    results = [
        pipeline.fetch_sms_order_details(
            "49932", f"https://{shop}", access_token="test-token"
        )
        for shop in ("shop-a.affdn.ir", "shop-b.affdn.ir")
    ]
    assert [result["sms_code"] for result in results] == ["1189607", "1189607"]
    assert [result["sms_number"] for result in results] == ["100081", "100081"]
    assert all(result["banner_caption"] is None for result in results)
    assert len(requested_urls) == 4
    assert all("productIds=49932" in url for url in requested_urls)
    assert all("advertiseArea=1" in url for url in requested_urls)
    assert "advertiseKind=2" in requested_urls[0]
    assert "advertiseKind=4" in requested_urls[1]
    assert "shopDomain=shop-a.affdn.ir" in requested_urls[0]
    assert "shopDomain=shop-b.affdn.ir" in requested_urls[2]


def test_sms_lookup_falls_back_to_instagram_no_size_when_post_sms_requires_product_image(tmp_path, monkeypatch):
    import json
    from scripts import dayan_short_pipeline as pipeline

    cache_path = tmp_path / "sms-cache.json"
    monkeypatch.setattr(pipeline, "SMS_ORDER_CACHE_FILE", cache_path)
    monkeypatch.setattr(
        pipeline, "_load_verified_sms_order_cache",
        lambda *_args, **_kwargs: None,
    )

    requested_urls = []

    class FakeResponse:
        def __init__(self, no_size=False):
            self.no_size = no_size

        def raise_for_status(self):
            return None

        def json(self):
            if not self.no_size:
                return {"data": [{
                    "productId": "51668",
                    "caption": "",
                    "errors": [{"title": "بنر عکسی ندارد"}],
                }]}
            return {"data": [{
                "productId": "51668",
                "caption": "روش خرید: کد ۱۲۳۴۵۶ را برای شماره ۱۰۰۰۸۱ پیامک کنید",
            }]}

    def fake_get(url, **kwargs):
        requested_urls.append(url)
        return FakeResponse(no_size="advertiseKind=4" in url)

    monkeypatch.setattr(pipeline.requests, "get", fake_get)
    result = pipeline.fetch_sms_order_details(
        "51668", "https://irangajet.affdn.ir", access_token="test-token"
    )

    assert [url.split("advertiseKind=")[1].split("&", 1)[0] for url in requested_urls] == ["2", "4"]
    assert result["sms_code"] == "123456"
    assert result["sms_number"] == "100081"
    assert result["instruction"] == "ثبت سفارش : ارسال عدد ۱۲۳۴۵۶ به شماره ۱۰۰۰۸۱"
    stored = json.loads(cache_path.read_text(encoding="utf-8"))
    assert stored["51668"]["sms_code"] == "123456"
    assert stored["51668"]["shop_domain"] == "irangajet.affdn.ir"


def test_sms_global_and_product_failures_are_distinguished():
    from scripts import dayan_short_pipeline as pipeline

    global_error = pipeline.SmsOrderLookupError(
        "temporary API outage", "banner_api_transient", failure_scope="global"
    )
    assert pipeline._sms_order_failure_code(global_error) == "banner_api_transient"
    assert global_error.failure_scope == "global"

    product_error = pipeline.SmsOrderLookupError(
        "no readable SMS order details",
        "banner_without_readable_sms_details",
        failure_scope="product",
    )
    assert pipeline._sms_order_failure_code(product_error) == "banner_without_readable_sms_details"
    assert product_error.failure_scope == "product"


def test_global_sms_outage_uses_cache_only_for_other_candidates_when_transient():
    from scripts import dayan_short_pipeline as pipeline

    transient = pipeline.SmsOrderLookupError(
        "temporary API outage", "banner_api_transient", failure_scope="global"
    )
    auth_network = pipeline.SmsOrderLookupError(
        "authentication network unavailable",
        "authentication_network_failure",
        failure_scope="global",
    )
    rejected_auth = pipeline.SmsOrderLookupError(
        "invalid credentials",
        "banner_api_auth_rejected_http_401",
        failure_scope="global",
    )
    schema_change = pipeline.SmsOrderLookupError(
        "banner API schema changed",
        "banner_api_item_schema_changed",
        failure_scope="global",
    )
    product_failure = pipeline.SmsOrderLookupError(
        "this product has no readable SMS banner",
        "banner_without_readable_sms_details",
        failure_scope="product",
    )

    assert pipeline._sms_global_failure_allows_cache_only_fallback(transient)
    assert pipeline._sms_global_failure_allows_cache_only_fallback(
        auth_network, auth_cache_allowed=True
    )
    assert not pipeline._sms_global_failure_allows_cache_only_fallback(
        rejected_auth
    )
    assert not pipeline._sms_global_failure_allows_cache_only_fallback(
        schema_change
    )
    assert not pipeline._sms_global_failure_allows_cache_only_fallback(
        product_failure, auth_cache_allowed=True
    )


def test_sms_lookup_cycle_budget_bounds_normal_scan_but_not_pinned_product():
    assert pipeline.SMS_ORDER_MAX_LOOKUPS_PER_RUN == 72
    assert not pipeline._sms_lookup_cycle_limit_reached(71)
    assert pipeline._sms_lookup_cycle_limit_reached(72)
    assert not pipeline._sms_lookup_cycle_limit_reached(100, pinned_product=True)


def test_product_banner_failures_receive_product_specific_cooldowns():
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 12, 23, 8, 0, tzinfo=timezone.utc)
    cases = (
        ("product_banner_image_missing", pipeline.SMS_ORDER_NO_IMAGE_BACKOFF_MINUTES),
        ("product_out_of_stock", pipeline.SMS_ORDER_OUT_OF_STOCK_BACKOFF_MINUTES),
        ("banner_without_readable_sms_details", pipeline.SMS_ORDER_UNREADABLE_CAPTION_BACKOFF_MINUTES),
    )
    for reason_code, delay_minutes in cases:
        state = {}
        error = pipeline.SmsOrderLookupError(
            "product-specific panel banner state",
            reason_code,
            failure_scope="product",
        )
        retry_at = pipeline._record_sms_order_failure(
            state, "51668", error, now=now
        )
        assert retry_at == now + timedelta(minutes=delay_minutes)
        assert state["sms_order_backoff"]["51668"]["error_code"] == reason_code


def test_sms_lookup_classifies_missing_image_and_out_of_stock_separately(monkeypatch):
    class FakeResponse:
        status_code = 200

        def __init__(self, title):
            self.title = title

        def raise_for_status(self):
            return None

        def json(self):
            return {
                "data": [{
                    "productId": "51668",
                    "caption": "",
                    "errors": [{"title": self.title}],
                }]
            }

    monkeypatch.setattr(
        pipeline, "_load_verified_sms_order_cache", lambda *_args, **_kwargs: None
    )

    for title, expected in (
        ("بنر عکسی ندارد", "product_banner_image_missing"),
        ("اتمام موجودی محصول درخواستی", "product_out_of_stock_without_verified_sms_cache"),
    ):
        monkeypatch.setattr(
            pipeline.requests,
            "get",
            lambda *_args, **_kwargs: FakeResponse(title),
        )
        try:
            pipeline.fetch_sms_order_details(
                "51668", "https://store.example", access_token="test-token"
            )
        except pipeline.SmsOrderLookupError as exc:
            assert exc.reason_code == expected
            assert exc.failure_scope == "product"
        else:
            raise AssertionError(f"expected classified SMS lookup error: {expected}")


def test_sms_banner_network_timeout_and_retry_budget_are_bounded(monkeypatch):
    calls = []

    def fail_request(*_args, **kwargs):
        calls.append(kwargs.get("timeout"))
        raise pipeline.requests.exceptions.ConnectTimeout("simulated transient timeout")

    monkeypatch.setattr(pipeline.requests, "get", fail_request)
    monkeypatch.setattr(pipeline.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(
        pipeline, "_load_verified_sms_order_cache", lambda *_args, **_kwargs: None
    )

    try:
        pipeline.fetch_sms_order_details(
            "51668", "https://store.example", access_token="test-token"
        )
    except pipeline.SmsOrderLookupError as exc:
        assert exc.reason_code == "banner_api_transient"
        assert exc.failure_scope == "global"
    else:
        raise AssertionError("Expected bounded transient SMS API failure.")

    assert calls == [pipeline.SMS_BANNER_REQUEST_TIMEOUT] * pipeline.SMS_BANNER_REQUEST_MAX_ATTEMPTS
    assert pipeline.SMS_BANNER_REQUEST_MAX_ATTEMPTS == 2
    assert pipeline.SMS_BANNER_REQUEST_TIMEOUT == (4, 8)

def test_product_shop_resolver_finds_exact_product_without_shop_coupled_sms_banner(monkeypatch):
    calls = []

    class FakePartnerClient:
        def __init__(self, _token, *, timeout):
            assert timeout == (4.0, 8.0)
            self.closed = False

        def list_shops(self):
            return [
                {"domain": "shop-a.affdn.ir"},
                {"domain": "shop-b.affdn.ir"},
            ]

        def search_products(self, *, title, shop_domain):
            calls.append(("search", title, shop_domain))
            if title == "51668" and shop_domain == "shop-b.affdn.ir":
                return [{
                    "id": "51668",
                    "title": "محصول آزمایشی",
                    "priceToman": 1200000,
                }]
            return []

        def get_banners(self, **_kwargs):
            raise AssertionError("SMS banner lookup must not be coupled to shop discovery.")

        def close(self):
            self.closed = True

    monkeypatch.setattr(pipeline, "DayanPartnerClient", FakePartnerClient)
    state = {
        "sms_order_backoff": {
            "51668": {
                "attempts": 3,
                "failed_at": "2026-12-23T00:00:00+00:00",
                "retry_after": "2026-12-23T03:00:00+00:00",
                "error_code": "product_out_of_stock",
            }
        },
        "product_availability_cache": {
            "51668": {
                "status": "out_of_stock",
                "checked_at": pipeline.datetime.now(pipeline.timezone.utc).isoformat(),
            }
        },
    }
    monkeypatch.setattr(pipeline.engine, "write_state", lambda _state: None)

    resolver = pipeline.DayanProductShopResolver(
        "test-token", "https://shop-a.affdn.ir", state
    )
    product_ref = {"route": "fastcart", "code": "51668"}
    shop = resolver.resolve(
        product_ref,
        {"source_message_id": 21752, "source_caption": "محصول آزمایشی"},
    )

    assert shop == "shop-b.affdn.ir"
    assert ("search", "51668", "shop-a.affdn.ir") in calls
    assert ("search", "51668", "shop-b.affdn.ir") in calls
    assert state["sms_order_backoff"]["51668"]["attempts"] == 3
    assert "51668" not in state["product_availability_cache"]
    assert product_ref["partner_api_details"]["product_id"] == "51668"
    assert product_ref["partner_api_details"]["title"] == "محصول آزمایشی"
    assert product_ref["partner_api_details"]["price_toman"] == 1200000
    mapping = state["product_shop_lookup_cache"]["51668"]
    assert mapping["status"] == "verified"
    assert mapping["shop_domain"] == "shop-b.affdn.ir"
    assert mapping["partner_api_product"]["product_id"] == "51668"
    assert "sms_code" not in mapping
    assert "sms_number" not in mapping
    assert "caption" not in mapping
    assert resolver.pop_sms_order("51668") is None


def test_product_shop_resolver_caches_definitive_missing_banner_without_sms_values(monkeypatch):
    class EmptyPartnerClient:
        calls = 0

        def __init__(self, _token, *, timeout):
            pass

        def list_shops(self):
            return [{"domain": "shop-a.affdn.ir"}, {"domain": "shop-b.affdn.ir"}]

        def search_products(self, *, title, shop_domain):
            self.calls += 1
            return []

        def get_banners(self, **_kwargs):
            raise AssertionError("Banners must not be queried when product ID does not match.")

        def close(self):
            pass

    monkeypatch.setattr(pipeline, "DayanPartnerClient", EmptyPartnerClient)
    monkeypatch.setattr(pipeline.engine, "write_state", lambda _state: None)
    state = {}
    resolver = pipeline.DayanProductShopResolver(
        "test-token", "https://shop-a.affdn.ir", state
    )

    assert resolver.resolve(
        {"code": "51668"},
        {"source_message_id": 21752},
    ) is False
    mapping = state["product_shop_lookup_cache"]["51668"]
    assert mapping["status"] == "product_not_found"
    assert mapping["shop_domain"] is None
    assert "sms_code" not in mapping
    assert "sms_number" not in mapping


def test_product_shop_resolver_does_not_cache_negative_on_transient_api_failure(monkeypatch):
    class FailingPartnerClient:
        def __init__(self, _token, *, timeout):
            pass

        def list_shops(self):
            return [{"domain": "shop-a.affdn.ir"}]

        def search_products(self, *, title, shop_domain):
            raise pipeline.DayanAPIError("Dayan API request failed (HTTP 503).")

        def get_banners(self, **_kwargs):
            raise AssertionError("No banner request follows a failed product lookup.")

        def close(self):
            pass

    monkeypatch.setattr(pipeline, "DayanPartnerClient", FailingPartnerClient)
    monkeypatch.setattr(pipeline.engine, "write_state", lambda _state: None)
    state = {}
    resolver = pipeline.DayanProductShopResolver(
        "test-token", "https://shop-a.affdn.ir", state
    )

    assert resolver.resolve(
        {"code": "51668"},
        {"source_message_id": 21752},
    ) is None
    assert "51668" not in state.get("product_shop_lookup_cache", {})


def test_product_shop_resolver_uses_default_shop_when_shop_list_is_unavailable(monkeypatch):
    class UnavailableShopListClient:
        instances = []

        def __init__(self, _token, *, timeout):
            self.calls = []
            self.closed = False
            self.instances.append(self)

        def list_shops(self):
            raise pipeline.DayanAPIError("Dayan API request failed (HTTP 503).")

        def search_products(self, *, title, shop_domain):
            self.calls.append((str(title), str(shop_domain)))
            if str(title) == "51668" and str(shop_domain) == "shop-a.affdn.ir":
                return [{
                    "id": "51668",
                    "title": "محصول آزمایشی",
                    "priceToman": 1200000,
                }]
            return []

        def close(self):
            self.closed = True

    monkeypatch.setattr(pipeline, "DayanPartnerClient", UnavailableShopListClient)
    monkeypatch.setattr(pipeline.engine, "write_state", lambda _state: None)
    state = {}
    resolver = pipeline.DayanProductShopResolver(
        "test-token", "https://shop-a.affdn.ir", state
    )

    product_ref = {"route": "fastcart", "code": "51668"}
    assert resolver.resolve(
        product_ref,
        {"source_message_id": 21752},
    ) == "shop-a.affdn.ir"
    assert product_ref["shop_domain"] == "shop-a.affdn.ir"
    assert product_ref["partner_api_details"]["product_id"] == "51668"
    assert UnavailableShopListClient.instances[0].calls == [
        ("51668", "shop-a.affdn.ir")
    ]
    assert state["product_shop_lookup_cache"]["51668"]["status"] == "verified"

    # A miss in the fallback shop is not authoritative while /shops is down.
    assert resolver.resolve(
        {"route": "fastcart", "code": "51669"},
        {"source_message_id": 21753},
    ) is None
    assert "51669" not in state.get("product_shop_lookup_cache", {})
    assert resolver.shop_list_failed is True
    resolver.close()
    assert UnavailableShopListClient.instances[0].closed is True


def test_make_affiliate_url_uses_verified_product_shop_and_stock_cache_is_shop_scoped():
    from scripts.dayan_test_publisher import relay

    ref = {
        "route": "fastcart",
        "code": "51668",
        "shop_domain": "verified-shop.affdn.ir",
    }
    assert relay.make_affiliate_url(
        "https://default-shop.affdn.ir", ref
    ) == "https://verified-shop.affdn.ir/fastcart/51668"

    state = {
        "product_availability_cache": {
            "51668": {
                "status": "out_of_stock",
                "shop_domain": "old-shop.affdn.ir",
                "checked_at": "2026-12-24T00:00:00+00:00",
            }
        }
    }
    from datetime import datetime

    fixed_now = datetime.fromisoformat("2026-12-24T01:00:00+00:00")
    assert not relay.availability_cache_is_blocked(
        state, "51668", now=fixed_now, shop_domain="verified-shop.affdn.ir"
    )
    assert relay.availability_cache_is_blocked(
        state, "51668", now=fixed_now, shop_domain="old-shop.affdn.ir"
    )



def test_partner_catalog_metadata_fills_missing_page_title_and_price_without_inventing_stock():
    from scripts.dayan_test_publisher import relay

    details = relay._merge_partner_api_product_details(
        {
            "title": None,
            "original_price": None,
            "discounted_price": None,
            "page_found": False,
            "availability_status": "unknown",
            "availability_source": "page_request_failed",
        },
        {
            "code": "51668",
            "partner_api_details": {
                "product_id": "51668",
                "title": "محصول آزمایشی",
                "price_toman": 1200000,
                "discount_price_toman": 999000,
            },
        },
    )

    assert details["title"] == "محصول آزمایشی"
    assert details["original_price"] == "1,200,000 تومان"
    assert details["discounted_price"] == "999,000 تومان"
    assert details["partner_api_verified"] is True
    assert details["page_found"] is False
    assert details["availability_status"] == "unknown"


def test_sms_parser_rejects_any_destination_other_than_the_dayan_order_number():
    parsed = pipeline.extract_sms_order_details(
        "کد 123456 را به شماره 100082 ارسال کنید"
    )
    assert parsed is None


def test_archive_exhaustion_replays_only_products_with_fresh_confirmed_sms_cache(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc)
    cache_path = tmp_path / "sms-cache.json"
    cache_path.write_text(json.dumps({
        "51668": {
            "sms_code": "1189607",
            "sms_number": "100081",
            "shop_domain": "shop-a.affdn.ir",
            "verified_at": (now - timedelta(hours=2)).isoformat(),
        },
        "51669": {
            "sms_code": "1189608",
            "sms_number": "100081",
            "shop_domain": "shop-a.affdn.ir",
            "verified_at": (now - timedelta(hours=25)).isoformat(),
        },
    }), encoding="utf-8")
    monkeypatch.setattr(pipeline, "SMS_ORDER_CACHE_FILE", cache_path)

    state = {
        "source_last_published_at": {
            "21752": (now - timedelta(hours=8)).isoformat(),
            "21753": (now - timedelta(hours=2)).isoformat(),
        },
        "product_last_published_at": {
            "51668": (now - timedelta(hours=8)).isoformat(),
            "51669": (now - timedelta(hours=2)).isoformat(),
        },
        "sent_source_ids": [21752, 21753],
        "sent_product_codes": ["51668", "51669"],
        "sms_order_backoff": {
            "51668": {
                "failed_at": (now - timedelta(minutes=5)).isoformat(),
                "retry_after": (now + timedelta(hours=1)).isoformat(),
                "error_code": "banner_without_readable_sms_details",
            }
        },
        "review_shorts": [
            {
                "source_message_id": 21752,
                "product_code": "51668",
                "published_at": (now - timedelta(hours=8)).isoformat(),
                "destination": pipeline.TARGET_CHANNEL,
                "sms_code": "1189607",
                "sms_number": "100081",
            },
            {
                "source_message_id": 21753,
                "product_code": "51669",
                "published_at": (now - timedelta(hours=2)).isoformat(),
                "destination": pipeline.TARGET_CHANNEL,
                "sms_code": "1189608",
                "sms_number": "100081",
            },
        ],
    }
    posts = [
        {
            "source_message_id": 21752,
            "source_date": "2026-12-20T08:00:00+00:00",
            "video_url": "https://telesco.pe/replay-51668.mp4",
            "product_refs": [{"route": "fastcart", "code": "51668"}],
        },
        {
            "source_message_id": 21753,
            "source_date": "2026-12-20T09:00:00+00:00",
            "video_url": "https://telesco.pe/replay-51669.mp4",
            "product_refs": [{"route": "fastcart", "code": "51669"}],
        },
    ]

    ranked, reset = pipeline._rank_candidates_for_publication_cycle(
        posts,
        {},
        state,
        now,
        exhaustion_fallback=True,
        unavailable_product_codes={"51668"},
    )

    assert reset is True
    assert [pipeline.engine.resolve_product_ref(item, {}).get("code") for item in ranked] == ["51668"]
    assert ranked[0]["archive_cycle_replay"] is True
    assert ranked[0]["allow_same_source_fingerprint_replay"] is True


def test_same_product_new_source_can_reuse_prior_verified_shop_only_with_fresh_exact_sms_cache(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    verified_at = datetime.now(timezone.utc).isoformat()
    cache_path = tmp_path / "sms-cache.json"
    state_path = tmp_path / "state.json"
    cache_path.write_text(json.dumps({
        "51668": {
            "sms_code": "1189607",
            "sms_number": "100081",
            "shop_domain": "shop-a.affdn.ir",
            "verified_at": verified_at,
        }
    }), encoding="utf-8")
    state_path.write_text(json.dumps({
        "review_shorts": [{
            "product_code": "51668",
            "destination": pipeline.TARGET_CHANNEL,
            "sms_code": "1189607",
            "sms_number": "100081",
        }]
    }), encoding="utf-8")
    monkeypatch.setattr(pipeline, "SMS_ORDER_CACHE_FILE", cache_path)
    monkeypatch.setattr(pipeline.engine, "STATE_FILE", state_path)

    class UnresolvedShop:
        def resolve(self, _product_ref, _candidate):
            return None

    product_ref = {"route": "fastcart", "code": "51668"}
    candidate = {"source_message_id": 21752, "archive_cycle_replay": True}
    result = pipeline._resolve_product_shop_with_verified_sms_cache(
        UnresolvedShop(),
        product_ref,
        candidate,
        "https://default-shop.affdn.ir",
    )

    assert result == "shop-a.affdn.ir"
    assert product_ref["shop_domain"] == "shop-a.affdn.ir"

    new_product_ref = {"route": "fastcart", "code": "51668"}
    new_candidate = {"source_message_id": 21753, "archive_cycle_replay": False}
    new_result = pipeline._resolve_product_shop_with_verified_sms_cache(
        UnresolvedShop(),
        new_product_ref,
        new_candidate,
        "https://default-shop.affdn.ir",
    )
    assert new_result == "shop-a.affdn.ir"
    assert new_product_ref["shop_domain"] == "shop-a.affdn.ir"

    # A cached SMS record for one product must never be transferred to another ID.
    other_product_ref = {"route": "fastcart", "code": "51669"}
    assert pipeline._resolve_product_shop_with_verified_sms_cache(
        UnresolvedShop(),
        other_product_ref,
        new_candidate,
        "https://default-shop.affdn.ir",
    ) is None
    assert "shop_domain" not in other_product_ref


def test_sms_lookup_uses_fresh_exact_product_cache_when_selected_shop_has_no_product_row(monkeypatch):
    cached = {
        "sms_code": "1189607",
        "sms_number": "100081",
        "instruction": "ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۷ به شماره ۱۰۰۰۸۱",
        "banner_caption": None,
    }

    class EmptyBannerResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"data": []}

    monkeypatch.setattr(
        pipeline.requests,
        "get",
        lambda *_args, **_kwargs: EmptyBannerResponse(),
    )
    monkeypatch.setattr(
        pipeline,
        "_load_verified_sms_order_cache",
        lambda *_args, **_kwargs: cached,
    )

    result = pipeline.fetch_sms_order_details(
        "51668",
        "https://another-shop.affdn.ir",
        access_token="test-token",
    )

    assert result == cached


def test_explicit_out_of_stock_banner_reuses_fresh_exact_product_sms_cache(monkeypatch):
    cached = {
        "sms_code": "1189607",
        "sms_number": "100081",
        "instruction": "ثبت سفارش : ارسال عدد ۱۱۸۹۶۰۷ به شماره ۱۰۰۰۸۱",
        "banner_caption": None,
    }

    class OutOfStockResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "data": [{
                    "productId": "51668",
                    "caption": "",
                    "errors": [{"title": "اتمام موجودی محصول درخواستی"}],
                }]
            }

    monkeypatch.setattr(
        pipeline.requests,
        "get",
        lambda *_args, **_kwargs: OutOfStockResponse(),
    )
    monkeypatch.setattr(
        pipeline,
        "_load_verified_sms_order_cache",
        lambda *_args, **_kwargs: cached,
    )

    result = pipeline.fetch_sms_order_details(
        "51668",
        "https://shop-a.affdn.ir",
        access_token="test-token",
    )
    assert result["sms_code"] == "1189607"
    assert result["sms_number"] == "100081"


def test_sms_fallback_filter_keeps_any_source_variant_with_fresh_exact_product_cache(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone

    now = datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc)
    cache_path = tmp_path / "sms-cache.json"
    cache_path.write_text(json.dumps({
        "51668": {
            "sms_code": "1189607",
            "sms_number": "100081",
            "shop_domain": "shop-a.affdn.ir",
            "verified_at": (now - timedelta(hours=2)).isoformat(),
        },
        "51669": {
            "sms_code": "1189608",
            "sms_number": "100081",
            "shop_domain": "shop-a.affdn.ir",
            "verified_at": (now - timedelta(hours=2)).isoformat(),
        },
    }), encoding="utf-8")
    monkeypatch.setattr(pipeline, "SMS_ORDER_CACHE_FILE", cache_path)

    state = {
        "sms_order_backoff": {
            "51668": {
                "error_code": "banner_without_readable_sms_details",
                "retry_after": (now + timedelta(minutes=30)).isoformat(),
            },
            "51669": {
                "error_code": "product_out_of_stock",
                "retry_after": (now + timedelta(hours=2)).isoformat(),
            },
        },
        "review_shorts": [
            {
                "product_code": "51668",
                "destination": pipeline.TARGET_CHANNEL,
                "sms_code": "1189607",
                "sms_number": "100081",
            },
            {
                "product_code": "51669",
                "destination": pipeline.TARGET_CHANNEL,
                "sms_code": "1189608",
                "sms_number": "100081",
            },
        ],
    }
    candidates = [
        {
            "source_message_id": 21752,
            "archive_cycle_replay": True,
            "product_refs": [{"route": "fastcart", "code": "51668"}],
        },
        {
            "source_message_id": 21753,
            "archive_cycle_replay": False,
            "product_refs": [{"route": "fastcart", "code": "51668"}],
        },
        {
            "source_message_id": 21754,
            "archive_cycle_replay": True,
            "product_refs": [{"route": "fastcart", "code": "51669"}],
        },
    ]

    filtered = pipeline._without_unavailable_sms_products(
        candidates,
        {},
        {"51668", "51669"},
        state=state,
        now=now,
    )

    assert [item["source_message_id"] for item in filtered] == [21752, 21753, 21754]


def test_product_category_classifier_catches_apparel_and_separates_footwear():
    assert pipeline.engine.classify_product_category("سویشرت و شلوار کرکی مردونه") == "clothing"
    assert pipeline.engine.classify_product_category("کاپشن چرم مردانه") == "clothing"
    assert pipeline.engine.classify_product_category("نیم بوت مردانه") == "footwear"
    assert pipeline.engine.classify_product_category("کیف دوشی زنانه") == "fashion_accessories"


def test_legacy_other_category_is_recovered_from_source_caption():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 23, 18, 0, tzinfo=timezone.utc)
    posts = [
        {
            "source_message_id": 21762,
            "product_refs": [{"route": "fastcart", "code": "51240"}],
            "source_caption": "سویشرت و شلوار کرکی مردونه کد 51240",
        },
        {
            "source_message_id": 21759,
            "product_refs": [{"route": "fastcart", "code": "51635"}],
            "source_caption": "کاپشن چرم مردانه کد 51635",
        },
    ]
    state = {
        "product_category_publish_history": [
            {
                "product_code": "51240",
                "product_category": "other",
                "published_at": "2026-12-23T16:00:00+00:00",
            },
            {
                "product_code": "51635",
                "product_category": "other",
                "published_at": "2026-12-23T15:00:00+00:00",
            },
        ],
        "review_shorts": [],
        "product_shop_lookup_cache": {},
    }

    assert pipeline._recent_published_product_categories(state, posts, {}, now) == [
        "fashion", "fashion"
    ]


def test_generic_source_caption_uses_cached_exact_product_title_for_category():
    item = {
        "source_message_id": 46081,
        "product_refs": [{"route": "fastcart", "code": "46081"}],
        "source_caption": "#پیامرسان\nلینک کد 46081 را در این قسمت وارد کنید",
    }
    state = {
        "product_shop_lookup_cache": {
            "46081": {
                "status": "verified",
                "partner_api_product": {
                    "product_id": "46081",
                    "title": "کاپشن چرمی مردانه",
                    "category": "پوشاک",
                },
            }
        }
    }

    assert pipeline._product_category_for_item(item, {}, state) == "clothing"


def test_category_diversity_avoids_the_last_three_categories_when_alternatives_exist():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 23, 13, 0, tzinfo=timezone.utc)
    candidates = [
        {"source_message_id": 431, "source_date": "2026-12-23T12:59:00+00:00",
         "product_refs": [{"route": "fastcart", "code": "62101"}], "product_category": "clothing"},
        {"source_message_id": 432, "source_date": "2026-12-23T12:58:00+00:00",
         "product_refs": [{"route": "fastcart", "code": "62102"}], "product_category": "home_living"},
        {"source_message_id": 433, "source_date": "2026-12-23T12:57:00+00:00",
         "product_refs": [{"route": "fastcart", "code": "62103"}], "product_category": "tools"},
        {"source_message_id": 434, "source_date": "2026-12-23T12:56:00+00:00",
         "product_refs": [{"route": "fastcart", "code": "62104"}], "product_category": "automotive"},
    ]

    ordered = _prioritize_persian_speech_within_product_groups(
        candidates,
        {},
        recent_categories=["clothing", "home_living", "tools"],
        now=now,
    )

    assert ordered[0]["product_category"] == "automotive"


# Contradictory engagement/price fields must never override category-market demand.
def test_market_demand_score_excludes_source_views_price_and_discount():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 23, 18, 0, tzinfo=timezone.utc)
    plain = pipeline.engine.score_product_potential({
        "source_caption": "گوشی هوشمند سامسونگ",
        "source_date": now.isoformat(),
        "views": 1,
    }, now=now)
    high_views_and_discount = pipeline.engine.score_product_potential({
        "source_caption": "گوشی هوشمند سامسونگ قیمت مناسب با ۵۰٪ تخفیف قیمت ۲۰,۰۰۰,۰۰۰ تومان",
        "source_date": now.isoformat(),
        "views": 100000,
    }, now=now)

    expected = pipeline.engine.category_market_demand_score("smartphones")
    assert plain["market_demand_score"] == expected
    assert high_views_and_discount["market_demand_score"] == expected
    assert high_views_and_discount["view_points"] > plain["view_points"]
    assert high_views_and_discount["discount_points"] > plain["discount_points"]


def test_candidate_selector_does_not_use_popularity_as_tiebreaker():
    low_popularity = {
        "source_message_id": 650,
        "source_date": "2026-12-23T17:00:00+00:00",
        "media_type": "video",
        "video_url": "https://telesco.pe/low-popularity.mp4",
        "product_refs": [{"route": "fastcart", "code": "63601"}],
        "market_demand_score": 42,
        "popularity_score": 1,
    }
    high_popularity = {
        "source_message_id": 650,
        "source_date": "2026-12-23T17:00:00+00:00",
        "media_type": "video",
        "video_url": "https://telesco.pe/high-popularity.mp4",
        "product_refs": [{"route": "fastcart", "code": "63602"}],
        "market_demand_score": 42,
        "popularity_score": 100,
    }

    chosen, product_ref = pipeline.engine.select_next_candidate(
        [low_popularity, high_popularity], {}
    )

    assert product_ref["code"] == "63601"
    assert chosen["source_message_id"] == 650


def test_main_category_groups_all_fashion_subcategories_together():
    assert pipeline.engine.main_product_category("clothing") == "fashion"
    assert pipeline.engine.main_product_category("footwear") == "fashion"
    assert pipeline.engine.main_product_category("fashion_accessories") == "fashion"
    assert pipeline.engine.main_product_category("audio_wearables") == "technology"


def test_category_rotation_beats_source_age_bands_and_avoids_recent_fashion():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 23, 18, 0, tzinfo=timezone.utc)
    candidates = [
        {"source_message_id": 510, "source_date": "2026-12-23T17:59:00+00:00",
         "product_refs": [{"route": "fastcart", "code": "63101"}],
         "product_category": "clothing", "market_demand_score": 75, "popularity_score": 100},
        {"source_message_id": 511, "source_date": "2026-12-10T12:00:00+00:00",
         "product_refs": [{"route": "fastcart", "code": "63102"}],
         "product_category": "audio_wearables", "market_demand_score": 62, "popularity_score": 78},
        {"source_message_id": 512, "source_date": "2026-12-01T12:00:00+00:00",
         "product_refs": [{"route": "fastcart", "code": "63103"}],
         "product_category": "tools", "market_demand_score": 48, "popularity_score": 63},
        {"source_message_id": 513, "source_date": "2026-12-05T12:00:00+00:00",
         "product_refs": [{"route": "fastcart", "code": "63104"}],
         "product_category": "home_living", "market_demand_score": 55, "popularity_score": 72},
    ]

    ordered = _prioritize_persian_speech_within_product_groups(
        candidates,
        {},
        recent_categories=["fashion", "fashion", "fashion", "fashion"],
        now=now,
    )

    assert ordered[0]["main_product_category"] == "technology"
    assert ordered[1]["main_product_category"] == "home_living"
    assert ordered[-1]["main_product_category"] == "fashion"


def test_category_rotation_uses_market_demand_when_families_are_equally_fresh():
    from datetime import datetime, timezone

    now = datetime(2026, 12, 23, 18, 0, tzinfo=timezone.utc)
    candidates = [
        {"source_message_id": 520, "source_date": "2026-12-23T17:59:00+00:00",
         "product_refs": [{"route": "fastcart", "code": "63201"}],
         "product_category": "tools", "market_demand_score": 50, "popularity_score": 100},
        {"source_message_id": 521, "source_date": "2026-12-23T17:58:00+00:00",
         "product_refs": [{"route": "fastcart", "code": "63202"}],
         "product_category": "smartphones", "market_demand_score": 1, "popularity_score": 0},
        {"source_message_id": 522, "source_date": "2026-12-23T17:57:00+00:00",
         "product_refs": [{"route": "fastcart", "code": "63203"}],
         "product_category": "home_living", "market_demand_score": 56, "popularity_score": 99},
    ]

    ordered = _prioritize_persian_speech_within_product_groups(
        candidates, {}, recent_categories=[], now=now
    )

    assert ordered[0]["main_product_category"] == "technology"


def test_price_selector_can_preserve_category_queue_order():
    old = {
        "source_message_id": 610,
        "source_date": "2026-12-01T12:00:00+00:00",
        "media_type": "video",
        "video_url": "https://telesco.pe/older-first-in-rotation.mp4",
        "product_refs": [{"route": "fastcart", "code": "63301"}],
    }
    newer = {
        "source_message_id": 611,
        "source_date": "2026-12-20T12:00:00+00:00",
        "media_type": "video",
        "video_url": "https://telesco.pe/newer-second-in-rotation.mp4",
        "product_refs": [{"route": "fastcart", "code": "63302"}],
    }

    chosen_default, _ = pipeline.engine.select_next_candidate([old, newer], {})
    chosen_rotation, _ = pipeline.engine.select_next_candidate(
        [old, newer], {}, preserve_queue_order=True
    )

    assert chosen_default["source_message_id"] == 611
    assert chosen_rotation["source_message_id"] == 610


def test_reusable_selector_requests_category_queue_order(monkeypatch):
    observed = {}

    def fake_select(candidates, overrides, sent_codes, store_base, state, **kwargs):
        observed["preserve_queue_order"] = kwargs.get("preserve_queue_order")
        return (
            candidates[0],
            {"route": "fastcart", "code": "63401"},
            {"title": "Product"},
            None,
        )

    monkeypatch.setattr(pipeline.engine, "select_next_price_verified_candidate", fake_select)
    result = _select_reusable_video_candidate(
        [{"source_message_id": 620, "product_refs": [{"route": "fastcart", "code": "63401"}]}],
        {}, set(), "https://shop.affdn.ir", {},
    )

    assert result[0]["source_message_id"] == 620
    assert observed["preserve_queue_order"] is True


def test_reusable_selector_does_not_repeat_price_checks_for_category_rotation(monkeypatch):
    candidates = [
        {
            "source_message_id": 701,
            "source_date": "2026-12-23T12:00:00+00:00",
            "source_caption": "محصول جدید",
            "product_refs": [{"route": "fastcart", "code": "63501"}],
            "product_category": "other",
        },
        {
            "source_message_id": 702,
            "source_date": "2026-12-10T12:00:00+00:00",
            "source_caption": "هندزفری بلوتوثی",
            "product_refs": [{"route": "fastcart", "code": "63502"}],
            "product_category": "audio_wearables",
        },
    ]
    state = {
        "product_category_publish_history": [
            {
                "product_code": "63500",
                "product_main_category": "fashion",
                "product_category": "clothing",
                "published_at": "2026-12-23T11:00:00+00:00",
            }
        ],
        "review_shorts": [],
    }
    observed = []

    def fake_select(remaining, overrides, sent_codes, store_base, selection_state, **kwargs):
        observed.append({
            "source": remaining[0]["source_message_id"],
            "budget": kwargs.get("selection_budget"),
            "preserve": kwargs.get("preserve_queue_order"),
        })
        return (
            remaining[0],
            remaining[0]["product_refs"][0],
            {"title": "ست سویشرت و شلوار مردانه"},
            None,
        )

    monkeypatch.setattr(pipeline.engine, "select_next_price_verified_candidate", fake_select)
    chosen, ref, details, _ = _select_reusable_video_candidate(
        candidates, {}, set(), "https://shop.affdn.ir", state
    )

    # Category rotation already ranked the queue. A recent-family match must
    # never trigger a second round of live product-page requests.
    assert chosen["source_message_id"] == 701
    assert ref["code"] == "63501"
    assert details["title"] == "ست سویشرت و شلوار مردانه"
    assert len(observed) == 1
    assert observed[0]["preserve"] is True
    assert observed[0]["budget"]["used"] == 0


def test_reusable_selector_returns_recent_family_only_when_no_alternative_exists(monkeypatch):
    candidate = {
        "source_message_id": 711,
        "source_caption": "کاپشن مردانه",
        "product_refs": [{"route": "fastcart", "code": "63511"}],
        "product_category": "clothing",
    }
    state = {
        "product_category_publish_history": [
            {
                "product_code": "63510",
                "product_main_category": "fashion",
                "published_at": "2026-12-23T11:00:00+00:00",
            }
        ],
        "review_shorts": [],
    }

    def fake_select(remaining, overrides, sent_codes, store_base, selection_state, **kwargs):
        return remaining[0], candidate["product_refs"][0], {"title": "کاپشن مردانه"}, None

    monkeypatch.setattr(pipeline.engine, "select_next_price_verified_candidate", fake_select)
    chosen, ref, details, _ = _select_reusable_video_candidate(
        [candidate], {}, set(), "https://shop.affdn.ir", state
    )

    assert chosen["source_message_id"] == 711
    assert ref["code"] == "63511"
    assert details["title"] == "کاپشن مردانه"



def test_promotional_hooks_and_platform_hashtags_are_not_product_titles():
    invalid = (
        "#استوری",
        "آفِرچین | شکار تخفیف های واقعی",
        "دیگه لازم نیست دوربین واقعی بخری!",
        "دیگه خبری از دل‌دردای کلافه‌کننده نیست!",
        "با هزینه یک بار کافه رفتن",
        "خداحافظی با غبغب، بدون نیاز به جراحی!",
        "یه آفتاب‌گیر چتری میتونه از کوره شدن ماشینت زمان پارک نجاتت بده",
    )
    for title in invalid:
        assert not pipeline._has_meaningful_product_title(title), title

    valid = (
        "هولدر موبایل 360 درجه",
        "شیکر حرفه ای دوقلو شارژی",
        "گن لیفت صورت",
        "چتر آفتابگیر خودرو",
    )
    for title in valid:
        assert pipeline._has_meaningful_product_title(title), title


def test_verified_publication_title_uses_exact_product_page_name_over_source_hooks():
    examples = (
        ("#استوری\n39224", "هولدر موبایل 360 درجه", "39224"),
        ("با هزینه یک بار کافه رفتن\nکد 48100", "شیکر حرفه ای دوقلو شارژی", "48100"),
        ("خداحافظی با غبغب، بدون نیاز به جراحی!\nکد 50898", "گن لیفت صورت", "50898"),
        ("یه آفتاب‌گیر چتری میتونه از کوره شدن ماشینت زمان پارک نجاتت بده\nچتر آفتابگیر خودرو\nکد 41442", "چتر آفتابگیر خودرو", "41442"),
        ("با یک سردوش، چند تجربه متفاوت از حمام رو امتحان کن!\\nکد 41183", "سردوش حرفه ای چند حالته", "41183"),
        ("دیگه خبری از دل‌دردای کلافه‌کننده نیست!", "کمربند و شکم بند ماساژور دار حرارتی قاعدگی", "47210"),
    )
    for source_caption, page_title, code in examples:
        resolved = pipeline._verified_publication_title(
            source_caption,
            {"title": page_title, "discounted_price": 669000},
            code,
        )
        assert resolved == page_title


def test_caption_builder_cannot_fall_back_to_promotional_hook():
    import pytest

    for hook in (
        "#استوری",
        "با هزینه یک بار کافه رفتن",
        "خداحافظی با غبغب، بدون نیاز به جراحی!",
        "یه آفتاب‌گیر چتری میتونه از کوره شدن ماشینت زمان پارک نجاتت بده",
    ):
        with pytest.raises(RuntimeError, match="product title"):
            build_short_caption(
                hook,
                hook,
                "https://irangajet.affdn.ir/fastcart/12345",
                product_details={"title": hook, "discounted_price": 669000},
                product_code="12345",
                sms_instruction="ثبت سفارش : ارسال عدد ۱۱۲۸۶۸۶ به شماره ۱۰۰۰۸۱",
            )

def test_benefit_headline_for_47210_is_rejected_and_exact_product_page_name_wins(monkeypatch):
    official_title = "کمربند و شکم بند ماساژور دار حرارتی قاعدگی"
    headline = "دیگه خبری از دل‌دردای کلافه‌کننده نیست!"
    assert pipeline._is_promotional_product_title(headline)
    assert not pipeline._has_meaningful_product_title(headline)

    requested_urls = []
    monkeypatch.setattr(
        pipeline.engine,
        "make_affiliate_url",
        lambda *_args, **_kwargs: "https://irangajet.affdn.ir/fastcart/47210",
    )

    def fetch_exact_page(url):
        requested_urls.append(url)
        return {
            "title": official_title,
            "discounted_price": 1489000,
        }

    monkeypatch.setattr(pipeline.engine, "fetch_product_details", fetch_exact_page)
    details = pipeline._resolve_required_product_facts(
        {"route": "fastcart", "code": "47210"},
        "https://irangajet.affdn.ir",
        {
            "title": headline,
            "discounted_price": 1489000,
            "original_price": 1990000,
        },
        headline,
    )

    assert requested_urls == ["https://irangajet.affdn.ir/fastcart/47210"]
    assert details["title"] == official_title
    assert pipeline._format_full_price_toman(details["discounted_price"]) == "۱،۴۸۹،۰۰۰ تومان"



def test_source_video_selector_never_promotes_a_question_as_the_product_name(monkeypatch):
    candidate = {
        "source_message_id": 21415,
        "source_caption": "شما هم مثل خیلی‌ها، تمام روز را با کمردرد و قوز کمر سپری می‌کنید؟",
        "source_video_available": True,
    }
    product_ref = {"route": "fastcart", "code": "46730"}
    monkeypatch.setattr(pipeline.engine, "resolve_product_ref", lambda *_args, **_kwargs: product_ref)
    monkeypatch.setattr(pipeline.engine, "select_next_candidate", lambda *_args, **_kwargs: (candidate, product_ref))

    chosen, ref, details, _ = pipeline.engine.select_next_price_verified_candidate(
        [candidate], {}, set(), "https://irangajet.affdn.ir", {}
    )

    assert chosen is candidate
    assert ref["code"] == "46730"
    assert details["title"] == ""
    assert details["source_title_unverified"] is True


def test_unverified_source_headline_is_replaced_by_exact_product_page_title(monkeypatch):
    official_title = "کمربند اصلاح قوز کمر ضربدری"
    headline = "شما هم مثل خیلی‌ها، تمام روز را با کمردرد و قوز کمر سپری می‌کنید؟"
    requested = []
    monkeypatch.setattr(
        pipeline.engine,
        "make_affiliate_url",
        lambda *_args, **_kwargs: "https://irangajet.affdn.ir/fastcart/46730",
    )

    def fetch_page(url):
        requested.append(url)
        return {"title": official_title, "discounted_price": 1019000}

    monkeypatch.setattr(pipeline.engine, "fetch_product_details", fetch_page)
    details = pipeline._resolve_required_product_facts(
        {"route": "fastcart", "code": "46730"},
        "https://irangajet.affdn.ir",
        {
            "title": headline,
            "discounted_price": 1019000,
            "source_title_unverified": True,
        },
        headline,
        state={"review_shorts": []},
    )

    assert requested == ["https://irangajet.affdn.ir/fastcart/46730"]
    assert details["title"] == official_title
    assert details["title_source"] == "exact_product_page"


def test_unverified_source_headline_uses_exact_product_history_if_page_fails(monkeypatch):
    headline = "شما هم مثل خیلی‌ها، تمام روز را با کمردرد و قوز کمر سپری می‌کنید؟"
    monkeypatch.setattr(
        pipeline.engine,
        "make_affiliate_url",
        lambda *_args, **_kwargs: "https://irangajet.affdn.ir/fastcart/46730",
    )
    monkeypatch.setattr(
        pipeline.engine,
        "fetch_product_details",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("temporary product page failure")),
    )
    details = pipeline._resolve_required_product_facts(
        {"route": "fastcart", "code": "46730"},
        "https://irangajet.affdn.ir",
        {
            "title": headline,
            "discounted_price": 1019000,
            "source_title_unverified": True,
        },
        headline,
        state={
            "review_shorts": [
                {
                    "product_code": "46730",
                    "product_title": "کمربند اصلاح قوز کمر ضربدری مدل 46730",
                    "published_at": "2026-12-25T01:02:42+03:30",
                },
                {
                    "product_code": "46730",
                    "product_title": headline,
                    "published_at": "2026-12-27T07:28:20+03:30",
                },
            ]
        },
    )

    assert details["title"] == "کمربند اصلاح قوز کمر ضربدری مدل 46730"
