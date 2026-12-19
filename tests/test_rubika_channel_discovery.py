from scripts import dayan_rubika_channel_discovery as discovery


def test_normalizes_optional_at_prefix_and_case():
    assert discovery.normalize_username(" @OfferChin ") == "offerchin"


def test_extracts_unique_chat_ids_without_reading_message_content():
    updates = [
        {"type": "NewMessage", "chat_id": "c1", "new_message": {"text": "private text"}},
        {"type": "NewMessage", "chat_id": "c1", "new_message": {"text": "another"}},
        {"type": "EventData", "chat": {"chat_id": "c2"}},
        {"type": "NewMessage", "new_message": {"text": "no chat id"}},
        None,
    ]
    assert discovery.extract_chat_ids(updates) == ["c1", "c2"]


def test_matches_target_channel_by_exact_username_and_channel_type():
    assert discovery.is_target_channel(
        {"chat_type": "Channel", "username": "offerchin", "title": "آفرچین"},
        "@OfferChin",
    )


def test_rejects_title_only_match_when_username_is_missing():
    assert not discovery.is_target_channel(
        {"chat_type": "Channel", "title": "OfferChin"},
        "offerchin",
    )


def test_rejects_private_chat_with_same_username():
    assert not discovery.is_target_channel(
        {"chat_type": "User", "username": "offerchin", "title": "OfferChin"},
        "offerchin",
    )


def test_rejects_missing_channel_type():
    assert not discovery.is_target_channel(
        {"username": "offerchin", "title": "آفرچین"},
        "offerchin",
    )


def test_rejects_similar_but_not_exact_username():
    assert not discovery.is_target_channel(
        {"chat_type": "Channel", "username": "offerchin_news", "title": "Other"},
        "offerchin",
    )


def test_resolves_public_username_before_requiring_updates(monkeypatch):
    calls = []

    def fake_post(token, method, body=None):
        calls.append((method, body or {}))
        if method == "getMe":
            return {"bot": {"username": "dayan_publisher_bot"}}
        if method == "getChat" and (body or {}).get("chat_id") == "@offerchin":
            return {
                "chat": {
                    "chat_id": "rubika-channel-guid",
                    "chat_type": "Channel",
                    "username": "offerchin",
                    "title": "آفِرچین",
                }
            }
        raise AssertionError("getUpdates should not be needed after direct username lookup")

    monkeypatch.setattr(discovery, "_post", fake_post)
    channel_id, details = discovery.resolve_channel_id("test-token", "@OfferChin")

    assert channel_id == "rubika-channel-guid"
    assert details["source"] == "username_lookup"
    assert details["channel_username"] == "offerchin"
    assert [method for method, _ in calls] == ["getMe", "getChat"]


def test_configured_channel_id_is_verified_before_use(monkeypatch):
    calls = []

    def fake_post(token, method, body=None):
        calls.append((method, body or {}))
        if method == "getMe":
            return {"username": "dayan_publisher_bot"}
        if method == "getChat" and (body or {}).get("chat_id") == "manual-guid":
            return {
                "data": {
                    "chat": {
                        "chat_id": "manual-guid",
                        "chat_type": "Channel",
                        "username": "offerchin",
                    }
                }
            }
        raise AssertionError("Configured ID should be sufficient")

    monkeypatch.setattr(discovery, "_post", fake_post)
    channel_id, details = discovery.resolve_channel_id(
        "test-token", "offerchin", "manual-guid"
    )

    assert channel_id == "manual-guid"
    assert details["source"] == "configured_secret"
    assert [method for method, _ in calls] == ["getMe", "getChat"]


def test_falls_back_to_updates_when_direct_username_lookup_is_unavailable(monkeypatch):
    def fake_post(token, method, body=None):
        if method == "getMe":
            return {"username": "dayan_publisher_bot"}
        if method == "getChat":
            if (body or {}).get("chat_id") == "channel-guid":
                return {
                    "chat": {
                        "chat_id": "channel-guid",
                        "chat_type": "Channel",
                        "username": "offerchin",
                    }
                }
            raise RuntimeError("username lookup unsupported")
        if method == "getUpdates":
            return {"updates": [{"chat_id": "channel-guid"}]}
        raise AssertionError(method)

    monkeypatch.setattr(discovery, "_post", fake_post)
    channel_id, details = discovery.resolve_channel_id("test-token", "offerchin")

    assert channel_id == "channel-guid"
    assert details["source"] == "updates_fallback"
    assert details["updates_received"] == 1


def test_reports_actionable_manual_secret_fallback_when_no_update_exists(monkeypatch):
    def fake_post(token, method, body=None):
        if method == "getMe":
            return {"username": "dayan_publisher_bot"}
        if method == "getUpdates":
            return {"updates": []}
        raise RuntimeError("not found")

    monkeypatch.setattr(discovery, "_post", fake_post)
    try:
        discovery.resolve_channel_id("test-token", "offerchin")
    except RuntimeError as exc:
        assert "RUBIKA_CHANNEL_ID" in str(exc)
    else:
        raise AssertionError("Expected missing channel ID to be reported")
