"""Доступ к Арт-студии: выключена / только админам / открыта для всех."""

from __future__ import annotations

import json
from pathlib import Path

from backend.logger import log
from backend.settings import DATA_DIR

ART_ACCESS_PATH = DATA_DIR / "art_studio_access.json"
VALID_ART_MODES = ("off", "admins", "public")
DEFAULT_ART_MODE = "admins"


def get_art_mode() -> str:
    path = Path(ART_ACCESS_PATH)
    if not path.is_file():
        return DEFAULT_ART_MODE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        log.warning("art_studio_access.json unreadable")
        return DEFAULT_ART_MODE
    if not isinstance(data, dict):
        return DEFAULT_ART_MODE
    mode = str(data.get("mode") or "").strip().lower()
    return mode if mode in VALID_ART_MODES else DEFAULT_ART_MODE


def set_art_mode(mode: str) -> str:
    clean = (mode or "").strip().lower()
    if clean not in VALID_ART_MODES:
        raise ValueError("Неизвестный режим доступа к Арт-студии")
    path = Path(ART_ACCESS_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"mode": clean}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return clean


def can_access_art(*, is_admin: bool = False, mode: str | None = None) -> bool:
    current = mode if mode is not None else get_art_mode()
    if current == "public":
        return True
    if current == "admins":
        return bool(is_admin)
    return False
