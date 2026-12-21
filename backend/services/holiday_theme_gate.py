"""Управление праздничным оформлением сайта: newyear / off."""

from __future__ import annotations

import json
from pathlib import Path

from backend.logger import log
from backend.settings import DATA_DIR

HOLIDAY_THEME_PATH = DATA_DIR / "holiday_theme.json"
VALID_HOLIDAY_THEMES = ("newyear", "off")
DEFAULT_HOLIDAY_THEME = "newyear"


def get_holiday_theme() -> str:
    path = Path(HOLIDAY_THEME_PATH)
    if not path.is_file():
        return DEFAULT_HOLIDAY_THEME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        log.warning("holiday_theme.json unreadable")
        return DEFAULT_HOLIDAY_THEME
    if not isinstance(data, dict):
        return DEFAULT_HOLIDAY_THEME
    theme = str(data.get("theme") or "").strip().lower()
    return theme if theme in VALID_HOLIDAY_THEMES else DEFAULT_HOLIDAY_THEME


def set_holiday_theme(theme: str) -> str:
    clean = (theme or "").strip().lower()
    if clean not in VALID_HOLIDAY_THEMES:
        raise ValueError("Неизвестный режим праздничного оформления")
    path = Path(HOLIDAY_THEME_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"theme": clean}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return clean
