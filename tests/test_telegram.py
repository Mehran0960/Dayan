from dayan_engine.telegram import (
    _ChannelParser,
    fetch_public_channel_batch,
    fetch_public_channel_posts,
)


def test_parser_extracts_post_metadata_and_hides_signed_media_url_from_repr():
    html = """
    <div class="tgme_widget_message_wrap js-widget_message_wrap">
      <div class="tgme_widget_message" data-post="Dayan_video/123">
        <div class="tgme_widget_message_text js-message_text">New product<br>Limited offer</div>
        <video class="tgme_widget_message_video" src="https://cdn4.telesco.pe/file/video.mp4?token=secret-signed-token"></video>
        <a class="tgme_widget_message_date" href="https://t.me/Dayan_video/123" title="15 December 2026"></a>
        <span class="tgme_widget_message_views">1.2K</span>
      </div>
    </div>
    """
    parser = _ChannelParser("Dayan_video")
    parser.feed(html)
    assert len(parser.posts) == 1
    post = parser.posts[0]
    assert post.post_id == "123"
    assert post.permalink == "https://t.me/Dayan_video/123"
    assert "New product" in post.text
    assert post.media_type == "video"
    assert post.views == 1200
    assert post.media_url.endswith("token=secret-signed-token")
    assert "secret-signed-token" not in repr(post)


def test_parser_ignores_posts_from_other_channels():
    html = """<div class="tgme_widget_message_wrap"><div class="tgme_widget_message" data-post="another/123"><div class="tgme_widget_message_text">text</div></div></div>"""
    parser = _ChannelParser("Dayan_video")
    parser.feed(html)
    assert parser.posts == []


def test_parser_extracts_older_messages_cursor():
    html = """
    <div class="tgme_widget_message_centered">
      <a class="tme_messages_more js-messages_more" data-before="987"></a>
    </div>
    """
    parser = _ChannelParser("Dayan_video")
    parser.feed(html)
    assert parser.next_before == "987"


class FakeResponse:
    def __init__(self, text, url):
        self.text = text
        self.url = url
        self.status_code = 200


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.responses.pop(0)


def test_fetch_public_channel_posts_follows_bounded_pagination_and_deduplicates():
    page_one = """
    <div class="tgme_widget_message_centered">
      <a class="tme_messages_more js-messages_more" data-before="100"></a>
    </div>
    <div class="tgme_widget_message_wrap">
      <div class="tgme_widget_message" data-post="Dayan_video/101">
        <div class="tgme_widget_message_text">New shoes</div>
        <span class="tgme_widget_message_views">20</span>
      </div>
    </div>
    """
    page_two = """
    <div class="tgme_widget_message_wrap">
      <div class="tgme_widget_message" data-post="Dayan_video/99">
        <div class="tgme_widget_message_text">Old shoes</div>
        <span class="tgme_widget_message_views">10</span>
      </div>
    </div>
    """
    session = FakeSession(
        [
            FakeResponse(page_one, "https://t.me/s/Dayan_video"),
            FakeResponse(page_two, "https://t.me/s/Dayan_video?before=100"),
        ]
    )

    posts = fetch_public_channel_posts(
        "Dayan_video",
        session=session,
        max_pages=2,
    )

    assert [post.post_id for post in posts] == ["99", "101"]
    assert session.calls[0][0] == "https://t.me/s/Dayan_video"
    assert session.calls[1][0] == "https://t.me/s/Dayan_video?before=100"


def test_fetch_public_channel_posts_rejects_unreasonable_page_limits():
    import pytest

    with pytest.raises(ValueError):
        fetch_public_channel_posts("Dayan_video", session=FakeSession([]), max_pages=101)



def test_parser_detects_photo_and_real_post_timestamp_without_misclassifying_avatar():
    html = """
    <div class="tgme_widget_message_wrap">
      <div class="tgme_widget_message" data-post="Dayan_video/222">
        <div class="tgme_widget_message_user_photo">
          <img src="https://cdn4.telesco.pe/file/avatar.jpg">
        </div>
        <a class="tgme_widget_message_photo_wrap 123" style="width:800px;background-image:url('https://cdn4.telesco.pe/file/photo.jpg?token=signed')">
          <div class="tgme_widget_message_photo"></div>
        </a>
        <a class="tgme_widget_message_date" href="https://t.me/Dayan_video/222">
          <time datetime="2026-12-15T10:20:00+00:00">10:20</time>
        </a>
        <span class="tgme_widget_message_views">40</span>
      </div>
    </div>
    """
    parser = _ChannelParser("Dayan_video")
    parser.feed(html)
    post = parser.posts[0]
    assert post.media_type == "image"
    assert post.posted_at == "2026-12-15T10:20:00+00:00"
    assert post.media_url.endswith("photo.jpg?token=signed")


def test_parser_detects_documents_and_audio_without_media_urls():
    html = """
    <div class="tgme_widget_message_wrap">
      <div class="tgme_widget_message" data-post="Dayan_video/223">
        <a class="tgme_widget_message_document_wrap">
          <div class="tgme_widget_message_document"></div>
        </a>
      </div>
    </div>
    """
    parser = _ChannelParser("Dayan_video")
    parser.feed(html)
    assert parser.posts[0].media_type == "document"



def test_fetch_public_channel_batch_returns_cursor_for_next_historical_run():
    page = """
    <div class="tgme_widget_message_centered">
      <a class="tme_messages_more js-messages_more" data-before="9876"></a>
    </div>
    <div class="tgme_widget_message_wrap">
      <div class="tgme_widget_message" data-post="Dayan_video/200">
        <div class="tgme_widget_message_text">Batch page</div>
      </div>
    </div>
    """
    session = FakeSession([FakeResponse(page, "https://t.me/s/Dayan_video")])

    batch = fetch_public_channel_batch(
        "Dayan_video", session=session, max_pages=1
    )

    assert batch.pages_fetched == 1
    assert [post.post_id for post in batch.posts] == ["200"]
    assert batch.next_before == "9876"


def test_fetch_public_channel_batch_resumes_from_cursor_and_detects_end():
    page = """
    <div class="tgme_widget_message_wrap">
      <div class="tgme_widget_message" data-post="Dayan_video/199">
        <div class="tgme_widget_message_text">Older page</div>
      </div>
    </div>
    """
    session = FakeSession([
        FakeResponse(page, "https://t.me/s/Dayan_video?before=9876")
    ])

    batch = fetch_public_channel_batch(
        "Dayan_video", session=session, max_pages=1, before="9876"
    )

    assert batch.pages_fetched == 1
    assert [post.post_id for post in batch.posts] == ["199"]
    assert batch.next_before is None
    assert session.calls[0][0] == "https://t.me/s/Dayan_video?before=9876"
