from scripts.dayan_publication_gate import publication_happened_for_run


def test_scheduler_poll_that_did_not_publish_does_not_start_self_heal():
    state = {"last_published_at": "2026-12-20T20:00:00+00:00"}
    assert not publication_happened_for_run(state, "2026-12-20T20:05:00+00:00")


def test_a_persisted_publication_during_the_run_starts_self_heal():
    state = {"last_published_at": "2026-12-20T20:05:10+00:00"}
    assert publication_happened_for_run(state, "2026-12-20T20:05:00+00:00")


def test_missing_or_unparseable_timestamps_fail_closed():
    assert not publication_happened_for_run({}, "2026-12-20T20:05:00+00:00")
    assert not publication_happened_for_run(
        {"last_published_at": "not-a-time"}, "2026-12-20T20:05:00+00:00"
    )
