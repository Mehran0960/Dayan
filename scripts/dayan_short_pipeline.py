from __future__ import annotations

import asyncio
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import requests

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
from dayan_test_publisher import relay as engine  # noqa: E402

TARGET_CHANNEL = "@testeentesharedayan"
MAX_SOURCE_BYTES = 49 * 1024 * 1024
MAX_OUTPUT_BYTES = 48 * 1024 * 1024
MAX_SHORT_SECONDS = 58
VOICE = "fa-IR-FaridNeural"


def build_video_title(product_title: str, max_chars: int = 72) -> str:
    title = re.sub(r"\s+", " ", str(product_title or "")).strip(" -|،؛:")
    if not title:
        title = "معرفی یک محصول کاربردی"
    if len(title) > max_chars:
        title = title[: max_chars - 1].rsplit(" ", 1)[0].rstrip() + "…"
    return title


FA_DIGITS = str.maketrans("0123456789", "۰۱۲۳۴۵۶۷۸۹")


def _fa_digits(value: object) -> str:
    return str(value).translate(FA_DIGITS)


def _compact_price_toman(raw_value: object) -> str | None:
    if raw_value is None:
        return None
    digits = re.sub(r"\D", "", engine.normalize_digits(str(raw_value)))
    if not digits:
        return None
    amount = int(digits)
    # Dayan's banner intentionally expresses toman prices in thousands
    # (e.g. 1,999,000 -> 1999 toman) to keep the visual short.
    if amount >= 100_000 and amount % 1_000 == 0:
        return _fa_digits(amount // 1_000)
    return None


def build_narration(
    product_title: str,
    source_caption: str,
    product_details: dict | None = None,
    product_code: str | None = None,
) -> str:
    title = build_video_title(product_title, 68)
    feature = engine.summarize_source_description(source_caption, max_chars=105)
    parts = [title]
    if feature and feature.casefold() not in title.casefold():
        parts.append(feature)
    short_price = _compact_price_toman((product_details or {}).get("discounted_price"))
    if short_price:
        parts.append(f"قیمت: {short_price} تومان.")
    if product_code:
        parts.append(f"کد محصول برای استعلام: {_fa_digits(product_code)}.")
    parts.append(
        "پرداخت در محل، ضمانت تعویض و برگشت، و ارسال طی چند روز کاری."
    )
    parts.append("برای بررسی قیمت و موجودی به‌روز و سفارش، لینک اختصاصی خرید در توضیحات ویدئو قرار دارد.")
    return " ".join(parts)


def build_short_caption(
    product_title: str,
    source_caption: str,
    affiliate_url: str,
    product_details: dict | None = None,
    product_code: str | None = None,
) -> str:
    title = html.escape(build_video_title(product_title, 90))
    feature = html.escape(
        engine.summarize_source_description(source_caption, max_chars=180)
    )
    parts = [f"🛍 <b>{title}</b>"]
    if feature:
        parts.append(feature)
    short_price = _compact_price_toman((product_details or {}).get("discounted_price"))
    if short_price:
        parts.append(f"💰 <b>قیمت: {short_price} تومان</b>")
    if product_code:
        parts.append(f"🧾 کد محصول برای استعلام: <b>{_fa_digits(product_code)}</b>")
    parts.extend([
        "✅ پرداخت در محل",
        "🔄 ضمانت تعویض و برگشت",
        "🚚 ارسال طی چند روز کاری",
        "برای مشاهده قیمت و موجودی به‌روز، دکمه خرید را بزنید.",
    ])
    safe_url = html.escape(affiliate_url, quote=True)
    parts.extend([
        f'🔗 <a href="{safe_url}">لینک اختصاصی خرید</a>',
        "این لینک، لینک همکاری در فروش اختصاصی ماست.",
    ])
    caption = "\n\n".join(parts)
    return caption[:1000]


def _run(command: list[str], timeout: int = 180) -> str:
    try:
        result = subprocess.run(
            command, check=True, capture_output=True, text=True, timeout=timeout
        )
    except subprocess.CalledProcessError as exc:
        # Never print command arguments that may contain private URLs or tokens.
        tail = (exc.stderr or "")[-1200:]
        raise RuntimeError(f"Media processing failed: {tail}") from None
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"Media processing unavailable ({type(exc).__name__}).") from None
    return (result.stdout or "").strip()


