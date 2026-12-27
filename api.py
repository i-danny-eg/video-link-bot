"""Token-protected HTTP API: give it a link, get the file back.

Off unless API_KEY is set in the environment. Every call needs the key in the
X-API-Key header; there is no unauthenticated path and no way to act without it.
"""
from __future__ import annotations

import asyncio
import hmac
import logging
import os
import time
from collections import OrderedDict, deque

from aiohttp import web

import media

log = logging.getLogger("video-bot.api")

RATE_PER_MIN = int(os.environ.get("API_RATE_PER_MIN", "6"))
MAX_BODY = 4096
CHUNK = 64 * 1024

_hits: dict[str, deque] = {}
_sem: asyncio.Semaphore | None = None


def api_key() -> str:
    return (os.environ.get("API_KEY") or "").strip()


def enabled() -> bool:
    return bool(api_key())


def _semaphore() -> asyncio.Semaphore:
    global _sem
    if _sem is None:
        _sem = asyncio.Semaphore(int(os.environ.get("MAX_CONCURRENT", "2")))
    return _sem


def _rate_ok(ip: str) -> bool:
    now = time.time()
    window = _hits.setdefault(ip, deque())
    while window and now - window[0] > 60:
        window.popleft()
    if len(window) >= RATE_PER_MIN:
        return False
    window.append(now)
    return True


def _authorised(request: web.Request) -> bool:
    key = api_key()
    if not key:
        return False
    given = request.headers.get("X-API-Key") or ""
    return hmac.compare_digest(given, key)


async def fetch(request: web.Request) -> web.StreamResponse:
    if not enabled():
        raise web.HTTPNotFound()
    if not _authorised(request):
        raise web.HTTPUnauthorized(text='{"error":"missing or wrong X-API-Key"}',
                                   content_type="application/json")
    ip = request.headers.get("X-Forwarded-For", request.remote or "?").split(",")[0].strip()
    if not _rate_ok(ip):
        raise web.HTTPTooManyRequests(text='{"error":"rate limit: 6 requests a minute"}',
                                      content_type="application/json")

    if request.content_length and request.content_length > MAX_BODY:
        raise web.HTTPBadRequest(text='{"error":"body too large"}',
                                 content_type="application/json")
    try:
        payload = await request.json()
    except Exception:  # noqa: BLE001
        raise web.HTTPBadRequest(text='{"error":"send JSON: {\\"url\\": \\"https://...\\"}"}',
                                 content_type="application/json")
    url = (payload or {}).get("url") or ""
    if not str(url).startswith(("http://", "https://")):
        raise web.HTTPBadRequest(text='{"error":"url must start with http"}',
                                 content_type="application/json")
    want_audio = (payload or {}).get("format") == "audio"
    quality = int((payload or {}).get("quality") or 720)

    video = None
    try:
        async with _semaphore():
            if want_audio:
                video = await asyncio.to_thread(media.download_audio, url)
            else:
                video = await asyncio.to_thread(media.download, url, max_height=quality)
    except media.MediaError as exc:
        return web.json_response(
            {"error": exc.key, "detail": (exc.detail or "")[:200],
             "size": getattr(exc, "size_bytes", None)},
            status=422,
        )

    try:
        name = os.path.basename(video.path)
        response = web.StreamResponse(headers={
            "Content-Type": "audio/mpeg" if video.kind == "audio" else "video/mp4",
            "Content-Length": str(video.size),
            "Content-Disposition": f'attachment; filename="{name}"',
            "X-Compressed": "1" if video.compressed else "0",
        })
        await response.prepare(request)
        with open(video.path, "rb") as handle:
            while True:
                chunk = handle.read(CHUNK)
                if not chunk:
                    break
                await response.write(chunk)
        await response.write_eof()
        return response
    finally:
        video.cleanup()


async def health(_: web.Request) -> web.Response:
    return web.json_response({"ok": True, "api": "on" if enabled() else "off"})


def register(routes: web.Application) -> None:
    routes.router.add_post("/api/fetch", fetch)
    routes.router.add_get("/api/health", health)
