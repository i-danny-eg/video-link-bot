"""Chat strings. English by default, Egyptian Arabic when the user is Arabic."""
from __future__ import annotations

SIZE_CAP_MB = 50

_STRINGS = {
    "help": {
        "en": (
            "Send me a video link and I'll send the video back, ready to save or forward.\n"
            f"Limit: videos up to {SIZE_CAP_MB} MB.\n\n"
            "Commands: /help · /lang"
        ),
        "ar": (
            "ابعتلي لينك فيديو وأنا أرجّعهولك جاهز للتحميل أو التحويل.\n"
            f"الحد الأقصى: {SIZE_CAP_MB} ميجا.\n\n"
            "الأوامر: /help · /lang"
        ),
    },
    "lang_set": {"en": "English it is.", "ar": "تمام، هكلّمك بالعربي."},
    "working": {"en": "Getting the video…", "ar": "بجيب الفيديو…"},
    "downloading": {"en": "Downloading… {pct}%", "ar": "بينزّل… {pct}%"},
    "uploading": {"en": "Uploading…", "ar": "بيرفع…"},
    "too_large": {
        "en": (
            "That video is {size}, over Telegram's {cap} MB limit for bots, "
            "so I can't send it back."
        ),
        "ar": (
            "الفيديو حجمه {size}، أكبر من حد تليجرام {cap} ميجا للبوتات، "
            "فمش هقدر أبعته."
        ),
    },
    "too_large_unknown": {
        "en": "That video is over Telegram's {cap} MB limit for bots, so I can't send it back.",
        "ar": "الفيديو أكبر من حد تليجرام {cap} ميجا للبوتات، فمش هقدر أبعته.",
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
        "en": ("I can't open that link. Send a direct link to a video from "
               "TikTok, Instagram, Facebook, X or YouTube."),
        "ar": ("مش قادر أفتح اللينك ده. ابعت لينك فيديو مباشر من تيك توك، "
               "إنستجرام، فيسبوك، X أو يوتيوب."),
    },
    "not_video": {
        "en": "That link is a photo post, not a video, so there's nothing to send.",
        "ar": "اللينك ده منشور صور مش فيديو، فمفيش فيديو أبعته.",
    },
    "failed": {
        "en": "I couldn't download that one. It may be private, deleted, or blocked.",
        "ar": "مش عارف أنزّل ده. يمكن اللينك خاص، أو متمسوح، أو الموقع مانع التحميل.",
    },
    "busy": {
        "en": "Still working on your last one, one moment.",
        "ar": "لسه بشتغل على اللي قبله، استنى لحظة.",
    },
    "need_link": {
        "en": "Send me a link to a video.",
        "ar": "ابعتلي لينك فيديو.",
    },
}


def t(key: str, lang: str = "en", **kwargs) -> str:
    table = _STRINGS.get(key, {})
    text = table.get(lang) or table.get("en") or key
    return text.format(**kwargs) if kwargs else text


def human_size(num_bytes: int | None) -> str:
    if not num_bytes:
        return "unknown size"
    mb = num_bytes / (1024 * 1024)
    if mb >= 1:
        return f"{mb:.0f} MB"
    return f"{max(num_bytes / 1024, 1):.0f} KB"
