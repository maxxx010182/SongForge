#!/usr/bin/env python3
"""Только чтение. Отметка ночной копии и хвост журнала. Ключи не печатает."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path("/root/SongForge")
STATUS = ROOT / "data" / "backup_status.json"
LOCAL_DIR = Path("/root/backups/songforge")
LOG = Path("/var/log/songforge-backup.log")
FRESH_HOURS = 26
_HIDDEN = ("secret", "token", "password", "bearer", "api_key", "access_key", "private_key")


def meaning(ok: bool, age_hours: float) -> str:
    fresh = ok and age_hours < FRESH_HOURS
    if fresh:
        return "свежая, письмо из этой отметки не выходит"
    if not ok and age_hours >= FRESH_HOURS:
        return "неуспех и старше 26 часов"
    if not ok:
        return "неуспех, часы ещё свежие"
    return "успех старше 26 часов"


def hide(line: str) -> str:
    low = line.lower()
    if any(mark in low for mark in _HIDDEN):
        return "[строка скрыта]"
    return line[:180]


def tail_lines(path: Path, limit: int = 30, max_bytes: int = 16384) -> list[str] | None:
    if not path.is_file():
        return None
    size = path.stat().st_size
    with path.open("rb") as handle:
        handle.seek(max(0, size - max_bytes))
        raw = handle.read().decode("utf-8", errors="replace")
    lines = raw.splitlines()
    if size > max_bytes and lines:
        lines = lines[1:]
    return [hide(line) for line in lines[-limit:]]


def msk(moment: datetime) -> str:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return (moment.astimezone(timezone.utc) + timedelta(hours=3)).strftime("%d.%m %H:%M")


def read_mark(path: Path, now: datetime) -> tuple[bool, float, datetime] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    raw = str(data.get("at") or "")
    try:
        at = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if at.tzinfo is None:
        at = at.replace(tzinfo=timezone.utc)
    age = (now - at.astimezone(timezone.utc)).total_seconds() / 3600
    return bool(data.get("ok")), age, at


def cron_state() -> str:
    try:
        done = subprocess.run(
            ["crontab", "-l"],
            check=False,
            capture_output=True,
            text=True,
        )
    except OSError:
        return "crontab не вызвался"
    if "backup_offsite.py" in (done.stdout or ""):
        return "расписание есть"
    return "расписания нет"


def main() -> int:
    now = datetime.now(timezone.utc)
    print("сейчас", msk(now), "МСК")
    if not STATUS.is_file():
        print("отметки нет")
    else:
        mark = read_mark(STATUS, now)
        if mark is None:
            print("отметку не прочитал")
        else:
            ok, age, at = mark
            print("ok", "да" if ok else "нет")
            print("отметка", msk(at), "МСК")
            print("возраст_часов", round(age, 1))
            print("смысл", meaning(ok, age))
    if LOCAL_DIR.is_dir():
        files = sorted(
            LOCAL_DIR.glob("songforge_*.db"),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
    else:
        files = []
    if not files:
        print("локальных копий нет")
    else:
        newest = files[0]
        stamp = datetime.fromtimestamp(newest.stat().st_mtime, timezone.utc)
        print(
            "локальная",
            newest.name,
            newest.stat().st_size,
            msk(stamp),
            "МСК",
        )
    print(cron_state())
    print("--- журнал ---")
    lines = tail_lines(LOG)
    if lines is None:
        print("журнала нет")
    elif not lines:
        print("журнал пуст")
    else:
        for line in lines:
            print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
