"""Live check: real downloads, real files. No token needed.

Run: python3 tests/live_check.py [url ...]
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

import media  # noqa: E402

DEFAULT_URLS = [
    "https://www.youtube.com/watch?v=jNQXAC9IVRw",
    "https://vimeo.com/76979871",
    "https://test-videos.co.uk/vids/bigbuckbunny/mp4/h264/360/Big_Buck_Bunny_360_10s_1MB.mp4",
]


def check(url: str) -> None:
    started = time.time()
    print(f"\n=== {url}")
    try:
        video = media.download(url)
    except media.TooLarge as exc:
        print(f"  TOO LARGE: size={exc.size_bytes} limit={exc.limit_bytes}")
        return
    except media.UnsupportedSite as exc:
        print(f"  UNSUPPORTED: {exc.detail[:160]}")
        return
    except media.MediaError as exc:
        print(f"  FAILED: {exc.detail[:300]}")
        return
    try:
        exists = os.path.exists(video.path)
        on_disk = os.path.getsize(video.path) if exists else 0
        print(f"  title={video.title[:60]!r}")
        print(f"  file={video.path} exists={exists} bytes={on_disk}")
        print(f"  meta: {video.width}x{video.height} {video.duration}s")
        print(f"  took {time.time() - started:.1f}s")
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type,codec_name",
             "-of", "csv=p=0", video.path],
            capture_output=True, text=True, check=False,
        )
        print(f"  ffprobe streams: {probe.stdout.strip().replace(chr(10), ' | ')}")
    finally:
        video.cleanup()
        print(f"  cleaned up: {not os.path.exists(video.path)}")


def main() -> None:
    urls = sys.argv[1:] or DEFAULT_URLS
    for url in urls:
        check(url)

    print("\n=== too-large path (limit forced to 400 KB on a 1 MB file)")
    try:
        media.download(
            "https://test-videos.co.uk/vids/bigbuckbunny/mp4/h264/360/"
            "Big_Buck_Bunny_360_10s_1MB.mp4",
            limit_bytes=400 * 1024,
        )
        print("  UNEXPECTED: no error raised")
    except media.TooLarge as exc:
        print(f"  ok: TooLarge size={exc.size_bytes}")
    except media.MediaError as exc:
        print(f"  other error: {type(exc).__name__}: {exc.detail[:200]}")

    print("\n=== unsupported site")
    try:
        media.download("https://example.com/")
        print("  UNEXPECTED: no error raised")
    except media.UnsupportedSite as exc:
        print(f"  ok: UnsupportedSite ({exc.detail[:80]})")
    except media.MediaError as exc:
        print(f"  raised {type(exc).__name__} instead: {exc.detail[:200]}")


if __name__ == "__main__":
    main()
