from __future__ import annotations

import pytest

from dayan_engine.destinations.aparat_shorts import (
    AparatShortsReadError,
    diff_channel_shorts,
    list_channel_shorts,
)


class _Response:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        return self.payload


class _Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.headers = {}
        self.calls = []

    def get(self, url, *, params=None, timeout=None):
        self.calls.append((url, params, timeout))
        return self.responses.pop(0)


def _identity(username="OfferChin", channel_id="15171115"):
    return _Response({"data": {"attributes": {"username": username, "id": channel_id}}})


def test_lists_public_channel_shorts_without_account_cookies():
    session = _Session([
        _identity(),
        _Response({
            "status": "ok",
            "message": "success",
            "data": {
                "posts": [{
                    "id": "post-1",
                    "short_videos": [
                        {"id": "video-1", "duration": 12.5, "ratio": "9:16"}
                    ],
                    "description": "تست کوتاه",
                    "created_at": 1798213936,
                    "user": {"id": "15171115", "username": "OfferChin"},
                    "stats": {"views": 123},
                }],
                "from": 1,
                "count": 1,
                "load_more": "",
            },
        }),
    ])

    result = list_channel_shorts("@OfferChin", session=session)

    assert result["channel_username"] == "OfferChin"
    assert result["channel_id"] == "15171115"
    assert result["count"] == 1
    assert result["posts"][0]["post_id"] == "post-1"
    assert result["posts"][0]["videos"][0]["duration_seconds"] == 12.5
    assert result["posts"][0]["views"] == 123
    assert "Cookie" not in session.headers
    assert len(session.calls) == 2
    assert session.calls[1][1] == {"from": 1, "count": 20}


def test_empty_shorts_feed_is_a_valid_result():
    session = _Session([
        _identity(),
        _Response({"status": "ok", "data": {"posts": [], "from": 1, "count": 0}}),
    ])

    result = list_channel_shorts("OfferChin", session=session)

    assert result["posts"] == []
    assert result["count"] == 0
    assert result["has_more"] is False


def test_rejects_mismatched_public_channel_identity():
    session = _Session([
        _identity(username="AnotherChannel"),
    ])

    with pytest.raises(AparatShortsReadError, match="different channel identity"):
        list_channel_shorts("OfferChin", session=session)


def test_rejects_malformed_shorts_payload():
    session = _Session([
        _identity(),
        _Response({"status": "ok", "data": {"posts": "not-a-list"}}),
    ])

    with pytest.raises(AparatShortsReadError, match="missing or malformed"):
        list_channel_shorts("OfferChin", session=session)


def test_rejects_invalid_username_and_pagination():
    with pytest.raises(ValueError):
        list_channel_shorts("Offer Chin")
    with pytest.raises(ValueError):
        list_channel_shorts("OfferChin", count=100)
    with pytest.raises(ValueError):
        list_channel_shorts("OfferChin", from_=0)


def test_diff_only_reports_new_post_ids_for_the_same_channel():
    before = {
        "channel_username": "OfferChin",
        "channel_id": "15171115",
        "posts": [{"post_id": "old-1"}],
    }
    after = {
        "channel_username": "OfferChin",
        "channel_id": "15171115",
        "posts": [{"post_id": "new-1"}, {"post_id": "old-1"}],
    }

    result = diff_channel_shorts(before, after)

    assert result["new_shorts_detected"] is True
    assert [post["post_id"] for post in result["new_posts"]] == ["new-1"]
    assert result["exact_upload_verified"] is False


def test_diff_rejects_cross_channel_snapshots():
    with pytest.raises(ValueError, match="different channels"):
        diff_channel_shorts(
            {"channel_username": "OfferChin", "channel_id": "1", "posts": []},
            {"channel_username": "Other", "channel_id": "2", "posts": []},
        )
