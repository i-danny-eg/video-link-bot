"""Per-user preferences, kept in a small JSON file.

Render's free filesystem is wiped on every redeploy, so this survives restarts
but not a deploy. That is fine for a format choice; anything that must outlive
a deploy belongs in the panel's store later.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading

_LOCK = threading.Lock()
_PATH = os.environ.get("PREFS_FILE") or os.path.join(
    os.environ.get("DATA_DIR", "/tmp"), "prefs.json"
)

DEFAULT = {"format": "video", "quality": "720", "lang": ""}


def _load() -> dict:
    try:
        with open(_PATH, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: dict) -> None:
    folder = os.path.dirname(_PATH) or "."
    os.makedirs(folder, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=folder)
    with os.fdopen(handle, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    os.replace(temp, _PATH)


def get(user_id: int) -> dict:
    with _LOCK:
        entry = _load().get(str(user_id)) or {}
    merged = dict(DEFAULT)
    merged.update({k: v for k, v in entry.items() if k in DEFAULT})
    return merged


def set_pref(user_id: int, **values) -> dict:
    with _LOCK:
        data = _load()
        entry = data.get(str(user_id)) or {}
        entry.update({k: v for k, v in values.items() if k in DEFAULT})
        data[str(user_id)] = entry
        _save(data)
    return get(user_id)


def all_users() -> dict:
    with _LOCK:
        return _load()
