"""Telegram bot: you send a video link, it sends the video back.

Runs in two modes, picked by the environment:
  * WEBHOOK_URL or RENDER_EXTERNAL_URL set -> HTTPS webhook server on $PORT
  * neither set -> long polling (for local runs)

Only TELEGRAM_BOT_TOKEN is required to start.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import signal
import sys
import time
from collections import OrderedDict

from aiohttp import web
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatType
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import api
import media
import prefs
import texts

log = logging.getLogger("video-bot")

URL_RE = re.compile(r"https?://[^\s<>\"'`]+")
COOLDOWN_SECONDS = float(os.environ.get("COOLDOWN_SECONDS", "8"))
MAX_CONCURRENT = int(os.environ.get("MAX_CONCURRENT", "2"))
MAX_LINKS = int(os.environ.get("MAX_LINKS", "5"))
GROUP_DUPE_SECONDS = float(os.environ.get("GROUP_DUPE_SECONDS", "600"))
PORT = int(os.environ.get("PORT", "8080"))

_SEEN: "OrderedDict[tuple[int, int], None]" = OrderedDict()
_GROUP_SEEN: "OrderedDict[tuple[int, str], float]" = OrderedDict()
_SEM: asyncio.Semaphore | None = None
QUALITIES = ("720", "480", "360")


def sem() -> asyncio.Semaphore:
    global _SEM
    if _SEM is None:
        _SEM = asyncio.Semaphore(MAX_CONCURRENT)
    return _SEM


def token() -> str:
    return (os.environ.get("TELEGRAM_BOT_TOKEN") or "").strip()


# ---------------------------------------------------------------- message parsing

def _utf16_slice(text: str, offset: int, length: int) -> str:
    raw = text.encode("utf-16-le")
    return raw[offset * 2:(offset + length) * 2].decode("utf-16-le", errors="ignore")


def extract_urls(message) -> list[str]:
    """Every link in the message text or caption, in order, without repeats."""
    text = message.text or message.caption or ""
    found: list[str] = []
    for entity in list(message.entities or []) + list(message.caption_entities or []):
        if entity.type == "text_link" and getattr(entity, "url", None):
            found.append(entity.url)
    found.extend(match.group(0) for match in URL_RE.finditer(text))

    unique: list[str] = []
    for url in found:
        cleaned = url.rstrip(").,;!?\"'")
        if cleaned and cleaned not in unique:
            unique.append(cleaned)
    return unique[:MAX_LINKS]


def extract_url(message) -> str | None:
    urls = extract_urls(message)
    return urls[0] if urls else None


def addressed_to_bot(message, username: str | None) -> bool:
    """Private chats always count; in groups we need a mention or a reply to us."""
    if message.chat.type == ChatType.PRIVATE:
        return True
    if not username:
        return False
    reply = message.reply_to_message
    if reply is not None and reply.from_user is not None:
        if reply.from_user.is_bot and (reply.from_user.username or "").lower() == username.lower():
            return True
    text = message.text or message.caption or ""
    handle = "@" + username.lower()
    for entity in list(message.entities or []) + list(message.caption_entities or []):
        if entity.type == "mention":
            if _utf16_slice(text, entity.offset, entity.length).lower() == handle:
                return True
    return handle in text.lower()


def lang_of(update: Update) -> str:
    user = update.effective_user
    if user is not None:
        saved = prefs.get(user.id).get("lang")
        if saved in ("ar", "en"):
            return saved
        code = user.language_code or ""
        return "ar" if code.lower().startswith("ar") else "en"
    return "en"


def _first_time(update: Update) -> bool:
    """Guard against Telegram re-delivering the same message."""
    message = update.effective_message
    if message is None:
        return False
    key = (message.chat_id, message.message_id)
    if key in _SEEN:
        return False
    _SEEN[key] = None
    while len(_SEEN) > 1000:
        _SEEN.popitem(last=False)
    return True


def _group_duplicate(chat_id: int, url: str) -> bool:
    """In groups, one download per link: a repeated link is skipped."""
    now = time.time()
    key = (chat_id, url)
    seen = _GROUP_SEEN.get(key)
    if seen and now - seen < GROUP_DUPE_SECONDS:
        return True
    _GROUP_SEEN[key] = now
    while len(_GROUP_SEEN) > 500:
        _GROUP_SEEN.popitem(last=False)
    return False


# ---------------------------------------------------------------- gate

class Gate:
    """One download at a time per person, with a short cooldown."""

    def __init__(self) -> None:
        self.inflight: set[int] = set()
        self.last: dict[int, float] = {}

    def allow(self, user_id: int) -> bool:
        if user_id in self.inflight:
            return False
        return time.time() - self.last.get(user_id, 0.0) >= COOLDOWN_SECONDS

    def begin(self, user_id: int) -> None:
        self.inflight.add(user_id)
        self.last[user_id] = time.time()

    def end(self, user_id: int) -> None:
        self.inflight.discard(user_id)


GATE = Gate()


# ---------------------------------------------------------------- sending

async def _edit(message, text: str, keyboard=None) -> None:
    try:
        await message.edit_text(text, reply_markup=keyboard)
    except TelegramError:
        pass


async def _safe_edit(message, text: str) -> None:
    await _edit(message, text)


def _filename(video: media.Video) -> str:
    stem = re.sub(r"[^\w\s\-\.]+", "", video.title or "").strip() or "video"
    ext = os.path.splitext(video.path)[1] or (".mp3" if video.kind == "audio" else ".mp4")
    return f"{stem[:80]}{ext}"


async def send_media(message, video: media.Video, lang: str) -> None:
    title = (video.title or "")[:900] or None
    caption = title
    if video.compressed:
        note = texts.t("compressed_note", lang, cap=texts.SIZE_CAP_MB)
        caption = f"{title}{note}" if title else note.lstrip(" ·")
    name = _filename(video)

    if video.kind == "audio":
        with open(video.path, "rb") as handle:
            await message.chat.send_audio(
                audio=handle, filename=name, title=title, caption=caption,
                duration=video.duration,
            )
        return

    extra = {
        "caption": caption,
        "width": video.width,
        "height": video.height,
        "duration": video.duration,
    }
    extra = {k: v for k, v in extra.items() if v is not None}
    try:
        with open(video.path, "rb") as handle:
            await message.chat.send_video(
                video=handle, filename=name, supports_streaming=True, **extra
            )
        return
    except TelegramError as exc:
        log.warning("send_video failed (%s); trying as a document", exc)
        if "too big" in str(exc).lower() or "too large" in str(exc).lower():
            raise media.TooLarge(video.size) from exc
    with open(video.path, "rb") as handle:
        await message.chat.send_document(document=handle, filename=name, caption=caption)


# ---------------------------------------------------------------- handlers

def _format_keyboard(current: dict) -> InlineKeyboardMarkup:
    rows = []
    for quality in QUALITIES:
        mark = "• " if current.get("format") == "video" and current.get("quality") == quality else ""
        rows.append([InlineKeyboardButton(
            f"{mark}Video {quality}p", callback_data=f"fmt:video:{quality}")])
    audio_mark = "• " if current.get("format") == "audio" else ""
    rows.append([InlineKeyboardButton(f"{audio_mark}Audio (mp3)", callback_data="fmt:audio:720")])
    return InlineKeyboardMarkup(rows)


async def on_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None:
        return
    await message.reply_text(texts.t("help", lang_of(update)))


async def on_format(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    user = update.effective_user
    if message is None or user is None:
        return
    current = prefs.get(user.id)
    lang = lang_of(update)
    await message.reply_text(
        texts.t("format_title", lang, what=texts.describe_format(current, lang)),
        reply_markup=_format_keyboard(current),
    )


async def on_format_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query is None or query.data is None:
        return
    parts = query.data.split(":")
    if len(parts) != 3:
        await query.answer()
        return
    _, kind, quality = parts
    user = query.from_user
    current = prefs.set_pref(user.id, format=kind, quality=quality)
    lang = "ar" if (user.language_code or "").startswith("ar") else "en"
    try:
        await query.answer(texts.t("format_saved", lang, what=texts.describe_format(current, lang)))
    except TelegramError:
        pass
    await _edit(query.message, texts.t("format_title", lang,
                                       what=texts.describe_format(current, lang)),
                _format_keyboard(current))


async def on_lang(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    user = update.effective_user
    if message is None or user is None:
        return
    new = "en" if lang_of(update) == "ar" else "ar"
    prefs.set_pref(user.id, lang=new)
    await message.reply_text(texts.t("lang_set", new))


def _fetch(url: str, user_prefs: dict, progress) -> media.Video:
    if user_prefs.get("format") == "audio":
        return media.download_audio(url, progress=progress)
    height = int(user_prefs.get("quality") or 720)
    return media.download(url, progress=progress, max_height=height)


def _single_failure_text(failure, lang: str) -> str:
    _, key, exc = failure
    if key == "too_large":
        size = getattr(exc, "size_bytes", None)
        if size:
            return texts.t("too_large", lang, size=texts.human_size(size),
                           cap=texts.SIZE_CAP_MB)
        return texts.t("too_large_unknown", lang, cap=texts.SIZE_CAP_MB)
    return texts.t(key if key in ("not_video", "blocked", "unsupported") else "failed", lang)


async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None or not _first_time(update):
        return

    lang = lang_of(update)
    username = context.bot.username if context.bot else None
    if not addressed_to_bot(message, username):
        return

    urls = extract_urls(message)
    if not urls:
        if message.chat.type == ChatType.PRIVATE:
            await message.reply_text(texts.t("help", lang))
        return

    user_id = update.effective_user.id if update.effective_user else message.chat_id
    if not GATE.allow(user_id):
        await message.reply_text(texts.t("busy", lang))
        return

    GATE.begin(user_id)
    status = await message.reply_text(texts.t("working", lang))
    loop = asyncio.get_running_loop()
    user_prefs = prefs.get(user_id)
    failures: list[tuple[str, str, media.MediaError | None]] = []
    sent = 0

    try:
        for index, url in enumerate(urls, start=1):
            if message.chat.type != ChatType.PRIVATE and _group_duplicate(message.chat_id, url):
                failures.append((url, "duplicate", None))
                continue
            if len(urls) > 1:
                await _edit(status, texts.t("working_more", lang, n=index, total=len(urls)))

            mark = {"at": 0.0, "pct": -1}

            def progress(fraction: float, phase: str, _mark=mark) -> None:
                now = loop.time()
                if now - _mark["at"] < 4.0:
                    return
                _mark["at"] = now
                if phase == "downloading":
                    pct = int(fraction * 100)
                    if pct <= _mark["pct"]:
                        return
                    _mark["pct"] = pct
                    text = texts.t("downloading", lang, pct=pct)
                else:
                    text = texts.t("uploading", lang)
                try:
                    asyncio.run_coroutine_threadsafe(_safe_edit(status, text), loop)
                except RuntimeError:
                    pass

            video: media.Video | None = None
            try:
                async with sem():
                    video = await asyncio.to_thread(_fetch, url, user_prefs, progress)
                await _edit(status, texts.t("uploading", lang))
                await send_media(message, video, lang)
                sent += 1
            except media.TooLarge as exc:
                failures.append((url, "too_large", exc))
                log.info("too large: %s (%s)", url, exc.size_bytes)
            except media.NotAVideo as exc:
                failures.append((url, "not_video", exc))
            except media.BlockedBySite as exc:
                failures.append((url, "blocked", exc))
            except media.UnsupportedSite as exc:
                failures.append((url, "unsupported", exc))
            except media.MediaError as exc:
                failures.append((url, "failed", exc))
                log.info("download failed for %s: %s", url, exc.detail[:300])
            except TelegramError as exc:
                failures.append((url, "failed", exc))
                log.warning("telegram error for %s: %s", url, exc)
            except Exception as exc:  # noqa: BLE001 - never leave the user without an answer
                failures.append((url, "failed", exc))
                log.exception("unexpected failure for %s", url)
            finally:
                if video is not None:
                    video.cleanup()

        if failures:
            if len(urls) == 1 and failures[0][1] != "duplicate":
                await _edit(status, _single_failure_text(failures[0], lang))
            else:
                await _edit(status, texts.failure_summary(
                    [(u, k) for u, k, _ in failures], lang, sent=sent))
        else:
            try:
                await status.delete()
            except TelegramError:
                pass
    finally:
        GATE.end(user_id)


# ---------------------------------------------------------------- app wiring

def build_application(bot_token: str) -> Application:
    app = Application.builder().token(bot_token).concurrent_updates(True).build()
    app.add_handler(CommandHandler(["start", "help"], on_help))
    app.add_handler(CommandHandler("lang", on_lang))
    app.add_handler(CommandHandler(["format", "quality"], on_format))
    app.add_handler(CallbackQueryHandler(on_format_button, pattern=r"^fmt:"))
    app.add_handler(
        MessageHandler((filters.TEXT | filters.CAPTION) & ~filters.COMMAND, on_message)
    )
    return app


async def waiting_mode() -> None:
    """No token yet: answer health checks with the reason, so the deploy is visibly up."""

    async def health(_: web.Request) -> web.Response:
        return web.Response(
            status=503,
            text="TELEGRAM_BOT_TOKEN is not set. Add it in the service environment.",
        )

    routes = web.Application()
    routes.router.add_get("/", health)
    routes.router.add_get("/healthz", health)
    api.register(routes)
    runner = web.AppRunner(routes)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    log.info("listening on :%s without a token", PORT)
    await asyncio.Event().wait()


async def run_webhook_mode(app: Application, base_url: str) -> None:
    await app.initialize()
    await app.start()
    me = await app.bot.get_me()
    # A secret that survives restarts: a random one per start breaks every
    # update Telegram already queued, so derive it from the token instead.
    secret = (os.environ.get("WEBHOOK_SECRET")
              or hashlib.sha256(app.bot.token.encode()).hexdigest()[:32])
    hook_path = "/webhook"
    public = base_url.rstrip("/") + hook_path
    await app.bot.set_webhook(
        public, secret_token=secret,
        allowed_updates=["message", "callback_query"], drop_pending_updates=False,
    )
    log.info("webhook registered at %s as @%s", public, me.username)

    async def hook(request: web.Request) -> web.Response:
        if request.headers.get("X-Telegram-Bot-Api-Secret-Token") != secret:
            return web.Response(status=403, text="forbidden")
        payload = await request.json()
        update = Update.de_json(payload, app.bot)
        if update is not None:
            await app.update_queue.put(update)
        return web.Response(text="ok")

    async def health(_: web.Request) -> web.Response:
        return web.Response(text=f"ok @{me.username}")

    routes = web.Application()
    routes.router.add_post(hook_path, hook)
    routes.router.add_get("/", health)
    routes.router.add_get("/healthz", health)
    api.register(routes)
    runner = web.AppRunner(routes)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    log.info("listening on :%s", PORT)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass
    await stop.wait()

    await runner.cleanup()
    await app.stop()
    await app.shutdown()


def main() -> None:
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # httpx logs full request URLs, which contain the bot token.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    bot_token = token()
    if not bot_token:
        log.error("TELEGRAM_BOT_TOKEN is not set: staying up and waiting for it.")
        asyncio.run(waiting_mode())
        return

    app = build_application(bot_token)
    base = os.environ.get("WEBHOOK_URL") or os.environ.get("RENDER_EXTERNAL_URL") or ""
    if base:
        asyncio.run(run_webhook_mode(app, base))
    else:
        log.info("no WEBHOOK_URL/RENDER_EXTERNAL_URL set: long polling")
        app.run_polling(allowed_updates=["message", "callback_query"],
                        drop_pending_updates=True)


if __name__ == "__main__":
    main()