def _probe_duration(path: Path) -> float:
    raw = _run([
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(path),
    ], timeout=30)
    try:
        duration = float(raw)
    except ValueError:
        raise RuntimeError("Downloaded source video has no valid duration.") from None
    if duration < 5:
        raise RuntimeError("Source video is too short to create a useful Short.")
    return duration


def _has_audio(path: Path) -> bool:
    raw = _run([
        "ffprobe", "-v", "error", "-select_streams", "a:0",
        "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(path),
    ], timeout=30)
    return bool(raw.strip())


def _download_source(source_id: int, destination: Path) -> None:
    media_url = engine.refresh_video_url(source_id)
    parsed = urlparse(media_url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or not (
        host == "telesco.pe" or host.endswith(".telesco.pe")
    ):
        raise RuntimeError("Refusing to download media from an unexpected host.")
    total = 0
    with engine.SESSION.get(media_url, stream=True, timeout=(15, 120)) as response:
        response.raise_for_status()
        content_type = (response.headers.get("Content-Type") or "").lower()
        if "video" not in content_type and "octet-stream" not in content_type:
            raise RuntimeError("Telegram source did not return a video file.")
        length = response.headers.get("Content-Length")
        if length and int(length) > MAX_SOURCE_BYTES:
            raise RuntimeError("Source video exceeds the safe download limit.")
        with destination.open("wb") as target:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if not chunk:
                    continue
                total += len(chunk)
                if total > MAX_SOURCE_BYTES:
                    raise RuntimeError("Source video exceeded the safe download limit.")
                target.write(chunk)
    if total < 1024:
        raise RuntimeError("Downloaded source video is empty or incomplete.")


async def _make_voiceover(text: str, output: Path) -> None:
    try:
        import edge_tts
        communicate = edge_tts.Communicate(text, VOICE, rate="+8%")
        await communicate.save(str(output))
    except Exception as exc:
        raise RuntimeError(
            f"Persian voice generation failed ({type(exc).__name__}); no post was sent."
        ) from None


def _ass_time(seconds: float) -> str:
    centiseconds = max(0, int(seconds * 100))
    hours, remainder = divmod(centiseconds, 360000)
    minutes, remainder = divmod(remainder, 6000)
    whole_seconds, fraction = divmod(remainder, 100)
    return f"{hours}:{minutes:02d}:{whole_seconds:02d}.{fraction:02d}"


def _ass_escape(value: str) -> str:
    return (
        str(value or "").replace("\\", r"\\")
        .replace("{", r"\{").replace("}", r"\}")
        .replace("\n", r"\N")
    )


def _find_font() -> tuple[str, str]:
    family = _run(["fc-match", "-f", "%{family}", "Noto Naskh Arabic"], timeout=15)
    font_file = _run(["fc-match", "-f", "%{file}", "Noto Naskh Arabic"], timeout=15)
    if not font_file or not Path(font_file).exists():
        raise RuntimeError("Persian subtitle font is not available on the runner.")
    return family.split(",")[0].strip(), str(Path(font_file).parent)


def _write_ass(path: Path, title: str, narration: str, narration_seconds: float) -> tuple[str, str]:
    font_name, fonts_dir = _find_font()
    subtitle = textwrap.fill(narration, width=28, break_long_words=False)
    ass = f"""[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Title,{font_name},54,&H00FFFFFF,&H000000FF,&H00101010,&H99000000,1,0,0,0,100,100,0,0,1,3,2,8,90,90,250,1
Style: Spoken,{font_name},43,&H00FFFFFF,&H000000FF,&H00000000,&HAA000000,1,0,0,0,100,100,0,0,1,3,1,2,95,95,185,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,{_ass_time(MAX_SHORT_SECONDS)},Title,,0,0,0,,{_ass_escape(textwrap.fill(title, width=24, break_long_words=False))}
Dialogue: 1,0:00:00.00,{_ass_time(min(narration_seconds + 0.6, MAX_SHORT_SECONDS))},Spoken,,0,0,0,,{_ass_escape(subtitle)}
"""
    path.write_text(ass, encoding="utf-8-sig")
    return font_name, fonts_dir


def render_vertical_short(source: Path, voice: Path, output: Path,
                          title: str, narration: str, duration: float,
                          work_dir: Path) -> None:
    voice_duration = _probe_duration(voice)
    ass_path = work_dir / "captions.ass"
    _, fonts_dir = _write_ass(ass_path, title, narration, voice_duration)
    subtitle_filter = (
        f"subtitles='{ass_path.as_posix()}':fontsdir='{fonts_dir}'"
    )
    video_filter = (
        "[0:v]split=2[bgsrc][fgsrc];"
        "[bgsrc]scale=1080:1920:force_original_aspect_ratio=increase,"
        "crop=1080:1920,boxblur=24:10[bg];"
        "[fgsrc]scale=1000:1320:force_original_aspect_ratio=decrease:"
        "flags=lanczos,pad=1000:1320:(ow-iw)/2:(oh-ih)/2:color=black@0[fg];"
        f"[bg][fg]overlay=(W-w)/2:300:shortest=1,{subtitle_filter}[v]"
    )
    if _has_audio(source):
        audio_filter = (
            "[0:a]volume=0.16[original];[1:a]volume=1.0[voice];"
            "[original][voice]amix=inputs=2:duration=longest:"
            "dropout_transition=2,apad[a]"
        )
    else:
        audio_filter = "[1:a]apad[a]"
    _run([
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-i", str(source), "-i", str(voice),
        "-filter_complex", video_filter + ";" + audio_filter,
        "-map", "[v]", "-map", "[a]",
        "-t", f"{min(duration, MAX_SHORT_SECONDS):.2f}",
        "-r", "30", "-c:v", "libx264", "-preset", "veryfast",
        "-crf", "24", "-maxrate", "2200k", "-bufsize", "4400k",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart", str(output),
    ], timeout=900)
    if not output.exists() or output.stat().st_size < 10_000:
        raise RuntimeError("Short render did not produce a valid video file.")
    if output.stat().st_size > MAX_OUTPUT_BYTES:
        raise RuntimeError("Rendered Short exceeds the safe Telegram upload limit.")


def _verify_telegram_destination(bot_token: str) -> None:
    def call(method: str, **params):
        response = requests.post(
            f"https://api.telegram.org/bot{bot_token}/{method}",
            data=params, timeout=25,
        )
        data = response.json()
        if response.status_code != 200 or not data.get("ok"):
            raise RuntimeError(f"Telegram {method} verification failed.")
        return data["result"]

    bot = call("getMe")
    channel = call("getChat", chat_id=TARGET_CHANNEL)
    member = call(
        "getChatMember", chat_id=TARGET_CHANNEL, user_id=bot["id"]
    )
    if member.get("status") not in ("administrator", "creator") or (
        member.get("can_post_messages") is False
    ):
        raise RuntimeError("Telegram bot cannot post in the review channel.")
    print(f"Telegram review destination verified: {channel.get('title', TARGET_CHANNEL)}")


def _send_review_short(bot_token: str, video: Path, title: str,
                       caption: str, affiliate_url: str) -> int:
    payload = {
        "chat_id": TARGET_CHANNEL,
        "caption": caption,
        "parse_mode": "HTML",
        "supports_streaming": "true",
        "reply_markup": json.dumps({
            "inline_keyboard": [[{
                "text": "🛍 مشاهده محصول و خرید",
                "url": affiliate_url,
            }]]
        }, ensure_ascii=False),
    }
    with video.open("rb") as media:
        response = requests.post(
            f"https://api.telegram.org/bot{bot_token}/sendVideo",
            data=payload,
            files={"video": (f"dayan-short-{title[:24]}.mp4", media, "video/mp4")},
            timeout=(30, 240),
        )
    try:
        result = response.json()
    except ValueError:
        raise RuntimeError("Telegram returned an unreadable upload response.") from None
    if response.status_code != 200 or not result.get("ok"):
        # Never include the bot URL or token in logs.
        raise RuntimeError(
            f"Telegram short upload failed (HTTP {response.status_code})."
        )
    return int(result["result"]["message_id"])


def _recent_video_posts(posts, now):
    recent = []
    for item in posts:
        if not item.get("video_url") or not item.get("source_date"):
            continue
        try:
            posted = datetime.fromisoformat(
                str(item["source_date"]).replace("Z", "+00:00")
            )
            if posted.tzinfo is None:
                posted = posted.replace(tzinfo=timezone.utc)
            age = (now.astimezone(timezone.utc) - posted.astimezone(timezone.utc)).total_seconds() / 86400
        except (TypeError, ValueError):
            continue
        if 0 <= age <= 30:
            recent.append(item)
    return recent


def publish_best_review_short() -> bool:
    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not bot_token:
        raise RuntimeError("Missing TELEGRAM_BOT_TOKEN secret.")
    store_base = engine.normalize_store_host(os.getenv("DAYAN_STORE_HOST", ""))
    _verify_telegram_destination(bot_token)

    state = engine.read_json(engine.STATE_FILE, {
        "initialized": False, "sent_source_ids": [], "sent_product_codes": [],
        "published_slots": [],
    })
    state = engine.ensure_price_check_version(state)
    state = engine.ensure_video_cycle_history(state)
    now = datetime.now(engine.TIMEZONE)
    remaining = engine.publish_cooldown_remaining_seconds(state, now=now)

    # A narrowly scoped, owner-requested one-shot override for this exact push.
    # It cannot affect scheduled runs or reruns of the same workflow attempt.
    one_shot_review = False
    required_product_code = None
    required_source_id = None
    if (
        os.getenv("GITHUB_EVENT_NAME") == "push"
        and os.getenv("GITHUB_ACTOR") == "Mehran0960"
        and os.getenv("GITHUB_RUN_ATTEMPT", "1") == "1"
    ):
        event_path = os.getenv("GITHUB_EVENT_PATH", "")
        if event_path:
            try:
                event_payload = json.loads(
                    Path(event_path).read_text(encoding="utf-8")
                )
                commit_message = str(
                    (event_payload.get("head_commit") or {}).get("message") or ""
                )
                one_shot_review = (
                    "[DAYAN_ONE_SHOT_REVIEW_20261217_1912]" in commit_message
                )
                one_shot_target = re.search(
                    r"\[DAYAN_ONE_SHOT_PRODUCT:(\d{4,8}):(\d{4,12})\]",
                    commit_message,
                )
                if one_shot_target:
                    required_product_code = one_shot_target.group(1)
                    required_source_id = int(one_shot_target.group(2))
                    one_shot_review = True
            except (OSError, ValueError):
                one_shot_review = False
                required_product_code = None
                required_source_id = None

    if remaining and not one_shot_review:
        print(
            f"Short review skipped: shared Telegram publishing cooldown has "
            f"{max(1, remaining // 60)} minute(s) remaining."
        )
        return False
    if remaining and one_shot_review:
        print(
            "Owner-requested one-shot review override accepted for this run only; "
            "the normal shared cooldown remains unchanged for subsequent runs."
        )

    overrides = engine.read_json(engine.OVERRIDES_FILE, {})
    posts = _recent_video_posts(
        engine.fetch_recent_archive(
            max_pages=engine.MAX_POLL_PAGES,
            max_posts=engine.MAX_ARCHIVE_POSTS,
        ),
        now,
    )
    sent_ids = {int(value) for value in state.get("sent_source_ids", [])}
    sent_codes = {str(value) for value in state.get("sent_product_codes", [])}
    ranked = engine.rank_video_cycle_candidates(
        posts, overrides,
        cycle_seen_source_ids=state.get("video_cycle_seen_source_ids", []),
        cycle_seen_product_codes=state.get("video_cycle_seen_product_codes", []),
        rejected_source_ids=state.get("price_rejected_source_ids", []),
        rejected_product_codes=state.get("price_rejected_product_codes", []),
        now=now,
    )
    candidates = []
    short_rejected_ids = {
        int(value) for value in state.get("short_rejected_source_ids", [])
    }
    for item in ranked:
        source_id = int(item.get("source_message_id", 0) or 0)
        ref = engine.resolve_product_ref(item, overrides)
        code = str(ref.get("code")) if ref else ""
        if (
            source_id not in sent_ids
            and source_id not in short_rejected_ids
            and code
            and code not in sent_codes
        ):
            candidates.append(item)

    fallback_candidates = []
    if required_product_code and required_source_id:
        preferred_candidates = [
            item for item in candidates
            if int(item.get("source_message_id", 0) or 0) == required_source_id
            and str((engine.resolve_product_ref(item, overrides) or {}).get("code", ""))
            == required_product_code
        ]
        if preferred_candidates:
            fallback_candidates = [
                item for item in candidates
                if int(item.get("source_message_id", 0) or 0) != required_source_id
            ]
            candidates = preferred_candidates
            print(
                f"One-shot publication target preferred: source={required_source_id} "
                f"product_code={required_product_code}; shorter/unusable media may fall back "
                "to the next verified recent video."
            )
        else:
            print(
                f"One-shot target source={required_source_id} was not eligible; "
                "falling back to the next verified recent video."
            )
            fallback_candidates = candidates
            candidates = []

    if not candidates and not fallback_candidates:
        print("No new, recent Dayan video candidate is ready for a Short; nothing was sent.")
        return False

    chosen = product_ref = product_details = None
    if candidates:
        chosen, product_ref, product_details, _ = engine.select_next_price_verified_candidate(
            candidates, overrides, sent_codes, store_base, state
        )
    if not chosen and fallback_candidates:
        print("Preferred video did not pass product/price checks; trying the next eligible recent video.")
        remaining_candidates = fallback_candidates
        chosen, product_ref, product_details, _ = engine.select_next_price_verified_candidate(
            remaining_candidates, overrides, sent_codes, store_base, state
        )
        fallback_candidates = [
            item for item in remaining_candidates
            if chosen and int(item.get("source_message_id", 0) or 0)
            != int(chosen.get("source_message_id", 0) or 0)
        ]

    if not chosen or not product_ref or not product_details:
        engine.write_state(state)
        print("No video passed current product-page and creative-price checks; nothing was sent.")
        return False

    with tempfile.TemporaryDirectory(prefix="dayan-short-") as temp:
        work_dir = Path(temp)
        voice = work_dir / "voice.mp3"
        output = work_dir / "review-short.mp4"

        while chosen and product_ref and product_details:
            source_id_to_check = int(chosen["source_message_id"])
            source = work_dir / f"source-{source_id_to_check}.mp4"
            try:
                _download_source(source_id_to_check, source)
                source_duration = _probe_duration(source)
                break
            except (RuntimeError, requests.RequestException) as exc:
                short_rejected = state.setdefault("short_rejected_source_ids", [])
                short_rejected.append(source_id_to_check)
                state["short_rejected_source_ids"] = list(dict.fromkeys(
                    int(value) for value in short_rejected
                ))[-engine.MAX_SENT_IDS:]
                engine.write_state(state)
                print(
                    f"Skipping unusable source video {source_id_to_check} "
                    f"({type(exc).__name__}); trying another recent verified video."
                )
                if not fallback_candidates:
                    chosen = product_ref = product_details = None
                    break
                remaining_candidates = fallback_candidates
                chosen, product_ref, product_details, _ = engine.select_next_price_verified_candidate(
                    remaining_candidates, overrides, sent_codes, store_base, state
                )
                fallback_candidates = [
                    item for item in remaining_candidates
                    if chosen and int(item.get("source_message_id", 0) or 0)
                    != int(chosen.get("source_message_id", 0) or 0)
                ]

        if not chosen or not product_ref or not product_details:
            engine.write_state(state)
            print("No recent Dayan video of usable duration passed verification; nothing was sent.")
            return False

        affiliate_url = engine.make_affiliate_url(store_base, product_ref)
        product_title = (
            product_details.get("title")
            or engine.summarize_source_description(chosen.get("source_caption", ""), max_chars=70)
            or f"محصول کد {product_ref['code']}"
        )
        title = build_video_title(product_title)
        narration = build_narration(
            product_title, chosen.get("source_caption", ""),
            product_details=product_details, product_code=str(product_ref["code"]),
        )
        caption = build_short_caption(
            product_title, chosen.get("source_caption", ""), affiliate_url,
            product_details=product_details, product_code=str(product_ref["code"]),
        )
        asyncio.run(_make_voiceover(narration, voice))
        render_vertical_short(
            source, voice, output, title, narration,
            min(source_duration, MAX_SHORT_SECONDS), work_dir,
        )
        message_id = _send_review_short(
            bot_token, output, title, caption, affiliate_url
        )

    source_id = int(chosen["source_message_id"])
    code = str(product_ref["code"])
    state.setdefault("sent_source_ids", []).append(source_id)
    state["sent_source_ids"] = list(dict.fromkeys(
        int(value) for value in state["sent_source_ids"]
    ))[-engine.MAX_SENT_IDS:]
    state.setdefault("sent_product_codes", []).append(code)
    state["sent_product_codes"] = list(dict.fromkeys(
        str(value) for value in state["sent_product_codes"]
    ))[-engine.MAX_SENT_IDS:]
    state.setdefault("video_cycle_seen_source_ids", []).append(source_id)
    state.setdefault("video_cycle_seen_product_codes", []).append(code)
    state["video_cycle_seen_source_ids"] = list(dict.fromkeys(
        int(value) for value in state["video_cycle_seen_source_ids"]
    ))[-engine.MAX_SENT_IDS:]
    state["video_cycle_seen_product_codes"] = list(dict.fromkeys(
        str(value) for value in state["video_cycle_seen_product_codes"]
    ))[-engine.MAX_SENT_IDS:]
    state.setdefault("review_shorts", []).append({
        "source_message_id": source_id,
        "product_code": code,
        "destination": TARGET_CHANNEL,
        "destination_message_id": message_id,
        "published_at": datetime.now(engine.TIMEZONE).isoformat(),
        "quality_status": "awaiting_owner_review",
    })
    state["review_shorts"] = state["review_shorts"][-100:]
    slot_key = engine.due_slot(datetime.now(engine.TIMEZONE), state.get("published_slots", []))
    if slot_key:
        state.setdefault("published_slots", []).append(slot_key)
        state["published_slots"] = list(dict.fromkeys(state["published_slots"]))[-60:]
    state["last_published_at"] = datetime.now(engine.TIMEZONE).isoformat()
    state["last_destination_message_id"] = str(message_id)
    state.pop("last_publish_error", None)
    engine.write_state(state)
    print(
        f"DAYAN SHORT SENT FOR QUALITY REVIEW source={source_id} "
        f"target={TARGET_CHANNEL} message_id={message_id} product_code={code}. "
        "No external platform was published."
    )
    return True


if __name__ == "__main__":
    publish_best_review_short()
