from dayan_engine.telegram import _ChannelParser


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
