"""Offline tests: no network, no token. Run: python3 -m unittest -v"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

from telegram.constants import ChatType  # noqa: E402

import bot as botmod  # noqa: E402
import media  # noqa: E402
import prefs  # noqa: E402
import texts  # noqa: E402

LIMIT = 49 * 1024 * 1024


def info_720_and_360() -> dict:
    return {
        "duration": 60,
        "formats": [
            {"vcodec": "avc1", "acodec": "none", "height": 720, "ext": "mp4",
             "filesize": 40_000_000},
            {"vcodec": "avc1", "acodec": "none", "height": 360, "ext": "mp4",
             "filesize": 10_000_000},
            {"vcodec": "none", "acodec": "mp4a", "ext": "m4a", "filesize": 1_000_000},
        ],
    }


class FakeUser:
    is_bot = False
    username = "sender"
    language_code = "en"
    id = 7


class FakeChat:
    id = 100


class FakeMessage:
    def __init__(self, text="", chat_type=ChatType.PRIVATE, entities=None,
                 reply=None, caption=None):
        self.text = text
        self.caption = caption
        self.entities = entities or []
        self.caption_entities = []
        self.reply_to_message = reply
        self.chat = FakeChat()
        self.chat.type = chat_type
        self.chat_id = 100
        self.message_id = 55


class Entity:
    def __init__(self, type_, offset, length, url=None):
        self.type = type_
        self.offset = offset
        self.length = length
        self.url = url


class SizeEstimates(unittest.TestCase):
    def test_estimate_picks_video_plus_audio(self):
        info = info_720_and_360()
        self.assertEqual(media._estimate(info, 720), 41_000_000)
        self.assertEqual(media._estimate(info, 360), 11_000_000)

    def test_estimate_from_bitrate_when_no_filesize(self):
        info = {"duration": 100, "formats": [
            {"vcodec": "avc1", "acodec": "none", "height": 480, "ext": "mp4", "tbr": 800},
        ]}
        self.assertEqual(media._estimate(info, 480), int(800 * 1000 / 8 * 100))

    def test_format_expression_caps_height(self):
        expr = media.format_for(480)
        self.assertIn("[height<=480]", expr)
        self.assertIn("ext=mp4", expr)


class Ladder(unittest.TestCase):
    def test_steps_down_until_it_fits(self):
        heights = []

        def fake_fetch(url, workdir, height, progress, limit, estimate=None):
            heights.append(height)
            if height > 480:
                raise media.TooLarge(60_000_000, limit)
            return media.Video(path="/tmp/x.mp4", title="t", size=5_000_000, workdir="")

        with mock.patch.object(media, "_probe", return_value=info_720_and_360()), \
                mock.patch.object(media, "_fetch", side_effect=fake_fetch):
            video = media.download("https://example.com/v", limit_bytes=LIMIT)
        self.assertEqual(heights, [720, 480])
        self.assertEqual(video.size, 5_000_000)

    def test_known_too_large_never_downloads(self):
        big = {"duration": 3600, "formats": [
            {"vcodec": "avc1", "acodec": "none", "height": h, "ext": "mp4",
             "filesize": 900_000_000} for h in (720, 480, 360)
        ]}
        with mock.patch.object(media, "_probe", return_value=big), \
                mock.patch.object(media, "_fetch") as fetch:
            with self.assertRaises(media.TooLarge) as ctx:
                media.download("https://example.com/v", limit_bytes=LIMIT)
        fetch.assert_not_called()
        self.assertEqual(ctx.exception.size_bytes, 900_000_000)

    def test_unsupported_and_failed_are_separate(self):
        import yt_dlp
        with mock.patch.object(media.yt_dlp.YoutubeDL, "extract_info",
                               side_effect=yt_dlp.utils.UnsupportedError("no extractor")):
            with self.assertRaises(media.UnsupportedSite):
                media.download("https://example.com/page")
        with mock.patch.object(media.yt_dlp.YoutubeDL, "extract_info",
                               side_effect=yt_dlp.utils.DownloadError("HTTP 404")):
            with self.assertRaises(media.FetchFailed):
                media.download("https://example.com/gone")


class Parsing(unittest.TestCase):
    def test_url_from_plain_text(self):
        msg = FakeMessage("watch this https://youtu.be/abc123 ok")
        self.assertEqual(botmod.extract_url(msg), "https://youtu.be/abc123")

    def test_url_from_caption(self):
        msg = FakeMessage(caption="look https://www.tiktok.com/@a/video/1")
        self.assertEqual(botmod.extract_url(msg), "https://www.tiktok.com/@a/video/1")

    def test_hidden_text_link(self):
        text = "the clip"
        msg = FakeMessage(text, entities=[Entity("text_link", 0, 8, url="https://x.com/a/status/1")])
        self.assertEqual(botmod.extract_url(msg), "https://x.com/a/status/1")

    def test_no_url(self):
        self.assertIsNone(botmod.extract_url(FakeMessage("hello there")))

    def test_private_chat_always_addressed(self):
        self.assertTrue(botmod.addressed_to_bot(FakeMessage("hi"), "mybot"))

    def test_group_needs_mention(self):
        self.assertFalse(botmod.addressed_to_bot(FakeMessage("https://youtu.be/a", ChatType.GROUP), "mybot"))
        self.assertTrue(botmod.addressed_to_bot(
            FakeMessage("https://youtu.be/a @mybot", ChatType.GROUP), "mybot"))

    def test_mention_offset_with_emoji(self):
        text = "😀 hi @mybot"
        idx = text.index("@mybot")
        offset = len(text[:idx].encode("utf-16-le")) // 2
        ent = Entity("mention", offset, len("@mybot"))
        msg = FakeMessage(text, ChatType.SUPERGROUP, entities=[ent])
        self.assertTrue(botmod.addressed_to_bot(msg, "mybot"))

    def test_group_reply_to_bot(self):
        reply = FakeMessage("here you go")
        reply.from_user = type("U", (), {"is_bot": True, "username": "mybot"})()
        msg = FakeMessage("https://youtu.be/a", ChatType.GROUP, reply=reply)
        self.assertTrue(botmod.addressed_to_bot(msg, "mybot"))


class GateTests(unittest.TestCase):
    def setUp(self):
        botmod.GATE = botmod.Gate()

    def test_second_request_while_busy_is_refused(self):
        self.assertTrue(botmod.GATE.allow(1))
        botmod.GATE.begin(1)
        self.assertFalse(botmod.GATE.allow(1))
        botmod.GATE.end(1)
        self.assertFalse(botmod.GATE.allow(1))  # still inside cooldown

    def test_other_user_not_blocked(self):
        botmod.GATE.begin(1)
        self.assertTrue(botmod.GATE.allow(2))


class Texts(unittest.TestCase):
    def test_human_size(self):
        self.assertEqual(texts.human_size(50 * 1024 * 1024), "50 MB")
        self.assertEqual(texts.human_size(900 * 1024), "900 KB")
        self.assertEqual(texts.human_size(None), "unknown size")

    def test_arabic_falls_back_to_own_string(self):
        self.assertIn("50", texts.t("too_large", "ar", size="80 MB", cap=50))
        self.assertIn("80 MB", texts.t("too_large", "en", size="80 MB", cap=50))


class Cleanup(unittest.TestCase):
    def test_cleanup_removes_workdir(self):
        workdir = tempfile.mkdtemp(prefix="tgvid-test-")
        path = os.path.join(workdir, "a.mp4")
        with open(path, "wb") as handle:
            handle.write(b"x" * 10)
        video = media.Video(path=path, title="t", size=10, workdir=workdir)
        video.cleanup()
        self.assertFalse(os.path.exists(workdir))


if __name__ == "__main__":
    unittest.main()


# --------------------------------------------------------------------------
# Handler behaviour with a fake Telegram, a fake download and real chat text.
# --------------------------------------------------------------------------

import asyncio  # noqa: E402
from unittest.mock import AsyncMock, MagicMock  # noqa: E402


class FakeBotObj:
    username = "mybot"


class HandlerCase(unittest.TestCase):
    def setUp(self):
        botmod.GATE = botmod.Gate()
        self.status = MagicMock()
        self.status.edit_text = AsyncMock()
        self.status.delete = AsyncMock()
        self.chat = MagicMock()
        self.chat.type = ChatType.PRIVATE
        self.chat.id = 100
        self.chat.send_video = AsyncMock()
        self.chat.send_document = AsyncMock()
        self.msg = MagicMock()
        self.msg.chat = self.chat
        self.msg.chat_id = 100
        self.msg.message_id = 55
        self.msg.text = "https://youtu.be/abc123"
        self.msg.caption = None
        self.msg.entities = []
        self.msg.caption_entities = []
        self.msg.reply_to_message = None
        self.msg.reply_text = AsyncMock(return_value=self.status)
        self.update = MagicMock()
        self.update.effective_message = self.msg
        self.update.effective_user = FakeUser()
        self.context = MagicMock()
        self.context.bot = FakeBotObj()
        botmod._SEEN.clear()

    def run_handler(self):
        asyncio.run(botmod.on_message(self.update, self.context))

    def edits(self):
        return " ".join(c.args[0] for c in self.status.edit_text.await_args_list)

    def test_success_sends_video_and_cleans_up(self):
        workdir = tempfile.mkdtemp(prefix="tgvid-h-")
        path = os.path.join(workdir, "v.mp4")
        open(path, "wb").write(b"x" * 32)
        video = media.Video(path=path, title="Clip", size=32, workdir=workdir,
                            width=640, height=360, duration=10)
        with mock.patch.object(media, "download", return_value=video):
            self.run_handler()
        self.chat.send_video.assert_awaited_once()
        self.status.delete.assert_awaited_once()
        self.assertFalse(os.path.exists(workdir))

    def test_too_large_tells_the_size(self):
        with mock.patch.object(media, "download",
                               side_effect=media.TooLarge(80 * 1024 * 1024)):
            self.run_handler()
        text = self.edits()
        self.assertIn("80 MB", text)
        self.assertIn("50 MB", text)
        self.chat.send_video.assert_not_awaited()

    def test_too_large_without_a_size_still_explains(self):
        with mock.patch.object(media, "download", side_effect=media.TooLarge(None)):
            self.run_handler()
        self.assertIn("50 MB", self.edits())

    def test_unsupported_site_message(self):
        with mock.patch.object(media, "download", side_effect=media.UnsupportedSite("x")):
            self.run_handler()
        self.assertIn("can't open that link", self.edits())

    def test_photo_post_message(self):
        with mock.patch.object(media, "download", side_effect=media.NotAVideo("x")):
            self.run_handler()
        self.assertIn("photo post", self.edits())

    def test_blocked_site_message(self):
        with mock.patch.object(media, "download", side_effect=media.BlockedBySite("x")):
            self.run_handler()
        self.assertIn("refusing downloads", self.edits())

    def test_download_failure_message(self):
        with mock.patch.object(media, "download", side_effect=media.FetchFailed("404")):
            self.run_handler()
        self.assertIn("couldn't download", self.edits())

    def test_unexpected_crash_still_answers(self):
        with mock.patch.object(media, "download", side_effect=RuntimeError("boom")):
            self.run_handler()
        self.assertIn("couldn't download", self.edits())

    def test_second_request_while_busy(self):
        botmod.GATE.begin(FakeUser.id)
        self.run_handler()
        self.chat.send_video.assert_not_awaited()
        self.assertIn("Still working", self.msg.reply_text.await_args.args[0])

    def test_duplicate_delivery_ignored(self):
        with mock.patch.object(media, "download", side_effect=media.FetchFailed("x")) as dl:
            self.run_handler()
            self.run_handler()
        self.assertEqual(dl.call_count, 1)

    def test_group_message_without_mention_is_ignored(self):
        self.chat.type = ChatType.GROUP
        self.msg.text = "https://youtu.be/abc123"
        with mock.patch.object(media, "download") as dl:
            self.run_handler()
        dl.assert_not_called()
        self.msg.reply_text.assert_not_awaited()


class MultiLink(unittest.TestCase):
    def test_several_links_in_order_without_repeats(self):
        msg = FakeMessage("a https://youtu.be/one b https://youtu.be/two https://youtu.be/one")
        self.assertEqual(botmod.extract_urls(msg), ["https://youtu.be/one", "https://youtu.be/two"])

    def test_trailing_punctuation_is_stripped(self):
        msg = FakeMessage("watch https://youtu.be/abc, ok")
        self.assertEqual(botmod.extract_urls(msg), ["https://youtu.be/abc"])

    def test_cap_on_links(self):
        msg = FakeMessage(" ".join(f"https://youtu.be/{i}" for i in range(9)))
        self.assertLessEqual(len(botmod.extract_urls(msg)), botmod.MAX_LINKS)


class GroupDedupe(unittest.TestCase):
    def setUp(self):
        botmod._GROUP_SEEN.clear()

    def test_same_link_twice_is_duplicate(self):
        self.assertFalse(botmod._group_duplicate(-100, "https://youtu.be/x"))
        self.assertTrue(botmod._group_duplicate(-100, "https://youtu.be/x"))

    def test_different_chats_are_independent(self):
        self.assertFalse(botmod._group_duplicate(-100, "https://youtu.be/x"))
        self.assertFalse(botmod._group_duplicate(-200, "https://youtu.be/x"))


class Compression(unittest.TestCase):
    def test_compressed_file_gets_new_dimensions(self):
        workdir = tempfile.mkdtemp(prefix="tgvid-c-")
        path = os.path.join(workdir, "v.mp4")
        open(path, "wb").write(b"x" * 100)

        def fake_fetch(url, workdir, height, progress, limit, estimate=None):
            if limit is not None:
                raise media.TooLarge(2_000_000, limit)
            return media.Video(path=path, title="t", size=2_000_000, duration=20,
                               width=1080, height=1920, workdir=workdir)

        fitted = os.path.join(workdir, "v-fit.mp4")
        open(fitted, "wb").write(b"y" * 50)
        with mock.patch.object(media, "_probe", return_value={"duration": 20, "formats": []}), \
                mock.patch.object(media, "_fetch", side_effect=fake_fetch), \
                mock.patch.object(media, "compress_to_fit", return_value=fitted), \
                mock.patch.object(media, "probe_file", return_value={"width": 202, "height": 360}):
            video = media.download("https://example.com/v", limit_bytes=1000)
        self.assertTrue(video.compressed)
        self.assertEqual((video.width, video.height), (202, 360))
        self.assertEqual(video.size, 50)
        video.cleanup()

    def test_no_compression_possible_reports_too_large(self):
        def fake_fetch(url, workdir, height, progress, limit, estimate=None):
            if limit is not None:
                raise media.TooLarge(9_000_000, limit)
            return media.Video(path="/tmp/none.mp4", title="t", size=9_000_000,
                               duration=20, workdir="")

        with mock.patch.object(media, "_probe", return_value={"duration": 20, "formats": []}), \
                mock.patch.object(media, "_fetch", side_effect=fake_fetch), \
                mock.patch.object(media, "compress_to_fit", return_value=None):
            with self.assertRaises(media.TooLarge):
                media.download("https://example.com/v", limit_bytes=1000)


class Formats(unittest.TestCase):
    def setUp(self):
        botmod.GATE = botmod.Gate()
        prefs.set_pref(4242, format="video", quality="720")

    def test_keyboard_marks_current_choice(self):
        kb = botmod._format_keyboard({"format": "audio", "quality": "720"})
        labels = [b.text for row in kb.inline_keyboard for b in row]
        self.assertIn("• Audio (mp3)", labels)

    def test_format_button_saves_preference(self):
        query = MagicMock()
        query.data = "fmt:audio:720"
        query.from_user = type("U", (), {"id": 4242, "language_code": "en"})()
        query.answer = AsyncMock()
        query.message = MagicMock()
        query.message.edit_text = AsyncMock()
        update = MagicMock()
        update.callback_query = query
        asyncio.run(botmod.on_format_button(update, MagicMock()))
        self.assertEqual(prefs.get(4242)["format"], "audio")

    def test_describe_format(self):
        self.assertEqual(texts.describe_format({"format": "audio"}, "en"), "audio (mp3)")
        self.assertEqual(texts.describe_format({"format": "video", "quality": "480"}, "en"),
                         "video 480p")


class FailureSummary(unittest.TestCase):
    def test_lists_reasons_for_each_link(self):
        text = texts.failure_summary([("https://a", "too_large"), ("https://b", "unsupported")], "en")
        self.assertIn("too big for Telegram", text)
        self.assertIn("can't open that link", text)
        self.assertIn("https://a", text)

    def test_counts_what_was_sent(self):
        text = texts.failure_summary([("https://a", "too_large")], "en", sent=2)
        self.assertIn("Sent 2", text)


class ApiAuth(unittest.TestCase):
    def setUp(self):
        os.environ.pop("API_KEY", None)
        import api as apimod
        self.api = apimod
        apimod._hits.clear()

    def tearDown(self):
        os.environ.pop("API_KEY", None)

    def test_off_without_a_key(self):
        self.assertFalse(self.api.enabled())

    def test_key_switches_it_on(self):
        os.environ["API_KEY"] = "secret-key"
        self.assertTrue(self.api.enabled())

    def test_rate_limit_blocks_after_the_allowance(self):
        os.environ["API_KEY"] = "k"
        for _ in range(self.api.RATE_PER_MIN):
            self.assertTrue(self.api._rate_ok("1.2.3.4"))
        self.assertFalse(self.api._rate_ok("1.2.3.4"))

    def test_rate_limit_is_per_client(self):
        os.environ["API_KEY"] = "k"
        for _ in range(self.api.RATE_PER_MIN):
            self.api._rate_ok("1.2.3.4")
        self.assertTrue(self.api._rate_ok("5.6.7.8"))

    def test_wrong_key_is_rejected(self):
        os.environ["API_KEY"] = "right"
        request = MagicMock()
        request.headers = {"X-API-Key": "wrong"}
        self.assertFalse(self.api._authorised(request))
        request.headers = {"X-API-Key": "right"}
        self.assertTrue(self.api._authorised(request))
