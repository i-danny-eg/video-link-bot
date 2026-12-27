"""Download a video with yt-dlp and keep it inside Telegram's upload limit.

Telegram's Bot API lets a bot upload at most ~50 MB per file. Only a local
Bot API server raises that, so we treat 50 MB as the ceiling and say so in
chat instead of trying and failing.
"""
from __future__ import annotations

import base64
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Callable, Iterable, Optional

import yt_dlp

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
# A little headroom under the hard limit.
LIMIT_BYTES = 49 * 1024 * 1024

# Quality ladder: start at 720p, step down only when the file would be too big.
HEIGHTS = (720, 480, 360)

VIDEO_EXTS = (".mp4", ".mkv", ".webm", ".mov", ".m4v")

# Share links people paste: they redirect to the real post, and yt-dlp only
# recognises the destination, so we resolve them before deciding anything.
SHORT_HOSTS = {
    "vt.tiktok.com", "vm.tiktok.com", "m.tiktok.com",
    "youtu.be", "music.youtube.com",
    "fb.watch", "fb.me", "m.facebook.com", "mbasic.facebook.com",
    "instagr.am", "ig.me",
    "t.co", "x.com", "twitter.com",
    "vimeo.com", "dai.ly",
}
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")


class MediaError(Exception):
    """Base class for anything that stops us handing a file back."""

    key = "failed"

    def __init__(self, detail: str = ""):
        self.detail = detail
        super().__init__(detail or self.__class__.__name__)


class UnsupportedSite(MediaError):
    key = "unsupported"


class NotAVideo(MediaError):
    """The link resolves to something that is not a video (a photo post)."""

    key = "not_video"


class BlockedBySite(MediaError):
    """The site refuses downloads from this server, e.g. YouTube's bot check."""

    key = "blocked"


class TooLarge(MediaError):
    key = "too_large"

    def __init__(self, size_bytes: Optional[int] = None, limit_bytes: int = LIMIT_BYTES):
        self.size_bytes = size_bytes
        self.limit_bytes = limit_bytes
        super().__init__(f"too large: {size_bytes} > {limit_bytes}")


class FetchFailed(MediaError):
    key = "failed"


@dataclass
class Video:
    path: str
    title: str
    size: int
    duration: Optional[int] = None
    width: Optional[int] = None
    height: Optional[int] = None
    url: str = ""
    workdir: str = ""

    def cleanup(self) -> None:
        if self.workdir:
            shutil.rmtree(self.workdir, ignore_errors=True)
            return
        try:
            os.unlink(self.path)
        except OSError:
            pass


ProgressFn = Callable[[float, str], None]


# ---------------------------------------------------------------- options

_COOKIE_FILE: Optional[str] = None


def cookie_file() -> Optional[str]:
    """Optional cookies.txt, from COOKIES_FILE or YT_COOKIES_B64.

    YouTube answers most server IPs with "Sign in to confirm you're not a bot".
    Cookies exported from a signed-in browser fix that; nothing else needs them.
    """
    global _COOKIE_FILE
    if _COOKIE_FILE:
        return _COOKIE_FILE
    explicit = os.environ.get("COOKIES_FILE", "").strip()
    if explicit and os.path.exists(explicit):
        _COOKIE_FILE = explicit
        return _COOKIE_FILE
    blob = os.environ.get("YT_COOKIES_B64", "").strip()
    if blob:
        handle, path = tempfile.mkstemp(prefix="cookies-", suffix=".txt")
        with os.fdopen(handle, "wb") as fh:
            fh.write(base64.b64decode(blob))
        _COOKIE_FILE = path
        return _COOKIE_FILE
    return None


def _base_opts() -> dict:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 20,
        "retries": 2,
        "cachedir": False,
    }
    cookies = cookie_file()
    if cookies:
        opts["cookiefile"] = cookies
    return opts


