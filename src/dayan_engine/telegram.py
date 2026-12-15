"""Read-only parser for publicly visible Telegram channel posts.

Telegram media URLs embedded in public channel HTML are signed and temporary.
They are retained only in memory and excluded from dataclass representations.
This module never posts to Telegram and never downloads media.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from html.parser import HTMLParser
import re
from typing import Any
from urllib.parse import urlparse

import requests


class TelegramFeedError(RuntimeError):
    """Sanitized public Telegram feed error."""


@dataclass(frozen=True)
class TelegramPost:
    channel: str
    post_id: str | None
    permalink: str | None
    text: str
    posted_at: str | None
    views: int | None
    media_type: str | None
    media_url: str | None = field(default=None, repr=False, compare=False)


class _ChannelParser(HTMLParser):
    VOID_TAGS = {
        "area", "base", "br", "col", "embed", "hr", "img", "input",
        "link", "meta", "param", "source", "track", "wbr",
    }

    def __init__(self, channel: str) -> None:
        super().__init__(convert_charrefs=True)
        self.channel = channel
        self.posts: list[TelegramPost] = []
        self.current: dict[str, Any] | None = None
        self.wrapper_depth = 0
        self.text_stack: list[str] | None = None
        self.text_parts: list[str] = []

    def handle_starttag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        attrs = dict(attrs_list)
        classes = set((attrs.get("class") or "").split())

        if self.current is None and tag == "div" and "tgme_widget_message_wrap" in classes:
            self.current = {
                "post_id": None,
                "permalink": None,
                "posted_at": None,
                "views": None,
                "media_type": None,
                "media_url": None,
            }
            self.wrapper_depth = 1
            self.text_stack = None
            self.text_parts = []
            return

        if self.current is None:
            return

        if tag == "div":
            self.wrapper_depth += 1

        data_post = attrs.get("data-post")
        if data_post and "/" in data_post:
            post_channel, post_id = data_post.rsplit("/", 1)
            if post_channel == self.channel:
                self.current["post_id"] = post_id

        if "tgme_widget_message_text" in classes:
            self.text_stack = [tag]
        elif self.text_stack is not None and tag not in self.VOID_TAGS:
            self.text_stack.append(tag)

        if "tgme_widget_message_date" in classes:
            href = attrs.get("href")
            title = attrs.get("title") or attrs.get("datetime")
            if href and href.startswith("https://t.me/"):
                self.current["permalink"] = href
            if title:
                self.current["posted_at"] = title

        if tag == "video":
            self.current["media_type"] = "video"
            src = attrs.get("src")
            if src and src.startswith("https://cdn4.telesco.pe/"):
                self.current["media_url"] = src
        elif tag == "img" and self.current["media_type"] is None:
            src = attrs.get("src")
            if src and "cdn4.telesco.pe" in src:
                self.current["media_type"] = "image"
                self.current["media_url"] = src

        if "tgme_widget_message_views" in classes:
            self.current["views"] = ""

    def handle_endtag(self, tag: str) -> None:
        if self.current is None:
            return

        if self.text_stack is not None:
            if tag in self.text_stack:
                index = len(self.text_stack) - 1 - self.text_stack[::-1].index(tag)
                self.text_stack = self.text_stack[:index]
                if not self.text_stack:
                    self.text_stack = None
            if tag == "br":
                self.text_parts.append("\n")

        if tag == "div":
            self.wrapper_depth -= 1
            if self.wrapper_depth <= 0:
                self._finish_post()

    def handle_data(self, data: str) -> None:
        if self.current is None:
            return
        if self.text_stack is not None:
            self.text_parts.append(data)
        if self.current.get("views") == "":
            self.current["views"] = data.strip()

    def _finish_post(self) -> None:
        assert self.current is not None
        post_id = self.current.get("post_id")
        permalink = self.current.get("permalink")
        if post_id and not permalink:
            permalink = f"https://t.me/{self.channel}/{post_id}"

        raw_views = str(self.current.get("views") or "").strip().lower().replace(",", "")
        multiplier = 1
        if raw_views.endswith("k"):
            multiplier = 1_000
            raw_views = raw_views[:-1]
        elif raw_views.endswith("m"):
            multiplier = 1_000_000
            raw_views = raw_views[:-1]
        try:
            views = int(float(raw_views) * multiplier) if raw_views else None
        except ValueError:
            views = None

        text = " ".join("".join(self.text_parts).split())
        if not post_id:
            self.current = None
            self.wrapper_depth = 0
            self.text_stack = None
            self.text_parts = []
            return

        self.posts.append(
            TelegramPost(
                channel=self.channel,
                post_id=post_id,
                permalink=permalink,
                text=text,
                posted_at=self.current.get("posted_at"),
                views=views,
                media_type=self.current.get("media_type"),
                media_url=self.current.get("media_url"),
            )
        )
        self.current = None
        self.wrapper_depth = 0
        self.text_stack = None
        self.text_parts = []


def fetch_public_channel_posts(
    channel: str = "Dayan_video",
    *,
    session: requests.Session | None = None,
    timeout: tuple[float, float] = (5.0, 20.0),
) -> list[TelegramPost]:
    """Fetch visible posts from t.me/s/<channel>; no Telegram login is used."""
    if not re.fullmatch(r"[A-Za-z0-9_]{5,32}", channel):
        raise ValueError("Invalid public Telegram channel name.")

    owns_session = session is None
    http = session or requests.Session()
    try:
        try:
            response = http.get(
                f"https://t.me/s/{channel}",
                headers={"User-Agent": "dayan-engine/0.2.0", "Accept": "text/html"},
                timeout=timeout,
                allow_redirects=True,
            )
        except requests.RequestException:
            raise TelegramFeedError("Could not retrieve the public Telegram channel.") from None
    finally:
        if owns_session:
            http.close()

    final_host = urlparse(response.url).hostname
    if final_host not in {"t.me", "www.t.me"}:
        raise TelegramFeedError("Telegram redirected to an unexpected host.")
    if not 200 <= response.status_code < 300:
        raise TelegramFeedError(
            f"Telegram feed request failed (HTTP {response.status_code})."
        )

    parser = _ChannelParser(channel)
    parser.feed(response.text)
    return [post for post in parser.posts if post.post_id]
