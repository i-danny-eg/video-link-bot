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
import secrets
import signal
import sys
import time
from collections import OrderedDict

from aiohttp import web
from telegram import Update
from telegram.constants import ChatType
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import media
import texts

log = logging.getLogger("video-bot")

URL_RE = re.compile(r"https?://[^\s<>\"'`]+")
COOLDOWN_SECONDS = float(os.environ.get("COOLDOWN_SECONDS", "8"))
MAX_CONCURRENT = int(os.environ.get("MAX_CONCURRENT", "2"))
PORT = int(os.environ.get("PORT", "8080"))

_SEEN: "OrderedDict[tuple[int, int], None]" = OrderedDict()
_SEM: asyncio.Semaphore | None = None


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


def extract_url(message) -> str | None:
    """First http(s) link in the message text or caption."""
    text = message.text or message.caption or ""
    for entity in list(message.entities or []) + list(message.caption_entities or []):
        if entity.type == "text_link" and getattr(entity, "url", None):
            return entity.url
    match = URL_RE.search(text)
    return match.group(0) if match else None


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


LANG_OVERRIDE: dict[int, str] = {}


def lang_of(update: Update) -> str:
    user = update.effective_user
    if user is not None and user.id in LANG_OVERRIDE:
        return LANG_OVERRIDE[user.id]
    code = (user.language_code or "") if user else ""
    return "ar" if code.lower().startswith("ar") else "en"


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

async def _edit(message, text: str) -> None:
    try:
        await message.edit_text(text)
    except TelegramError:
        pass


async def _safe_edit(message, text: str) -> None:
    await _edit(message, text)


def _filename(video: media.Video) -> str:
    stem = re.sub(r"[^\w\s\-\.]+", "", video.title or "").strip() or "video"
    ext = os.path.splitext(video.path)[1] or ".mp4"
    return f"{stem[:80]}{ext}"


async def send_video(message, video: media.Video) -> None:
    caption = (video.title or "")[:1024] or None
    extra = {
        "caption": caption,
        "width": video.width,
        "height": video.height,
        "duration": video.duration,
    }
    extra = {k: v for k, v in extra.items() if v is not None}
    name = _filename(video)
    try:
        with open(video.path, "rb") as handle:
            await message.chat.send_video(
                video=handle, filename=name, supports_streaming=True, **extra
            )
        return
    except TelegramError as exc:
        log.warning("send_video failed (%s); trying as a document", exc)
        lowered = str(exc).lower()
        if "too big" in lowered or "too large" in lowered:
            raise media.TooLarge(video.size) from exc
    with open(video.path, "rb") as handle:
        await message.chat.send_document(document=handle, filename=name, caption=caption)


# ---------------------------------------------------------------- handlers

async def on_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None:
        return
    await message.reply_text(texts.t("help", lang_of(update)))


async def on_lang(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    user = update.effective_user
    if message is None or user is None:
        return
    new = "en" if lang_of(update) == "ar" else "ar"
    LANG_OVERRIDE[user.id] = new
    await message.reply_text(texts.t("lang_set", new))


async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    if message is None or not _first_time(update):
        return

    lang = lang_of(update)
    username = context.bot.username if context.bot else None
    if not addressed_to_bot(message, username):
        return

    url = extract_url(message)
    if not url:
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
    mark = {"at": 0.0, "pct": -1}

    def progress(fraction: float, phase: str) -> None:
        now = loop.time()
        if now - mark["at"] < 4.0:
            return
        mark["at"] = now
        if phase == "downloading":
            pct = int(fraction * 100)
            if pct <= mark["pct"]:
                return
            mark["pct"] = pct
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
            video = await asyncio.to_thread(media.download, url, progress=progress)
        await _edit(status, texts.t("uploading", lang))
        await send_video(message, video)
        try:
            await status.delete()
        except TelegramError:
            pass
    except media.TooLarge as exc:
        cap = texts.SIZE_CAP_MB
        if exc.size_bytes:
            await _edit(status, texts.t("too_large", lang,
                                        size=texts.human_size(exc.size_bytes), cap=cap))
        else:
            await _edit(status, texts.t("too_large_unknown", lang, cap=cap))
    except media.NotAVideo:
        await _edit(status, texts.t("not_video", lang))
    except media.BlockedBySite:
        await _edit(status, texts.t("blocked", lang))
    except media.UnsupportedSite:
        await _edit(status, texts.t("unsupported", lang))
    except media.MediaError as exc:
        log.info("download failed for %s: %s", url, exc.detail[:300])
        await _edit(status, texts.t("failed", lang))
    except TelegramError as exc:
        log.warning("telegram error for %s: %s", url, exc)
        await _edit(status, texts.t("failed", lang))
    except Exception:  # noqa: BLE001 - never leave the user without an answer
        log.exception("unexpected failure for %s", url)
        await _edit(status, texts.t("failed", lang))
    finally:
        if video is not None:
            video.cleanup()
        GATE.end(user_id)


# ---------------------------------------------------------------- app wiring

def build_application(bot_token: str) -> Application:
    app = Application.builder().token(bot_token).concurrent_updates(True).build()
    app.add_handler(CommandHandler(["start", "help"], on_help))
    app.add_handler(CommandHandler("lang", on_lang))
    app.add_handler(
        MessageHandler((filters.TEXT | filters.CAPTION) & ~filters.COMMAND, on_message)
    )
    return app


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
        public, secret_token=secret, allowed_updates=["message"], drop_pending_updates=False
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
    runner = web.AppRunner(routes)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", PORT).start()
    log.info("listening on :%s without a token", PORT)
    await asyncio.Event().wait()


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
        app.run_polling(allowed_updates=["message"], drop_pending_updates=True)


if __name__ == "__main__":
    main()