def resolve_short(url: str, max_hops: int = 5, timeout: float = 8.0) -> str:
    """Follow redirects on share links so we judge the real post, not the wrapper."""
    from urllib.parse import urlparse

    import urllib.request

    host = (urlparse(url).netloc or "").lower().removeprefix("www.")
    if host not in SHORT_HOSTS and "/share/" not in url and "/share?" not in url:
        return url

    class Limited(urllib.request.HTTPRedirectHandler):
        def __init__(self) -> None:
            self.count = 0

        def redirect_request(self, req, fp, code, msg, headers, newurl):
            self.count += 1
            if self.count > max_hops:
                return None
            return super().redirect_request(req, fp, code, msg, headers, newurl)

    opener = urllib.request.build_opener(Limited())
    request = urllib.request.Request(url, headers={"User-Agent": UA})
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.geturl() or url
    except Exception:  # noqa: BLE001 - a failed resolve just means "try the original"
        return url


def _map_error(exc: Exception) -> MediaError:
    text = str(exc)
    lowered = text.lower()
    if isinstance(exc, yt_dlp.utils.UnsupportedError) or "unsupported url" in lowered:
        return UnsupportedSite(text)
    if "sign in to confirm" in lowered or "not a bot" in lowered:
        return BlockedBySite(text)
    if "max-filesize" in lowered or "larger than max" in lowered:
        return TooLarge(None)
    return FetchFailed(text)


# ---------------------------------------------------------------- size maths

def _as_bytes(fmt: dict) -> Optional[int]:
    for key in ("filesize", "filesize_approx"):
        value = fmt.get(key)
        if isinstance(value, (int, float)) and value > 0:
            return int(value)
    return None


def _from_bitrate(fmt: dict, duration: Optional[float]) -> Optional[int]:
    tbr = fmt.get("tbr")
    if tbr and duration:
        return int(tbr * 1000 / 8 * duration)
    return None


def _best(formats: Iterable[dict], pred: Callable[[dict], bool]) -> Optional[dict]:
    picked = [f for f in formats if pred(f)]
    if not picked:
        return None
    picked.sort(key=lambda f: (f.get("height") or 0, f.get("tbr") or 0), reverse=True)
    return picked[0]


def _estimate(info: dict, height: int) -> Optional[int]:
    """Rough size of the file we would download at this height."""
    formats = info.get("formats") or []
    duration = info.get("duration")
    video = _best(
        formats,
        lambda f: (f.get("vcodec") or "none") != "none"
        and (f.get("height") or 99999) <= height
        and f.get("ext") in ("mp4", "webm", "m4v"),
    )
    audio = _best(
        formats,
        lambda f: (f.get("vcodec") or "none") == "none"
        and (f.get("acodec") or "none") != "none",
    )
    if video is None:
        return None
    vsize = _as_bytes(video) or _from_bitrate(video, duration)
    if vsize is None:
        return None
    asize = 0
    if audio is not None:
        asize = _as_bytes(audio) or _from_bitrate(audio, duration) or 0
    return vsize + asize


def format_for(height: int) -> str:
    """yt-dlp format expression: mp4 first, then whatever plays, capped at height."""
    return (
        f"bv*[height<={height}][ext=mp4]+ba[ext=m4a]/"
        f"bv*[height<={height}]+ba/"
        f"b[height<={height}][ext=mp4]/"
        f"b[height<={height}]/"
        f"bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/b"
    )


# ---------------------------------------------------------------- probe / fetch

def _extract(url: str, **extra) -> dict:
    opts = _base_opts()
    opts["skip_download"] = True
    opts.update(extra)
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(url, download=False)


def _probe(url: str) -> dict:
    candidates = [url]
    resolved = resolve_short(url)
    if resolved != url:
        candidates.append(resolved)
    if url.endswith("/"):
        candidates.append(url.rstrip("/"))
    else:
        candidates.append(url + "/")

    last: Optional[MediaError] = None
    for candidate in candidates:
        try:
            info = _extract(candidate)
            break
        except Exception as exc:  # noqa: BLE001 - yt-dlp raises a wide range
            mapped = _map_error(exc)
            if not isinstance(mapped, UnsupportedSite):
                raise mapped from exc
            if "/photo/" in candidate:
                raise NotAVideo(candidate) from exc
            last = mapped
            continue
    else:
        raise last or UnsupportedSite("unsupported")
    if not info:
        raise FetchFailed("no info returned")
    if info.get("entries"):  # playlist or gallery: take the first entry
        entries = [e for e in info["entries"] if e]
        if not entries:
            raise FetchFailed("empty playlist")
        info = entries[0]
    return info


