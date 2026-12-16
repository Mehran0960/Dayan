from pathlib import Path
import importlib.util


SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "dayan_content_asset_index.py"
SPEC = importlib.util.spec_from_file_location("dayan_content_asset_index", SCRIPT_PATH)
INDEXER = importlib.util.module_from_spec(SPEC)
assert SPEC is not None and SPEC.loader is not None
SPEC.loader.exec_module(INDEXER)


def test_latest_indexer_defaults_to_two_pages_and_caps_manual_runs_at_eight():
    assert INDEXER.DEFAULT_LATEST_PAGES == 2
    assert INDEXER.MAX_LATEST_PAGES == 8


def test_latest_indexer_fetches_only_recent_pages_without_historical_cursor(monkeypatch):
    calls = []

    class Batch:
        posts = ["newest-post"]
        pages_fetched = 2
        next_before = "older-history-cursor"

    def fake_fetch(channel, *, max_pages):
        calls.append((channel, max_pages))
        return Batch()

    monkeypatch.setattr(INDEXER, "fetch_public_channel_batch", fake_fetch)

    posts, pages = INDEXER.collect_latest_posts(2)

    assert posts == ["newest-post"]
    assert pages == 2
    assert calls == [("Dayan_video", 2)]


def test_latest_indexer_rejects_large_historical_backfill():
    try:
        INDEXER.collect_latest_posts(100)
    except ValueError as exc:
        assert "between 1 and 8" in str(exc)
    else:
        raise AssertionError("Historical 100-page backfill must be disabled.")
