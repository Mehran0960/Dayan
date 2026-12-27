from __future__ import annotations

from scripts import dayan_edit_published_shorts as edit


def test_update_rubika_edits_the_existing_message_without_reupload(monkeypatch):
    calls = []

    class FakeResponse:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            # Rubika's editMessageText contract may acknowledge success
            # without returning a message object.
            return {"status": "OK"}

    class FakeSession:
        def post(self, url, **kwargs):
            calls.append((url, kwargs))
            return FakeResponse()

    session = FakeSession()
    monkeypatch.setattr(edit.requests, "Session", lambda: session)
    monkeypatch.setenv("RUBIKA_BOT_TOKEN", "test-token")
    monkeypatch.setenv("RUBIKA_CHANNEL_ID", "offerchin-channel")
    monkeypatch.setenv("RUBIKA_CHANNEL_USERNAME", "offerchin")

    edit.update_rubika(
        "2021617293084588651",
        "🛍 چتر آفتابگیر خودرو\n\nقیمت: ۱،۳۶۹،۰۰۰ تومان",
    )

    assert len(calls) == 1
    url, kwargs = calls[0]
    assert url.endswith("/test-token/editMessageText")
    assert kwargs["json"] == {
        "chat_id": "offerchin-channel",
        "message_id": "2021617293084588651",
        "text": "🛍 چتر آفتابگیر خودرو\n\nقیمت: ۱،۳۶۹،۰۰۰ تومان",
    }
