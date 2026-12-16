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
        self.next_before: str | None = None
        self.current: dict[str, Any] | None = None
        self.wrapper_depth = 0
        self.text_stack: list[str] | None = None
        self.text_parts: list[str] = []

    def _record_media(self, media_type: str, media_url: str | None = None) -> None:
        if self.current is None:
            return
        existing = self.current.get("media_type")
        if not existing:
            self.current["media_type"] = media_type
        elif existing != media_type and existing != "mixed":
            self.current["media_type"] = "mixed"
        if media_url and media_url.startswith("https://cdn4.telesco.pe/"):
            self.current["media_url"] = media_url

    def handle_starttag(self, tag: str, attrs_list: list[tuple[str, str | None]]) -> None:
        attrs = dict(attrs_list)
        classes = set((attrs.get("class") or "").split())

        if tag == "a" and "tme_messages_more" in classes:
            cursor = attrs.get("data-before")
            if not cursor:
                href = attrs.get("href") or ""
                match = re.search(r"[?&]before=(\d+)", href)
                cursor = match.group(1) if match else None
            if cursor and cursor.isdigit():
                self.next_before = cursor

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

        # Telegram exposes the actual post time on a nested <time datetime="...">.
        if tag == "time" and attrs.get("datetime"):
            self.current["posted_at"] = attrs["datetime"]

        # Classify message media wrappers, not arbitrary <img> tags: user avatars
        # are also served from Telegram's CDN and were false-positive images.
        if "tgme_widget_message_video_player" in classes or tag == "video":
            self._record_media("video", attrs.get("src"))
        elif "tgme_widget_message_photo_wrap" in classes:
            style = attrs.get("style") or ""
            match = re.search(
                r"""background-image\s*:\s*url\(['"]?(https://cdn4\.telesco\.pe/[^'")]+)""",
                style,
            )
            self._record_media("image", match.group(1) if match else None)
        elif any("document" in value or value.endswith("_file") for value in classes):
            self._record_media("document")
        elif any("audio" in value or "voice_player" in value for value in classes):
            self._record_media("audio")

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


@dataclass(frozen=True)
class TelegramFeedBatch:
    posts: list[TelegramPost]
    next_before: str | None
    pages_fetched: int


def fetch_public_channel_batch(
    channel: str = "Dayan_video",
    *,
    session: requests.Session | None = None,
    timeout: tuple[float, float] = (5.0, 20.0),
    max_pages: int = 8,
    before: str | None = None,
) -> TelegramFeedBatch:
    """Fetch a bounded public-channel page batch and expose its older-page cursor."""
    if not re.fullmatch(r"[A-Za-z0-9_]{5,32}", channel):
        raise ValueError("Invalid public Telegram channel name.")
    if not isinstance(max_pages, int) or isinstance(max_pages, bool) or not 1 <= max_pages <= 100:
        raise ValueError("max_pages must be between 1 and 100.")
    if before is not None and (not isinstance(before, str) or not before.isdigit()):
        raise ValueError("before must contain only numeric cursor characters.")

    owns_session = session is None
    http = session or requests.Session()
    base_url = f"https://t.me/s/{channel}"
    cursor: str | None = before
    visited_cursors: set[str] = set()
    if cursor:
        visited_cursors.add(cursor)
    posts_by_id: dict[str, TelegramPost] = {}
    pages_fetched = 0

    try:
        for page_number in range(max_pages):
            page_url = base_url if cursor is None else f"{base_url}?before={cursor}"
            try:
                response = http.get(
                    page_url,
                    headers={"User-Agent": "dayan-engine/0.3.0", "Accept": "text/html"},
                    timeout=timeout,
                    allow_redirects=True,
                )
            except requests.RequestException:
                if page_number == 0:
                    raise TelegramFeedError(
                        "Could not retrieve the public Telegram channel."
                    ) from None
                break

            parsed_url = urlparse(response.url)
            final_host = parsed_url.hostname
            expected_path = f"/s/{channel}"
            if final_host not in {"t.me", "www.t.me"} or parsed_url.path != expected_path:
                if page_number == 0:
                    raise TelegramFeedError(
                        "Telegram redirected to an unexpected page."
                    )
                break
            if not 200 <= response.status_code < 300:
                if page_number == 0:
                    raise TelegramFeedError(
                        f"Telegram feed request failed (HTTP {response.status_code})."
                    )
                break

            pages_fetched += 1
            parser = _ChannelParser(channel)
            parser.feed(response.text)
            for post in parser.posts:
                if post.post_id:
                    posts_by_id[post.post_id] = post

            next_cursor = parser.next_before
            if not next_cursor or next_cursor in visited_cursors:
                cursor = None
                break
            visited_cursors.add(next_cursor)
            cursor = next_cursor
    finally:
        if owns_session:
            http.close()

    def sort_key(post: TelegramPost) -> tuple[int, str]:
        post_id = post.post_id or ""
        return (0, f"{int(post_id):020d}") if post_id.isdigit() else (1, post_id)

    return TelegramFeedBatch(
        posts=sorted(posts_by_id.values(), key=sort_key),
        next_before=cursor,
        pages_fetched=pages_fetched,
    )


def fetch_public_channel_posts(
    channel: str = "Dayan_video",
    *,
    session: requests.Session | None = None,
    timeout: tuple[float, float] = (5.0, 20.0),
    max_pages: int = 8,
) -> list[TelegramPost]:
    """Compatibility wrapper returning only posts from a bounded public scan."""
    return fetch_public_channel_batch(
        channel,
        session=session,
        timeout=timeout,
        max_pages=max_pages,
    ).posts
