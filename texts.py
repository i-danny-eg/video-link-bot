"""Chat strings. English by default, Egyptian Arabic when the user is Arabic."""
from __future__ import annotations

SIZE_CAP_MB = 50

_STRINGS = {
    "help": {
        "en": (
            "Send me a video link and I'll send the video back, ready to save or forward.\n"
            f"Limit: videos up to {SIZE_CAP_MB} MB. Works in Arabic and English.\n\n"
            "Commands: /help · /format · /lang\n"
            "Several links in one message are fine. Groups: mention me or reply to me."
        ),
        "ar": (
            "ابعتلي لينك فيديو وأنا أرجّعهولك جاهز للتحميل أو التحويل.\n"
            f"الحد الأقصى: {SIZE_CAP_MB} ميجا. بيشتغل بالعربي والإنجليزي.\n\n"
            "الأوامر: /help · /format · /lang\n"
            "ممكن تبعت كذا لينك في رسالة واحدة. في الجروبات: نادّيني أو ردّ عليّا."
        ),
    },
    "working": {"en": "Getting the video…", "ar": "بجيب الفيديو…"},
    "working_more": {"en": "Getting link {n} of {total}…", "ar": "بجيب اللينك {n} من {total}…"},
    "downloading": {"en": "Downloading… {pct}%", "ar": "بينزّل… {pct}%"},
    "uploading": {"en": "Uploading…", "ar": "بيرفع…"},
    "compressed_note": {
        "en": " · compressed to fit {cap} MB",
        "ar": " · مضغوط عشان يبقى أقل من {cap} ميجا",
    },
    "too_large": {
        "en": (
            "That video is {size}, and even compressed it would not fit Telegram's "
            "{cap} MB limit for bots, so I can't send it back."
        ),
        "ar": (
            "الفيديو حجمه {size}، وحتى بعد الضغط مش هيدخل في حد تليجرام {cap} ميجا "
            "للبوتات، فمش هقدر أبعته."
        ),
    },
    "too_large_unknown": {
        "en": "That video is over Telegram's {cap} MB limit and could not be compressed to fit.",
        "ar": "الفيديو أكبر من حد تليجرام {cap} ميجا ومقدرتش أضغطه عشان يدخل.",
    },
    "not_video": {
        "en": "That link is a photo post, not a video, so there's nothing to send.",
        "ar": "اللينك ده منشور صور مش فيديو، فمفيش فيديو أبعته.",
    },
    "blocked": {
        "en": (
            "YouTube is refusing downloads from this server right now "
            "(\"confirm you're not a bot\"). Try another site or a link from "
            "somewhere else."
        ),
        "ar": (
            "يوتيوب رافض التحميل من السيرفر ده دلوقتي (بيقول تأكد إنك مش بوت). "
            "جرّب موقع تاني أو لينك من مكان تاني."
        ),
    },
    "unsupported": {
        "en": "I can't open that link. Send a direct link to a video post instead.",
        "ar": "مش قادر أفتح اللينك ده. ابعت لينك فيديو مباشر بدل منه.",
    },
    "failed": {
        "en": "I couldn't download that one. It may be private, deleted, or blocked.",
        "ar": "مش عارف أنزّل ده. يمكن اللينك خاص، أو متمسوح، أو الموقع مانع التحميل.",
    },
    "busy": {
        "en": "Still working on your last one, one moment.",
        "ar": "لسه بشتغل على اللي قبله، استنى لحظة.",
    },
    "need_link": {"en": "Send me a link to a video.", "ar": "ابعتلي لينك فيديو."},
    "lang_set": {"en": "English it is.", "ar": "تمام، هكلّمك بالعربي."},
    "format_title": {
        "en": "Right now I send: {what}.\nPick another:",
        "ar": "دلوقتي ببعتلك: {what}.\nاختار حاجة تانية:",
    },
    "format_saved": {"en": "Format: {what}", "ar": "الصيغة: {what}"},
    "format_video": {"en": "video {q}p", "ar": "فيديو {q}p"},
    "format_audio": {"en": "audio (mp3)", "ar": "صوت (mp3)"},
    "summary_head": {
        "en": "Sent {sent}. These didn't work:",
        "ar": "بعتّ {sent}. دول اللي مشيوا:",
    },
    "summary_head_none": {
        "en": "None of these worked:",
        "ar": "مفيش حاجة منهم مشيت:",
    },
}

_REASONS = {
    "too_large": {"en": "too big for Telegram", "ar": "أكبر من حد تليجرام"},
    "not_video": {"en": "a photo post, not a video", "ar": "منشور صور مش فيديو"},
    "blocked": {"en": "the site refused the download", "ar": "الموقع رافض التحميل"},
    "unsupported": {"en": "I can't open that link", "ar": "مش قادر أفتح اللينك"},
    "failed": {"en": "download failed", "ar": "التحميل فشل"},
    "duplicate": {"en": "already sent here", "ar": "متبعت هنا خلاص"},
}


def t(key: str, lang: str = "en", **kwargs) -> str:
    table = _STRINGS.get(key, {})
    text = table.get(lang) or table.get("en") or key
    return text.format(**kwargs) if kwargs else text


def describe_format(user_prefs: dict, lang: str = "en") -> str:
    if user_prefs.get("format") == "audio":
        return t("format_audio", lang)
    return t("format_video", lang, q=user_prefs.get("quality", "720"))


def reason(key: str, lang: str = "en") -> str:
    table = _REASONS.get(key, {})
    return table.get(lang) or table.get("en") or key


def failure_summary(failures: list[tuple[str, str]], lang: str = "en") -> str:
    sent = "" if not failures else ""
    lines = []
    for url, key in failures[:5]:
        lines.append(f"• {url} — {reason(key, lang)}")
    head_key = "summary_head" if sent else "summary_head_none"
    head = t(head_key, lang, sent=len(failures))
    return head + "\n" + "\n".join(lines)


def human_size(num_bytes: int | None) -> str:
    if not num_bytes:
        return "unknown size"
    mb = num_bytes / (1024 * 1024)
    if mb >= 1:
        return f"{mb:.0f} MB"
    return f"{max(num_bytes / 1024, 1):.0f} KB"