def _fetch(url: str, workdir: str, height: int, progress: Optional[ProgressFn],
           limit_bytes: int, estimate: Optional[int] = None) -> Video:
    def hook(status: dict) -> None:
        if progress is None:
            return
        try:
            if status.get("status") == "downloading":
                total = status.get("total_bytes") or status.get("total_bytes_estimate")
                done = status.get("downloaded_bytes") or 0
                if total:
                    progress(min(done / total, 1.0), "downloading")
            elif status.get("status") == "finished":
                progress(1.0, "converting")
        except Exception:  # noqa: BLE001 - progress must never break a download
            pass

    opts = _base_opts()
    opts.update({
        "format": format_for(height),
        "outtmpl": os.path.join(workdir, "%(id).60s.%(ext)s"),
        "merge_output_format": "mp4",
        "noprogress": True,
        "fragment_retries": 2,
        "concurrent_fragment_downloads": 4,
        "restrictfilenames": True,
        "windowsfilenames": True,
        "max_filesize": limit_bytes,
        "progress_hooks": [hook],
    })
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
    except Exception as exc:  # noqa: BLE001
        mapped = _map_error(exc)
        if isinstance(mapped, TooLarge):
            mapped.size_bytes = estimate
        raise mapped from exc

    if info and info.get("entries"):
        entries = [e for e in info["entries"] if e]
        info = entries[0] if entries else {}

    path = _produced_file(workdir)
    if not path:
        # yt-dlp skipped the download because it was over max_filesize.
        raise TooLarge(estimate, limit_bytes)
    size = os.path.getsize(path)
    if size > limit_bytes:
        raise TooLarge(size, limit_bytes)

    meta = probe_file(path) or {}
    return Video(
        path=path,
        title=(info.get("title") or "video").strip()[:200],
        size=size,
        duration=meta.get("duration") or info.get("duration"),
        width=meta.get("width") or info.get("width"),
        height=meta.get("height") or info.get("height"),
        url=url,
        workdir=workdir,
    )


def _produced_file(workdir: str) -> Optional[str]:
    best, best_size = None, -1
    for name in os.listdir(workdir):
        if not name.lower().endswith(VIDEO_EXTS):
            continue
        full = os.path.join(workdir, name)
        size = os.path.getsize(full)
        if size > best_size:
            best, best_size = full, size
    return best


def probe_file(path: str) -> Optional[dict]:
    """Read width/height/duration with ffprobe so Telegram gets real dimensions."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    try:
        out = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height:format=duration",
             "-of", "default=noprint_wrappers=1", path],
            capture_output=True, text=True, timeout=25, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    data: dict = {}
    for line in out.stdout.splitlines():
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not value or value == "N/A":
            continue
        if key in ("width", "height", "duration"):
            try:
                data[key] = int(float(value))
            except ValueError:
                pass
    return data or None


# ---------------------------------------------------------------- entry point

def download(url: str, *, workdir: Optional[str] = None,
             progress: Optional[ProgressFn] = None,
             limit_bytes: int = LIMIT_BYTES) -> Video:
    """Download `url`, stepping down quality until the file fits the limit."""
    own_dir = workdir is None
    workdir = workdir or tempfile.mkdtemp(prefix="tgvid-")
    try:
        info = _probe(url)
        estimates = {h: _estimate(info, h) for h in HEIGHTS}
        known = {h: e for h, e in estimates.items() if e}
        if known and all(e > limit_bytes for e in known.values()):
            raise TooLarge(min(known.values()), limit_bytes)
        ladder = [h for h in HEIGHTS if not known.get(h) or known[h] <= limit_bytes]

        last: Optional[MediaError] = None
        for height in ladder:
            try:
                return _fetch(url, workdir, height, progress, limit_bytes, estimates.get(height))
            except TooLarge as exc:
                last = exc
                continue
        raise last or TooLarge(None, limit_bytes)
    except BaseException:
        if own_dir:
            shutil.rmtree(workdir, ignore_errors=True)
        raise
